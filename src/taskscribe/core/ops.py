"""Validate and apply operations. Task state only changes through this module."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from pydantic import TypeAdapter, ValidationError

from taskscribe.core.clock import Clock
from taskscribe.core.db import transaction
from taskscribe.core.events import Event, EventDispatcher, default_dispatcher
from taskscribe.core.guards import GuardConfig, GuardOutcome, exceeds_mass_change, run_guards
from taskscribe.core.models import (
    AddNote,
    CompleteTask,
    CreateTask,
    DueDateSource,
    FlagAmbiguous,
    Operation,
    RescheduleTask,
    Task,
)
from taskscribe.core.reconcile import next_working_day
from taskscribe.core.repo import (
    add_note,
    complete_task,
    count_open_tasks,
    create_proposal,
    create_task,
    create_upload,
    drop_task,
    find_pending_proposal_for_upload,
    find_upload_by_hash,
    get_proposal,
    get_task,
    move_due_date,
    pending_proposals_before,
    reset_upload,
    set_proposal_status,
    set_upload_status,
    update_proposal_ops,
)

_OPERATIONS_ADAPTER = TypeAdapter(list[Operation])


class DuplicateUploadError(ValueError):
    """Raised when a processed image hash cannot be turned into a new proposal."""


@dataclass
class ApplyResult:
    applied: bool
    events: list[Event]
    skipped: list[Operation] = field(default_factory=list)
    needs_mass_confirmation: bool = False


def check_operations(
    operations: Sequence[Operation | dict],
    open_tasks: Sequence[Task],
    today: date,
    *,
    config: GuardConfig | None = None,
) -> GuardOutcome:
    """Run every guard on model output without mutating anything; report what fired."""
    parsed: list[Operation] = [
        TypeAdapter(Operation).validate_python(raw) if isinstance(raw, dict) else raw
        for raw in operations
    ]
    return run_guards(parsed, open_tasks, today, config)


def validate_operations(
    operations: Sequence[Operation | dict],
    open_tasks: Sequence[Task],
    today: date,
    *,
    config: GuardConfig | None = None,
) -> list[Operation]:
    """Sanitise model output against database state; offending operations become flags."""
    return check_operations(operations, open_tasks, today, config=config).operations


def _apply_in_transaction(
    conn: sqlite3.Connection,
    operations: Sequence[Operation],
    *,
    now: str,
    source: str,
    upload_id: int | None,
) -> tuple[list[Event], list[Operation]]:
    """Apply operations; ones whose task is no longer open are skipped, not fatal.

    State may have changed between proposal and confirmation (a /done, a button), so
    a stale operation must not roll back the rest of the proposal.
    """
    events: list[Event] = []
    skipped: list[Operation] = []
    for operation in operations:
        if isinstance(operation, (CompleteTask, RescheduleTask)):
            task = get_task(conn, operation.task_id)
            if task is None or task.status != "open":
                skipped.append(operation)
                continue
        if isinstance(operation, CreateTask):
            _, event = create_task(
                conn,
                title=operation.title,
                now=now,
                kind=operation.kind,
                due_date=operation.due_date,
                due_date_source=operation.due_date_source,
                source_upload_id=upload_id,
                source=source,
                upload_id=upload_id,
            )
            events.append(event)
        elif isinstance(operation, CompleteTask):
            _, event = complete_task(
                conn, operation.task_id, now=now, source=source, upload_id=upload_id
            )
            events.append(event)
        elif isinstance(operation, RescheduleTask):
            _, event = move_due_date(
                conn,
                operation.task_id,
                operation.new_due_date,
                now=now,
                source=source,
                upload_id=upload_id,
                due_date_source=DueDateSource.EXPLICIT,
            )
            if event:
                events.append(event)
        elif isinstance(operation, AddNote):
            add_note(conn, body=operation.body, created_at=now, upload_id=upload_id)
        elif isinstance(operation, FlagAmbiguous):
            continue
        else:  # pragma: no cover - pydantic prevents this
            raise TypeError(f"unsupported operation: {operation!r}")
    return events, skipped


def apply_operations(
    conn: sqlite3.Connection,
    operations: Sequence[Operation],
    *,
    clock: Clock,
    source: str = "upload",
    upload_id: int | None = None,
    dispatcher: EventDispatcher | None = None,
) -> ApplyResult:
    """Apply a list of operations in one transaction, then dispatch events."""
    now = clock.now().isoformat()
    with transaction(conn):
        events, skipped = _apply_in_transaction(
            conn, operations, now=now, source=source, upload_id=upload_id
        )
    (dispatcher or default_dispatcher()).dispatch(events)
    return ApplyResult(applied=True, events=events, skipped=skipped)


def apply_proposal(
    conn: sqlite3.Connection,
    proposal_id: int,
    *,
    clock: Clock,
    dispatcher: EventDispatcher | None = None,
    mass_change_fraction: float | None = None,
    mass_confirmed: bool = False,
) -> ApplyResult:
    """Confirm a proposal. A second confirmation is always a no-op."""
    now = clock.now().isoformat()
    with transaction(conn):
        proposal = get_proposal(conn, proposal_id)
        if proposal is None:
            raise LookupError(f"proposal {proposal_id} does not exist")
        if proposal.status != "pending":
            return ApplyResult(applied=False, events=[])
        operations = _OPERATIONS_ADAPTER.validate_json(proposal.ops_json)
        if (
            mass_change_fraction is not None
            and not mass_confirmed
            and exceeds_mass_change(operations, count_open_tasks(conn), mass_change_fraction)
        ):
            return ApplyResult(applied=False, events=[], needs_mass_confirmation=True)
        if not set_proposal_status(conn, proposal_id, "applied", now, expected="pending"):
            return ApplyResult(applied=False, events=[])
        events, skipped = _apply_in_transaction(
            conn, operations, now=now, source="upload", upload_id=proposal.upload_id
        )
        set_upload_status(conn, proposal.upload_id, "applied")
    (dispatcher or default_dispatcher()).dispatch(events)
    return ApplyResult(applied=True, events=events, skipped=skipped)


def proposal_operations(conn: sqlite3.Connection, proposal_id: int) -> list[Operation] | None:
    proposal = get_proposal(conn, proposal_id)
    if proposal is None:
        return None
    return list(_OPERATIONS_ADAPTER.validate_json(proposal.ops_json))


def resolve_flag(
    conn: sqlite3.Connection,
    proposal_id: int,
    index: int,
    choice: str,
    *,
    today: date,
    working_days: Sequence[int] | frozenset[int],
) -> list[Operation] | None:
    """Resolve one flagged operation in place; return the new list, or None if stale.

    ``choice`` is ``ignore``, ``new`` (create it as a new task) or ``task:<id>`` (the user says
    the line refers to that task). Operations keep their position so earlier buttons stay valid,
    and a flag that is already resolved cannot be resolved twice.
    """
    with transaction(conn):
        proposal = get_proposal(conn, proposal_id)
        if proposal is None or proposal.status != "pending":
            return None
        operations = list(_OPERATIONS_ADAPTER.validate_json(proposal.ops_json))
        if not 0 <= index < len(operations):
            return None
        flag = operations[index]
        if not isinstance(flag, FlagAmbiguous) or flag.resolved is not None:
            return None
        replacement: Operation
        if choice == "ignore":
            replacement = flag.model_copy(update={"resolved": "ignored"})
        elif choice == "new":
            title = (flag.intended_title or flag.source_text).strip()
            if not title:
                return None
            replacement = CreateTask(
                title=title,
                due_date=flag.intended_due_date,
                due_date_source=(
                    DueDateSource.EXPLICIT if flag.intended_due_date else DueDateSource.INFERRED
                ),
                source_text=flag.source_text,
            )
            if replacement.due_date is None:
                replacement = replacement.model_copy(
                    update={"due_date": next_working_day(today, working_days)}
                )
        elif choice.startswith("task:"):
            task_id = int(choice.removeprefix("task:"))
            if task_id not in flag.candidate_task_ids:
                return None
            if flag.intended == "reschedule_task" and flag.intended_due_date is not None:
                replacement = RescheduleTask(
                    task_id=task_id,
                    new_due_date=flag.intended_due_date,
                    source_text=flag.source_text,
                )
            elif flag.intended == "create_task" and flag.intended_due_date is None:
                # "Same task as #N": it is already tracked, so nothing needs to change.
                replacement = flag.model_copy(update={"resolved": "ignored"})
            elif flag.intended == "create_task":
                replacement = RescheduleTask(
                    task_id=task_id,
                    new_due_date=flag.intended_due_date,  # type: ignore[arg-type]
                    source_text=flag.source_text,
                )
            else:
                replacement = CompleteTask(
                    task_id=task_id, evidence="confirmed by user", source_text=flag.source_text
                )
        else:
            return None
        operations[index] = replacement
        update_proposal_ops(
            conn, proposal_id, _OPERATIONS_ADAPTER.dump_json(operations).decode("utf-8")
        )
    return operations


def cancel_proposal(conn: sqlite3.Connection, proposal_id: int, *, clock: Clock) -> bool:
    now = clock.now().isoformat()
    with transaction(conn):
        proposal = get_proposal(conn, proposal_id)
        if proposal is None or proposal.status != "pending":
            return False
        if not set_proposal_status(conn, proposal_id, "cancelled", now, expected="pending"):
            return False
        set_upload_status(conn, proposal.upload_id, "cancelled")
    return True


def expire_proposals(conn: sqlite3.Connection, *, cutoff: str, clock: Clock) -> list[int]:
    """Expire pending proposals older than the cutoff; return their IDs."""
    resolved_at = clock.now().isoformat()
    expired: list[int] = []
    with transaction(conn):
        for proposal in pending_proposals_before(conn, cutoff):
            if not set_proposal_status(
                conn, proposal.id, "expired", resolved_at, expected="pending"
            ):
                continue
            set_upload_status(conn, proposal.upload_id, "cancelled")
            expired.append(proposal.id)
    return expired


def store_proposal(
    conn: sqlite3.Connection,
    *,
    sha256: str,
    operations: Sequence[Operation],
    clock: Clock,
    page_count: int = 1,
) -> tuple[int, int]:
    """Persist a validated proposal. Duplicate hashes never create a second one."""
    now = clock.now().isoformat()
    with transaction(conn):
        existing = find_upload_by_hash(conn, sha256)
        if existing:
            pending = find_pending_proposal_for_upload(conn, existing.id)
            if pending is not None:
                return existing.id, pending.id
            if existing.status not in {"received", "failed", "proposed"}:
                raise DuplicateUploadError(f"upload {existing.id} is already {existing.status}")
            upload = reset_upload(conn, existing.id, received_at=now, page_count=page_count)
        else:
            upload = create_upload(conn, sha256=sha256, received_at=now, page_count=page_count)
        proposal = create_proposal(
            conn,
            upload_id=upload.id,
            ops_json=_OPERATIONS_ADAPTER.dump_json(list(operations)).decode("utf-8"),
            created_at=now,
        )
        set_upload_status(conn, upload.id, "proposed")
    return upload.id, proposal.id


def complete_task_command(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    clock: Clock,
    source: str = "command",
    dispatcher: EventDispatcher | None = None,
) -> Task:
    now = clock.now().isoformat()
    with transaction(conn):
        task, event = complete_task(conn, task_id, now=now, source=source)
    (dispatcher or default_dispatcher()).dispatch([event])
    return task


def move_task_command(
    conn: sqlite3.Connection,
    task_id: int,
    new_due_date: date,
    *,
    clock: Clock,
    source: str = "command",
    dispatcher: EventDispatcher | None = None,
) -> Task:
    now = clock.now().isoformat()
    with transaction(conn):
        task, event = move_due_date(
            conn, task_id, new_due_date, now=now, source=source, due_date_source=DueDateSource.USER
        )
    (dispatcher or default_dispatcher()).dispatch([event] if event else [])
    return task


def drop_task_command(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    clock: Clock,
    source: str = "command",
    dispatcher: EventDispatcher | None = None,
) -> Task:
    now = clock.now().isoformat()
    with transaction(conn):
        task, event = drop_task(conn, task_id, now=now, source=source)
    (dispatcher or default_dispatcher()).dispatch([event])
    return task


__all__ = [
    "ApplyResult",
    "DuplicateUploadError",
    "ValidationError",
    "apply_operations",
    "apply_proposal",
    "cancel_proposal",
    "check_operations",
    "complete_task_command",
    "drop_task_command",
    "expire_proposals",
    "move_task_command",
    "proposal_operations",
    "resolve_flag",
    "store_proposal",
    "validate_operations",
]

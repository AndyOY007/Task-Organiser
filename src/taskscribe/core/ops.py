"""Validate and apply operations. Task state only changes through this module."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from pydantic import TypeAdapter, ValidationError

from taskscribe.core.clock import Clock
from taskscribe.core.db import transaction
from taskscribe.core.events import Event, EventDispatcher, default_dispatcher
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
from taskscribe.core.reconcile import (
    DEFAULT_MATCH_THRESHOLD,
    ambiguous_for_past_date,
    match_open_task,
)
from taskscribe.core.repo import (
    add_note,
    complete_task,
    create_proposal,
    create_task,
    create_upload,
    drop_task,
    find_pending_proposal_for_upload,
    find_upload_by_hash,
    get_proposal,
    move_due_date,
    pending_proposals_before,
    reset_upload,
    set_proposal_status,
    set_upload_status,
)

_OPERATIONS_ADAPTER = TypeAdapter(list[Operation])


class DuplicateUploadError(ValueError):
    """Raised when a processed image hash cannot be turned into a new proposal."""


@dataclass
class ApplyResult:
    applied: bool
    events: list[Event]


def validate_operations(
    operations: Sequence[Operation | dict],
    open_tasks: Sequence[Task],
    today: date,
    *,
    match_threshold: int = DEFAULT_MATCH_THRESHOLD,
) -> list[Operation]:
    """Sanitise model output against database state without mutating anything."""
    parsed: list[Operation] = []
    for raw in operations:
        operation = (
            raw if not isinstance(raw, dict) else TypeAdapter(Operation).validate_python(raw)
        )
        parsed.append(_validate_one(operation, open_tasks, today, match_threshold))
    return parsed


def _validate_one(
    operation: Operation,
    open_tasks: Sequence[Task],
    today: date,
    match_threshold: int,
) -> Operation:
    if isinstance(operation, CreateTask):
        if operation.due_date is not None and operation.due_date < today:
            return ambiguous_for_past_date(operation)
        candidate = match_open_task(
            operation.title,
            [task for task in open_tasks if task.due_date is None or task.due_date >= today],
            match_threshold,
        )
        if candidate is not None:
            return FlagAmbiguous(
                source_text=operation.source_text,
                reason="possible existing task",
                candidate_task_ids=[candidate.id],
            )
        return operation

    if isinstance(operation, (CompleteTask, RescheduleTask)):
        known = {task.id: task for task in open_tasks if task.status == "open"}
        if operation.task_id not in known:
            return FlagAmbiguous(
                source_text=operation.source_text,
                reason="unknown task id",
                candidate_task_ids=[operation.task_id],
            )
        if isinstance(operation, RescheduleTask) and operation.new_due_date < today:
            return ambiguous_for_past_date(operation)
        return operation

    return operation


def _apply_in_transaction(
    conn: sqlite3.Connection,
    operations: Sequence[Operation],
    *,
    now: str,
    source: str,
    upload_id: int | None,
) -> list[Event]:
    events: list[Event] = []
    for operation in operations:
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
    return events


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
        events = _apply_in_transaction(
            conn, operations, now=now, source=source, upload_id=upload_id
        )
    (dispatcher or default_dispatcher()).dispatch(events)
    return ApplyResult(applied=True, events=events)


def apply_proposal(
    conn: sqlite3.Connection,
    proposal_id: int,
    *,
    clock: Clock,
    dispatcher: EventDispatcher | None = None,
) -> ApplyResult:
    """Confirm a proposal. A second confirmation is always a no-op."""
    now = clock.now().isoformat()
    with transaction(conn):
        proposal = get_proposal(conn, proposal_id)
        if proposal is None:
            raise LookupError(f"proposal {proposal_id} does not exist")
        if proposal.status != "pending":
            return ApplyResult(applied=False, events=[])
        if not set_proposal_status(conn, proposal_id, "applied", now, expected="pending"):
            return ApplyResult(applied=False, events=[])
        operations = _OPERATIONS_ADAPTER.validate_json(proposal.ops_json)
        events = _apply_in_transaction(
            conn, operations, now=now, source="upload", upload_id=proposal.upload_id
        )
        set_upload_status(conn, proposal.upload_id, "applied")
    (dispatcher or default_dispatcher()).dispatch(events)
    return ApplyResult(applied=True, events=events)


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
    "complete_task_command",
    "drop_task_command",
    "expire_proposals",
    "move_task_command",
    "store_proposal",
    "validate_operations",
]

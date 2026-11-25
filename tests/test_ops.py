from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from taskscribe.core.db import transaction as tx
from taskscribe.core.events import EventDispatcher
from taskscribe.core.models import (
    AddNote,
    CompleteTask,
    CreateTask,
    FlagAmbiguous,
    RescheduleTask,
)
from taskscribe.core.ops import (
    apply_operations,
    apply_proposal,
    cancel_proposal,
    complete_task_command,
    drop_task_command,
    expire_proposals,
    move_task_command,
    store_proposal,
    validate_operations,
)
from taskscribe.core.repo import TaskNotFoundError, create_task, get_proposal, get_task, list_notes

TODAY = date(2026, 1, 5)
NOW = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def _recording_sink(sink):
    return EventDispatcher([sink])


def test_hallucinated_task_id_becomes_ambiguity(conn, clock):
    result = validate_operations(
        [CompleteTask(task_id=999, evidence="✓", source_text="✓ task")], [], TODAY
    )
    assert result == [
        FlagAmbiguous(source_text="✓ task", reason="unknown task id", candidate_task_ids=[999])
    ]


def test_non_open_task_is_not_applied(conn, clock, sink):
    with tx(conn):
        task, _ = create_task(conn, title="Done task", now=NOW.isoformat())
    complete_task_command(conn, task.id, clock=clock, dispatcher=_recording_sink(sink))
    result = validate_operations(
        [CompleteTask(task_id=task.id, evidence="✓", source_text="✓")],
        [get_task(conn, task.id)],
        TODAY,
    )
    assert isinstance(result[0], FlagAmbiguous)
    assert result[0].reason == "unknown task id"


def test_past_and_duplicate_operations_are_flagged():
    from taskscribe.core.models import Task

    task = Task(
        id=3,
        kind="task",
        title="Existing task",
        status="open",
        created_at=NOW,
    )
    result = validate_operations(
        [
            CreateTask(title="New", source_text="New", due_date=date(2026, 1, 1)),
            CreateTask(title="Existing task", source_text="Existing task"),
            RescheduleTask(task_id=3, new_due_date=date(2026, 1, 1), source_text="-> 1"),
        ],
        [task],
        TODAY,
    )
    assert [op.reason for op in result] == [
        "date in the past",
        "possible existing task",
        "date in the past",
    ]


def test_apply_operations_writes_events_and_note(conn, clock, sink):
    ops = [
        CreateTask(title="New task", source_text="New task"),
        AddNote(body="informative line", source_text="informative line"),
    ]
    result = apply_operations(conn, ops, clock=clock, dispatcher=_recording_sink(sink))
    assert result.applied
    assert len(result.events) == 1
    assert len(sink.events) == 1
    assert list_notes(conn) == ["informative line"]


def test_two_confirmed_reschedules_count_twice(conn, clock, sink):
    with tx(conn):
        task, _ = create_task(conn, title="Task", now=NOW.isoformat(), due_date=date(2026, 1, 6))
    for day in (7, 8):
        result = apply_operations(
            conn,
            [RescheduleTask(task_id=task.id, new_due_date=date(2026, 1, day), source_text="move")],
            clock=clock,
            dispatcher=_recording_sink(sink),
        )
        assert result.applied
    assert get_task(conn, task.id).reschedule_count == 2
    events = conn.execute(
        "SELECT * FROM task_events WHERE task_id = ? AND event_type = 'rescheduled'", (task.id,)
    ).fetchall()
    assert len(events) == 2
    assert [event["new_value"] for event in events] == ["2026-01-07", "2026-01-08"]
    assert len(sink.events) == 2


def test_apply_proposal_is_idempotent(conn, clock, sink):
    upload_id, proposal_id = store_proposal(
        conn,
        sha256="hash-1",
        operations=[CreateTask(title="Only once", source_text="Only once")],
        clock=clock,
    )
    first = apply_proposal(conn, proposal_id, clock=clock, dispatcher=_recording_sink(sink))
    second = apply_proposal(conn, proposal_id, clock=clock, dispatcher=_recording_sink(sink))
    assert first.applied and not second.applied
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Only once'").fetchone()[0] == 1
    assert len(sink.events) == 1
    assert get_proposal(conn, proposal_id).status == "applied"
    assert upload_id == 1


def test_duplicate_hash_reuses_pending_proposal(conn, clock):
    first = store_proposal(
        conn, sha256="same", operations=[AddNote(body="n", source_text="n")], clock=clock
    )
    second = store_proposal(
        conn, sha256="same", operations=[AddNote(body="n", source_text="n")], clock=clock
    )
    assert first == second
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1


def test_failed_apply_rolls_back_everything(conn, clock):
    upload_id, proposal_id = store_proposal(
        conn,
        sha256="rollback",
        operations=[
            CreateTask(title="Rolled back", source_text="Rolled back"),
            CompleteTask(task_id=999, evidence="x", source_text="x"),
        ],
        clock=clock,
        page_count=1,
    )
    with pytest.raises(TaskNotFoundError):
        apply_proposal(conn, proposal_id, clock=clock)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == 0
    assert get_proposal(conn, proposal_id).status == "pending"
    assert upload_id == 1


def test_cancel_proposal_is_idempotent(conn, clock):
    _, proposal_id = store_proposal(
        conn, sha256="cancel", operations=[AddNote(body="n", source_text="n")], clock=clock
    )
    assert cancel_proposal(conn, proposal_id, clock=clock)
    assert not cancel_proposal(conn, proposal_id, clock=clock)
    assert get_proposal(conn, proposal_id).status == "cancelled"


def test_expire_proposals_is_idempotent(conn, clock):
    upload_id, proposal_id = store_proposal(
        conn, sha256="expire", operations=[AddNote(body="n", source_text="n")], clock=clock
    )
    cutoff = "2026-01-06T08:00:00+00:00"
    assert expire_proposals(conn, cutoff=cutoff, clock=clock) == [proposal_id]
    assert get_proposal(conn, proposal_id).status == "expired"
    assert (
        conn.execute("SELECT status FROM uploads WHERE id = ?", (upload_id,)).fetchone()[0]
        == "cancelled"
    )
    assert expire_proposals(conn, cutoff=cutoff, clock=clock) == []


def test_command_helpers_write_command_events(conn, clock, sink):
    with tx(conn):
        task, _ = create_task(conn, title="Task", now=NOW.isoformat())
    complete_task_command(conn, task.id, clock=clock, dispatcher=_recording_sink(sink))
    assert get_task(conn, task.id).status == "done"
    with tx(conn):
        task2, _ = create_task(conn, title="Task 2", now=NOW.isoformat())
    move_task_command(
        conn, task2.id, date(2026, 1, 8), clock=clock, dispatcher=_recording_sink(sink)
    )
    drop_task_command(conn, task2.id, clock=clock, dispatcher=_recording_sink(sink))
    assert get_task(conn, task2.id).status == "dropped"
    assert [event.source for event in sink.events] == ["command", "command", "command"]

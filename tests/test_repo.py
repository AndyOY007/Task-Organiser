from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from taskscribe.core.db import transaction
from taskscribe.core.models import DueDateSource, TaskKind
from taskscribe.core.repo import (
    TaskNotOpenError,
    add_note,
    claim_scheduled_run,
    complete_task,
    count_llm_calls_since,
    create_proposal,
    create_task,
    create_upload,
    drop_task,
    get_task,
    has_scheduled_run,
    list_notes,
    move_due_date,
    record_llm_call,
    release_scheduled_run,
    set_proposal_status,
    set_upload_status,
)

NOW = datetime(2026, 1, 5, 8, 0, tzinfo=UTC).isoformat()


def test_create_task_writes_event(conn):
    with transaction(conn):
        task, event = create_task(conn, title="First", now=NOW)
    assert task.id == 1
    assert task.kind is TaskKind.TASK
    assert event.event_type == "created"
    events = conn.execute("SELECT * FROM task_events WHERE task_id = ?", (task.id,)).fetchall()
    assert len(events) == 1
    assert events[0]["source"] == "upload"


def test_reschedule_count_rules(conn):
    with transaction(conn):
        task, _ = create_task(conn, title="Task", now=NOW, due_date=date(2026, 1, 6))
    with transaction(conn):
        _, later = move_due_date(conn, task.id, date(2026, 1, 7), now=NOW)
    assert get_task(conn, task.id).reschedule_count == 1
    assert (later.old_value, later.new_value) == ("2026-01-06", "2026-01-07")
    with transaction(conn):
        _, earlier = move_due_date(conn, task.id, date(2026, 1, 4), now=NOW)
    assert get_task(conn, task.id).reschedule_count == 1
    assert earlier.event_type == "rescheduled"
    with transaction(conn):
        undated, _ = create_task(conn, title="Undated", now=NOW)
        move_due_date(conn, undated.id, date(2026, 1, 7), now=NOW)
    assert get_task(conn, undated.id).reschedule_count == 0
    with transaction(conn):
        _, same = move_due_date(conn, task.id, date(2026, 1, 4), now=NOW)
    assert same is None


def test_complete_and_drop_reject_non_open_tasks(conn):
    with transaction(conn):
        task, _ = create_task(conn, title="Task", now=NOW)
        complete_task(conn, task.id, now=NOW)
    with transaction(conn):
        with pytest.raises(TaskNotOpenError):
            move_due_date(conn, task.id, date(2026, 1, 8), now=NOW)
    with transaction(conn):
        dropped, _ = create_task(conn, title="Drop me", now=NOW)
        drop_task(conn, dropped.id, now=NOW)
    assert get_task(conn, dropped.id).status == "dropped"


def test_upload_and_proposal_status_guards(conn):
    with transaction(conn):
        upload = create_upload(conn, sha256="abc", received_at=NOW)
        proposal = create_proposal(conn, upload_id=upload.id, ops_json="[]", created_at=NOW)
        assert set_proposal_status(conn, proposal.id, "applied", NOW, expected="pending")
        assert not set_proposal_status(conn, proposal.id, "cancelled", NOW, expected="pending")
        set_upload_status(conn, upload.id, "applied")
    assert (
        conn.execute("SELECT status FROM proposals WHERE id = ?", (proposal.id,)).fetchone()[0]
        == "applied"
    )
    assert (
        conn.execute("SELECT status FROM uploads WHERE id = ?", (upload.id,)).fetchone()[0]
        == "applied"
    )


def test_notes_llm_calls_and_scheduled_runs(conn):
    with transaction(conn):
        add_note(conn, body="a note", created_at=NOW, upload_id=None)
        record_llm_call(conn, purpose="extract", model="m", ok=True, created_at=NOW)
    assert list_notes(conn) == ["a note"]
    assert count_llm_calls_since(conn, "2026-01-01T00:00:00+00:00") == 1
    with transaction(conn):
        assert claim_scheduled_run(conn, "digest", "2026-01-05", NOW)
        assert not claim_scheduled_run(conn, "digest", "2026-01-05", NOW)
        assert has_scheduled_run(conn, "digest", "2026-01-05")
        release_scheduled_run(conn, "digest", "2026-01-05")
        assert not has_scheduled_run(conn, "digest", "2026-01-05")


def test_reschedule_source_can_be_set(conn):
    with transaction(conn):
        task, _ = create_task(conn, title="Task", now=NOW)
        move_due_date(
            conn,
            task.id,
            date(2026, 1, 7),
            now=NOW,
            due_date_source=DueDateSource.EXPLICIT,
        )
    assert get_task(conn, task.id).due_date_source is DueDateSource.EXPLICIT

"""All SQL for tasks, events, uploads, proposals, notes and reports."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from typing import Any

from taskscribe.core.events import Event
from taskscribe.core.models import (
    DueDateSource,
    Proposal,
    Task,
    TaskKind,
    TaskStatus,
    Upload,
)


class TaskNotFoundError(LookupError):
    pass


class TaskNotOpenError(ValueError):
    pass


def _row_to_task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        kind=TaskKind(row["kind"]),
        title=row["title"],
        status=TaskStatus(row["status"]),
        due_date=date.fromisoformat(row["due_date"]) if row["due_date"] else None,
        due_date_source=DueDateSource(row["due_date_source"]) if row["due_date_source"] else None,
        reschedule_count=row["reschedule_count"],
        created_at=datetime.fromisoformat(row["created_at"]),
        completed_at=datetime.fromisoformat(row["completed_at"]) if row["completed_at"] else None,
        source_upload_id=row["source_upload_id"],
    )


def _row_to_event(row: sqlite3.Row) -> Event:
    return Event(
        task_id=row["task_id"],
        event_type=row["event_type"],
        old_value=row["old_value"],
        new_value=row["new_value"],
        source=row["source"],
        upload_id=row["upload_id"],
        occurred_at=row["occurred_at"],
    )


def _row_to_upload(row: sqlite3.Row) -> Upload:
    return Upload(
        id=row["id"],
        sha256=row["sha256"],
        received_at=datetime.fromisoformat(row["received_at"]),
        page_count=row["page_count"],
        status=row["status"],
    )


def _row_to_proposal(row: sqlite3.Row) -> Proposal:
    return Proposal(
        id=row["id"],
        upload_id=row["upload_id"],
        ops_json=row["ops_json"],
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
        resolved_at=datetime.fromisoformat(row["resolved_at"]) if row["resolved_at"] else None,
    )


def _date_value(value: date | None) -> str | None:
    return value.isoformat() if value else None


# --------------------------------------------------------------------------- tasks


def get_task(conn: sqlite3.Connection, task_id: int) -> Task | None:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_task(row) if row else None


def require_open_task(conn: sqlite3.Connection, task_id: int) -> Task:
    task = get_task(conn, task_id)
    if task is None:
        raise TaskNotFoundError(f"task {task_id} does not exist")
    if task.status is not TaskStatus.OPEN:
        raise TaskNotOpenError(f"task {task_id} is {task.status}")
    return task


def list_open_tasks(conn: sqlite3.Connection, today: date | None = None) -> list[Task]:
    """Due tasks first (overdue before today), then undated tasks."""
    today_value = _date_value(today)
    rows = conn.execute(
        """
        SELECT * FROM tasks WHERE status = 'open'
        ORDER BY
          CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
          CASE WHEN due_date IS NOT NULL AND due_date < ? THEN 0 ELSE 1 END,
          due_date ASC, id ASC
        """,
        (today_value or "9999-12-31",),
    ).fetchall()
    return [_row_to_task(row) for row in rows]


def list_tasks(conn: sqlite3.Connection) -> list[Task]:
    rows = conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
    return [_row_to_task(row) for row in rows]


def _insert_event(
    conn: sqlite3.Connection,
    *,
    task_id: int,
    event_type: str,
    old_value: str | None,
    new_value: str | None,
    source: str,
    upload_id: int | None,
    now: str,
) -> Event:
    conn.execute(
        """
        INSERT INTO task_events(
          task_id, event_type, old_value, new_value, source, upload_id, occurred_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (task_id, event_type, old_value, new_value, source, upload_id, now),
    )
    return Event(
        task_id=task_id,
        event_type=event_type,
        old_value=old_value,
        new_value=new_value,
        source=source,
        upload_id=upload_id,
        occurred_at=now,
    )


def create_task(
    conn: sqlite3.Connection,
    *,
    title: str,
    now: str,
    kind: TaskKind = TaskKind.TASK,
    due_date: date | None = None,
    due_date_source: DueDateSource | None = None,
    source_upload_id: int | None = None,
    source: str = "upload",
    upload_id: int | None = None,
) -> tuple[Task, Event]:
    cursor = conn.execute(
        """
        INSERT INTO tasks(
          kind, title, status, due_date, due_date_source, created_at, source_upload_id
        )
        VALUES (?, ?, 'open', ?, ?, ?, ?)
        """,
        (
            str(kind),
            title,
            _date_value(due_date),
            str(due_date_source) if due_date_source else None,
            now,
            source_upload_id,
        ),
    )
    task_id = int(cursor.lastrowid)
    task = get_task(conn, task_id)
    assert task is not None
    event = _insert_event(
        conn,
        task_id=task_id,
        event_type="created",
        old_value=None,
        new_value=title,
        source=source,
        upload_id=upload_id,
        now=now,
    )
    return task, event


def complete_task(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    now: str,
    source: str = "command",
    upload_id: int | None = None,
) -> tuple[Task, Event]:
    require_open_task(conn, task_id)
    conn.execute("UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?", (now, task_id))
    updated = get_task(conn, task_id)
    assert updated is not None
    event = _insert_event(
        conn,
        task_id=task_id,
        event_type="completed",
        old_value="open",
        new_value="done",
        source=source,
        upload_id=upload_id,
        now=now,
    )
    return updated, event


def drop_task(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    now: str,
    source: str = "command",
    upload_id: int | None = None,
) -> tuple[Task, Event]:
    require_open_task(conn, task_id)
    conn.execute(
        "UPDATE tasks SET status = 'dropped', completed_at = ? WHERE id = ?", (now, task_id)
    )
    updated = get_task(conn, task_id)
    assert updated is not None
    event = _insert_event(
        conn,
        task_id=task_id,
        event_type="dropped",
        old_value="open",
        new_value="dropped",
        source=source,
        upload_id=upload_id,
        now=now,
    )
    return updated, event


def move_due_date(
    conn: sqlite3.Connection,
    task_id: int,
    new_due_date: date,
    *,
    now: str,
    source: str = "command",
    upload_id: int | None = None,
    due_date_source: DueDateSource | None = DueDateSource.USER,
) -> tuple[Task, Event | None]:
    """Move a date; count a reschedule only for a strictly later existing date."""
    task = require_open_task(conn, task_id)
    old_date = task.due_date
    if old_date == new_due_date:
        return task, None
    increments = old_date is not None and new_due_date > old_date
    resolved_source = due_date_source
    if resolved_source is None:
        resolved_source = task.due_date_source
    conn.execute(
        """
        UPDATE tasks
        SET due_date = ?, due_date_source = ?, reschedule_count = reschedule_count + ?
        WHERE id = ?
        """,
        (
            _date_value(new_due_date),
            str(resolved_source) if resolved_source else None,
            int(increments),
            task_id,
        ),
    )
    updated = get_task(conn, task_id)
    assert updated is not None
    event = _insert_event(
        conn,
        task_id=task_id,
        event_type="rescheduled",
        old_value=_date_value(old_date),
        new_value=_date_value(new_due_date),
        source=source,
        upload_id=upload_id,
        now=now,
    )
    return updated, event


# --------------------------------------------------------------------- uploads etc


def create_upload(
    conn: sqlite3.Connection, *, sha256: str, received_at: str, page_count: int = 1
) -> Upload:
    cursor = conn.execute(
        "INSERT INTO uploads(sha256, received_at, page_count, status) VALUES (?, ?, ?, 'received')",
        (sha256, received_at, page_count),
    )
    upload = get_upload(conn, int(cursor.lastrowid))
    assert upload is not None
    return upload


def get_upload(conn: sqlite3.Connection, upload_id: int) -> Upload | None:
    row = conn.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()
    return _row_to_upload(row) if row else None


def find_upload_by_hash(conn: sqlite3.Connection, sha256: str) -> Upload | None:
    row = conn.execute("SELECT * FROM uploads WHERE sha256 = ?", (sha256,)).fetchone()
    return _row_to_upload(row) if row else None


def set_upload_status(conn: sqlite3.Connection, upload_id: int, status: str) -> None:
    conn.execute("UPDATE uploads SET status = ? WHERE id = ?", (status, upload_id))


def reset_upload(
    conn: sqlite3.Connection, upload_id: int, *, received_at: str, page_count: int
) -> Upload:
    """Reuse a failed upload row so a retry does not defeat hash idempotency."""
    conn.execute(
        "UPDATE uploads SET received_at = ?, page_count = ?, status = 'received' WHERE id = ?",
        (received_at, page_count, upload_id),
    )
    upload = get_upload(conn, upload_id)
    assert upload is not None
    return upload


def create_proposal(
    conn: sqlite3.Connection, *, upload_id: int, ops_json: str, created_at: str
) -> Proposal:
    cursor = conn.execute(
        "INSERT INTO proposals(upload_id, ops_json, status, created_at)"
        " VALUES (?, ?, 'pending', ?)",
        (upload_id, ops_json, created_at),
    )
    proposal = get_proposal(conn, int(cursor.lastrowid))
    assert proposal is not None
    return proposal


def get_proposal(conn: sqlite3.Connection, proposal_id: int) -> Proposal | None:
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    return _row_to_proposal(row) if row else None


def find_pending_proposal_for_upload(conn: sqlite3.Connection, upload_id: int) -> Proposal | None:
    row = conn.execute(
        "SELECT * FROM proposals WHERE upload_id = ? AND status = 'pending'"
        " ORDER BY id DESC LIMIT 1",
        (upload_id,),
    ).fetchone()
    return _row_to_proposal(row) if row else None


def set_proposal_status(
    conn: sqlite3.Connection,
    proposal_id: int,
    status: str,
    resolved_at: str,
    *,
    expected: str = "pending",
) -> bool:
    """Atomically resolve a proposal only if it is still in ``expected`` state."""
    cursor = conn.execute(
        "UPDATE proposals SET status = ?, resolved_at = ? WHERE id = ? AND status = ?",
        (status, resolved_at, proposal_id, expected),
    )
    return cursor.rowcount == 1


def update_proposal_ops(
    conn: sqlite3.Connection, proposal_id: int, ops_json: str, *, expected: str = "pending"
) -> bool:
    """Replace the stored operations of a proposal that is still pending."""
    cursor = conn.execute(
        "UPDATE proposals SET ops_json = ? WHERE id = ? AND status = ?",
        (ops_json, proposal_id, expected),
    )
    return cursor.rowcount == 1


def count_open_tasks(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'open'").fetchone()
    return int(row[0])


def pending_proposals_before(conn: sqlite3.Connection, cutoff: str) -> list[Proposal]:
    rows = conn.execute(
        "SELECT * FROM proposals WHERE status = 'pending' AND created_at < ? ORDER BY id",
        (cutoff,),
    ).fetchall()
    return [_row_to_proposal(row) for row in rows]


def add_note(
    conn: sqlite3.Connection, *, body: str, created_at: str, upload_id: int | None
) -> None:
    conn.execute(
        "INSERT INTO notes(body, created_at, upload_id) VALUES (?, ?, ?)",
        (body, created_at, upload_id),
    )


def list_notes(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT body FROM notes ORDER BY id")]


# ------------------------------------------------------------------------ llm/cost


def record_llm_call(
    conn: sqlite3.Connection,
    *,
    purpose: str,
    model: str,
    ok: bool,
    created_at: str,
    slot: str = "",
    provider: str = "",
    structured_mode: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    latency_ms: int | None = None,
    error: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO llm_calls(purpose, slot, provider, model, structured_mode, input_tokens,
                              output_tokens, latency_ms, ok, error, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            purpose,
            slot,
            provider,
            model,
            structured_mode,
            input_tokens,
            output_tokens,
            latency_ms,
            int(ok),
            error,
            created_at,
        ),
    )


def count_llm_calls_since(conn: sqlite3.Connection, since: str) -> int:
    row = conn.execute("SELECT COUNT(*) FROM llm_calls WHERE created_at >= ?", (since,)).fetchone()
    return int(row[0])


def count_llm_errors_since(conn: sqlite3.Connection, since: str, error: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM llm_calls WHERE created_at >= ? AND ok = 0 AND error = ?",
        (since, error),
    ).fetchone()
    return int(row[0])


# ------------------------------------------------------------------- scheduled runs


def claim_scheduled_run(conn: sqlite3.Connection, kind: str, run_for: str, sent_at: str) -> bool:
    cursor = conn.execute(
        "INSERT OR IGNORE INTO scheduled_runs(kind, run_for, sent_at) VALUES (?, ?, ?)",
        (kind, run_for, sent_at),
    )
    return cursor.rowcount == 1


def has_scheduled_run(conn: sqlite3.Connection, kind: str, run_for: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM scheduled_runs WHERE kind = ? AND run_for = ?", (kind, run_for)
    ).fetchone()
    return row is not None


def release_scheduled_run(conn: sqlite3.Connection, kind: str, run_for: str) -> None:
    conn.execute("DELETE FROM scheduled_runs WHERE kind = ? AND run_for = ?", (kind, run_for))


# -------------------------------------------------------------------------- reports


def tasks_for_digest(conn: sqlite3.Connection, today: date) -> list[Task]:
    rows = conn.execute(
        """
        SELECT * FROM tasks
        WHERE status = 'open' AND due_date IS NOT NULL AND due_date <= ?
        ORDER BY due_date ASC, id ASC
        """,
        (_date_value(today),),
    ).fetchall()
    return [_row_to_task(row) for row in rows]


def tasks_completed_between(conn: sqlite3.Connection, start: str, end: str) -> list[Task]:
    rows = conn.execute(
        """
        SELECT * FROM tasks WHERE status = 'done' AND completed_at >= ? AND completed_at < ?
        ORDER BY completed_at ASC, id ASC
        """,
        (start, end),
    ).fetchall()
    return [_row_to_task(row) for row in rows]


def reschedule_events_between(
    conn: sqlite3.Connection, task_id: int, start: str, end: str
) -> list[tuple[str | None, str | None, str]]:
    rows = conn.execute(
        """
        SELECT old_value, new_value, source FROM task_events
        WHERE task_id = ? AND event_type = 'rescheduled' AND occurred_at >= ? AND occurred_at < ?
        ORDER BY occurred_at ASC, id ASC
        """,
        (task_id, start, end),
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


def reschedule_events(
    conn: sqlite3.Connection, task_id: int
) -> list[tuple[str | None, str | None, str]]:
    rows = conn.execute(
        """
        SELECT old_value, new_value, source FROM task_events
        WHERE task_id = ? AND event_type = 'rescheduled'
        ORDER BY occurred_at ASC, id ASC
        """,
        (task_id,),
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


def frequently_rescheduled(conn: sqlite3.Connection, threshold: int) -> list[Task]:
    rows = conn.execute(
        """
        SELECT * FROM tasks
        WHERE reschedule_count >= ? AND status != 'dropped'
        ORDER BY reschedule_count DESC, id ASC
        """,
        (threshold,),
    ).fetchall()
    return [_row_to_task(row) for row in rows]


def export_rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    if table not in {"tasks", "task_events"}:
        raise ValueError(f"unsupported export table: {table}")
    return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]

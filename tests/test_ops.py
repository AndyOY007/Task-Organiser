from __future__ import annotations

from datetime import UTC, date, datetime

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
from taskscribe.core.repo import create_task, get_proposal, get_task, list_notes

TODAY = date(2026, 1, 5)
NOW = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def _recording_sink(sink):
    return EventDispatcher([sink])


def test_hallucinated_task_id_becomes_ambiguity(conn, clock):
    result = validate_operations(
        [CompleteTask(task_id=999, evidence="✓", source_text="✓ task")], [], TODAY
    )
    assert result == [
        FlagAmbiguous(
            source_text="✓ task",
            reason="unknown task id",
            candidate_task_ids=[999],
            intended="complete_task",
        )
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
        "possible duplicate of #3",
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


def test_unknown_task_id_at_apply_is_skipped_not_fatal(conn, clock):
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
    result = apply_proposal(conn, proposal_id, clock=clock)
    assert result.applied and len(result.skipped) == 1
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    assert get_proposal(conn, proposal_id).status == "applied"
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


def test_stale_proposal_skips_closed_tasks_and_still_resolves(conn, clock):
    """Regression: a task closed between proposal and confirm must not wedge the proposal."""
    from datetime import date

    from taskscribe.core import repo
    from taskscribe.core.models import CompleteTask, CreateTask
    from taskscribe.core.ops import apply_proposal, complete_task_command, store_proposal

    with tx(conn):
        task, _ = repo.create_task(
            conn,
            title="stale",
            now=clock.now().isoformat(),
            due_date=date(2099, 1, 1),
            due_date_source="explicit",
            source="command",
        )
    _, pid = store_proposal(
        conn,
        sha256="stale",
        operations=[
            CompleteTask(task_id=task.id, evidence="tick", source_text="stale"),
            CreateTask(title="fresh", due_date=date(2099, 1, 2), source_text="fresh"),
        ],
        clock=clock,
    )
    complete_task_command(conn, task.id, clock=clock)
    result = apply_proposal(conn, pid, clock=clock)
    assert result.applied and len(result.skipped) == 1
    assert repo.get_proposal(conn, pid).status == "applied"
    assert [t.title for t in repo.list_open_tasks(conn)] == ["fresh"]
    assert apply_proposal(conn, pid, clock=clock).applied is False


# ------------------------------------------------------------------ flag resolution


def _proposal_with(conn, clock, operations, sha="flags"):
    _, pid = store_proposal(conn, sha256=sha, operations=operations, clock=clock)
    return pid


def _task_in(conn, title="Call the dentist"):
    with tx(conn):
        task, _ = create_task(conn, title=title, now=NOW.isoformat())
    return task


def _flag(**kw):
    base = dict(source_text="call dentist -> fri", reason="x", candidate_task_ids=[])
    return FlagAmbiguous(**{**base, **kw})


def test_resolving_a_flag_to_a_candidate_restores_the_intended_reschedule(conn, clock):
    from taskscribe.core.ops import proposal_operations, resolve_flag

    task = _task_in(conn)
    flag = _flag(
        candidate_task_ids=[task.id], intended="reschedule_task", intended_due_date=date(2026, 1, 9)
    )
    pid = _proposal_with(conn, clock, [flag])
    resolved = resolve_flag(
        conn, pid, 0, f"task:{task.id}", today=TODAY, working_days={0, 1, 2, 3, 4}
    )
    assert resolved[0] == RescheduleTask(
        task_id=task.id, new_due_date=date(2026, 1, 9), source_text="call dentist -> fri"
    )
    assert proposal_operations(conn, pid) == resolved  # stored in place, same position
    apply_proposal(conn, pid, clock=clock)
    assert get_task(conn, task.id).due_date == date(2026, 1, 9)


def test_resolving_with_a_candidate_for_a_complete_flag_completes_it(conn, clock):
    from taskscribe.core.ops import resolve_flag

    task = _task_in(conn)
    flag = _flag(candidate_task_ids=[task.id], intended="complete_task")
    pid = _proposal_with(conn, clock, [flag])
    resolved = resolve_flag(conn, pid, 0, f"task:{task.id}", today=TODAY, working_days={0})
    assert isinstance(resolved[0], CompleteTask) and resolved[0].task_id == task.id


def test_same_as_candidate_for_an_undated_duplicate_changes_nothing(conn, clock):
    from taskscribe.core.ops import resolve_flag

    task = _task_in(conn)
    flag = _flag(
        candidate_task_ids=[task.id], intended="create_task", intended_title="Call dentist"
    )
    pid = _proposal_with(conn, clock, [flag])
    resolved = resolve_flag(
        conn, pid, 0, f"task:{task.id}", today=TODAY, working_days={0, 1, 2, 3, 4}
    )
    assert isinstance(resolved[0], FlagAmbiguous) and resolved[0].resolved == "ignored"
    result = apply_proposal(conn, pid, clock=clock)
    assert result.events == []


def test_create_as_new_uses_the_intended_title_and_infers_a_working_day(conn, clock):
    from taskscribe.core.ops import resolve_flag

    flag = _flag(source_text="raw line", intended="create_task", intended_title="Call the dentist")
    pid = _proposal_with(conn, clock, [flag])
    resolved = resolve_flag(conn, pid, 0, "new", today=TODAY, working_days={0, 1, 2, 3, 4})
    assert isinstance(resolved[0], CreateTask)
    assert resolved[0].title == "Call the dentist"
    assert resolved[0].due_date == date(2026, 1, 6)  # next working day, computed by code
    assert resolved[0].due_date_source == "inferred"


def test_ignore_keeps_the_position_so_other_buttons_stay_valid(conn, clock):
    from taskscribe.core.ops import resolve_flag

    ops = [_flag(source_text="a"), _flag(source_text="b")]
    pid = _proposal_with(conn, clock, ops)
    resolved = resolve_flag(conn, pid, 0, "ignore", today=TODAY, working_days={0})
    assert len(resolved) == 2 and resolved[0].resolved == "ignored" and resolved[1].resolved is None


def test_a_flag_cannot_be_resolved_twice_or_with_a_foreign_candidate(conn, clock):
    from taskscribe.core.ops import resolve_flag

    task = _task_in(conn)
    pid = _proposal_with(conn, clock, [_flag(candidate_task_ids=[task.id])])
    assert resolve_flag(conn, pid, 0, "task:999", today=TODAY, working_days={0}) is None
    assert resolve_flag(conn, pid, 5, "ignore", today=TODAY, working_days={0}) is None
    assert resolve_flag(conn, pid, 0, "ignore", today=TODAY, working_days={0}) is not None
    assert resolve_flag(conn, pid, 0, "ignore", today=TODAY, working_days={0}) is None


def test_flags_cannot_be_resolved_after_the_proposal_is_applied(conn, clock):
    from taskscribe.core.ops import resolve_flag

    pid = _proposal_with(conn, clock, [_flag()])
    apply_proposal(conn, pid, clock=clock)
    assert resolve_flag(conn, pid, 0, "ignore", today=TODAY, working_days={0}) is None


# ------------------------------------------------------------------- mass change


def test_mass_change_needs_an_extra_confirmation_and_changes_nothing_until_then(conn, clock):
    tasks = [_task_in(conn, f"Task {n}") for n in range(4)]
    ops = [CompleteTask(task_id=t.id, evidence="x", source_text=f"x {t.title}") for t in tasks[:3]]
    pid = _proposal_with(conn, clock, ops, sha="mass")
    first = apply_proposal(conn, pid, clock=clock, mass_change_fraction=0.5)
    assert first.needs_mass_confirmation and not first.applied and first.events == []
    assert get_proposal(conn, pid).status == "pending"
    assert all(get_task(conn, t.id).status == "open" for t in tasks)

    second = apply_proposal(conn, pid, clock=clock, mass_change_fraction=0.5, mass_confirmed=True)
    assert second.applied and len(second.events) == 3
    assert (
        apply_proposal(
            conn, pid, clock=clock, mass_change_fraction=0.5, mass_confirmed=True
        ).applied
        is False
    )


def test_small_proposals_apply_with_one_confirmation(conn, clock):
    tasks = [_task_in(conn, f"Task {n}") for n in range(4)]
    pid = _proposal_with(
        conn,
        clock,
        [CompleteTask(task_id=tasks[0].id, evidence="x", source_text="x Task 0")],
        "small",
    )
    assert apply_proposal(conn, pid, clock=clock, mass_change_fraction=0.5).applied

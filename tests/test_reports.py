from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from taskscribe.core.db import transaction
from taskscribe.core.ops import complete_task_command, move_task_command
from taskscribe.core.repo import create_task
from taskscribe.core.reports import (
    build_digest,
    build_weekly_report,
    render_digest,
    render_weekly_report,
    week_bounds_utc,
    week_start_for,
)

NOW = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def test_digest_splits_today_and_overdue(conn):
    with transaction(conn):
        create_task(conn, title="Today", now=NOW.isoformat(), due_date=date(2026, 1, 5))
        create_task(conn, title="Overdue", now=NOW.isoformat(), due_date=date(2026, 1, 4))
        create_task(conn, title="Later", now=NOW.isoformat(), due_date=date(2026, 2, 1))
    digest = build_digest(conn, date(2026, 1, 5))
    assert [task.title for task in digest.due_today] == ["Today"]
    assert [task.title for task in digest.overdue] == ["Overdue"]
    rendered = render_digest(digest)
    assert "#1 Today" in rendered and "#2 Overdue" in rendered
    assert "Later" not in rendered


def test_weekly_report_numbers_match_sql(conn, clock):

    with transaction(conn):
        first, _ = create_task(conn, title="Finished", now=NOW.isoformat())
        second, _ = create_task(conn, title="Open", now=NOW.isoformat(), due_date=date(2026, 1, 4))
        third, _ = create_task(
            conn, title="Moved a lot", now=NOW.isoformat(), due_date=date(2026, 1, 6)
        )
    complete_task_command(conn, first.id, clock=clock)
    for day in (7, 8):
        move_task_command(conn, third.id, date(2026, 1, day), clock=clock)
    start, end = week_bounds_utc(date(2026, 1, 5), ZoneInfo("UTC"))
    report = build_weekly_report(
        conn, date(2026, 1, 5), tz=ZoneInfo("UTC"), threshold=2, today=date(2026, 1, 8)
    )
    direct_completed = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE status='done' AND completed_at >= ? AND completed_at < ?",
        (start, end),
    ).fetchone()[0]
    direct_rescheduled = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE reschedule_count >= 2"
    ).fetchone()[0]
    direct_open = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='open'").fetchone()[0]
    assert len(report.completed) == direct_completed == 1
    assert len(report.frequent) == direct_rescheduled == 1
    assert len(report.open_tasks) == direct_open == 2
    rendered = render_weekly_report(report)
    assert "Completed this week: 1" in rendered
    assert "Still open: 2" in rendered
    assert "Rescheduled at least 2 times: 1" in rendered
    assert "OVERDUE" in rendered
    assert "2026-01-07 -> 2026-01-08" in rendered
    assert second.id == 2


def test_week_start_uses_configured_day():
    assert week_start_for(date(2026, 1, 8), "monday") == date(2026, 1, 5)
    assert week_start_for(date(2026, 1, 8), "sunday") == date(2026, 1, 4)


def test_week_bounds_convert_to_utc():
    start, end = week_bounds_utc(date(2026, 1, 5), ZoneInfo("Etc/GMT-2"))
    assert start == "2026-01-04T22:00:00+00:00"
    assert datetime.fromisoformat(end) - datetime.fromisoformat(start) == timedelta(days=7)

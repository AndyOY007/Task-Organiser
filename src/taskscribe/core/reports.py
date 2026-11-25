"""Digest and weekly report queries (via repo) plus deterministic rendering."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from taskscribe.core.models import Task
from taskscribe.core.repo import (
    frequently_rescheduled,
    list_open_tasks,
    reschedule_events,
    tasks_completed_between,
    tasks_for_digest,
)


@dataclass
class Digest:
    today: date
    due_today: list[Task]
    overdue: list[Task]


@dataclass
class FrequentReschedule:
    task: Task
    moves: list[tuple[str | None, str | None]]


@dataclass
class WeeklyReport:
    week_start: date
    completed: list[Task]
    open_tasks: list[Task]
    frequent: list[FrequentReschedule]
    threshold: int


def week_start_for(day: date, configured_weekday: str) -> date:
    """Most recent configured weekday, including today."""
    names = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    target = names.index(configured_weekday.lower())
    return day - timedelta(days=(day.weekday() - target) % 7)


def build_digest(conn: sqlite3.Connection, today: date) -> Digest:
    tasks = tasks_for_digest(conn, today)
    return Digest(
        today=today,
        due_today=[task for task in tasks if task.due_date == today],
        overdue=[task for task in tasks if task.due_date is not None and task.due_date < today],
    )


def render_digest(digest: Digest) -> str:
    lines = [f"Today's tasks ({digest.today.isoformat()})", ""]
    lines.append("Due today:" if digest.due_today else "Due today: none")
    lines.extend(f"- #{task.id} {task.title}" for task in digest.due_today)
    lines.append("")
    lines.append("Overdue:" if digest.overdue else "Overdue: none")
    lines.extend(
        f"- #{task.id} {task.title} (was due {task.due_date.isoformat()})"
        for task in digest.overdue
    )
    return "\n".join(lines)


def week_bounds_utc(week_start: date, tz: tzinfo) -> tuple[str, str]:
    """Return UTC ISO bounds for a local week [start, start+7 days)."""
    start = datetime.combine(week_start, time.min, tzinfo=tz).astimezone(UTC)
    end = (datetime.combine(week_start, time.min, tzinfo=tz) + timedelta(days=7)).astimezone(UTC)
    return start.isoformat(), end.isoformat()


def build_weekly_report(
    conn: sqlite3.Connection,
    week_start: date,
    *,
    tz: tzinfo,
    threshold: int,
    today: date | None = None,
) -> WeeklyReport:
    start, end = week_bounds_utc(week_start, tz)
    frequent: list[FrequentReschedule] = []
    for task in frequently_rescheduled(conn, threshold):
        moves = [(old, new) for old, new, _ in reschedule_events(conn, task.id)]
        frequent.append(FrequentReschedule(task=task, moves=moves))
    return WeeklyReport(
        week_start=week_start,
        completed=tasks_completed_between(conn, start, end),
        open_tasks=list_open_tasks(conn, today or week_start),
        frequent=frequent,
        threshold=threshold,
    )


def render_weekly_report(report: WeeklyReport) -> str:
    lines = [f"Weekly report (week starting {report.week_start.isoformat()})", ""]
    lines.append(f"Completed this week: {len(report.completed)}")
    lines.extend(
        f"- #{task.id} {task.title} ({task.completed_at.date().isoformat()})"
        if task.completed_at
        else f"- #{task.id} {task.title}"
        for task in report.completed
    )
    lines.append("")
    lines.append(f"Still open: {len(report.open_tasks)}")
    for task in report.open_tasks:
        suffix = " (no date)" if task.due_date is None else f" (due {task.due_date.isoformat()})"
        if task.due_date is not None and task.due_date < report.week_start:
            suffix += " OVERDUE"
        lines.append(f"- #{task.id} {task.title}{suffix}")
    lines.append("")
    lines.append(f"Rescheduled at least {report.threshold} times: {len(report.frequent)}")
    for item in report.frequent:
        moves = "; ".join(f"{old or 'none'} -> {new}" for old, new in item.moves)
        lines.append(
            f"- #{item.task.id} {item.task.title}: {item.task.reschedule_count} times ({moves})"
        )
    return "\n".join(lines)

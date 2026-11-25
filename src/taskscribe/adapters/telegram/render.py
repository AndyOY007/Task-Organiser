"""HTML-safe message rendering for Telegram. Task text is always untrusted."""

from __future__ import annotations

import html
from collections.abc import Sequence

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from taskscribe.core.models import (
    AddNote,
    CompleteTask,
    CreateTask,
    FlagAmbiguous,
    Operation,
    RescheduleTask,
    Task,
)
from taskscribe.core.reports import Digest, WeeklyReport, render_weekly_report

MAX_MESSAGE_CHARS = 3800
MAX_LINE_CHARS = 240


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def flat(value: object, limit: int = MAX_LINE_CHARS) -> str:
    """One-line, length-capped text, safe for HTML parse mode."""
    text = str(value).replace("\r", " ").replace("\n", " ⏎ ")
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return esc(text)


def paginate(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Split on line boundaries so inline HTML tags are never cut in half."""
    pages: list[str] = []
    current: list[str] = []
    for line in text.splitlines() or [""]:
        if len(line) > limit:
            line = line[: limit - 1] + "…"
        candidate = "\n".join([*current, line])
        if current and len(candidate) > limit:
            pages.append("\n".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        pages.append("\n".join(current))
    return pages or [""]


def _due(task: Task) -> str:
    return task.due_date.isoformat() if task.due_date else "no date"


def render_help() -> str:
    return (
        "<b>taskscribe</b>\n\n"
        "/start, /help — this message\n"
        "/today — tasks due today and overdue\n"
        "/open — all open tasks with IDs\n"
        "/done &lt;id&gt; — mark a task done\n"
        "/move &lt;id&gt; &lt;date&gt; — ISO date, today, tomorrow or a weekday\n"
        "/drop &lt;id&gt; — drop a task\n"
        "/report — this week's report\n\n"
        "Send a photo of your notes to propose changes."
    )


def render_diff(operations: Sequence[Operation], proposal_id: int) -> str:
    lines = [f"<b>Proposal #{proposal_id}</b>", ""]
    if not operations:
        lines.append("No operations were found on the page.")
    for number, operation in enumerate(operations, 1):
        source = flat(operation.source_text, 120)
        if isinstance(operation, CreateTask):
            due = operation.due_date.isoformat() if operation.due_date else "no date"
            lines.append(
                f"{number}. <b>create_task</b> — {flat(operation.title, 120)} "
                f"({operation.kind}, {due}, {operation.due_date_source})\n"
                f"   from: {source}"
            )
        elif isinstance(operation, CompleteTask):
            lines.append(
                f"{number}. <b>complete_task</b> — #{operation.task_id}, "
                f"evidence={flat(operation.evidence, 80)}\n   from: {source}"
            )
        elif isinstance(operation, RescheduleTask):
            lines.append(
                f"{number}. <b>reschedule_task</b> — #{operation.task_id} → "
                f"{operation.new_due_date.isoformat()}\n   from: {source}"
            )
        elif isinstance(operation, AddNote):
            lines.append(
                f"{number}. <b>add_note</b> — {flat(operation.body, 120)}\n   from: {source}"
            )
        elif isinstance(operation, FlagAmbiguous):
            ids = ", ".join(f"#{item}" for item in operation.candidate_task_ids) or "none"
            lines.append(
                f"{number}. <b>flag_ambiguous</b> — {flat(operation.reason, 100)} "
                f"(candidates: {ids})\n   from: {source}"
            )
    lines += ["", "Confirm to apply all operations, or cancel to discard them."]
    return "\n".join(lines)


def render_open_tasks(tasks: Sequence[Task]) -> str:
    lines = ["<b>Open tasks</b>", ""]
    if not tasks:
        lines.append("(none)")
    for task in tasks:
        lines.append(f"#{task.id} — {flat(task.title)} ({_due(task)})")
    return "\n".join(lines)


def render_today(digest: Digest) -> str:
    lines = [f"<b>Today's tasks ({digest.today.isoformat()})</b>", ""]
    lines.append("<b>Due today</b>")
    lines.extend(f"#{task.id} — {flat(task.title)}" for task in digest.due_today)
    if not digest.due_today:
        lines.append("(none)")
    lines += ["", "<b>Overdue</b>"]
    for task in digest.overdue:
        lines.append(f"#{task.id} — {flat(task.title)} (was due {_due(task)})")
    if not digest.overdue:
        lines.append("(none)")
    return "\n".join(lines)


def digest_keyboard(tasks: Sequence[Task]) -> InlineKeyboardMarkup | None:
    rows = [
        [
            InlineKeyboardButton(f"Done #{task.id}", callback_data=f"d:done:{task.id}"),
            InlineKeyboardButton(f"Tomorrow #{task.id}", callback_data=f"d:tmr:{task.id}"),
        ]
        for task in tasks
    ]
    return InlineKeyboardMarkup(rows) if rows else None


def render_report(report: WeeklyReport) -> str:
    """Reports are plain text; core owns the deterministic numbers section."""
    return render_weekly_report(report)

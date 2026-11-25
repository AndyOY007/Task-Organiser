"""In-process digest, weekly report and proposal-expiry jobs."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from logging import getLogger
from pathlib import Path
from typing import Any, Protocol

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from taskscribe.adapters.llm.narrative import Narrator
from taskscribe.adapters.telegram.render import digest_keyboard, render_today
from taskscribe.config import WEEKDAYS, Settings
from taskscribe.core.clock import Clock
from taskscribe.core.db import migrate, transaction
from taskscribe.core.ops import expire_proposals
from taskscribe.core.repo import (
    claim_scheduled_run,
    has_scheduled_run,
    release_scheduled_run,
)
from taskscribe.core.reports import (
    build_digest,
    build_weekly_report,
    render_weekly_report,
    week_start_for,
)

logger = getLogger(__name__)


class MessageSender(Protocol):
    """Scheduler-facing subset of the Telegram bot."""

    async def send_message(
        self, text: str, *, parse_mode: str | None = None, reply_markup: Any | None = None
    ) -> None: ...

    async def send_document(self, path: Path, *, caption: str | None = None) -> None: ...


@dataclass
class SchedulerDeps:
    settings: Settings
    clock: Clock
    connect: Callable[[], sqlite3.Connection]
    sender: MessageSender
    narrator_factory: Callable[[sqlite3.Connection], Narrator] | None = None


def save_report(reports_dir: Path, filename: str, text: str) -> Path:
    """Write a generated report; the caller supplies a date-only filename."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / filename
    path.write_text(text, encoding="utf-8")
    return path


def _claim(conn: sqlite3.Connection, kind: str, run_for: str, sent_at: str) -> bool:
    with transaction(conn):
        return claim_scheduled_run(conn, kind, run_for, sent_at)


def _release(deps: SchedulerDeps, kind: str, run_for: str) -> None:
    with closing(deps.connect()) as conn:
        migrate(conn)
        with transaction(conn):
            release_scheduled_run(conn, kind, run_for)


def _has_run(deps: SchedulerDeps, kind: str, run_for: str) -> bool:
    with closing(deps.connect()) as conn:
        migrate(conn)
        return has_scheduled_run(conn, kind, run_for)


async def deliver_digest(deps: SchedulerDeps, *, today: date | None = None) -> bool:
    """Send today's digest at most once."""
    day = today or deps.clock.today(deps.settings.tz)
    run_for = day.isoformat()
    with closing(deps.connect()) as conn:
        migrate(conn)
        if not _claim(conn, "digest", run_for, deps.clock.now().isoformat()):
            return False
    try:
        with closing(deps.connect()) as conn:
            migrate(conn)
            digest = build_digest(conn, day)
        markup = digest_keyboard([*digest.due_today, *digest.overdue])
        await deps.sender.send_message(render_today(digest), parse_mode="HTML", reply_markup=markup)
    except Exception:
        _release(deps, "digest", run_for)
        raise
    return True


async def deliver_weekly_report(
    deps: SchedulerDeps,
    *,
    today: date | None = None,
    week_start: date | None = None,
) -> bool:
    """Build, save and send one weekly report; LLM prose never changes the figures."""
    day = today or deps.clock.today(deps.settings.tz)
    start = week_start or week_start_for(day, deps.settings.weekly_report_day)
    run_for = start.isoformat()
    with closing(deps.connect()) as conn:
        migrate(conn)
        if not _claim(conn, "weekly_report", run_for, deps.clock.now().isoformat()):
            return False
    try:
        with closing(deps.connect()) as conn:
            migrate(conn)
            report = build_weekly_report(
                conn,
                start,
                tz=deps.settings.tz,
                threshold=deps.settings.report_reschedule_threshold,
                today=day,
            )
        numbers = render_weekly_report(report)
        text = numbers
        if deps.settings.report_narrative:
            if deps.narrator_factory is None:
                raise RuntimeError("REPORT_NARRATIVE=true but no narrator is configured")
            with closing(deps.connect()) as conn:
                migrate(conn)
                narrative = await deps.narrator_factory(conn).narrate(numbers)
            if narrative:
                text = (
                    f"{numbers}\n\nNarrative (generated; the figures above are authoritative):\n"
                    f"{narrative}"
                )
        path = save_report(deps.settings.reports_dir, f"weekly-{run_for}.md", text)
        await deps.sender.send_document(path, caption=f"Weekly report (week starting {run_for})")
    except Exception:
        _release(deps, "weekly_report", run_for)
        raise
    return True


async def expire_and_notify(deps: SchedulerDeps) -> list[int]:
    """Expire stale proposals and tell the user which ones were discarded."""
    cutoff = (deps.clock.now() - timedelta(hours=deps.settings.proposal_ttl_hours)).isoformat()
    with closing(deps.connect()) as conn:
        migrate(conn)
        expired = expire_proposals(conn, cutoff=cutoff, clock=deps.clock)
    for proposal_id in expired:
        await deps.sender.send_message(
            f"Proposal #{proposal_id} expired and was not applied.", parse_mode=None
        )
    return expired


async def catch_up(deps: SchedulerDeps) -> None:
    """Send scheduled items whose moment has already passed today."""
    today = deps.clock.today(deps.settings.tz)
    now_local = deps.clock.now().astimezone(deps.settings.tz)
    try:
        if now_local.time() >= deps.settings.digest_time and not _has_run(
            deps, "digest", today.isoformat()
        ):
            await deliver_digest(deps, today=today)
    except Exception as exc:
        logger.error("digest catch-up failed: %s", type(exc).__name__)
    try:
        if (
            WEEKDAYS[today.weekday()] == deps.settings.weekly_report_day
            and now_local.time() >= deps.settings.weekly_report_time
        ):
            start = week_start_for(today, deps.settings.weekly_report_day)
            if not _has_run(deps, "weekly_report", start.isoformat()):
                await deliver_weekly_report(deps, today=today, week_start=start)
    except Exception as exc:
        logger.error("weekly report catch-up failed: %s", type(exc).__name__)
    try:
        await expire_and_notify(deps)
    except Exception as exc:
        logger.error("proposal expiry check failed: %s", type(exc).__name__)


def build_scheduler(deps: SchedulerDeps) -> AsyncIOScheduler:
    """Create jobs with local-time cron triggers; the caller starts them."""
    scheduler = AsyncIOScheduler()
    common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 900}
    scheduler.add_job(
        deliver_digest,
        CronTrigger(
            hour=deps.settings.digest_time.hour,
            minute=deps.settings.digest_time.minute,
            second=0,
            timezone=deps.settings.tz,
        ),
        args=[deps],
        id="digest",
        **common,
    )
    scheduler.add_job(
        deliver_weekly_report,
        CronTrigger(
            day_of_week=WEEKDAYS.index(deps.settings.weekly_report_day),
            hour=deps.settings.weekly_report_time.hour,
            minute=deps.settings.weekly_report_time.minute,
            second=0,
            timezone=deps.settings.tz,
        ),
        args=[deps],
        id="weekly_report",
        **common,
    )
    scheduler.add_job(
        expire_and_notify,
        IntervalTrigger(minutes=15),
        args=[deps],
        id="proposal_expiry",
        **common,
    )
    return scheduler


async def start_scheduler(deps: SchedulerDeps) -> AsyncIOScheduler:
    """Catch up first, then start periodic delivery."""
    await catch_up(deps)
    scheduler = build_scheduler(deps)
    scheduler.start()
    return scheduler

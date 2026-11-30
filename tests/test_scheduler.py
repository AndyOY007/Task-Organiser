from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from taskscribe.adapters.llm.narrative import Narrator
from taskscribe.config import Settings
from taskscribe.core.clock import FakeClock
from taskscribe.core.db import transaction
from taskscribe.core.models import AddNote
from taskscribe.core.ops import cancel_proposal, store_proposal
from taskscribe.core.repo import complete_task, create_task, get_proposal, move_due_date
from taskscribe.core.reports import build_weekly_report, render_weekly_report
from taskscribe.scheduler import (
    SchedulerDeps,
    build_scheduler,
    catch_up,
    deliver_digest,
    deliver_weekly_report,
    expire_and_notify,
)

ALLOWED_ID = 123


class ConnectionProxy:
    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self) -> None:
        pass


class FakeSender:
    def __init__(self, *, fail: bool = False) -> None:
        self.messages: list[dict] = []
        self.documents: list[dict] = []
        self.fail = fail

    async def send_message(
        self, text: str, *, parse_mode: str | None = None, reply_markup: object | None = None
    ) -> None:
        if self.fail:
            raise RuntimeError("telegram unavailable")
        self.messages.append({"text": text, "parse_mode": parse_mode, "reply_markup": reply_markup})

    async def send_document(self, path: Path, *, caption: str | None = None) -> None:
        if self.fail:
            raise RuntimeError("telegram unavailable")
        self.documents.append({"text": path.read_text(encoding="utf-8"), "caption": caption})


class StaticNarrator(Narrator):
    async def narrate(self, numbers: str) -> str:
        return "A calm summary."


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        database_path=tmp_path / "scheduler.sqlite3",
        timezone="UTC",
        reports_dir=tmp_path / "reports",
        allowed_telegram_user_ids=str(ALLOWED_ID),
        extractor_provider="fake",
    )


@pytest.fixture
def deps(conn, settings):
    return SchedulerDeps(
        settings=settings,
        clock=FakeClock(datetime(2026, 1, 5, 10, 0, tzinfo=UTC)),
        connect=lambda: ConnectionProxy(conn),
        sender=FakeSender(),
    )


def _has_run(conn, kind: str, run_for: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM scheduled_runs WHERE kind = ? AND run_for = ?", (kind, run_for)
    ).fetchone()
    return row is not None


def test_digest_is_sent_once_with_buttons(conn, deps):
    with transaction(conn):
        create_task(
            conn,
            title="Due today",
            now="2026-01-05T08:00:00+00:00",
            due_date=datetime(2026, 1, 5).date(),
        )
        create_task(
            conn,
            title="Overdue",
            now="2026-01-05T08:00:00+00:00",
            due_date=datetime(2026, 1, 4).date(),
        )
    assert asyncio.run(deliver_digest(deps))
    assert not asyncio.run(deliver_digest(deps))
    assert len(deps.sender.messages) == 1
    message = deps.sender.messages[0]
    assert message["parse_mode"] == "HTML"
    assert "Due today" in message["text"]
    assert "Overdue" in message["text"]
    assert len(message["reply_markup"].inline_keyboard) == 2
    assert _has_run(conn, "digest", "2026-01-05")


def test_digest_claim_is_released_when_delivery_fails(conn, deps):
    deps.sender.fail = True
    with pytest.raises(RuntimeError, match="telegram unavailable"):
        asyncio.run(deliver_digest(deps))
    assert not _has_run(conn, "digest", "2026-01-05")
    deps.sender.fail = False
    assert asyncio.run(deliver_digest(deps))
    assert _has_run(conn, "digest", "2026-01-05")


def test_weekly_report_numbers_match_direct_sql_counts(conn, deps):
    today = datetime(2026, 1, 5).date()
    with transaction(conn):
        done, _ = create_task(conn, title="Finished", now="2026-01-05T08:00:00+00:00")
        complete_task(conn, done.id, now="2026-01-05T08:30:00+00:00")
        source, _ = create_task(
            conn,
            title="Moved twice",
            now="2026-01-05T08:00:00+00:00",
            due_date=datetime(2026, 1, 1).date(),
        )
        move_due_date(conn, source.id, datetime(2026, 1, 2).date(), now="2026-01-05T08:31:00+00:00")
        move_due_date(conn, source.id, datetime(2026, 1, 3).date(), now="2026-01-05T08:32:00+00:00")
        create_task(conn, title="Still open", now="2026-01-05T08:00:00+00:00")

    assert asyncio.run(deliver_weekly_report(deps, today=today))
    text = deps.sender.documents[0]["text"]
    completed = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE status='done' AND completed_at >= ?",
        ("2026-01-05T00:00:00+00:00",),
    ).fetchone()[0]
    open_count = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='open'").fetchone()[0]
    frequent = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE reschedule_count >= 2 AND status != 'dropped'"
    ).fetchone()[0]
    assert f"Completed this week: {completed}" in text
    assert f"Still open: {open_count}" in text
    assert f"Rescheduled at least 2 times: {frequent}" in text
    assert "Moved twice: 2 times" in text
    assert (deps.settings.reports_dir / "weekly-2026-01-05.md").exists()
    assert not asyncio.run(deliver_weekly_report(deps, today=today))


def test_narrative_is_added_after_the_unchanged_numbers(conn, deps):
    today = datetime(2026, 1, 5).date()
    deps.settings.report_narrative = True
    deps.narrator_factory = lambda _: StaticNarrator()
    report = build_weekly_report(
        conn,
        today,
        tz=deps.settings.tz,
        threshold=deps.settings.report_reschedule_threshold,
        today=today,
    )
    numbers = render_weekly_report(report)

    assert asyncio.run(deliver_weekly_report(deps, today=today, week_start=today))
    text = deps.sender.documents[0]["text"]
    assert text.startswith(numbers)
    assert "A calm summary." in text
    assert "figures above are authoritative" in text


def test_weekly_claim_is_released_when_narration_fails(conn, deps):
    class FailingNarrator:
        async def narrate(self, numbers: str) -> str:
            raise RuntimeError("narrator unavailable")

    deps.settings.report_narrative = True
    deps.narrator_factory = lambda _: FailingNarrator()
    today = datetime(2026, 1, 5).date()
    with pytest.raises(RuntimeError, match="narrator unavailable"):
        asyncio.run(deliver_weekly_report(deps, today=today, week_start=today))
    assert not _has_run(conn, "weekly_report", "2026-01-05")


def test_catch_up_sends_missing_items_once(conn, deps):
    assert asyncio.run(catch_up(deps)) is None
    assert len(deps.sender.messages) == 1
    assert len(deps.sender.documents) == 1
    assert _has_run(conn, "digest", "2026-01-05")
    assert _has_run(conn, "weekly_report", "2026-01-05")
    asyncio.run(catch_up(deps))
    assert len(deps.sender.messages) == 1
    assert len(deps.sender.documents) == 1


def test_catch_up_ignores_future_schedule_times(deps):
    deps.clock.set(datetime(2026, 1, 5, 7, 59, tzinfo=UTC))
    asyncio.run(catch_up(deps))
    assert deps.sender.messages == []
    assert deps.sender.documents == []


def test_expired_proposals_are_reported_once(conn, deps):
    _, proposal_id = store_proposal(
        conn,
        sha256="expiry",
        operations=[AddNote(body="note", source_text="note")],
        clock=FakeClock(datetime(2026, 1, 5, 8, 0, tzinfo=UTC)),
    )
    deps.clock.set(datetime(2026, 1, 6, 10, 0, tzinfo=UTC))
    assert asyncio.run(expire_and_notify(deps)) == [proposal_id]
    assert get_proposal(conn, proposal_id).status == "expired"
    assert f"Proposal #{proposal_id} expired" in deps.sender.messages[0]["text"]
    assert asyncio.run(expire_and_notify(deps)) == []
    assert len(deps.sender.messages) == 1


def test_cancelled_proposals_are_not_expired_again(conn, deps):
    _, proposal_id = store_proposal(
        conn,
        sha256="cancelled-expiry",
        operations=[AddNote(body="note", source_text="note")],
        clock=FakeClock(datetime(2026, 1, 5, 8, 0, tzinfo=UTC)),
    )
    cancel_proposal(conn, proposal_id, clock=FakeClock(datetime(2026, 1, 5, 8, 1, tzinfo=UTC)))
    assert asyncio.run(expire_and_notify(deps)) == []


def test_jobs_use_configured_local_times(deps):
    scheduler = build_scheduler(deps)
    jobs = {job.id: job for job in scheduler.get_jobs()}
    now = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
    assert jobs["digest"].trigger.get_next_fire_time(None, now).hour == 8
    weekly_next = jobs["weekly_report"].trigger.get_next_fire_time(None, now)
    assert weekly_next.weekday() == 0
    assert weekly_next.hour == 9
    assert jobs["proposal_expiry"].trigger.interval.total_seconds() == 900

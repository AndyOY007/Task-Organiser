from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from taskscribe.core.clock import FakeClock, SystemClock


def test_system_clock_is_utc():
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_fake_clock_converts_today_to_configured_timezone():
    clock = FakeClock(datetime(2026, 1, 5, 23, 30, tzinfo=UTC))
    assert clock.today(ZoneInfo("UTC")) == datetime(2026, 1, 5).date()
    assert clock.today(ZoneInfo("Etc/GMT-2")) == datetime(2026, 1, 6).date()
    clock.advance(timedelta(minutes=30))
    assert clock.now() == datetime(2026, 1, 6, tzinfo=UTC)

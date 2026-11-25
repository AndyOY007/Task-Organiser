"""Injectable clock. Every current time and date in the domain comes from here."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current UTC time, timezone-aware."""

    def today(self, tz: tzinfo) -> date:
        """Return today's date in the configured timezone."""


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def today(self, tz: tzinfo) -> date:
        return datetime.now(tz).date()


@dataclass
class FakeClock:
    """A deterministic clock for tests; set()/advance() keep UTC internally."""

    current: datetime = field(default_factory=lambda: datetime(2026, 1, 5, 8, 0, tzinfo=UTC))

    def now(self) -> datetime:
        return self.current

    def today(self, tz: tzinfo) -> date:
        return self.current.astimezone(tz).date()

    def set(self, value: datetime) -> None:
        if value.tzinfo is None:
            raise ValueError("FakeClock needs a timezone-aware datetime")
        self.current = value

    def advance(self, delta: timedelta) -> None:
        self.current += delta

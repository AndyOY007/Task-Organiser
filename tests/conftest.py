from __future__ import annotations

from datetime import UTC, datetime

import pytest

from taskscribe.core.clock import FakeClock
from taskscribe.core.db import connect, migrate
from taskscribe.core.events import Event, EventSink


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "taskscribe.sqlite3")
    migrate(connection)
    yield connection
    connection.close()


@pytest.fixture
def clock():
    return FakeClock(datetime(2026, 1, 5, 8, 0, tzinfo=UTC))


class RecordingSink(EventSink):
    def __init__(self):
        self.events: list[Event] = []

    def handle(self, event: Event) -> None:
        self.events.append(event)


@pytest.fixture
def sink():
    return RecordingSink()

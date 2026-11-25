"""Event sink extension point. The base model only logs at DEBUG."""

from __future__ import annotations

import logging
from typing import Protocol

from pydantic import BaseModel

logger = logging.getLogger(__name__)


class Event(BaseModel):
    task_id: int
    event_type: str
    old_value: str | None
    new_value: str | None
    source: str
    upload_id: int | None
    occurred_at: str


class EventSink(Protocol):
    def handle(self, event: Event) -> None: ...


class LoggingEventSink:
    """Deliberately logs no task content or note text."""

    def handle(self, event: Event) -> None:
        logger.debug(
            "task event %s on task %s from %s", event.event_type, event.task_id, event.source
        )


class EventDispatcher:
    def __init__(self, sinks: list[EventSink] | None = None) -> None:
        self.sinks = sinks if sinks is not None else [LoggingEventSink()]

    def dispatch(self, events: list[Event]) -> None:
        for event in events:
            for sink in self.sinks:
                sink.handle(event)


def default_dispatcher() -> EventDispatcher:
    return EventDispatcher()

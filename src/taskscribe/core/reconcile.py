"""Pure carry-over matching and date rules. No database or network access."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta

from rapidfuzz import fuzz

from taskscribe.core.models import (
    CreateTask,
    DueDateSource,
    FlagAmbiguous,
    OpenTaskRef,
    Operation,
    RescheduleTask,
)

DEFAULT_MATCH_THRESHOLD = 92


def weekday_name(day: date) -> str:
    return day.strftime("%A")


def next_working_day(day: date, working_days: Iterable[int]) -> date:
    """Return the first allowed weekday strictly after ``day`` (Mon=0)."""
    allowed = set(working_days)
    if not allowed:
        raise ValueError("at least one working day must be configured")
    candidate = day + timedelta(days=1)
    for _ in range(7):
        if candidate.weekday() in allowed:
            return candidate
        candidate += timedelta(days=1)
    raise AssertionError("unreachable: no working day in a week")  # pragma: no cover


def match_open_task(
    title: str, open_tasks: Sequence[OpenTaskRef], threshold: int = DEFAULT_MATCH_THRESHOLD
) -> OpenTaskRef | None:
    """Find a near-identical open task, so a carry-over is not created twice."""
    best: OpenTaskRef | None = None
    best_score = 0
    for task in open_tasks:
        score = fuzz.token_sort_ratio(title.casefold(), task.title.casefold())
        if score > best_score:
            best, best_score = task, score
    return best if best_score >= threshold else None


def apply_date_defaults(
    operations: Sequence[Operation], today: date, working_days: Iterable[int]
) -> list[Operation]:
    """Give undated new tasks a date in code, never in the prompt."""
    inferred = next_working_day(today, working_days)
    result: list[Operation] = []
    for operation in operations:
        if isinstance(operation, CreateTask) and operation.due_date is None:
            result.append(
                operation.model_copy(
                    update={
                        "due_date": inferred,
                        "due_date_source": DueDateSource.INFERRED,
                    }
                )
            )
        else:
            result.append(operation)
    return result


def ambiguous_for_past_date(operation: CreateTask | RescheduleTask) -> FlagAmbiguous:
    return FlagAmbiguous(
        source_text=operation.source_text,
        reason="date in the past",
        candidate_task_ids=[operation.task_id] if isinstance(operation, RescheduleTask) else [],
    )

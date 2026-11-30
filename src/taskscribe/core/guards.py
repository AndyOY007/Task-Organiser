"""Model-independent plausibility guards (build prompt section 8).

These run on every extraction result, whichever model produced it. A guard that fires turns the
offending operation into a ``flag_ambiguous`` with a specific reason; it never drops or applies
the operation silently. Pure functions: no database, no network.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from rapidfuzz import fuzz

from taskscribe.core.models import (
    AddNote,
    CompleteTask,
    CreateTask,
    FlagAmbiguous,
    Operation,
    RescheduleTask,
    Task,
)

MAX_TITLE_CHARS = 200
MAX_NOTE_CHARS = 2000
MAX_SOURCE_CHARS = 500


@dataclass(frozen=True)
class GuardConfig:
    match_min: int = 60
    duplicate_min: int = 85
    mass_change_fraction: float = 0.5
    future_horizon_days: int = 730


@dataclass
class GuardOutcome:
    operations: list[Operation]
    fired: list[str] = field(default_factory=list)
    mass_change: bool = False


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MARKS = re.compile(r"\[[ xX]\]|~~|->|[✓✔☑☐✗✘]")


def clean_text(value: str, limit: int) -> str:
    """Trim, drop control characters (keeping spacing sane) and cap the length."""
    normalised = unicodedata.normalize("NFC", value)
    text = _CONTROL.sub("", normalised.replace("\r", " ").replace("\n", " ").replace("\t", " "))
    text = " ".join(text.split())
    return text[:limit].rstrip()


def _normal(text: str) -> str:
    return " ".join(_MARKS.sub(" ", text).casefold().split())


def source_agreement(title: str, source_text: str) -> float:
    """0-100 similarity between a task title and the page line that supposedly refers to it."""
    a, b = _normal(title), _normal(source_text)
    if not a or not b:
        return 0.0
    return max(fuzz.partial_ratio(a, b), fuzz.token_set_ratio(a, b))


def title_similarity(a: str, b: str) -> float:
    return fuzz.token_sort_ratio(_normal(a), _normal(b))


def _flag(
    operation: Operation,
    reason: str,
    candidates: Sequence[int] = (),
) -> FlagAmbiguous:
    kind = {
        CreateTask: "create_task",
        CompleteTask: "complete_task",
        RescheduleTask: "reschedule_task",
    }.get(type(operation))
    return FlagAmbiguous(
        source_text=operation.source_text,
        reason=reason,
        candidate_task_ids=list(candidates),
        intended=kind,  # type: ignore[arg-type]
        intended_title=operation.title if isinstance(operation, CreateTask) else None,
        intended_due_date=(
            operation.due_date
            if isinstance(operation, CreateTask)
            else operation.new_due_date
            if isinstance(operation, RescheduleTask)
            else None
        ),
    )


def _date_problem(value: date | None, today: date, config: GuardConfig) -> str | None:
    if value is None:
        return None
    if value < today:
        return "date in the past"
    if value > today + timedelta(days=config.future_horizon_days):
        return "date implausibly far in the future"
    return None


def _sanitise(operation: Operation) -> Operation | FlagAmbiguous:
    """Guard 7: length and content sanity. Returns the cleaned operation or a flag."""
    source = clean_text(operation.source_text, MAX_SOURCE_CHARS)
    if isinstance(operation, CreateTask):
        title = clean_text(operation.title, MAX_TITLE_CHARS)
        if not title:
            return _flag(operation.model_copy(update={"title": ""}), "empty title")
        return operation.model_copy(update={"title": title, "source_text": source})
    if isinstance(operation, AddNote):
        body = clean_text(operation.body, MAX_NOTE_CHARS)
        if not body:
            return FlagAmbiguous(source_text=source, reason="empty note")
        return operation.model_copy(update={"body": body, "source_text": source})
    if isinstance(operation, FlagAmbiguous):
        return operation.model_copy(
            update={
                "source_text": source,
                "reason": clean_text(operation.reason, MAX_SOURCE_CHARS) or "unclear",
            }
        )
    return operation.model_copy(update={"source_text": source})


def _check_one(
    operation: Operation,
    open_tasks: dict[int, Task],
    today: date,
    config: GuardConfig,
) -> Operation:
    if isinstance(operation, CreateTask):
        problem = _date_problem(operation.due_date, today, config)
        if problem:
            return _flag(operation, problem)
        best: Task | None = None
        best_score = 0.0
        for task in open_tasks.values():
            score = title_similarity(operation.title, task.title)
            if score > best_score:
                best, best_score = task, score
        if best is not None and best_score >= config.duplicate_min:
            return _flag(operation, f"possible duplicate of #{best.id}", [best.id])
        return operation

    if isinstance(operation, (CompleteTask, RescheduleTask)):
        task = open_tasks.get(operation.task_id)
        if task is None:
            return _flag(operation, "unknown task id", [operation.task_id])
        if isinstance(operation, RescheduleTask):
            problem = _date_problem(operation.new_due_date, today, config)
            if problem:
                return _flag(operation, problem, [task.id])
        if source_agreement(task.title, operation.source_text) < config.match_min:
            return _flag(operation, f"page text does not resemble task #{task.id}", [task.id])
    return operation


def _flag_duplicates(operations: list[Operation], config: GuardConfig, fired: list[str]) -> None:
    """Guard 5: several operations on one task, or near-identical creations."""
    by_task: dict[int, list[int]] = {}
    creates: list[int] = []
    for index, operation in enumerate(operations):
        if isinstance(operation, (CompleteTask, RescheduleTask)):
            by_task.setdefault(operation.task_id, []).append(index)
        elif isinstance(operation, CreateTask):
            creates.append(index)
    targets: dict[int, str] = {}
    for task_id, indexes in by_task.items():
        if len(indexes) > 1:
            for index in indexes:
                targets[index] = f"several operations on task #{task_id}"
    for position, first in enumerate(creates):
        for second in creates[position + 1 :]:
            a, b = operations[first], operations[second]
            assert isinstance(a, CreateTask) and isinstance(b, CreateTask)
            if title_similarity(a.title, b.title) >= config.duplicate_min:
                targets.setdefault(first, "near-identical new tasks on one page")
                targets.setdefault(second, "near-identical new tasks on one page")
    for index, reason in targets.items():
        original = operations[index]
        candidates = (
            [original.task_id] if isinstance(original, (CompleteTask, RescheduleTask)) else []
        )
        operations[index] = _flag(original, reason, candidates)
        fired.append(reason)


def exceeds_mass_change(operations: Sequence[Operation], open_count: int, fraction: float) -> bool:
    """Guard 6: would this proposal complete or reschedule too much of the open list?"""
    if open_count <= 0:
        return False
    changed = {
        operation.task_id
        for operation in operations
        if isinstance(operation, (CompleteTask, RescheduleTask))
    }
    return len(changed) > fraction * open_count


def run_guards(
    operations: Sequence[Operation],
    open_tasks: Sequence[Task],
    today: date,
    config: GuardConfig | None = None,
) -> GuardOutcome:
    """Run every guard and report which fired. The input is never mutated."""
    config = config or GuardConfig()
    known = {task.id: task for task in open_tasks if task.status == "open"}
    fired: list[str] = []
    result: list[Operation] = []
    for raw in operations:
        cleaned = _sanitise(raw)
        checked = (
            cleaned
            if isinstance(cleaned, FlagAmbiguous)
            else _check_one(cleaned, known, today, config)
        )
        if isinstance(checked, FlagAmbiguous) and not isinstance(raw, FlagAmbiguous):
            fired.append(checked.reason)
        result.append(checked)
    _flag_duplicates(result, config, fired)
    return GuardOutcome(
        operations=result,
        fired=fired,
        mass_change=exceeds_mass_change(result, len(known), config.mass_change_fraction),
    )

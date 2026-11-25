"""Offline evaluation of an extractor against labelled note cases."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import TypeAdapter

from taskscribe.core.models import (
    CompleteTask,
    CreateTask,
    ExtractionContext,
    ExtractionResult,
    FlagAmbiguous,
    ImageInput,
    OpenTaskRef,
    Operation,
    RescheduleTask,
    Task,
    TaskKind,
    TaskStatus,
)
from taskscribe.core.ops import validate_operations
from taskscribe.core.pipeline import Extractor
from taskscribe.core.reconcile import apply_date_defaults, weekday_name

OPERATIONS_ADAPTER = TypeAdapter(list[Operation])
IMAGE_NAMES = ("image.png", "image.jpg", "image.jpeg")


@dataclass
class EvalCase:
    name: str
    image: ImageInput
    open_tasks: list[OpenTaskRef]
    expected: list[Operation]


@dataclass
class CaseScore:
    name: str
    type_accuracy: float
    wrong_task_ids: int
    missed_completions: int
    duplicate_creations_should_match: int
    date_accuracy: float


@dataclass
class AggregateScore:
    cases: list[CaseScore]

    @property
    def type_accuracy(self) -> float:
        return _mean([case.type_accuracy for case in self.cases])

    @property
    def date_accuracy(self) -> float:
        return _mean([case.date_accuracy for case in self.cases])

    @property
    def wrong_task_ids(self) -> int:
        return sum(case.wrong_task_ids for case in self.cases)

    @property
    def missed_completions(self) -> int:
        return sum(case.missed_completions for case in self.cases)

    @property
    def duplicate_creations_should_match(self) -> int:
        return sum(case.duplicate_creations_should_match for case in self.cases)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _operation_ids(operations: Sequence[Operation]) -> set[int]:
    ids: set[int] = set()
    for operation in operations:
        if isinstance(operation, (CompleteTask, RescheduleTask)):
            ids.add(operation.task_id)
        elif isinstance(operation, FlagAmbiguous):
            ids.update(operation.candidate_task_ids)
    return ids


def _completion_keys(operations: Sequence[Operation]) -> set[tuple[int, str]]:
    return {
        (operation.task_id, operation.source_text)
        for operation in operations
        if isinstance(operation, CompleteTask)
    }


def _non_create_sources(operations: Sequence[Operation]) -> set[str]:
    return {
        operation.source_text for operation in operations if not isinstance(operation, CreateTask)
    }


def _created_sources(operations: Sequence[Operation]) -> set[str]:
    return {operation.source_text for operation in operations if isinstance(operation, CreateTask)}


def _date_keys(operations: Sequence[Operation]) -> set[tuple[str, str | int, str]]:
    keys: set[tuple[str, str | int, str]] = set()
    for operation in operations:
        if isinstance(operation, CreateTask) and operation.due_date is not None:
            keys.add(("create_task", operation.source_text, operation.due_date.isoformat()))
        elif isinstance(operation, RescheduleTask):
            keys.add(
                (
                    "reschedule_task",
                    operation.task_id,
                    operation.new_due_date.isoformat(),
                )
            )
    return keys


def iter_case_dirs(root: Path) -> list[Path]:
    """Accept one case directory or a parent containing case directories."""
    if not root.exists():
        raise FileNotFoundError(f"evaluation path does not exist: {root}")
    if (root / "expected_ops.json").is_file():
        return [root]
    cases = sorted(
        path for path in root.iterdir() if path.is_dir() and (path / "expected_ops.json").is_file()
    )
    if not cases:
        raise ValueError(f"no evaluation cases found under {root}")
    return cases


def load_case(path: Path) -> EvalCase:
    """Load a case directory; images are generated locally and gitignored."""
    image_path = next((path / name for name in IMAGE_NAMES if (path / name).is_file()), None)
    if image_path is None:
        raise FileNotFoundError(
            f"{path} has no image; run evals/generate_images.py to create synthetic images"
        )
    open_tasks = TypeAdapter(list[OpenTaskRef]).validate_python(
        json.loads((path / "open_tasks.json").read_text(encoding="utf-8"))
    )
    expected = OPERATIONS_ADAPTER.validate_python(
        json.loads((path / "expected_ops.json").read_text(encoding="utf-8"))
    )
    media_type = "image/png" if image_path.suffix == ".png" else "image/jpeg"
    return EvalCase(
        name=path.name,
        image=ImageInput(data=image_path.read_bytes(), media_type=media_type),
        open_tasks=open_tasks,
        expected=expected,
    )


def score_case(
    *,
    name: str,
    expected: Sequence[Operation],
    actual: Sequence[Operation],
    valid_ids: set[int],
) -> CaseScore:
    expected_types = Counter(type(operation).__name__ for operation in expected)
    actual_types = Counter(type(operation).__name__ for operation in actual)
    matched = sum((expected_types & actual_types).values())
    denominator = max(len(expected), len(actual), 1)
    expected_dates = _date_keys(expected)
    date_hits = len(expected_dates & _date_keys(actual))
    return CaseScore(
        name=name,
        type_accuracy=matched / denominator,
        wrong_task_ids=len(_operation_ids(actual) - valid_ids),
        missed_completions=len(_completion_keys(expected) - _completion_keys(actual)),
        duplicate_creations_should_match=len(
            _non_create_sources(expected) & _created_sources(actual)
        ),
        date_accuracy=date_hits / len(expected_dates) if expected_dates else 1.0,
    )


def _domain_tasks(case: EvalCase) -> list[Task]:
    return [
        Task(
            id=task.id,
            kind=TaskKind.TASK,
            title=task.title,
            status=TaskStatus.OPEN,
            due_date=task.due_date,
            created_at=datetime(1970, 1, 1, tzinfo=UTC),
        )
        for task in case.open_tasks
    ]


async def run_case(
    *,
    case: EvalCase,
    extractor: Extractor,
    today: date,
    timezone_name: str,
    conventions: str,
    working_days: frozenset[int],
) -> CaseScore:
    """Extract once, then apply the same validation used in production."""
    context = ExtractionContext(
        today=today,
        weekday=weekday_name(today),
        timezone=timezone_name,
        open_tasks=case.open_tasks,
        conventions=conventions,
    )
    result = await extractor.extract([case.image], context)
    if not isinstance(result, ExtractionResult):
        result = ExtractionResult.model_validate(result)
    valid_ids = {task.id for task in case.open_tasks} | _operation_ids(case.expected)
    validated = validate_operations(result.operations, _domain_tasks(case), today)
    actual = apply_date_defaults(validated, today, working_days)
    return score_case(
        name=case.name,
        expected=case.expected,
        actual=actual,
        valid_ids=valid_ids,
    )


async def run_evaluation(
    *,
    cases: Sequence[EvalCase],
    extractor: Extractor,
    today: date,
    timezone_name: str,
    conventions: str,
    working_days: frozenset[int],
) -> AggregateScore:
    """Score every case with one configured extractor."""
    scores = [
        await run_case(
            case=case,
            extractor=extractor,
            today=today,
            timezone_name=timezone_name,
            conventions=conventions,
            working_days=working_days,
        )
        for case in cases
    ]
    return AggregateScore(cases=scores)


def format_scores(scores: AggregateScore) -> str:
    lines: list[str] = []
    for case in scores.cases:
        lines.append(
            f"{case.name}: type={case.type_accuracy:.2f} date={case.date_accuracy:.2f} "
            f"wrong_ids={case.wrong_task_ids} missed_completions={case.missed_completions} "
            f"duplicate_creations={case.duplicate_creations_should_match}"
        )
    lines.append(
        "aggregate: "
        f"type={scores.type_accuracy:.2f} date={scores.date_accuracy:.2f} "
        f"wrong_ids={scores.wrong_task_ids} missed_completions={scores.missed_completions} "
        f"duplicate_creations={scores.duplicate_creations_should_match}"
    )
    return "\n".join(lines)


__all__ = [
    "AggregateScore",
    "CaseScore",
    "EvalCase",
    "format_scores",
    "iter_case_dirs",
    "load_case",
    "run_case",
    "run_evaluation",
    "score_case",
]

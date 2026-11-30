"""Offline evaluation of an extractor against labelled note cases."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import TypeAdapter

from taskscribe.core.guards import GuardConfig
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
from taskscribe.core.ops import check_operations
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
    guards_fired: int = 0
    flagged: int = 0
    operations: int = 0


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
    def guards_fired(self) -> int:
        return sum(case.guards_fired for case in self.cases)

    @property
    def flag_rate(self) -> float:
        total = sum(case.operations for case in self.cases)
        return sum(case.flagged for case in self.cases) / total if total else 0.0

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
    guards_fired: int = 0,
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
        guards_fired=guards_fired,
        flagged=sum(isinstance(operation, FlagAmbiguous) for operation in actual),
        operations=len(actual),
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
    glossary: str = "",
    guard_config: GuardConfig | None = None,
) -> CaseScore:
    """Extract once, then apply the same validation and guards used in production."""
    context = ExtractionContext(
        today=today,
        weekday=weekday_name(today),
        timezone=timezone_name,
        open_tasks=case.open_tasks,
        conventions=conventions,
        glossary=glossary,
    )
    result = await extractor.extract([case.image], context)
    if not isinstance(result, ExtractionResult):
        result = ExtractionResult.model_validate(result)
    valid_ids = {task.id for task in case.open_tasks} | _operation_ids(case.expected)
    outcome = check_operations(result.operations, _domain_tasks(case), today, config=guard_config)
    actual = apply_date_defaults(outcome.operations, today, working_days)
    return score_case(
        name=case.name,
        expected=case.expected,
        actual=actual,
        valid_ids=valid_ids,
        guards_fired=len(outcome.fired),
    )


async def run_evaluation(
    *,
    cases: Sequence[EvalCase],
    extractor: Extractor,
    today: date,
    timezone_name: str,
    conventions: str,
    working_days: frozenset[int],
    glossary: str = "",
    guard_config: GuardConfig | None = None,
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
            glossary=glossary,
            guard_config=guard_config,
        )
        for case in cases
    ]
    return AggregateScore(cases=scores)


def _line(label: str, **values: object) -> str:
    parts = " ".join(f"{key}={value}" for key, value in values.items())
    return f"{label}: {parts}"


def _case_line(case: CaseScore) -> str:
    return _line(
        case.name,
        type=f"{case.type_accuracy:.2f}",
        date=f"{case.date_accuracy:.2f}",
        wrong_ids=case.wrong_task_ids,
        missed_completions=case.missed_completions,
        duplicate_creations=case.duplicate_creations_should_match,
        guards_fired=case.guards_fired,
        flagged=f"{case.flagged}/{case.operations}",
    )


def aggregate_metrics(scores: AggregateScore) -> dict[str, str]:
    return {
        "type accuracy": f"{scores.type_accuracy:.2f}",
        "date accuracy": f"{scores.date_accuracy:.2f}",
        "wrong task IDs": str(scores.wrong_task_ids),
        "missed completions": str(scores.missed_completions),
        "duplicate creations": str(scores.duplicate_creations_should_match),
        "guards fired": str(scores.guards_fired),
        "flagged rate": f"{scores.flag_rate:.2f}",
    }


def format_scores(scores: AggregateScore) -> str:
    lines = [_case_line(case) for case in scores.cases]
    metrics = aggregate_metrics(scores)
    lines.append(
        _line("aggregate", **{key.replace(" ", "_"): value for key, value in metrics.items()})
    )
    return "\n".join(lines)


def format_comparison(first: tuple[str, AggregateScore], second: tuple[str, AggregateScore]) -> str:
    """Two configurations side by side over the same cases."""
    a, b = aggregate_metrics(first[1]), aggregate_metrics(second[1])
    width = max(len(key) for key in a) + 2
    column = max(len(first[0]), len(second[0]), 8) + 2
    lines = [f"{'':<{width}}{first[0]:<{column}}{second[0]:<{column}}"]
    lines += [f"{key:<{width}}{a[key]:<{column}}{b[key]:<{column}}" for key in a]
    return "\n".join(lines)


__all__ = [
    "AggregateScore",
    "CaseScore",
    "EvalCase",
    "format_comparison",
    "format_scores",
    "iter_case_dirs",
    "load_case",
    "run_case",
    "run_evaluation",
    "score_case",
]

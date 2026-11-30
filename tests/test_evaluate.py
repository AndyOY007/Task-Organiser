from __future__ import annotations

import asyncio
import json
import shutil
from datetime import date
from pathlib import Path

from pydantic import TypeAdapter

from taskscribe import cli
from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.core.models import (
    CompleteTask,
    CreateTask,
    ExtractionResult,
    ImageInput,
    OpenTaskRef,
    Operation,
    RescheduleTask,
)
from taskscribe.eval_images import SYNTHETIC_CASES, generate_images
from taskscribe.evaluate import (
    EvalCase,
    iter_case_dirs,
    load_case,
    run_case,
    score_case,
)

OPERATIONS_ADAPTER = TypeAdapter(list[Operation])
REPO_CASES = Path(__file__).resolve().parent.parent / "evals" / "cases"


def test_generate_images_creates_synthetic_pages_without_overwriting(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    for name in SYNTHETIC_CASES:
        case_dir = cases / name
        case_dir.mkdir(parents=True)
        (case_dir / "expected_ops.json").write_text("[]", encoding="utf-8")
        (case_dir / "open_tasks.json").write_text("[]", encoding="utf-8")

    created = generate_images(cases)
    assert len(created) == len(SYNTHETIC_CASES)
    assert all(path.is_file() for path in created)
    case = load_case(cases / "create-and-complete")
    assert case.image.media_type == "image/png"
    assert case.expected == []
    assert generate_images(cases) == []

    local = cases / "create-and-complete" / "image.png"
    local.write_bytes(b"local page")
    assert generate_images(cases) == []
    assert local.read_bytes() == b"local page"


def test_score_case_counts_all_requested_metrics() -> None:
    expected = [
        CompleteTask(task_id=1, evidence="x mark", source_text="x draft"),
        CreateTask(title="New item", source_text="New item"),
    ]
    actual = [
        CreateTask(title="Draft again", source_text="x draft"),
        RescheduleTask(
            task_id=999,
            new_due_date=date(2026, 1, 7),
            source_text="New item",
        ),
    ]
    score = score_case(name="case", expected=expected, actual=actual, valid_ids={1})
    assert score.type_accuracy == 0.5
    assert score.wrong_task_ids == 1
    assert score.missed_completions == 1
    assert score.duplicate_creations_should_match == 1
    assert score.date_accuracy == 1.0


def test_run_case_uses_code_validation_and_date_defaults() -> None:
    case = EvalCase(
        name="case",
        image=ImageInput(data=b"page", media_type="image/png"),
        open_tasks=[OpenTaskRef(id=1, title="Known task")],
        expected=[
            CreateTask(
                title="New task",
                due_date=date(2026, 1, 6),
                source_text="New task",
            )
        ],
    )
    extractor = FakeExtractor(
        [
            ExtractionResult(
                transcription="page text",
                operations=[CreateTask(title="New task", source_text="New task")],
            )
        ]
    )
    score = asyncio.run(
        run_case(
            case=case,
            extractor=extractor,
            today=date(2026, 1, 5),
            timezone_name="UTC",
            conventions="generic markers",
            working_days=frozenset({0, 1, 2, 3, 4}),
        )
    )
    assert score.type_accuracy == 1.0
    assert score.date_accuracy == 1.0
    assert extractor.calls[0][1].open_tasks == case.open_tasks


def test_cli_eval_scores_generated_cases(tmp_path: Path, monkeypatch, capsys) -> None:
    cases = tmp_path / "cases"
    for case_dir in REPO_CASES.iterdir():
        if not case_dir.is_dir():
            continue
        target = cases / case_dir.name
        target.mkdir(parents=True)
        for name in ("open_tasks.json", "expected_ops.json"):
            shutil.copy(case_dir / name, target / name)
    generated = generate_images(cases)
    assert len(generated) == 2

    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "eval.sqlite3"))
    monkeypatch.setenv("TIMEZONE", "UTC")
    monkeypatch.setenv("EXTRACTOR_PROVIDER", "fake")
    monkeypatch.setenv("CONFIG_FILE", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("CONVENTIONS_PATH", str(tmp_path / "missing.md"))

    results = []
    for case_dir in iter_case_dirs(cases):
        operations = OPERATIONS_ADAPTER.validate_python(
            json.loads((case_dir / "expected_ops.json").read_text(encoding="utf-8"))
        )
        results.append(ExtractionResult(transcription="fixture", operations=operations))
    monkeypatch.setattr(cli, "_make_extractor", lambda *_: FakeExtractor(results))

    assert cli.main(["eval", str(cases), "--date", "2026-01-05"]) == 0
    out = capsys.readouterr().out
    assert "create-and-complete: type=1.00 date=1.00" in out
    assert "reschedule-and-ambiguous: type=1.00 date=1.00" in out
    assert "aggregate: type_accuracy=1.00 date_accuracy=1.00" in out
    assert "wrong_task_IDs=0 missed_completions=0" in out

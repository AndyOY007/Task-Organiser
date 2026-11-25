from __future__ import annotations

from datetime import date

import pytest
from pydantic import TypeAdapter, ValidationError

from taskscribe.core.models import (
    AddNote,
    CreateTask,
    ExtractionResult,
    FlagAmbiguous,
    Operation,
    RescheduleTask,
    TaskKind,
)


def test_operation_union_discriminates():
    parsed = TypeAdapter(Operation).validate_python(
        {"op": "create_task", "title": "Write notes", "source_text": "Write notes"}
    )
    assert isinstance(parsed, CreateTask)
    assert parsed.kind is TaskKind.TASK
    with pytest.raises(ValidationError):
        TypeAdapter(Operation).validate_python({"op": "unknown", "source_text": "x"})


def test_extraction_result_accepts_all_operations():
    result = ExtractionResult(
        transcription="page text",
        operations=[
            CreateTask(title="A task", source_text="A task", due_date=date(2026, 1, 6)),
            RescheduleTask(task_id=2, new_due_date=date(2026, 1, 7), source_text="-> 7"),
            AddNote(body="remember", source_text="remember"),
            FlagAmbiguous(source_text="maybe", reason="unclear"),
        ],
    )
    assert [op.op for op in result.operations] == [
        "create_task",
        "reschedule_task",
        "add_note",
        "flag_ambiguous",
    ]


def test_invalid_date_is_rejected_by_schema():
    with pytest.raises(ValidationError):
        CreateTask(title="x", source_text="x", due_date="not-a-date")

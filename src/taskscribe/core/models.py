"""Pydantic domain models and the operation union.

The extraction tool schema is generated from these same models by the LLM
adapter, so the wire format cannot drift from the validated domain format.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class TaskKind(StrEnum):
    TASK = "task"
    OBJECTIVE = "objective"


class TaskStatus(StrEnum):
    OPEN = "open"
    DONE = "done"
    DROPPED = "dropped"


class DueDateSource(StrEnum):
    EXPLICIT = "explicit"
    INFERRED = "inferred"
    USER = "user"


class Task(BaseModel):
    id: int
    kind: TaskKind
    title: str
    status: TaskStatus
    due_date: date | None = None
    due_date_source: DueDateSource | None = None
    reschedule_count: int = 0
    created_at: datetime
    completed_at: datetime | None = None
    source_upload_id: int | None = None


class OpenTaskRef(BaseModel):
    id: int
    title: str
    due_date: date | None = None


class ExtractionContext(BaseModel):
    """Everything the extractor is allowed to know about existing state."""

    today: date
    weekday: str
    timezone: str
    open_tasks: list[OpenTaskRef]
    conventions: str


class ImageInput(BaseModel):
    data: bytes
    media_type: str


class StrictModel(BaseModel):
    """Extraction models reject extra keys, matching the strict tool schema."""

    model_config = ConfigDict(extra="forbid")


class CreateTask(StrictModel):
    op: Literal["create_task"] = "create_task"
    title: str
    kind: TaskKind = TaskKind.TASK
    due_date: date | None = None
    due_date_source: DueDateSource = DueDateSource.EXPLICIT
    source_text: str


class CompleteTask(StrictModel):
    op: Literal["complete_task"] = "complete_task"
    task_id: int = Field(gt=0)
    evidence: str
    source_text: str


class RescheduleTask(StrictModel):
    op: Literal["reschedule_task"] = "reschedule_task"
    task_id: int = Field(gt=0)
    new_due_date: date
    source_text: str


class AddNote(StrictModel):
    op: Literal["add_note"] = "add_note"
    body: str
    source_text: str


class FlagAmbiguous(StrictModel):
    op: Literal["flag_ambiguous"] = "flag_ambiguous"
    source_text: str
    reason: str
    candidate_task_ids: list[int] = Field(default_factory=list)


Operation = Annotated[
    CreateTask | CompleteTask | RescheduleTask | AddNote | FlagAmbiguous,
    Field(discriminator="op"),
]


class ExtractionResult(StrictModel):
    transcription: str
    operations: list[Operation]


class Upload(BaseModel):
    id: int
    sha256: str
    received_at: datetime
    page_count: int
    status: str


class Proposal(BaseModel):
    id: int
    upload_id: int
    ops_json: str
    status: str
    created_at: datetime
    resolved_at: datetime | None = None

"""Shared ingestion orchestration used by the CLI and the Telegram bot.

This module imports no Telegram or LLM SDKs. The extractor is a structural protocol
implemented by adapters, so swapping providers needs no change here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import tzinfo
from typing import Protocol

from taskscribe.core.clock import Clock
from taskscribe.core.db import transaction
from taskscribe.core.models import (
    ExtractionContext,
    ExtractionResult,
    ImageInput,
    OpenTaskRef,
    Operation,
    Task,
)
from taskscribe.core.ops import store_proposal, validate_operations
from taskscribe.core.reconcile import DEFAULT_MATCH_THRESHOLD, apply_date_defaults, weekday_name
from taskscribe.core.repo import (
    add_note,
    create_upload,
    find_pending_proposal_for_upload,
    find_upload_by_hash,
    list_open_tasks,
    set_upload_status,
)


class Extractor(Protocol):
    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult: ...


@dataclass
class PipelineContext:
    """Database-derived context, capped and ordered for the extractor."""

    extraction: ExtractionContext
    open_tasks: list[Task]


@dataclass
class IngestResult:
    upload_id: int | None = None
    proposal_id: int | None = None
    operations: list[Operation] = field(default_factory=list)
    duplicate: bool = False
    transcription: str | None = None
    warnings: list[str] = field(default_factory=list)


def build_pipeline_context(
    conn: sqlite3.Connection,
    *,
    clock: Clock,
    tz: tzinfo,
    conventions: str,
    max_tasks: int,
) -> PipelineContext:
    """Build the only state the extractor is allowed to see."""
    if max_tasks < 1:
        raise ValueError("CONTEXT_MAX_TASKS must be at least 1")
    today = clock.today(tz)
    open_tasks = list_open_tasks(conn, today)[:max_tasks]
    extraction = ExtractionContext(
        today=today,
        weekday=weekday_name(today),
        timezone=str(tz),
        open_tasks=[
            OpenTaskRef(id=task.id, title=task.title, due_date=task.due_date) for task in open_tasks
        ],
        conventions=conventions,
    )
    return PipelineContext(extraction=extraction, open_tasks=open_tasks)


def _sanitise(
    extracted: ExtractionResult,
    context: PipelineContext,
    working_days: Iterable[int],
    match_threshold: int,
) -> list[Operation]:
    today = context.extraction.today
    validated = validate_operations(
        extracted.operations, context.open_tasks, today, match_threshold=match_threshold
    )
    return apply_date_defaults(validated, today, working_days)


def prepare_upload(
    conn: sqlite3.Connection, *, sha256: str, received_at: str, page_count: int
) -> tuple[int, bool]:
    """Reserve an upload row, or report an already-processed hash.

    A `failed` upload is retryable; every other existing hash is a duplicate.
    """
    with transaction(conn):
        existing = find_upload_by_hash(conn, sha256)
        if existing is None:
            upload = create_upload(
                conn, sha256=sha256, received_at=received_at, page_count=page_count
            )
            return upload.id, False
        if existing.status != "failed":
            return existing.id, True
        if find_pending_proposal_for_upload(conn, existing.id) is not None:
            return existing.id, True
        set_upload_status(conn, existing.id, "received")
        return existing.id, False


async def preview_images(
    conn: sqlite3.Connection,
    images: Sequence[ImageInput],
    *,
    extractor: Extractor,
    context: PipelineContext,
    clock: Clock,
    working_days: Iterable[int],
    match_threshold: int = DEFAULT_MATCH_THRESHOLD,
) -> IngestResult:
    """Run extraction and validation without writing anything to the database."""
    extracted = await extractor.extract(list(images), context.extraction)
    return IngestResult(
        operations=_sanitise(extracted, context, working_days, match_threshold),
        transcription=extracted.transcription,
    )


async def ingest_images(
    conn: sqlite3.Connection,
    images: Sequence[ImageInput],
    *,
    sha256: str,
    extractor: Extractor,
    context: PipelineContext,
    clock: Clock,
    working_days: Iterable[int],
    store_transcripts: bool = False,
    match_threshold: int = DEFAULT_MATCH_THRESHOLD,
) -> IngestResult:
    """Extract, validate and store one pending proposal for a normalised upload."""
    if not images:
        raise ValueError("at least one image is required")
    now = clock.now().isoformat()
    upload_id, duplicate = prepare_upload(
        conn, sha256=sha256, received_at=now, page_count=len(images)
    )
    if duplicate:
        return IngestResult(upload_id=upload_id, duplicate=True)

    try:
        extracted = await extractor.extract(list(images), context.extraction)
    except BaseException:
        with transaction(conn):
            set_upload_status(conn, upload_id, "failed")
        raise

    operations = _sanitise(extracted, context, working_days, match_threshold)
    with transaction(conn):
        _, proposal_id = store_proposal(
            conn,
            sha256=sha256,
            operations=operations,
            clock=clock,
            page_count=len(images),
        )
        stored_transcription = extracted.transcription if store_transcripts else None
        if stored_transcription is not None:
            add_note(
                conn,
                body=stored_transcription,
                created_at=now,
                upload_id=upload_id,
            )
    return IngestResult(
        upload_id=upload_id,
        proposal_id=proposal_id,
        operations=operations,
        transcription=stored_transcription,
    )

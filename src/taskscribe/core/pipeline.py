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
from taskscribe.core.guards import GuardConfig
from taskscribe.core.models import (
    ExtractionContext,
    ExtractionResult,
    ImageInput,
    OpenTaskRef,
    Operation,
    Task,
    Usage,
)
from taskscribe.core.ops import check_operations, store_proposal
from taskscribe.core.reconcile import apply_date_defaults, weekday_name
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
    guards_fired: list[str] = field(default_factory=list)
    mass_change: bool = False
    nothing_found: bool = False
    usage: Usage | None = None


def trim_open_tasks(tasks: Sequence[OpenTaskRef], keep: int) -> tuple[list[OpenTaskRef], int]:
    """Keep ``keep`` tasks, dropping the oldest-due first. Undated tasks sort last, so they stay."""
    if len(tasks) <= keep:
        return list(tasks), 0
    dropped = len(tasks) - keep
    return list(tasks[dropped:]), dropped


def build_pipeline_context(
    conn: sqlite3.Connection,
    *,
    clock: Clock,
    tz: tzinfo,
    conventions: str,
    max_tasks: int,
    glossary: str = "",
) -> PipelineContext:
    """Build the only state the extractor may see: open tasks only, never completed history.

    The model sees at most ``max_tasks`` tasks; the guards still check against all open tasks.
    """
    if max_tasks < 1:
        raise ValueError("CONTEXT_MAX_TASKS must be at least 1")
    today = clock.today(tz)
    open_tasks = list_open_tasks(conn, today)
    shown, omitted = trim_open_tasks(
        [OpenTaskRef(id=task.id, title=task.title, due_date=task.due_date) for task in open_tasks],
        max_tasks,
    )
    extraction = ExtractionContext(
        today=today,
        weekday=weekday_name(today),
        timezone=str(tz),
        open_tasks=shown,
        conventions=conventions,
        glossary=glossary,
        omitted_tasks=omitted,
    )
    return PipelineContext(extraction=extraction, open_tasks=open_tasks)


def _sanitise(
    extracted: ExtractionResult,
    context: PipelineContext,
    working_days: Iterable[int],
    guard_config: GuardConfig | None,
) -> IngestResult:
    today = context.extraction.today
    outcome = check_operations(extracted.operations, context.open_tasks, today, config=guard_config)
    return IngestResult(
        operations=apply_date_defaults(outcome.operations, today, working_days),
        transcription=extracted.transcription,
        warnings=list(extracted.warnings),
        guards_fired=outcome.fired,
        mass_change=outcome.mass_change,
        nothing_found=not outcome.operations,
        usage=extracted.usage,
    )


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
    guard_config: GuardConfig | None = None,
) -> IngestResult:
    """Run extraction and validation without writing anything to the database."""
    extracted = await extractor.extract(list(images), context.extraction)
    return _sanitise(extracted, context, working_days, guard_config)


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
    guard_config: GuardConfig | None = None,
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

    result = _sanitise(extracted, context, working_days, guard_config)
    if result.nothing_found:
        # Nothing to confirm. Mark the upload failed so re-sending the photo is allowed.
        with transaction(conn):
            set_upload_status(conn, upload_id, "failed")
        result.upload_id = upload_id
        return result
    with transaction(conn):
        _, proposal_id = store_proposal(
            conn,
            sha256=sha256,
            operations=result.operations,
            clock=clock,
            page_count=len(images),
        )
        stored_transcription = extracted.transcription if store_transcripts else None
        if stored_transcription is not None:
            add_note(conn, body=stored_transcription, created_at=now, upload_id=upload_id)
    result.upload_id = upload_id
    result.proposal_id = proposal_id
    result.transcription = stored_transcription
    return result

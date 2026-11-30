from __future__ import annotations

import asyncio
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from taskscribe.adapters.llm.base import ExtractionError
from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.core.models import (
    AddNote,
    CreateTask,
    ExtractionResult,
    ImageInput,
    Operation,
)
from taskscribe.core.ops import apply_proposal
from taskscribe.core.pipeline import build_pipeline_context, ingest_images, preview_images

WORKING_DAYS = frozenset({0, 1, 2, 3, 4})


def _context(conn, clock):
    return build_pipeline_context(
        conn,
        clock=clock,
        tz=ZoneInfo("UTC"),
        conventions="A tick means done.",
        max_tasks=150,
    )


def _image(data: bytes = b"normalised-jpeg") -> ImageInput:
    return ImageInput(data=data, media_type="image/jpeg")


def _result(*operations: Operation) -> ExtractionResult:
    return ExtractionResult(transcription="page text", operations=list(operations))


def test_preview_validates_and_defaults_without_writing(conn, clock):
    extractor = FakeExtractor(
        [_result(CreateTask(title="Review draft", source_text="Review draft"))]
    )
    result = asyncio.run(
        preview_images(
            conn,
            [_image()],
            extractor=extractor,
            context=_context(conn, clock),
            clock=clock,
            working_days=WORKING_DAYS,
        )
    )
    assert result.proposal_id is None
    assert result.operations[0].due_date == date(2026, 1, 6)
    assert result.operations[0].due_date_source == "inferred"
    assert result.transcription == "page text"
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_ingest_stores_one_proposal_and_duplicate_is_a_noop(conn, clock):
    extractor = FakeExtractor([_result(CreateTask(title="Only once", source_text="Only once"))])
    kwargs = dict(
        extractor=extractor,
        context=_context(conn, clock),
        clock=clock,
        working_days=WORKING_DAYS,
        sha256="hash-1",
    )
    first = asyncio.run(ingest_images(conn, [_image()], **kwargs))
    assert first.proposal_id is not None
    assert conn.execute("SELECT status FROM uploads").fetchone()[0] == "proposed"
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0

    applied = apply_proposal(conn, first.proposal_id, clock=clock)
    assert applied.applied
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Only once'").fetchone()[0] == 1

    second = asyncio.run(ingest_images(conn, [_image()], **kwargs))
    assert second.duplicate and second.proposal_id is None
    assert len(extractor.calls) == 1
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1


def test_failed_upload_can_be_retried_without_second_hash(conn, clock):
    class FailingExtractor:
        async def extract(self, images, context):
            raise ExtractionError("temporary provider failure")

    kwargs = dict(
        context=_context(conn, clock),
        clock=clock,
        working_days=WORKING_DAYS,
        sha256="retry-hash",
    )
    with pytest.raises(ExtractionError):
        asyncio.run(ingest_images(conn, [_image()], extractor=FailingExtractor(), **kwargs))
    assert conn.execute("SELECT status FROM uploads").fetchone()[0] == "failed"

    result = asyncio.run(
        ingest_images(
            conn,
            [_image()],
            extractor=FakeExtractor([_result(AddNote(body="n", source_text="n"))]),
            **kwargs,
        )
    )
    assert result.proposal_id is not None
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1


def test_transcript_is_stored_only_when_enabled(conn, clock):
    kwargs = dict(
        extractor=FakeExtractor(
            [
                _result(AddNote(body="note", source_text="note")),
                _result(AddNote(body="note two", source_text="note two")),
            ]
        ),
        context=_context(conn, clock),
        clock=clock,
        working_days=WORKING_DAYS,
        sha256="transcript-hash",
    )
    result = asyncio.run(ingest_images(conn, [_image()], store_transcripts=True, **kwargs))
    assert result.transcription == "page text"
    assert conn.execute("SELECT body FROM notes").fetchall()[0][0] == "page text"

    other = asyncio.run(ingest_images(conn, [_image()], **{**kwargs, "sha256": "no-transcript"}))
    assert other.transcription is None
    assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 1

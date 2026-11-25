"""Command-line entry point. All commands call the same core functions as the bot."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from taskscribe.adapters.llm.anthropic import AnthropicExtractor
from taskscribe.adapters.llm.base import ExtractionError
from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.adapters.llm.images import ImagePreprocessError, album_sha256, normalise_image
from taskscribe.adapters.llm.prompt import load_conventions
from taskscribe.config import Settings, load_settings
from taskscribe.core.clock import SystemClock
from taskscribe.core.db import connect, migrate
from taskscribe.core.models import (
    AddNote,
    CompleteTask,
    CreateTask,
    FlagAmbiguous,
    ImageInput,
    Operation,
    RescheduleTask,
)
from taskscribe.core.pipeline import build_pipeline_context, ingest_images, preview_images


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="taskscribe")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="extract operations from a local image")
    ingest.add_argument("image", type=Path)
    ingest.add_argument(
        "--dry-run",
        action="store_true",
        help="print the proposed operations without storing anything",
    )
    commands.add_parser("migrate", help="apply database migrations")
    return parser


def _make_extractor(settings: Settings, conn: sqlite3.Connection, clock: SystemClock):
    provider = settings.llm_provider.strip().lower()
    if provider == "fake":
        return FakeExtractor()
    if provider == "anthropic":
        return AnthropicExtractor(
            api_key=settings.anthropic_api_key,
            model=settings.llm_model,
            conn=conn,
            clock=clock,
            max_calls_per_day=settings.llm_max_calls_per_day,
        )
    raise ExtractionError(f"unknown LLM_PROVIDER: {settings.llm_provider}")


def _load_image(path: Path) -> ImageInput | None:
    try:
        data, media_type = normalise_image(path.read_bytes())
    except (OSError, ImagePreprocessError) as exc:
        print(f"Could not process {path.name}: {exc}", file=sys.stderr)
        return None
    return ImageInput(data=data, media_type=media_type)


def _describe(operation: Operation) -> str:
    if isinstance(operation, CreateTask):
        due = operation.due_date.isoformat() if operation.due_date else "no date"
        return (
            f"create_task: {operation.title} ({operation.kind}, {due},"
            f" {operation.due_date_source})\n  from: {operation.source_text}"
        )
    if isinstance(operation, CompleteTask):
        return (
            f"complete_task: #{operation.task_id} evidence={operation.evidence!r}"
            f"\n  from: {operation.source_text}"
        )
    if isinstance(operation, RescheduleTask):
        return (
            f"reschedule_task: #{operation.task_id} -> {operation.new_due_date.isoformat()}"
            f"\n  from: {operation.source_text}"
        )
    if isinstance(operation, AddNote):
        return f"add_note: {operation.body}\n  from: {operation.source_text}"
    if isinstance(operation, FlagAmbiguous):
        ids = ", ".join(f"#{item}" for item in operation.candidate_task_ids) or "none"
        return (
            f"flag_ambiguous: {operation.reason} (candidates: {ids})"
            f"\n  from: {operation.source_text}"
        )
    return f"unknown operation: {operation!r}"  # pragma: no cover - union is exhaustive


def _print_result(*, operations: Sequence[Operation], transcription: str | None, proposal_id):
    print(f"Transcription: {transcription if transcription is not None else '(not stored)'}")
    print("Proposed operations:")
    if operations:
        for number, operation in enumerate(operations, 1):
            print(f"{number}. {_describe(operation)}")
    else:
        print("  (none)")
    if proposal_id is not None:
        print(f"Pending proposal #{proposal_id} stored in the database.")


def _cmd_ingest(args: argparse.Namespace, settings: Settings) -> int:
    clock = SystemClock()
    image = _load_image(args.image)
    if image is None:
        return 1
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        context = build_pipeline_context(
            conn,
            clock=clock,
            tz=settings.tz,
            conventions=load_conventions(settings.conventions_path),
            max_tasks=settings.context_max_tasks,
        )
        extractor = _make_extractor(settings, conn, clock)
        if args.dry_run:
            result = asyncio.run(
                preview_images(
                    conn,
                    [image],
                    extractor=extractor,
                    context=context,
                    clock=clock,
                    working_days=settings.working_day_set,
                )
            )
        else:
            result = asyncio.run(
                ingest_images(
                    conn,
                    [image],
                    sha256=album_sha256([image.data]),
                    extractor=extractor,
                    context=context,
                    clock=clock,
                    working_days=settings.working_day_set,
                    store_transcripts=settings.store_transcripts,
                )
            )
        if result.duplicate:
            print("Already processed: this image hash is in uploads.")
            return 0
        _print_result(
            operations=result.operations,
            transcription=result.transcription,
            proposal_id=result.proposal_id,
        )
        return 0
    finally:
        conn.close()


def _cmd_migrate(settings: Settings) -> int:
    conn = connect(settings.database_path)
    try:
        print(f"Database schema version: {migrate(conn)}")
        return 0
    finally:
        conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = load_settings()
        if args.command == "ingest":
            return _cmd_ingest(args, settings)
        return _cmd_migrate(settings)
    except (ExtractionError, ImagePreprocessError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

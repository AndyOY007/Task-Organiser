"""Command-line entry point. All commands call the same core functions as the bot."""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from collections.abc import Sequence
from datetime import date
from getpass import getpass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from taskscribe.adapters.llm.base import ExtractionError
from taskscribe.adapters.llm.factory import make_extractor, make_narrator
from taskscribe.adapters.llm.images import ImagePreprocessError, album_sha256, normalise_image
from taskscribe.adapters.llm.prompt import load_conventions
from taskscribe.config import Settings, load_settings
from taskscribe.core.clock import Clock, SystemClock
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
from taskscribe.core.repo import export_rows, list_open_tasks
from taskscribe.core.reports import (
    build_digest,
    build_weekly_report,
    render_digest,
    render_weekly_report,
    week_start_for,
)
from taskscribe.evaluate import format_scores, iter_case_dirs, load_case, run_evaluation
from taskscribe.scheduler import save_report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="taskscribe")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="interactively write .env and initialise the database")
    init.add_argument("--env-file", type=Path, default=Path(".env"))

    ingest = commands.add_parser("ingest", help="extract operations from a local image")
    ingest.add_argument("image", type=Path)
    ingest.add_argument(
        "--dry-run",
        action="store_true",
        help="print the proposed operations without storing anything",
    )

    digest = commands.add_parser("digest", help="print today's digest")
    digest.add_argument("--now", action="store_true", help="compute the digest for today")

    report = commands.add_parser("report", help="print and save a weekly report")
    report.add_argument("--week", action="store_true", help="report for the configured week")
    report.add_argument("--date", type=date.fromisoformat, help="ISO week start override")

    commands.add_parser("tasks", help="list open tasks")

    export = commands.add_parser("export", help="dump tasks and events as JSON")
    export.add_argument("--output", type=Path, help="write JSON to a file instead of stdout")

    eval_cmd = commands.add_parser("eval", help="score labelled evaluation cases offline")
    eval_cmd.add_argument("directory", type=Path, help="one case directory or a parent directory")
    eval_cmd.add_argument("--date", type=date.fromisoformat, help="override today for fixed cases")

    commands.add_parser("migrate", help="apply database migrations")
    commands.add_parser("run", help="start the Telegram bot and scheduler")
    return parser


def _make_extractor(settings: Settings, conn: sqlite3.Connection, clock: Clock):
    return make_extractor(settings, conn, clock)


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


def _prompt(label: str, default: str = "", *, required: bool = False, secret: bool = False) -> str:
    suffix = f" [{default}]" if default and not secret else ""
    value = (getpass(label + ": ") if secret else input(label + suffix + ": ")).strip()
    value = value or default
    if required and not value:
        raise ValueError(f"{label} is required")
    return value


def _cmd_init(args: argparse.Namespace) -> int:
    path: Path = args.env_file
    if path.exists():
        answer = input(f"{path} already exists. Overwrite? [y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Aborted; nothing was changed.")
            return 1

    print("Interactive setup. Secrets are written only to the .env file, never to logs.")
    timezone = _prompt("Timezone (for example UTC)", required=True)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown timezone: {timezone}") from exc

    database = _prompt("Database path", "taskscribe.sqlite3")
    allowed = _prompt("Allowed Telegram user IDs (comma-separated)", required=True)
    provider = _prompt("LLM provider (anthropic or fake)", "anthropic")
    values = {
        "DATABASE_PATH": database,
        "TIMEZONE": timezone,
        "ALLOWED_TELEGRAM_USER_IDS": allowed,
        "LLM_PROVIDER": provider,
        "TELEGRAM_BOT_TOKEN": _prompt("Telegram bot token (blank to set later)", secret=True),
    }
    if provider.strip().lower() == "anthropic":
        values["ANTHROPIC_API_KEY"] = _prompt("Anthropic API key (blank to set later)", secret=True)
    lines = [f"{key}={json.dumps(value)}" for key, value in values.items() if value]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)

    settings = Settings(
        _env_file=None,
        database_path=Path(database),
        timezone=timezone,
        allowed_telegram_user_ids=allowed,
        llm_provider=provider,
        telegram_bot_token=values["TELEGRAM_BOT_TOKEN"] or None,
        anthropic_api_key=values.get("ANTHROPIC_API_KEY") or None,
    )
    _ = settings.allowed_ids  # validate the allowlist before writing the database
    conn = connect(settings.database_path)
    try:
        migrate(conn)
    finally:
        conn.close()
    print(f"Wrote {path} and applied database migrations.")
    return 0


def _cmd_migrate(settings: Settings) -> int:
    conn = connect(settings.database_path)
    try:
        print(f"Database schema version: {migrate(conn)}")
        return 0
    finally:
        conn.close()


def _cmd_digest(args: argparse.Namespace, settings: Settings) -> int:
    if not args.now:
        print("Usage: taskscribe digest --now", file=sys.stderr)
        return 1
    clock = SystemClock()
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        print(render_digest(build_digest(conn, clock.today(settings.tz))))
        return 0
    finally:
        conn.close()


def _cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    if not args.week:
        print("Usage: taskscribe report --week [--date YYYY-MM-DD]", file=sys.stderr)
        return 1
    clock = SystemClock()
    today = clock.today(settings.tz)
    start = args.date or week_start_for(today, settings.weekly_report_day)
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        report = build_weekly_report(
            conn,
            start,
            tz=settings.tz,
            threshold=settings.report_reschedule_threshold,
            today=today,
        )
        numbers = render_weekly_report(report)
        text = numbers
        if settings.report_narrative:
            narrative = asyncio.run(make_narrator(settings, conn, clock).narrate(numbers))
            if narrative:
                text = (
                    f"{numbers}\n\nNarrative (generated; the figures above are authoritative):\n"
                    f"{narrative}"
                )
        path = save_report(settings.reports_dir, f"weekly-{start.isoformat()}.md", text)
        print(text)
        print(f"Saved: {path}")
        return 0
    finally:
        conn.close()


def _cmd_tasks(settings: Settings) -> int:
    clock = SystemClock()
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        tasks = list_open_tasks(conn, clock.today(settings.tz))
        if not tasks:
            print("No open tasks.")
            return 0
        for task in tasks:
            due = task.due_date.isoformat() if task.due_date else "no date"
            print(f"#{task.id} {task.title} (due {due})")
        return 0
    finally:
        conn.close()


def _cmd_export(args: argparse.Namespace, settings: Settings) -> int:
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        data = {
            "tasks": export_rows(conn, "tasks"),
            "task_events": export_rows(conn, "task_events"),
        }
        text = json.dumps(data, indent=2)
        if args.output:
            args.output.write_text(text + "\n", encoding="utf-8")
            print(f"Exported: {args.output}")
        else:
            print(text)
        return 0
    finally:
        conn.close()


def _cmd_eval(args: argparse.Namespace, settings: Settings) -> int:
    cases = [load_case(path) for path in iter_case_dirs(args.directory)]
    clock = SystemClock()
    today = args.date or clock.today(settings.tz)
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        scores = asyncio.run(
            run_evaluation(
                cases=cases,
                extractor=_make_extractor(settings, conn, clock),
                today=today,
                timezone_name=settings.timezone,
                conventions=load_conventions(settings.conventions_path),
                working_days=settings.working_day_set,
            )
        )
    finally:
        conn.close()
    print(format_scores(scores))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "init":
            return _cmd_init(args)
        settings = load_settings()
        if args.command == "ingest":
            return _cmd_ingest(args, settings)
        if args.command == "digest":
            return _cmd_digest(args, settings)
        if args.command == "report":
            return _cmd_report(args, settings)
        if args.command == "tasks":
            return _cmd_tasks(settings)
        if args.command == "export":
            return _cmd_export(args, settings)
        if args.command == "eval":
            return _cmd_eval(args, settings)
        if args.command == "migrate":
            return _cmd_migrate(settings)
        from taskscribe.adapters.telegram.bot import run_bot

        run_bot(settings)
        return 0
    except (
        ExtractionError,
        ImagePreprocessError,
        RuntimeError,
        ValueError,
        OSError,
        sqlite3.Error,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - convenience for `python -m taskscribe.cli`
    raise SystemExit(main())

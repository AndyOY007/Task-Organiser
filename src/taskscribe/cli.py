"""Command-line entry point. All commands call the same core functions as the bot."""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from getpass import getpass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from taskscribe.adapters.llm.base import LlmError
from taskscribe.adapters.llm.check import run_provider_check
from taskscribe.adapters.llm.images import ImagePreprocessError, album_sha256, normalise_image
from taskscribe.adapters.llm.prompt import load_conventions, load_glossary
from taskscribe.adapters.llm.registry import (
    build_chat,
    build_extractor,
    build_narrator,
    load_presets,
    log_startup_warnings,
    validate_configuration,
)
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
from taskscribe.evaluate import (
    format_comparison,
    format_scores,
    iter_case_dirs,
    load_case,
    run_evaluation,
)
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
    eval_cmd.add_argument(
        "--slot",
        choices=("extractor", "transcriber", "interpreter"),
        help="force single-stage (extractor) or two-stage (transcriber, interpreter) for this run",
    )
    eval_cmd.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("CONFIG_A.env", "CONFIG_B.env"),
        help="run two env files over the same cases and print the results side by side",
    )

    check = commands.add_parser(
        "provider-check", help="short diagnostic of a configured model slot"
    )
    check.add_argument("--slot", choices=("extractor", "transcriber", "interpreter"))
    check.add_argument(
        "--canary-tokens", type=int, help="size of the context canary prompt (default: automatic)"
    )

    commands.add_parser("migrate", help="apply database migrations")
    commands.add_parser("run", help="start the Telegram bot and scheduler")
    return parser


def _make_extractor(settings: Settings, conn: sqlite3.Connection, clock: Clock):
    log_startup_warnings(validate_configuration(settings))
    return build_extractor(settings, conn, clock)


def _load_image(path: Path, max_edge: int) -> ImageInput | None:
    try:
        data, media_type = normalise_image(path.read_bytes(), max_edge)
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


def _print_result(result) -> None:
    transcription = result.transcription
    print(f"Transcription: {transcription if transcription is not None else '(not stored)'}")
    if result.nothing_found:
        print("Nothing found: the model returned no operations for this page.")
        return
    print("Proposed operations:")
    for number, operation in enumerate(result.operations, 1):
        print(f"{number}. {_describe(operation)}")
    if result.guards_fired:
        print("Guards fired:")
        for reason in result.guards_fired:
            print(f"  - {reason}")
    else:
        print("Guards fired: none")
    if result.mass_change:
        print("WARNING: this would change more than the configured share of your open tasks.")
    for warning in result.warnings:
        print(f"Note: {warning}")
    if result.usage is not None:
        print(f"Tokens: in={result.usage.input_tokens} out={result.usage.output_tokens}")
    if result.proposal_id is not None:
        print(f"Pending proposal #{result.proposal_id} stored in the database.")


def _cmd_ingest(args: argparse.Namespace, settings: Settings) -> int:
    clock = SystemClock()
    image = _load_image(args.image, settings.max_image_edge)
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
            glossary=load_glossary(settings.glossary_path),
            max_tasks=settings.max_context_tasks,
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
                    guard_config=settings.guard_config,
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
                    guard_config=settings.guard_config,
                )
            )
        if result.duplicate:
            print("Already processed: this image hash is in uploads.")
            return 0
        _print_result(result)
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


def _choose_provider() -> dict[str, str]:
    """Ask which model to use and return the EXTRACTOR_* values for the .env file."""
    presets = load_presets()
    names = list(presets)
    print("\nChoose a model provider for reading your notes:")
    for number, name in enumerate(names, 1):
        print(f"  {number}. {name}: {presets[name]['description']} (example only, unverified)")
    anthropic_number = len(names) + 1
    print(f"  {anthropic_number}. anthropic: Claude (needs: pip install taskscribe[anthropic])")
    print(f"  {anthropic_number + 1}. fake: offline test provider, no key")
    choice = _prompt("Number", "1")
    try:
        index = int(choice)
    except ValueError as exc:
        raise ValueError("enter one of the listed numbers") from exc
    values: dict[str, str] = {}
    if 1 <= index <= len(names):
        preset = presets[names[index - 1]]
        print(f"Provider docs, check before use: {preset['docs']}")
        values["EXTRACTOR_PROVIDER"] = "openai_compat"
        values["EXTRACTOR_BASE_URL"] = _prompt("Base URL", preset["base_url"], required=True)
        values["EXTRACTOR_MODEL"] = _prompt(
            "Model name (from the provider's own current list)", required=True
        )
        values["EXTRACTOR_API_KEY"] = _prompt("API key (blank if none)", secret=True)
        for key in ("caps_tool_calling", "caps_json_schema", "caps_max_images"):
            if key in preset:
                values[f"EXTRACTOR_{key.upper()}"] = str(preset[key]).lower()
    elif index == anthropic_number:
        values["EXTRACTOR_PROVIDER"] = "anthropic"
        values["EXTRACTOR_MODEL"] = _prompt(
            "Model name (from Anthropic's model list)", required=True
        )
        values["EXTRACTOR_API_KEY"] = _prompt("Anthropic API key", secret=True, required=True)
        values["LLM_PROFILE"] = "large"
    elif index == anthropic_number + 1:
        values["EXTRACTOR_PROVIDER"] = "fake"
    else:
        raise ValueError("enter one of the listed numbers")
    return values


def _cmd_init(args: argparse.Namespace) -> int:
    path: Path = args.env_file
    if path.exists():
        answer = input(f"{path} already exists. Overwrite? [y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Aborted; nothing was changed.")
            return 1

    print("Interactive setup. Secrets are written only to the .env file, never to logs.")
    timezone = _prompt("Timezone, an IANA name such as Europe/Berlin (no default)", required=True)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown timezone: {timezone}") from exc

    database = _prompt("Database path", "taskscribe.sqlite3")
    allowed = _prompt("Allowed Telegram user IDs (comma-separated)", required=True)
    values = {
        "DATABASE_PATH": database,
        "TIMEZONE": timezone,
        "ALLOWED_TELEGRAM_USER_IDS": allowed,
        "TELEGRAM_BOT_TOKEN": _prompt("Telegram bot token (blank to set later)", secret=True),
    }
    values.update(_choose_provider())
    values.setdefault("LLM_PROFILE", _prompt("Profile: small (free or local) or large", "small"))

    probe = Settings(_env_file=None, **{k.lower(): v for k, v in values.items() if v})
    if probe.extractor_provider != "fake" and not resolve_slot_is_local(probe):
        print(
            "\nPrivacy: your note images and open-task text will leave this machine and go to "
            f"{probe.extractor_provider} ({probe.extractor_base_url or 'its API'}). Free hosted "
            "tiers may use submitted content differently from paid tiers; read the provider's "
            "current terms and use non-sensitive notes while evaluating."
        )
        accepted = _prompt("Allow this? [y/N]", "n").lower() in {"y", "yes"}
        values["ACK_REMOTE_LLM"] = "true" if accepted else "false"
        if not accepted:
            print("Not acknowledged: the bot will refuse to start until ACK_REMOTE_LLM=true.")

    lines = [f"{key}={json.dumps(value)}" for key, value in values.items() if value]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o600)

    settings = Settings(_env_file=None, **{k.lower(): v for k, v in values.items() if v})
    _ = settings.allowed_ids  # validate the allowlist before writing the database
    conn = connect(settings.database_path)
    try:
        migrate(conn)
    finally:
        conn.close()
    print(f"Wrote {path} and applied database migrations.")
    print("Next: run `taskscribe provider-check`, then `taskscribe run`.")
    return 0


def resolve_slot_is_local(settings: Settings) -> bool:
    from taskscribe.adapters.llm.registry import resolve_capabilities

    return all(
        resolve_capabilities(settings.slot(name)).local for name in settings.active_slot_names
    )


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
            narrative = asyncio.run(build_narrator(settings, conn, clock).narrate(numbers))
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


def _eval_settings(settings: Settings, slot: str | None) -> Settings:
    """``--slot`` forces single-stage (extractor) or two-stage (transcriber, interpreter)."""
    if slot is None:
        return settings
    pipeline = "single" if slot == "extractor" else "two_stage"
    return settings.model_copy(update={"llm_pipeline": pipeline})


def _evaluate(settings: Settings, cases, conn, clock, today) -> object:
    return asyncio.run(
        run_evaluation(
            cases=cases,
            extractor=_make_extractor(settings, conn, clock),
            today=today,
            timezone_name=settings.timezone,
            conventions=load_conventions(settings.conventions_path),
            glossary=load_glossary(settings.glossary_path),
            working_days=settings.working_day_set,
            # Shipped cases use fixed far-future dates so they never become "past";
            # widen the horizon so those dates do not trip the plausibility guard.
            guard_config=replace(settings.guard_config, future_horizon_days=36500),
        )
    )


def _cmd_eval(args: argparse.Namespace, settings: Settings) -> int:
    cases = [load_case(path) for path in iter_case_dirs(args.directory)]
    clock = SystemClock()
    today = args.date or clock.today(settings.tz)
    conn = connect(settings.database_path)
    try:
        migrate(conn)
        if args.compare:
            results = []
            for env_file in args.compare:
                other = Settings(_env_file=env_file)
                other = _eval_settings(other, args.slot)
                results.append((env_file.name, _evaluate(other, cases, conn, clock, today)))
            print(format_comparison(results[0], results[1]))
        else:
            scores = _evaluate(_eval_settings(settings, args.slot), cases, conn, clock, today)
            print(format_scores(scores))
    finally:
        conn.close()
    return 0


def _cmd_provider_check(args: argparse.Namespace, settings: Settings) -> int:
    log_startup_warnings(validate_configuration(settings))
    clock = SystemClock()
    names = [args.slot] if args.slot else list(settings.active_slot_names)
    conn = connect(settings.database_path)
    status = 0
    try:
        migrate(conn)
        for name in names:
            chat = build_chat(
                settings.slot(name),
                conn=conn,
                clock=clock,
                max_calls_per_day=settings.llm_max_calls_per_day,
            )
            report = asyncio.run(
                run_provider_check(
                    chat,
                    slot=name,
                    needs_vision=name != "interpreter",
                    canary_tokens=args.canary_tokens,
                )
            )
            print(report.render())
            if not report.ok:
                status = 1
    finally:
        conn.close()
    return status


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
        if args.command == "provider-check":
            return _cmd_provider_check(args, settings)
        if args.command == "migrate":
            return _cmd_migrate(settings)
        from taskscribe.adapters.telegram.bot import run_bot

        run_bot(settings)
        return 0
    except (
        LlmError,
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

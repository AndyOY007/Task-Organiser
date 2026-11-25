"""Telegram handlers with allowlist-first access control."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import wraps
from logging import getLogger
from pathlib import Path
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from taskscribe.adapters.llm.base import ExtractionError
from taskscribe.adapters.llm.factory import make_extractor, make_narrator
from taskscribe.adapters.llm.images import album_sha256, normalise_image
from taskscribe.adapters.llm.prompt import load_conventions
from taskscribe.adapters.telegram.render import (
    digest_keyboard,
    esc,
    flat,
    paginate,
    render_diff,
    render_help,
    render_open_tasks,
    render_report,
    render_today,
)
from taskscribe.config import WEEKDAYS, Settings
from taskscribe.core.clock import Clock, SystemClock
from taskscribe.core.db import connect, migrate
from taskscribe.core.events import EventDispatcher
from taskscribe.core.models import ImageInput, TaskStatus
from taskscribe.core.ops import (
    apply_proposal,
    cancel_proposal,
    complete_task_command,
    drop_task_command,
    move_task_command,
)
from taskscribe.core.pipeline import Extractor, build_pipeline_context, ingest_images
from taskscribe.core.repo import (
    TaskNotFoundError,
    TaskNotOpenError,
    get_task,
    list_open_tasks,
)
from taskscribe.core.reports import build_digest, build_weekly_report, week_start_for
from taskscribe.scheduler import SchedulerDeps, start_scheduler

logger = getLogger(__name__)


@dataclass
class AlbumBuffer:
    file_ids: list[str] = field(default_factory=list)
    task: asyncio.Task | None = None


@dataclass
class BotDeps:
    settings: Settings
    clock: Clock
    connect: Callable[[], sqlite3.Connection]
    make_extractor: Callable[[sqlite3.Connection], Extractor]
    dispatcher: EventDispatcher | None = None
    album_delay: float = 2.0
    albums: dict[str, AlbumBuffer] = field(default_factory=dict)
    background: set[asyncio.Task] = field(default_factory=set)


class TelegramMessageSender:
    """Scheduler delivery to the first configured user; no content is logged."""

    def __init__(self, bot: Any, chat_id: int) -> None:
        self.bot = bot
        self.chat_id = chat_id

    async def send_message(
        self, text: str, *, parse_mode: str | None = None, reply_markup: Any | None = None
    ) -> None:
        await self.bot.send_message(
            chat_id=self.chat_id, text=text, parse_mode=parse_mode, reply_markup=reply_markup
        )

    async def send_document(self, path: Path, *, caption: str | None = None) -> None:
        with path.open("rb") as handle:
            await self.bot.send_document(chat_id=self.chat_id, document=handle, caption=caption)


def _deps(context: ContextTypes.DEFAULT_TYPE) -> BotDeps:
    return context.application.bot_data["deps"]


def _allowed(update: Update, deps: BotDeps) -> bool:
    user = update.effective_user
    return user is not None and user.id in deps.settings.allowed_ids


def _warn_unauthorised(update: Update) -> None:
    user = update.effective_user
    logger.warning("ignored update from unauthorised user id=%s", getattr(user, "id", None))


def guarded(handler: Callable):
    """Every handler checks the allowlist before touching updates or the database."""

    @wraps(handler)
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        deps = _deps(context)
        if not _allowed(update, deps):
            _warn_unauthorised(update)
            return
        await handler(update, context, deps)

    return wrapped


async def _reply_pages(
    update: Update,
    text: str,
    *,
    parse_mode: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    message = update.effective_message
    if message is None:
        return
    for index, page in enumerate(paginate(text)):
        markup = reply_markup if index == 0 else None
        await message.reply_text(page, parse_mode=parse_mode, reply_markup=markup)


def _command_args(update: Update, context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    args = getattr(context, "args", None)
    if args is not None:
        return [str(arg) for arg in args]
    text = getattr(update.effective_message, "text", "") or ""
    return text.split()[1:]


def _parse_task_date(value: str, today: date) -> date:
    lowered = value.strip().lower()
    if lowered == "today":
        return today
    if lowered == "tomorrow":
        return today + timedelta(days=1)
    if lowered in WEEKDAYS:
        target = WEEKDAYS.index(lowered)
        return today + timedelta(days=(target - today.weekday()) % 7)
    return date.fromisoformat(value)


def _diff_keyboard(proposal_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Confirm", callback_data=f"p:c:{proposal_id}"),
                InlineKeyboardButton("Cancel", callback_data=f"p:x:{proposal_id}"),
            ]
        ]
    )


@guarded
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    await _reply_pages(update, render_help(), parse_mode="HTML")


@guarded
async def today_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    today = deps.clock.today(deps.settings.tz)
    with closing(deps.connect()) as conn:
        migrate(conn)
        digest = build_digest(conn, today)
    keyboard = digest_keyboard([*digest.due_today, *digest.overdue])
    await _reply_pages(update, render_today(digest), parse_mode="HTML", reply_markup=keyboard)


@guarded
async def open_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    today = deps.clock.today(deps.settings.tz)
    with closing(deps.connect()) as conn:
        migrate(conn)
        tasks = list_open_tasks(conn, today)
    await _reply_pages(update, render_open_tasks(tasks), parse_mode="HTML")


@guarded
async def done_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    args = _command_args(update, context)
    if len(args) != 1 or not args[0].isdigit():
        await _reply_pages(update, "Usage: /done &lt;id&gt;", parse_mode="HTML")
        return
    task_id = int(args[0])
    with closing(deps.connect()) as conn:
        migrate(conn)
        try:
            complete_task_command(conn, task_id, clock=deps.clock, dispatcher=deps.dispatcher)
        except (TaskNotFoundError, TaskNotOpenError) as exc:
            await _reply_pages(update, esc(exc), parse_mode="HTML")
            return
    await _reply_pages(update, f"Done #{task_id}", parse_mode=None)


@guarded
async def drop_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    args = _command_args(update, context)
    if len(args) != 1 or not args[0].isdigit():
        await _reply_pages(update, "Usage: /drop &lt;id&gt;", parse_mode="HTML")
        return
    task_id = int(args[0])
    with closing(deps.connect()) as conn:
        migrate(conn)
        try:
            drop_task_command(conn, task_id, clock=deps.clock, dispatcher=deps.dispatcher)
        except (TaskNotFoundError, TaskNotOpenError) as exc:
            await _reply_pages(update, esc(exc), parse_mode="HTML")
            return
    await _reply_pages(update, f"Dropped #{task_id}", parse_mode=None)


@guarded
async def move_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    args = _command_args(update, context)
    if len(args) != 2 or not args[0].isdigit():
        await _reply_pages(
            update,
            "Usage: /move &lt;id&gt; &lt;date&gt; (ISO, today, tomorrow or a weekday)",
            parse_mode="HTML",
        )
        return
    task_id = int(args[0])
    try:
        target = _parse_task_date(args[1], deps.clock.today(deps.settings.tz))
    except ValueError:
        await _reply_pages(update, "That date was not understood.", parse_mode=None)
        return
    with closing(deps.connect()) as conn:
        migrate(conn)
        try:
            move_task_command(conn, task_id, target, clock=deps.clock, dispatcher=deps.dispatcher)
        except (TaskNotFoundError, TaskNotOpenError) as exc:
            await _reply_pages(update, esc(exc), parse_mode="HTML")
            return
    await _reply_pages(update, f"Moved #{task_id} to {target.isoformat()}", parse_mode=None)


@guarded
async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    today = deps.clock.today(deps.settings.tz)
    week_start = week_start_for(today, deps.settings.weekly_report_day)
    with closing(deps.connect()) as conn:
        migrate(conn)
        report = build_weekly_report(
            conn,
            week_start,
            tz=deps.settings.tz,
            threshold=deps.settings.report_reschedule_threshold,
            today=today,
        )
    await _reply_pages(update, render_report(report))


def _message_file_ids(update: Update) -> list[str]:
    message = update.effective_message
    if message is None:
        return []
    photo = getattr(message, "photo", None)
    if photo:
        return [photo[-1].file_id]
    document = getattr(message, "document", None)
    if document is not None:
        return [document.file_id]
    return []


async def _normalise_pages(
    deps: BotDeps, context, file_ids: list[str]
) -> tuple[list[ImageInput], list[str]]:
    images: list[ImageInput] = []
    warnings: list[str] = []
    for number, file_id in enumerate(file_ids, 1):
        try:
            file = await context.bot.get_file(file_id)
            raw = bytes(await file.download_as_bytearray())
            data, media_type = normalise_image(raw)
            images.append(ImageInput(data=data, media_type=media_type))
        except Exception as exc:  # one bad page must not abort the rest
            logger.debug("image preprocessing failed: %s", type(exc).__name__)
            warnings.append(f"Page {number} could not be processed.")
    return images, warnings


async def _process_upload(
    deps: BotDeps, update: Update, context, file_ids: list[str], warnings: list[str]
) -> None:
    images, page_warnings = await _normalise_pages(deps, context, file_ids)
    warnings = [*warnings, *page_warnings]
    if not images:
        await _reply_pages(update, "No page could be processed.", parse_mode=None)
        return
    try:
        with closing(deps.connect()) as conn:
            migrate(conn)
            pipeline_context = build_pipeline_context(
                conn,
                clock=deps.clock,
                tz=deps.settings.tz,
                conventions=load_conventions(deps.settings.conventions_path),
                max_tasks=deps.settings.context_max_tasks,
            )
            result = await ingest_images(
                conn,
                images,
                sha256=album_sha256([image.data for image in images]),
                extractor=deps.make_extractor(conn),
                context=pipeline_context,
                clock=deps.clock,
                working_days=deps.settings.working_day_set,
                store_transcripts=deps.settings.store_transcripts,
            )
        if result.duplicate:
            await _reply_pages(
                update, "Already processed: this page was uploaded before.", parse_mode=None
            )
            return
        assert result.proposal_id is not None
        text = render_diff(result.operations, result.proposal_id)
        if warnings:
            text += "\n\n" + "\n".join(flat(warning) for warning in warnings)
        await _reply_pages(
            update, text, parse_mode="HTML", reply_markup=_diff_keyboard(result.proposal_id)
        )
    except ExtractionError as exc:
        await _reply_pages(update, f"Extraction failed: {esc(exc)}", parse_mode="HTML")
    except Exception as exc:
        logger.error("ingest failed: %s", type(exc).__name__)
        await _reply_pages(update, "Processing failed; please try again.", parse_mode=None)


async def _finish_album(media_group_id: str, deps: BotDeps, update: Update, context) -> None:
    await asyncio.sleep(deps.album_delay)
    buffer = deps.albums.pop(media_group_id, None)
    if buffer is not None:
        await _process_upload(deps, update, context, buffer.file_ids, [])


@guarded
async def photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    file_ids = _message_file_ids(update)
    if not file_ids:
        return
    media_group_id = getattr(update.effective_message, "media_group_id", None)
    if media_group_id:
        buffer = deps.albums.setdefault(media_group_id, AlbumBuffer())
        buffer.file_ids.extend(file_ids)
        if buffer.task is None:
            task = asyncio.create_task(_finish_album(media_group_id, deps, update, context))
            buffer.task = task
            deps.background.add(task)
            task.add_done_callback(deps.background.discard)
        return
    await _process_upload(deps, update, context, file_ids, [])


async def _finish_callback(query: Any, text: str) -> None:
    try:
        await query.edit_message_text(text=text, reply_markup=InlineKeyboardMarkup([]))
    except BadRequest:
        pass


@guarded
async def callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE, deps: BotDeps) -> None:
    query = update.callback_query
    data = query.data or ""
    await query.answer()
    try:
        kind, action, raw_id = data.split(":")
        task_or_proposal_id = int(raw_id)
    except ValueError:
        await _finish_callback(query, "Unknown action.")
        return

    if kind == "p":
        with closing(deps.connect()) as conn:
            migrate(conn)
            if action == "c":
                result = apply_proposal(
                    conn, task_or_proposal_id, clock=deps.clock, dispatcher=deps.dispatcher
                )
                text = (
                    f"Applied proposal #{task_or_proposal_id}."
                    if result.applied
                    else "That proposal was already resolved."
                )
            elif action == "x":
                cancelled = cancel_proposal(conn, task_or_proposal_id, clock=deps.clock)
                text = (
                    f"Cancelled proposal #{task_or_proposal_id}."
                    if cancelled
                    else "That proposal was already resolved."
                )
            else:
                text = "Unknown action."
        await _finish_callback(query, text)
        return

    if kind == "d":
        today = deps.clock.today(deps.settings.tz)
        with closing(deps.connect()) as conn:
            migrate(conn)
            task = get_task(conn, task_or_proposal_id)
            if task is None or task.status is not TaskStatus.OPEN:
                text = "That task is already resolved."
            elif action == "done":
                complete_task_command(
                    conn,
                    task.id,
                    clock=deps.clock,
                    source="button",
                    dispatcher=deps.dispatcher,
                )
                text = f"Done #{task.id}"
            elif action == "tmr":
                tomorrow = today + timedelta(days=1)
                if task.due_date == tomorrow:
                    text = f"#{task.id} is already due tomorrow."
                else:
                    move_task_command(
                        conn,
                        task.id,
                        tomorrow,
                        clock=deps.clock,
                        source="button",
                        dispatcher=deps.dispatcher,
                    )
                    text = f"Moved #{task.id} to {tomorrow.isoformat()}"
            else:
                text = "Unknown action."
        await _finish_callback(query, text)
        return

    await _finish_callback(query, "Unknown action.")


def register_handlers(application: Any, deps: BotDeps) -> None:
    application.add_handler(CommandHandler(["start", "help"], help_command, block=False))
    application.add_handler(CommandHandler("today", today_command, block=False))
    application.add_handler(CommandHandler("open", open_command, block=False))
    application.add_handler(CommandHandler("done", done_command, block=False))
    application.add_handler(CommandHandler("move", move_command, block=False))
    application.add_handler(CommandHandler("drop", drop_command, block=False))
    application.add_handler(CommandHandler("report", report_command, block=False))
    application.add_handler(
        MessageHandler(filters.PHOTO | filters.Document.IMAGE, photo_message, block=False)
    )
    application.add_handler(
        CallbackQueryHandler(callback_query, pattern=r"^(p:(c|x)|d:(done|tmr)):\d+$", block=False)
    )


def _validate_startup(settings: Settings) -> None:
    if not settings.allowed_ids:
        raise RuntimeError("ALLOWED_TELEGRAM_USER_IDS is empty; refusing to start")
    if settings.telegram_bot_token is None:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set; see .env.example")
    if settings.llm_provider.strip().lower() == "anthropic" and not settings.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set; see .env.example")


async def _post_init(application: Any) -> None:
    deps: BotDeps = application.bot_data["deps"]
    sender = TelegramMessageSender(application.bot, deps.settings.allowed_ids[0])

    def build_narrator(conn: sqlite3.Connection):
        return make_narrator(deps.settings, conn, deps.clock)

    scheduled = SchedulerDeps(
        settings=deps.settings,
        clock=deps.clock,
        connect=deps.connect,
        sender=sender,
        narrator_factory=build_narrator if deps.settings.report_narrative else None,
    )
    application.bot_data["scheduler"] = await start_scheduler(scheduled)


async def _post_shutdown(application: Any) -> None:
    scheduler = application.bot_data.get("scheduler")
    if scheduler is not None:
        scheduler.shutdown(wait=False)


def run_bot(settings: Settings) -> None:
    """Start long polling with the in-process scheduler attached."""
    _validate_startup(settings)
    conn = connect(settings.database_path)
    try:
        migrate(conn)
    finally:
        conn.close()
    clock = SystemClock()
    deps = BotDeps(
        settings=settings,
        clock=clock,
        connect=lambda: connect(settings.database_path),
        make_extractor=lambda connection: make_extractor(settings, connection, clock),
    )
    application = (
        ApplicationBuilder()
        .token(
            settings.telegram_bot_token.get_secret_value()  # type: ignore[union-attr]
        )
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    application.bot_data["deps"] = deps
    register_handlers(application, deps)
    application.run_polling()

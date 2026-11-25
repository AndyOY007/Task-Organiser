from __future__ import annotations

import asyncio
import logging
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.adapters.telegram import bot as telegram_bot
from taskscribe.adapters.telegram.render import esc, flat, paginate
from taskscribe.config import Settings
from taskscribe.core.db import transaction
from taskscribe.core.events import EventDispatcher
from taskscribe.core.models import CreateTask, ExtractionResult
from taskscribe.core.repo import create_task

ALLOWED_ID = 123


class ConnectionProxy:
    """Lets handlers close their connection without closing the test fixture's."""

    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self) -> None:
        pass


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        database_path=tmp_path / "bot.sqlite3",
        timezone="UTC",
        conventions_path=tmp_path / "missing.md",
        allowed_telegram_user_ids=str(ALLOWED_ID),
        llm_provider="fake",
    )


@pytest.fixture
def extractor():
    return FakeExtractor()


@pytest.fixture
def deps(conn, clock, settings, extractor, sink):
    return telegram_bot.BotDeps(
        settings=settings,
        clock=clock,
        connect=lambda: ConnectionProxy(conn),
        make_extractor=lambda _: extractor,
        dispatcher=EventDispatcher([sink]),
        album_delay=0.01,
    )


def _context(deps):
    return SimpleNamespace(
        application=SimpleNamespace(bot_data={"deps": deps}),
        args=[],
        bot=SimpleNamespace(get_file=AsyncMock()),
    )


def _message(*, user_id=ALLOWED_ID, text=None, photo=None, document=None, media_group_id=None):
    message = SimpleNamespace(
        reply_text=AsyncMock(),
        text=text,
        photo=photo,
        document=document,
        media_group_id=media_group_id,
    )
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, first_name="Tester"),
        effective_message=message,
        message=message,
        callback_query=None,
    )


def _callback(*, user_id=ALLOWED_ID, data):
    query = SimpleNamespace(data=data, answer=AsyncMock(), edit_message_text=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, first_name="Tester"),
        callback_query=query,
        effective_message=None,
        message=None,
    )


def _jpeg(colour: str = "white") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (24, 24), colour).save(buffer, format="JPEG")
    return buffer.getvalue()


def _file(data: bytes | Exception):
    async def download():
        if isinstance(data, Exception):
            raise data
        return bytearray(data)

    return SimpleNamespace(download_as_bytearray=AsyncMock(side_effect=download))


@pytest.mark.asyncio
async def test_unauthorised_update_gets_no_reply_and_no_database_change(conn, deps, caplog):
    context = _context(deps)
    update = _message(user_id=999, text="/done 1")
    with caplog.at_level(logging.WARNING):
        await telegram_bot.done_command(update, context)
    assert update.effective_message.reply_text.await_count == 0
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert "unauthorised user id=999" in caplog.text
    assert "done 1" not in caplog.text


@pytest.mark.asyncio
async def test_help_and_open_escape_task_titles(conn, deps):
    with transaction(conn):
        create_task(conn, title="<b>unsafe</b> & title", now="2026-01-05T08:00:00+00:00")
    context = _context(deps)
    help_update = _message(text="/help")
    await telegram_bot.help_command(help_update, context)
    help_text = help_update.effective_message.reply_text.await_args.args[0]
    assert "/today" in help_text
    assert "/move &lt;id&gt; &lt;date&gt;" in help_text

    open_update = _message(text="/open")
    await telegram_bot.open_command(open_update, context)
    text = open_update.effective_message.reply_text.await_args.args[0]
    assert "&lt;b&gt;unsafe&lt;/b&gt; &amp; title" in text
    assert "<b>unsafe</b>" not in text


@pytest.mark.asyncio
async def test_done_and_move_commands_apply_immediately(conn, deps, sink):
    with transaction(conn):
        first, _ = create_task(conn, title="First", now="2026-01-05T08:00:00+00:00")
        second, _ = create_task(conn, title="Second", now="2026-01-05T08:00:00+00:00")
    context = _context(deps)
    context.args = [str(first.id)]
    await telegram_bot.done_command(_message(text="/done"), context)
    assert (
        conn.execute("SELECT status FROM tasks WHERE id = ?", (first.id,)).fetchone()[0] == "done"
    )
    assert sink.events[-1].event_type == "completed"
    assert sink.events[-1].source == "command"

    context.args = [str(second.id), "tomorrow"]
    await telegram_bot.move_command(_message(text="/move"), context)
    assert (
        conn.execute("SELECT due_date FROM tasks WHERE id = ?", (second.id,)).fetchone()[0]
        == "2026-01-06"
    )
    assert sink.events[-1].source == "command"


@pytest.mark.asyncio
async def test_move_accepts_weekday_name(conn, deps):
    with transaction(conn):
        task, _ = create_task(conn, title="Task", now="2026-01-05T08:00:00+00:00")
    context = _context(deps)
    context.args = [str(task.id), "friday"]
    await telegram_bot.move_command(_message(text="/move"), context)
    assert (
        conn.execute("SELECT due_date FROM tasks WHERE id = ?", (task.id,)).fetchone()[0]
        == "2026-01-09"
    )


@pytest.mark.asyncio
async def test_digest_button_is_idempotent_and_writes_button_events(conn, deps, sink):
    with transaction(conn):
        task, _ = create_task(
            conn, title="Today", now="2026-01-05T08:00:00+00:00", due_date=date(2026, 1, 5)
        )
    context = _context(deps)
    today_update = _message(text="/today")
    await telegram_bot.today_command(today_update, context)
    markup = today_update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    callback_data = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert f"d:done:{task.id}" in callback_data
    assert f"d:tmr:{task.id}" in callback_data

    update = _callback(data=f"d:done:{task.id}")
    await telegram_bot.callback_query(update, context)
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (task.id,)).fetchone()[0] == "done"
    assert sink.events[-1].source == "button"
    assert len(sink.events) == 1

    again = _callback(data=f"d:done:{task.id}")
    await telegram_bot.callback_query(again, context)
    assert len(sink.events) == 1
    assert "already resolved" in again.callback_query.edit_message_text.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_photo_creates_proposal_with_escaped_diff_and_buttons(conn, deps, extractor):
    extractor.results.append(
        ExtractionResult(
            transcription="page",
            operations=[
                CreateTask(title="<script>alert</script>", source_text="<script>alert</script>")
            ],
        )
    )
    context = _context(deps)
    context.bot.get_file = AsyncMock(return_value=_file(_jpeg()))
    update = _message(photo=[SimpleNamespace(file_id="file-1")])
    await telegram_bot.photo_message(update, context)
    text = update.effective_message.reply_text.await_args.args[0]
    assert "&lt;script&gt;alert&lt;/script&gt;" in text
    markup = update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    assert [button.callback_data for button in markup.inline_keyboard[0]] == [
        "p:c:1",
        "p:x:1",
    ]
    assert conn.execute("SELECT status FROM proposals").fetchone()[0] == "pending"
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_confirm_double_tap_applies_once(conn, deps, extractor, sink):
    extractor.results.append(
        ExtractionResult(
            transcription="page",
            operations=[CreateTask(title="Only once", source_text="Only once")],
        )
    )
    context = _context(deps)
    context.bot.get_file = AsyncMock(return_value=_file(_jpeg()))
    await telegram_bot.photo_message(_message(photo=[SimpleNamespace(file_id="f")]), context)

    first = _callback(data="p:c:1")
    await telegram_bot.callback_query(first, context)
    second = _callback(data="p:c:1")
    await telegram_bot.callback_query(second, context)
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Only once'").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM proposals").fetchone()[0] == "applied"
    assert len(sink.events) == 1
    assert "already resolved" in second.callback_query.edit_message_text.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_album_is_one_upload_and_one_extraction_call(conn, deps, extractor):
    context = _context(deps)
    context.bot.get_file = AsyncMock(side_effect=[_file(_jpeg("red")), _file(_jpeg("blue"))])
    first = _message(photo=[SimpleNamespace(file_id="a")], media_group_id="group-1")
    second = _message(photo=[SimpleNamespace(file_id="b")], media_group_id="group-1")
    await telegram_bot.photo_message(first, context)
    await telegram_bot.photo_message(second, context)
    await asyncio.sleep(0.05)
    assert conn.execute("SELECT page_count FROM uploads").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1
    assert len(extractor.calls) == 1
    assert len(extractor.calls[0][0]) == 2


@pytest.mark.asyncio
async def test_bad_page_is_reported_without_aborting_the_others(conn, deps, extractor):
    extractor.results.append(ExtractionResult(transcription="page", operations=[]))
    context = _context(deps)
    context.bot.get_file = AsyncMock(side_effect=[_file(RuntimeError("bad")), _file(_jpeg())])
    first = _message(photo=[SimpleNamespace(file_id="a")], media_group_id="mixed")
    second = _message(photo=[SimpleNamespace(file_id="b")], media_group_id="mixed")
    await telegram_bot.photo_message(first, context)
    await telegram_bot.photo_message(second, context)
    await asyncio.sleep(0.05)
    text = first.effective_message.reply_text.await_args.args[0]
    assert "Page 1 could not be processed" in text
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_duplicate_image_is_reported_once(deps, extractor):
    context = _context(deps)
    context.bot.get_file = AsyncMock(return_value=_file(_jpeg()))
    for _ in range(2):
        update = _message(photo=[SimpleNamespace(file_id="same")])
        await telegram_bot.photo_message(update, context)
    assert "Already processed" in update.effective_message.reply_text.await_args.args[0]
    assert len(extractor.calls) == 1


def test_render_escapes_text_and_paginates_on_lines():
    assert esc("<&>") == "&lt;&amp;&gt;"
    assert "<script>" not in flat("<script>x</script>")
    pages = paginate("\n".join(["line"] * 1000), limit=100)
    assert len(pages) > 1
    assert all(len(page) <= 100 for page in pages)


def test_parse_task_date_accepts_configured_words_and_iso():
    today = date(2026, 1, 5)
    assert telegram_bot._parse_task_date("today", today) == today
    assert telegram_bot._parse_task_date("tomorrow", today) == date(2026, 1, 6)
    assert telegram_bot._parse_task_date("friday", today) == date(2026, 1, 9)
    assert telegram_bot._parse_task_date("2026-02-01", today) == date(2026, 2, 1)
    with pytest.raises(ValueError):
        telegram_bot._parse_task_date("someday", today)


def test_startup_refuses_empty_allowlist(settings):
    settings.allowed_telegram_user_ids = ""
    with pytest.raises(RuntimeError, match="ALLOWED_TELEGRAM_USER_IDS"):
        telegram_bot._validate_startup(settings)

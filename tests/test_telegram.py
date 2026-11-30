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
from taskscribe.core.models import AddNote, CreateTask, ExtractionResult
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
        extractor_provider="fake",
    )


@pytest.fixture
def extractor():
    return FakeExtractor(default_operations=[AddNote(body="note", source_text="note")])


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
    extractor.results.append(
        ExtractionResult(transcription="page", operations=[AddNote(body="n", source_text="n")])
    )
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


# ------------------------------------------------------ status, flags, mass change


NOW_ISO = "2026-01-05T08:00:00+00:00"


@pytest.mark.asyncio
async def test_status_shows_pipeline_models_privacy_and_calls_used(conn, deps):
    from taskscribe.adapters.llm.base import ChatRequest
    from taskscribe.adapters.llm.fake import FakeChat
    from taskscribe.adapters.llm.throttle import ManagedChat

    managed = ManagedChat(
        FakeChat(), slot="extractor", conn=conn, clock=deps.clock, max_calls_per_day=20
    )
    await managed.complete(ChatRequest(system="s", user="u"))
    update = _message(text="/status")
    await telegram_bot.status_command(update, _context(deps))
    text = update.effective_message.reply_text.await_args.args[0]
    assert "pipeline: single" in text
    assert "extractor: fake / - / mode auto / local" in text
    assert "data: stays on this machine" in text
    assert "model calls today: 1 of 20" in text


@pytest.mark.asyncio
async def test_status_says_plainly_when_data_leaves_the_machine(conn, deps):
    deps.settings = deps.settings.model_copy(
        update=dict(
            extractor_provider="anthropic",
            extractor_model="some-model",
            extractor_api_key="not-a-real-secret",
        )
    )
    update = _message(text="/status")
    await telegram_bot.status_command(update, _context(deps))
    text = update.effective_message.reply_text.await_args.args[0]
    assert "REMOTE" in text and "LEAVE this machine" in text
    assert "not-a-real-secret" not in text


@pytest.mark.asyncio
async def test_status_from_a_stranger_gets_nothing(deps):
    update = _message(user_id=999, text="/status")
    await telegram_bot.status_command(update, _context(deps))
    assert update.effective_message.reply_text.await_count == 0


async def _upload(deps, extractor, operations, conn):
    extractor.results.append(ExtractionResult(transcription="page", operations=operations))
    context = _context(deps)
    context.bot.get_file = AsyncMock(return_value=_file(_jpeg()))
    update = _message(photo=[SimpleNamespace(file_id="f")])
    await telegram_bot.photo_message(update, context)
    return context, update


def _buttons(update):
    markup = update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    return [button.callback_data for row in markup.inline_keyboard for button in row]


@pytest.mark.asyncio
async def test_flagged_operation_gets_one_tap_resolution_buttons(conn, deps, extractor):
    with transaction(conn):
        task, _ = create_task(conn, title="Call the dentist", now=NOW_ISO)
    from taskscribe.core.models import CompleteTask

    context, update = await _upload(
        deps,
        extractor,
        [CompleteTask(task_id=task.id, evidence="x", source_text="x water the plants")],
        conn,
    )
    text = update.effective_message.reply_text.await_args.args[0]
    assert "does not resemble task" in text and "from: x water the plants" in text
    data = _buttons(update)
    assert f"r:1:0:c{task.id}" in data and "r:1:0:n" in data and "r:1:0:i" in data
    assert "p:c:1" in data and "p:x:1" in data


@pytest.mark.asyncio
async def test_resolving_a_flag_edits_the_message_and_a_second_tap_is_a_noop(conn, deps, extractor):
    with transaction(conn):
        task, _ = create_task(conn, title="Call the dentist", now=NOW_ISO)
        for other in ("Water plants", "Pay rent", "Book flights"):
            create_task(conn, title=other, now=NOW_ISO)
    from taskscribe.core.models import CompleteTask

    context, _ = await _upload(
        deps,
        extractor,
        [CompleteTask(task_id=task.id, evidence="x", source_text="x water the plants")],
        conn,
    )
    first = _callback(data=f"r:1:0:c{task.id}")
    await telegram_bot.callback_query(first, context)
    edited = first.callback_query.edit_message_text.await_args.kwargs
    assert "complete_task" in edited["text"] and "flag_ambiguous" not in edited["text"]
    assert not any(
        d.startswith("r:")
        for row in edited["reply_markup"].inline_keyboard
        for d in [b.callback_data for b in row]
    )

    second = _callback(data=f"r:1:0:c{task.id}")
    await telegram_bot.callback_query(second, context)
    assert "already resolved" in second.callback_query.answer.await_args.args[0]
    assert second.callback_query.edit_message_text.await_count == 0

    await telegram_bot.callback_query(_callback(data="p:c:1"), context)
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (task.id,)).fetchone()[0] == "done"


@pytest.mark.asyncio
async def test_unresolved_flags_change_nothing_on_confirm(conn, deps, extractor):
    from taskscribe.core.models import CompleteTask

    context, _ = await _upload(
        deps, extractor, [CompleteTask(task_id=999, evidence="x", source_text="x ghost")], conn
    )
    await telegram_bot.callback_query(_callback(data="p:c:1"), context)
    assert conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_flag_buttons_from_strangers_are_ignored(conn, deps, extractor):
    from taskscribe.core.models import CompleteTask

    context, _ = await _upload(
        deps, extractor, [CompleteTask(task_id=999, evidence="x", source_text="x ghost")], conn
    )
    stranger = _callback(user_id=999, data="r:1:0:i")
    await telegram_bot.callback_query(stranger, context)
    assert stranger.callback_query.answer.await_count == 0
    ops = conn.execute("SELECT ops_json FROM proposals").fetchone()[0]
    assert '"resolved":null' in ops


@pytest.mark.asyncio
async def test_mass_change_warns_and_needs_a_second_tap(conn, deps, extractor):
    from taskscribe.core.models import CompleteTask

    with transaction(conn):
        tasks = [create_task(conn, title=f"Task {n}", now=NOW_ISO)[0] for n in range(4)]
    context, update = await _upload(
        deps,
        extractor,
        [
            CompleteTask(task_id=t.id, evidence="x", source_text=f"x Task {n}")
            for n, t in enumerate(tasks[:3])
        ],
        conn,
    )
    assert "Large change" in update.effective_message.reply_text.await_args.args[0]

    first = _callback(data="p:c:1")
    await telegram_bot.callback_query(first, context)
    shown = first.callback_query.edit_message_text.await_args.kwargs
    assert "Large change" in shown["text"]
    assert [b.callback_data for row in shown["reply_markup"].inline_keyboard for b in row] == [
        "p:y:1",
        "p:x:1",
    ]
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'done'").fetchone()[0] == 0

    await telegram_bot.callback_query(_callback(data="p:y:1"), context)
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'done'").fetchone()[0] == 3
    again = _callback(data="p:y:1")
    await telegram_bot.callback_query(again, context)
    assert "already resolved" in again.callback_query.edit_message_text.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_zero_operations_is_reported_as_nothing_found_and_resend_is_allowed(
    conn, deps, extractor
):
    extractor.results.append(ExtractionResult(transcription="page", operations=[]))
    context = _context(deps)
    context.bot.get_file = AsyncMock(return_value=_file(_jpeg()))
    update = _message(photo=[SimpleNamespace(file_id="f")])
    await telegram_bot.photo_message(update, context)
    assert "Nothing found" in update.effective_message.reply_text.await_args.args[0]
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM uploads").fetchone()[0] == "failed"

    again = _message(photo=[SimpleNamespace(file_id="f")])
    await telegram_bot.photo_message(again, context)  # same image: allowed because it failed
    assert "Proposal #" in again.effective_message.reply_text.await_args.args[0]


@pytest.mark.parametrize(
    ("error", "needle"),
    [
        ("RateLimited", "about 31 seconds"),
        ("QuotaExhausted", "tomorrow"),
        ("ProviderUnavailable", "could not be reached"),
        ("MalformedOutput", "unusable"),
        ("ContextTooLarge", "too large"),
        ("ProviderRefused", "declined"),
        ("ConfigError", "needs fixing"),
    ],
)
def test_every_failure_has_a_plain_message_saying_what_to_do(error, needle):
    from taskscribe.adapters.llm import base

    cls = getattr(base, error)
    exc = cls("x", 30.0) if error == "RateLimited" else cls("x")
    message = telegram_bot.failure_message(exc)
    assert needle in message
    assert "Traceback" not in message


@pytest.mark.asyncio
async def test_failed_extraction_replies_and_leaves_the_image_resendable(conn, deps, extractor):
    from taskscribe.adapters.llm.base import RateLimited

    async def boom(images, context):
        raise RateLimited("slow", 20.0)

    extractor.extract = boom
    context = _context(deps)
    context.bot.get_file = AsyncMock(return_value=_file(_jpeg()))
    update = _message(photo=[SimpleNamespace(file_id="f")])
    await telegram_bot.photo_message(update, context)
    reply = update.effective_message.reply_text.await_args.args[0]
    assert "rate limiting" in reply and "send the same photo again" in reply
    assert conn.execute("SELECT status FROM uploads").fetchone()[0] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == 0


def test_startup_refuses_remote_provider_without_acknowledgement():
    from taskscribe.adapters.llm.base import ConfigError

    base = dict(
        _env_file=None,
        timezone="UTC",
        telegram_bot_token="t",
        allowed_telegram_user_ids="1",
        extractor_provider="anthropic",
        extractor_model="m",
        extractor_api_key="k",
    )
    with pytest.raises(ConfigError, match="ACK_REMOTE_LLM"):
        telegram_bot._validate_startup(Settings(**base))
    telegram_bot._validate_startup(Settings(**base, ack_remote_llm=True))


def test_startup_refuses_empty_allowlist_and_missing_timezone():
    base = dict(_env_file=None, telegram_bot_token="t", extractor_provider="fake")
    with pytest.raises(RuntimeError, match="ALLOWED_TELEGRAM_USER_IDS"):
        telegram_bot._validate_startup(Settings(**base, timezone="UTC"))
    with pytest.raises(ValueError, match="TIMEZONE"):
        telegram_bot._validate_startup(Settings(**base, allowed_telegram_user_ids="1"))

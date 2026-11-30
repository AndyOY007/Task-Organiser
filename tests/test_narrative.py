from __future__ import annotations

import json

import pytest

from taskscribe.adapters.llm.base import MalformedOutput
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.narrative import ChatNarrator, FakeNarrator
from taskscribe.adapters.llm.registry import build_narrator
from taskscribe.adapters.llm.throttle import ManagedChat
from taskscribe.config import Settings


async def test_narrator_returns_the_validated_paragraph_and_logs_its_purpose(conn, clock):
    chat = ManagedChat(
        FakeChat([{"narrative": "  A quiet week.  "}]),
        slot="extractor",
        conn=conn,
        clock=clock,
        max_calls_per_day=5,
    )
    assert await ChatNarrator(chat).narrate("Completed: 0") == "A quiet week."
    assert conn.execute("SELECT purpose FROM llm_calls").fetchone()[0] == "report_narrative"


async def test_unusable_narrative_raises_after_one_retry():
    chat = FakeChat(["nope", "still nope"])
    with pytest.raises(MalformedOutput):
        await ChatNarrator(chat).narrate("figures")
    assert len(chat.requests) == 2


async def test_figures_are_sent_as_untrusted_data_with_the_fixed_prompt():
    chat = FakeChat([json.dumps({"narrative": "ok"})])
    await ChatNarrator(chat).narrate("Completed: 3")
    request = chat.requests[0]
    assert "untrusted data" in request.user and "Completed: 3" in request.user
    assert "Do not" in request.system  # the fixed narrative rules


async def test_fake_narrator_adds_nothing():
    assert await FakeNarrator().narrate("x") == ""


async def test_narrator_uses_the_text_slot_of_the_pipeline(conn, clock):
    settings = Settings(
        _env_file=None,
        timezone="UTC",
        llm_pipeline="two_stage",
        transcriber_provider="fake",
        interpreter_provider="fake",
    )
    narrator = build_narrator(settings, conn, clock)
    assert await narrator.narrate("figures") == ""
    assert conn.execute("SELECT slot FROM llm_calls").fetchone()[0] == "interpreter"

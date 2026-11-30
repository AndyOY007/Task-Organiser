from __future__ import annotations

import json

from taskscribe.adapters.llm.base import ChatResponse, ProviderCapabilities, ProviderUnavailable
from taskscribe.adapters.llm.check import canary_prompt, run_provider_check, synthetic_page
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.throttle import ManagedChat

OK = json.dumps({"answer": "ok"})


class Canary(FakeChat):
    """Answers like a healthy model: repeats the canary code unless told to truncate."""

    def __init__(self, *, truncates=False, **kw):
        super().__init__(**kw)
        self.truncates = truncates

    async def complete(self, request):
        self.requests.append(request)
        if request.schema is not None:
            return (
                ChatResponse(parsed={"answer": "ok"})
                if request.mode == "tool"
                else ChatResponse(text=OK)
            )
        if request.images:
            return ChatResponse(text="[x] buy milk\n~~old plan~~")
        if "secret code" in request.user:
            if self.truncates:
                return ChatResponse(text="I don't know")
            code = request.user.split("secret code is ")[1].split(".")[0]
            return ChatResponse(text=code)
        return ChatResponse(text="ok")


def _managed(conn, clock, chat):
    return ManagedChat(chat, slot="extractor", conn=conn, clock=clock, max_calls_per_day=50)


async def test_healthy_slot_report_and_call_budget(conn, clock):
    caps = ProviderCapabilities(vision=True, tool_calling=True, context_tokens=4000)
    report = await run_provider_check(
        _managed(conn, clock, Canary(capabilities=caps)), slot="extractor", needs_vision=True
    )
    text = report.render()
    assert report.ok and report.calls == 6  # a handful, safe for a free tier
    for expected in (
        "connectivity and authentication: ok",
        "image input accepted: yes",
        "reads the test image: yes",
        "noticed the strikethrough: yes",
        "structured mode tool: ok",
        "structured mode json_schema: ok",
        "structured mode prompt: ok",
        "context canary",
        "observed latency",
        "EXTRACTOR_CAPS_VISION=true",
        "EXTRACTOR_STRUCTURED_MODE=tool",
    ):
        assert expected in text
    rows = conn.execute("SELECT DISTINCT purpose FROM llm_calls").fetchall()
    assert [r["purpose"] for r in rows] == ["provider_check"]


async def test_canary_detects_silent_truncation(conn, clock):
    caps = ProviderCapabilities(vision=True, context_tokens=4000)
    report = await run_provider_check(
        _managed(conn, clock, Canary(truncates=True, capabilities=caps)),
        slot="extractor",
        needs_vision=True,
    )
    assert not report.ok
    assert "FAILED - the model could not repeat a fact" in report.render()
    assert "silent truncation" in report.render()


async def test_canary_is_sized_near_the_budget_with_a_unique_fact_first():
    prompt, code = canary_prompt(2000)
    assert prompt.startswith(f"Remember this: the secret code is {code}.")
    assert 7000 < len(prompt) < 8200  # ~2000 tokens at 4 chars per token
    assert canary_prompt(10)[1] != canary_prompt(10)[1]  # unique every run


async def test_connection_failure_stops_early_with_a_readable_message(conn, clock):
    chat = FakeChat([ProviderUnavailable("could not connect")] * 3)
    report = await run_provider_check(
        _managed(conn, clock, chat), slot="transcriber", needs_vision=True
    )
    assert not report.ok and "FAILED - could not connect" in report.render()
    assert len(chat.requests) <= 3  # only the retried connectivity call; nothing else was spent


async def test_text_only_slot_skips_the_image_step(conn, clock):
    caps = ProviderCapabilities(vision=False, tool_calling=True)
    report = await run_provider_check(
        _managed(conn, clock, Canary(capabilities=caps)), slot="interpreter", needs_vision=False
    )
    assert "image input: not needed" in report.render() and report.calls == 5


def test_synthetic_page_is_a_real_png():
    image = synthetic_page()
    assert image.media_type == "image/png" and image.data.startswith(b"\x89PNG")


async def test_failure_reasons_are_single_short_lines(conn, clock):
    class Wrong(FakeChat):
        async def complete(self, request):
            self.requests.append(request)
            if request.schema is not None:
                return ChatResponse(text=json.dumps({"unexpected": "x" * 500}))
            return ChatResponse(text="ok")

    report = await run_provider_check(
        _managed(conn, clock, Wrong(capabilities=ProviderCapabilities(tool_calling=True))),
        slot="interpreter",
        needs_vision=False,
    )
    failed = [line for line in report.lines if line.startswith("structured mode")]
    assert len(failed) == 3 and all("failed" in line and "\n" not in line for line in failed)
    assert all(len(line) < 200 and "x" * 50 not in line for line in failed)

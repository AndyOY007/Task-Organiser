from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx
import pytest
from anthropic import APITimeoutError

from taskscribe.adapters.llm.anthropic import TOOL_NAME as EXTRACTION_TOOL
from taskscribe.adapters.llm.base import ExtractionError, LlmCallLimitError
from taskscribe.adapters.llm.narrative import TOOL_NAME, AnthropicNarrator
from taskscribe.core.db import transaction
from taskscribe.core.repo import record_llm_call


@dataclass
class Block:
    type: str
    name: str | None = None
    input: dict | None = None


@dataclass
class Usage:
    input_tokens: int = 5
    output_tokens: int = 3


@dataclass
class Response:
    content: list[Block]
    usage: Usage = field(default_factory=Usage)


class FakeMessages:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def create(self, **kwargs) -> Response:
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeClient:
    def __init__(self, outcomes: list[object]) -> None:
        self.messages = FakeMessages(outcomes)


def _response(narrative: str = "A useful summary.") -> Response:
    return Response(
        content=[Block(type="tool_use", name=TOOL_NAME, input={"narrative": narrative})]
    )


def _narrator(conn, clock, outcomes, *, max_calls: int = 3) -> AnthropicNarrator:
    return AnthropicNarrator(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=max_calls,
        client=FakeClient(outcomes),
        sleep=lambda _: None,
    )


def test_narrative_is_validated_logged_and_keeps_purpose(conn, clock):
    client = FakeClient([_response()])
    narrator = _narrator(conn, clock, [])
    narrator.client = client
    assert asyncio.run(narrator.narrate("Completed this week: 1")) == "A useful summary."
    call = client.messages.calls[0]
    assert call["tool_choice"] == {"type": "auto"}
    assert call["tools"][0]["strict"] is True
    assert call["tools"][0]["name"] == TOOL_NAME
    assert call["tools"][0]["name"] != EXTRACTION_TOOL
    assert "untrusted data" in call["system"]
    row = conn.execute("SELECT purpose, model, ok FROM llm_calls").fetchone()
    assert tuple(row) == ("narrative", "test-model", 1)


def test_invalid_narrative_is_retried_once(conn, clock):
    invalid = Response(
        content=[Block(type="tool_use", name=TOOL_NAME, input={"summary": "wrong field"})]
    )
    client = FakeClient([invalid, _response("Corrected.")])
    narrator = _narrator(conn, clock, [])
    narrator.client = client
    assert asyncio.run(narrator.narrate("figures")) == "Corrected."
    assert len(client.messages.calls) == 2
    assert "invalid fields" in client.messages.calls[1]["messages"][-1]["content"][-1]["text"]
    assert conn.execute("SELECT COUNT(*) FROM llm_calls WHERE ok = 0").fetchone()[0] == 1


def test_narrative_observes_the_shared_daily_cap(conn, clock):
    with transaction(conn):
        record_llm_call(
            conn,
            purpose="extract",
            model="test-model",
            ok=True,
            created_at=clock.now().isoformat(),
        )
    narrator = _narrator(conn, clock, [], max_calls=1)
    with pytest.raises(LlmCallLimitError, match="daily LLM call limit"):
        asyncio.run(narrator.narrate("figures"))
    assert narrator.client.messages.calls == []


def test_narrative_timeout_has_a_hard_cap(conn, clock):
    request = httpx.Request("POST", "https://example.invalid/messages")
    client = FakeClient([APITimeoutError(request) for _ in range(3)])
    narrator = _narrator(conn, clock, [])
    narrator.client = client
    with pytest.raises(ExtractionError, match="timed out"):
        asyncio.run(narrator.narrate("figures"))
    assert len(client.messages.calls) == 3

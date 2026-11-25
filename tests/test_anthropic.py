from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date

import httpx
import pytest
from anthropic import APITimeoutError

from taskscribe.adapters.llm.anthropic import TOOL_NAME, AnthropicExtractor
from taskscribe.adapters.llm.base import ExtractionError, LlmCallLimitError
from taskscribe.core.db import transaction
from taskscribe.core.models import ExtractionContext, ImageInput
from taskscribe.core.repo import record_llm_call


@dataclass
class Block:
    type: str
    name: str | None = None
    input: dict | None = None
    text: str | None = None


@dataclass
class Usage:
    input_tokens: int = 11
    output_tokens: int = 7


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


def _context() -> ExtractionContext:
    return ExtractionContext(
        today=date(2026, 1, 5),
        weekday="Monday",
        timezone="UTC",
        open_tasks=[],
        conventions="A tick means done.",
    )


def _tool_use(**input_data) -> Response:
    return Response(content=[Block(type="tool_use", name=TOOL_NAME, input=input_data)])


def _valid_response(title: str = "Draft report") -> Response:
    return _tool_use(
        transcription=f"{title}\n",
        operations=[{"op": "create_task", "title": title, "source_text": title}],
    )


def test_valid_response_is_validated_and_logged(conn, clock):
    client = FakeClient([_valid_response()])
    extractor = AnthropicExtractor(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=3,
        client=client,
        sleep=lambda _: None,
    )
    result = asyncio.run(
        extractor.extract([ImageInput(data=b"x", media_type="image/jpeg")], _context())
    )
    assert result.operations[0].title == "Draft report"
    call = client.messages.calls[0]
    assert call["tool_choice"] == {"type": "auto"}
    assert call["tools"][0]["strict"] is True
    assert call["tools"][0]["input_schema"]["additionalProperties"] is False
    assert "operations" in call["tools"][0]["input_schema"]["properties"]
    row = conn.execute(
        "SELECT purpose, model, input_tokens, output_tokens, ok FROM llm_calls"
    ).fetchone()
    assert tuple(row) == ("extract", "test-model", 11, 7, 1)


def test_schema_failure_is_retried_once_with_error_appended(conn, clock):
    invalid = _tool_use(
        transcription="line",
        operations=[{"op": "create_task", "title": "Missing source"}],
    )
    client = FakeClient([invalid, _valid_response()])
    extractor = AnthropicExtractor(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=3,
        client=client,
        sleep=lambda _: None,
    )
    result = asyncio.run(
        extractor.extract([ImageInput(data=b"x", media_type="image/jpeg")], _context())
    )
    assert result.operations[0].title == "Draft report"
    assert len(client.messages.calls) == 2
    last_text = client.messages.calls[1]["messages"][-1]["content"][-1]["text"]
    assert "invalid fields" in last_text
    assert conn.execute("SELECT COUNT(*) FROM llm_calls WHERE ok = 0").fetchone()[0] == 1


def test_two_schema_failures_fail(conn, clock):
    invalid = _tool_use(transcription="line", operations=[{"op": "unknown"}])
    client = FakeClient([invalid, invalid])
    extractor = AnthropicExtractor(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=3,
        client=client,
        sleep=lambda _: None,
    )
    with pytest.raises(ExtractionError, match="twice"):
        asyncio.run(extractor.extract([], _context()))
    assert len(client.messages.calls) == 2


def test_call_cap_blocks_before_any_provider_call(conn, clock):
    with transaction(conn):
        record_llm_call(
            conn, purpose="extract", model="test-model", ok=True, created_at=clock.now().isoformat()
        )
    client = FakeClient([])
    extractor = AnthropicExtractor(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=1,
        client=client,
        sleep=lambda _: None,
    )
    with pytest.raises(LlmCallLimitError, match="daily LLM call limit"):
        asyncio.run(extractor.extract([], _context()))
    assert client.messages.calls == []


def test_transient_timeout_retries_up_to_hard_cap(conn, clock):
    request = httpx.Request("POST", "https://example.invalid/messages")
    client = FakeClient([APITimeoutError(request) for _ in range(3)])
    extractor = AnthropicExtractor(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=5,
        client=client,
        sleep=lambda _: None,
    )
    with pytest.raises(ExtractionError, match="timed out"):
        asyncio.run(extractor.extract([], _context()))
    assert len(client.messages.calls) == 3
    assert conn.execute("SELECT COUNT(*) FROM llm_calls WHERE ok = 0").fetchone()[0] == 3


def test_response_without_tool_use_fails_clearly(conn, clock):
    client = FakeClient([Response(content=[Block(type="text", text="I cannot help")])])
    extractor = AnthropicExtractor(
        api_key="not-a-real-secret",
        model="test-model",
        conn=conn,
        clock=clock,
        max_calls_per_day=3,
        client=client,
        sleep=lambda _: None,
    )
    with pytest.raises(ExtractionError, match="no extraction data"):
        asyncio.run(extractor.extract([], _context()))
    assert len(client.messages.calls) == 1

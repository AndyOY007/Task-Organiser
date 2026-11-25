"""Anthropic vision extractor. Only this adapter imports the Anthropic SDK."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from anthropic import (
    Anthropic,
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OverloadedError,
    RateLimitError,
    transform_schema,
)
from pydantic import SecretStr, ValidationError

from taskscribe.adapters.llm.base import ExtractionError, LlmCallLimitError
from taskscribe.adapters.llm.prompt import build_messages, build_system_prompt
from taskscribe.core.clock import Clock
from taskscribe.core.db import transaction
from taskscribe.core.models import ExtractionContext, ExtractionResult, ImageInput
from taskscribe.core.repo import count_llm_calls_since, record_llm_call

TOOL_NAME = "submit_extraction"
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (0.5, 1.0, 2.0)
_TRANSIENT_ERRORS = (APITimeoutError, APIConnectionError, RateLimitError, OverloadedError)


class AnthropicExtractor:
    """Calls a configured Sonnet-class model with one strict extraction tool."""

    def __init__(
        self,
        *,
        api_key: str | SecretStr | None,
        model: str,
        conn: sqlite3.Connection,
        clock: Clock,
        max_calls_per_day: int,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = MAX_ATTEMPTS,
        max_tokens: int = 4096,
    ) -> None:
        if not model:
            raise ValueError("LLM_MODEL must not be empty")
        if max_calls_per_day < 1:
            raise ValueError("LLM_MAX_CALLS_PER_DAY must be at least 1")
        if max_attempts < 2:
            raise ValueError("at least two attempts are needed for one schema retry")
        self.conn = conn
        self.clock = clock
        self.model = model
        self.max_calls_per_day = max_calls_per_day
        self.sleep = sleep
        self.max_attempts = max_attempts
        self.max_tokens = max_tokens
        if client is None:
            key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
            if not key:
                raise ExtractionError("ANTHROPIC_API_KEY is not set; see .env.example")
            client = Anthropic(api_key=key)
        self.client = client

    def _check_budget(self) -> None:
        now = self.clock.now().astimezone(UTC)
        since = datetime(now.year, now.month, now.day, tzinfo=UTC).isoformat()
        used = count_llm_calls_since(self.conn, since)
        if used >= self.max_calls_per_day:
            raise LlmCallLimitError(
                f"daily LLM call limit reached ({self.max_calls_per_day}); try again tomorrow"
            )

    @staticmethod
    def _token_count(usage: Any, name: str) -> int | None:
        value = getattr(usage, name, None)
        if value is None and isinstance(usage, dict):
            value = usage.get(name)
        return int(value) if isinstance(value, (int, float)) else None

    def _log_call(self, *, ok: bool, error: str | None = None, usage: Any = None) -> None:
        with transaction(self.conn):
            record_llm_call(
                self.conn,
                purpose="extract",
                model=self.model,
                ok=ok,
                created_at=self.clock.now().isoformat(),
                input_tokens=self._token_count(usage, "input_tokens"),
                output_tokens=self._token_count(usage, "output_tokens"),
                error=error,
            )

    def _parse_response(self, response: Any) -> tuple[ExtractionResult | None, str | None]:
        blocks = getattr(response, "content", []) or []
        tool = next(
            (
                block
                for block in blocks
                if getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", None) == TOOL_NAME
            ),
            None,
        )
        if tool is None:
            raise ExtractionError("the model returned no extraction data; try again")
        raw = getattr(tool, "input", None)
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return None, "tool input was not valid JSON"
        try:
            return ExtractionResult.model_validate(raw), None
        except ValidationError as exc:
            fields = sorted(
                {
                    ".".join(str(part) for part in item["loc"])
                    for item in exc.errors()
                    if item.get("loc")
                }
            )
            detail = ", ".join(fields[:8]) or "unknown fields"
            return None, f"invalid fields: {detail}"

    def _tool(self) -> dict:
        # Sonnet 5.5 rejects forced tool choice, so use auto plus strict schema
        # validation in this adapter and in pydantic.
        return {
            "name": TOOL_NAME,
            "description": "Return the transcription and validated operations for the page.",
            "input_schema": transform_schema(ExtractionResult),
            "strict": True,
        }

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        if isinstance(exc, AuthenticationError):
            return "the LLM API key was rejected; check ANTHROPIC_API_KEY"
        if isinstance(exc, RateLimitError):
            return "the LLM rate limit was reached; try again later"
        if isinstance(exc, OverloadedError):
            return "the LLM provider is overloaded; try again later"
        if isinstance(exc, APITimeoutError):
            return "the LLM request timed out; try again"
        if isinstance(exc, APIConnectionError):
            return "could not connect to the LLM provider"
        if isinstance(exc, APIStatusError):
            return f"the LLM provider returned HTTP {exc.status_code}"
        return "the LLM request failed"

    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult:
        self._check_budget()
        messages = build_messages(images, context)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": build_system_prompt(conventions=context.conventions),
            "messages": messages,
            "tools": [self._tool()],
            "tool_choice": {"type": "auto"},
        }
        validation_retried = False
        for attempt in range(self.max_attempts):
            self._check_budget()
            try:
                response = await asyncio.to_thread(self.client.messages.create, **kwargs)
            except _TRANSIENT_ERRORS as exc:
                self._log_call(ok=False, error=type(exc).__name__)
                if attempt + 1 >= self.max_attempts:
                    raise ExtractionError(self._friendly_error(exc)) from exc
                delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
                await asyncio.to_thread(self.sleep, delay)
                continue
            except APIError as exc:
                self._log_call(ok=False, error=type(exc).__name__)
                raise ExtractionError(self._friendly_error(exc)) from exc

            try:
                extracted, problem = self._parse_response(response)
            except ExtractionError:
                self._log_call(
                    ok=False, error="no_tool_use", usage=getattr(response, "usage", None)
                )
                raise
            if problem is None:
                assert extracted is not None
                self._log_call(ok=True, usage=getattr(response, "usage", None))
                return extracted

            self._log_call(ok=False, error="invalid_schema", usage=getattr(response, "usage", None))
            if validation_retried:
                raise ExtractionError("the model returned invalid operations twice")
            validation_retried = True
            note = (
                f"Your previous result was rejected: {problem}. "
                "Return one corrected submit_extraction tool call."
            )
            messages[-1]["content"][-1]["text"] += "\n\n" + note
        raise ExtractionError("extraction did not succeed")  # pragma: no cover - loop exits above

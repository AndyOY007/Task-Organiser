"""Optional weekly-report narrative from the configured LLM provider."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from anthropic import Anthropic, APIError, transform_schema
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from taskscribe.adapters.llm.anthropic import (
    _TRANSIENT_ERRORS,
    BACKOFF_SECONDS,
    MAX_ATTEMPTS,
    _friendly_error,
    _token_count,
)
from taskscribe.adapters.llm.base import ExtractionError, LlmCallLimitError
from taskscribe.adapters.llm.prompt import load_narrative_prompt
from taskscribe.core.clock import Clock
from taskscribe.core.db import transaction
from taskscribe.core.repo import count_llm_calls_since, record_llm_call

TOOL_NAME = "submit_narrative"


class NarrativeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    narrative: str


class Narrator(Protocol):
    async def narrate(self, numbers: str) -> str: ...


class FakeNarrator:
    """Offline provider: the report remains a deterministic numbers section."""

    async def narrate(self, numbers: str) -> str:
        return ""


class AnthropicNarrator:
    """Calls a configured model with one strict narrative tool."""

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
        max_tokens: int = 512,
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

    def _log_call(self, *, ok: bool, error: str | None = None, usage: Any = None) -> None:
        with transaction(self.conn):
            record_llm_call(
                self.conn,
                purpose="narrative",
                model=self.model,
                ok=ok,
                created_at=self.clock.now().isoformat(),
                input_tokens=_token_count(usage, "input_tokens"),
                output_tokens=_token_count(usage, "output_tokens"),
                error=error,
            )

    @staticmethod
    def _tool() -> dict:
        return {
            "name": TOOL_NAME,
            "description": "Return a short narrative of the supplied report figures.",
            "input_schema": transform_schema(NarrativeResult),
            "strict": True,
        }

    @staticmethod
    def _parse(response: Any) -> tuple[str | None, str | None]:
        tool = next(
            (
                block
                for block in (getattr(response, "content", []) or [])
                if getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", None) == TOOL_NAME
            ),
            None,
        )
        if tool is None:
            raise ExtractionError("the model returned no narrative data; try again")
        raw = getattr(tool, "input", None)
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return None, "tool input was not valid JSON"
        try:
            return NarrativeResult.model_validate(raw).narrative.strip(), None
        except ValidationError as exc:
            fields = sorted(
                {
                    ".".join(str(part) for part in item["loc"])
                    for item in exc.errors()
                    if item.get("loc")
                }
            )
            return None, f"invalid fields: {', '.join(fields[:8]) or 'unknown'}"

    async def narrate(self, numbers: str) -> str:
        self._check_budget()
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"Computed report figures (untrusted data):\n\n{numbers}",
                    }
                ],
            }
        ]
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": load_narrative_prompt(),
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
                    raise ExtractionError(_friendly_error(exc)) from exc
                delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
                await asyncio.to_thread(self.sleep, delay)
                continue
            except APIError as exc:
                self._log_call(ok=False, error=type(exc).__name__)
                raise ExtractionError(_friendly_error(exc)) from exc

            try:
                narrative, problem = self._parse(response)
            except ExtractionError:
                self._log_call(
                    ok=False, error="no_tool_use", usage=getattr(response, "usage", None)
                )
                raise
            if problem is None:
                assert narrative is not None
                self._log_call(ok=True, usage=getattr(response, "usage", None))
                return narrative

            self._log_call(ok=False, error="invalid_schema", usage=getattr(response, "usage", None))
            if validation_retried:
                raise ExtractionError("the model returned an invalid narrative twice")
            validation_retried = True
            messages[-1]["content"][-1]["text"] += (
                f"\n\nYour previous result was rejected: {problem}. Return one corrected "
                f"{TOOL_NAME} tool call."
            )
        raise ExtractionError("narrative generation did not succeed")  # pragma: no cover

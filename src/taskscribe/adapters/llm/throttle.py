"""Client-side rate limiting, retry with backoff, daily call cap and call logging.

``ManagedChat`` wraps any ``ChatModel``. Every HTTP-level attempt counts as one call toward
``LLM_MAX_CALLS_PER_DAY`` and is written to ``llm_calls``.
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from taskscribe.adapters.llm.base import (
    ChatModel,
    ChatRequest,
    ChatResponse,
    LlmCallLimitError,
    LlmError,
    ProviderCapabilities,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)
from taskscribe.core.clock import Clock
from taskscribe.core.db import transaction
from taskscribe.core.repo import count_llm_calls_since, count_llm_errors_since, record_llm_call

MAX_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 20.0
# A provider asking for a longer pause than this is reported to the user, not slept on.
MAX_INLINE_WAIT_SECONDS = 30.0
QUOTA_ERROR_TAG = "QuotaExhausted"

Sleep = Callable[[float], Awaitable[None]]


class RateLimiter:
    """Sliding-window limiter: at most ``per_minute`` acquisitions in any 60 seconds."""

    def __init__(
        self,
        per_minute: int | None,
        *,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if per_minute is not None and per_minute < 1:
            raise ValueError("requests per minute must be at least 1")
        self.per_minute = per_minute
        self._sleep = sleep
        self._monotonic = monotonic
        self._stamps: deque[float] = deque()
        self._lock: asyncio.Lock | None = None

    async def acquire(self) -> None:
        if self.per_minute is None:
            return
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            while True:
                now = self._monotonic()
                while self._stamps and now - self._stamps[0] >= 60.0:
                    self._stamps.popleft()
                if len(self._stamps) < self.per_minute:
                    self._stamps.append(now)
                    return
                await self._sleep(max(60.0 - (now - self._stamps[0]), 0.01))


def utc_day_start(clock: Clock) -> str:
    now = clock.now().astimezone(UTC)
    return datetime(now.year, now.month, now.day, tzinfo=UTC).isoformat()


class ManagedChat:
    """Adds throttling, retry/backoff, the daily cap and ``llm_calls`` logging to a provider."""

    def __init__(
        self,
        inner: ChatModel,
        *,
        slot: str,
        conn: sqlite3.Connection,
        clock: Clock,
        max_calls_per_day: int,
        requests_per_minute: int | None = None,
        sleep: Sleep = asyncio.sleep,
        max_attempts: int = MAX_ATTEMPTS,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if max_calls_per_day < 1:
            raise ValueError("LLM_MAX_CALLS_PER_DAY must be at least 1")
        if not 1 <= max_attempts <= MAX_ATTEMPTS:
            raise ValueError(f"attempts per call must be between 1 and {MAX_ATTEMPTS}")
        self.inner = inner
        self.slot = slot
        self.conn = conn
        self.clock = clock
        self.max_calls_per_day = max_calls_per_day
        self.max_attempts = max_attempts
        self._sleep = sleep
        self._jitter = jitter
        self._limiter = RateLimiter(requests_per_minute, sleep=sleep)

    @property
    def provider(self) -> str:
        return self.inner.provider

    @property
    def model(self) -> str:
        return self.inner.model

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self.inner.capabilities

    def _check_budget(self) -> None:
        since = utc_day_start(self.clock)
        if count_llm_errors_since(self.conn, since, QUOTA_ERROR_TAG) > 0:
            raise QuotaExhausted("the provider's quota is used up for today; try again tomorrow")
        used = count_llm_calls_since(self.conn, since)
        if used >= self.max_calls_per_day:
            raise LlmCallLimitError(
                f"daily LLM call limit reached ({self.max_calls_per_day}); try again tomorrow"
            )

    def _log(
        self,
        request: ChatRequest,
        *,
        ok: bool,
        started: float,
        response: ChatResponse | None = None,
        error: str | None = None,
    ) -> None:
        usage = response.usage if response else None
        with transaction(self.conn):
            record_llm_call(
                self.conn,
                purpose=request.purpose,
                slot=self.slot,
                provider=self.provider,
                model=self.model,
                structured_mode=request.mode,
                ok=ok,
                created_at=self.clock.now().isoformat(),
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                latency_ms=int((time.monotonic() - started) * 1000),
                error=error,
            )

    def _delay(self, attempt: int, error: LlmError) -> float:
        if isinstance(error, RateLimited) and error.retry_after is not None:
            return max(error.retry_after, 0.0)
        backoff = min(BACKOFF_BASE_SECONDS * (2**attempt), BACKOFF_MAX_SECONDS)
        return backoff * (0.5 + self._jitter() / 2)

    async def complete(self, request: ChatRequest) -> ChatResponse:
        for attempt in range(self.max_attempts):
            self._check_budget()
            await self._limiter.acquire()
            started = time.monotonic()
            try:
                response = await self.inner.complete(request)
            except (RateLimited, ProviderUnavailable) as exc:
                self._log(request, ok=False, started=started, error=type(exc).__name__)
                last = attempt + 1 >= self.max_attempts
                delay = self._delay(attempt, exc)
                if last or delay > MAX_INLINE_WAIT_SECONDS:
                    if isinstance(exc, RateLimited) and exc.retry_after is not None:
                        raise RateLimited(
                            f"the provider's rate limit was reached; retry in "
                            f"about {int(exc.retry_after) + 1} seconds",
                            exc.retry_after,
                        ) from exc
                    raise
                await self._sleep(delay)
                continue
            except LlmError as exc:
                self._log(request, ok=False, started=started, error=type(exc).__name__)
                raise
            self._log(request, ok=True, started=started, response=response)
            return response
        raise ProviderUnavailable("the provider did not answer")  # pragma: no cover

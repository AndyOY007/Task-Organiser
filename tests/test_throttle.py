from __future__ import annotations

import pytest

from taskscribe.adapters.llm.base import (
    ChatRequest,
    ChatResponse,
    LlmCallLimitError,
    MalformedOutput,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.throttle import ManagedChat, RateLimiter
from taskscribe.core.models import Usage


class Sleeper:
    def __init__(self):
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _managed(conn, clock, script, *, cap=20, rpm=None, sleeper=None, **kw):
    chat = FakeChat(script)
    managed = ManagedChat(
        chat,
        slot="extractor",
        conn=conn,
        clock=clock,
        max_calls_per_day=cap,
        requests_per_minute=rpm,
        sleep=sleeper or Sleeper(),
        jitter=lambda: 1.0,
        **kw,
    )
    return chat, managed


def _req(purpose="extract") -> ChatRequest:
    return ChatRequest(system="s", user="u", purpose=purpose)


def _rows(conn):
    return conn.execute(
        "SELECT purpose, slot, provider, model, structured_mode, ok, error, input_tokens, "
        "output_tokens, latency_ms FROM llm_calls ORDER BY id"
    ).fetchall()


async def test_every_call_is_logged_with_slot_provider_model_and_usage(conn, clock):
    _, managed = _managed(
        conn, clock, [ChatResponse(text="a", usage=Usage(input_tokens=4, output_tokens=2))]
    )
    await managed.complete(ChatRequest(system="s", user="u", purpose="transcribe", mode=None))
    row = _rows(conn)[0]
    assert tuple(row)[:6] == ("transcribe", "extractor", "fake", "fake-model", None, 1)
    assert (row["input_tokens"], row["output_tokens"]) == (4, 2)
    assert row["latency_ms"] is not None


async def test_missing_usage_is_stored_as_null(conn, clock):
    _, managed = _managed(conn, clock, [ChatResponse(text="a")])
    await managed.complete(_req())
    assert _rows(conn)[0]["input_tokens"] is None


async def test_rate_limit_honours_retry_after_then_succeeds(conn, clock):
    sleeper = Sleeper()
    chat, managed = _managed(
        conn, clock, [RateLimited("slow", 4.0), ChatResponse(text="ok")], sleeper=sleeper
    )
    assert (await managed.complete(_req())).text == "ok"
    assert sleeper.delays == [4.0]
    assert [row["ok"] for row in _rows(conn)] == [0, 1]
    assert len(chat.requests) == 2


async def test_backoff_is_exponential_with_jitter_and_capped_at_three_attempts(conn, clock):
    sleeper = Sleeper()
    chat, managed = _managed(
        conn,
        clock,
        [ProviderUnavailable("x"), ProviderUnavailable("x"), ProviderUnavailable("x"), "never"],
        sleeper=sleeper,
    )
    with pytest.raises(ProviderUnavailable):
        await managed.complete(_req())
    assert len(chat.requests) == 3  # hard cap
    assert sleeper.delays == [1.0, 2.0]  # base * 2**attempt, jitter pinned for the test


async def test_a_long_retry_after_is_reported_not_slept_on(conn, clock):
    sleeper = Sleeper()
    chat, managed = _managed(conn, clock, [RateLimited("slow", 600.0)], sleeper=sleeper)
    with pytest.raises(RateLimited) as caught:
        await managed.complete(_req())
    assert caught.value.retry_after == 600.0 and "601" in str(caught.value)
    assert sleeper.delays == [] and len(chat.requests) == 1


async def test_non_retryable_errors_are_not_retried(conn, clock):
    chat, managed = _managed(conn, clock, [MalformedOutput("bad")])
    with pytest.raises(MalformedOutput):
        await managed.complete(_req())
    assert len(chat.requests) == 1


async def test_daily_cap_counts_every_attempt_across_slots_and_refuses_more(conn, clock):
    chat, managed = _managed(conn, clock, [], cap=2)
    other = ManagedChat(FakeChat(), slot="interpreter", conn=conn, clock=clock, max_calls_per_day=2)
    await managed.complete(_req())
    await other.complete(_req())
    with pytest.raises(LlmCallLimitError, match="daily LLM call limit"):
        await managed.complete(_req())
    assert len(chat.requests) == 1


async def test_cap_resets_on_the_next_utc_day(conn, clock):
    from datetime import timedelta

    chat, managed = _managed(conn, clock, [], cap=1)
    await managed.complete(_req())
    with pytest.raises(LlmCallLimitError):
        await managed.complete(_req())
    clock.advance(timedelta(days=1))
    await managed.complete(_req())


async def test_quota_exhausted_stops_retries_for_the_rest_of_the_day(conn, clock):
    chat, managed = _managed(conn, clock, [QuotaExhausted("quota")])
    with pytest.raises(QuotaExhausted):
        await managed.complete(_req())
    with pytest.raises(QuotaExhausted, match="tomorrow"):
        await managed.complete(_req())
    assert len(chat.requests) == 1  # the second call never reached the provider


async def test_rate_limiter_spaces_requests_within_a_minute():
    now = [0.0]
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(2, sleep=sleep, monotonic=lambda: now[0])
    for _ in range(3):
        await limiter.acquire()
    assert len(sleeps) == 1 and 59.9 <= sleeps[0] <= 60.1  # the third waits for the window
    assert RateLimiter(None).per_minute is None


def test_invalid_limits_are_rejected(conn, clock):
    with pytest.raises(ValueError):
        RateLimiter(0)
    with pytest.raises(ValueError):
        ManagedChat(FakeChat(), slot="x", conn=conn, clock=clock, max_calls_per_day=0)
    with pytest.raises(ValueError):
        ManagedChat(
            FakeChat(), slot="x", conn=conn, clock=clock, max_calls_per_day=1, max_attempts=4
        )

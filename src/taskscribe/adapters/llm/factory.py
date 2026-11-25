"""One extractor factory shared by the CLI and the Telegram bot."""

from __future__ import annotations

import sqlite3

from taskscribe.adapters.llm.anthropic import AnthropicExtractor
from taskscribe.adapters.llm.base import ExtractionError
from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.adapters.llm.narrative import (
    AnthropicNarrator,
    FakeNarrator,
    Narrator,
)
from taskscribe.config import Settings
from taskscribe.core.clock import Clock
from taskscribe.core.pipeline import Extractor


def make_extractor(settings: Settings, conn: sqlite3.Connection, clock: Clock) -> Extractor:
    provider = settings.llm_provider.strip().lower()
    if provider == "fake":
        return FakeExtractor()
    if provider == "anthropic":
        return AnthropicExtractor(
            api_key=settings.anthropic_api_key,
            model=settings.llm_model,
            conn=conn,
            clock=clock,
            max_calls_per_day=settings.llm_max_calls_per_day,
        )
    raise ExtractionError(f"unknown LLM_PROVIDER: {settings.llm_provider}")


def make_narrator(settings: Settings, conn: sqlite3.Connection, clock: Clock) -> Narrator:
    provider = settings.llm_provider.strip().lower()
    if provider == "fake":
        return FakeNarrator()
    if provider == "anthropic":
        return AnthropicNarrator(
            api_key=settings.anthropic_api_key,
            model=settings.llm_model,
            conn=conn,
            clock=clock,
            max_calls_per_day=settings.llm_max_calls_per_day,
        )
    raise ExtractionError(f"unknown LLM_PROVIDER: {settings.llm_provider}")

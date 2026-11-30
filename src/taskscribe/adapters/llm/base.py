"""Protocols, capabilities and the error hierarchy of the model layer.

Nothing outside ``adapters/llm/`` knows which provider is in use. Adapters translate every
provider-specific failure into one of the errors below, so no vendor exception escapes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from taskscribe.core.models import (
    ExtractionContext,
    ExtractionPayload,
    ExtractionResult,
    ImageInput,
    Usage,
)

StructuredMode = Literal["tool", "json_schema", "prompt"]


class LlmError(RuntimeError):
    """A model call failed. The message is user-readable and never contains note content."""


class ProviderUnavailable(LlmError):
    """The provider could not be reached, timed out or returned a server error."""


class RateLimited(LlmError):
    """The provider asked us to slow down; ``retry_after`` is in seconds when it said so."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExhausted(LlmError):
    """A daily or billing quota is used up. Retrying today will not help."""


class ProviderRefused(LlmError):
    """The model or the provider's safety layer declined to answer."""


class MalformedOutput(LlmError):
    """The output could not be parsed or validated, even after the permitted retry."""


class ContextTooLarge(LlmError):
    """The request is larger than the model's context window or the server's limits."""


class ConfigError(LlmError):
    """The configuration is unusable (bad key, missing model, unknown provider)."""


# Older name kept for callers that only care that "some model call failed".
ExtractionError = LlmError


class LlmCallLimitError(QuotaExhausted):
    """The configured daily call cap (LLM_MAX_CALLS_PER_DAY) was reached."""


@dataclass(frozen=True)
class ProviderCapabilities:
    """What one provider instance can do. Every field is overridable from configuration."""

    vision: bool = False
    tool_calling: bool = False
    json_schema_output: bool = False
    max_images_per_request: int = 1
    local: bool = False
    context_tokens: int | None = None


@dataclass
class ChatRequest:
    """Provider-neutral request: system text, user text, optional images and a schema."""

    system: str
    user: str
    images: Sequence[ImageInput] = ()
    schema: dict | None = None
    schema_name: str = "submit"
    mode: StructuredMode | None = None
    purpose: str = "extract"
    max_tokens: int = 4096


@dataclass
class ChatResponse:
    """Raw text and/or an already-parsed object (tool mode), plus usage when reported."""

    text: str | None = None
    parsed: dict | None = None
    usage: Usage | None = None
    extra: dict = field(default_factory=dict)


class ChatModel(Protocol):
    """The lower-level interface a concrete provider implements."""

    provider: str
    model: str
    capabilities: ProviderCapabilities

    async def complete(self, request: ChatRequest) -> ChatResponse: ...


class VisionExtractor(Protocol):
    """The only thing the rest of the system knows about the model.

    ``ExtractionInput`` from the build prompt is passed as its two parts: the normalised
    images and the context object (date, timezone, open tasks, conventions, glossary).
    """

    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult: ...


__all__ = [
    "ChatModel",
    "ChatRequest",
    "ChatResponse",
    "ConfigError",
    "ContextTooLarge",
    "ExtractionError",
    "ExtractionPayload",
    "LlmCallLimitError",
    "LlmError",
    "MalformedOutput",
    "ProviderCapabilities",
    "ProviderRefused",
    "ProviderUnavailable",
    "QuotaExhausted",
    "RateLimited",
    "StructuredMode",
    "VisionExtractor",
]

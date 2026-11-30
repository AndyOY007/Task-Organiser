"""Provider registry and the ``build_extractor`` factory shared by the CLI and the bot.

This is the only place that turns configuration into providers. Adding a provider means
registering one factory here (see ``docs/adding-a-provider.md``).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from taskscribe.adapters.llm.base import (
    ChatModel,
    ConfigError,
    ProviderCapabilities,
    VisionExtractor,
)
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.narrative import Narrator
from taskscribe.adapters.llm.pipeline import SingleStageExtractor, TwoStageExtractor
from taskscribe.adapters.llm.throttle import ManagedChat
from taskscribe.config import Settings, SlotConfig, is_local_url
from taskscribe.core.clock import Clock

logger = logging.getLogger(__name__)

ProviderFactory = Callable[..., ChatModel]


@dataclass(frozen=True)
class ProviderSpec:
    factory: ProviderFactory
    defaults: ProviderCapabilities
    needs_key: bool  # a key is required when the slot is not local
    needs_base_url: bool


_REGISTRY: dict[str, ProviderSpec] = {}


def register_provider(name: str, spec: ProviderSpec) -> None:
    _REGISTRY[name] = spec


def provider_names() -> list[str]:
    return sorted(_REGISTRY)


def _spec(slot: SlotConfig) -> ProviderSpec:
    if not slot.provider:
        raise ConfigError(f"{slot.name.upper()}_PROVIDER is not set")
    try:
        return _REGISTRY[slot.provider]
    except KeyError:
        raise ConfigError(
            f"unknown {slot.name.upper()}_PROVIDER {slot.provider!r}; "
            f"choose one of: {', '.join(provider_names())}"
        ) from None


def resolve_capabilities(slot: SlotConfig) -> ProviderCapabilities:
    """Provider defaults, then configuration overrides. ``local`` is derived, never assumed."""
    spec = _spec(slot)
    base = spec.defaults
    if slot.provider == "openai_compat":
        local = is_local_url(slot.base_url)
    else:
        local = base.local
    return ProviderCapabilities(
        vision=base.vision if slot.caps_vision is None else slot.caps_vision,
        tool_calling=base.tool_calling
        if slot.caps_tool_calling is None
        else slot.caps_tool_calling,
        json_schema_output=(
            base.json_schema_output if slot.caps_json_schema is None else slot.caps_json_schema
        ),
        max_images_per_request=(
            base.max_images_per_request if slot.caps_max_images is None else slot.caps_max_images
        ),
        local=local if slot.caps_local is None else slot.caps_local,
        context_tokens=(
            base.context_tokens if slot.caps_context_tokens is None else slot.caps_context_tokens
        ),
    )


# ---------------------------------------------------------------------------- factories


def _make_openai_compat(slot: SlotConfig, caps: ProviderCapabilities, **kw: Any) -> ChatModel:
    from taskscribe.adapters.llm.openai_compat import OpenAICompatChat

    return OpenAICompatChat(
        base_url=slot.base_url or "",
        model=slot.model or "",
        api_key=slot.api_key,
        capabilities=caps,
        transport=kw.get("transport"),
    )


def _make_anthropic(slot: SlotConfig, caps: ProviderCapabilities, **kw: Any) -> ChatModel:
    from taskscribe.adapters.llm.anthropic import AnthropicChat

    return AnthropicChat(
        model=slot.model or "", api_key=slot.api_key, capabilities=caps, client=kw.get("client")
    )


def _make_fake(slot: SlotConfig, caps: ProviderCapabilities, **kw: Any) -> ChatModel:
    return FakeChat(model=slot.model or "fake-model", capabilities=caps)


register_provider(
    "openai_compat",
    ProviderSpec(
        _make_openai_compat,
        # Conservative: free and local models vary, so assume the least (one image, tool calls
        # allowed because "auto" mode falls back on failure). Override after `provider-check`.
        ProviderCapabilities(
            vision=True,
            tool_calling=True,
            json_schema_output=False,
            max_images_per_request=1,
            context_tokens=None,
        ),
        needs_key=True,
        needs_base_url=True,
    ),
)
register_provider(
    "anthropic",
    ProviderSpec(
        _make_anthropic,
        ProviderCapabilities(
            vision=True,
            tool_calling=True,
            json_schema_output=False,
            max_images_per_request=20,
            local=False,
            context_tokens=None,
        ),
        needs_key=True,
        needs_base_url=False,
    ),
)
register_provider(
    "fake",
    ProviderSpec(
        _make_fake,
        ProviderCapabilities(
            vision=True,
            tool_calling=True,
            json_schema_output=True,
            max_images_per_request=8,
            local=True,
            context_tokens=100_000,
        ),
        needs_key=False,
        needs_base_url=False,
    ),
)


# --------------------------------------------------------------------------- validation


def validate_slot(slot: SlotConfig, *, needs_vision: bool) -> list[str]:
    """Raise ``ConfigError`` for an unusable slot; return non-fatal warnings."""
    spec = _spec(slot)
    prefix = slot.name.upper()
    caps = resolve_capabilities(slot)
    if slot.provider != "fake" and not (slot.model or "").strip():
        raise ConfigError(f"{prefix}_MODEL is not set; model names come from configuration only")
    if spec.needs_base_url and not (slot.base_url or "").strip():
        raise ConfigError(f"{prefix}_BASE_URL is not set")
    key = slot.api_key.get_secret_value() if slot.api_key else ""
    if spec.needs_key and not caps.local and not key.strip():
        raise ConfigError(f"{prefix}_API_KEY is missing or empty for a non-local provider")
    if needs_vision and not caps.vision:
        raise ConfigError(
            f"the {slot.name} slot reads images but vision is off; "
            f"use a vision model or set {prefix}_CAPS_VISION=true if it really supports images"
        )
    warnings: list[str] = []
    if caps.context_tokens is None:
        warnings.append(
            f"{prefix}: context size unknown; set {prefix}_CAPS_CONTEXT_TOKENS so long prompts "
            "are trimmed instead of silently truncated by the server"
        )
    return warnings


def validate_configuration(settings: Settings) -> list[str]:
    """Validate every active slot and enforce the remote-LLM acknowledgement.

    Raises ``ConfigError`` with a plain-words message; returns warnings to log once.
    """
    warnings: list[str] = []
    remote: list[SlotConfig] = []
    for name in settings.active_slot_names:
        slot = settings.slot(name)
        warnings += validate_slot(slot, needs_vision=name != "interpreter")
        if not resolve_capabilities(slot).local:
            remote.append(slot)
    if remote and not settings.ack_remote_llm:
        names = ", ".join(f"{slot.name} ({slot.provider})" for slot in remote)
        raise ConfigError(
            "Your note images and open-task text will leave this machine and go to: "
            f"{names}. Set ACK_REMOTE_LLM=true to confirm you accept this, or use a local model."
        )
    return warnings


def log_startup_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        logger.warning(warning)


# ------------------------------------------------------------------------------ builders


def build_chat(
    slot: SlotConfig,
    *,
    conn: sqlite3.Connection,
    clock: Clock,
    max_calls_per_day: int,
    **provider_kwargs: Any,
) -> ManagedChat:
    """One provider instance, wrapped with throttling, retry, the daily cap and call logging."""
    spec = _spec(slot)
    caps = resolve_capabilities(slot)
    inner = spec.factory(slot, caps, **provider_kwargs)
    return ManagedChat(
        inner,
        slot=slot.name,
        conn=conn,
        clock=clock,
        max_calls_per_day=max_calls_per_day,
        requests_per_minute=slot.requests_per_minute,
    )


def build_extractor(
    settings: Settings,
    conn: sqlite3.Connection,
    clock: Clock,
    **provider_kwargs: Any,
) -> VisionExtractor:
    """Build the configured extractor. Raises ``ConfigError`` if the setup is unusable."""
    validate_configuration(settings)

    def chat(name: str) -> ManagedChat:
        return build_chat(
            settings.slot(name),
            conn=conn,
            clock=clock,
            max_calls_per_day=settings.llm_max_calls_per_day,
            **provider_kwargs.get(name, {}),
        )

    if settings.llm_pipeline == "two_stage":
        interpreter = settings.slot("interpreter")
        return TwoStageExtractor(
            chat("transcriber"),
            chat("interpreter"),
            interpreter_mode=interpreter.structured_mode,
            fewshot=settings.fewshot_enabled,
        )
    return SingleStageExtractor(
        chat("extractor"),
        structured_mode=settings.slot("extractor").structured_mode,
        fewshot=settings.fewshot_enabled,
    )


def build_narrator(
    settings: Settings, conn: sqlite3.Connection, clock: Clock, **provider_kwargs: Any
) -> Narrator:
    """A narrator on the text slot (the interpreter in two-stage mode, else the extractor)."""
    from taskscribe.adapters.llm.narrative import ChatNarrator

    validate_configuration(settings)
    name = narrative_slot(settings)
    chat = build_chat(
        settings.slot(name),
        conn=conn,
        clock=clock,
        max_calls_per_day=settings.llm_max_calls_per_day,
        **provider_kwargs,
    )
    return ChatNarrator(chat, structured_mode=settings.slot(name).structured_mode)


def narrative_slot(settings: Settings) -> str:
    """The text slot used for the optional report narrative."""
    return "interpreter" if settings.llm_pipeline == "two_stage" else "extractor"


__all__ = [
    "ProviderSpec",
    "build_chat",
    "build_extractor",
    "build_narrator",
    "log_startup_warnings",
    "narrative_slot",
    "provider_names",
    "register_provider",
    "resolve_capabilities",
    "validate_configuration",
    "validate_slot",
]


def load_presets() -> dict[str, dict[str, Any]]:
    """Example provider configurations shipped in ``presets.toml`` (all marked verify)."""
    import tomllib
    from pathlib import Path

    path = Path(__file__).resolve().parent / "presets.toml"
    with path.open("rb") as handle:
        return tomllib.load(handle)

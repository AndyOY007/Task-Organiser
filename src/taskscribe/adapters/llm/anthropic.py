"""Anthropic provider (the upgrade path), optional extra: ``pip install taskscribe[anthropic]``.

The SDK is imported lazily so the base install does not need it. This provider is UNVERIFIED
against the live API until someone runs ``taskscribe provider-check`` with a real key; it is
tested only against mocked SDK responses.
"""

from __future__ import annotations

import base64
import inspect
from typing import Any

from pydantic import SecretStr

from taskscribe.adapters.llm.base import (
    ChatRequest,
    ChatResponse,
    ConfigError,
    ContextTooLarge,
    MalformedOutput,
    ProviderCapabilities,
    ProviderRefused,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)
from taskscribe.core.models import Usage

_TOOL_INSTRUCTION = (
    "\n\nAnswer by calling the tool `{name}` exactly once with the complete result as its input."
)


def _retry_after(exc: Any) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    value = headers.get("retry-after") if headers is not None else None
    try:
        return max(float(value), 0.0) if value is not None else None
    except (TypeError, ValueError):
        return None


def map_sdk_error(exc: Exception) -> Exception:
    """Translate an SDK exception into the model layer's error hierarchy."""
    from anthropic import APIError, APIStatusError

    if isinstance(exc, APIStatusError):
        status = exc.status_code
        message = str(getattr(exc, "message", "")).lower()
        if status == 429:
            return RateLimited("the provider's rate limit was reached", _retry_after(exc))
        if status == 402 or "credit balance" in message:
            return QuotaExhausted("the account has no remaining credit; check your billing")
        if status in (401, 403):
            return ConfigError("the API key was rejected; check EXTRACTOR_API_KEY and its slot")
        if status == 404:
            return ConfigError("the model was not found; check the MODEL setting")
        if status == 413 or (status == 400 and ("too long" in message or "too large" in message)):
            return ContextTooLarge("the request is too large for this model")
        if status == 400 or status == 422:
            return MalformedOutput(f"the provider rejected the request (HTTP {status})")
        return ProviderUnavailable(f"the provider returned HTTP {status}")
    if isinstance(exc, APIError):  # timeouts and connection failures
        return ProviderUnavailable("could not reach the provider")
    return exc


class AnthropicChat:
    """``ChatModel`` over the official Anthropic SDK."""

    provider = "anthropic"

    def __init__(
        self,
        *,
        model: str,
        api_key: str | SecretStr | None,
        capabilities: ProviderCapabilities,
        client: Any | None = None,
    ) -> None:
        if not model:
            raise ConfigError("MODEL is required; model names come from configuration only")
        self.model = model
        self.capabilities = capabilities
        if client is None:
            key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
            if not key:
                raise ConfigError("an API key is required for the anthropic provider")
            try:
                from anthropic import AsyncAnthropic
            except ImportError as exc:
                raise ConfigError(
                    "the anthropic provider needs the optional extra: "
                    "pip install taskscribe[anthropic]"
                ) from exc
            # Retries are handled once, in ManagedChat, so the SDK's own retries are off.
            client = AsyncAnthropic(api_key=key, max_retries=0)
        self._client = client

    def _kwargs(self, request: ChatRequest) -> dict[str, Any]:
        content: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.b64encode(image.data).decode("ascii"),
                },
            }
            for image in request.images
        ]
        content.append({"type": "text", "text": request.user})
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": content}],
        }
        if request.mode == "tool" and request.schema is not None:
            kwargs["system"] += _TOOL_INSTRUCTION.format(name=request.schema_name)
            kwargs["tools"] = [
                {
                    "name": request.schema_name,
                    "description": "Return the result as structured input.",
                    "input_schema": request.schema,
                }
            ]
            # Current documentation says some Claude models reject forced tool choice, so use
            # "auto" and rely on the instruction above plus validation and retry in code.
            kwargs["tool_choice"] = {"type": "auto"}
        return kwargs

    @staticmethod
    def _usage(response: Any) -> Usage | None:
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        input_tokens = getattr(usage, "input_tokens", None)
        output_tokens = getattr(usage, "output_tokens", None)
        if not isinstance(input_tokens, int) and not isinstance(output_tokens, int):
            return None
        return Usage(
            input_tokens=input_tokens if isinstance(input_tokens, int) else None,
            output_tokens=output_tokens if isinstance(output_tokens, int) else None,
        )

    async def complete(self, request: ChatRequest) -> ChatResponse:
        if request.images and not self.capabilities.vision:
            raise ConfigError("this slot is not configured for vision; set CAPS_VISION=true")
        try:
            result = self._client.messages.create(**self._kwargs(request))
            response = await result if inspect.isawaitable(result) else result
        except Exception as exc:
            mapped = map_sdk_error(exc)
            if mapped is exc:
                raise
            raise mapped from exc
        if getattr(response, "stop_reason", None) == "refusal":
            raise ProviderRefused("the model declined to answer this request")
        usage = self._usage(response)
        blocks = getattr(response, "content", None) or []
        for block in blocks:
            if getattr(block, "type", None) == "tool_use" and (
                getattr(block, "name", None) == request.schema_name
            ):
                data = getattr(block, "input", None)
                if isinstance(data, dict):
                    return ChatResponse(parsed=data, usage=usage)
                return ChatResponse(text=str(data) if data is not None else None, usage=usage)
        text = "".join(
            getattr(block, "text", "") or ""
            for block in blocks
            if getattr(block, "type", None) == "text"
        )
        return ChatResponse(text=text or None, usage=usage)

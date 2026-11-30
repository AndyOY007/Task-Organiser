"""Generic OpenAI-compatible chat-completions provider, over ``httpx`` (no vendor SDK).

Covers local servers (for example Ollama's OpenAI-compatible endpoint), hosted free tiers that
expose such an endpoint, and aggregators. Servers deviate in small ways, so this client stays
thin: it only uses the documented ``/chat/completions`` request and response fields.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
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

DEFAULT_TIMEOUT_SECONDS = 180.0  # local models on small hardware can be slow
_CONTEXT_HINTS = (
    "context_length",
    "context length",
    "maximum context",
    "too many tokens",
    "prompt is too long",
    "too long",
    "exceeds the",
    "request too large",
)
_QUOTA_HINTS = ("quota", "insufficient_quota", "billing", "credit", "exceeded your current")
_REFUSAL_HINTS = ("content_filter", "content_policy", "safety")


def parse_retry_after(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header given as seconds or as an HTTP date."""
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max((when - datetime.now(when.tzinfo)).total_seconds(), 0.0)


def _error_text(response: httpx.Response) -> str:
    """Lower-cased error code, type and message from a JSON error body, if there is one."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300].lower()
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        parts = [error.get("code"), error.get("type"), error.get("message")]
    elif isinstance(error, str):
        parts = [error]
    else:
        parts = [body.get("message") if isinstance(body, dict) else None]
    return " ".join(str(part) for part in parts if part).lower()


def map_http_error(response: httpx.Response) -> Exception:
    """Translate a non-2xx response into the model layer's error hierarchy."""
    status = response.status_code
    text = _error_text(response)
    if status == 429:
        if any(hint in text for hint in _QUOTA_HINTS) and "rate" not in text:
            return QuotaExhausted("the provider's quota is used up; check your plan and limits")
        return RateLimited(
            "the provider's rate limit was reached",
            parse_retry_after(response.headers.get("retry-after")),
        )
    if status == 402:
        return QuotaExhausted("the provider says the account has no remaining credit or quota")
    if status in (401, 403):
        return ConfigError(
            "the provider rejected the API key; check EXTRACTOR_API_KEY and its slot"
        )
    if status == 404:
        return ConfigError("the endpoint or model was not found; check BASE_URL and MODEL")
    if status == 413 or (status in (400, 422) and any(h in text for h in _CONTEXT_HINTS)):
        return ContextTooLarge("the request is too large for this model or server")
    if status in (400, 422) and any(hint in text for hint in _REFUSAL_HINTS):
        return ProviderRefused("the provider declined to process this request")
    if 400 <= status < 500:
        return MalformedOutput(f"the provider rejected the request (HTTP {status})")
    return ProviderUnavailable(f"the provider returned HTTP {status}")


def _content_text(message: dict) -> str | None:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # some servers return a list of content parts
        texts = [
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("text")
        ]
        return "".join(texts) or None
    return None


class OpenAICompatChat:
    """``ChatModel`` for any server that implements the chat-completions API."""

    provider = "openai_compat"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | SecretStr | None = None,
        capabilities: ProviderCapabilities,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url:
            raise ConfigError("BASE_URL is required for the openai_compat provider")
        if not model:
            raise ConfigError("MODEL is required; model names come from configuration only")
        key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        self.model = model
        self.capabilities = capabilities
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Content-Type": "application/json"}
        if key:
            self._headers["Authorization"] = f"Bearer {key}"
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    def _payload(self, request: ChatRequest) -> dict[str, Any]:
        user_content: str | list[dict[str, Any]]
        if request.images:
            user_content = [{"type": "text", "text": request.user}]
            for image in request.images:
                encoded = base64.b64encode(image.data).decode("ascii")
                user_content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{image.media_type};base64,{encoded}"},
                    }
                )
        else:
            user_content = request.user
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0,
            "max_tokens": request.max_tokens,
        }
        if request.mode == "tool" and request.schema is not None:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": request.schema_name,
                        "description": "Return the result as structured arguments.",
                        "parameters": request.schema,
                    },
                }
            ]
            payload["tool_choice"] = {
                "type": "function",
                "function": {"name": request.schema_name},
            }
        elif request.mode == "json_schema" and request.schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name, "schema": request.schema},
            }
        return payload

    @staticmethod
    def _usage(body: dict) -> Usage | None:
        usage = body.get("usage")
        if not isinstance(usage, dict):
            return None
        prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if not isinstance(prompt, int) and not isinstance(completion, int):
            return None
        return Usage(
            input_tokens=prompt if isinstance(prompt, int) else None,
            output_tokens=completion if isinstance(completion, int) else None,
        )

    def _parse(self, body: Any, request: ChatRequest) -> ChatResponse:
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise MalformedOutput("the provider's response had no choices")
        choice = choices[0]
        message = choice.get("message") or {}
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise ProviderRefused("the model declined to answer this request")
        usage = self._usage(body)
        calls = message.get("tool_calls")
        if request.mode == "tool" and isinstance(calls, list) and calls:
            arguments = (calls[0].get("function") or {}).get("arguments")
            if isinstance(arguments, dict):
                return ChatResponse(parsed=arguments, usage=usage)
            if isinstance(arguments, str):
                try:
                    parsed = json.loads(arguments)
                except json.JSONDecodeError:
                    return ChatResponse(text=arguments, usage=usage)  # let JSON recovery try
                if isinstance(parsed, dict):
                    return ChatResponse(parsed=parsed, usage=usage)
        return ChatResponse(text=_content_text(message), usage=usage)

    async def complete(self, request: ChatRequest) -> ChatResponse:
        if request.images and not self.capabilities.vision:
            raise ConfigError("this slot is not configured for vision; set CAPS_VISION=true")
        try:
            response = await self._client.post(
                self._url, headers=self._headers, json=self._payload(request)
            )
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable("the provider did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable("could not connect to the provider") from exc
        if response.status_code >= 400:
            raise map_http_error(response)
        try:
            body = response.json()
        except ValueError as exc:
            raise MalformedOutput("the provider returned a response that was not JSON") from exc
        return self._parse(body, request)

    async def aclose(self) -> None:
        await self._client.aclose()

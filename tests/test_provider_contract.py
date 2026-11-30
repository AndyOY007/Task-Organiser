"""One suite that every ``ChatModel`` implementation must pass, over mocked transports.

A new provider is accepted only when it passes this suite. Each harness translates a neutral
scenario (``{"kind": ...}``) into that provider's native response, so the assertions are shared.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
import pytest

from taskscribe.adapters.llm.base import (
    ChatModel,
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
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.openai_compat import OpenAICompatChat
from taskscribe.adapters.llm.structured import extract_json_object, structured_call
from taskscribe.core.models import ExtractionPayload, ImageInput

CAPS = ProviderCapabilities(
    vision=True, tool_calling=True, json_schema_output=True, max_images_per_request=4
)
OBJECT = {"transcription": "page", "operations": []}


@dataclass
class Harness:
    name: str
    seen: list = field(default_factory=list)

    def build(self, scenarios: list[dict], caps: ProviderCapabilities = CAPS) -> ChatModel:
        raise NotImplementedError

    def has_image(self) -> bool:
        raise NotImplementedError


class FakeHarness(Harness):
    def build(self, scenarios, caps=CAPS):
        script: list = []
        for item in scenarios:
            kind = item["kind"]
            if kind == "text":
                script.append(ChatResponse(text=item["text"], usage=item.get("usage")))
            elif kind == "object":
                script.append(ChatResponse(parsed=item["object"], usage=item.get("usage")))
            elif kind == "rate_limit":
                script.append(RateLimited("slow down", item["retry_after"]))
            elif kind == "quota":
                script.append(QuotaExhausted("quota"))
            elif kind == "timeout":
                script.append(ProviderUnavailable("timeout"))
            elif kind == "refusal":
                script.append(ProviderRefused("refused"))
            elif kind == "too_large":
                script.append(ContextTooLarge("too large"))
        self.chat = FakeChat(script, capabilities=caps)
        return self.chat

    def has_image(self):
        return bool(self.chat.requests[-1].images)


class OpenAIHarness(Harness):
    def build(self, scenarios, caps=CAPS):
        queue = list(scenarios)

        def handler(request: httpx.Request) -> httpx.Response:
            self.seen.append(json.loads(request.content))
            item = queue.pop(0)
            kind = item["kind"]
            usage = item.get("usage")
            body_usage = (
                {
                    "usage": {
                        "prompt_tokens": usage.input_tokens,
                        "completion_tokens": usage.output_tokens,
                    }
                }
                if usage
                else {}
            )
            if kind == "text":
                message = {"content": item["text"]}
            elif kind == "object":
                message = {
                    "content": None,
                    "tool_calls": [
                        {"function": {"name": "x", "arguments": json.dumps(item["object"])}}
                    ],
                }
            elif kind == "rate_limit":
                return httpx.Response(
                    429,
                    headers={"Retry-After": str(item["retry_after"])},
                    json={"error": {"message": "slow down", "type": "rate_limit_error"}},
                )
            elif kind == "quota":
                return httpx.Response(
                    429,
                    json={"error": {"code": "insufficient_quota", "message": "exceeded quota"}},
                )
            elif kind == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            elif kind == "refusal":
                message = {"content": None, "refusal": "I cannot help with that."}
            elif kind == "too_large":
                return httpx.Response(
                    400,
                    json={"error": {"code": "context_length_exceeded", "message": "too long"}},
                )
            else:  # pragma: no cover
                raise AssertionError(kind)
            return httpx.Response(
                200, json={"choices": [{"message": message, "finish_reason": "stop"}], **body_usage}
            )

        return OpenAICompatChat(
            base_url="http://localhost:9999/v1",
            model="m",
            api_key=None,
            capabilities=caps,
            transport=httpx.MockTransport(handler),
        )

    def has_image(self):
        parts = self.seen[-1]["messages"][1]["content"]
        return isinstance(parts, list) and any(
            part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/")
            for part in parts
        )


class AnthropicHarness(Harness):
    def build(self, scenarios, caps=CAPS):
        anthropic = pytest.importorskip("anthropic")
        try:
            import httpx2 as hx
        except ImportError:  # older SDKs use plain httpx
            hx = httpx
        from taskscribe.adapters.llm.anthropic import AnthropicChat

        queue = list(scenarios)
        seen = self.seen
        request = hx.Request("POST", "https://example.invalid/v1/messages")

        class Block:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        class Messages:
            def create(self, **kwargs):
                seen.append(kwargs)
                item = queue.pop(0)
                kind = item["kind"]
                if kind == "rate_limit":
                    resp = hx.Response(
                        429, headers={"retry-after": str(item["retry_after"])}, request=request
                    )
                    raise anthropic.RateLimitError("slow", response=resp, body=None)
                if kind == "quota":
                    resp = hx.Response(400, request=request)
                    raise anthropic.BadRequestError(
                        "Your credit balance is too low", response=resp, body=None
                    )
                if kind == "timeout":
                    raise anthropic.APITimeoutError(request=request)
                if kind == "too_large":
                    resp = hx.Response(400, request=request)
                    raise anthropic.BadRequestError(
                        "prompt is too long: 999999 tokens", response=resp, body=None
                    )
                usage = item.get("usage")
                usage_obj = (
                    Block(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens)
                    if usage
                    else None
                )
                if kind == "refusal":
                    return Block(content=[], stop_reason="refusal", usage=usage_obj)
                if kind == "object":
                    blocks = [
                        Block(
                            type="tool_use", name=kwargs["tools"][0]["name"], input=item["object"]
                        )
                    ]
                else:
                    blocks = [Block(type="text", text=item["text"])]
                return Block(content=blocks, stop_reason="end_turn", usage=usage_obj)

        client = Block(messages=Messages())
        return AnthropicChat(model="m", api_key=None, capabilities=caps, client=client)

    def has_image(self):
        content = self.seen[-1]["messages"][0]["content"]
        return any(
            block["type"] == "image" and block["source"]["type"] == "base64" for block in content
        )


HARNESSES = [FakeHarness, OpenAIHarness, AnthropicHarness]


@pytest.fixture(params=HARNESSES, ids=lambda cls: cls.__name__.removesuffix("Harness").lower())
def harness(request):
    return request.param(name=request.param.__name__)


SCHEMA = ExtractionPayload.model_json_schema()
IMAGE = ImageInput(data=b"\xff\xd8fake-jpeg", media_type="image/jpeg")


def _request(**kwargs) -> ChatRequest:
    base = {"system": "sys", "user": "hello", "schema": SCHEMA, "schema_name": "submit"}
    return ChatRequest(**{**base, **kwargs})


async def test_text_only_call(harness):
    chat = harness.build([{"kind": "text", "text": "hi there"}])
    response = await chat.complete(_request(mode=None, schema=None))
    assert response.text == "hi there"


async def test_image_call_sends_the_image(harness):
    chat = harness.build([{"kind": "text", "text": "ok"}])
    await chat.complete(_request(mode=None, schema=None, images=[IMAGE]))
    assert harness.has_image()


async def test_image_call_refused_when_slot_lacks_vision(harness):
    no_vision = ProviderCapabilities(vision=False)
    chat = harness.build([{"kind": "text", "text": "ok"}], caps=no_vision)
    with pytest.raises(ConfigError):
        await chat.complete(_request(mode=None, schema=None, images=[IMAGE]))


async def test_forced_structured_output_in_tool_mode(harness):
    chat = harness.build([{"kind": "object", "object": OBJECT}])
    response = await chat.complete(_request(mode="tool"))
    assert response.parsed == OBJECT


@pytest.mark.parametrize("mode", ["json_schema", "prompt"])
async def test_structured_output_in_text_modes(harness, mode):
    chat = harness.build([{"kind": "text", "text": json.dumps(OBJECT)}])
    response = await chat.complete(_request(mode=mode))
    assert extract_json_object(response.text) == OBJECT


async def test_malformed_output_is_recovered_by_one_retry(harness):
    chat = harness.build(
        [
            {"kind": "text", "text": "Sorry, here is the page: {truncated"},
            {"kind": "text", "text": "```json\n" + json.dumps(OBJECT) + "\n```"},
        ]
    )
    value, _, _ = await structured_call(
        chat, ExtractionPayload, system="s", user="u", mode_setting="prompt"
    )
    assert value.transcription == "page"


async def test_malformed_output_twice_raises_malformed_output(harness):
    chat = harness.build(
        [{"kind": "text", "text": "no json"}, {"kind": "text", "text": "still no"}]
    )
    with pytest.raises(MalformedOutput):
        await structured_call(chat, ExtractionPayload, system="s", user="u", mode_setting="prompt")


async def test_rate_limit_maps_to_rate_limited_with_retry_after(harness):
    chat = harness.build([{"kind": "rate_limit", "retry_after": 7}])
    with pytest.raises(RateLimited) as caught:
        await chat.complete(_request(mode=None, schema=None))
    assert caught.value.retry_after == 7


async def test_quota_exhausted_is_mapped(harness):
    chat = harness.build([{"kind": "quota"}])
    with pytest.raises(QuotaExhausted):
        await chat.complete(_request(mode=None, schema=None))


async def test_timeout_maps_to_provider_unavailable(harness):
    chat = harness.build([{"kind": "timeout"}])
    with pytest.raises(ProviderUnavailable):
        await chat.complete(_request(mode=None, schema=None))


async def test_refusal_maps_to_provider_refused(harness):
    chat = harness.build([{"kind": "refusal"}])
    with pytest.raises(ProviderRefused):
        await chat.complete(_request(mode=None, schema=None))


async def test_oversized_input_maps_to_context_too_large(harness):
    chat = harness.build([{"kind": "too_large"}])
    with pytest.raises(ContextTooLarge):
        await chat.complete(_request(mode=None, schema=None))


async def test_usage_is_reported_when_present_and_none_when_absent(harness):
    from taskscribe.core.models import Usage

    chat = harness.build(
        [
            {"kind": "text", "text": "a", "usage": Usage(input_tokens=11, output_tokens=7)},
            {"kind": "text", "text": "b"},
        ]
    )
    first = await chat.complete(_request(mode=None, schema=None))
    second = await chat.complete(_request(mode=None, schema=None))
    assert (first.usage.input_tokens, first.usage.output_tokens) == (11, 7)
    assert second.usage is None


def test_exceptions_never_expose_vendor_types(harness):
    """Adapters map every failure; the hierarchy is the only thing callers catch."""
    from taskscribe.adapters.llm import base

    for name in (
        "ProviderUnavailable",
        "RateLimited",
        "QuotaExhausted",
        "ProviderRefused",
        "MalformedOutput",
        "ContextTooLarge",
        "ConfigError",
    ):
        assert issubclass(getattr(base, name), base.LlmError)

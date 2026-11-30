"""Deterministic providers for offline tests and demos. No network, no key."""

from __future__ import annotations

import json
from collections.abc import Sequence

from taskscribe.adapters.llm.base import (
    ChatRequest,
    ChatResponse,
    ConfigError,
    ProviderCapabilities,
)
from taskscribe.core.models import ExtractionContext, ExtractionResult, ImageInput, Operation

FAKE_TRANSCRIPT = "(fake transcript)"
FAKE_CAPABILITIES = ProviderCapabilities(
    vision=True,
    tool_calling=True,
    json_schema_output=True,
    max_images_per_request=8,
    local=True,
    context_tokens=100_000,
)


class FakeChat:
    """Scripted ``ChatModel``.

    Each script item answers one call: a ``str`` is raw text (it may be deliberately
    malformed), a ``dict`` is a parsed object, a ``ChatResponse`` is returned as is, and an
    exception instance is raised. With an empty script it answers with an empty extraction (or
    a plain transcript for text calls), so the whole system runs offline.
    """

    provider = "fake"

    def __init__(
        self,
        script: Sequence[str | dict | ChatResponse | BaseException] | None = None,
        *,
        model: str = "fake-model",
        capabilities: ProviderCapabilities = FAKE_CAPABILITIES,
    ) -> None:
        self.script = list(script or [])
        self.model = model
        self.capabilities = capabilities
        self.requests: list[ChatRequest] = []

    def _default(self, request: ChatRequest) -> ChatResponse:
        """Answer like a healthy model so the whole system, even provider-check, runs offline."""
        if request.schema is None:
            if "secret code is " in request.user:
                return ChatResponse(text=request.user.split("secret code is ")[1].split(".")[0])
            if request.images and request.purpose == "provider_check":
                return ChatResponse(text="[x] buy milk\n~~old plan~~")
            return ChatResponse(text=FAKE_TRANSCRIPT)
        if request.schema_name == "submit_narrative":
            payload: dict = {"narrative": ""}
        elif request.schema_name == "submit_answer":
            payload = {"answer": "ok"}
        else:
            payload = {"transcription": FAKE_TRANSCRIPT, "operations": []}
        return ChatResponse(text=json.dumps(payload))

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if request.images and not self.capabilities.vision:
            raise ConfigError("this slot is not configured for vision; set CAPS_VISION=true")
        if not self.script:
            return self._default(request)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, ChatResponse):
            return item
        if isinstance(item, dict):
            return ChatResponse(parsed=item)
        return ChatResponse(text=item)


class FakeExtractor:
    """A ``VisionExtractor`` returning scripted results, for tests above the model layer."""

    def __init__(
        self,
        results: Sequence[ExtractionResult] | None = None,
        *,
        transcription: str = FAKE_TRANSCRIPT,
        default_operations: Sequence[Operation] = (),
    ) -> None:
        self.results = list(results or [])
        self.default_transcription = transcription
        self.default_operations = list(default_operations)
        self.calls: list[tuple[list[ImageInput], ExtractionContext]] = []

    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult:
        self.calls.append((list(images), context))
        if self.results:
            return self.results.pop(0)
        return ExtractionResult(
            transcription=self.default_transcription, operations=list(self.default_operations)
        )

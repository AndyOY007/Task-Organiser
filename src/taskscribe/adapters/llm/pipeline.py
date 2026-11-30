"""The two extractor assemblies, built from provider-neutral pieces on top of ``ChatModel``.

``SingleStageExtractor`` sends image and context to one model. ``TwoStageExtractor`` has a
vision *transcriber* read the page and a text-only *interpreter* turn the transcription into
operations. Both implement ``VisionExtractor`` and never branch on a provider name.

Model calls per logical extraction (each page-chunk counts separately; a chunk is up to the
slot's ``max_images_per_request`` pages): single stage makes at most 2 structured requests,
two-stage at most 1 transcription request per chunk plus 2 structured requests. Every request
can in turn be repeated up to 3 times on rate limit or outage (see ``throttle.py``).
"""

from __future__ import annotations

from collections.abc import Sequence

from taskscribe.adapters.llm.base import (
    ChatModel,
    ChatRequest,
    ConfigError,
    ContextTooLarge,
    MalformedOutput,
)
from taskscribe.adapters.llm.prompt import (
    build_system_prompt,
    build_transcribe_user_prompt,
    build_user_prompt,
    estimate_tokens,
)
from taskscribe.adapters.llm.structured import structured_call
from taskscribe.core.models import (
    ExtractionContext,
    ExtractionPayload,
    ExtractionResult,
    ImageInput,
    Operation,
    Usage,
)

SCHEMA_NAME = "submit_extraction"
OUTPUT_TOKENS = 4096


def chunk_images(images: Sequence[ImageInput], size: int) -> list[list[ImageInput]]:
    size = max(size, 1)
    return [list(images[start : start + size]) for start in range(0, len(images), size)]


def merge_usage(items: Sequence[Usage | None]) -> Usage | None:
    reported = [item for item in items if item is not None]
    if not reported:
        return None

    def total(values: list[int | None]) -> int | None:
        present = [value for value in values if value is not None]
        return sum(present) if present else None

    return Usage(
        input_tokens=total([item.input_tokens for item in reported]),
        output_tokens=total([item.output_tokens for item in reported]),
    )


def fit_context(
    context: ExtractionContext,
    *,
    system: str,
    budget: int | None,
    images: int = 0,
    transcription: str | None = None,
) -> ExtractionContext:
    """Drop the oldest-due open tasks until the prompt fits the slot's known context budget."""
    if budget is None:
        return context
    available = budget - OUTPUT_TOKENS
    tasks = list(context.open_tasks)
    dropped = 0
    while True:
        trial = context.model_copy(update={"open_tasks": tasks})
        used = estimate_tokens(system, build_user_prompt(trial, transcription), images=images)
        if used <= available:
            break
        if not tasks:
            raise ContextTooLarge(
                "the prompt does not fit the model's context even without any open tasks; "
                "shorten conventions.md or glossary.txt, or raise the slot's CAPS_CONTEXT_TOKENS"
            )
        # Estimate in one step how many tasks to drop instead of re-rendering each time.
        per_task = max(used // max(len(tasks) + 4, 1), 1)
        step = max((used - available) // per_task, 1)
        step = min(step, len(tasks))
        tasks = tasks[step:]
        dropped += step
    return context.model_copy(
        update={"open_tasks": tasks, "omitted_tasks": context.omitted_tasks + dropped}
    )


def _omission_warning(count: int) -> list[str]:
    if count <= 0:
        return []
    return [
        f"{count} open task(s) were left out of the model's context (oldest due first), so "
        "lines about them cannot be matched this time."
    ]


class SingleStageExtractor:
    """One model reads the image(s) and returns operations."""

    def __init__(
        self,
        chat: ChatModel,
        *,
        structured_mode: str = "auto",
        fewshot: bool = False,
    ) -> None:
        self.chat = chat
        self.structured_mode = structured_mode
        self.fewshot = fewshot

    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult:
        caps = self.chat.capabilities
        if images and not caps.vision:
            raise ConfigError(
                "the extractor model has no vision; use a vision model or the two_stage pipeline"
            )
        system = build_system_prompt(
            "single",
            conventions=context.conventions,
            glossary=context.glossary,
            fewshot=self.fewshot,
        )
        transcriptions: list[str] = []
        operations: list[Operation] = []
        usages: list[Usage | None] = []
        omitted = context.omitted_tasks
        for chunk in chunk_images(images, caps.max_images_per_request):
            fitted = fit_context(
                context, system=system, budget=caps.context_tokens, images=len(chunk)
            )
            omitted = max(omitted, fitted.omitted_tasks)
            payload, usage, _ = await structured_call(
                self.chat,
                ExtractionPayload,
                system=system,
                user=build_user_prompt(fitted),
                images=chunk,
                schema_name=SCHEMA_NAME,
                mode_setting=self.structured_mode,
                purpose="extract",
                max_tokens=OUTPUT_TOKENS,
            )
            transcriptions.append(payload.transcription)
            operations.extend(payload.operations)
            usages.append(usage)
        return ExtractionResult(
            transcription="\n".join(transcriptions),
            operations=operations,
            usage=merge_usage(usages),
            warnings=_omission_warning(omitted),
        )


class TwoStageExtractor:
    """A vision transcriber reads the page; a text-only interpreter proposes operations."""

    def __init__(
        self,
        transcriber: ChatModel,
        interpreter: ChatModel,
        *,
        interpreter_mode: str = "auto",
        fewshot: bool = False,
    ) -> None:
        self.transcriber = transcriber
        self.interpreter = interpreter
        self.interpreter_mode = interpreter_mode
        self.fewshot = fewshot

    async def _transcribe(self, images: Sequence[ImageInput], context: ExtractionContext):
        caps = self.transcriber.capabilities
        if not caps.vision:
            raise ConfigError("the transcriber model has no vision; choose a vision model")
        system = build_system_prompt(
            "transcriber",
            conventions=context.conventions,
            glossary=context.glossary,
            fewshot=self.fewshot,
        )
        pages: list[str] = []
        usages: list[Usage | None] = []
        for chunk in chunk_images(images, caps.max_images_per_request):
            response = await self.transcriber.complete(
                ChatRequest(
                    system=system,
                    user=build_transcribe_user_prompt(),
                    images=chunk,
                    mode=None,
                    purpose="transcribe",
                    max_tokens=OUTPUT_TOKENS,
                )
            )
            text = (response.text or "").strip()
            if not text:
                raise MalformedOutput("the transcriber returned no text")
            pages.append(text)
            usages.append(response.usage)
        if len(pages) == 1:
            return pages[0], usages
        return "\n".join(f"--- page {n} ---\n{page}" for n, page in enumerate(pages, 1)), usages

    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult:
        transcription, usages = await self._transcribe(images, context)
        system = build_system_prompt(
            "interpreter",
            conventions=context.conventions,
            glossary=context.glossary,
            fewshot=self.fewshot,
        )
        fitted = fit_context(
            context,
            system=system,
            budget=self.interpreter.capabilities.context_tokens,
            transcription=transcription,
        )
        payload, usage, _ = await structured_call(
            self.interpreter,
            ExtractionPayload,
            system=system,
            user=build_user_prompt(fitted, transcription),
            schema_name=SCHEMA_NAME,
            mode_setting=self.interpreter_mode,
            purpose="interpret",
            max_tokens=OUTPUT_TOKENS,
        )
        usages.append(usage)
        return ExtractionResult(
            transcription=transcription,  # code, not the model, owns the transcription
            operations=payload.operations,
            usage=merge_usage(usages),
            warnings=_omission_warning(max(context.omitted_tasks, fitted.omitted_tasks)),
        )

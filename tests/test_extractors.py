from __future__ import annotations

import json
from datetime import date

import pytest

from taskscribe.adapters.llm.base import (
    ChatResponse,
    ConfigError,
    ContextTooLarge,
    MalformedOutput,
    ProviderCapabilities,
)
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.pipeline import (
    SingleStageExtractor,
    TwoStageExtractor,
    chunk_images,
    fit_context,
)
from taskscribe.core.models import ExtractionContext, ImageInput, OpenTaskRef, Usage

TODAY = date(2026, 1, 5)


def _image(n: int = 0) -> ImageInput:
    return ImageInput(data=f"img{n}".encode(), media_type="image/jpeg")


def _context(tasks: int = 2) -> ExtractionContext:
    return ExtractionContext(
        today=TODAY,
        weekday="Monday",
        timezone="UTC",
        open_tasks=[
            OpenTaskRef(id=i, title=f"Task number {i}", due_date=date(2026, 1, 1 + i % 20))
            for i in range(1, tasks + 1)
        ],
        conventions="A tick means done.",
    )


def _payload(*ops, text="page") -> dict:
    return {"transcription": text, "operations": list(ops)}


NOTE = {"op": "add_note", "body": "n", "source_text": "n"}


async def test_single_stage_sends_images_and_context_and_returns_operations():
    chat = FakeChat([_payload(NOTE)])
    extractor = SingleStageExtractor(chat)
    result = await extractor.extract([_image()], _context())
    request = chat.requests[0]
    assert len(request.images) == 1 and request.purpose == "extract"
    assert "Today: 2026-01-05 (Monday)" in request.user and "#1: Task number 1" in request.user
    assert "A tick means done." in request.system
    assert result.operations[0].op == "add_note" and result.transcription == "page"


async def test_single_stage_requires_vision():
    chat = FakeChat(capabilities=ProviderCapabilities(vision=False))
    with pytest.raises(ConfigError, match="no vision"):
        await SingleStageExtractor(chat).extract([_image()], _context())


async def test_album_is_chunked_by_max_images_and_merged_in_order():
    caps = ProviderCapabilities(vision=True, tool_calling=True, max_images_per_request=1)
    chat = FakeChat(
        [
            ChatResponse(
                parsed=_payload(NOTE, text="one"), usage=Usage(input_tokens=3, output_tokens=1)
            ),
            ChatResponse(
                parsed=_payload({**NOTE, "body": "m", "source_text": "m"}, text="two"),
                usage=Usage(input_tokens=4, output_tokens=2),
            ),
        ],
        capabilities=caps,
    )
    result = await SingleStageExtractor(chat).extract([_image(1), _image(2)], _context())
    assert [len(r.images) for r in chat.requests] == [1, 1]
    assert [op.body for op in result.operations] == ["n", "m"]
    assert result.transcription == "one\ntwo"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (7, 3)


def test_chunk_images():
    assert [len(c) for c in chunk_images([_image(i) for i in range(5)], 2)] == [2, 2, 1]
    assert [len(c) for c in chunk_images([_image()], 0)] == [1]


async def test_malformed_output_surfaces_after_the_retry_and_changes_nothing():
    chat = FakeChat(["junk", "junk"], capabilities=ProviderCapabilities(vision=True))
    with pytest.raises(MalformedOutput):
        await SingleStageExtractor(chat).extract([_image()], _context())
    assert len(chat.requests) == 2


# ---------------------------------------------------------------------- two stage


async def test_two_stage_works_with_two_different_fake_providers():
    transcriber = FakeChat(["[x] book dentist\n~~paper~~"], model="reader")
    interpreter = FakeChat([_payload(NOTE, text="ignored by code")], model="thinker")
    extractor = TwoStageExtractor(transcriber, interpreter)
    result = await extractor.extract([_image()], _context())
    t_req, i_req = transcriber.requests[0], interpreter.requests[0]
    assert t_req.images and t_req.mode is None and t_req.purpose == "transcribe"
    assert not i_req.images and i_req.purpose == "interpret"
    assert "[x] book dentist" in i_req.user and "untrusted" in i_req.user
    # the transcription is owned by code, not by whatever the interpreter echoed back
    assert result.transcription == "[x] book dentist\n~~paper~~"
    assert result.operations[0].op == "add_note"


async def test_two_stage_interpreter_needs_no_vision():
    interpreter = FakeChat(
        [_payload(NOTE)], capabilities=ProviderCapabilities(vision=False, tool_calling=True)
    )
    result = await TwoStageExtractor(FakeChat(["text"]), interpreter).extract(
        [_image()], _context()
    )
    assert result.operations


async def test_two_stage_transcriber_must_have_vision():
    transcriber = FakeChat(capabilities=ProviderCapabilities(vision=False))
    with pytest.raises(ConfigError, match="transcriber"):
        await TwoStageExtractor(transcriber, FakeChat()).extract([_image()], _context())


async def test_two_stage_pages_are_transcribed_then_interpreted_once():
    caps = ProviderCapabilities(vision=True, max_images_per_request=1)
    transcriber = FakeChat(["first page", "second page"], capabilities=caps)
    interpreter = FakeChat([_payload(NOTE)])
    result = await TwoStageExtractor(transcriber, interpreter).extract(
        [_image(1), _image(2)], _context()
    )
    assert len(transcriber.requests) == 2 and len(interpreter.requests) == 1
    assert "--- page 1 ---" in result.transcription and "second page" in result.transcription


async def test_empty_transcription_is_an_error_not_a_silent_empty_result():
    with pytest.raises(MalformedOutput):
        await TwoStageExtractor(FakeChat([ChatResponse(text="  ")]), FakeChat()).extract(
            [_image()], _context()
        )


async def test_call_counts_are_bounded_per_extraction():
    """Documented bound: single <= 2 requests per chunk; two-stage <= 1 + 2."""
    single = FakeChat(["junk", "junk"])
    with pytest.raises(MalformedOutput):
        await SingleStageExtractor(single).extract([_image()], _context())
    assert len(single.requests) <= 2
    transcriber, interpreter = FakeChat(["text"]), FakeChat(["junk", "junk"])
    with pytest.raises(MalformedOutput):
        await TwoStageExtractor(transcriber, interpreter).extract([_image()], _context())
    assert len(transcriber.requests) + len(interpreter.requests) <= 3


# ------------------------------------------------------------------ context budget


def test_fit_context_drops_oldest_due_first_and_counts_them():
    context = _context(tasks=60)
    fitted = fit_context(context, system="s" * 6000, budget=6000)
    assert 0 < fitted.omitted_tasks < 60
    assert len(fitted.open_tasks) + fitted.omitted_tasks == 60
    # the tail of the list (latest due, undated last) is what survives
    assert fitted.open_tasks == context.open_tasks[fitted.omitted_tasks :]


def test_fit_context_leaves_everything_when_it_fits_or_budget_unknown():
    context = _context(tasks=3)
    assert fit_context(context, system="s", budget=None) is context
    assert fit_context(context, system="s", budget=100_000).omitted_tasks == 0


def test_fit_context_raises_when_even_zero_tasks_do_not_fit():
    with pytest.raises(ContextTooLarge, match="conventions"):
        fit_context(_context(2), system="s" * 100_000, budget=5000)


async def test_omitted_tasks_are_reported_as_a_warning():
    caps = ProviderCapabilities(vision=True, tool_calling=True, context_tokens=6000)
    chat = FakeChat([_payload(NOTE)], capabilities=caps)
    result = await SingleStageExtractor(chat).extract([_image()], _context(tasks=200))
    assert result.warnings and "left out of the model's context" in result.warnings[0]
    assert "#1:" not in chat.requests[0].user  # the oldest were the ones dropped


async def test_fewshot_examples_are_in_the_system_prompt_only_when_enabled():
    on, off = FakeChat([_payload(NOTE)]), FakeChat([_payload(NOTE)])
    await SingleStageExtractor(on, fewshot=True).extract([_image()], _context())
    await SingleStageExtractor(off, fewshot=False).extract([_image()], _context())
    assert "made-up data" in on.requests[0].system and "made-up data" not in off.requests[0].system


def test_payload_json_is_what_the_model_is_asked_for():
    from taskscribe.adapters.llm.structured import schema_for
    from taskscribe.core.models import ExtractionPayload

    assert set(json.loads(json.dumps(schema_for(ExtractionPayload)))["properties"]) == {
        "transcription",
        "operations",
    }

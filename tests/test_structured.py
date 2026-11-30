from __future__ import annotations

import json

import pytest

from taskscribe.adapters.llm.base import (
    ChatResponse,
    MalformedOutput,
    ProviderCapabilities,
)
from taskscribe.adapters.llm.fake import FakeChat
from taskscribe.adapters.llm.structured import (
    available_modes,
    extract_json_object,
    inline_schema,
    schema_for,
    structured_call,
)
from taskscribe.core.models import ExtractionPayload, Usage

VALID = {
    "transcription": "x",
    "operations": [{"op": "add_note", "body": "n", "source_text": "n"}],
}


# ------------------------------------------------------------------ extract_json_object


def test_plain_object():
    assert extract_json_object('{"a": 1}') == {"a": 1}


def test_fenced_json():
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('```\n{"a": 1}\n```') == {"a": 1}


def test_commentary_before_and_after():
    text = 'Sure! Here is the result:\n{"a": {"b": [1, 2]}}\nLet me know if you need more.'
    assert extract_json_object(text) == {"a": {"b": [1, 2]}}


def test_braces_inside_strings_do_not_confuse_balancing():
    assert extract_json_object('{"a": "x } y { z"}') == {"a": "x } y { z"}


def test_trailing_commas_are_repaired():
    assert extract_json_object('{"a": [1, 2,], "b": 1,}') == {"a": [1, 2], "b": 1}


def test_single_quoted_object_is_repaired_when_unambiguous():
    assert extract_json_object("{'a': 'b'}") == {"a": "b"}


def test_valid_object_with_apostrophes_is_untouched():
    assert extract_json_object('{"a": "it\'s fine"}') == {"a": "it's fine"}


def test_first_parseable_object_wins_after_a_broken_one():
    assert extract_json_object('{not json} then {"ok": true}') == {"ok": True}


@pytest.mark.parametrize(
    "text",
    [
        '{"transcription": "x", "operations": [{"op": "add_note"',  # truncated
        "",
        "   ",
        None,
        "I'm sorry, I can't help with that request.",  # a refusal message
        "[1, 2, 3]",
    ],
)
def test_unusable_output_raises_malformed_output(text):
    with pytest.raises(MalformedOutput):
        extract_json_object(text)


def test_never_evaluates_code():
    with pytest.raises(MalformedOutput):
        extract_json_object("{'a': __import__('os').system('true')}")


# --------------------------------------------------------------------------- schema


def test_schema_is_generated_from_the_validation_models_and_inlined():
    schema = schema_for(ExtractionPayload)
    assert "$defs" not in json.dumps(schema) and "$ref" not in json.dumps(schema)
    assert set(schema["properties"]) == {"transcription", "operations"}
    assert "usage" not in schema["properties"]  # code-owned metadata is not asked of the model
    assert inline_schema({"$defs": {"A": {"type": "string"}}, "x": {"$ref": "#/$defs/A"}}) == {
        "x": {"type": "string"}
    }


# --------------------------------------------------------------------------- modes


def test_auto_follows_declared_capabilities():
    both = FakeChat(capabilities=ProviderCapabilities(tool_calling=True, json_schema_output=True))
    tools = FakeChat(capabilities=ProviderCapabilities(tool_calling=True))
    schema = FakeChat(capabilities=ProviderCapabilities(json_schema_output=True))
    neither = FakeChat(capabilities=ProviderCapabilities())
    assert available_modes(both, "auto") == ["tool", "json_schema", "prompt"]
    assert available_modes(tools, "auto") == ["tool", "prompt"]
    assert available_modes(schema, "auto") == ["json_schema", "prompt"]
    assert available_modes(neither, "auto") == ["prompt"]


def test_explicit_mode_is_honoured_with_fallback_below_it():
    chat = FakeChat(capabilities=ProviderCapabilities())
    assert available_modes(chat, "json_schema") == ["json_schema", "prompt"]
    assert available_modes(chat, "prompt") == ["prompt"]


# --------------------------------------------------------------------- structured_call


async def test_tool_mode_object_is_validated():
    chat = FakeChat([VALID])
    value, usage, mode = await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert mode == "tool" and value.operations[0].op == "add_note" and usage is None
    assert chat.requests[0].mode == "tool" and chat.requests[0].schema is not None


async def test_prompt_mode_appends_the_schema_to_the_user_text():
    chat = FakeChat([json.dumps(VALID)], capabilities=ProviderCapabilities())
    await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert chat.requests[0].mode == "prompt"
    assert chat.requests[0].user.startswith("u")
    assert "JSON schema" in chat.requests[0].user and '"operations"' in chat.requests[0].user


async def test_unparseable_output_falls_back_one_mode_down_once():
    chat = FakeChat(["not json", json.dumps(VALID)])
    value, _, mode = await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert [r.mode for r in chat.requests] == ["tool", "json_schema"]
    assert mode == "json_schema" and value.transcription == "x"


async def test_validation_failure_retries_once_with_the_error_appended():
    bad = {"transcription": "x", "operations": [{"op": "complete_task", "task_id": "NaN"}]}
    chat = FakeChat([bad, VALID], capabilities=ProviderCapabilities(tool_calling=True))
    value, _, _ = await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert value.transcription == "x"
    assert "rejected" in chat.requests[1].user and "operations" in chat.requests[1].user


async def test_second_failure_raises_and_never_makes_a_third_call():
    chat = FakeChat(["junk", "more junk", json.dumps(VALID)])
    with pytest.raises(MalformedOutput):
        await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert len(chat.requests) == 2  # the shared retry budget is one


async def test_extra_fields_and_wrong_types_are_rejected():
    extra = {"transcription": "x", "operations": [], "surprise": 1}
    chat = FakeChat([extra, extra])
    with pytest.raises(MalformedOutput):
        await structured_call(chat, ExtractionPayload, system="s", user="u")


async def test_usage_is_summed_across_the_retry():
    chat = FakeChat(
        [
            ChatResponse(text="junk", usage=Usage(input_tokens=5, output_tokens=1)),
            ChatResponse(text=json.dumps(VALID), usage=Usage(input_tokens=6, output_tokens=2)),
        ],
        capabilities=ProviderCapabilities(),
    )
    _, usage, _ = await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert (usage.input_tokens, usage.output_tokens) == (11, 3)


async def test_server_rejecting_a_mode_falls_back():
    chat = FakeChat([MalformedOutput("HTTP 400"), json.dumps(VALID)])
    _, _, mode = await structured_call(chat, ExtractionPayload, system="s", user="u")
    assert mode == "json_schema"

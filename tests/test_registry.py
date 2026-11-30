from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from taskscribe.adapters.llm.base import ConfigError
from taskscribe.adapters.llm.pipeline import SingleStageExtractor, TwoStageExtractor
from taskscribe.adapters.llm.registry import (
    build_extractor,
    load_presets,
    provider_names,
    resolve_capabilities,
    validate_configuration,
)
from taskscribe.config import Settings, is_local_url
from taskscribe.core.models import ExtractionContext, ImageInput

BASE = dict(_env_file=None, timezone="UTC")
CONTEXT = ExtractionContext(
    today=date(2026, 1, 5), weekday="Monday", timezone="UTC", open_tasks=[], conventions="c"
)
IMAGE = ImageInput(data=b"jpeg", media_type="image/jpeg")
PAYLOAD = {
    "transcription": "page",
    "operations": [{"op": "add_note", "body": "n", "source_text": "n"}],
}


def _settings(**kw) -> Settings:
    return Settings(**{**BASE, **kw})


LOCAL = dict(
    extractor_provider="openai_compat",
    extractor_base_url="http://localhost:11434/v1",
    extractor_model="some-local-model",
)


# ------------------------------------------------------------------- local detection


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://localhost:11434/v1", True),
        ("http://127.0.0.1:8080/v1", True),
        ("http://192.168.1.20:8000", True),
        ("http://10.0.0.5/v1", True),
        ("http://[::1]:11434/v1", True),
        ("https://api.example.com/v1", False),
        ("https://8.8.8.8/v1", False),
        ("", False),
        (None, False),
    ],
)
def test_is_local_url(url, local):
    assert is_local_url(url) is local


def test_capabilities_defaults_overrides_and_derived_local():
    slot = _settings(**LOCAL, extractor_caps_max_images=3, extractor_caps_json_schema=True).slot(
        "extractor"
    )
    caps = resolve_capabilities(slot)
    assert (
        caps.local and caps.vision and caps.json_schema_output and caps.max_images_per_request == 3
    )
    remote = _settings(
        extractor_provider="openai_compat", extractor_base_url="https://x.example/v1"
    )
    assert resolve_capabilities(remote.slot("extractor")).local is False
    forced = _settings(
        extractor_provider="openai_compat",
        extractor_base_url="https://x.example/v1",
        extractor_caps_local=True,
    )
    assert resolve_capabilities(forced.slot("extractor")).local is True


def test_profiles_bundle_defaults_and_each_is_overridable():
    small, large = _settings(llm_profile="small"), _settings(llm_profile="large")
    assert small.fewshot_enabled and not large.fewshot_enabled
    assert small.max_context_tasks < large.max_context_tasks
    assert small.max_image_edge < large.max_image_edge
    tuned = _settings(
        llm_profile="large", context_max_tasks=7, prompt_fewshot=True, image_max_edge=640
    )
    assert (tuned.max_context_tasks, tuned.fewshot_enabled, tuned.max_image_edge) == (7, True, 640)


# ------------------------------------------------------------------------ validation


def test_local_slot_without_key_is_fine():
    assert validate_configuration(_settings(**LOCAL)) is not None


def test_unset_model_is_a_readable_error():
    with pytest.raises(ConfigError, match="EXTRACTOR_MODEL"):
        validate_configuration(
            _settings(extractor_provider="openai_compat", extractor_base_url="http://localhost/v1")
        )


def test_missing_base_url_is_a_readable_error():
    with pytest.raises(ConfigError, match="EXTRACTOR_BASE_URL"):
        validate_configuration(_settings(extractor_provider="openai_compat", extractor_model="m"))


def test_unknown_provider_lists_the_choices():
    with pytest.raises(ConfigError, match="anthropic"):
        validate_configuration(_settings(extractor_provider="nope", extractor_model="m"))


def test_non_local_slot_needs_a_key_and_an_acknowledgement():
    remote = dict(
        extractor_provider="openai_compat",
        extractor_base_url="https://api.example.com/v1",
        extractor_model="m",
    )
    with pytest.raises(ConfigError, match="API_KEY"):
        validate_configuration(_settings(**remote, ack_remote_llm=True))
    with pytest.raises(ConfigError, match="ACK_REMOTE_LLM") as caught:
        validate_configuration(_settings(**remote, extractor_api_key="k"))
    assert "leave this machine" in str(caught.value)
    validate_configuration(_settings(**remote, extractor_api_key="k", ack_remote_llm=True))


def test_any_remote_active_slot_triggers_the_privacy_gate():
    two = dict(
        llm_pipeline="two_stage",
        transcriber_provider="openai_compat",
        transcriber_base_url="http://localhost:11434/v1",
        transcriber_model="reader",
        interpreter_provider="anthropic",
        interpreter_model="m",
        interpreter_api_key="k",
    )
    with pytest.raises(ConfigError, match="interpreter"):
        validate_configuration(_settings(**two))
    validate_configuration(_settings(**two, ack_remote_llm=True))


def test_inactive_slots_are_not_validated_or_gated():
    # a remote transcriber is configured but the pipeline is single-stage and local
    validate_configuration(
        _settings(**LOCAL, transcriber_provider="anthropic", transcriber_model="m")
    )


def test_a_slot_that_reads_images_must_have_vision():
    with pytest.raises(ConfigError, match="vision is off"):
        validate_configuration(_settings(**LOCAL, extractor_caps_vision=False))
    # the text-only interpreter slot does not need it
    validate_configuration(
        _settings(
            llm_pipeline="two_stage",
            transcriber_provider="fake",
            interpreter_provider="fake",
            interpreter_caps_vision=False,
        )
    )


def test_two_stage_requires_both_slots():
    with pytest.raises(ConfigError, match="TRANSCRIBER_PROVIDER"):
        validate_configuration(_settings(llm_pipeline="two_stage", interpreter_provider="fake"))


def test_unknown_context_size_yields_a_warning():
    warnings = validate_configuration(_settings(**LOCAL))
    assert any("context size unknown" in w for w in warnings)
    assert not validate_configuration(_settings(**LOCAL, extractor_caps_context_tokens=8000))


def test_timezone_has_no_default():
    with pytest.raises(ValueError, match="TIMEZONE"):
        _ = Settings(_env_file=None).tz


def test_presets_are_all_marked_unverified_and_name_no_models():
    presets = load_presets()
    assert {"ollama_local", "hosted_free_tier", "aggregator"} <= set(presets)
    for name, preset in presets.items():
        assert preset["verify"] is True, name
        assert "model" not in preset, name
        assert preset["docs"].startswith("https://")


def test_registered_providers():
    assert {"openai_compat", "anthropic", "fake"} <= set(provider_names())


# ------------------------------------------------ acceptance: switch by configuration


async def test_switching_provider_by_configuration_alone(conn, clock):
    """Only the .env values named in docs/providers.md change; no code differs."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        message = {
            "content": None,
            "tool_calls": [{"function": {"arguments": json.dumps(PAYLOAD)}}],
        }
        return httpx.Response(200, json={"choices": [{"message": message}]})

    class Block:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class FakeMessages:
        def create(self, **kwargs):
            sent.append(kwargs)
            block = Block(type="tool_use", name="submit_extraction", input=PAYLOAD)
            return Block(content=[block], stop_reason="end_turn", usage=None)

    free = _settings(
        **LOCAL,
        llm_pipeline="two_stage",
        transcriber_provider="openai_compat",
        transcriber_base_url="http://localhost:11434/v1",
        transcriber_model="reader",
        interpreter_provider="openai_compat",
        interpreter_base_url="http://localhost:11434/v1",
        interpreter_model="thinker",
    )
    assert isinstance(
        build_extractor(free, conn, clock, extractor={}, transcriber={}, interpreter={}),
        TwoStageExtractor,
    )

    # the documented "after": exactly these four values (LLM_PIPELINE=single, EXTRACTOR_*)
    paid = free.model_copy(
        update=dict(
            llm_pipeline="single",
            extractor_provider="anthropic",
            extractor_model="a-model-from-the-provider-list",
            extractor_api_key="not-a-real-secret",
            ack_remote_llm=True,
        )
    )
    extractor = build_extractor(
        paid, conn, clock, extractor={"client": type("C", (), {"messages": FakeMessages()})()}
    )
    assert isinstance(extractor, SingleStageExtractor)
    result = await extractor.extract([IMAGE], CONTEXT)
    assert result.operations[0].op == "add_note"

    # and the same single-stage code path against the free openai_compat provider
    free_single = free.model_copy(update=dict(llm_pipeline="single"))
    extractor = build_extractor(
        free_single, conn, clock, extractor={"transport": httpx.MockTransport(handler)}
    )
    assert isinstance(extractor, SingleStageExtractor)
    result = await extractor.extract([IMAGE], CONTEXT)
    assert result.operations[0].op == "add_note"
    assert sent[-1]["model"] == "some-local-model"  # model comes only from configuration
    rows = conn.execute("SELECT provider, slot, purpose FROM llm_calls ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [
        ("anthropic", "extractor", "extract"),
        ("openai_compat", "extractor", "extract"),
    ]


async def test_two_stage_through_the_registry_with_two_fake_slots(conn, clock):
    settings = _settings(
        llm_pipeline="two_stage", transcriber_provider="fake", interpreter_provider="fake"
    )
    extractor = build_extractor(settings, conn, clock)
    result = await extractor.extract([IMAGE], CONTEXT)
    assert result.transcription == "(fake transcript)" and result.operations == []
    slots = [r["slot"] for r in conn.execute("SELECT slot FROM llm_calls ORDER BY id")]
    assert slots == ["transcriber", "interpreter"]


async def test_build_extractor_refuses_remote_without_acknowledgement(conn, clock):
    settings = _settings(extractor_provider="anthropic", extractor_model="m", extractor_api_key="k")
    with pytest.raises(ConfigError, match="ACK_REMOTE_LLM"):
        build_extractor(settings, conn, clock)

from __future__ import annotations

from datetime import time

import pytest
from pydantic import ValidationError

from taskscribe.config import Settings, load_settings


def test_defaults_are_generic(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    settings = Settings(_env_file=None)
    assert settings.timezone == ""  # no default: it must be set explicitly
    assert settings.extractor_provider == "openai_compat"
    assert settings.extractor_model is None  # model names come from configuration only
    assert settings.llm_pipeline == "single"
    assert settings.llm_profile == "small"
    assert settings.allowed_ids == ()
    assert settings.working_day_set == frozenset({0, 1, 2, 3, 4})
    assert settings.digest_time == time(8, 0)


def test_environment_overrides_defaults(monkeypatch):
    monkeypatch.setenv("TIMEZONE", "Etc/GMT-2")
    monkeypatch.setenv("ALLOWED_TELEGRAM_USER_IDS", "12, 34")
    monkeypatch.setenv("WORKING_DAYS", "1,2,3")
    monkeypatch.setenv("EXTRACTOR_API_KEY", "not-a-real-secret")
    settings = Settings(_env_file=None)
    assert settings.timezone == "Etc/GMT-2"
    assert settings.allowed_ids == (12, 34)
    assert settings.working_day_set == frozenset({1, 2, 3})
    assert settings.extractor_api_key is not None
    assert "not-a-real-secret" not in repr(settings)


def test_toml_loaded_and_environment_wins(monkeypatch, tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('digest_time = "07:30"\ntimezone = "Etc/GMT-2"\n', encoding="utf-8")
    monkeypatch.setenv("TIMEZONE", "UTC")
    settings = load_settings(config)
    assert settings.digest_time == time(7, 30)
    assert settings.timezone == "UTC"


def test_invalid_values_are_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, timezone="Not/AZone")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, weekly_report_day="someday")
    with pytest.raises(ValueError, match="duplicate"):
        _ = Settings(_env_file=None, allowed_telegram_user_ids="7,7").allowed_ids


def test_slot_fields_are_collected_per_prefix():
    settings = Settings(
        _env_file=None,
        timezone="UTC",
        extractor_provider="OpenAI_Compat ",
        extractor_base_url="http://localhost:1/v1",
        extractor_model="m",
        extractor_structured_mode="PROMPT",
        extractor_caps_context_tokens=8192,
        extractor_requests_per_minute=5,
        transcriber_provider="",
    )
    slot = settings.slot("extractor")
    assert (slot.provider, slot.structured_mode, slot.caps_context_tokens) == (
        "openai_compat",
        "prompt",
        8192,
    )
    assert slot.requests_per_minute == 5 and slot.api_key is None
    assert settings.slot("transcriber").provider is None  # blank means unset
    with pytest.raises(ValueError):
        settings.slot("nope")


def test_slot_secrets_are_not_rendered():
    settings = Settings(_env_file=None, extractor_api_key="not-a-real-secret")
    assert "not-a-real-secret" not in repr(settings)
    assert "not-a-real-secret" not in repr(settings.slot("extractor"))


def test_invalid_pipeline_profile_and_mode_are_rejected():
    for bad in (
        {"llm_pipeline": "triple"},
        {"llm_profile": "medium"},
        {"extractor_structured_mode": "magic"},
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **bad)


def test_active_slots_follow_the_pipeline_and_guard_defaults_match_the_spec():
    assert Settings(_env_file=None).active_slot_names == ("extractor",)
    assert Settings(_env_file=None, llm_pipeline="two_stage").active_slot_names == (
        "transcriber",
        "interpreter",
    )
    guard = Settings(_env_file=None).guard_config
    assert (guard.match_min, guard.duplicate_min, guard.mass_change_fraction) == (60, 85, 0.5)
    assert Settings(_env_file=None).llm_max_calls_per_day == 20
    assert Settings(_env_file=None).ack_remote_llm is False


def test_environment_slot_variables_are_read(monkeypatch):
    monkeypatch.setenv("INTERPRETER_MODEL", "text-model")
    monkeypatch.setenv("LLM_PIPELINE", "two_stage")
    settings = Settings(_env_file=None)
    assert settings.slot("interpreter").model == "text-model"
    assert settings.llm_pipeline == "two_stage"

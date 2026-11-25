from __future__ import annotations

from datetime import time

import pytest
from pydantic import ValidationError

from taskscribe.config import Settings, load_settings


def test_defaults_are_generic(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    settings = Settings(_env_file=None)
    assert settings.timezone == "UTC"
    assert settings.llm_model == "claude-sonnet-5-5"
    assert settings.allowed_ids == ()
    assert settings.working_day_set == frozenset({0, 1, 2, 3, 4})
    assert settings.digest_time == time(8, 0)


def test_environment_overrides_defaults(monkeypatch):
    monkeypatch.setenv("TIMEZONE", "Etc/GMT-2")
    monkeypatch.setenv("ALLOWED_TELEGRAM_USER_IDS", "12, 34")
    monkeypatch.setenv("WORKING_DAYS", "1,2,3")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-secret")
    settings = Settings(_env_file=None)
    assert settings.timezone == "Etc/GMT-2"
    assert settings.allowed_ids == (12, 34)
    assert settings.working_day_set == frozenset({1, 2, 3})
    assert settings.anthropic_api_key is not None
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

"""Configuration from environment variables, an optional .env and optional TOML."""

from __future__ import annotations

import tomllib
from datetime import time
from functools import cached_property
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class Settings(BaseSettings):
    """All user-specific settings. Secrets are never rendered in logs or reprs."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    database_path: Path = Path("taskscribe.sqlite3")
    timezone: str = "UTC"
    conventions_path: Path = Path("conventions.md")
    telegram_bot_token: SecretStr | None = None
    allowed_telegram_user_ids: str = ""
    anthropic_api_key: SecretStr | None = None
    llm_provider: str = "anthropic"
    llm_model: str = "claude-sonnet-5-5"
    llm_max_calls_per_day: int = 20
    context_max_tasks: int = 150
    working_days: str = "0,1,2,3,4"
    digest_time: time = time(8, 0)
    weekly_report_day: str = "monday"
    weekly_report_time: time = time(9, 0)
    proposal_ttl_hours: int = 24
    report_reschedule_threshold: int = 2
    report_narrative: bool = False
    reports_dir: Path = Path("reports")
    store_transcripts: bool = False
    keep_images: bool = False

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    @field_validator("weekly_report_day")
    @classmethod
    def _valid_weekday(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in WEEKDAYS:
            raise ValueError(f"weekly_report_day must be one of: {', '.join(WEEKDAYS)}")
        return value

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def allowed_ids(self) -> tuple[int, ...]:
        """Parse the comma-separated allowlist, rejecting non-numeric entries."""
        parts = [part.strip() for part in self.allowed_telegram_user_ids.split(",")]
        ids = tuple(int(part) for part in parts if part)
        if len(set(ids)) != len(ids):
            raise ValueError("ALLOWED_TELEGRAM_USER_IDS contains duplicate ids")
        return ids

    @property
    def working_day_set(self) -> frozenset[int]:
        """Python weekday numbers: Monday=0 ... Sunday=6."""
        return frozenset(int(part.strip()) for part in self.working_days.split(",") if part.strip())


def load_settings(config_path: Path | None = None) -> Settings:
    """Load TOML defaults (if supplied); environment variables take precedence."""
    import os

    path = config_path
    if path is None:
        env_path = os.environ.get("CONFIG_FILE")
        path = Path(env_path) if env_path else None
    if path and path.exists():
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        # Explicit init arguments outrank environment variables in
        # pydantic-settings, so only pass keys the environment did not set.
        data = {key: value for key, value in data.items() if key.upper() not in os.environ}
        return Settings(**data)
    return Settings()

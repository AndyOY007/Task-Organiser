"""Configuration from environment variables, an optional .env and optional TOML."""

from __future__ import annotations

import ipaddress
import tomllib
from datetime import time
from functools import cached_property
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from taskscribe.core.guards import GuardConfig

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SLOT_NAMES = ("extractor", "transcriber", "interpreter")
STRUCTURED_MODES = ("auto", "tool", "json_schema", "prompt")

# Defaults bundled by LLM_PROFILE. Every one remains individually overridable.
PROFILES: dict[str, dict[str, int | bool]] = {
    "small": {"context_max_tasks": 40, "image_max_edge": 1024, "prompt_fewshot": True},
    "large": {"context_max_tasks": 150, "image_max_edge": 1568, "prompt_fewshot": False},
}


class SlotConfig(BaseModel):
    """Resolved settings for one model slot (extractor, transcriber or interpreter)."""

    name: str
    provider: str | None = None
    base_url: str | None = None
    api_key: SecretStr | None = None
    model: str | None = None
    structured_mode: str = "auto"
    requests_per_minute: int | None = None
    caps_vision: bool | None = None
    caps_tool_calling: bool | None = None
    caps_json_schema: bool | None = None
    caps_max_images: int | None = None
    caps_local: bool | None = None
    caps_context_tokens: int | None = None


def is_local_url(url: str | None) -> bool:
    """True only for loopback and private-network hosts; unknown hosts are remote."""
    if not url:
        return False
    host = urlparse(url if "//" in url else f"//{url}").hostname
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


class Settings(BaseSettings):
    """All user-specific settings. Secrets are never rendered in logs or reprs."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    database_path: Path = Path("taskscribe.sqlite3")
    # No default on purpose: a wrong timezone silently shifts every date.
    timezone: str = ""
    conventions_path: Path = Path("conventions.md")
    glossary_path: Path = Path("glossary.txt")
    telegram_bot_token: SecretStr | None = None
    allowed_telegram_user_ids: str = ""

    llm_pipeline: Literal["single", "two_stage"] = "single"
    llm_profile: Literal["small", "large"] = "small"
    llm_max_calls_per_day: int = 20
    ack_remote_llm: bool = False

    extractor_provider: str | None = "openai_compat"
    extractor_base_url: str | None = None
    extractor_api_key: SecretStr | None = None
    extractor_model: str | None = None
    extractor_structured_mode: str = "auto"
    extractor_requests_per_minute: int | None = None
    extractor_caps_vision: bool | None = None
    extractor_caps_tool_calling: bool | None = None
    extractor_caps_json_schema: bool | None = None
    extractor_caps_max_images: int | None = None
    extractor_caps_local: bool | None = None
    extractor_caps_context_tokens: int | None = None

    transcriber_provider: str | None = None
    transcriber_base_url: str | None = None
    transcriber_api_key: SecretStr | None = None
    transcriber_model: str | None = None
    transcriber_structured_mode: str = "auto"
    transcriber_requests_per_minute: int | None = None
    transcriber_caps_vision: bool | None = None
    transcriber_caps_tool_calling: bool | None = None
    transcriber_caps_json_schema: bool | None = None
    transcriber_caps_max_images: int | None = None
    transcriber_caps_local: bool | None = None
    transcriber_caps_context_tokens: int | None = None

    interpreter_provider: str | None = None
    interpreter_base_url: str | None = None
    interpreter_api_key: SecretStr | None = None
    interpreter_model: str | None = None
    interpreter_structured_mode: str = "auto"
    interpreter_requests_per_minute: int | None = None
    interpreter_caps_vision: bool | None = None
    interpreter_caps_tool_calling: bool | None = None
    interpreter_caps_json_schema: bool | None = None
    interpreter_caps_max_images: int | None = None
    interpreter_caps_local: bool | None = None
    interpreter_caps_context_tokens: int | None = None

    context_max_tasks: int | None = None
    image_max_edge: int | None = None
    prompt_fewshot: bool | None = None

    guard_match_min: int = 60
    guard_duplicate_min: int = 85
    guard_mass_change_fraction: float = 0.5
    guard_future_horizon_days: int = 730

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
        if value == "":
            return value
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

    @field_validator(
        "extractor_structured_mode", "transcriber_structured_mode", "interpreter_structured_mode"
    )
    @classmethod
    def _valid_mode(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in STRUCTURED_MODES:
            raise ValueError(f"structured mode must be one of: {', '.join(STRUCTURED_MODES)}")
        return value

    @field_validator(
        "extractor_provider", "transcriber_provider", "interpreter_provider", mode="before"
    )
    @classmethod
    def _blank_provider_is_unset(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip().lower()
        return value or None

    @cached_property
    def tz(self) -> ZoneInfo:
        if not self.timezone:
            raise ValueError("TIMEZONE is not set; use an IANA name such as Europe/Berlin")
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

    def _profile_value(self, name: str) -> int | bool:
        explicit = getattr(self, name)
        return PROFILES[self.llm_profile][name] if explicit is None else explicit

    @property
    def max_context_tasks(self) -> int:
        return int(self._profile_value("context_max_tasks"))

    @property
    def max_image_edge(self) -> int:
        return int(self._profile_value("image_max_edge"))

    @property
    def fewshot_enabled(self) -> bool:
        return bool(self._profile_value("prompt_fewshot"))

    @property
    def guard_config(self) -> GuardConfig:
        return GuardConfig(
            match_min=self.guard_match_min,
            duplicate_min=self.guard_duplicate_min,
            mass_change_fraction=self.guard_mass_change_fraction,
            future_horizon_days=self.guard_future_horizon_days,
        )

    def slot(self, name: str) -> SlotConfig:
        """Collect the prefixed fields of one slot into a single object."""
        if name not in SLOT_NAMES:
            raise ValueError(f"unknown slot: {name}")
        fields = SlotConfig.model_fields.keys() - {"name", "structured_mode"}
        values = {field: getattr(self, f"{name}_{field}") for field in fields}
        return SlotConfig(
            name=name, structured_mode=getattr(self, f"{name}_structured_mode"), **values
        )

    @property
    def active_slot_names(self) -> tuple[str, ...]:
        if self.llm_pipeline == "two_stage":
            return ("transcriber", "interpreter")
        return ("extractor",)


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

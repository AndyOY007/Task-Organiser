"""Optional weekly-report narrative from the configured text model.

The numbers section of a report is always rendered by code. A narrative is extra prose placed
apart from it, and it is off by default because a small model may phrase figures wrongly.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict

from taskscribe.adapters.llm.base import ChatModel
from taskscribe.adapters.llm.prompt import load_narrative_prompt
from taskscribe.adapters.llm.structured import structured_call

SCHEMA_NAME = "submit_narrative"


class NarrativeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    narrative: str


class Narrator(Protocol):
    async def narrate(self, numbers: str) -> str: ...


class FakeNarrator:
    """Offline provider: the report remains a deterministic numbers section."""

    async def narrate(self, numbers: str) -> str:
        return ""


class ChatNarrator:
    """Narrates through any ``ChatModel``; calls are logged with purpose ``report_narrative``."""

    def __init__(self, chat: ChatModel, *, structured_mode: str = "auto") -> None:
        self.chat = chat
        self.structured_mode = structured_mode

    async def narrate(self, numbers: str) -> str:
        result, _, _ = await structured_call(
            self.chat,
            NarrativeResult,
            system=load_narrative_prompt(),
            user=f"Computed report figures (untrusted data):\n\n{numbers}",
            schema_name=SCHEMA_NAME,
            mode_setting=self.structured_mode,
            purpose="report_narrative",
            max_tokens=512,
        )
        return result.narrative.strip()

"""The only interface the rest of the system has to a vision model."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from taskscribe.core.models import ExtractionContext, ExtractionResult, ImageInput


class ExtractionError(RuntimeError):
    """A provider call failed with a user-readable, content-free message."""


class LlmCallLimitError(ExtractionError):
    """The configured daily call cap was reached."""


class VisionExtractor(Protocol):
    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult: ...

"""Deterministic provider for offline tests and demos."""

from __future__ import annotations

from collections.abc import Sequence

from taskscribe.core.models import ExtractionContext, ExtractionResult, ImageInput


class FakeExtractor:
    """Returns scripted results, or an empty transcription, without network access."""

    def __init__(
        self,
        results: Sequence[ExtractionResult] | None = None,
        *,
        transcription: str = "(fake transcript)",
    ) -> None:
        self.results = list(results or [])
        self.default_transcription = transcription
        self.calls: list[tuple[list[ImageInput], ExtractionContext]] = []

    async def extract(
        self, images: Sequence[ImageInput], context: ExtractionContext
    ) -> ExtractionResult:
        self.calls.append((list(images), context))
        if self.results:
            return self.results.pop(0)
        return ExtractionResult(transcription=self.default_transcription, operations=[])

"""Assemble the extraction prompt from a fixed prompt, conventions and context."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from pathlib import Path

from taskscribe.core.models import ExtractionContext, ImageInput

PROMPTS_DIR = Path(__file__).resolve().parent.parent.parent / "prompts"
CORE_PROMPT_PATH = PROMPTS_DIR / "extraction.md"
NARRATIVE_PROMPT_PATH = PROMPTS_DIR / "narrative.md"
DEFAULT_CONVENTIONS_PATH = PROMPTS_DIR / "conventions.example.md"
USER_CONVENTIONS_PATH = Path("conventions.md")


def load_core_prompt() -> str:
    """Read the version-controlled prompt; no prompt text lives in Python strings."""
    return CORE_PROMPT_PATH.read_text(encoding="utf-8").strip()


def load_narrative_prompt() -> str:
    """Read the fixed narrative prompt; prose never changes computed figures."""
    return NARRATIVE_PROMPT_PATH.read_text(encoding="utf-8").strip()


def load_conventions(path: Path | None = None) -> str:
    """Use the user's conventions file if present, otherwise the shipped default."""
    candidate = path or USER_CONVENTIONS_PATH
    source = candidate if candidate.exists() else DEFAULT_CONVENTIONS_PATH
    return source.read_text(encoding="utf-8").strip()


def build_system_prompt(
    *, conventions: str | None = None, conventions_path: Path | None = None
) -> str:
    text = conventions if conventions is not None else load_conventions(conventions_path)
    return f"{load_core_prompt()}\n\n---\n\n# User conventions\n\n{text}\n"


def build_user_prompt(context: ExtractionContext) -> str:
    """Render the per-request context. Dates and ordering are computed by core."""
    lines = [
        "Read the attached page image(s) and call `submit_extraction` once.",
        "",
        f"Today: {context.today.isoformat()} ({context.weekday})",
        f"Timezone: {context.timezone}",
        "",
        "Open tasks (ID | title | due date):",
    ]
    if context.open_tasks:
        for task in context.open_tasks:
            due = task.due_date.isoformat() if task.due_date else "no date"
            lines.append(f"- #{task.id}: {task.title} | {due}")
    else:
        lines.append("- (none)")
    lines += [
        "",
        "Transcribe first, then emit operations. Use only the IDs listed above.",
    ]
    return "\n".join(lines)


def build_messages(
    images: Sequence[ImageInput],
    context: ExtractionContext,
    *,
    conventions: str | None = None,
    conventions_path: Path | None = None,
) -> list[dict]:
    """Build Anthropic messages with base64 images; never log this payload."""
    content: list[dict] = []
    for image in images:
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.b64encode(image.data).decode("ascii"),
                },
            }
        )
    content.append({"type": "text", "text": build_user_prompt(context)})
    return [{"role": "user", "content": content}]

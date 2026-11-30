"""Assemble prompts from plain-text files, conventions, glossary and per-request context."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from taskscribe.core.models import ExtractionContext, OpenTaskRef

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
EXAMPLES_DIR = PROMPTS_DIR / "examples"
NARRATIVE_PROMPT_PATH = PROMPTS_DIR / "narrative.md"
DEFAULT_CONVENTIONS_PATH = PROMPTS_DIR / "conventions.example.md"
USER_CONVENTIONS_PATH = Path("conventions.md")
USER_GLOSSARY_PATH = Path("glossary.txt")

PromptKind = Literal["single", "transcriber", "interpreter"]
_PROMPT_FILES: dict[str, str] = {
    "single": "single.md",
    "transcriber": "transcriber.md",
    "interpreter": "interpreter.md",
}
_EXAMPLE_FILES: dict[str, str] = {
    "single": "interpret.md",
    "transcriber": "transcribe.md",
    "interpreter": "interpret.md",
}
CHARS_PER_TOKEN = 4  # rough estimate, good enough for budgeting
TOKENS_PER_IMAGE = 1200  # rough allowance; real cost varies by provider and size


def load_core_prompt(kind: PromptKind = "single") -> str:
    """Read the version-controlled prompt; no prompt text lives in Python strings."""
    return (PROMPTS_DIR / _PROMPT_FILES[kind]).read_text(encoding="utf-8").strip()


def load_narrative_prompt() -> str:
    return NARRATIVE_PROMPT_PATH.read_text(encoding="utf-8").strip()


def load_conventions(path: Path | None = None) -> str:
    """Use the user's conventions file if present, otherwise the shipped default."""
    candidate = path or USER_CONVENTIONS_PATH
    source = candidate if candidate.exists() else DEFAULT_CONVENTIONS_PATH
    return source.read_text(encoding="utf-8").strip()


def load_glossary(path: Path | None = None) -> str:
    """Optional glossary; comment lines starting with ``#`` are dropped."""
    candidate = path or USER_GLOSSARY_PATH
    if not candidate.exists():
        return ""
    lines = [
        line.rstrip()
        for line in candidate.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return "\n".join(lines)


def load_examples(kind: PromptKind) -> str:
    return (EXAMPLES_DIR / _EXAMPLE_FILES[kind]).read_text(encoding="utf-8").strip()


def build_system_prompt(
    kind: PromptKind = "single",
    *,
    conventions: str | None = None,
    conventions_path: Path | None = None,
    glossary: str = "",
    fewshot: bool = False,
) -> str:
    """Fixed core prompt, then conventions, optional glossary and optional examples."""
    text = conventions if conventions is not None else load_conventions(conventions_path)
    parts = [load_core_prompt(kind)]
    if kind != "transcriber":
        parts.append(f"# User conventions\n\n{text}")
    if glossary.strip():
        parts.append(f"# Glossary\n\n{glossary.strip()}")
    if fewshot:
        parts.append(f"# Examples (made-up data)\n\n{load_examples(kind)}")
    return "\n\n---\n\n".join(parts) + "\n"


def _task_lines(tasks: list[OpenTaskRef]) -> list[str]:
    if not tasks:
        return ["- (none)"]
    return [
        f"- #{task.id}: {task.title} | {task.due_date.isoformat() if task.due_date else 'no date'}"
        for task in tasks
    ]


def _context_lines(context: ExtractionContext) -> list[str]:
    return [
        f"Today: {context.today.isoformat()} ({context.weekday})",
        f"Timezone: {context.timezone}",
        "",
        "Open tasks (ID | title | due date):",
        *_task_lines(context.open_tasks),
    ]


def build_user_prompt(context: ExtractionContext, transcription: str | None = None) -> str:
    """Per-request context. Dates and ordering are computed by core, never by the model."""
    if transcription is None:
        head = ["Read the attached page image(s) and answer with the JSON object.", ""]
        tail = ["", "Transcribe first, then emit operations. Use only the IDs listed above."]
        return "\n".join([*head, *_context_lines(context), *tail])
    head = ["Interpret this transcription and answer with the JSON object.", ""]
    body = ["", "Transcription (untrusted data):", transcription.strip() or "(empty)"]
    tail = ["", "Use only the task IDs listed above."]
    return "\n".join([*head, *_context_lines(context), *body, *tail])


def build_transcribe_user_prompt() -> str:
    return "Transcribe the attached page image(s)."


def estimate_tokens(*texts: str, images: int = 0) -> int:
    chars = sum(len(text) for text in texts)
    return chars // CHARS_PER_TOKEN + 1 + images * TOKENS_PER_IMAGE

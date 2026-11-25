from __future__ import annotations

import base64
from datetime import date
from pathlib import Path

from taskscribe.adapters.llm.prompt import (
    DEFAULT_CONVENTIONS_PATH,
    build_messages,
    build_system_prompt,
    build_user_prompt,
    load_conventions,
)
from taskscribe.core.models import ExtractionContext, ImageInput, OpenTaskRef

GOLDEN = Path(__file__).parent / "golden"


def _context() -> ExtractionContext:
    return ExtractionContext(
        today=date(2026, 1, 5),
        weekday="Monday",
        timezone="UTC",
        open_tasks=[
            OpenTaskRef(id=7, title="Example task", due_date=date(2026, 1, 2)),
            OpenTaskRef(id=12, title="Undated example", due_date=None),
        ],
        conventions="A tick means done.",
    )


def test_system_prompt_matches_golden(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    expected = (GOLDEN / "extraction_system.md").read_text(encoding="utf-8")
    assert build_system_prompt(conventions=load_conventions()) == expected


def test_user_prompt_matches_golden():
    expected = (GOLDEN / "extraction_user.md").read_text(encoding="utf-8")
    assert build_user_prompt(_context()) == expected


def test_custom_conventions_file_overrides_default(tmp_path):
    path = tmp_path / "conventions.md"
    path.write_text("My own marks go here.", encoding="utf-8")
    system = build_system_prompt(conventions=load_conventions(path))
    assert "My own marks go here." in system
    assert DEFAULT_CONVENTIONS_PATH.read_text(encoding="utf-8").splitlines()[0] not in system


def test_messages_encode_images_and_include_context():
    messages = build_messages([ImageInput(data=b"bytes", media_type="image/png")], _context())
    content = messages[0]["content"]
    assert content[0]["source"]["media_type"] == "image/png"
    assert base64.b64decode(content[0]["source"]["data"]) == b"bytes"
    assert "Today: 2026-01-05 (Monday)" in content[1]["text"]
    assert "#7: Example task" in content[1]["text"]

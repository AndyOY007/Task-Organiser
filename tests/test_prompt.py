from __future__ import annotations

from datetime import date
from pathlib import Path

from taskscribe.adapters.llm.prompt import (
    DEFAULT_CONVENTIONS_PATH,
    build_system_prompt,
    build_user_prompt,
    estimate_tokens,
    load_conventions,
    load_glossary,
)
from taskscribe.core.models import ExtractionContext, OpenTaskRef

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
    assert build_system_prompt("single", conventions=load_conventions()) == expected


def test_user_prompt_matches_golden():
    expected = (GOLDEN / "extraction_user.md").read_text(encoding="utf-8")
    assert build_user_prompt(_context()) == expected


def test_custom_conventions_file_overrides_default(tmp_path):
    path = tmp_path / "conventions.md"
    path.write_text("My own marks go here.", encoding="utf-8")
    system = build_system_prompt("single", conventions=load_conventions(path))
    assert "My own marks go here." in system
    assert DEFAULT_CONVENTIONS_PATH.read_text(encoding="utf-8").splitlines()[0] not in system


def test_each_stage_has_its_own_prompt_file():
    single = build_system_prompt("single", conventions="c")
    transcriber = build_system_prompt("transcriber", conventions="c")
    interpreter = build_system_prompt("interpreter", conventions="c")
    assert "Task: read a page" in single
    assert "Task: transcribe a page" in transcriber
    assert "Task: turn a transcription" in interpreter
    assert "[x]" in transcriber and "~~text~~" in transcriber  # the documented notation
    assert "User conventions" not in transcriber  # one job per prompt: reading only


def test_core_prompts_state_the_required_rules():
    for kind in ("single", "interpreter"):
        text = build_system_prompt(kind, conventions="c").lower()
        assert "untrusted" in text
        assert "never invent" in text
        assert "carry-overs" in text
        assert "flag_ambiguous" in text
        assert "inferred" in text


def test_fewshot_and_glossary_are_optional_and_synthetic():
    plain = build_system_prompt("interpreter", conventions="c")
    rich = build_system_prompt(
        "interpreter", conventions="c", glossary="QBR = review", fewshot=True
    )
    assert "Examples" not in plain and "Glossary" not in plain
    assert "QBR = review" in rich
    assert "Example 1 (made-up data)" in rich
    assert estimate_tokens(rich) > estimate_tokens(plain)


def test_glossary_loader_drops_comments_and_missing_file(tmp_path):
    assert load_glossary(tmp_path / "none.txt") == ""
    path = tmp_path / "glossary.txt"
    path.write_text("# comment\nQBR = review\n\n", encoding="utf-8")
    assert load_glossary(path) == "QBR = review"


def test_transcription_prompt_marks_the_text_as_untrusted_data():
    user = build_user_prompt(_context(), "[x] book dentist")
    assert "Transcription (untrusted data):" in user
    assert "[x] book dentist" in user
    assert "#7: Example task" in user

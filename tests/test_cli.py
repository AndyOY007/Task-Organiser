from __future__ import annotations

from pathlib import Path

from PIL import Image

from taskscribe import cli
from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.core.db import connect, migrate
from taskscribe.core.models import CreateTask, ExtractionResult


def _image(tmp_path: Path) -> Path:
    path = tmp_path / "note.png"
    Image.new("RGB", (32, 32), "white").save(path)
    return path


def _configure(tmp_path: Path, monkeypatch) -> Path:
    database = tmp_path / "cli.sqlite3"
    monkeypatch.setenv("DATABASE_PATH", str(database))
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("CONFIG_FILE", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("CONVENTIONS_PATH", str(tmp_path / "missing.md"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return database


def _scripted_extractor():
    return FakeExtractor(
        [
            ExtractionResult(
                transcription="Review draft",
                operations=[CreateTask(title="Review draft", source_text="Review draft")],
            )
        ]
    )


def test_ingest_dry_run_prints_operations_without_storing_them(tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_make_extractor", lambda *_: _scripted_extractor())
    code = cli.main(["ingest", str(_image(tmp_path)), "--dry-run"])
    assert code == 0
    out = capsys.readouterr().out
    assert "create_task: Review draft" in out
    assert "Pending proposal" not in out
    conn = connect(database)
    try:
        assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    finally:
        conn.close()


def test_ingest_stores_pending_proposal_and_transcript_when_enabled(tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    monkeypatch.setenv("STORE_TRANSCRIPTS", "true")
    monkeypatch.setattr(cli, "_make_extractor", lambda *_: _scripted_extractor())
    code = cli.main(["ingest", str(_image(tmp_path))])
    assert code == 0
    assert "Pending proposal #1" in capsys.readouterr().out
    conn = connect(database)
    try:
        assert conn.execute("SELECT status FROM proposals").fetchone()[0] == "pending"
        assert conn.execute("SELECT body FROM notes").fetchone()[0] == "Review draft"
    finally:
        conn.close()


def test_migrate_command(tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    assert cli.main(["migrate"]) == 0
    assert "version: 1" in capsys.readouterr().out
    conn = connect(database)
    try:
        assert migrate(conn) == 1
    finally:
        conn.close()


def test_missing_api_key_is_a_readable_error(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    assert cli.main(["ingest", str(_image(tmp_path)), "--dry-run"]) == 1
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_run_starts_the_bot(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch)
    from taskscribe.adapters.telegram import bot

    started: list[object] = []
    monkeypatch.setattr(bot, "run_bot", started.append)
    assert cli.main(["run"]) == 0
    assert len(started) == 1

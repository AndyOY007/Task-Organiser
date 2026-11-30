from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from PIL import Image

from taskscribe import cli
from taskscribe.adapters.llm.fake import FakeExtractor
from taskscribe.core.db import connect, migrate, transaction
from taskscribe.core.models import CreateTask, ExtractionResult
from taskscribe.core.repo import create_task


def _image(tmp_path: Path) -> Path:
    path = tmp_path / "note.png"
    Image.new("RGB", (32, 32), "white").save(path)
    return path


def _configure(tmp_path: Path, monkeypatch) -> Path:
    database = tmp_path / "cli.sqlite3"
    monkeypatch.setenv("DATABASE_PATH", str(database))
    monkeypatch.setenv("TIMEZONE", "UTC")
    monkeypatch.setenv("EXTRACTOR_PROVIDER", "fake")
    monkeypatch.setenv("CONFIG_FILE", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("CONVENTIONS_PATH", str(tmp_path / "missing.md"))
    monkeypatch.delenv("ACK_REMOTE_LLM", raising=False)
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


def _add_task(database: Path, title: str, due: date | None = None) -> None:
    conn = connect(database)
    try:
        migrate(conn)
        with transaction(conn):
            create_task(
                conn,
                title=title,
                now=datetime.now(UTC).isoformat(),
                due_date=due,
            )
    finally:
        conn.close()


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
    assert "version: 2" in capsys.readouterr().out
    conn = connect(database)
    try:
        assert migrate(conn) == 2
    finally:
        conn.close()


def test_missing_api_key_is_a_readable_error(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch)
    monkeypatch.setenv("EXTRACTOR_PROVIDER", "anthropic")
    monkeypatch.setenv("EXTRACTOR_MODEL", "some-model")
    monkeypatch.setenv("ACK_REMOTE_LLM", "true")
    monkeypatch.delenv("EXTRACTOR_API_KEY", raising=False)
    assert cli.main(["ingest", str(_image(tmp_path)), "--dry-run"]) == 1
    assert "EXTRACTOR_API_KEY" in capsys.readouterr().err


def test_remote_provider_without_acknowledgement_is_refused(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch)
    monkeypatch.setenv("EXTRACTOR_PROVIDER", "anthropic")
    monkeypatch.setenv("EXTRACTOR_MODEL", "some-model")
    monkeypatch.setenv("EXTRACTOR_API_KEY", "not-a-real-secret")
    assert cli.main(["ingest", str(_image(tmp_path)), "--dry-run"]) == 1
    assert "ACK_REMOTE_LLM" in capsys.readouterr().err


def test_run_starts_the_bot(tmp_path, monkeypatch):
    _configure(tmp_path, monkeypatch)
    from taskscribe.adapters.telegram import bot

    started: list[object] = []
    monkeypatch.setattr(bot, "run_bot", started.append)
    assert cli.main(["run"]) == 0
    assert len(started) == 1


def test_init_writes_env_and_initialises_database(tmp_path, monkeypatch, capsys):
    for key in (
        "DATABASE_PATH",
        "TIMEZONE",
        "ALLOWED_TELEGRAM_USER_IDS",
        "EXTRACTOR_PROVIDER",
        "TELEGRAM_BOT_TOKEN",
        "LLM_PROFILE",
    ):
        monkeypatch.delenv(key, raising=False)
    env_path = tmp_path / "configured.env"
    database = tmp_path / "init.sqlite3"
    answers = iter(["UTC", str(database), "123", "5", "small"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "getpass", lambda _: "")

    assert cli.main(["init", "--env-file", str(env_path)]) == 0
    assert "Wrote" in capsys.readouterr().out
    content = env_path.read_text(encoding="utf-8")
    assert 'TIMEZONE="UTC"' in content
    assert 'ALLOWED_TELEGRAM_USER_IDS="123"' in content
    assert 'EXTRACTOR_PROVIDER="fake"' in content
    assert "API_KEY" not in content
    assert env_path.stat().st_mode & 0o777 == 0o600
    conn = connect(database)
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 2
    finally:
        conn.close()


def test_init_rejects_an_unknown_timezone(tmp_path, monkeypatch, capsys):
    for key in ("TIMEZONE", "ALLOWED_TELEGRAM_USER_IDS", "EXTRACTOR_PROVIDER"):
        monkeypatch.delenv(key, raising=False)
    answers = iter(["Not/AZone"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert cli.main(["init", "--env-file", str(tmp_path / "bad.env")]) == 1
    assert "unknown timezone" in capsys.readouterr().err


def test_digest_command_prints_today(conn, tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    _add_task(database, "Due now", date.today())
    assert cli.main(["digest", "--now"]) == 0
    assert "Due now" in capsys.readouterr().out


def test_report_command_saves_a_file(tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    reports_dir = tmp_path / "reports"
    monkeypatch.setenv("REPORTS_DIR", str(reports_dir))
    _add_task(database, "Open item")
    assert cli.main(["report", "--week"]) == 0
    out = capsys.readouterr().out
    assert "Weekly report" in out
    assert "Saved:" in out
    files = list(reports_dir.glob("weekly-*.md"))
    assert len(files) == 1
    assert "Open item" in files[0].read_text(encoding="utf-8")


def test_tasks_and_export_commands(tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    _add_task(database, "Listed task")
    assert cli.main(["tasks"]) == 0
    assert "#1 Listed task" in capsys.readouterr().out

    output = tmp_path / "export.json"
    capsys.readouterr()
    assert cli.main(["export", "--output", str(output)]) == 0
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["tasks"][0]["title"] == "Listed task"
    assert isinstance(data["task_events"], list)


def test_ingest_prints_guard_results_and_mass_change_and_notes(tmp_path, monkeypatch, capsys):
    from taskscribe.core.models import CompleteTask

    database = _configure(tmp_path, monkeypatch)
    _add_task(database, "Call the dentist")
    extractor = FakeExtractor(
        [
            ExtractionResult(
                transcription="x water plants",
                operations=[CompleteTask(task_id=1, evidence="x", source_text="x water plants")],
                warnings=["3 open task(s) were left out of the model's context"],
            )
        ]
    )
    monkeypatch.setattr(cli, "_make_extractor", lambda *_: extractor)
    assert cli.main(["ingest", str(_image(tmp_path)), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "flag_ambiguous: page text does not resemble task #1" in out
    assert "Guards fired:\n  - page text does not resemble task #1" in out
    assert "Note: 3 open task(s) were left out" in out


def test_ingest_reports_nothing_found(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_make_extractor", lambda *_: FakeExtractor())
    assert cli.main(["ingest", str(_image(tmp_path)), "--dry-run"]) == 0
    assert "Nothing found" in capsys.readouterr().out


def test_provider_check_runs_against_the_fake_provider(tmp_path, monkeypatch, capsys):
    database = _configure(tmp_path, monkeypatch)
    assert cli.main(["provider-check"]) == 0
    out = capsys.readouterr().out
    assert "provider-check: slot=extractor provider=fake" in out
    assert "connectivity and authentication: ok" in out and "Suggested settings" in out
    conn = connect(database)
    try:
        purposes = {r[0] for r in conn.execute("SELECT purpose FROM llm_calls")}
        assert purposes == {"provider_check"}
    finally:
        conn.close()


def test_provider_check_refuses_a_remote_slot_without_acknowledgement(
    tmp_path, monkeypatch, capsys
):
    _configure(tmp_path, monkeypatch)
    monkeypatch.setenv("EXTRACTOR_PROVIDER", "anthropic")
    monkeypatch.setenv("EXTRACTOR_MODEL", "m")
    monkeypatch.setenv("EXTRACTOR_API_KEY", "k")
    assert cli.main(["provider-check"]) == 1
    assert "ACK_REMOTE_LLM" in capsys.readouterr().err

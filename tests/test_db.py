from __future__ import annotations

import sqlite3

import pytest

from taskscribe.core.db import connect, current_version, migrate, transaction


def test_migrations_are_idempotent(tmp_path):
    path = tmp_path / "test.sqlite3"
    conn = connect(path)
    try:
        assert current_version(conn) == 0
        assert migrate(conn) == 1
        assert migrate(conn) == 1
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {
            "schema_version",
            "tasks",
            "task_events",
            "notes",
            "uploads",
            "proposals",
            "llm_calls",
            "scheduled_runs",
        } <= tables
        assert conn.execute("SELECT version FROM schema_version").fetchall()[0][0] == 1
    finally:
        conn.close()


def test_connection_pragmas(tmp_path):
    conn = connect(tmp_path / "pragmas.sqlite3")
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


def test_transaction_rolls_back_on_error(tmp_path):
    conn = connect(tmp_path / "tx.sqlite3")
    migrate(conn)
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute(
                "INSERT INTO tasks(title, created_at) VALUES (?, ?)",
                ("x", "2026-01-01T00:00:00+00:00"),
            )
            raise RuntimeError("boom")
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    with transaction(conn):
        conn.execute(
            "INSERT INTO tasks(title, created_at) VALUES (?, ?)", ("y", "2026-01-01T00:00:00+00:00")
        )
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    conn.close()


def test_nested_transactions_use_savepoints(tmp_path):
    conn = connect(tmp_path / "nested.sqlite3")
    migrate(conn)
    with transaction(conn):
        conn.execute("INSERT INTO tasks(title, created_at) VALUES (?, ?)", ("original", "now"))
        with pytest.raises(RuntimeError):
            with transaction(conn):
                conn.execute("UPDATE tasks SET title = ? WHERE id = 1", ("discarded",))
                raise RuntimeError("boom")
        assert conn.execute("SELECT title FROM tasks WHERE id = 1").fetchone()[0] == "original"
        with transaction(conn):
            conn.execute("UPDATE tasks SET title = ? WHERE id = 1", ("kept",))
    assert conn.execute("SELECT title FROM tasks WHERE id = 1").fetchone()[0] == "kept"
    conn.close()


def test_foreign_keys_are_enforced(tmp_path):
    conn = connect(tmp_path / "fk.sqlite3")
    migrate(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO task_events(task_id, event_type, source, occurred_at) VALUES (?, ?, ?, ?)",
            (999, "created", "system", "2026-01-01T00:00:00+00:00"),
        )
    conn.close()

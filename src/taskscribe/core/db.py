"""SQLite connections, transactions and numbered migrations."""

from __future__ import annotations

import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_RE = re.compile(r"^(\d+)_.*\.sql$")
_TX_DEPTH: dict[sqlite3.Connection, int] = {}


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection with foreign keys and WAL enabled."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Wrap writes in one transaction; nested calls use rollback-safe savepoints."""
    depth = _TX_DEPTH.get(conn, 0)
    if depth == 0:
        conn.execute("BEGIN IMMEDIATE")
        _TX_DEPTH[conn] = 1
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            _TX_DEPTH.pop(conn, None)
        return

    name = f"taskscribe_sp_{depth}_{uuid.uuid4().hex}"
    conn.execute(f"SAVEPOINT {name}")
    _TX_DEPTH[conn] = depth + 1
    try:
        yield conn
    except BaseException:
        conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
        conn.execute(f"RELEASE SAVEPOINT {name}")
        raise
    else:
        conn.execute(f"RELEASE SAVEPOINT {name}")
    finally:
        _TX_DEPTH[conn] = depth


def current_version(conn: sqlite3.Connection) -> int:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if not exists:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return int(row[0] or 0)


def migration_files(directory: Path = MIGRATIONS_DIR) -> list[tuple[int, Path]]:
    files: list[tuple[int, Path]] = []
    for path in directory.glob("*.sql"):
        match = _MIGRATION_RE.match(path.name)
        if match:
            files.append((int(match.group(1)), path))
    return sorted(files)


def migrate(conn: sqlite3.Connection, directory: Path = MIGRATIONS_DIR) -> int:
    """Apply every unapplied migration in order and return the final version."""
    version = current_version(conn)
    for number, path in migration_files(directory):
        if number <= version:
            continue
        sql = path.read_text(encoding="utf-8")
        with transaction(conn):
            # executescript() commits any open transaction, so execute statement
            # by statement to keep the migration and its version row atomic.
            for statement in _statements(sql):
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version(version) VALUES (?)", (number,))
        version = number
    return version


def _statements(sql: str) -> Iterator[str]:
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer.strip()
            buffer = ""
    if buffer.strip():
        raise ValueError(f"incomplete SQL statement in migration: {buffer!r}")

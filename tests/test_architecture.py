from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "src" / "taskscribe" / "core"


def test_core_does_not_import_external_sdks():
    forbidden = ("import anthropic", "from anthropic", "import telegram", "from telegram")
    for path in CORE.glob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            assert not any(stripped.startswith(prefix) for prefix in forbidden), path


def test_domain_sql_lives_in_repo_or_migration_runner():
    sources = [path for path in CORE.glob("*.py") if path.name not in {"db.py", "repo.py"}]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert "conn.execute" not in text, path

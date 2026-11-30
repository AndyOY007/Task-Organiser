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


SRC = ROOT / "src" / "taskscribe"
LLM = SRC / "adapters" / "llm"
VENDOR_IMPORTS = ("import anthropic", "from anthropic", "import httpx", "from httpx")


def _imports(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(("import ", "from "))
    ]


def test_core_does_not_import_telegram_or_llm_adapters():
    for path in CORE.glob("*.py"):
        for line in _imports(path):
            assert "adapters" not in line, (path, line)
            assert "taskscribe.config" not in line, (path, line)


def test_only_the_llm_adapters_touch_vendor_sdks_and_http_clients():
    for path in SRC.rglob("*.py"):
        if LLM in path.parents:
            continue
        for line in _imports(path):
            assert not line.startswith(VENDOR_IMPORTS), (path, line)


def test_nothing_outside_the_llm_adapters_imports_a_concrete_provider():
    concrete = ("openai_compat", "adapters.llm.anthropic", "adapters.llm.fake")
    for path in SRC.rglob("*.py"):
        if LLM in path.parents or path.name == "cli.py":
            continue
        for line in _imports(path):
            assert not any(name in line for name in concrete), (path, line)


def test_the_telegram_adapter_and_core_never_branch_on_a_provider_name():
    names = ("openai_compat", '"anthropic"', "'anthropic'")
    for path in [*CORE.glob("*.py"), *(SRC / "adapters" / "telegram").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        assert not any(name in text for name in names), path


def test_the_anthropic_sdk_is_imported_lazily():
    for line in (LLM / "anthropic.py").read_text(encoding="utf-8").splitlines():
        if "import anthropic" in line or "from anthropic" in line:
            assert line.startswith(" "), "SDK import must be inside a function"


def test_no_model_ids_are_hardcoded():
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for needle in ("claude-", "gpt-", "gemini-", "llama3", "llama-", "mistral-"):
            assert needle not in text, (path, needle)

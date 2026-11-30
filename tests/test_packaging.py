from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_FILES = (
    "LICENSE",
    "CONTRIBUTING.md",
    "SECURITY.md",
    ".dockerignore",
    ".env.example",
    "docs/DECISIONS.md",
    "docs/adding-a-provider.md",
    "docs/architecture.md",
    "docs/configuration.md",
    "docs/conventions.md",
    "docs/privacy.md",
    "docs/providers.md",
    "docs/security.md",
    "docs/semantics.md",
    "deploy/Dockerfile",
    "deploy/docker-compose.yml",
    "deploy/systemd/taskscribe.service",
    "evals/README.md",
    "evals/generate_images.py",
    "evals/cases/create-and-complete/open_tasks.json",
    "evals/cases/create-and-complete/expected_ops.json",
    "evals/cases/reschedule-and-ambiguous/open_tasks.json",
    "evals/cases/reschedule-and-ambiguous/expected_ops.json",
    ".github/ISSUE_TEMPLATE/bug_report.md",
    ".github/ISSUE_TEMPLATE/feature_request.md",
)


def test_required_packaging_and_documentation_files_exist() -> None:
    missing = [path for path in REQUIRED_FILES if not (ROOT / path).is_file()]
    assert missing == []


def test_pyproject_declares_cli_and_shipped_data() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["scripts"]["taskscribe"] == "taskscribe.cli:main"
    package_data = data["tool"]["setuptools"]["package-data"]["taskscribe"]
    assert "migrations/*.sql" in package_data
    assert "adapters/llm/prompts/*.md" in package_data
    assert "adapters/llm/prompts/examples/*.md" in package_data
    assert "adapters/llm/presets.toml" in package_data
    assert "anthropic" in data["project"]["optional-dependencies"]
    assert not any(dep.startswith("anthropic") for dep in data["project"]["dependencies"])

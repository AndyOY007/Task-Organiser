# Contributing

Thanks for helping improve the base model. Please keep changes small, offline-testable and aligned
with the architecture in [`docs/architecture.md`](docs/architecture.md).

## Development setup

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/ruff format .
.venv/bin/ruff check .
.venv/bin/pytest -q
```

All checks must pass before a pull request. The suite must remain fully offline: use mocked SDK
clients and injected clocks rather than live API keys or Telegram chats.

## Ground rules

- No secrets, credentials, personal names, employers, locations, device paths or private note data
  in the repository. Use placeholders in examples.
- Keep all SQL in `src/taskscribe/core/repo.py` and keep `core` free of Telegram and LLM imports.
- Keep every vendor-specific detail inside `src/taskscribe/adapters/llm/`; nothing outside it may know
  which provider is in use. Never hardcode a model ID or a price.
- Keep task state, history and report numbers in SQLite. The model only proposes validated
  operations and must never write state directly.
- Prompt text belongs in version-controlled files under `src/taskscribe/adapters/llm/prompts/`, not Python string literals.
- Every state change writes a task event in the same transaction, and destructive actions must be
  idempotent.
- Every bug fix gets a regression test. New configuration values need entries in
  [`.env.example`](.env.example) and [`docs/configuration.md`](docs/configuration.md).
- Do not commit `.env`, databases, generated reports, synthetic or real note images, or transcripts.

## Pull requests

1. Describe the behaviour change and why it is needed.
2. List the commands you ran and confirm they passed.
3. Note anything you could not verify without live credentials or a host machine.
4. Update the README and relevant docs when user-facing behaviour changes.

For provider changes, follow [`docs/adding-a-provider.md`](docs/adding-a-provider.md): a provider is
accepted only when it passes the shared suite in `tests/test_provider_contract.py` over a mocked
transport. For evaluation changes, add or update cases under `evals/cases/` and document
the metric in [`evals/README.md`](evals/README.md).

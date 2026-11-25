# taskscribe

A self-hosted personal task organiser driven by photos of handwritten notes. A vision model proposes
operations, you confirm a short diff, and plain code applies them to SQLite. The model never stores
task state.

> Working name. Before publishing, check name collisions: the PyPI name `taskscribe` was free and
> GitHub had repositories with similar names at the time of writing. Keep the name in
> `pyproject.toml` and this title to make renaming easy.

## Current status

Milestone 2 of 6 (core) is implemented. Working now:

- `src/` package with `pyproject.toml`, ruff, pytest and CI.
- Environment/TOML configuration loading (`taskscribe.config`).
- Injectable UTC clock (`taskscribe.core.clock`).
- SQLite connections with foreign keys + WAL, transactions and numbered migrations.
- `0001_init.sql` with the full base schema.
- Pydantic operation union and extraction context models.
- All SQL in `core/repo.py`, with task event logging in the same transaction.
- Mandatory validation: unknown/non-open IDs, past dates and near-duplicate creations become
  ambiguities. Confirmed proposals are idempotent.
- Date defaults, carry-over matching and reschedule counting; see
  [`docs/semantics.md`](docs/semantics.md).
- Digest and weekly report queries/renderers (no delivery yet).

Not implemented yet (milestones 3–6): extraction adapters and image preprocessing, Telegram,
scheduler delivery, CLI, full documentation set and eval harness.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

Tests run fully offline and need no API key.

## Privacy

Note images and open-task text are sent to the configured LLM provider. See
[`docs/privacy.md`](docs/privacy.md) (written in milestone 6) before use.

## Unverified

Nothing in this milestone needs live credentials, so all of it is covered by offline tests. The CI
workflow has not been executed on a hosted runner yet.

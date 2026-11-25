# taskscribe

A self-hosted personal task organiser driven by photos of handwritten notes. A vision model proposes
operations, you confirm a short diff, and plain code applies them to SQLite. The model never stores
task state.

> Working name. Before publishing, check name collisions: the PyPI name `taskscribe` was free and
> GitHub had repositories with similar names at the time of writing. Keep the name in
> `pyproject.toml` and this title to make renaming easy.

## Current status

Milestone 5 of 6 (scheduler and reports) is implemented. Working now:

- `src/` package with `pyproject.toml`, ruff, pytest and CI.
- Environment/TOML configuration loading (`taskscribe.config`).
- Injectable UTC clock (`taskscribe.core.clock`).
- SQLite connections with foreign keys + WAL, nested transactions and numbered migrations.
- `0001_init.sql` with the full base schema.
- Pydantic operation union and extraction context models.
- All SQL in `core/repo.py`, with task event logging in the same transaction.
- Mandatory validation: unknown/non-open IDs, past dates and near-duplicate creations become
  ambiguities. Confirmed proposals are idempotent.
- Date defaults, carry-over matching and reschedule counting; see
  [`docs/semantics.md`](docs/semantics.md).
- Digest and weekly report queries/renderers (no delivery yet).
- Image preprocessing (EXIF orientation, metadata stripping, downscaling to 1568 px, JPEG) and
  order-independent album hashing.
- Prompt assembly from a version-controlled core prompt plus editable conventions; golden-file
  tests cover both system and user prompts.
- `VisionExtractor` protocol with a deterministic fake provider and an Anthropic provider using a
  strict tool schema derived from the domain models, one validation retry, a daily call cap and
  logged attempts.
- Shared ingestion pipeline: duplicate hashes produce one proposal, failed uploads are retryable,
  and `--dry-run` stores nothing.
- Telegram bot with allowlist-first handlers, photo and album ingestion, an escaped confirmation
  diff with Confirm/Cancel buttons, idempotent callbacks, and `/help`, `/today`, `/open`, `/done`,
  `/move`, `/drop` and `/report` commands.
- APScheduler jobs for the local-time morning digest, weekly report and proposal expiry, with
  `scheduled_runs` guards and startup catch-up.
- Weekly reports saved under `REPORTS_DIR`; optional LLM narrative is appended after the
  authoritative, code-rendered numbers.
- Full CLI: `init`, `run`, `ingest`, `digest --now`, `report --week [--date]`, `tasks`, `export` and
  `migrate`.

Not implemented yet (milestone 6): full documentation set, service examples, licence, issue
templates and eval harness.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

Tests run fully offline and need no API key.

### Try extraction without credentials

```sh
export LLM_PROVIDER=fake
.venv/bin/taskscribe migrate
.venv/bin/taskscribe ingest /path/to/your/note.jpg --dry-run
```

The fake provider returns an empty operation list; tests inject scripted results. Set
`ANTHROPIC_API_KEY` and leave `LLM_PROVIDER=anthropic` to use the configured model instead. Copy
`src/taskscribe/prompts/conventions.example.md` to `conventions.md` if you want to customise the
note markers.

### Run the Telegram bot

```sh
cp .env.example .env
# Fill in TELEGRAM_BOT_TOKEN and ALLOWED_TELEGRAM_USER_IDS in .env.
.venv/bin/taskscribe run
```

The allowlist is mandatory: the process refuses to start when it is empty, and every handler
checks it before touching a message or the database. Long polling is used by default, so no public
URL or TLS certificate is needed. `taskscribe run` also starts the scheduler and performs startup
catch-up.

### Other CLI commands

```sh
.venv/bin/taskscribe init                  # interactive timezone + .env setup, then migrate
.venv/bin/taskscribe digest --now          # print today's digest without sending it
.venv/bin/taskscribe report --week         # print and save this week's report
.venv/bin/taskscribe tasks                 # list open tasks with IDs
.venv/bin/taskscribe export --output dump.json
```

Scheduled delivery is guarded by `scheduled_runs`, so restarting after the digest time sends one
digest for that date, not two. Manual CLI reads do not consume those guards.

## Privacy

Note images and open-task text are sent to the configured LLM provider. See
[`docs/privacy.md`](docs/privacy.md) (written in milestone 6) before use.

## Unverified

No live Anthropic call was made: the provider is tested with mocked SDK responses, and the strict
tool schema is checked as generated from the pydantic models. Forced tool choice is avoided because
current Sonnet 5.5 documentation does not support it; see [`docs/DECISIONS.md`](docs/DECISIONS.md).
No live Telegram conversation was performed: handlers are tested with mocked updates, bot methods
and file downloads. Scheduler jobs were exercised with an injected clock and a fake sender, not a
long-running bot process. The CI workflow has not been executed on a hosted runner yet.

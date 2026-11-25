# taskscribe

A self-hosted personal task organiser driven by photos of handwritten notes. A vision model proposes
operations, you confirm a short diff, and plain code applies them to SQLite. The model never stores
task state.

> Working name. Before publishing, check name collisions: the PyPI name `taskscribe` was free and
> GitHub had repositories with similar names at the time of writing. Keep the name in
> `pyproject.toml` and this title to make renaming easy.

## Current status

The base model is complete (milestone 6 of 6). Working now:

- `src/` package with `pyproject.toml`, ruff, pytest, CI, MIT licence and service examples.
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
- Digest and weekly report queries/renderers, plus local-time delivery with startup catch-up and
  `scheduled_runs` guards.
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
- Weekly reports saved under `REPORTS_DIR`; optional LLM narrative is appended after the
  authoritative, code-rendered numbers.
- Full CLI: `init`, `run`, `ingest`, `digest --now`, `report --week [--date]`, `tasks`, `export`,
  `migrate` and `eval`.
- Offline eval harness with two synthetic cases and documented metrics; see
  [`evals/README.md`](evals/README.md).

## Quickstart

About fifteen minutes on Python 3.11+ with a Telegram bot token from BotFather. An Anthropic API key
is needed for real extraction; use `LLM_PROVIDER=fake` to try the CLI without one.

```sh
git clone <your-fork-url> taskscribe
cd taskscribe
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'

# Interactive setup: timezone, allowlist, provider and secrets are written to .env (mode 600).
.venv/bin/taskscribe init

# Start long polling; the scheduler and startup catch-up are included.
.venv/bin/taskscribe run
```

Then send a note photo to the bot in a private chat. Review the proposed operations and press
Confirm or Cancel. Check `/today` for due and overdue tasks.

The allowlist is mandatory. The process refuses to start when it is empty, and every handler checks
it before touching a message or the database. Long polling means no public URL or TLS certificate
is needed.

### Try extraction without credentials

```sh
LLM_PROVIDER=fake .venv/bin/taskscribe migrate
LLM_PROVIDER=fake .venv/bin/taskscribe ingest /path/to/your/note.jpg --dry-run
```

The fake provider returns an empty operation list; tests inject scripted results. Copy
`src/taskscribe/prompts/conventions.example.md` to `conventions.md` if you want to customise note
markers.

### Other CLI commands

```sh
.venv/bin/taskscribe digest --now          # print today's digest without sending it
.venv/bin/taskscribe report --week         # print and save this week's report
.venv/bin/taskscribe tasks                 # list open tasks with IDs
.venv/bin/taskscribe export --output dump.json
.venv/bin/taskscribe migrate               # apply migrations after an upgrade

python evals/generate_images.py            # create gitignored synthetic note images
.venv/bin/taskscribe eval evals/cases      # per-case and aggregate scores
```

Scheduled delivery is guarded by `scheduled_runs`, so restarting after the digest time sends one
digest for that date, not two. Manual CLI reads do not consume those guards.

## Documentation

- [Configuration reference](docs/configuration.md)
- [Task semantics](docs/semantics.md)
- [Security model](docs/security.md)
- [Privacy and data retention](docs/privacy.md)
- [Note conventions](docs/conventions.md)
- [Architecture](docs/architecture.md)
- [Adding an extractor provider](docs/adding-a-provider.md)
- [Evaluation cases](evals/README.md)
- [Implementation decisions](docs/DECISIONS.md)

## Deployment

Example [systemd unit](deploy/systemd/taskscribe.service), [Dockerfile](deploy/Dockerfile) and
[Compose file](deploy/docker-compose.yml) are included. Keep `.env` outside the image and give the
container a persistent volume for the SQLite database and generated reports.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

Tests run fully offline and need no API key. See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a
pull request.

## Privacy

Note images and open-task text are sent to the configured LLM provider. Read
[`docs/privacy.md`](docs/privacy.md) before use. Model prices are not copied into this repository;
see the [current provider pricing](https://docs.claude.com/en/docs/about-claude/pricing).

## Unverified

No live Anthropic call was made: the provider is tested with mocked SDK responses, and the strict
tool schema is checked as generated from the pydantic models. Forced tool choice is avoided because
current Sonnet 5.5 documentation does not support it; see [`docs/DECISIONS.md`](docs/DECISIONS.md).
No live Telegram conversation was performed: handlers are tested with mocked updates, bot methods
and file downloads. Scheduler jobs were exercised with an injected clock and a fake sender, not a
long-running bot process. The CI workflow and the example deployment files have not been executed on
a hosted runner or a real host.

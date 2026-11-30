# taskscribe

A self-hosted personal task organiser driven by photos of handwritten notes. A vision model proposes
operations, you confirm a short diff, and plain code applies them to SQLite. The model never stores
task state.

> Working name. Before publishing, check name collisions: the PyPI name `taskscribe` was free and
> GitHub had repositories with similar names at the time of writing. Keep the name in
> `pyproject.toml` and this title to make renaming easy.

## Current status

The base model is built to the provider-agnostic spec. Working now (all tested offline):

- **Model layer** in `adapters/llm/`: a `VisionExtractor` interface over a lower-level `ChatModel`,
  with three providers: generic `openai_compat` (the default and the free-model path: local
  Ollama, hosted free tiers, aggregators), `anthropic` (the upgrade path, optional extra) and an
  offline `fake`. Structured output works in `tool`, `json_schema` and `prompt` modes with deliberate
  fallback and robust JSON recovery; calls are throttled, retried with backoff, capped per day and
  logged. One shared contract suite every provider must pass.
- **Single-stage and two-stage extraction** (`LLM_PIPELINE`): a vision transcriber plus a text-only
  interpreter, each slot configured independently (`EXTRACTOR_*`, `TRANSCRIBER_*`, `INTERPRETER_*`).
- **Correctness comes from code, not the model**: model-independent guards (unknown/closed IDs, bad
  or implausible dates, source-text agreement, duplicate creations, duplicate operations, a
  mass-change gate, title sanity) turn doubtful operations into flags you resolve in one tap.
  See [`docs/semantics.md`](docs/semantics.md).
- **Privacy is explicit and enforced**: a slot that is not local needs `ACK_REMOTE_LLM=true`, and
  `/status` shows where your data goes and how many model calls are used today.
- `provider-check` (connectivity, image input, structured modes, a context canary against silent
  truncation, latency) and `eval` (`--compare`, `--slot`) to measure a model on your own handwriting.
- Telegram bot with allowlist-first handlers, photo and album ingestion, an escaped confirmation
  diff with Confirm/Cancel and flag-resolution buttons, idempotent callbacks, and `/help`, `/today`,
  `/open`, `/done`, `/move`, `/drop`, `/report` and `/status`.
- SQLite with numbered migrations, a full event log, reschedule counting, digest and weekly report
  with catch-up and `scheduled_runs` guards, and the CLI: `init`, `run`, `ingest`, `provider-check`,
  `eval`, `digest --now`, `report --week`, `tasks`, `export`, `migrate`.

## Quickstart

About fifteen minutes on Python 3.11+ with a Telegram bot token from BotFather and a free model
provider. A free provider can be a local vision model served by Ollama (nothing leaves your machine)
or a hosted free tier with an OpenAI-compatible endpoint. Read [`docs/providers.md`](docs/providers.md)
and the provider's current terms first: free hosted tiers may use submitted content differently from
paid tiers, so use non-sensitive notes while evaluating.

```sh
git clone <your-fork-url> taskscribe
cd taskscribe
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'

# Interactive setup: timezone (no default), allowlist, provider preset and secrets go to .env
# (mode 600). It asks plainly before any data is allowed to leave this machine.
.venv/bin/taskscribe init

# Check the model before relying on it: image input, structured modes, context window.
.venv/bin/taskscribe provider-check

# Start long polling; the scheduler and startup catch-up are included.
.venv/bin/taskscribe run
```

Then send a note photo to the bot in a private chat. Review the proposed operations, tap a button
under any flagged line to resolve it, and press Confirm or Cancel. Check `/today` for due and
overdue tasks and `/status` for the model and privacy status.

The allowlist is mandatory. The process refuses to start when it is empty, and every handler checks
it before touching a message or the database. Long polling means no public URL or TLS certificate
is needed.

### Try extraction without credentials

```sh
TIMEZONE=UTC EXTRACTOR_PROVIDER=fake .venv/bin/taskscribe migrate
TIMEZONE=UTC EXTRACTOR_PROVIDER=fake .venv/bin/taskscribe ingest /path/to/your/note.jpg --dry-run
```

The fake provider returns an empty operation list ("nothing found"); tests inject scripted results.
Copy `src/taskscribe/adapters/llm/prompts/conventions.example.md` to `conventions.md` to customise
note markers.

### Upgrading to Claude

Switching from the free model to Claude is a configuration change, no code change:

```sh
pip install -e '.[anthropic]'
# in .env
EXTRACTOR_PROVIDER=anthropic
EXTRACTOR_MODEL=<model from Anthropic's current list>
EXTRACTOR_API_KEY=<key>
LLM_PIPELINE=single        # only needed if you were using two_stage
ACK_REMOTE_LLM=true        # required whenever a slot is not local
```

See [`docs/providers.md`](docs/providers.md) for the exact before and after. The Anthropic provider
is **unverified against the live API** until someone runs `taskscribe provider-check` with a real key.

### Other CLI commands

```sh
.venv/bin/taskscribe digest --now          # print today's digest without sending it
.venv/bin/taskscribe report --week         # print and save this week's report
.venv/bin/taskscribe tasks                 # list open tasks with IDs
.venv/bin/taskscribe export --output dump.json
.venv/bin/taskscribe migrate               # apply migrations after an upgrade

python evals/generate_images.py            # create gitignored synthetic note images
.venv/bin/taskscribe eval evals/cases      # per-case and aggregate scores
.venv/bin/taskscribe eval evals/cases --compare free.env paid.env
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
- [Model providers, presets and the free-to-Claude swap](docs/providers.md)
- [Adding a provider](docs/adding-a-provider.md)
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

With a local model, note images and open-task text stay on your machine or private network. With any
other provider they are sent to it. Read [`docs/privacy.md`](docs/privacy.md) before use. Prices,
limits and data-use terms are not stated in this repository because they change; read your
provider's current documentation.

## Unverified

Be aware of what has not been exercised for real:

- **No live model call of any kind was made.** The `openai_compat` provider is tested against mocked
  HTTP responses, the `anthropic` provider against mocked SDK responses. Real servers deviate in
  small ways; run `taskscribe provider-check` against yours.
- **The provider presets are unverified**: base URLs and docs links in `presets.toml` were written
  from memory of the providers' documentation and are all marked `verify = true`. No model names are
  listed on purpose. The candidate local models in `docs/providers.md` are to evaluate, not recommend.
- **How to raise a local server's context window is not verified here.** The context canary in
  `provider-check` exists to detect silent truncation; follow the server's current documentation.
- **Forced tool choice** is avoided with the Anthropic provider based on documentation read when it
  was written; see [`docs/DECISIONS.md`](docs/DECISIONS.md).
- No live Telegram conversation was performed: handlers are tested with mocked updates, bot methods
  and file downloads. Scheduler jobs were exercised with an injected clock and a fake sender, not a
  long-running bot process. The CI workflow and the example deployment files have not been executed
  on a hosted runner or a real host.

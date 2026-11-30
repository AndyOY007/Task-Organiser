# Architecture

## Layers

```
Telegram handlers / CLI / scheduler
        |        |         |
        +--------+---------+
                 v
       core/pipeline.py  (orchestration)
                 v
 core/models.py -> core/ops.py -> core/repo.py -> SQLite
        ^              |
        |              +-> core/events.py (post-commit sinks)
        |
 adapters/llm/*  (VisionExtractor <- Single/TwoStageExtractor <- ChatModel providers)
```

Model layer, inside `adapters/llm/` (nothing outside it knows which provider is in use):

```
VisionExtractor            what the rest of the system sees
 |- SingleStageExtractor   image + context -> operations
 '- TwoStageExtractor      transcriber (vision) -> text -> interpreter (text-only) -> operations
        |
 structured.py   modes (tool / json_schema / prompt), JSON recovery, one shared retry
 throttle.py     ManagedChat: rate limiter, retry/backoff, daily cap, llm_calls logging
        |
 ChatModel       openai_compat.py | anthropic.py | fake.py   (one file per provider)
```

`core` has no Telegram or LLM SDK imports and contains no network calls. All SQL lives in
`core/repo.py`; migrations are numbered files under `src/taskscribe/migrations/`. Adapters depend on
core and never the reverse. `config.py`, `cli.py` and `scheduler.py` sit above both layers.

## Request flow

1. A photo (or album) arrives by Telegram, or a path is passed to `taskscribe ingest`.
2. The image adapter applies EXIF orientation, strips metadata, downscales and re-encodes as JPEG,
   then hashes the normalised bytes.
3. `prepare_upload` looks up the hash. A processed hash is reported as already handled; a failed
   upload may be retried.
4. `build_pipeline_context` reads only open tasks from SQLite, caps and orders them, and adds the
   configured timezone, date, weekday and conventions text.
5. A `VisionExtractor` built by `registry.build_extractor` calls the configured provider(s) and
   returns a validated `ExtractionResult`. The model proposes operations by task ID; it never
   receives the full history and never writes to the database. The prompt is budgeted against the
   slot's known context size (oldest-due open tasks are dropped first and the user is told how many).
6. `check_operations` runs the guards in `core/guards.py` against *all* open tasks, converting
   unsafe or doubtful operations to `flag_ambiguous` with a specific reason and reporting which
   guards fired. `apply_date_defaults` computes inferred dates in code. An empty result is reported
   as "nothing found", not as success.
7. A pending proposal is stored in one transaction. Telegram renders an HTML-escaped diff with
   one-tap flag resolution, a mass-change warning when needed, and Confirm and Cancel buttons.
8. Confirm applies all operations in one transaction (after an extra tap for a mass change), writes
   a `task_events` row for every state change, marks the proposal/upload applied and dispatches
   events. A second confirm is a no-op.

Albums are buffered briefly so all pages share one hash, one extraction call and one proposal. A
page that fails preprocessing is skipped and reported while the remaining pages continue.

## Storage

The `0001_init.sql` migration creates `tasks`, `task_events`, `notes`, `uploads`, `proposals`,
`llm_calls`, `scheduled_runs` and `schema_version`; `0002` adds slot, provider, structured mode and
latency columns to `llm_calls`. Several nullable columns on `tasks` are reserved
for future features and unused in the base model. Connections enable foreign keys and WAL mode;
nested helpers use savepoints so composable functions still commit atomically.

Timestamps are UTC ISO 8601 strings. Due dates are plain ISO dates interpreted in `TIMEZONE`.
Every state change writes an event in the same transaction as the task row.

## Scheduling and reports

`APScheduler` runs in the bot process. Local-time cron jobs send the digest and weekly report;
a 15-minute interval job expires stale proposals. Each delivery claims a `scheduled_runs` row first
and releases it on any failure. On startup, `catch_up` sends the current day's digest and report if
their configured moment has passed and no row exists.

Weekly report numbers are computed by SQL in `core/reports.py` and rendered by a deterministic
template. If `REPORT_NARRATIVE=true`, the optional LLM paragraph is appended after those numbers
and labelled non-authoritative. Reports are saved to `REPORTS_DIR` and sent as a document.

## Extension points

- `EventSink` in `core/events.py`: subscribe to committed task changes without editing core logic.
- `ChatModel` in `adapters/llm/base.py`: add a provider by writing one file and registering it in
  `registry.py`; see [adding-a-provider.md](adding-a-provider.md).
- `VisionExtractor`: the only model interface the rest of the system uses.
- `Narrator` in `adapters/llm/narrative.py`: the optional report paragraph, over any `ChatModel`.
- `MessageSender` in `scheduler.py`: delivery is decoupled from the Telegram bot.
- `conventions.md`, `glossary.txt` and the prompt files under `adapters/llm/prompts/`: change note interpretation without code.

## File map

- `src/taskscribe/core/`: domain models, clock, DB runner, repository, guards, operations,
  reconciliation, reports, events and shared pipeline.
- `src/taskscribe/adapters/llm/`: protocols and errors (`base`), structured output, throttling,
  providers (`openai_compat`, `anthropic`, `fake`), extractors (`pipeline`), registry, prompts and
  `presets.toml`, image preprocessing, `provider-check` and the narrator.
- `src/taskscribe/adapters/telegram/`: handlers, auth and HTML rendering.
- `src/taskscribe/migrations/`: shipped SQL.
- `evals/`: labelled case format, synthetic image generator and harness documentation.
- `deploy/`: example systemd unit, Dockerfile and Compose file.

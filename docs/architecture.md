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
 adapters/llm/*  (VisionExtractor, image prep, prompts, narrator)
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
5. A `VisionExtractor` adapter calls the configured provider and returns a validated
   `ExtractionResult`. The model proposes operations by task ID; it never receives the full history
   and never writes to the database.
6. `validate_operations` re-checks IDs and dates against current state, converting unsupported or
   unsafe operations to `flag_ambiguous`. `apply_date_defaults` computes inferred dates in code.
7. A pending proposal is stored in one transaction. Telegram renders an HTML-escaped diff with
   Confirm and Cancel buttons.
8. Confirm applies all operations in one transaction, writes a `task_events` row for every state
   change, marks the proposal/upload applied and dispatches events. A second confirm is a no-op.

Albums are buffered briefly so all pages share one hash, one extraction call and one proposal. A
page that fails preprocessing is skipped and reported while the remaining pages continue.

## Storage

The `0001_init.sql` migration creates `tasks`, `task_events`, `notes`, `uploads`, `proposals`,
`llm_calls`, `scheduled_runs` and `schema_version`. Several nullable columns on `tasks` are reserved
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
- `VisionExtractor` in `adapters/llm/base.py`: add a provider by implementing one method.
- `Narrator` in `adapters/llm/narrative.py`: alternative narrative providers use the same pattern.
- `MessageSender` in `scheduler.py`: delivery is decoupled from the Telegram bot.
- `conventions.md` and the prompt files under `prompts/`: change note interpretation without code.

## File map

- `src/taskscribe/core/`: domain models, clock, DB runner, repository, validation, reconciliation,
  reports, events and shared pipeline.
- `src/taskscribe/adapters/llm/`: image preprocessing, prompt assembly, Anthropic and fake
  providers, narrator and the provider factory.
- `src/taskscribe/adapters/telegram/`: handlers, auth and HTML rendering.
- `src/taskscribe/migrations/`, `prompts/`: shipped SQL and prompt files.
- `evals/`: labelled case format, synthetic image generator and harness documentation.
- `deploy/`: example systemd unit, Dockerfile and Compose file.

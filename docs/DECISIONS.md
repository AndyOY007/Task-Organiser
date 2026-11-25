# Implementation decisions

Each entry records a conservative choice where the build prompt was underspecified or conflicted.

- **APScheduler 3.11, not 4.x**: 4.x only publishes alpha releases, so the current stable series is
  used with `AsyncIOScheduler` inside the bot's event loop.
- **Model default `claude-sonnet-5-5`**: current Sonnet-class model ID from the Anthropic model list
  at implementation time; configurable via `LLM_MODEL`. No prices are stored in the repo.
- **Forced tool choice is not used**: current documentation says Claude Sonnet 5.5 rejects
  `tool_choice` of `any`/`tool`. The extractor uses `auto` tool choice with `strict: true` and
  validates the response in code (one retry on schema failure), as the build prompt requires.
- **All SQL stays in `core/repo.py`**: report and digest queries are exposed there and assembled or
  rendered by `core/reports.py`, resolving the prompt's two conflicting statements.
- **Added `core/pipeline.py`**: shared ingestion orchestration so the Telegram bot and CLI call the
  same code instead of duplicating the pipeline.
- **`add_note` carries `source_text`**: the operation table omits it but the surrounding rule says
  every operation carries the transcribed line it came from.
- **Allowlists and working days are comma-separated strings in configuration**: avoids JSON quoting
  in `.env` files; parsed into typed tuples/sets in code.
- **Daily LLM call cap uses UTC calendar days**: a single unambiguous counter, since the log stores
  UTC timestamps.
- **One configured allowed user receives scheduled messages**: multi-user support is a non-goal and
  the schema intentionally has no chat-id column.
- **Name collision check**: PyPI name `taskscribe` was free; GitHub has unrelated repositories with
  similar names, so rename before publishing if a distinct identity is needed.
- **Near-duplicate creations are flagged, not silently rewritten**: a strong fuzzy match to an open
  task becomes `flag_ambiguous` with the candidate ID, so the user decides the correct operation.

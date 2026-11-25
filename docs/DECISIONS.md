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
- **Failed uploads remain retryable**: a `failed` upload row is reused on the next attempt, while a
  pending, applied or cancelled hash is still reported as already processed. This avoids a failed
  API call permanently blocking that photo.
- **The CLI's `--dry-run` applies migrations but stores no upload, proposal or transcript**: the
  schema must exist to build the open-task context, but previewed operations are never persisted.
- **`LLM_PROVIDER=fake` selects the offline provider**: it makes `ingest` usable without credentials
  and keeps the test suite fully offline.
- **The extractor protocol is declared structurally in both `core/pipeline.py` and
  `adapters/llm/base.py`**: this keeps SDK imports out of `core` while allowing adapters to implement
  the same method signature.
- **Image hashes are computed by the caller and passed to core**: preprocessing stays in the image
  adapter, and the pipeline receives the normalised bytes plus their hash.
- **Nested transactions use SQLite savepoints**: core helpers remain composable without threading an
  `in_transaction` flag through every call.
- **Telegram messages are rendered as HTML**: a small escape helper makes OCR-derived titles and
  source lines safe, and pagination splits only on line boundaries so tags are never cut in half.
- **Albums are buffered for a short fixed window**: the first message schedules a task and later
  messages append to the same buffer, so one album produces one hash, one extraction call and one
  proposal.
- **Button callbacks use opaque `kind:action:id` strings**: the callback pattern rejects unknown
  actions before a database connection is opened, and the handler re-checks task/proposal status for
  idempotency.
- **One bad album page is skipped, not fatal**: preprocessing errors are logged by exception type
  only and the remaining pages continue through the same extraction call.
- **Scheduled messages go to the first allowed Telegram ID**: multi-user delivery is a non-goal and
  the schema has no chat-id column.
- **Catch-up only handles today's configured moments**: a missed weekly report is not sent on a
  later weekday, avoiding a surprising report at the wrong time.
- **Scheduled-run claims are released on any post-claim failure**: a transient send, narrator or
  database error does not permanently suppress that date's message.
- **LLM narratives are appended after the numbers section**: the deterministic code-rendered
  figures remain untouched and are explicitly marked authoritative.
- **Manual CLI digest/report do not claim `scheduled_runs`**: inspecting data must not consume the
  guard used by scheduled delivery.
- **Evaluation images are generated locally and gitignored**: private notes must never enter version
  control, while the harness still has a deterministic smoke test.
- **Shipped evaluation dates are set in 2099**: fixed fixtures stay in the future as the wall clock
  advances, so production past-date validation does not rewrite expected operations.
- **Evaluation scores are computed after production validation and date defaults**: the harness
  measures what the application would actually apply, not raw model output.
- **Deployment examples use placeholder users and paths**: no machine-specific identity belongs in
  the repository; users adjust the unit file and Compose volume for their host.
- **`KEEP_IMAGES` is documented as a reserved setting**: the base model never persists images, so
  the option exists only for future provider implementations.
- **Licence uses a generic contributors copyright line**: the project must not encode an original
  author's personal identity.

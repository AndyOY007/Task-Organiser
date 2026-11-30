# Configuration reference

All user-specific values come from configuration. There are no personal names, timezones, device
paths or credentials in the source tree.

## Sources and precedence

1. Environment variables always win.
2. An optional TOML file named by `CONFIG_FILE` supplies defaults for variables that are not set in
   the environment (keys are the lower-case variable names).
3. Built-in defaults come from `taskscribe.config.Settings`.

A `.env` file in the working directory is loaded automatically and is gitignored. `taskscribe init`
writes the essential values to `.env` with mode `600`. Secrets are `SecretStr` and never logged.
`.env.example` lists everything with placeholders only.

## Core

| Variable | Default | Meaning |
|---|---|---|
| `TIMEZONE` | **none, required** | IANA timezone for "today", digests and reports. There is deliberately no default: a wrong one silently shifts every date. Commands fail with a readable error until it is set. Timestamps in the database are UTC. |
| `DATABASE_PATH` | `taskscribe.sqlite3` | SQLite file. Put it on persistent storage in containers. |
| `TELEGRAM_BOT_TOKEN` | unset | Bot token from BotFather. Required for `run`. |
| `ALLOWED_TELEGRAM_USER_IDS` | empty | Comma-separated numeric Telegram user IDs. Mandatory; the bot refuses to start when empty. |
| `CONVENTIONS_PATH` | `conventions.md` | User-editable marker file. Falls back to the shipped example when missing. |
| `GLOSSARY_PATH` | `glossary.txt` | Optional glossary appended to the prompt (`#` lines are ignored). Keep it short. |

## Model layer

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PIPELINE` | `single` | `single` (one slot reads image and context) or `two_stage` (vision transcriber plus text interpreter). |
| `LLM_PROFILE` | `small` | `small` for local and free models, `large` for strong hosted models. Bundles `CONTEXT_MAX_TASKS`, `IMAGE_MAX_EDGE` and `PROMPT_FEWSHOT`; each stays overridable. |
| `LLM_MAX_CALLS_PER_DAY` | `20` | Cap on model requests, all slots together, counted by UTC day. Every attempt counts. |
| `ACK_REMOTE_LLM` | `false` | Must be `true` when any active slot is not local. The process refuses to start otherwise. |
| `CONTEXT_MAX_TASKS` | profile | Open tasks shown to the model: `small` 40, `large` 150. Guards still check against all open tasks. |
| `IMAGE_MAX_EDGE` | profile | Longest image edge in pixels: `small` 1024, `large` 1568. Downscaling hurts handwriting; larger is slower and costlier. |
| `PROMPT_FEWSHOT` | profile | Include synthetic few-shot examples: on for `small`, off for `large`. Examples use context tokens. |

### Slots

Each model slot is configured independently with a prefix: `EXTRACTOR_` (single stage),
`TRANSCRIBER_` and `INTERPRETER_` (two stage). Slots can share an endpoint or use different ones.
Only the slots active for the chosen pipeline are validated.

| Variable (`<SLOT>_…`) | Default | Meaning |
|---|---|---|
| `PROVIDER` | `openai_compat` for the extractor, unset otherwise | `openai_compat`, `anthropic` or `fake`. |
| `BASE_URL` | unset | Required for `openai_compat` (for example a local server's OpenAI-compatible URL). |
| `API_KEY` | unset | Optional for local servers; required and non-empty for any non-local provider. |
| `MODEL` | unset | Always from configuration; never hardcoded. Required except for `fake`. |
| `STRUCTURED_MODE` | `auto` | `auto`, `tool`, `json_schema` or `prompt`. |
| `REQUESTS_PER_MINUTE` | unlimited | Client-side limiter so an album cannot trip the provider's limit. |
| `CAPS_VISION`, `CAPS_TOOL_CALLING`, `CAPS_JSON_SCHEMA` | provider default | Capability overrides (`true`/`false`). A slot that reads images must have vision. |
| `CAPS_MAX_IMAGES` | provider default | Pages per request. Larger albums are processed in sequential chunks and merged. |
| `CAPS_LOCAL` | derived | Whether data stays on the machine. Derived as true only for loopback and private-network hosts. |
| `CAPS_CONTEXT_TOKENS` | unknown | Context window used for budgeting. If unknown, a warning is logged once at startup. |

`provider-check` prints suggested values for the `CAPS_*` overrides and the structured mode. See
[providers.md](providers.md) for the free-to-Claude swap.

## Guards

| Variable | Default | Meaning |
|---|---|---|
| `GUARD_MATCH_MIN` | `60` | Minimum 0-100 similarity between a task title and the page line for `complete_task` and `reschedule_task`. |
| `GUARD_DUPLICATE_MIN` | `85` | Similarity at or above which a `create_task` is flagged as a duplicate of an open task. |
| `GUARD_MASS_CHANGE_FRACTION` | `0.5` | A proposal completing or moving more than this share of open tasks needs an extra confirmation. |
| `GUARD_FUTURE_HORIZON_DAYS` | `730` | Dates further ahead than this are flagged as implausible. |

## Scheduling, reports and privacy

| Variable | Default | Meaning |
|---|---|---|
| `WORKING_DAYS` | `0,1,2,3,4` | Python weekday numbers (Monday = 0) used for inferred dates. |
| `DIGEST_TIME` | `08:00` | Local time for the morning digest. |
| `WEEKLY_REPORT_DAY` | `monday` | Local weekday for the weekly report. |
| `WEEKLY_REPORT_TIME` | `09:00` | Local time for the weekly report. |
| `PROPOSAL_TTL_HOURS` | `24` | Pending proposals older than this are expired and reported. |
| `REPORT_RESCHEDULE_THRESHOLD` | `2` | Minimum reschedule count shown in the weekly report. |
| `REPORT_NARRATIVE` | `false` | Append a model paragraph, clearly separated from the code-rendered numbers. Off by default because a small model may phrase figures wrongly. |
| `REPORTS_DIR` | `reports` | Directory for generated Markdown reports; gitignored by default. |
| `STORE_TRANSCRIPTS` | `false` | Store the page transcription as a note when true. |
| `KEEP_IMAGES` | `false` | Reserved. This base model never persists image bytes. |

## Notes

- `ALLOWED_TELEGRAM_USER_IDS` is parsed as integers; duplicates and non-numeric entries are
  rejected. No content from an unlisted user is read or logged.
- All times are interpreted in `TIMEZONE`; catch-up only handles the configured moment for the
  current local day.
- Prices, rate limits and data-use terms are intentionally not stated anywhere in this repository.
  Read your provider's current documentation.

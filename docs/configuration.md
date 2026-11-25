# Configuration reference

All user-specific values come from configuration. There are no personal names, timezones, device
paths or credentials in the source tree.

## Sources and precedence

1. Environment variables always win.
2. An optional TOML file named by `CONFIG_FILE` supplies defaults for variables that are not set in
   the environment.
3. Built-in defaults come from `taskscribe.config.Settings`.

A `.env` file in the working directory is loaded automatically and is gitignored. `taskscribe init`
writes the essential values to `.env` with mode `600`; advanced values can be added by hand or in
the TOML file. Secrets are rendered as `SecretStr` and are never logged.

Example TOML:

```toml
timezone = "UTC"
llm_provider = "fake"
digest_time = "08:00"
working_days = "0,1,2,3,4"
```

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_PATH` | `taskscribe.sqlite3` | SQLite file. Put it on persistent storage in containers. |
| `TIMEZONE` | `UTC` | IANA timezone for "today", digests and reports. Timestamps in the database are UTC. |
| `TELEGRAM_BOT_TOKEN` | unset | Bot token from BotFather. Required for `run`. |
| `ALLOWED_TELEGRAM_USER_IDS` | empty | Comma-separated numeric Telegram user IDs. Mandatory; the bot refuses to start when empty. |
| `ANTHROPIC_API_KEY` | unset | Required when `LLM_PROVIDER=anthropic`. |
| `LLM_PROVIDER` | `anthropic` | `anthropic` or `fake`. The fake provider is offline and scripted in tests. |
| `LLM_MODEL` | `claude-sonnet-5-5` | Provider model ID. See the [current model list](https://platform.claude.com/docs/en/about-claude/models/overview). |
| `LLM_MAX_CALLS_PER_DAY` | `20` | Shared cap for extraction and narrative calls, counted by UTC calendar day. |
| `CONVENTIONS_PATH` | `conventions.md` | User-editable marker file. Falls back to the shipped example when missing. |
| `CONTEXT_MAX_TASKS` | `150` | Maximum open tasks sent in one extraction context. |
| `WORKING_DAYS` | `0,1,2,3,4` | Python weekday numbers (Monday = 0) used for inferred dates. |
| `DIGEST_TIME` | `08:00` | Local time for the morning digest. |
| `WEEKLY_REPORT_DAY` | `monday` | Local weekday for the weekly report. |
| `WEEKLY_REPORT_TIME` | `09:00` | Local time for the weekly report. |
| `PROPOSAL_TTL_HOURS` | `24` | Pending proposals older than this are expired and reported. |
| `REPORT_RESCHEDULE_THRESHOLD` | `2` | Minimum reschedule count shown in the weekly report. |
| `REPORT_NARRATIVE` | `false` | Append an LLM paragraph after the code-rendered report figures. |
| `REPORTS_DIR` | `reports` | Directory for generated Markdown reports; gitignored by default. |
| `STORE_TRANSCRIPTS` | `false` | Store the page transcription as a note when true. Off by default. |
| `KEEP_IMAGES` | `false` | Reserved for future providers. This base model never persists image bytes. |

## Notes

- `ALLOWED_TELEGRAM_USER_IDS` is parsed as integers; duplicates and non-numeric entries are
  rejected. No content from an unlisted user is read or logged.
- `WORKING_DAYS` is parsed as integers. At least one day is required.
- All times are interpreted in `TIMEZONE`; catch-up only handles the configured moment for the
  current local day.
- Model prices are intentionally not stored here. See the
  [provider pricing page](https://docs.claude.com/en/docs/about-claude/pricing).

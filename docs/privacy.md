# Privacy and data retention

## What leaves your machine

With the default Anthropic provider, each photo upload sends the following to the configured LLM
provider:

- the normalised JPEG bytes (EXIF and all other metadata have been stripped);
- a text context containing today's date, weekday, timezone, the user's conventions text and the
  current open tasks as `ID | title | due date`, capped by `CONTEXT_MAX_TASKS`;
- the fixed system prompt and the strict operation tool schema.

If `REPORT_NARRATIVE=true`, the weekly report's computed figures are also sent so the provider can
return an optional paragraph. The figures themselves are rendered by code and cannot be changed by
the model.

The provider's retention and training terms depend on your account and settings. Read the
[Anthropic Privacy Center](https://privacy.claude.com/) and your commercial terms before use. Model
prices are not copied into this repository; use the
[current pricing page](https://docs.claude.com/en/docs/about-claude/pricing) for cost estimates.

## What is stored locally

SQLite contains task titles, due dates, event history, upload hashes, notes, proposal operations and
LLM call metadata. Timestamps are UTC; due dates are plain ISO dates. Generated Markdown reports are
written under `REPORTS_DIR`.

Transcriptions are only stored as notes when `STORE_TRANSCRIPTS=true`. Image bytes are never stored
by this base model; `KEEP_IMAGES` is reserved for future providers and has no effect today. Reports
and databases are gitignored by default.

## Reducing exposure

- Use `LLM_PROVIDER=fake` with `taskscribe ingest --dry-run` to exercise the pipeline without any
  network call.
- Keep the allowlist to the single Telegram account that should see the task history.
- Lower `CONTEXT_MAX_TASKS` if you want less open-task text in each request.
- Do not put secrets or other people's private data in notes; they will be sent to the provider.
- Delete the SQLite file and `REPORTS_DIR` when you no longer need the history.
- A local provider can be added later by implementing the interface in
  [`adding-a-provider.md`](adding-a-provider.md); no local model is bundled in this base model.

## Provider deletion requests

Questions about data held by the provider, including deletion requests, are handled through the
provider's privacy center and support channels linked above. The application itself only stores data
in files under your control.

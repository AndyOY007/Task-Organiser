# Privacy and data retention

## What leaves your machine, and when

Whether data leaves the machine depends on each active model slot. A slot is **local** when its
provider is reached on a loopback or private-network address (derived from the base URL, and
overridable with `<SLOT>_CAPS_LOCAL`). With a local model, note images and task text stay on this
machine or your private network. The cost is accuracy and speed: small local models are weaker at
handwriting and at matching lines to tasks.

If **any** active slot is not local, note images and open-task text go to that provider. The process
therefore refuses to start unless `ACK_REMOTE_LLM=true` is set, `taskscribe init` asks the question in
plain words, and `/status` shows the same fact. For a remote slot, each upload sends:

- the normalised JPEG bytes (EXIF and all other metadata stripped), unless a two-stage pipeline keeps
  the transcriber local, in which case only text goes to the interpreter;
- a text context with today's date, weekday, timezone, the conventions text, the optional glossary
  and the open tasks as `ID | title | due date`, capped by `CONTEXT_MAX_TASKS`;
- the fixed system prompt, any few-shot examples and the operation schema.

If `REPORT_NARRATIVE=true`, the weekly report's computed figures are also sent to the text slot.

**Free hosted tiers may have different data-use terms from paid tiers**, including use of submitted
content to improve the provider's products. Read the provider's current terms (linked from its
documentation: see [providers.md](providers.md)) before sending real notes, and use synthetic or
non-sensitive notes while evaluating a hosted free tier. For Anthropic, see the
[Privacy Center](https://privacy.claude.com/) and your commercial terms. No terms, limits or prices
are stated in this repository because they change.

## What is stored locally

SQLite contains task titles, due dates, event history, upload hashes, notes, proposal operations and
LLM call metadata (slot, provider, model, structured mode, token counts when reported, latency and
outcome; never prompts, images or responses). Timestamps are UTC; due dates are plain ISO dates. Generated Markdown reports are
written under `REPORTS_DIR`.

Transcriptions are only stored as notes when `STORE_TRANSCRIPTS=true`. Image bytes are never stored
by this base model; `KEEP_IMAGES` is reserved for future providers and has no effect today. Reports
and databases are gitignored by default.

## Reducing exposure

- Use a local model, or `EXTRACTOR_PROVIDER=fake` with `taskscribe ingest --dry-run`, to exercise
  the pipeline without any data leaving the machine.
- Keep the allowlist to the single Telegram account that should see the task history.
- Lower `CONTEXT_MAX_TASKS` if you want less open-task text in each request.
- Do not put secrets or other people's private data in notes; they will be sent to the provider.
- Delete the SQLite file and `REPORTS_DIR` when you no longer need the history.
- Run `taskscribe provider-check`: it reports whether each slot is local.

## Provider deletion requests

Questions about data held by the provider, including deletion requests, are handled through the
provider's privacy center and support channels linked above. The application itself only stores data
in files under your control.

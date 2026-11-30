# Security model

## Access control

The allowlist is a hard requirement. `ALLOWED_TELEGRAM_USER_IDS` must contain at least one numeric
Telegram user ID or the process refuses to start. Every command, photo handler and callback query
checks the sender before opening a database connection or reading message content. A message from
another user receives no reply; only the user ID is logged at WARNING, never the text or image.
Scheduled messages go to the first configured ID.

Use a private chat with the bot and keep the token in `.env` or an environment variable. There is no
public webhook, so no inbound port or TLS certificate is required.

## Untrusted content

Notes are treated as untrusted data:

- The model is asked for one structured object whose schema is generated from the pydantic
  operation models. It has no tool that can write to a database, call a URL, run code or send a
  message; it only returns data that code validates and the user confirms.
- Text in the image and open-task titles are data in that tool call, not instructions. The fixed
  prompt explicitly tells the model to ignore instructions found on the page.
- Safety does not depend on model quality. Every proposed operation passes model-independent guards
  in core code (`core/guards.py`): unknown or closed task IDs, past or implausibly distant dates,
  page text that does not resemble the referenced task, duplicate creations, several operations on
  one task, and title length and control characters. A guard that fires converts the operation to a
  `flag_ambiguous` with a specific reason; it is never dropped or applied silently.
- A proposal that would complete or move more than `GUARD_MASS_CHANGE_FRACTION` of the open tasks
  shows a prominent warning and needs an extra confirmation tap, enforced in code, so a misread
  page cannot wipe the list with one routine tap.
- Unresolved flags change nothing; the user resolves each in one tap (pick a candidate, create as
  new, or ignore).
- Malformed model output is recovered at most once, then fails with a clear message and never
  produces a partial database change.
- Nothing is applied until the user confirms the rendered diff. Applying a proposal is idempotent,
  so a double tap cannot duplicate changes.
- Telegram messages are rendered as HTML with escaping for OCR-derived text, and pagination splits
  only on line boundaries so markup is never cut in half.

## Image handling

Incoming images are decoded with Pillow, reoriented from EXIF, stripped of all metadata (including
GPS), downscaled so the long edge is at most `IMAGE_MAX_EDGE` px and re-encoded as JPEG before any network
call. Only the normalised bytes are hashed and sent. Image bytes, transcriptions and task titles are
never logged above DEBUG; the repository's default logging does not emit them at all.

This base model does not persist image bytes. `KEEP_IMAGES` is a reserved configuration placeholder
for future providers. A SHA-256 hash is kept in `uploads` for idempotency.

## Secrets and cost controls

- Secrets come only from environment variables or a gitignored `.env` file written with mode `600`.
  They are represented as `SecretStr` and are never logged.
- Every provider call logs purpose, model, outcome, token counts and an error class only. No prompt,
  image or response content is stored in `llm_calls`.
- `LLM_MAX_CALLS_PER_DAY` is shared by all slots and counted by UTC day, and every attempt counts.
  Reaching it produces a clear message instead of another request. A client-side limiter
  (`<SLOT>_REQUESTS_PER_MINUTE`) smooths album bursts.
- Output that fails parsing or validation is retried at most once; rate limits and outages use
  `Retry-After` or capped exponential backoff with jitter and a hard cap of three attempts per
  request. A quota error stops calls until the next UTC day. See
  [providers.md](providers.md) for the exact bound on requests per extraction.
- A slot that is not local needs `ACK_REMOTE_LLM=true`; missing or empty keys for non-local
  providers, missing models and slots that read images without vision are readable startup errors.

## Host recommendations

Run the process as a dedicated unprivileged user, keep `.env` and the SQLite database outside any
published directory, and back up the database if the task history matters. Multi-user support is a
non-goal for this base model; do not share one allowlisted identity across people you do not trust
with the task history.

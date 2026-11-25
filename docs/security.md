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

- The model receives one strict tool with a schema generated from the pydantic operation models. It
  has no tool that can write to a database, call a URL, run code or send a message.
- Text in the image and open-task titles are data in that tool call, not instructions. The fixed
  prompt explicitly tells the model to ignore instructions found on the page.
- Every proposed operation is validated again in core code against the current database: unknown or
  non-open task IDs become `flag_ambiguous`, past dates are flagged, and near-duplicate creations
  are surfaced with a candidate ID.
- Nothing is applied until the user confirms the rendered diff. Applying a proposal is idempotent,
  so a double tap cannot duplicate changes.
- Telegram messages are rendered as HTML with escaping for OCR-derived text, and pagination splits
  only on line boundaries so markup is never cut in half.

## Image handling

Incoming images are decoded with Pillow, reoriented from EXIF, stripped of all metadata (including
GPS), downscaled so the long edge is at most 1568 px and re-encoded as JPEG before any network
call. Only the normalised bytes are hashed and sent. Image bytes, transcriptions and task titles are
never logged above DEBUG; the repository's default logging does not emit them at all.

This base model does not persist image bytes. `KEEP_IMAGES` is a reserved configuration placeholder
for future providers. A SHA-256 hash is kept in `uploads` for idempotency.

## Secrets and cost controls

- Secrets come only from environment variables or a gitignored `.env` file written with mode `600`.
  They are represented as `SecretStr` and are never logged.
- Every provider call logs purpose, model, outcome, token counts and an error class only. No prompt,
  image or response content is stored in `llm_calls`.
- `LLM_MAX_CALLS_PER_DAY` is shared by extraction and narrative calls and counted by UTC day.
  Reaching it produces a clear message instead of another API request.
- Schema validation failures are retried once; rate limits and transient network errors use capped
  backoff with a hard attempt limit. Authentication and other API errors are reported with a
  content-free message.
- Missing or invalid credentials are checked at startup where possible, so the process fails with a
  readable error rather than silently dropping work.

## Host recommendations

Run the process as a dedicated unprivileged user, keep `.env` and the SQLite database outside any
published directory, and back up the database if the task history matters. Multi-user support is a
non-goal for this base model; do not share one allowlisted identity across people you do not trust
with the task history.

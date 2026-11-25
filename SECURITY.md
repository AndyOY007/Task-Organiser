# Security policy

## Supported versions

Security fixes are applied to the latest released base model. Older tags are not maintained.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting for this repository, or contact the repository
maintainers through a private channel. Do **not** open a public issue for a suspected vulnerability.

Include:

- the affected version or commit;
- a minimal reproduction;
- the impact you believe it has;
- any error class or message needed to diagnose it.

Do **not** include API keys, bot tokens, Telegram user IDs, note images, transcriptions, task titles
or other private content. Redact logs before sending them.

## What is in scope

- Allowlist bypass or any handler that reads content before checking the sender.
- Leakage of secrets, note content or task data through logs, errors or generated files.
- Unvalidated operations that let model output change task state without confirmation.
- Duplicate application of a proposal or scheduled delivery.
- Metadata or image bytes being retained or sent contrary to
  [`docs/privacy.md`](docs/privacy.md).

## Response expectations

Reports are acknowledged privately, triaged against the scope above, and fixed with a regression
test where possible. You will be told when a fix is released. Please give maintainers a reasonable
chance to patch before public disclosure.

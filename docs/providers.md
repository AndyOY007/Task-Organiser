# Model providers

taskscribe talks to models through one small interface (`ChatModel`). Everything else (prompts,
structured-output fallback, JSON recovery, retries, throttling, validation) is written once on top
of it. Two real providers ship, plus an offline one:

| `*_PROVIDER` | Use | Status |
|---|---|---|
| `openai_compat` | Any server that implements the chat-completions API: local Ollama, hosted free tiers, aggregators. **The default and the free-model path.** | Tested against mocked HTTP only. |
| `anthropic` | Claude, through the official SDK (`pip install 'taskscribe[anthropic]'`). The upgrade path. | **Unverified against the live API** until someone runs `taskscribe provider-check` with a real key. Tested against mocked SDK responses only. |
| `fake` | Deterministic offline provider for tests and demos. No key. | Fully tested. |

No model name, price, rate limit or data-use term is stated anywhere in this repository. Model names
come from your configuration. Read each provider's current documentation for limits and terms.

## What "free" means here

Free options behave differently from a paid frontier model, so the system is built to stay correct
with a weak one (code validates every operation and you confirm every change):

- Small local vision models are typically weak at messy handwriting, at matching a line to the right
  existing task ID, and at producing structured output reliably. They can be slow on low-power
  hardware.
- Free hosted tiers have low rate and daily limits, can change quotas without notice, and may have
  different data-use terms from paid tiers, including use of submitted content to improve the
  provider's products. Read the current terms before sending real notes.

So the system throttles (`<SLOT>_REQUESTS_PER_MINUTE`), retries with backoff, counts every call
(`LLM_MAX_CALLS_PER_DAY`), degrades with a clear message and shows privacy status in `/status`.

## Setting up a free provider

Presets live in `src/taskscribe/adapters/llm/presets.toml` and are offered by `taskscribe init`.
Every preset is marked `verify = true`: check its base URL, capability overrides and terms against
the provider's current documentation before use.

| Preset | Base URL (verify) | Docs |
|---|---|---|
| `ollama_local` | `http://localhost:11434/v1` | <https://github.com/ollama/ollama/blob/main/docs/openai.md> |
| `hosted_free_tier` | `https://generativelanguage.googleapis.com/v1beta/openai/` | <https://ai.google.dev/gemini-api/docs/openai> |
| `aggregator` | `https://openrouter.ai/api/v1` | <https://openrouter.ai/docs> |

Example `.env` for a local server:

```sh
EXTRACTOR_PROVIDER=openai_compat
EXTRACTOR_BASE_URL=http://localhost:11434/v1
EXTRACTOR_MODEL=<a vision model from your server's own model list>
LLM_PROFILE=small
```

Then run `taskscribe provider-check`. It tells you whether the model accepts images, reads a test
image, which structured modes work, and whether long prompts survive (see below). It ends with
suggested `*_CAPS_*` overrides and a recommended `*_STRUCTURED_MODE`.

### Local vision models to evaluate

These are candidates to **evaluate on your own handwriting**, not recommendations. Names, sizes and
availability change; check your server's current model library, and use `taskscribe eval` to
compare.

- Qwen vision-language models
- Llama vision models
- Gemma multimodal models
- MiniCPM-V
- LLaVA family

### Two-stage mode for weak vision models

Small vision models are often better at reading than at reasoning over a task list. Set
`LLM_PIPELINE=two_stage` and configure `TRANSCRIBER_*` (a vision model, possibly local) and
`INTERPRETER_*` (a text-only model, possibly a different provider). The transcription is passed
through code only and is not stored unless `STORE_TRANSCRIPTS=true`. A local transcriber with a
hosted interpreter sends only text off the machine (the page image stays local), but task titles and
the transcription still leave it, so `ACK_REMOTE_LLM=true` is still required.

## Silent truncation with local servers

Local servers often default to a context window smaller than the prompt (conventions, few-shot
examples, open tasks and image). The model then answers from a truncated prompt **with no error**.

- Set `<SLOT>_CAPS_CONTEXT_TOKENS` to the window you actually configured. taskscribe estimates the
  prompt size before each call and drops the oldest-due open tasks first if it would not fit, and
  tells you how many were left out. If the context size is unknown, a warning is logged once at
  startup.
- `taskscribe provider-check` runs a **context canary**: a unique fact at the start of a long prompt
  sized near your configured budget, which the model must repeat. A failure means the server is
  probably truncating. (Without a configured size, the probe is ~6000 tokens; it is capped so the
  check stays cheap on a free tier.)
- How to raise the window is specific to the server and its version. For Ollama, its documentation
  describes a context-length setting (`num_ctx` / a server-level default). **This has not been
  verified here**; follow the current Ollama documentation for your version, then run
  `provider-check` again to confirm the canary passes.

## Switching from the free model to Claude

The swap is configuration only. Before (free local model, two-stage):

```sh
LLM_PIPELINE=two_stage
LLM_PROFILE=small
TRANSCRIBER_PROVIDER=openai_compat
TRANSCRIBER_BASE_URL=http://localhost:11434/v1
TRANSCRIBER_MODEL=<local vision model>
INTERPRETER_PROVIDER=openai_compat
INTERPRETER_BASE_URL=http://localhost:11434/v1
INTERPRETER_MODEL=<local text model>
```

After:

```sh
LLM_PIPELINE=single
EXTRACTOR_PROVIDER=anthropic
EXTRACTOR_MODEL=<model from Anthropic's current model list>
EXTRACTOR_API_KEY=<key>
ACK_REMOTE_LLM=true
```

If you were already single-stage, change only `EXTRACTOR_PROVIDER`, `EXTRACTOR_MODEL` and
`EXTRACTOR_API_KEY` (plus `ACK_REMOTE_LLM=true`, which is required whenever a slot is not local, and
`LLM_PROFILE=large` if you want the strong-model defaults: more tasks in context, no few-shot, full
image resolution). Install the extra once: `pip install 'taskscribe[anthropic]'`. An acceptance test
(`tests/test_registry.py::test_switching_provider_by_configuration_alone`) proves the swap needs no
code change.

Run `taskscribe eval <dir> --compare free.env paid.env` to see what the switch buys on your own
handwriting. A better model should make the product more useful (fewer corrections), never more
correct: correctness comes from code.

## Structured output modes

`<SLOT>_STRUCTURED_MODE` is `auto` (default), `tool`, `json_schema` or `prompt`. In `auto` the best
mode the declared capabilities allow is used; if a reply cannot be parsed, one retry is made one mode
down. A validation failure retries once with the error appended. Both draw on the same single retry.
Overridable capabilities: `<SLOT>_CAPS_VISION`, `_TOOL_CALLING`, `_JSON_SCHEMA`, `_MAX_IMAGES`,
`_LOCAL`, `_CONTEXT_TOKENS`. Defaults for `openai_compat` are conservative (one image per request,
no schema mode); adjust them from the `provider-check` report.

## Calls per extraction (bounded)

One logical extraction never makes more than a small fixed number of model requests, per page-chunk
(a chunk is up to `max_images_per_request` pages):

- single stage: at most **2** structured requests (the original plus one retry);
- two stage: at most **1** transcription request per chunk plus **2** interpreter requests.

Each request may be repeated up to **3** times on a rate limit or outage (honouring `Retry-After`
when present, otherwise exponential backoff with jitter). Every attempt counts toward
`LLM_MAX_CALLS_PER_DAY` (default 20, all slots together) and is logged in `llm_calls`. A quota error
stops further calls for the rest of the UTC day.

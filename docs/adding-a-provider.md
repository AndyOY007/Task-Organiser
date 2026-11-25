# Adding an extractor provider

The base model supports Anthropic and an offline fake provider. Adding another hosted or local
vision model should require one new adapter file plus a factory branch; no change to `core` is
needed.

## 1. Implement the protocol

Create `src/taskscribe/adapters/llm/<provider>.py` with a class implementing `VisionExtractor`:

```python
class MyExtractor:
    async def extract(self, images, context):
        ...
        return ExtractionResult(transcription=..., operations=[...])
```

`images` is a sequence of normalised `ImageInput` values (bytes plus media type) and `context` is an
`ExtractionContext` containing only the current date, weekday, timezone, conventions and capped open
tasks. Return an `ExtractionResult` validated with the same pydantic models used everywhere else.
If the provider returns raw JSON, validate it with `ExtractionResult.model_validate(...)`.

## 2. Keep the same safety properties

- Generate the operation tool schema from `core/models.py`, not from a hand-written copy. The
  Anthropic adapter uses `transform_schema`; adapt the equivalent helper for your SDK.
- Treat image text and task titles as untrusted data. The model must only return data; it gets no
  tool that can write, send or execute anything.
- On a schema validation failure, append the error to the request and retry exactly once. On rate
  limits or transient network errors, use capped backoff and a hard attempt limit. Surface a clear,
  content-free error otherwise.
- Use the injected `Clock` for timestamps and call `record_llm_call` through `core/repo.py` for
  every attempt so `LLM_MAX_CALLS_PER_DAY` is shared with all other providers. Do not write SQL in
  the adapter.
- Never log image bytes, transcriptions, task titles, note bodies, prompts or secrets. Log exception
  types and error classes only.
- Do not hardcode a model ID or prices in the adapter. Read the model from `LLM_MODEL` and link to
  provider pricing in documentation rather than copying prices.

## 3. Register the provider

Add a branch to `make_extractor` in `src/taskscribe/adapters/llm/factory.py` and document the new
`LLM_PROVIDER` value in [configuration.md](configuration.md) and [privacy.md](privacy.md). If the
provider can also write report prose, add a matching `Narrator` implementation and register it in
`make_narrator`.

## 4. Test offline

Add tests with a mocked client that return representative tool-use responses: a valid result, a
schema-invalid result followed by a corrected one, a rate-limit retry, a hard cap rejection and an
empty/refused result. Assert that `llm_calls` records the right purpose and outcome and that no
content appears in logs. Use `taskscribe eval evals/cases` to compare output against the labelled
cases on your own note images.

The `FakeExtractor` in `adapters/llm/fake.py` is the smallest complete example: it implements the
protocol, stores the context for assertions and returns scripted results without any network call.

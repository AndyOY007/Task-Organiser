# Adding a provider

A provider is one file in `src/taskscribe/adapters/llm/` that implements `ChatModel`: it maps
messages and images to one API and maps that API's errors to the model layer's error hierarchy.
Prompts, structured-output fallback, JSON recovery, validation, retries, throttling and call
logging are provider-neutral and already written (`structured.py`, `throttle.py`, `pipeline.py`), so
a new provider does not touch them and nothing outside `adapters/llm/` changes.

## 1. Implement `ChatModel`

```python
class MyChat:
    provider = "my_provider"

    def __init__(self, *, model, api_key, capabilities, ...):
        self.model = model                  # always from configuration, never hardcoded
        self.capabilities = capabilities    # ProviderCapabilities, resolved by the registry

    async def complete(self, request: ChatRequest) -> ChatResponse:
        ...
```

`ChatRequest` carries `system`, `user`, optional `images` (normalised bytes plus media type), an
optional JSON `schema` with `schema_name`, and a requested `mode` (`tool`, `json_schema`, `prompt`,
or `None` for plain text). Return `ChatResponse(text=..., parsed=..., usage=...)`: `parsed` for an
already-decoded tool call, `text` otherwise, and `usage` only when the provider reports it (else
`None`).

## 2. Map every failure to the hierarchy

Nothing above `adapters/llm/` catches a vendor exception. Raise these from `adapters/llm/base.py`:

| Situation | Error |
|---|---|
| connection failure, timeout, 5xx | `ProviderUnavailable` |
| 429 / rate limit | `RateLimited(retry_after=...)` (seconds, when the provider says) |
| daily or billing quota used up | `QuotaExhausted` |
| safety refusal | `ProviderRefused` |
| the server rejects tool or schema parameters, or returns unusable structure | `MalformedOutput` (the structured layer then falls back one mode) |
| prompt larger than the window | `ContextTooLarge` |
| bad key, unknown model or endpoint | `ConfigError` |

Messages must be plain and must never contain image bytes, prompts, task titles, note bodies or
secrets. Import a vendor SDK lazily inside the constructor so the base install does not need it, and
declare it as an optional extra in `pyproject.toml`.

## 3. Register it

In `registry.py`, write a factory and call `register_provider(name, ProviderSpec(...))` with the
provider's default `ProviderCapabilities` (vision, tool calling, JSON-schema output, max images,
local, context tokens). Every capability is overridable from configuration, so choose conservative
defaults. Set `needs_key` and `needs_base_url` so startup validation can give readable errors. Add
the provider name to the table in [providers.md](providers.md) and state plainly whether it has been
verified against the live API.

## 4. Pass the contract suite

Add a harness to `tests/test_provider_contract.py` that turns the neutral scenarios into your
provider's native responses over a mocked transport. A provider is accepted only when it passes the
whole suite: text call, image call, forced structured output in each supported mode, malformed-output
recovery, rate-limit mapped to `RateLimited` with `retry_after`, quota to `QuotaExhausted`, timeout
to `ProviderUnavailable`, refusal to `ProviderRefused`, oversize input to `ContextTooLarge`, and
token usage reported when present and `None` when not.

`FakeChat` in `fake.py` is the smallest complete example.

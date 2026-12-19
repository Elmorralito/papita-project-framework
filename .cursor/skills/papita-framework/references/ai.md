# `papita.ai`

Extra: `papita-platform[ai]` (httpx) for the HTTP adapters and pinning transports; the SSRF
guard, models, retry policy, advisory types, sidecar auth, settings and registry need no extra.
Provider-neutral model calls whose output is advisory until a human or rule accepts it.

## Use it for

- Calling OpenAI-compatible servers, Anthropic, Gemini or Ollama through one
  `AIAdapter` / `StreamingAIAdapter` protocol, configured from environment variables.
- Validating any outbound URL (model provider, user-supplied webhook) against SSRF and
  pinning the connection to the validated IPs.
- Retrying transient provider failures with backoff that honours `Retry-After`.
- Turning model output into something code may act on only after explicit acceptance.

## Quick start

```python
from papita.ai import AcceptedResult, AdapterRegistry, AdvisoryResult, AIRequest, AISettings

# PAPITA_AI_ADAPTERS='[{"name": "hosted", "provider": "openai_compatible",
#   "base_url": "https://llm.example.com/v1", "model": "<model>", "api_key": "<secret-store>"}]'
registry = AdapterRegistry.from_settings(AISettings())


async def suggest_label(text: str) -> AdvisoryResult[str]:
    request = AIRequest.from_prompt(text, system="Suggest one short label.", max_tokens=16)
    response = await registry.default.complete(request)
    return AdvisoryResult.from_response(response, parse_label(response.text))


def apply_label(
    item_id: str, label: AcceptedResult[str]
) -> None: ...  # the only path that changes state; requires an accepted result


suggestion = await suggest_label(body)
apply_label(item_id, suggestion.accept(by=principal.subject, reason="approved in review queue"))
```

Outbound URLs and sidecars:

```python
from papita.ai import SidecarAuth, pinned_async_client, build_policy

policy = build_policy(allowed_hosts=["hooks.example.com", "*.example.com"])
target = policy.validate(webhook_url)  # raises UnsafeURLError; returns the checked IPs
async with pinned_async_client(target, timeout=10.0, policy=policy) as client:
    await client.post(target.url, json=event)

sidecar = SidecarAuth.from_env()  # PAPITA_AI_SIDECAR_SECRET, >= 32 chars, else refuses to start
sidecar.require(request.headers.get(sidecar.header_name))  # raises UnauthorizedError
```

## Key APIs

| Name | Purpose |
|---|---|
| `AIRequest(messages, model=None, temperature=None, max_tokens=None)`, `AIRequest.from_prompt(prompt, *, system, model, temperature, max_tokens)`, `AIMessage(role, content)` | Validated request; contents are excluded from `repr` |
| `AIResponse(text, model, adapter, finish_reason, usage, latency_ms)`, `AIUsage` | Normalised completion; `text` is untrusted |
| `AIAdapter`, `StreamingAIAdapter` | Protocols: `name`, `model`, `complete(request)`, `stream(request)` (pre-first-chunk retries only), `health()` (never raises), `aclose()` |
| `OpenAICompatibleAdapter(base_url, model, api_key=None, timeout=60.0, transport=None, *, name, allowed_hosts, allow_private, allow_loopback, allow_http, resolver, retry, sleep, max_response_bytes, max_prompt_chars, pin_ttl=300.0)` | `POST /chat/completions` (`complete` + SSE `stream`); `api_key` is a `SecretStr` and needs https (or loopback) |
| `AnthropicAdapter(base_url, model, api_key, timeout=60.0, transport=None, *, ...)` | `POST /v1/messages` (`complete` + SSE `stream`, `x-api-key` + `anthropic-version`) |
| `GeminiAdapter(base_url, model, api_key, timeout=60.0, transport=None, *, ...)` | `POST /v1beta/models/{model}:generateContent` / `:streamGenerateContent?alt=sse` (`x-goog-api-key` header) |
| `OllamaAdapter(base_url, model, timeout=60.0, transport=None, *, ...)` | `POST /api/chat` (`complete` + NDJSON `stream`); opt in with `allow_http=True, allow_loopback=True` for a local server |
| `AISettings` (`PAPITA_AI_ADAPTERS`, `PAPITA_AI_DEFAULT_ADAPTER`), `AdapterSettings(name, provider, base_url, model, api_key, timeout=60, max_attempts=3, allowed_hosts, allow_private, allow_loopback, allow_http)` | Adapter definitions; placeholder keys are rejected |
| `AdapterRegistry(*, default=None)`, `.from_settings(settings, *, transport, resolver, sleep)`, `.get(name)`, `.default`, `.register(adapter, *, replace=False)`, `.register_factory(name, factory, *, replace=False)`, `.aclose()` | Lazy construction: SSRF validation happens on first `get`, outside the registry lock (one build per name at a time); failed builds are not cached. `aclose()` also closes adapters replaced with `replace=True` and builds discarded by a replacement, closes each adapter once, and attempts every close before re-raising (one failure as-is, several as an `ExceptionGroup`) |
| `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, retry_on=is_retryable, max_retry_after=30.0)`, `.run(op, *, sleep, label)`, `.run_sync(...)` | Retries 408/425/429/5xx (not 501/505), timeouts and connection errors; a `Retry-After` above `max_retry_after` stops retrying |
| `validate_outbound_url(url, *, allowed_hosts, allow_private, allow_loopback, allow_http, allowed_ports, resolver)`, `build_policy(...)` → `OutboundPolicy.validate(url)` | Returns `ResolvedTarget(url, scheme, host, port, addresses)`; every resolved address must pass `blocked_reason` |
| `PinnedAsyncTransport`, `PinnedTransport`, `pinned_async_client(target, *, timeout, policy, transport, ttl, headers, validate_target=None)` | Connect only to validated IPs (SNI and certificate use the hostname); no redirects, no env proxies; re-validate after `ttl`, then run `validate_target(fresh)` before adopting it |
| `AdvisoryResult(value, adapter, model, rationale, confidence)`, `.from_response(response, value, *, rationale, confidence)`, `.accept(by, reason)` | `advisory` is always `True`; `accept` returns the only constructible `AcceptedResult` |
| `SidecarAuth(shared_secret, *, header_name="X-Sidecar-Secret")`, `.from_env()`, `.verify()`, `.require()`, `.headers()` | Constant-time shared-secret check; fails closed on weak secrets |
| `UnsafeURLError`, `AIConfigurationError`, `AdapterNotFoundError`, `AIRequestError`, `AIProviderError`, `AITimeoutError`, `AIResponseFormatError` | Provider errors render as a generic 503 (`expose=False`) |

## Invariants

- AI output is advisory: wrap it in `AdvisoryResult`. Code that finalises a business action
  takes `AcceptedResult[T]`, created only by `accept(by=..., reason=...)` naming a human or a
  deterministic rule. NEVER let the model accept its own output.
- Every outbound request to a provider or user-supplied URL goes through an adapter or
  `validate_outbound_url` + a pinned transport. NEVER call a validated hostname with a plain
  client, follow redirects, or use `trust_env=True`.
- `allow_private`, `allow_loopback` and `allow_http` are opt-in per adapter (local model
  servers only). Metadata endpoints are always blocked.
- API keys are `SecretStr` from a secret store. NEVER log prompts, completions or keys.
  Treat `AIResponse.text` as untrusted input: parse and validate it, never execute it.
- Retries go through `RetryPolicy` only; do not add another retry loop around an adapter.
- Adapters send `Accept-Encoding: identity` and refuse content-encoded responses
  (`AIResponseFormatError`), so `max_response_bytes` bounds memory. Every `httpx` failure is
  mapped: decoding errors to `AIResponseFormatError`, others to `AIProviderError`.
- An `OpenAICompatibleAdapter` with `api_key` re-checks on every pin refresh that the target
  is https or entirely loopback; a re-resolution to any other address over http raises
  `UnsafeURLError` before the key is sent.
- Sidecars require `SidecarAuth`; there is no auth-disabled mode.

## Extension points

- New provider: implement `AIAdapter` and add it with `registry.register(...)` or
  `register_factory(...)`.
- Custom `retry_on=` classifier; `allowed_hosts` exact names or `*.suffix` wildcards;
  `allowed_ports` for non-default ports.
- Tests inject `transport=httpx.MockTransport(handler)`, a stub `resolver` and a no-op
  `sleep`.

## Verify

```bash
poetry run pytest -q tests/ai
# no real network: stub resolver answers 192.0.2.10 (documentation ranges count as private,
# so such tests pass allow_private=True) and httpx.MockTransport serves the responses
```

## Common mistakes

- Passing `response.text` straight into a write path instead of `AdvisoryResult.accept`.
- Validating a URL, then calling it with a fresh `httpx` client (DNS rebinding).
- Setting `allowed_hosts=None` on a policy for user-supplied URLs; any public host passes.
- Logging `request` or `response` objects with custom formatters that dump message contents.

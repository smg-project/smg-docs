---
title: Tenant Rate Limiting Reference
---

# Tenant Rate Limiting Reference

Precise contract for per-tenant token/request rate limiting: every configuration knob, the YAML policy schema, the runtime replacement routes, and the exact response shape. For how it works conceptually — the reserve/settle model, retry handling, `n>1` accounting — see [Tenant Rate Limiting](../concepts/reliability/tenant-rate-limiting.md).

Tenant rate limiting is **disabled by default**. When enabled, it is enforced on every serving router, each reserving once per logical request before any dispatch:

- **gRPC router**: the Chat, Generate, Completion, Messages, Decisions, Embeddings, Classify, Audio Transcriptions, and Responses endpoints. The gRPC router serves both gRPC- and [ZMQ-connected](../getting-started/zmq-workers.md) workers (`--connection-mode zmq`, `ipc://` worker URLs); for every covered endpoint except Decisions, enforcement does not depend on the worker transport. A Messages request with [`max_tokens: 0`](api/messages.md#max_tokens-of-0) takes no reservation: the gateway answers it itself — an empty message reporting the prompt's token count — and no worker takes part.
- **Regular HTTP router**: `/generate`, `/v1/chat/completions`, `/v1/completions`, `/v1/messages`, `/v1/responses`, `/v1/embeddings`, and `/v1/classify`. Its `/v1/messages/count_tokens`, `/v1/decisions`, `/v1/systemone`, and `/v1/rerank` routes, the audio transcription route, and the realtime routes take no reservation.
- **Disaggregated (PD) HTTP router**: `/generate`, `/v1/chat/completions`, `/v1/completions`, `/v1/messages`, and `/v1/responses`; its `/v1/messages/count_tokens` and `/v1/rerank` routes take no reservation.
- **External-provider routers**: `/v1/chat/completions`, `/v1/responses`, `/v1/messages`, and `/v1/interactions`, reserved on the gateway side before the provider router dispatches — a denied request never reaches the provider. Their realtime routes pass through. The reservation is keyed by the canonical model name, so an alias is charged under its model's budget and per-model rule.

A denial that answers the request is identical on every router: the [429 below](#response-codes), never retried.

Only the gRPC router's Responses endpoint can deny after the request was already answered — partway through a streaming tool loop, or on a non-streamed [background run](api/responses.md#background-mode), whose `queued` object answers the request before any iteration runs. No `429` follows those denials; [Observability](#observability) covers what each case records.

On the gRPC router, a Responses request reserves **per iteration**: every turn of an [MCP tool loop](../concepts/extensibility/mcp.md) takes a reservation of its own — the estimated input tokens plus a flat `1` from the request counter — and settles against that turn's reported usage, so an *N*-turn loop debits *N* requests from `requests_per_minute`. A request without MCP tools runs a single iteration and is charged like a chat request. On the HTTP routers, a `/v1/responses` request takes a single reservation.

Decisions is the one gRPC endpoint where the worker transport matters: the gRPC router serves it only on gRPC-connected SGLang workers, and a Decisions request for a model with no such worker is rejected with **501** (`X-SMG-Error-Code: decisions_not_supported`) before any reservation is made.

---

## Enabling it

```bash
smg \
  --worker-urls grpc://w1:9000 grpc://w2:9000 \
  --tenant-rate-limit-enabled \
  --tenant-rate-limit-config /etc/smg/tenant-rate-limit.yaml
```

### CLI flags

| Flag | Default | Description |
|------|---------|--------------|
| `--tenant-rate-limit-enabled` | `false` | Master switch. When unset, no rate limiter is constructed and every request skips reservation entirely. |
| `--tenant-rate-limit-config` | unset | Path to the tenant-rate-limit YAML. Required when `--tenant-rate-limit-enabled` is set. |

Both flags belong to the Rust `smg` binary. The Python launcher (`smg launch` from pip, and the container image) does not accept them in v1.12.0.

!!! warning "Fail-closed startup"
    With `--tenant-rate-limit-enabled`, a missing config path, or a file that is unreadable, unparsable, or fails validation, stops the gateway at startup with an error. An operator who turned the limiter on never gets a gateway that silently runs unlimited.

---

## YAML configuration

```yaml
default_policy:
  tokens_per_minute: 100000
  requests_per_minute: 600

tenants:
  - tenant_key: "auth:team-red"
    tokens_per_minute: 500000
    requests_per_minute: 3000
    model_rules:
      - rule_id: gpt4-cap
        matcher:
          type: exact
          value: gpt-4
        tokens_per_minute: 50000
        requests_per_minute: 300
      - rule_id: legacy-models
        matcher:
          type: prefix
          value: "legacy-"
        tokens_per_minute: 10000
        requests_per_minute: 100

  - tenant_key: "anonymous"
    tokens_per_minute: 5000
    requests_per_minute: 60
```

A tenant not listed under `tenants` uses `default_policy`, with its own buckets: tenants never share a bucket. Tenant keys are the same canonical keys SMG resolves elsewhere in the request path — `auth:<id>`, `header:<id>`, `ip:<address>`, or `anonymous` — there's no separate tenant-identity system for this feature. A `--tenant-api-key team-red:<key>` caller resolves to `auth:team-red`; a caller using the shared `--api-key` resolves to `auth:` followed by the hex SHA-256 of that key.

### `default_policy` / `tenants[]` fields

| Field | Type | Meaning |
|-------|------|---------|
| `tenant_key` | string | Canonical tenant key. Must be **absent** on `default_policy` and **present** on every entry under `tenants`. |
| `tokens_per_minute` | integer, `> 0` | Token-bucket capacity *and* full-minute refill rate for this scope. The bucket starts full, so the first request(s) can burst up to this value immediately. |
| `requests_per_minute` | integer, `> 0` | Same shape as `tokens_per_minute`, but for request count. Each admitted reservation debits exactly `1`, regardless of how many tokens it used. |
| `model_rules` | list, optional | Per-model overrides layered on top of this scope's own limits. See below. |

### `model_rules[]` fields

| Field | Type | Meaning |
|-------|------|---------|
| `rule_id` | string, `[A-Za-z0-9._-]+` | Stable identifier, unique within the tenant (or `default_policy`). |
| `matcher.type` | `exact` \| `prefix` | How `matcher.value` is compared against the request's model ID. |
| `matcher.value` | string | The model ID (`exact`) or model ID prefix (`prefix`) this rule applies to. No surrounding whitespace. |
| `tokens_per_minute` | integer, `> 0` | Independent token bucket for this rule. |
| `requests_per_minute` | integer, `> 0` | Independent request bucket for this rule. |

**At most one model rule applies per request.** An exact match wins over any prefix match; the longest matching prefix wins among competing prefixes. Rules never stack with each other — only with the tenant-global limits. When a rule applies, a reservation must be affordable in **both** the tenant-global scope and the rule's scope, or it's denied.

### Validation

Checked on every document the gateway takes in — the startup file before any traffic is served on it, and every document written through [`PUT /rate-limits/tenants`](#replacing-the-policy-at-runtime) by exactly the same rules:

- `default_policy` must **not** set `tenant_key`; every entry under `tenants` **must**.
- Tenant keys must be non-empty, have no surrounding whitespace, be unique across `tenants`, and be a canonical serving-path tenant key: `auth:<id>`, `header:<id>`, `ip:<address>`, or exactly `anonymous` — a bare ID copy-pasted without its prefix is rejected rather than silently never matching.
- The `<id>` after `auth:` or `header:` must be 1 to 200 bytes (the prefix is not counted) with no surrounding whitespace of its own, and a `header:` ID may only use printable ASCII and tabs — what an HTTP header value decodes to. No live caller's key exceeds these bounds, so a key outside them could never match a request.
- The address in an `ip:` tenant key must be a valid IP address written in its canonical form. A key whose address doesn't parse (`ip:not-an-address`) is rejected, and so is a parseable but non-canonical spelling such as an uppercased or expanded IPv6 address: `ip:2001:DB8::1` is refused because it could never match `ip:2001:db8::1`, the compressed lowercase form the gateway resolves a request's address to.
- A `header:` tenant key requires `--trust-tenant-header`, since without it no request resolves to a `header:` tenant.
- `tokens_per_minute` and `requests_per_minute` must be `> 0`, on every scope (`default_policy`, each tenant, each model rule).
- `rule_id` must match `[A-Za-z0-9._-]+`, and be unique within its tenant (or `default_policy`).
- `matcher.value` must be non-empty and have no surrounding whitespace.
- No two rules within the same tenant may share the same `exact` value, or the same `prefix` value (an `exact` and a `prefix` rule *may* share the same literal string — they're different match kinds).
- Unknown YAML fields anywhere in the document are rejected rather than silently ignored (so a typo like `tenant:` instead of `tenants:` fails loudly instead of compiling to an empty override list).

At startup, any validation failure is the same as an unparsable file: the gateway refuses to start. On a runtime write, a failure answers `400` naming it, and the live policy stands — with code `INVALID_DOCUMENT`, except for an unknown field, which is caught while the body is parsed and answers code `BAD_REQUEST`, like any body that is not the document.

---

## Replacing the policy at runtime

The `--tenant-rate-limit-config` file is read once, at startup, but the policy itself can be replaced on a running gateway through two control-plane routes:

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/rate-limits/tenants` | The document in force — the same shape as the YAML above, carried as JSON — with its `revision`, `etag`, `applied_at`, and `principal`. The `ETag` and `x-smg-config-revision` response headers carry the `etag` and the `revision` |
| `PUT` | `/rate-limits/tenants` | Replace the document against the ETag read: `If-Match` must carry the live revision's ETag (`428` without it, `412` against another revision's). `?dry_run=true` reports what would change and applies nothing |

Both routes are mounted only with [control-plane auth](../getting-started/control-plane-auth.md) configured (`404` without it, with no `--api-key` fallback) and are kept to the `admin` role, the read included. The start's file is revision `1` under the principal `startup`; every applied write is the next revision under the principal that wrote it. A written document is checked exactly as the start checks its file — every [validation rule above](#validation) — and a failure answers `400` naming it, with the live policy left standing.

An applied write is immediate and precise about the live buckets: a bucket whose limits are unchanged keeps its fill, a bucket whose limits changed is replaced with its spending carried over, and a bucket of a scope the new document no longer names — a model rule that is gone — is dropped. A tenant the new document no longer names falls to `default_policy`, its spending carried. In-flight reservations settle against the replacement buckets, so a policy write forgives no tokens already spent.

The revision lives in this gateway's memory: the configured file is never rewritten, a restart reads it again (revision `1`, `startup`), and every gateway instance holds a document of its own — a write reaches one process, not the fleet. See [Tenant Rate-Limit Policy](api/admin.md#tenant-rate-limit-policy) in the Admin API reference for the full request and response shapes and every status code (`400`/`409`/`412`/`413`/`428`).

---

## Response codes

| Status | Condition | `X-SMG-Error-Code` | Extra headers |
|--------|-----------|---------------------|----------------|
| **429** Too Many Requests | Reservation denied — the tenant (or matching model rule) doesn't have enough budget right now | `tenant_rate_limit_exceeded` | `Retry-After: <seconds>` — present only for a finite wait |

On every route except `/v1/messages`, the response body is the gateway's standard JSON error envelope:

```json
{
  "error": {
    "type": "rate_limit_error",
    "code": "tenant_rate_limit_exceeded",
    "message": "Tenant rate limit exceeded for this request",
    "param": null
  }
}
```

On `/v1/messages`, the denial body is re-shaped into the [Messages API's error envelope](api/messages.md#errors) instead. The **429** status, the `X-SMG-Error-Code` header, and `Retry-After` carry over unchanged, but the body carries no `code` or `param` field — the machine-readable code travels only in the header:

```json
{
  "type": "error",
  "error": {
    "type": "rate_limit_error",
    "message": "Tenant rate limit exceeded for this request"
  },
  "request_id": "msg_abc123"
}
```

!!! tip "When `Retry-After` is absent"
    If the request's estimated token cost exceeds the scope's *total* capacity — meaning no amount of waiting would ever admit it — the gateway omits `Retry-After` instead of sending an effectively-infinite wait time. Every other denial (the budget is just temporarily exhausted) carries a real `Retry-After` value.

---

## How admission is computed

Each affected scope (tenant-global, and the matching model rule if any) is a continuous-refill bucket with two independent counters:

- **Capacity** = the configured `tokens_per_minute` / `requests_per_minute` value itself. The bucket starts full.
- **Refill rate** = capacity ÷ 60, applied continuously (not in discrete per-minute resets).
- **Reserve** debits the estimated input-token count from the token counter and a flat `1` from the request counter, only if *both* counters can currently afford it. A request is denied if *either* can't.
- **The estimate** is the tokenized input's real count on the gRPC router. The HTTP routers (regular, PD, and external) have no tokenizer: a pre-tokenized request reserves the token ids it carries, and text reserves **1.3 tokens per whitespace-separated word, rounded up** — counting the request's whole text input, a Responses request's instructions included — even the input that routing leaves out (a chat history's assistant refusals and its tool-call and deprecated `function_call` arguments, a Messages history's tool inputs and tool-result text, a Responses request's function and custom tool calls with their outputs, an Interactions request's system instruction, and every prompt of a batch), but not images, files, built-in tool items, or call names. An `x-smg-routing-tokens` hint never sets the estimate.
- **Settle** applies a signed delta — `(real input tokens + real completion tokens) − estimated tokens` — to the token counter only. A response that used more than estimated can push the counter temporarily negative (debt); the request counter is never trued up, since it was always exactly `1`.
- **The real counts** are the backend's reported usage — prompt tokens alone for embeddings and classify, which generate nothing. On the HTTP routers they are read from the buffered response body in its route's shape: OpenAI's `prompt_tokens`/`completion_tokens` (chat, completions), the Responses `input_tokens`/`output_tokens`, the Messages `usage` with its cache reads and writes added back onto `input_tokens`, `/generate`'s per-entry `meta_info` counts (each prompt counted once across its `n` samples), and on `/v1/interactions`, `total_input_tokens` plus `total_tool_use_tokens` as the input and `total_output_tokens` plus `total_thought_tokens` as the generation (thinking tokens are generated output).
- **A reservation that never learns real usage keeps the estimate as the charge.** On the HTTP routers that is every streamed success (the stream is never parsed), every non-2xx answer, and a buffered success whose usage can't be read whole; on the gRPC router, a failed or abandoned request, or a stream that ends without the backend reporting usage.

Buckets are kept **per gateway instance**: a tenant that reaches *N* independent SMG instances can consume up to roughly *N* times the configured budgets.

---

## Observability

There are **no dedicated Prometheus metrics** for tenant rate-limit decisions — admissions and settlement deltas are not exposed as counters or histograms. A denial is counted by two generic counters instead: [`smg_http_responses_total`](metrics.md#smg_http_responses_total) records the response with `status_code="429"` and `error_code="tenant_rate_limit_exceeded"`, and [`smg_router_request_errors_total`](metrics.md#smg_router_request_errors_total) records the refusal with `error_type="rate_limit_error"` and `reason="rate_limited"`. Nothing else writes `reason="rate_limited"`, so that label isolates tenant denials from a worker's own `429` pushback (`reason="overloaded"`) and from the gateway's other sheds (`reason="overload_shed"`).

Every serving router records the denial's `smg_router_request_errors_total` sample under its own `router_type` and `backend_type` labels and the route's `endpoint` label. The regular HTTP router's `/v1/embeddings` and `/v1/classify` routes have no `endpoint` value of their own, so a denial there counts under `endpoint="other"`; the gRPC router's Embeddings and Classify denials carry `endpoint="embeddings"` and `endpoint="classify"`.

The gRPC router's Responses endpoint is the one place a denial is recorded differently, because each tool-loop iteration reserves on its own. A foreground non-streaming `/v1/responses` denial records **no** `smg_router_request_errors_total` sample — only its `429` in `smg_http_responses_total` is counted. A streaming denial — including on a [background run](api/responses.md#background-mode) with `stream: true` — counts under `endpoint="chat"`, not `endpoint="responses"`, because each streaming iteration runs the chat pipeline.

A denial partway through a streaming tool loop, after the response's `200` head has already gone out, never surfaces as a `429` at all: the client reads the denial as an error event inside the stream, `smg_http_responses_total` keeps the `200`, and the `endpoint="chat"` sample in `smg_router_request_errors_total` is the only place the denial is counted.

A denial on a background run without `stream: true` is counted by **neither** counter, whether it happens on the first iteration or a later one: the `queued` object's `200` is the request's answer and is all `smg_http_responses_total` records, the detached iterations record no router-error sample, and the denial only ends the run as a stored record marked `failed`, read with `GET /v1/responses/{response_id}`.

Per-tenant **token usage** is observable independently of the rate limiter: `--tenant-token-metrics-enabled` (default `false`; accepted by both the Rust `smg` binary and the Python launcher) turns on two counters for requests the regular HTTP router serves on `/v1/chat/completions`, `/v1/responses`, and `/v1/messages`, reading the worker's reported usage — in the route's own usage shape — from buffered JSON and streamed SSE responses alike. The gRPC router, the disaggregated (PD) router, and the external-provider routers record neither counter.

Only callers authenticated with a per-tenant API key (`--tenant-api-key tenant_id:key`, or an entry of `--tenant-api-keys-file`) are recorded, and the `tenant` label is the configured tenant ID (`team-red`, not `auth:team-red`); the shared `--api-key`, trusted-header, and anonymous callers never appear in either counter.

| Metric | Labels | Meaning |
|--------|--------|---------|
| `smg_tenant_tokens_total` | `tenant`, `model`, `endpoint`, `token_type` | The worker's reported token counts. `token_type` is `input`, `output`, `cached`, or `cache_write`; `cached` and `cache_write` are shares of `input`, counted again under their own types. A count the response didn't report is not incremented, so an absent count stays distinct from an explicit `0`. |
| `smg_tenant_token_usage_outcomes_total` | `tenant`, `model`, `endpoint`, `outcome` | One count per worker answer whose head was **2xx**: the usage was read (`reported`), the body ended cleanly without readable usage (`unreported`), or the stream or buffered body was cut mid-read (`interrupted`). |

The `endpoint` label carries the short names `chat`, `responses`, and `messages`. `cache_write` exists on `/v1/messages` only, and there `input` includes the cache reads and writes added back — the same reading that [settlement](#how-admission-is-computed) uses.

Two edge cases shape the outcome label. The usage scanner skips any SSE event larger than 1 MiB, so a usage report carried only in such an event counts as `unreported`. A stream that breaks off — a client disconnecting mid-stream included — records `interrupted` at once, while a buffered body cut after a 2xx head records `interrupted` only when its error answer stands as the request's final one, so a retried attempt goes uncounted.

A worker answer with a non-2xx head records neither counter, and a request that never reaches a worker — a denied reservation's `429` included — records nothing. Neither counter reads the limiter's estimates or settlement deltas: these are the worker's reported numbers, recorded whether or not `--tenant-rate-limit-enabled` is set.

---

## See also

<div class="grid" markdown>

<div class="card" markdown>

### :material-swap-horizontal: Tenant Rate Limiting Concept

The reserve/settle model, retry handling, and `n>1` accounting.

[Tenant Rate Limiting →](../concepts/reliability/tenant-rate-limiting.md)

</div>

<div class="card" markdown>

### :material-tray-full: Rate Limiting Reference

The concurrency-based limiter this feature complements.

[Rate Limiting →](../concepts/reliability/rate-limiting.md)

</div>

<div class="card" markdown>

### :material-cog: Configuration Reference

All other gateway CLI flags and configuration options.

[Configuration →](configuration.md)

</div>

</div>

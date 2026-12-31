---
title: External Providers
---

# External Providers

SMG can route requests to external LLM provider APIs (OpenAI, Anthropic, xAI, Google Gemini), acting as a unified gateway. This enables provider-agnostic applications, load balancing across providers, and centralized observability.

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- An API key for at least one external provider

</div>

---

## Supported Providers

SMG serves each provider through a provider router. Register a worker with the provider's base URL, without a `/v1` suffix: SMG appends each API path itself (a worker URL ending in `/v1` produces paths such as `/v1/v1/chat/completions`).

| Provider | Worker URL | Router | Endpoints |
|----------|-----------|--------|-----------|
| OpenAI | `https://api.openai.com` | OpenAI-compatible | `/v1/chat/completions`, `/v1/responses`, Realtime API |
| xAI | `https://api.x.ai` | OpenAI-compatible | Same as OpenAI |
| Anthropic | `https://api.anthropic.com` | Anthropic | `/v1/messages` |
| Google Gemini | `https://generativelanguage.googleapis.com` | Gemini | `/v1/interactions`, non-streaming only |
| Any OpenAI-compatible API | The API's base URL | OpenAI-compatible | Same as OpenAI |

- **External workers.** SMG treats a worker as external when its URL host ends in `openai.com`, `x.ai`, `anthropic.com`, or `googleapis.com`, or when its spec sets `"runtime_type": "external"`. Set it for any other host, such as a proxy or another OpenAI-compatible API.
- **Model provider.** A model's provider comes first from its model card: a card can name a `provider` when you [register the worker's models](multiple-workers.md#worker-configuration-options), and [Model Discovery](#model-discovery) tags discovered cards from their IDs — `claude*` as Anthropic, `gemini*` as Gemini, `grok*` as xAI, and OpenAI names such as `gpt*` or `o3*` as OpenAI. `gpt-oss*` and well-known open-weight names such as Llama, Qwen, DeepSeek, or Mistral are deliberately left with no provider. A model with no card, or whose card names no provider, takes the worker's provider: the `provider` the worker's spec declares, else the provider recognized from its URL host.
- **Router by model.** In [IGW mode](multiple-workers.md#dynamic-workers-with-igw-mode), a request for an Anthropic model goes to the Anthropic router and one for a Gemini model to the Gemini router; every other model — with an OpenAI, xAI, or custom provider, or with no provider at all — goes to the OpenAI-compatible router, which [adjusts each request for its model's provider](multiple-workers.md#cloud-api-workers). With `--backend`, the gateway runs the one router you chose.
- **Upstream key header.** The OpenAI-compatible router picks the header from the worker URL: `x-api-key` plus `anthropic-version: 2023-06-01` for a URL that contains `anthropic`, `x-goog-api-key` for a URL that contains `googleapis.com`, and `Authorization: Bearer` for any other URL. The Anthropic router forwards the caller's key headers as sent, or attaches the stored key as `x-api-key` (see [API Key Handling](#api-key-handling)), and the Gemini router sends `x-goog-api-key`.
- **Gemini limits.** The Gemini router answers `501` for a streaming request, for a request that carries `previous_interaction_id`, and for a model request with `store` left at its default (`true`), so send `"store": false`.
- **Build features.** Each provider router is a Cargo feature of the gateway (`provider-openai`, `provider-anthropic`, `provider-gemini`), all in the default build: the pip wheels, the container images, and `cargo install smg` include them. A build without one refuses workers that need it, and `--backend` for it fails at startup.

---

## Quick Start

Register an external worker via IGW mode:

```bash
# Start SMG in IGW mode
smg --enable-igw
```

```bash
# Register an OpenAI worker
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://api.openai.com",
    "api_key": "sk-...",
    "runtime_type": "external"
  }'
```

While registering the worker, SMG lists the models the key can use (`GET https://api.openai.com/v1/models`) and routes those models to the worker.

Send a request through the gateway:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

---

## Model Discovery

### At registration

SMG lists an external worker's models while registering it, when it has a key for the worker:

1. The key is the provider's admin key variable (`OPENAI_ADMIN_KEY`, `XAI_ADMIN_KEY`, `ANTHROPIC_ADMIN_KEY`, or `GEMINI_ADMIN_KEY`, picked from the worker URL's host) if it is set, and otherwise the worker's `api_key`. Workers from `--worker-urls` take their `api_key` from `--api-key`.
2. SMG calls `GET <url>/v1/models`, sending the key as `x-api-key` for an `anthropic.com` URL and as `Authorization: Bearer` otherwise, and parses an OpenAI-format list (a `data` array of objects with an `id`).
3. It registers the worker with those models. IDs that differ only by a date suffix (such as `gpt-4o` and `gpt-4o-2024-08-06`) form one model: the shortest ID, with the others as its aliases.

If the call fails or returns no models, the worker isn't registered. Without any key, SMG registers the worker with no model list.

In IGW mode, SMG routes requests to external workers by model, so a worker without a model list adds no routable model and draws no traffic by itself. The worker still accepts any model: once another external worker lists the requested model, the provider router serving that request can select the keyless worker when it is the least loaded. Under `--backend`, such a worker accepts any model, and callers send their own key.

### On a model miss

When a request names a model no worker lists, SMG refreshes the healthy external workers' model lists and looks again before refusing; the warning under [API Key Handling](#api-key-handling) says which workers are asked and with whose key. The refresh waits at most 5 seconds for the listings.

Whether the miss is confirmed depends only on the workers eligible for the request: the healthy external workers that match its worker type and connection mode, are [realtime-capable](multiple-workers.md#realtime-capable-workers) when the request needs it, and belong to a provider the serving router takes. The refusal states the result:

- **`404` `model_not_found`** — the miss is confirmed: every eligible worker returned its model list, and the eligible set kept its members and readiness through the refresh.
- **`503` `model_inventory_unavailable`**, message `Model discovery was incomplete. Retry the request.` — the miss is unconfirmed and the request is safe to retry: an eligible worker's `/v1/models` call failed, timed out, or listed an entry SMG could not parse, or the eligible set changed while the refresh ran (a worker was replaced or demoted, or became healthy and joined the set).

A failed or silent listing from a worker the request could not use — an external worker without the `realtime` label on a realtime request, for example — does not make the miss unconfirmed, and neither does an unrelated worker joining or a worker staying unhealthy throughout: the answer stays `404`.

When workers do list the model but none can currently take the request, that is not a miss: the answer is the separate `503` `service_unavailable`, message `All workers for model '…' are temporarily unavailable`.

### `GET /v1/models`

SMG supports fan-out model discovery across the registered external workers of the caller's API family. The `anthropic-version` header selects the family: a request carrying it reaches the Anthropic providers alone, and every other request reaches the OpenAI-compatible providers — OpenAI, xAI, custom providers, and external workers that name no provider. A worker's provider is the `provider` its spec declares, else the provider recognized from its URL host. A Gemini worker belongs to neither family and is never asked on this route.

When a caller sends a `GET /v1/models` request with a bearer token (or an `x-api-key` header), SMG:

1. Fans out the request to the family's healthy external workers concurrently
2. Forwards the caller's token to each of those providers, in that provider's header format
3. Returns the first non-empty model inventory from the fanned-out upstream responses

```bash
curl http://localhost:30000/v1/models \
  -H "Authorization: Bearer sk-..."
```

This supports BYOK (bring your own key) — the caller's token is forwarded to the upstream providers of its own API family and never to another family's, so each caller can discover models available under their own account. If no upstream returns models, or the token is one of the gateway's own keys (`--api-key` or `--tenant-api-key`), SMG answers with the models of its self-hosted workers instead. A request without a token also gets the self-hosted models only.

Operators can list the external workers' registered models without any provider key. `GET /v1/models?include_external=true` with a gateway key adds each external worker's registration-time model cards to the self-hosted list, with no request to any provider; any other credential, or none, gets `403` `external_inventory_requires_gateway_key`. See [List Models](../reference/api/openai.md#external-inventory).

---

## API Key Handling

SMG supports two methods for providing API keys to external providers:

- **Stored key** — Set at worker registration time via the `api_key` field. Workers from `--worker-urls` get the `--api-key` value.
- **Caller key (BYOK)** — Passed by the caller in its request headers

How the two combine depends on the router:

| Router | Key sent upstream |
|--------|-------------------|
| OpenAI-compatible | The caller's `Authorization` token, else the stored key, in the [upstream key header](#supported-providers) picked from the worker URL. On `/v1/responses`, a caller's `x-api-key` (when the worker URL contains `anthropic`) or `x-goog-api-key` (when the worker URL contains `googleapis.com`) is preferred over `Authorization`; `/v1/chat/completions` reads only `Authorization`. |
| Gemini | The caller's `x-goog-api-key`, else the caller's `Authorization` token, else the stored key |
| Anthropic | The caller's `x-api-key` or `Authorization`, forwarded as sent along with `anthropic-version` and `anthropic-beta`. When the caller sends neither, the stored key goes out as `x-api-key`, with `anthropic-version: 2023-06-01` added when the caller sent no version header. |

!!! note "Gateway keys stop at the gateway"
    With `--api-key` or `--tenant-api-key` set, every inference request must carry `Authorization: Bearer <gateway key>`. A matched gateway key ends at authentication: the `Authorization` header is removed, and an `x-api-key` or `x-goog-api-key` header whose value is a gateway key is removed with it, so the gateway key is never sent upstream. The provider receives the worker's stored key, just as when a caller sends no credential; a worker registered without a key is reached with no key.

    Callers can still bring their own provider key under gateway authentication by sending it as `x-api-key` or `x-goog-api-key` on the endpoints that read those headers (`/v1/responses`, `/v1/interactions`, `/v1/messages`). `/v1/chat/completions` reads only `Authorization`, which the gateway key occupies, so it always uses the stored key.

!!! warning "Caller keys can reach every provider of their API family"
    `GET /v1/models` sends the caller's token to every healthy external worker of the caller's API family, never to another family's: a request carrying `anthropic-version` sends it to the Anthropic providers, and any other request sends it to the OpenAI-compatible ones — OpenAI, xAI, custom providers, and external workers that name no provider.

    When a provider router finds no worker for a requested model, it also refreshes the model lists of its own family's healthy external workers with the caller's `Authorization` token before it answers. The refresh judges a worker's family as the `GET /v1/models` fan-out does — by the `provider` its spec declares, else the provider recognized from its URL host — so here too the caller's token stays within its API family.

    No other model-list refresh carries a caller's token. When a request outside the provider routers finds no worker for its model — a realtime request routed to the gateway's self-hosted workers, for example — SMG refreshes every healthy external worker's model list with each worker's own stored key; a worker registered without a key is asked with no credential. Whichever refresh runs, [On a model miss](#on-a-model-miss) describes the answer that follows it.

    Register only providers you trust with your callers' keys.

---

## Provider Error Responses

When a provider refuses a request — on chat completions, Responses, Messages, Gemini Interactions, or a realtime call — SMG relays the refusal under the provider's status but removes the provider-side account identifiers from the body, so callers cannot learn which provider account the gateway uses:

- Phrases naming an organization (`organization org-…`) or a project (`project proj_…`) in a JSON body's `error.message` are removed, whatever their case.
- The message of an error whose `code` is `invalid_image_url` is replaced with `Invalid Image URL`.
- Everything else — the error's `type` and `code`, the rest of the message, and any non-JSON body — is relayed as the provider sent it, within the read bound below.

SMG reads an error body up to 1 MiB and relays none of a larger one. Past that bound, the answer keeps the provider's status but carries the gateway's own body in place of the provider's:

- Chat completions, Responses, Gemini Interactions, and realtime calls answer with the gateway's JSON error envelope — its `code` (and the `X-SMG-Error-Code` header) set to `upstream_error`, its message to `Upstream error response too large`.
- Messages answers with the text `Backend returned error: <status> (response too large)`. A refusal of a streamed Messages request that itself arrives as an event stream is relayed as a stream rather than buffered, so no bound applies to it.

The same scrubbing applies where a provider's error text reaches the caller indirectly: in the error frames of a realtime WebSocket session (see [Upstream Errors](../reference/api/openai.md#upstream-errors)) and in the failure message when a provider refuses a model call in SMG's MCP tool loop. The tool loop's message carries `Upstream error response too large` in place of a refusal body past the bound.

The gateway's own log of a refusal names the error without quoting its text, which can echo the request. On chat completions, Messages, and realtime calls, a refusal is logged at `warn` with the model, the status, the error's `type` and `code`, the request field the error's `param` names (its first path segment only), the provider's request ID (from its `x-request-id`, else its `request-id` response header), and the body's size in bytes. The body itself — its first 8 KiB — appears only on a `debug` line.

A refusal whose body is past the read bound, or cannot be read, is logged at `warn` with the model, the status, and the provider's request ID. A Messages refusal that arrives as an event stream is relayed without being read, and its `warn` line carries only the model and the status. An error event on a streamed Responses answer is logged at `warn` with the error's `type` and `code`; its payload appears only at `debug`.

---

## Provider Response Headers

What a caller sees of the provider's response headers depends on how SMG relays the answer:

- **Streamed Responses and Messages answers relayed straight from the provider** — a `/v1/responses` or `/v1/messages` stream with no SMG-run tools — forward the provider's response headers, rate-limit headers (`x-ratelimit-*`, `anthropic-ratelimit-*`) included. A header the provider sends more than once (`set-cookie`, `vary`, `link`, `www-authenticate`) keeps every value, in order. When the gateway runs with `--debug-headers`, the streamed Responses answer also carries `x-smg-routed-worker-id`, naming the worker that served it by its registered URL with any credentials in it masked (see [Routed Worker Header](../concepts/routing/sticky-sessions.md#routed-worker-header)); without the flag, the gateway removes that header. The streamed Responses answer drops the provider's `content-length`: the gateway rewrites the stream's events to match the request (the `store` value in each event's response object, for example), so the provider's declared length does not describe the body the caller receives. The streamed Messages answer carries the gateway's own `content-type`, `cache-control`, and `connection` values and drops the provider's `content-length`.
- **A fixed list never crosses, even on the relayed streams**: the hop-by-hop headers (`connection`, `keep-alive`, `proxy-authenticate`, `proxy-authorization`, `te`, `trailers`, `transfer-encoding`, `upgrade`), `content-encoding`, `host`, SMG's own `X-SMG-Error-Code` marker — so that header always marks a gateway decision — the provider's `server` header, so callers cannot see which provider software answered (SMG's own answers carry no `server` header), and every `access-control-*` header, so only the gateway's own CORS layer ([`--cors-allowed-origins`](../reference/configuration.md#request-handling-configuration)) writes the CORS headers callers see. A provider answer that carries `transfer-encoding` also loses its `content-length` with it: the gateway's own framing describes the body it sends.
- **Chat completions and buffered JSON answers keep at most the provider's `content-type`.** A chat completions answer — streamed or not — and a non-streaming Messages answer relay the provider's body under the provider's `content-type` and no other provider header; non-streaming Responses and Gemini Interactions answers are rebuilt by the gateway.
- **The SMG-run MCP tool-loop streams forward nothing of the provider's.** When SMG runs the tools itself — a `/v1/messages` stream with [`X-SMG-MCP: enabled` and an `mcp_toolset`](../reference/api/messages.md#mcp-tools), or a `/v1/responses` stream whose MCP tools SMG executes — the stream is assembled by the gateway across model turns, and its headers are the gateway's alone.
- **`x-request-id` is always the gateway's.** Every answer carries the request ID SMG used, whether received or generated (see [Request ID Propagation](logging.md#request-id-propagation)), replacing any provider value under that name. On `/v1/messages`, the `request-id` header — the one the Anthropic SDKs read — keeps the provider's value when a relayed stream carries it, and is otherwise SMG's ID as well.
- **A provider refusal carries at most the provider's `content-type`** beside its status and scrubbed body (see [Provider Error Responses](#provider-error-responses)); a `retry-after` or rate-limit header on a provider's `429` does not reach the caller. The exception is a refusal of a streamed Messages request that itself arrives as an event stream: it is relayed like a successful stream, headers included.

---

## Multiple Providers

Register workers for multiple providers to route across them by model name:

```bash
# Register OpenAI
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://api.openai.com",
    "api_key": "sk-..."
  }'

# Register xAI
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://api.x.ai",
    "api_key": "xai-..."
  }'
```

SMG sends each request to the worker whose model list contains the requested model:

```bash
# Routes to OpenAI
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello"}]
  }'

# Routes to xAI
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "grok-3",
    "messages": [{"role": "user", "content": "Hello"}]
  }'
```

Anthropic and Gemini models are served on their own APIs, not on `/v1/chat/completions`: send Anthropic models to `/v1/messages` and Gemini models to `/v1/interactions`. In IGW mode, registering the provider's worker is enough — the gateway runs every provider router, so a single gateway serves all of these endpoints. To run a gateway with only one provider's router, start it with `--backend anthropic` or `--backend gemini` (see [Cloud API Workers](multiple-workers.md#cloud-api-workers)).

---

## Next Steps

- [Multiple Workers](multiple-workers.md) — Load balancing, worker types, and IGW configuration options
- [Load Balancing](load-balancing.md) — Routing policies for distributing traffic across workers
- [Monitoring](monitoring.md) — Track request rates, latency, and worker health across providers

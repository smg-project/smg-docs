# Admin API Reference

SMG provides administrative endpoints for managing tokenizers, workers, WASM modules, engine caches, and the tenant rate-limit policy, plus read-only model and server information, and a read of the [routing decisions](#routing-decisions) Grand Central keeps.

!!! tip "Related Documentation"
    For health probes, the full route list, and each route's auth tier, see [Gateway Extensions](extensions.md).

---

## Tokenizer Management

Manage tokenizers for text processing and tokenization.

!!! note "Authentication"
    These are control-plane routes. When control-plane auth is configured, use a control-plane credential: the `admin` role may use every method, the `user` role only `GET` and `HEAD`. Otherwise, use the shared `--api-key` if configured. With neither control-plane auth nor any API keys configured, the routes are open. Tenant keys never grant admin access; with only `--tenant-api-key` configured, every admin request gets `401`. See [Authentication](#authentication).

### Add Tokenizer

```
POST /v1/tokenizers
```

Adds a new tokenizer from a local path or HuggingFace model ID.

**Request Body:**
```json
{
  "name": "llama3-tokenizer",
  "source": "meta-llama/Meta-Llama-3-8B",
  "chat_template_path": "/path/to/template.jinja"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique tokenizer identifier |
| `source` | string | Yes | HuggingFace model ID or local path |
| `chat_template_path` | string | No | Path to custom Jinja2 chat template |

**Response:** `202 Accepted`
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "pending",
  "message": "Tokenizer 'llama3-tokenizer' registration job submitted. Loading from: meta-llama/Meta-Llama-3-8B"
}
```

Loading runs in the background. Poll [Get Tokenizer Status](#get-tokenizer-status) with the returned `id`.

**Response:** `400 Bad Request` when `name` or `source` is empty or only whitespace, refused before any job is queued:
```json
{
  "error": "A tokenizer name must not be empty",
  "code": "BAD_REQUEST"
}
```

**Response:** `409 Conflict` when a tokenizer with this `name` is already registered. The `error` message names the existing tokenizer's ID:
```json
{
  "error": "Tokenizer 'llama3-tokenizer' already exists with id 550e8400-e29b-41d4-a716-446655440000",
  "code": "TOKENIZER_ALREADY_EXISTS"
}
```

**Response:** `503 Service Unavailable` when the gateway's job queue is not running, or it does not accept the job because it is full or shutting down. The body is the same envelope, with code `SERVICE_UNAVAILABLE`.

---

### List Tokenizers

```
GET /v1/tokenizers
```

Returns all registered tokenizers.

**Response:** `200 OK`
```json
{
  "tokenizers": [
    {
      "id": "550e8400-e29b-41d4-a716-446655440000",
      "name": "llama3-tokenizer",
      "source": "meta-llama/Meta-Llama-3-8B",
      "vocab_size": 128256
    }
  ]
}
```

---

### Get Tokenizer

```
GET /v1/tokenizers/{tokenizer_id}
```

Returns details for a specific tokenizer. `{tokenizer_id}` is the tokenizer's ID or its name.

**Response:** `200 OK`
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "name": "llama3-tokenizer",
  "source": "meta-llama/Meta-Llama-3-8B",
  "vocab_size": 128256
}
```

**Response:** `404 Not Found`
```json
{
  "error": "Tokenizer 'llama3-tokenizer' not found",
  "code": "TOKENIZER_NOT_FOUND"
}
```

---

### Get Tokenizer Status

```
GET /v1/tokenizers/{tokenizer_id}/status
```

Returns the loading status of a tokenizer. A loaded tokenizer can be looked up by ID or name; a job that is still queued, loading, or failed only by the ID that [Add Tokenizer](#add-tokenizer) returned.

**Response:** `200 OK`
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "message": "Tokenizer 'llama3-tokenizer' is loaded and ready",
  "vocab_size": 128256
}
```

| Status | Description |
|--------|-------------|
| `pending` | Tokenizer loading queued |
| `processing` | Tokenizer currently loading |
| `completed` | Tokenizer ready for use |
| `failed` | Loading failed (see message) |

`vocab_size` is present only for `completed`. A `failed` status is kept for about five minutes. After that, and for an ID that SMG does not know:

**Response:** `404 Not Found`
```json
{
  "error": "Tokenizer '550e8400-e29b-41d4-a716-446655440000' not found and no pending job",
  "code": "TOKENIZER_NOT_FOUND"
}
```

---

### Remove Tokenizer

```
DELETE /v1/tokenizers/{tokenizer_id}
```

Removes a tokenizer. `{tokenizer_id}` is the tokenizer's ID or its name.

**Response:** `200 OK`
```json
{
  "success": true,
  "message": "Tokenizer 'llama3-tokenizer' removed successfully"
}
```

**Response:** `404 Not Found`
```json
{
  "error": "Tokenizer 'llama3-tokenizer' not found",
  "code": "TOKENIZER_NOT_FOUND"
}
```

---

## Worker Management

Register, inspect, update, and remove backend workers at runtime.

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/workers` | [Register a worker](#create-worker) |
| `GET` | `/workers` | [List workers](#list-workers), or [export them as a worker manifest](#export-a-worker-manifest) |
| `GET` | `/workers/{worker_id}` | [Get one worker and its job status](#get-worker) |
| `PATCH` | `/workers/{worker_id}` | [Change priority, cost, labels, API key, or health settings](#update-worker-partial) |
| `PUT` | `/workers/{worker_id}` | [Replace the spec and re-run registration](#replace-worker-full) |
| `DELETE` | `/workers/{worker_id}` | [Drain and remove a worker](#delete-worker) |

`worker_id` is the UUID that `POST /workers` returns. Changes are asynchronous: the gateway checks the request, queues a job, and answers `202 Accepted`. Follow the job with `GET /workers/{worker_id}`.

!!! note "Authentication"
    These are control-plane routes. With [control-plane auth](../../getting-started/control-plane-auth.md) configured, they need a valid credential (`401` without one) whose role allows the method: `admin` for every method, `user` for `GET` and `HEAD` only (`403` on the others). Otherwise they need `Authorization: Bearer <key>` with the gateway `--api-key`. Per-tenant keys are not accepted, so a gateway with tenant keys but no `--api-key` answers `401` to every call. With no keys configured at all, the routes are open.

### Create Worker

```
POST /workers
```

Registers a worker. The body is a [worker spec](#worker-spec); only `url` is required. The URL scheme selects the transport:

| Scheme | Transport | Backends |
|--------|-----------|----------|
| `http://`, `https://` | HTTP | SGLang, vLLM, or other OpenAI-compatible HTTP servers, and external providers. Hosts ending in `openai.com`, `anthropic.com`, `x.ai`, or `googleapis.com` register as external automatically. |
| `grpc://` | gRPC | SGLang, vLLM, TensorRT-LLM, TokenSpeed, or MLX gRPC servers. A `grpcs://` URL is refused at validation (`400`): the gateway dials gRPC workers without TLS and holds no certificate store — see [Gateway to gRPC Workers](../../getting-started/tls.md#gateway-to-grpc-workers) for encrypting this hop. See [gRPC Workers](../../getting-started/grpc-workers.md). |
| `ipc://<path>`, `tcp://<host>:<port>` | ZMQ | A vLLM, TokenSpeed, or SGLang engine core: `ipc://` for one on the same host, `tcp://` for engines on another host. See [ZMQ Workers](../../getting-started/zmq-workers.md). |

The scheme must be lowercase. Send the spec as JSON:

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -d @worker.json
```

=== "HTTP worker"

    ```json
    {
      "url": "http://gpu1:8000",
      "api_key": "worker-secret-key",
      "labels": {"region": "us-east"}
    }
    ```

    The gateway probes the worker, detects the engine, and reads the served model from it.

=== "gRPC worker"

    ```json
    {
      "url": "grpc://gpu2:50051",
      "runtime_type": "sglang",
      "models": [
        {
          "id": "meta-llama/Llama-3.1-8B-Instruct",
          "aliases": ["llama-3.1-8b"],
          "tool_parser": "json"
        }
      ]
    }
    ```

    An explicit `runtime_type` skips engine detection. The model card adds an alias and pins the tool-call parser for this model.

=== "ZMQ worker"

    ```json
    {
      "url": "ipc:///tmp/smg-zmq/engine-31000",
      "runtime_type": "vllm",
      "labels": {"model_path": "Qwen/Qwen3-8B"}
    }
    ```

    The gateway binds the sockets and the engine dials in. For this path the handshake listens on `tcp://127.0.0.1:22714`, a port derived from the `ipc://` path. A worker registered with a `tcp://<host>:<port>` URL serves engines on another host instead: that address itself is the handshake the engines dial, and the data-plane sockets are bound on ports of the same host — they carry no authentication, so keep such a worker on a trusted network. An engine core does not report a model name, so a ZMQ worker needs `models`, a model label such as `model_path` (which also locates the tokenizer), or a gateway started with `--model-path`. For a group of data-parallel engines or a fixed handshake address, see the ZMQ fields under [Worker Spec](#worker-spec).

=== "Overload and HTTP/2 overrides"

    ```json
    {
      "url": "http://gpu3:8000",
      "runtime_type": "vllm",
      "overload": {
        "waiting_requests": 32,
        "token_usage": 0.85
      },
      "http_pool": {
        "http2": true,
        "connect_timeout_secs": 5
      },
      "health": {
        "drain_settle_secs": 30
      }
    }
    ```

    This worker leaves routing while 32 or more requests wait in its queue or its KV cache is at least 85% used, instead of at the gateway's 8 requests and 80%, and even under `--disable-worker-overload-protection`. The gateway always speaks HTTP/2 (h2c) to it instead of negotiating the version, so registration fails if the worker only speaks HTTP/1.1. When deleted while `ready`, it drains for 30 seconds.

**Response:** `202 Accepted`, with a `Location` header equal to `location`.
```json
{
  "status": "accepted",
  "worker_id": "01997a4e-3c2b-7f1d-9a8e-2b6c4d5e7f80",
  "url": "http://gpu1:8000",
  "location": "/workers/01997a4e-3c2b-7f1d-9a8e-2b6c4d5e7f80",
  "message": "Worker addition queued for background processing"
}
```

`202` means the request passed the checks listed under [Worker Errors](#worker-errors). Probing, engine detection, and the remaining validation run in the background job; [Get Worker](#get-worker) shows how to follow it.

---

### Worker Spec

The body of `POST /workers` and `PUT /workers/{worker_id}`. Only `url` is required. The nested blocks (`health`, `overload`, `http_pool`, `resilience`) are partial: a field you leave out falls back to the gateway default. Unknown fields are ignored rather than rejected, so check the spelling. A known field with the wrong type, or an unknown enum value, is rejected with `400` in the control plane's `{"error", "code"}` envelope (see [Worker Errors](#worker-errors)).

**Identity and transport**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `url` | string | required | Worker address. The scheme selects the transport (see [Create Worker](#create-worker)). Each URL can be registered once. |
| `runtime_type` | string | `unspecified` | `sglang`, `vllm`, `trtllm`, `mlx`, `tokenspeed`, `generic` (an OpenAI-compatible HTTP server whose engine is unknown), or `external` (a third-party API, required for a provider behind a host the gateway does not recognize). `unspecified` detects the engine: over HTTP from `/v1/models`, `/version`, and `/server_info`, registering an unidentified OpenAI-compatible server as `generic`; over gRPC by trying `sglang`, `vllm`, `trtllm`, `tokenspeed`, then `mlx`. ZMQ workers default to `vllm`. Also accepted as `runtime`. |
| `worker_type` | string | `regular` | `regular`, `prefill`, `decode`, or `encode` (EPD encode worker). See [PD Disaggregation](../../concepts/routing/pd-disaggregation.md). |
| `api_key` | string | none | Key the gateway presents to the worker. Write-only: never returned. Workers added through the API do not inherit the gateway `--api-key`. Refused with `400` on a gRPC worker: a key needs authenticated TLS, and the gateway's gRPC channel speaks plain HTTP/2. For provider keys, see [External Providers](../../getting-started/external-providers.md). |

**Models and labels**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `models` | array | `[]` | Model cards the worker serves (fields below). A self-hosted worker uses the first card. With none, it takes the model the engine reports: the `served_model_name`, `model_id`, or `model_path` label, in that order. External workers ignore this field: the gateway lists the provider's models when it has a key (`api_key`, or the provider's `*_ADMIN_KEY` environment variable), and without one the worker accepts any model. |
| `labels` | object | `{}` | String-to-string metadata, merged over the labels the gateway discovers from the engine (your values win, at registration and when the gateway [re-reads the engine's labels](../../concepts/reliability/health-checks.md#labels-follow-the-engine)). Some keys have built-in meaning (see below). Keys under `smg.ai/discovery-` are reserved for [service discovery](../../concepts/architecture/service-discovery.md) and refused with `400`. |

Model card fields (`models[]`):

| Field | Description |
|-------|-------------|
| `id` | Model ID (required). |
| `aliases` | Other model names that route to this model. |
| `model_type` | Capabilities, any of `chat`, `completions`, `responses`, `embeddings`, `rerank`, `generate`, `vision`, `tools`, `reasoning`, `image_gen`, `audio`, `moderation`. Default: `["chat", "completions", "responses", "tools"]`. |
| `context_length` | Context window in tokens. |
| `chat_template` | Chat template path used when the gateway loads the tokenizer for a gRPC or ZMQ worker. |
| `tool_parser`, `reasoning_parser` | Parser names for this model on the gRPC path, read ahead of `--tool-call-parser` and `--reasoning-parser`: a [Symphony table's name or `hf`](../../concepts/architecture/grpc-pipeline.md#symphony-parsing). Any other name fails registration. |

Cards also accept `display_name`, `hf_model_type`, `architectures`, `provider`, `tokenizer_path`, `metadata`, `id2label`, and `num_labels`.

Labels with built-in meaning:

| Label | Effect |
|-------|--------|
| `realtime` | `"true"` (exactly) lets the worker serve the [Realtime API](openai.md#realtime-api). |
| `tool_parser`, `reasoning_parser` | Same as the model card fields, when the card does not set them. |
| `constrained_decoding` | When the gateway hands this worker's engine a grammar: `requested` (the default) only when the request asks for one, or `always` for an engine that takes a grammar on every turn — under [Symphony parsing](../../concepts/architecture/grpc-pipeline.md#symphony-parsing), a request that allows tool calls under `auto` then gets the table's structural tag for them. Any other value fails registration or the label update. gRPC engines can report the label themselves; a spec field of the same name takes the same values and wins over the label. |
| `max_num_seqs`, `max_running_requests` | The engine's running-request window, which the admission and capacity checks read; must be a positive count. A window set by hand becomes the worker's only window: a label under the other name is dropped. |
| `context_length`, `max_context_length`, `max_model_len`, `max_total_tokens`, `max_seq_len` | The model's context window, read into the model card when the card does not set `context_length`. The first of these labels that is present decides; a value that is not a positive integer leaves the card without a context window. A context window set by hand becomes the worker's only one: the family's labels under the other names are dropped. |
| `supports_vision` | `"true"` or `"false"` (exactly): whether the engine runs a vision encoder, read by the multimodal pipeline. gRPC engines report it themselves. |
| `served_model_name`, `model_id`, `model_path` | Model ID when `models` is empty, checked in this order. |
| `tokenizer_path`, `model_path` | Where the gateway loads the tokenizer for a gRPC or ZMQ worker, ahead of `--tokenizer-path` and `--model-path`. |
| `pairing_protocol` | Explicit PD pairing key: a prefill and a decode worker that both set it pair only when the values match. |
| `kv_connector`, `kv_role`, `kv_engine_id` | Moved into the spec fields of the same name at registration (a non-empty `kv_connector` or `kv_engine_id` field wins over the label). |

**Routing metadata**

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `priority` | integer | `50` | Stored and returned in responses. No built-in routing policy reads it. |
| `cost` | number | `1.0` | Stored and returned in responses. Must be a finite number above 0. No built-in routing policy reads it. |

**Health checks (`health`)**: per-worker overrides of the gateway health-check flags. See [Health Checks](../../concepts/reliability/health-checks.md).

| Field | Gateway default | Description |
|-------|-----------------|-------------|
| `timeout_secs` | `--health-check-timeout-secs` (5) | Probe timeout, also used for the registration probes. |
| `check_interval_secs` | `--health-check-interval-secs` (60) | Seconds between probes. |
| `success_threshold` | `--health-success-threshold` (2) | Consecutive successful probes before the worker becomes `ready`. |
| `failure_threshold` | `--health-failure-threshold` (3) | Consecutive failed probes before the worker leaves rotation. |
| `disable_health_check` | `--disable-health-check` (off); `true` for external workers | Skip probing: the worker is routable as soon as it registers. Ignored for ZMQ workers. |
| `drain_settle_secs` | `--drain-settle-secs` (5) | Seconds a `ready` worker stays `draining` when it is removed. `0` removes it immediately. |

**Overload thresholds (`overload`)**: self-hosted workers only. See [Overload Protection](../../concepts/reliability/overload-protection.md).

| Field | Type | Gateway default | Description |
|-------|------|-----------------|-------------|
| `waiting_requests` | integer, at least 1 | `--worker-overload-waiting-requests` (8) | Waiting requests, summed across DP ranks, at or above which the worker leaves routing. |
| `token_usage` | number in (0.0, 1.0] | `--worker-overload-token-usage` (0.8) | Mean KV-cache usage across DP ranks at or above which the worker leaves routing. |

Either field keeps overload protection on for this worker, even under `--disable-worker-overload-protection`; a field you leave out uses the gateway value. The worker returns to routing once a load report is below both thresholds. An out-of-range value fails registration. `PATCH` cannot change this block; use `PUT`.

**HTTP client (`http_pool`)**: applies to HTTP workers, including external providers; a ZMQ worker reads `timeout_secs` alone. See [Request Streaming](../../concepts/performance/request-streaming.md).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `http2` | boolean | `--upstream-http2` (off) | `true`: always speak HTTP/2 with prior knowledge (h2c on `http://`); registration fails if the worker only speaks HTTP/1.1. `false`: no HTTP/2 prior knowledge, so an `http://` worker stays on HTTP/1.1. Unset: under `--upstream-http2`, the gateway probes an `http://` worker with both versions and prefers HTTP/2; without the flag, an `http://` worker uses HTTP/1.1. Responses report the result as `http2`. |
| `pool_max_idle_per_host` | integer | `500` | Idle connections kept per host. |
| `pool_idle_timeout_secs` | integer | `--upstream-pool-idle-timeout-secs` (3) | How long an idle connection is kept. Keep it below the engine's keep-alive timeout; `0` keeps idle connections forever. |
| `timeout_secs` | integer | `--request-timeout-secs` (1800) | Per-request timeout, bounding each attempt from dispatch to the worker's last message. On a ZMQ worker it bounds each request over the worker's link the same way. |
| `connect_timeout_secs` | integer | `10` | Connection timeout. |

**Resilience (`resilience`)**: per-worker circuit-breaker settings. See [Circuit Breakers](../../concepts/reliability/circuit-breakers.md).

| Field | Type | Gateway default | Description |
|-------|------|-----------------|-------------|
| `cb_failure_threshold` | integer | `--cb-failure-threshold` (10) | Failures that open this worker's circuit. |
| `cb_success_threshold` | integer | `--cb-success-threshold` (3) | Successes in the half-open state that close it. |
| `cb_timeout_secs` | integer | `--cb-timeout-duration-secs` (60) | Seconds before an open circuit tries half-open. |
| `cb_window_secs` | integer | `--cb-window-duration-secs` (120) | While the circuit is closed, a failure more than this many seconds after the previous one starts the failure count anew. |
| `retryable_status_codes` | integer array | `[408, 429, 500, 502, 503, 504]` | Statuses counted as circuit-breaker failures. Replaces the default set; it does not change which responses are retried. |
| `capacity_status_codes` | integer array | `[429]` | Capacity-pushback statuses, which the circuit breaker never counts, as either failure or success. Replaces the default set. |

**ZMQ workers**: see [ZMQ Workers](../../getting-started/zmq-workers.md).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `dp_size` | integer | none | On a ZMQ worker, the number of data-parallel engines that dial into its one socket set. A value above 1 registers one routable worker per rank, at `<url>@<rank>`, all sharing the socket set; a prefill, decode, or encode worker instead keeps one grouped worker, with requests spread across the group's engines, when its role's `--<role>-dp-aware` flag is set to `false` (see [Rank Workers](../../getting-started/zmq-workers.md#rank-workers)). On other workers the gateway sets this field itself during data-parallel discovery. |
| `zmq_handshake_address` | string | derived | `tcp://` address the gateway binds for the engine handshake. The default is `tcp://127.0.0.1:<port>`, with the port (20000 to 29999) derived from the `ipc://` path. Set it for an engine that dials a fixed address, such as `tcp://127.0.0.1:30500`, TokenSpeed's default. A `tcp://` worker's URL is itself the handshake address, so this field is refused on it. |

Registration of a ZMQ worker fails when the runtime is not `vllm`, `tokenspeed`, or `sglang`; when `worker_type` is not `regular` — except on a TokenSpeed engine, whose wire carries the disaggregation rendezvous, so a TokenSpeed ZMQ worker serves every role; when no model ID is available; when the handshake address is not `tcp://` or is already claimed by another ZMQ worker; or when a `tcp://` URL is not `tcp://<host>:<port>` or names a wildcard host. Setting `zmq_handshake_address` on a non-ZMQ worker, or on a `tcp://` worker, also fails registration. Health checks stay on for ZMQ workers, because the probe is what reconnects a restarted engine.

**PD disaggregation and KV transfer**: see [PD Disaggregation](../../concepts/routing/pd-disaggregation.md).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `bootstrap_port` | integer | none | KV bootstrap port of a `prefill` or `encode` worker. The gRPC and vLLM Mooncake paths use `8998` when it is unset. |
| `kv_connector` | string | engine-reported | KV connector, such as `MooncakeConnector` or `NixlConnector`. Overrides the value a vLLM gRPC engine reports. |
| `kv_engine_id` | string | engine-reported | vLLM `kv_transfer_config.engine_id`, used for Mooncake PD. For gRPC prefill and decode workers, the gateway reads it from the engine again when the worker recovers from `failed` or `not_ready` (a restarted engine gets a new ID), and the engine's value wins. |

A worker keeps the spec it was registered with: `GET /workers` returns the nested blocks as they were given (an empty block is left out), and `api_key` is never returned.

The remaining spec fields:

- `provider`: checked against the provider routers compiled into the build (see `PROVIDER_NOT_COMPILED` under [Worker Errors](#worker-errors)) and kept on the worker's spec. For a provider behind a host the gateway does not recognize, set `runtime_type` to `external`.
- `kv_role`: the field wins over a `kv_role` label. vLLM gRPC engines report it themselves.
- `pairing_protocol`: the field wins over a `pairing_protocol` label (which `SMG_PAIRING_PROTOCOL` in a gRPC engine's environment also sets).
- `multimodal_tensor_transport` and `multimodal_shm_min_bytes`: consulted for the worker that runs the vision encoder (the encode worker in EPD); the gateway-wide `--multimodal-tensor-transport` and `--multimodal-shm-min-bytes` are the defaults (see [Multimodal](../../concepts/architecture/multimodal.md)).
- `load_monitor_interval_secs`: a worker group polls at the smallest value its workers set, `--load-monitor-interval` when none does, never under one second.
- `kv_block_size`: seeds the model's block size until the engine's KV event stream names it.
- The `resilience` retry fields (`max_retries`, `initial_backoff_ms`, `max_backoff_ms`, `backoff_multiplier`, `jitter_factor`, `disable_retry`) and `disable_circuit_breaker`: they build the worker's retry and circuit-breaker settings at registration, over the gateway-wide `--retry-*`, `--disable-retries`, and `--disable-circuit-breaker` flags.

Fields the gateway sets itself, accepted but not read from the spec:

- `connection_mode`: the URL scheme decides the transport, and responses report the result (`http`, `grpc`, or `zmq`).
- `max_connection_attempts`: not read; registration keeps probing until `--worker-startup-timeout-secs`. A worker from the command line is registered with ten times `--health-success-threshold` (`20` by default) and a worker from service discovery with twenty times (`40` by default), which responses show; a worker registered through this API echoes the value it was given.
- `dp_base_url`, `dp_rank`, and `dp_size` (except `dp_size` on ZMQ workers, which sets the engine count described above): the gateway sets them on the rank workers it registers for a data-parallel engine group.

---

### Worker Errors

Worker endpoints report errors as `{"error": "<message>", "code": "<CODE>"}`, not in the shape described under [Error Responses](#error-responses):

```json
{
  "error": "Invalid value for field 'worker_url': 10.0.0.5:8000 - URL must start with a lowercase http://, https://, grpc://, ipc://, or tcp:// scheme",
  "code": "BAD_REQUEST"
}
```

| Status | `code` | When |
|--------|--------|------|
| `400` | `BAD_REQUEST` | `worker_id` is not a UUID. The `url` is empty, does not start with a lowercase `http://`, `https://`, `grpc://`, `ipc://`, or `tcp://` scheme (`grpcs://` is refused by name), is not a valid URL or has no host, or is an `ipc://` URL without a path. The spec fails a field bound listed below. An `api_key` is set on a `grpc://` worker: a key needs authenticated TLS, and the gateway's gRPC channel speaks plain HTTP/2. A label key is under `smg.ai/discovery-`, the prefix reserved for [service discovery](../../concepts/architecture/service-discovery.md); the message names the label. A `PUT` changes the URL or targets a worker that belongs to a data-parallel group (registered as one worker per rank). A `GET /workers` query gives `format` or `origin` a value the route does not take. |
| `400` | `PROVIDER_NOT_COMPILED` | The spec targets a provider whose router is not compiled into this build. |
| `404` | `WORKER_NOT_FOUND` | No worker has this ID. |
| `409` | `WORKER_ALREADY_EXISTS` | `POST` for a URL that is already registered. The message names the existing ID. The same code answers a `POST` for a URL, or a `PUT` of a worker, whose removal is still draining: the message says to retry once `GET /workers/{id}` answers `404`, and a `Retry-After` header carries the drain window (a second at least). |
| `409` | `WORKER_CREATE_IN_PROGRESS` | `POST` for a URL, or `PATCH` of a worker, whose registration is still running. The message names the ID to poll. |
| `409` | `WORKER_DISCOVERY_OWNED` | `PUT`, or `PATCH` that includes `labels`, of a worker that [service discovery](../../concepts/architecture/service-discovery.md) registered, whatever else the body carries. The message names the owning provider: change the worker at its discovery source. |
| `409` | `WORKER_CONTROLLER_OWNED` | Any worker write (`POST`, `PUT`, `PATCH`, `DELETE`) on a gateway running under a [Grand Central controller](../grand-central-controller.md) (`--grand-central-address`): the controller owns the fleet, so register the worker there. |
| `500` | `INTERNAL_SERVER_ERROR` | The job queue is unavailable or full. |

The messages for `WORKER_ALREADY_EXISTS`, `WORKER_DISCOVERY_OWNED`, `PROVIDER_NOT_COMPILED`, and a `PATCH` refused with `WORKER_CREATE_IN_PROGRESS` name the worker's URL in the [masked form](#list-workers) that `GET /workers` returns, so these refusals repeat no credential. A `POST` refused with `WORKER_CREATE_IN_PROGRESS` can instead echo the URL as the request sent it.

The field bounds, checked before any job is queued: the URL is at most 2048 bytes, and neither it nor a model card's `id`, `tool_parser`, or `reasoning_parser` may contain a control character (the message names the field); at most 128 labels, each key 1 to 128 printable ASCII characters without spaces and each value at most 4096 bytes without control characters (a `PATCH` that adds keys may not leave the worker over the label cap; one that only rewrites keys the worker has passes, even on a worker over the cap through discovered labels); a label the routers read by shape holds that shape (`max_num_seqs`, `max_running_requests`, and `dp_size` a positive integer, `supports_vision` and `realtime` exactly `"true"` or `"false"`); `cost` is a finite number above 0; `kv_block_size` and `dp_size` are at least 1, and `dp_rank` needs `dp_size` and must be below it; `bootstrap_port` is a port from 1 to 65535; a `resilience` circuit-breaker field (`cb_failure_threshold`, `cb_success_threshold`, `cb_timeout_secs`, `cb_window_secs`) given as `0` is refused, even on a worker whose circuit breaker is disabled; and `health.check_interval_secs` and `health.timeout_secs` take at most thirty years.

A body that does not parse never reaches these checks; it is refused in the same envelope: `400` (`BAD_REQUEST`) for malformed JSON, a missing `Content-Type: application/json` header, a missing `url`, a wrong type, or an unknown value such as `"worker_type": "prefil"`; `413` (`PAYLOAD_TOO_LARGE`) for a body with no declared length that crosses `--max-payload-size` while it is read; and `415` (`UNSUPPORTED_MEDIA_TYPE`) for a body under a `Content-Encoding` other than `gzip` alone, which the gateway decodes as the body is read. A body whose declared `Content-Length` is over `--max-payload-size` never reaches these routes: the HTTP edge refuses it with `413` in the gateway [error envelope](#error-responses), code `request_body_too_large`. [Add Tokenizer](#add-tokenizer) and the [WASM routes](#wasm-module-management) refuse unparsable bodies the same way.

Other problems surface in the background job, after the `202`:

- `overload.waiting_requests` of `0`, or `overload.token_usage` outside (0.0, 1.0]
- the ZMQ constraints listed under [Worker Spec](#worker-spec)
- a `tool_parser` or `reasoning_parser` that names no Symphony table and is not `hf`
- a `constrained_decoding` label that names neither `requested` nor `always`
- a worker that never answers, or `http_pool.http2: true` for a worker that only speaks HTTP/1.1

---

### List Workers

```
GET /workers
GET /workers?model={model_id}
GET /workers?origin={local|discovery}
GET /workers?format=manifest
```

Returns every registered worker. Two parameters filter the list, and they combine:

- `model` keeps only workers that serve that model ID or alias; workers without a model list match any model.
- `origin` keeps only workers of one origin: `local`, registered by the startup flags or through this API, or `discovery`, registered and owned by a [service discovery](../../concepts/architecture/service-discovery.md) provider (Kubernetes, file, Slurm, or Consul).

`format=manifest` answers the resulting list as a [worker manifest](#export-a-worker-manifest) instead of the worker records below.

The `stats` counts cover the returned workers (`encode` workers are counted in `total` only). Workers whose registration job is still running are not listed.

**Response:** `200 OK` (abridged: discovered labels and card fields vary by engine)
```json
{
  "workers": [
    {
      "id": "01997a4e-3c2b-7f1d-9a8e-2b6c4d5e7f80",
      "model_id": "meta-llama/Llama-3.1-8B-Instruct",
      "url": "grpc://gpu2:50051",
      "models": [
        {
          "id": "meta-llama/Llama-3.1-8B-Instruct",
          "aliases": ["llama-3.1-8b"],
          "model_type": ["chat", "completions", "responses", "tools"],
          "context_length": 131072,
          "tool_parser": "json"
        }
      ],
      "worker_type": "regular",
      "connection_mode": "grpc",
      "runtime_type": "sglang",
      "labels": {
        "model_path": "meta-llama/Llama-3.1-8B-Instruct",
        "tp_size": "1"
      },
      "priority": 50,
      "cost": 1.0,
      "max_connection_attempts": 20,
      "is_healthy": true,
      "status": "ready",
      "load": 2,
      "http2": false
    }
  ],
  "total": 1,
  "stats": {
    "prefill_count": 0,
    "decode_count": 0,
    "regular_count": 1
  }
}
```

Each worker object carries its spec fields (never `api_key`) plus:

| Field | Description |
|-------|-------------|
| `id` | Worker UUID. |
| `model_id` | ID of the first model card. Absent for workers without a model list. |
| `is_healthy` | `true` when `status` is `ready`. |
| `status` | `pending` (registered, not yet proven healthy), `ready`, `not_ready` (failing probes, may recover), `failed`, or `draining` (being removed). Only `ready` workers receive traffic. |
| `load` | Requests the gateway has in flight to this worker. |
| `http2` | Whether the gateway speaks HTTP/2 to this worker. |
| `pd_pairing` | Prefill and decode workers only: the key used to pair them for KV transfer, either the explicit `pairing_protocol` or `runtime/transport/layout`. |
| `stalled` | Why the gateway's liveness tracker is keeping the worker out of routing (`unreachable` or `wedged`) while its health status stands; absent when the worker is routable. See [Overload Protection](../../concepts/reliability/overload-protection.md). |
| `engine_load` | The engine's last polled load report (per-DP-rank queue and KV-cache figures). Absent until the load monitor has polled the worker. |

A registered URL may carry a credential, so the worker records show each worker's address in masked form: anything in the URL's `user:password@` part is masked whole, and a query or fragment is cut. A worker registered as `http://user:secret@gpu1:8000` is listed as `http://***@gpu1:8000`; an address with none of these parts is returned byte for byte as registered, like the one in the example above. The rule covers `url` and, on data-parallel workers, `dp_base_url`; the rank suffix at the end of a data-parallel rank worker's URL (`...@0`, `...@1`) stays after the masked address. The same rule masks worker addresses in log lines; see [Worker Address Masking](../../getting-started/logging.md#worker-address-masking).

---

### Export a Worker Manifest

```
GET /workers?format=manifest
```

Answers the list — with any `model` and `origin` filter applied — as a worker manifest, the JSON that [file-based discovery](../../concepts/architecture/service-discovery.md#file-based-discovery) reads. A second gateway started with `--discovery-provider file` follows this gateway's fleet by reading the export from its `--discovery-file` path; write it there [through a rename](../../concepts/architecture/service-discovery.md#updating-the-manifest).

**Response:** `200 OK`
```json
{
  "version": 1,
  "workers": [
    {
      "url": "grpc://gpu2:50051",
      "worker_type": "regular",
      "model_id": "meta-llama/Llama-3.1-8B-Instruct"
    },
    {
      "url": "http://10.0.0.23:8001",
      "worker_type": "regular",
      "model_id": "meta-llama/Llama-3.1-8B-Instruct"
    }
  ],
  "warnings": [
    "http://10.0.0.23:8001: api_key not exported"
  ]
}
```

Each record carries `url` and `worker_type`, plus the [manifest fields](../../concepts/architecture/service-discovery.md#manifest-format) the worker has a value for: `model_id`, `kv_connector`, `kv_role`, `kv_engine_id`, and — on prefill and encode workers only — `bootstrap_port`. Nothing else of a [List Workers](#list-workers) record (health, status, load, labels, priority) is part of the manifest.

- **No `id` is written.** The reading gateway derives a stable identity from each address, so a fresh export of the same fleet does not re-register it.
- **No credential leaves the gateway.** A URL's `user:password@` part is removed — removed rather than masked, so the manifest holds the worker's real address, not a `***` placeholder — and a worker's `api_key` is dropped, since the manifest has no field for it. Each omission is one `warnings` line naming the worker. The array appears only when there is something to report, and a reading gateway accepts and ignores it.
- **A data-parallel group is one record**, at the base address the group was registered with, without rank suffixes.

Filtering the export narrows the manifest: `GET /workers?origin=local&format=manifest` exports only this gateway's own workers, so a fleet it discovered from another manifest is not re-published.

---

### Get Worker

```
GET /workers/{worker_id}
```

Returns one worker in the same shape as a `GET /workers` entry, with its addresses in the same [masked form](#list-workers). While a job for the worker is queued or running, or for about five minutes after one fails, the response also carries `job_status`. A job that succeeds clears it.

While `POST /workers` is still registering the worker, the response is a placeholder: only `id`, `url`, `status`, and `job_status` are meaningful, and the other fields hold defaults.

**Response:** `200 OK`
```json
{
  "id": "01997a4e-3c2b-7f1d-9a8e-2b6c4d5e7f80",
  "url": "grpc://gpu2:50051",
  "worker_type": "regular",
  "connection_mode": "http",
  "runtime_type": "unspecified",
  "priority": 50,
  "cost": 1.0,
  "max_connection_attempts": 20,
  "is_healthy": false,
  "status": "pending",
  "load": 0,
  "http2": false,
  "job_status": {
    "job_type": "AddWorker",
    "worker_url": "grpc://gpu2:50051",
    "status": "processing",
    "message": null,
    "timestamp": 1790250060
  }
}
```

| `job_status` field | Description |
|--------------------|-------------|
| `job_type` | `AddWorker` (create or replace), `UpdateWorker`, `RefreshWorkerLabels` (the gateway [re-reading the worker's engine labels](../../concepts/reliability/health-checks.md#labels-follow-the-engine) as it comes into service), or `RemoveWorker`. |
| `worker_url` | URL of the worker the job targets, in the same [masked form](#list-workers) as `url`. |
| `status` | `pending` (queued), `processing`, or `failed`. |
| `message` | Error text when `status` is `failed`; otherwise `null`. |
| `timestamp` | Unix time, in seconds, of the last status change. |

Registration keeps probing a worker that does not answer, every `--worker-startup-check-interval` seconds (default 30), until `--worker-startup-timeout-secs` (default 1800) runs out. If a `POST /workers` job fails, the gateway releases the reserved ID but keeps the failure: for about five minutes `GET /workers/{worker_id}` answers the placeholder with a `failed` `job_status` whose `message` carries the reason, and after that the ID answers `404`. A failed `PATCH`, `PUT`, or `DELETE` job leaves the worker in place with a `failed` `job_status`.

---

### Update Worker (partial)

```
PATCH /workers/{worker_id}
```

Changes a few fields in place. Omitted fields keep their current values. The worker keeps its status and connections, and nothing is probed again.

**Request Body:**
```json
{
  "priority": 75,
  "labels": {"tier": "gold"},
  "api_key": "new-api-key",
  "health": {"check_interval_secs": 15, "drain_settle_secs": 60}
}
```

| Field | Type | Description |
|-------|------|-------------|
| `priority` | integer | New priority. |
| `cost` | number | New cost. |
| `labels` | object | Merged into the current labels: listed keys are added or overwritten, and the rest are kept. `PATCH` cannot remove a label, with one exception: a window label set by hand becomes the worker's only window of its kind, so setting `max_num_seqs` or `max_running_requests` drops the running-request-window label under the other name, and setting a context-window label (`context_length`, `max_context_length`, `max_model_len`, `max_total_tokens`, `max_seq_len` — see [Worker Spec](#worker-spec)) drops the worker's labels under the family's other names. A key you set here stays yours: when the gateway later [re-reads the engine's labels](../../concepts/reliability/health-checks.md#labels-follow-the-engine), your value is kept even if the engine reports another. Keys under `smg.ai/discovery-` are reserved for service discovery and refused with `400`. |
| `api_key` | string | New worker API key, for key rotation. |
| `health` | object | Partial health overrides, merged into the worker's current settings: `timeout_secs`, `check_interval_secs`, `success_threshold`, `failure_threshold`, `disable_health_check`, `drain_settle_secs`. Setting `disable_health_check` to `true` makes the worker routable immediately. |

Any other field, such as `overload`, `http_pool`, `resilience`, or `models`, is ignored. Use `PUT` to change those.

A worker that [service discovery](../../concepts/architecture/service-discovery.md) registered takes its labels from its discovery source: a `PATCH` that includes `labels` is refused with `409` (`WORKER_DISCOVERY_OWNED`), whatever else the body carries, and the message names the owning provider — change the labels at the discovery source instead. The other fields (`priority`, `cost`, `api_key`, `health`), which no provider publishes, can still be patched on it.

A `PATCH` keeps the worker's circuit-breaker configuration and state: an open circuit stays open.

**Response:** `202 Accepted`
```json
{
  "status": "accepted",
  "worker_id": "01997a4e-3c2b-7f1d-9a8e-2b6c4d5e7f80",
  "message": "Worker update queued for background processing"
}
```

---

### Replace Worker (full)

```
PUT /workers/{worker_id}
```

Replaces the worker's spec and re-runs the full registration workflow (probe, engine detection, metadata discovery) under the same ID. The body is a complete [worker spec](#worker-spec). Fields you omit take their defaults rather than keeping their current values, so resend any `labels`, `overload`, or other settings you want to keep.

The `url` must equal the worker's URL exactly as it was registered: a URL that carried a credential, query, or fragment reads back [masked](#list-workers), and a `PUT` of that masked form is refused as a mismatch (the `400` message repeats neither URL). To move a worker, `DELETE` it and `POST` the new URL. `PUT` is refused with `400` when the worker belongs to a data-parallel group, because the group registers one worker per rank and one spec cannot express that; use `DELETE` and `POST` there too. A worker whose removal is still draining answers the `409` a `POST` of its URL gets, with a `Retry-After` header carrying the drain window. If the worker is deleted or replaced again before the job runs, the job fails rather than overwrite the newer state.

A worker that [service discovery](../../concepts/architecture/service-discovery.md) registered takes its whole spec from its discovery source: a `PUT` of it is refused with `409` (`WORKER_DISCOVERY_OWNED`), even when the body is the worker's own spec sent back unchanged, and the message names the owning provider. Change the worker at the discovery source instead.

**Response:** `202 Accepted`, with the same body as `PATCH`.

---

### Delete Worker

```
DELETE /workers/{worker_id}
```

Removes a worker. A `ready` worker first moves to `draining`: it receives no new requests, and the gateway waits `health.drain_settle_secs` (default `--drain-settle-secs`, 5 seconds) so in-flight requests can finish before it removes the worker. A worker in any other status is removed without waiting. While the worker drains, a `POST` of its URL or a `PUT` of its ID answers `409` with a `Retry-After` header (see [Worker Errors](#worker-errors)). Deleting a worker whose registration job is still running cancels the registration, and the ID then reads no job status.

A worker that [service discovery](../../concepts/architecture/service-discovery.md) registered can be deleted, but a later reconcile pass registers it again while its provider still publishes it; remove it at the discovery source to keep it gone.

**Response:** `202 Accepted`
```json
{
  "status": "accepted",
  "worker_id": "01997a4e-3c2b-7f1d-9a8e-2b6c4d5e7f80",
  "message": "Worker removal queued for background processing"
}
```

---

## Cache Management

Flush the engines' KV caches, and read the engine load the gateway has polled from its workers.

### Flush Cache

```text
POST /flush_cache
```

Asks every registered HTTP and gRPC worker, and every ZMQ worker whose engine wire carries control calls, to drop its KV prefix cache. The calls go out in parallel, and the response reports the outcome per worker. Requires admin [authentication](#authentication).

| Worker | How it is flushed |
|--------|-------------------|
| HTTP | `POST {worker_url}/flush_cache`, with the worker's API key (if it has one) as a bearer token and a 45-second timeout. Any non-2xx answer counts as a failure, so the engine must serve this route (SGLang's HTTP server does). |
| gRPC SGLang, TokenSpeed | `FlushCache` RPC. A TokenSpeed [EPD](../../concepts/routing/pd-disaggregation.md#epd-encode-prefill-decode) encode worker runs the vision tower only, with no KV cache to flush: it refuses the call and is reported under `failed` (`UNIMPLEMENTED`). |
| gRPC vLLM | `FlushCache` RPC. Needs `smg-grpc-servicer` 0.12.0 or later; older servicers answer `UNIMPLEMENTED`. Resets vLLM's local prefix cache without preempting running requests or clearing connector caches. The gateway makes a single attempt, so a reset that vLLM refuses while requests are in flight is reported under `failed`. |
| gRPC TRT-LLM, MLX | Not supported: reported under `failed` (`UNIMPLEMENTED`). |
| ZMQ | An SGLang engine core, or a TokenSpeed one whose wire declares control calls, takes the flush over its ZMQ wire and is counted under `total_grpc_workers`. A vLLM engine core's wire carries no control calls: the worker is skipped and counted in `total_zmq_workers_skipped`. |

The fan-out does not filter by runtime: external-provider workers registered over HTTP receive the `POST` too, and appear under `failed` if they reject it. The endpoint only calls the workers; it does not reset the gateway's own cache-aware routing state.

**Response:** `200 OK` when every worker that was called succeeds (or there was nothing to call), `206 Partial Content` when at least one fails, including when all of them fail.

```json
{
  "status": "success",
  "message": "Successfully flushed cache on all 3 workers",
  "workers_flushed": 3,
  "total_http_workers": 2,
  "total_grpc_workers": 1,
  "total_zmq_workers_skipped": 0,
  "total_workers": 3
}
```

On a partial failure, `status` is `"partial_success"` and two more fields list the outcome, `successful` (worker URLs) and `failed` (`{worker, error}` entries):

```json
{
  "status": "partial_success",
  "message": "Cache flush: 2 succeeded, 1 failed (1 ZMQ workers skipped: no cache-flush RPC)",
  "workers_flushed": 2,
  "total_http_workers": 2,
  "total_grpc_workers": 1,
  "total_zmq_workers_skipped": 1,
  "total_workers": 4,
  "successful": ["http://gpu1:8000", "grpc://gpu3:50051"],
  "failed": [
    {
      "worker": "http://gpu2:8000",
      "error": "flush_cache failed for worker http://gpu2:8000/flush_cache: HTTP 500 Internal Server Error"
    }
  ]
}
```

| Field | Description |
|-------|-------------|
| `status` | `success` or `partial_success` |
| `message` | Human-readable summary |
| `workers_flushed` | Workers that confirmed the flush |
| `total_http_workers`, `total_grpc_workers` | Registered workers by transport; `total_grpc_workers` includes the ZMQ workers whose wire takes the flush |
| `total_zmq_workers_skipped` | ZMQ workers that were not called, because their wire has no cache-flush call |
| `total_workers` | All registered workers (HTTP + gRPC + ZMQ) |
| `successful`, `failed` | Present only when at least one worker failed |

---

### Get Loads

```text
GET /loads
GET /get_loads
```

Returns the engine load the gateway's load monitor last collected: one entry per worker per DP rank, plus a fleet-wide `aggregate`. The body uses the same schema engines report on `/v1/loads`, with every entry tagged by `worker` and `worker_type`.

The response is built from the monitor's cached snapshot, the same numbers the routing policies act on, so no request reaches a worker. Values can be up to one poll interval old (`--load-monitor-interval`, 10 seconds by default). Serving from the cache is also what makes the route safe to poll from another SMG gateway that registers this one as a worker.

- **Auth**: `/loads` is a public route, served without auth like `/health`. `/get_loads` is a deprecated alias that stays on the control-plane tier and requires [authentication](#authentication); as a `GET`, the `user` role may call it under control-plane auth.
- **Filter**: `?model=<model_id>` limits the response to workers serving that model.
- **Missing workers**: workers without a current report (not `Ready` yet, no load source, or a failed last poll) are left out rather than reported as idle. Before the first poll, `loads` is empty and `aggregate` is absent.

**Response:** `200 OK`
```json
{
  "timestamp": "2026-09-24T18:20:11.482913+00:00",
  "version": "smg-1.16.0",
  "dp_rank_count": 2,
  "loads": [
    {
      "worker": "http://gpu1:8000",
      "worker_type": "regular",
      "dp_rank": 0,
      "num_running_reqs": 12,
      "num_waiting_reqs": 3,
      "num_waiting_uncached_tokens": 5120,
      "num_total_reqs": 15,
      "num_used_tokens": 48000,
      "max_total_num_tokens": 131072,
      "token_usage": 0.37,
      "gen_throughput": 1850.5,
      "cache_hit_rate": 0.62,
      "utilization": 0.41,
      "max_running_requests": 256
    },
    {
      "worker": "http://gpu2:8000",
      "worker_type": "regular",
      "dp_rank": 0,
      "num_running_reqs": 9,
      "num_waiting_reqs": 0,
      "num_waiting_uncached_tokens": 0,
      "num_total_reqs": 9,
      "num_used_tokens": 30000,
      "max_total_num_tokens": 131072,
      "token_usage": 0.23,
      "gen_throughput": 1420.0,
      "cache_hit_rate": 0.55,
      "utilization": 0.3,
      "max_running_requests": 256
    }
  ],
  "aggregate": {
    "total_running_reqs": 21,
    "total_waiting_reqs": 3,
    "total_reqs": 24,
    "avg_token_usage": 0.3,
    "avg_throughput": 1635.25,
    "avg_utilization": 0.355
  }
}
```

| Field | Description |
|-------|-------------|
| `timestamp` | When the gateway built this response (RFC 3339) |
| `version` | `smg-` followed by the gateway version |
| `dp_rank_count` | Number of entries in `loads`, across the whole fleet |
| `loads[].worker`, `loads[].worker_type` | The worker's masked URL (see below) and its type (`regular`, `prefill`, `decode`, or `encode`) |
| `loads[].dp_rank` | DP rank within that worker |
| `loads[].num_running_reqs`, `num_waiting_reqs`, `num_total_reqs` | Requests running, queued, and both |
| `loads[].num_waiting_uncached_tokens` | Queued tokens not served from the prefix cache (`0` when the engine does not report it) |
| `loads[].num_used_tokens`, `max_total_num_tokens` | KV tokens in use and KV capacity (`0` for workers read from Prometheus `/metrics`) |
| `loads[].token_usage` | KV token usage ratio, 0.0 to 1.0 |
| `loads[].gen_throughput`, `cache_hit_rate`, `utilization`, `max_running_requests` | As reported by the engine |
| `loads[].memory`, `loads[].queues` | Optional sections, present when the engine reports them: `memory` (`weight_gb`, `kv_cache_gb`, `graph_gb`, `token_capacity`) and `queues` (`waiting`, `grammar`, `paused`, `retracted`) |
| `loads[].active_token_usage`, `num_resident_tokens`, `prefill_throughput` | Optional per-rank fields, present when the engine reports them: the non-evictable share of KV usage (excluding reclaimable prefix cache), the context tokens (prompt plus committed output) of every request the rank holds, and the uncached input tokens processed per second of active prefill |
| `loads[].kv_transfer_latency_ms`, `kv_transfer_speed_gb_s`, `prefill_queue_reqs`, `decode_queue_reqs`, `disagg_mode` | Optional prefill/decode disaggregation fields, present when the engine reports them |
| `loads[].values` | Values the engine reports by name, each `{name, unit, value}` with an optional `age_ms` (the age of the value's sample in milliseconds); at most 64 entries per rank. Present when the engine reports any |
| `aggregate` | Fleet roll-up across all entries: `total_running_reqs`, `total_waiting_reqs`, and `total_reqs` are sums; `avg_token_usage`, `avg_throughput`, and `avg_utilization` are means |

`/loads` is public and a worker's registered URL may carry a credential, so `worker` is the URL in masked form: anything in the URL's `user:password@` part is masked whole, and a query or fragment is cut. A worker registered as `http://user:secret@gpu1:8000` appears as `http://***@gpu1:8000`; a URL with none of these parts appears exactly as registered, like the two in the example above. The same rule masks worker addresses in log lines; see [Worker Address Masking](../../getting-started/logging.md#worker-address-masking).

The same per-worker report appears as `engine_load` on `GET /workers` and `GET /workers/{worker_id}`. It is unrelated to their `load` field, which counts requests the gateway has in flight to the worker. [Overload Protection](../../concepts/reliability/overload-protection.md) explains where each backend's report comes from.

On a gateway running under a [Grand Central controller](../grand-central-controller.md) (`--grand-central-address`), `/loads` and `/get_loads` answer `409` with the code `LOADS_CONTROLLER_OWNED` in the worker routes' `{"error", "code"}` envelope: such a gateway follows the controller's worker list and polls no worker's load.

---

## Routing Decisions

```text
GET /policy/explain/{request_id}
```

Returns the newest routing decision [Grand Central](../../concepts/routing/load-balancing.md#grand-central) kept of the request `{request_id}` names: the worker the policy picked — for a PD pair, the prefill with its decode beside it — or the shed that refused the request, with the decision's trace. It is a control-plane route, and a read, so with control-plane auth configured the `user` role may call it too (see [Authentication](#authentication)).

Grand Central keeps decisions only under a policy document that sets `explain.sample`. The ten presets and the document the routing flags mean leave it at `0`, so reading decisions back takes a [supplied document](../../concepts/routing/load-balancing.md#supplying-a-document) that turns it on:

```yaml
explain:
  sample: 1
```

With `sample: N`, each deciding thread keeps every Nth pick or shed it counts, in one ring of 1,024 records per document: `1` keeps every decision, and older records leave the ring as newer ones land. Keeping a sample changes no placement. What is kept is a single request's decision and a pair's first decision; an encode request's decision and a decode decided again (under `plans.pd-pair.decode: after-prefill`) are in no record. A [shadow profile](../../concepts/routing/load-balancing.md#shadow-profiles)'s decision is in no record either: what a single's shadow said stands as its record's `shadow` verdict, and what a pair's shadows said only in the [shadow metric](../metrics.md#smg_policy_shadow_decisions_total). A document put in force later starts with an empty ring.

**The id a decision is kept under.** A request whose body states a [`rid`](../../concepts/routing/sticky-sessions.md#body-rid-lineage) is kept under that id when the gateway read the body. Any other request is kept under the request ID the gateway used for it: the value its response's `x-request-id` header shows, whether received or generated (see [Request ID Propagation](../../getting-started/logging.md#request-id-propagation)). A body `rid` wins — the record then answers the `rid` alone, not the `x-request-id` value. A request the HTTP router [streams to the worker unparsed](../../concepts/performance/request-streaming.md) states no body id, so it reads back by its `x-request-id` value.

A prefill/decode pair's decision is kept under the same id a single request's is, on the HTTP and gRPC pair routes alike: the body's `rid` whole, not the routing key that `--routing-key-override` pins the pair by (the `rid` with its lineage suffixes stripped).

The id is looked up exactly as the path gives it, and of the records one id names, the newest answers — a retry's new decision counts toward the sample on its own, so under `sample: 1` a request that was retried onto another worker reads back with the worker that served it.

**Response:** `200 OK` with the kept decision. The example is abridged: `decision` also carries the engine's `trace` of the pick — the deciding profile's position, the survivor count, the top-scored rows, and the draw's seed — left as the engine wrote it.

```json
{
  "generation": "1",
  "binding": 0,
  "decision": {
    "pick": {
      "targets": [
        {
          "id": "6049822201906252198",
          "dp_rank": 0,
          "url": "http://gpu1:8000"
        }
      ]
    }
  },
  "at_unix_micros": "1790250060123456",
  "plan_name": "single",
  "profile_name": "round_robin",
  "picker_name": "round-robin",
  "filter_names": ["healthy", "not-overloaded", "not-tried"],
  "scorer_names": []
}
```

| Field | Description |
|-------|-------------|
| `decision` | A `pick` with its ordered `targets`, or a `shed` with its `reason` (a `SHED_REASON_*` word), the stage that left nothing (`emptied_by`), its retry advice (`retry_after_secs`, `wait_allowed`), and for a pair the `side` the refusal names — plus the decision's `trace`. A pair's first decision names one target, the prefill, with its decode written beside it in the target's `pair` (`decode_id`, `decode_dp_rank`, `decode_url`). |
| `generation` | The policy document generation the decision ran under. 64-bit numbers — this, a worker's `id`, the trace's seed, and `at_unix_micros` — are decimal strings. |
| `binding` | The position of the document binding the decision ran under; left out where none matched. |
| `at_unix_micros` | When the decision was made, in microseconds since the Unix epoch. |
| `plan_name`, `profile_name`, `picker_name`, `filter_names`, `scorer_names` | The binding's plan (`single`, `pd-pair`, or `epd`) and the names of the profile that decided and of its stages. Present while the engine still runs the record's generation; left out otherwise. |
| `shadow` | What the binding's [shadow profile](../../concepts/routing/load-balancing.md#shadow-profiles) said beside a single request's decision — `agreed`, `other-target`, `other-outcome`, or `skipped` — where one was due; a pair's record carries no verdict. |

Each worker in the answer carries the engine's id for it and, beside it (`url`, `decode_url`), its address: the registered URL in the same [masked form](#list-workers) as `GET /workers`, read from the worker registry as the route answers, so a worker that has left the registry since the decision is written with its id and no address. The record holds nothing of the request itself: no prompt, header, routing value, session key, or credential, and not even the id it is kept under.

**Response:** `404 Not Found` when the id finds no record, in the control plane's `{"error", "code"}` envelope with the reason:

```json
{
  "error": "The policy spec keeps no sample: it sets no explain.sample",
  "code": "EXPLAIN_SAMPLE_OFF"
}
```

| `code` | When |
|--------|------|
| `GRAND_CENTRAL_OFF` | Grand Central is not running on this gateway: the classic policies place its requests, and they keep no decision. |
| `EXPLAIN_SAMPLE_OFF` | The policy document in force sets no `explain.sample`. |
| `DECISION_NOT_KEPT` | A sample is kept, but no record answers this id: the request was not one of the sample, stated another id or none, or its record has left the ring. On a gateway under a [Grand Central controller](../grand-central-controller.md), the message adds that the controller's own Explain call answers for requests the controller placed, and ends with the gateway name this gateway states to its controller. |

---

## Model Information

Query model and server information. These are public routes and need no authentication; only the `include_external=true` opt-in on List Models requires a gateway key.

### List Models

```
GET /v1/models
```

Returns the models that the registered self-hosted workers serve, read from the gateway's worker registry rather than from the workers. A caller that sends its own provider key gets the model list of its API family's external providers instead, fetched with that key — the Anthropic providers for a request carrying `anthropic-version`, the OpenAI-compatible ones otherwise; a gateway key (`--api-key` or `--tenant-api-key`) is never forwarded to a provider.

With `include_external=true` and a gateway key, the list also carries the external workers' registration-time model cards, with no request to any provider; any other credential, or none, gets `403` `external_inventory_requires_gateway_key`.

A request carrying an `anthropic-version` header gets the list, and its errors, in the Anthropic Messages shape. See [List Models](openai.md#list-models) for the details.

**Response:** `200 OK`
```json
{
  "object": "list",
  "data": [
    {
      "id": "meta-llama/Llama-3.1-8B-Instruct",
      "object": "model",
      "created": 0,
      "owned_by": "self_hosted"
    }
  ]
}
```

`created` is always `0`. With no self-hosted model to list, the route answers `503` in the gateway's [error envelope](#error-responses) with the code `no_models_available`. Under `include_external=true`, only a gateway with no registered worker at all answers `503`; with at least one worker registered, the route answers `200` with an empty `data` even when there is no model card to list.

---

### Retrieve Model

```
GET /v1/models/{model}
```

Returns one model's card from the self-hosted inventory, in the same shape as a [List Models](#list-models) entry (the Anthropic model object under an `anthropic-version` header).

`{model}` takes the whole rest of the path, so an ID with a slash in it works raw or percent-encoded, and an alias (a `--model-alias` name or a model card `aliases` entry) resolves to its canonical model. An unknown ID answers `404` `model_not_found` in the caller's error envelope. See [Retrieve Model](openai.md#retrieve-model) for the details.

---

### Get Model Info

```
GET /get_model_info
```

Forwards the request to the first healthy regular HTTP worker (the first healthy prefill worker in HTTP PD mode) and returns that worker's answer. In both modes the worker's status and body pass through unchanged, and its response headers are forwarded — an error status and its `Retry-After` included. SGLang serves this route, and its answer includes fields such as `model_path`, `tokenizer_path`, and `is_generation`. An engine without the route, such as vLLM, answers `404`.

The gateway answers in its own [error envelope](#error-responses) only when it does not relay a worker answer. With no healthy worker to ask, the route answers `503` (`no_workers`; `no_prefill_servers` in PD mode). A failed send answers `502`, and a timed-out send answers `504` — including when the request's own timeout (`--request-timeout-secs` or the worker's `timeout_secs`) runs out. A worker body over `--max-payload-size` answers `502` (`upstream_response_too_large`), and a body cut short in transit answers `502` (in PD mode, a request timeout mid-read answers `504` instead).

!!! note "gRPC and ZMQ workers"
    The gRPC router, which also serves ZMQ workers, does not implement this
    route and answers `501 Not Implemented`. For gRPC workers, the gateway
    calls the backend's `GetModelInfo` RPC at worker registration — and again
    each time the worker [comes into service](../../concepts/reliability/health-checks.md#labels-follow-the-engine),
    so a restarted engine's answer replaces the old one — and surfaces the
    result as worker labels (`model_path`, `served_model_name`, `vocab_size`,
    `max_context_length`, ...) in [`GET /workers`](#list-workers).

---

### Get Server Info

```
GET /get_server_info
```

Forwards the request the same way as [Get Model Info](#get-model-info) and returns the worker's answer. SGLang returns its server arguments together with scheduler state and its `version`.

!!! note "gRPC and ZMQ workers"
    The gRPC router answers `501 Not Implemented`. For gRPC workers, the
    gateway calls the backend's `GetServerInfo` RPC at worker registration —
    and again each time the worker [comes into service](../../concepts/reliability/health-checks.md#labels-follow-the-engine) —
    and surfaces a curated subset of `server_args` (`tp_size`, `dp_size`,
    `max_total_tokens`, `version`, ...) as worker labels in
    [`GET /workers`](#list-workers). Live scheduler state (running and
    waiting requests, KV utilization) is served by [`GET /loads`](#get-loads)
    instead.

---

## WASM Module Management

Manage WebAssembly plugins. Modules are registered from files on the gateway host; the request body contains descriptors with paths, not binary payloads.

A module's `file_path` must be an absolute path ending in `.wasm`, with no `.` or `..` components. Paths under `/etc/`, `/proc/`, `/sys/`, `/dev/`, `/boot/`, `/root/`, `/var/log/`, or `/var/run/` are refused, and after symlinks are resolved the target is checked again: it must be a `.wasm` file outside those directories. See [WASM Plugins](../../concepts/extensibility/wasm-plugins.md#security-model) for the full security model.

These routes need `--enable-wasm`. Without it, each answers `503 Service Unavailable`. A request these routes refuse answers in the same `{"error": "<message>", "code": "<CODE>"}` envelope as the [worker endpoints](#worker-errors); only a load's per-module results use their own `add_result` shape.

### Add WASM Module

```
POST /wasm
```

Registers one or more WASM modules. The gateway computes each file's SHA-256 hash at registration and refuses a module whose hash is already registered.

**Request Body:** JSON `WasmModuleAddRequest`
```json
{
  "modules": [
    {
      "name": "custom-middleware",
      "file_path": "/opt/smg/wasm/custom-middleware.wasm",
      "module_type": "Middleware",
      "attach_points": [
        {"Middleware": "OnRequest"},
        {"Middleware": "OnResponse"}
      ]
    }
  ]
}
```

The only supported `module_type` is `Middleware`. Valid `Middleware` attach points are `OnRequest`, `OnResponse`, and `OnError`, but `OnError` modules never run: the middleware calls only `OnRequest` and `OnResponse` modules, and skips `OnResponse` for streaming responses.

**Response:** `200 OK` when every module was added. The response body echoes every requested module with an `add_result` field indicating success (carrying the assigned UUID) or failure (carrying the error message). Each requested module gets its own UUID, so two modules with the same `name` in one request get distinct UUIDs.

The gateway loads the modules one at a time, waiting up to 300 seconds for each; one module's failure does not stop the remaining modules. A module that loaded stays registered even when the request answers a failure status, so check each `add_result` rather than the status alone.

Each failure's status depends on its cause, and the response carries the highest status among the failures, so a request with one module refused by a full queue (`503`) beside one that failed to load (`400`) answers `503`:

| Status | When |
|--------|------|
| `400 Bad Request` | The module's load job ran and failed; the `add_result` error is the module's own failure reason |
| `503 Service Unavailable` | The job queue took no job for the module (full, or shutting down) |
| `504 Gateway Timeout` | The load did not finish within the 300-second wait. The job keeps running and may still register the module, so the `add_result` error names the UUID a late registration carries; re-read [`GET /wasm`](#list-wasm-modules) to see whether the module appeared |

The response to a fully successful request:

```json
{
  "modules": [
    {
      "name": "custom-middleware",
      "file_path": "/opt/smg/wasm/custom-middleware.wasm",
      "module_type": "Middleware",
      "attach_points": [
        {"Middleware": "OnRequest"},
        {"Middleware": "OnResponse"}
      ],
      "add_result": {
        "Success": "550e8400-e29b-41d4-a716-446655440000"
      }
    }
  ]
}
```

A request refused before any module is loaded answers in the `{"error", "code"}` envelope instead of the module list: `400` (`BAD_REQUEST`) for a body the type does not take, `413` (`PAYLOAD_TOO_LARGE`) for a body over `--max-payload-size`, `503` (`SERVICE_UNAVAILABLE`) when the gateway runs without `--enable-wasm` or the job queue is not up.

---

### List WASM Modules

```
GET /wasm
```

Returns all registered WASM modules together with aggregate execution metrics.

**Response:** `200 OK`
```json
{
  "modules": [
    {
      "module_uuid": "550e8400-e29b-41d4-a716-446655440000",
      "module_meta": {
        "name": "custom-middleware",
        "file_path": "/opt/smg/wasm/custom-middleware.wasm",
        "sha256_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "size_bytes": 65536,
        "created_at": "2024-01-15T12:00:00.000000000Z",
        "last_accessed_at": "2024-01-15T12:05:00.000000000Z",
        "access_count": 40,
        "attach_points": [
          {"Middleware": "OnRequest"}
        ]
      }
    }
  ],
  "metrics": {
    "total_executions": 40,
    "successful_executions": 40,
    "failed_executions": 0,
    "total_execution_time_ms": 120,
    "max_execution_time_ms": 8,
    "average_execution_time_ms": 3.0
  }
}
```

`metrics` covers every module. `average_execution_time_ms` is `total_execution_time_ms` divided by `total_executions`, and is left out until a module has run.

If the module table cannot be read, the route answers `500` (`INTERNAL_SERVER_ERROR`) in the `{"error", "code"}` envelope.

---

### Remove WASM Module

```
DELETE /wasm/{module_uuid}
```

Removes a WASM module. On success the body is a plain text status message, not JSON.

**Response:** `200 OK`
```
Module removed successfully
```

The removal runs as a gateway job, waited on for up to 60 seconds. A failure answers in the `{"error", "code"}` envelope:

| Status | `code` | When |
|--------|--------|------|
| `400` | `BAD_REQUEST` | `module_uuid` is not a UUID; the error names the value |
| `404` | `WASM_MODULE_NOT_FOUND` | No module has this UUID |
| `409` | `CONFLICT` | Another caller is already waiting on a job for this module; the job runs once and its outcome goes to that caller. The error names the module UUID: `A job for <uuid> is in flight; wait for its outcome` |
| `503` | `SERVICE_UNAVAILABLE` | The gateway runs without `--enable-wasm`, the job queue is not up, or the queue took no job (full, or shutting down) |
| `504` | `GATEWAY_TIMEOUT` | The removal did not finish within the 60-second wait. The job keeps running and may still complete; re-read [`GET /wasm`](#list-wasm-modules) to see whether the module is gone |
| `500` | `INTERNAL_SERVER_ERROR` | The removal job ran and failed, or the module table could not be read |

---

## Diagnostics

These routes read the gateway process itself rather than its workers. All three are control-plane routes ([authentication](#authentication)); [`GET /config`](#effective-configuration) is stricter: it exists only with control-plane auth configured, and the `admin` role alone may read it.

### In-flight Requests

```text
GET /inflight
```

Lists the HTTP requests this gateway process is serving at the moment of the call: every request that has entered the metrics layer and whose response body has not ended yet, so a streamed answer counts until its last byte, and the `/inflight` call itself is one of them. An upgraded connection (the realtime WebSocket) leaves the list once its upgrade response is sent; those connections are drained separately. The ids are the process's own sequence numbers, not the `x-request-id` values of the request-id layer; `instance_id` is a UUIDv7 generated at startup, so two gateways behind one load balancer answer with different ids.

**Response:** `200 OK`

```json
{
  "instance_id": "01999c2e-9c3a-7c4e-8d5f-0f1a2b3c4d5e",
  "request_ids": [1842, 1845, 1846]
}
```

| Field | Description |
|-------|-------------|
| `instance_id` | This process's id, generated at startup |
| `request_ids` | The sequence numbers of the requests in flight, in no particular order |

The count behind this list is the `smg_http_connections_active` gauge; the ages of the requests in it feed `smg_http_inflight_request_age_count`.

---

### Heap Profile

```text
POST /heap_profile
```

Asks this process's allocator for a heap profile (jemalloc `prof.dump`) written under the directory `--jemalloc-prof-dir` names, and answers the file's path. It needs a gateway built with the `jemalloc-profiling` feature and started with profiling on (`_RJEM_MALLOC_CONF=prof:true,prof_active:true,lg_prof_sample:19`); the file reads with `jeprof`. The route exists on every build, so a client learns why a dump is unavailable rather than meeting a `404` for the route.

**Response:** `200 OK` with the file written. The name carries the UTC second, the process id and a per-process sequence number, so two dumps in one second are two files.

```json
{
  "path": "/var/lib/smg/heap/smg-heap-20261024T191500Z-12345-0.heap",
  "prof_active": true
}
```

`prof_active` is jemalloc's sampling state at the dump; a profile taken while sampling is off holds nothing.

Anything else answers with the gateway [error envelope](#error-responses), `code` saying which precondition is missing:

| Status | `code` | When |
|--------|--------|------|
| `501` | `heap_profile_not_built` | The binary was built without the `jemalloc-profiling` feature |
| `404` | `heap_profile_dir_not_configured` | `--jemalloc-prof-dir` is not set |
| `409` | `heap_profile_inactive` | The process runs without `prof:true` in `_RJEM_MALLOC_CONF` |
| `500` | `heap_profile_dump_failed` | The directory could not be created, or jemalloc refused the dump |

On a build that can dump with `--jemalloc-prof-dir` set, every attempt that reaches the allocator increments `smg_allocator_prof_dumps_total{outcome="ok"|"error"}`.

---

### Effective Configuration

```text
GET /config
```

Returns this gateway process's effective configuration with every secret redacted: what is actually in force after flags, defaults, and key-file reloads, read from the gateway instead of its command line.

The route is mounted only when [control-plane auth](../../getting-started/control-plane-auth.md) is configured (`--control-plane-api-keys` or `--control-plane-api-keys-file`, or `--jwt-issuer` with `--jwt-audience`). Without it the path does not exist and answers `404` like any unknown path — there is no `--api-key` fallback. The startup log's `GATED CONTROL-PLANE ROUTES` record says whether the route is mounted and, on a start that leaves it off, names the flags that mount it.

Because the view names every worker and store address, the read is kept to the `admin` role: a `user` credential gets `403` (`Admin role required for this control plane operation`) just as for a mutation, and the denial is written to the [audit log](../../getting-started/control-plane-auth.md#audit-logging) like any control-plane denial. With `--admin-port` set, the route answers on the admin listener like the other control-plane routes.

**Response:** `200 OK` with three parts. The example below is abridged — a real `config` carries every configuration field:

```json
{
  "build": {
    "version": "1.16.0",
    "git_commit": "25c21070",
    "git_branch": "main",
    "git_status": "clean",
    "build_time": "2026-11-10T04:21:07Z",
    "build_mode": "release",
    "target": "x86_64-unknown-linux-gnu",
    "rustc": "rustc 1.91.0"
  },
  "secret_sources": {
    "api_key": "env",
    "tenant_api_keys": { "source": "file", "entries": 2 },
    "control_plane_api_keys": { "source": "file", "entries": 3 },
    "postgres_db_url": "flag",
    "redis_url": null
  },
  "config": {
    "mode": {
      "type": "regular",
      "worker_urls": ["http://***@gpu1:8000"]
    },
    "host": "0.0.0.0",
    "port": 30000,
    "api_key": "a1b2c3d4e5f60718",
    "tenant_api_keys": [
      { "tenant_id": "team-red", "fingerprint": "0f1e2d3c4b5a6978" }
    ],
    "postgres": {
      "db_url": "postgres://smg:****@db:5432/smg",
      "pool_max": 4
    },
    "ca_certificates": 1
  }
}
```

| Part | Contents |
|------|----------|
| `build` | The binary that answers: its `version`, `git_commit`, `git_branch`, `git_status`, `build_time`, `build_mode`, `target` triple, and `rustc` version |
| `secret_sources` | Where this start read each secret — `flag` (the command line), `env`, `file`, or `launcher` (a value passed by the launcher that started the gateway) — and `null` for a secret that was not given. The values are never here. The tenant and control-plane key sets are objects with the `source` and the number of `entries` in force |
| `config` | Every configuration field, as the gateway serializes it, with the secret-bearing fields rewritten as below |

How `config` rewrites each secret-bearing field:

| Field | In the view |
|-------|-------------|
| `api_key` | The key's fingerprint — the first 16 hex digits of its SHA-256, the same value the access log's optional `key_id` field records — or `null` with no key |
| `tenant_api_keys` | One `{tenant_id, fingerprint}` entry per key |
| `mode` | The configured routing mode, with any credentials in a worker URL masked whole: `http://user:secret@gpu1:8000` becomes `http://***@gpu1:8000` |
| `postgres`, `redis` | The store configuration with its URL's password masked (`****`), in the userinfo and in a `password` query parameter alike |
| `oracle` | The store configuration without its `password` field |
| `ca_certificates` | The number of configured CA certificates, not their bytes |

The key fingerprints and entry counts name the keys currently in force: after a reload of the key files ([`POST /secrets/reload`](#key-reload)), the view names the reloaded keys, not the start's. TLS private keys and the MCP configuration are never serialized into the view, and a configuration field not classified as safe to show is left out rather than passed through.

---

## Key Reload

```text
POST /secrets/reload
```

Reads the API key files this start read its keys from — the files behind `--api-key-file`, `--tenant-api-keys-file`, and `--control-plane-api-keys-file`, or the environment variables naming those files — by the same rules and parsers as at startup, and puts each rotated key set in force in one swap, without a restart. Requests already in flight finish under the keys they were admitted with; every request after the swap is checked against the new set.

A key given as a flag or environment value is not re-read: a reload keeps it and rebuilds the key set from that fixed part and the files' keys. See [Key Rotation](../../concepts/security/authentication.md#key-rotation) for the rotation workflow and for `--secrets-auto-reload`, which watches the key files and runs this same reload when one changes.

Like [`GET /config`](#effective-configuration), the route is mounted only when [control-plane auth](../../getting-started/control-plane-auth.md) is configured: without it the path answers `404` on every listener, with no `--api-key` fallback. As a mutation it is kept to the `admin` role — a `user` credential gets `403` — and with `--admin-port` set it answers on the admin listener like the other control-plane routes. The [audit log](../../getting-started/control-plane-auth.md#audit-logging)'s outcome line for a successful reload names `resource` `secrets`; no key value reaches the log.

**Response:** `200 OK` with the files read — in the order `api-key-file`, `tenant-api-keys-file`, `control-plane-api-keys-file`, listing only the files this start read — and whether each key set changed:

```json
{
  "files": [
    { "setting": "api-key-file", "path": "/etc/smg/keys/api-key", "entries": 1 },
    { "setting": "control-plane-api-keys-file", "path": "/etc/smg/keys/control-plane", "entries": 3 }
  ],
  "serving_changed": true,
  "control_plane_changed": false
}
```

| Field | Description |
|-------|-------------|
| `files` | One entry per key file read: the `setting` the file serves (the file flag's name), its `path`, and how many `entries` it holds (always 1 for the shared key's file) |
| `serving_changed` | Whether the serving keys in force changed: a shared or tenant key added, removed, or moved to another tenant |
| `control_plane_changed` | Whether the control-plane keys in force changed |

A reload that cannot be applied changes nothing:

| Status | When | Body |
|--------|------|------|
| `409` | No key was read from a file at this start — any keys in use came as flag or environment values — so there is nothing to reload | Plain text: `No key was read from a file at start; nothing to reload` |
| `422` | A file cannot be used: unreadable, unparsable, or holding a key set the startup rules refuse, such as an empty file, an unknown role, or a key value used twice | `{"error": "<message>"}` naming the setting and the file path, never a key value. Every key in force stands, the other files' keys included: a reload applies wholly or not at all |

After a reload, [`GET /config`](#effective-configuration) names the keys now in force by fingerprint and entry count. The reload changes the keys the gateway accepts from clients; the shared `--api-key` value it sends upstream as its workers' key keeps the start's value until a restart.

---

## Tenant Rate-Limit Policy

```text
GET /rate-limits/tenants
PUT /rate-limits/tenants
```

Reads and replaces the [tenant rate-limit policy](../tenant-rate-limiting.md) of a running gateway. The document is the policy in the same shape as the `--tenant-rate-limit-config` YAML file, carried as JSON; a replacement takes effect immediately, without a restart.

Like [`GET /config`](#effective-configuration), both methods are mounted only when [control-plane auth](../../getting-started/control-plane-auth.md) is configured: without it the path answers `404` on every listener, with no `--api-key` fallback. The read is kept to the `admin` role — the other admin-only read — so a `user` credential gets `403` even for `GET`. With `--admin-port` set, the routes answer on the admin listener like the other control-plane routes.

On a gateway running without `--tenant-rate-limit-enabled` there is no document, and both methods answer `409` with code `RATE_LIMITER_DISABLED`; a gateway whose rate-limit backend holds no document answers `409` with code `POLICY_NOT_REPLACEABLE`.

### Read the Policy Document

```text
GET /rate-limits/tenants
```

Returns the document in force and the record of its application. The start's file is revision `1` under the principal `startup`; every applied write is the next revision under the control-plane principal that wrote it. The response carries the `etag` in the `ETag` header and the `revision` in `x-smg-config-revision`.

**Response:** `200 OK`

```json
{
  "document": {
    "default_policy": {
      "tokens_per_minute": 100000,
      "requests_per_minute": 600,
      "model_rules": []
    },
    "tenants": [
      {
        "tenant_key": "auth:team-red",
        "tokens_per_minute": 500000,
        "requests_per_minute": 3000,
        "model_rules": []
      }
    ]
  },
  "revision": 1,
  "etag": "\"6a1fc0…9e3\"",
  "applied_at": "2026-11-13T08:15:00Z",
  "principal": "startup"
}
```

| Field | Description |
|-------|-------------|
| `document` | The policy in force: `default_policy` and `tenants`, exactly the [YAML file's fields](../tenant-rate-limiting.md#yaml-configuration) as JSON. The default policy carries no `tenant_key` |
| `revision` | `1` for the start's file, one more per applied write |
| `etag` | The quoted SHA-256 of `document` as JSON — the `ETag` header's value, and what a write's `If-Match` must carry |
| `applied_at` | When this revision was put in force (RFC 3339) |
| `principal` | Who put it in force: a control-plane principal, or `startup` for the start's file |

### Replace the Policy Document

```text
PUT /rate-limits/tenants
PUT /rate-limits/tenants?dry_run=true
```

Replaces the document against the ETag read: read the document, then send the whole new document as the JSON body with `If-Match: <etag>`. The gateway checks the body exactly as the start checks its file — every [validation rule](../tenant-rate-limiting.md#validation), including the `--trust-tenant-header` requirement for `header:` keys — and on success puts it in force as the next revision under the calling principal. One write runs at a time, from the ETag check to the swap.

The `If-Match` precondition is what makes concurrent writes safe: a write against an ETag that is no longer the live revision's is refused with `412`, so two operators racing on the same revision cannot silently overwrite each other — the loser re-reads and writes against the new revision. `If-Match: *` would match any revision, which is no protection, so it counts as missing (`428`).

**`?dry_run=true`** runs every check — the `If-Match` precondition included — and applies nothing: the response reports what the document would change, with `"applied": false`, the live revision, and the `summary` and `changes` of the document given — no `buckets`. `dry_run` is the only query key the route accepts: a misspelt key (`dryRun`, `dry-run`) is refused with `400` naming it rather than ignored, so a write meant as a dry run never applies the document it meant to preview.

**Request body:** the whole document, as in the `GET` response's `document` field.

**Response:** `200 OK` — the revision in force after the call (the new one; on a dry run, the live one), its `etag` and `revision` repeated in the `ETag` and `x-smg-config-revision` headers:

```json
{
  "applied": true,
  "revision": 2,
  "etag": "\"93ccd1…40b\"",
  "applied_at": "2026-11-13T09:02:41Z",
  "principal": "ops-admin",
  "summary": {
    "tenants": 2,
    "model_rules": 3,
    "default_tokens_per_minute": 100000,
    "default_requests_per_minute": 600
  },
  "changes": {
    "tenants_added": ["auth:team-blue"],
    "tenants_removed": [],
    "tenants_changed": ["auth:team-red"],
    "default_changed": false
  },
  "buckets": { "kept": 4, "replaced": 2, "dropped": 1 }
}
```

| Field | Description |
|-------|-------------|
| `applied` | `false` on a dry run: nothing was swapped and the live revision stands |
| `revision`, `etag`, `applied_at`, `principal` | The revision in force after the call, as in the `GET` response |
| `summary` | The shape of the document given: its number of `tenants` entries, its model rules counted across every policy (the default's included), and the default policy's two limits |
| `changes` | What the document changes against the revision it was checked against: the tenant keys added, removed (those tenants fall to the default policy), and changed, and whether `default_policy` differs |
| `buckets` | What the application did to the live buckets; absent on a dry run. `kept`: buckets whose limits stand, kept with their fill. `replaced`: buckets re-created at new limits with their spending carried over. `dropped`: buckets of a scope the document no longer names (a model rule that is gone) |

An applied write forgives no tokens already spent: a tenant mid-minute cannot get a fresh budget out of a policy write, and reservations in flight settle against the buckets that replaced theirs.

**Errors**, in the control plane's `{"error", "code"}` envelope:

| Status | `code` | When |
|--------|--------|------|
| `400` | `INVALID_DOCUMENT` | The document fails the checks the start applies to its file; the error names the failure (a duplicate `tenant_key`, a `header:` key without `--trust-tenant-header`, a non-canonical key, and so on) |
| `400` | `BAD_REQUEST` | The body is not the document — broken JSON, an unknown field, a wrong type, a missing `Content-Type: application/json` — or the query string does not parse or names a key other than `dry_run` |
| `413` | `PAYLOAD_TOO_LARGE` | The body exceeds `--max-payload-size` |
| `409` | `RATE_LIMITER_DISABLED` | The gateway runs without a tenant rate limiter; there is no document |
| `409` | `POLICY_NOT_REPLACEABLE` | The rate-limit backend in use holds no document and takes no new policy while running |
| `412` | `PRECONDITION_FAILED` | `If-Match` names another revision; the message names the revision in force, and the live `ETag` and `x-smg-config-revision` are in the headers |
| `428` | `PRECONDITION_REQUIRED` | `If-Match` is missing or `*` — read the document first. The live `ETag` and revision are in the headers |

An applied write is recorded in the [audit log](../../getting-started/control-plane-auth.md#audit-logging) with resource `rate-limits/tenants`; a dry run names no resource.

!!! warning "The revision lives in this gateway's memory"
    A write replaces the policy of the gateway process it was sent to, and nothing else. The gateway never writes the document back to the `--tenant-rate-limit-config` file: a restart reads the start's file again, as revision `1` under `startup`, and other gateway instances each hold a document of their own. To make a change durable or fleet-wide, update the file (and roll it out), or send the write to every instance.

---

## Error Responses

The admin endpoints do not share one error format. The body depends on the part of SMG that rejects the request:

| Source | Status | Body |
|--------|--------|------|
| Control-plane auth | `401`, `403` | Plain text, such as `Missing or invalid Authorization header`, `Invalid authentication token`, or `Admin role required for this control plane operation`. A `401` carries `WWW-Authenticate: Bearer realm="control-plane"` |
| `--api-key` auth, when control-plane auth is not configured | `401` | The gateway error envelope below, with the code `invalid_api_key`, under a `WWW-Authenticate: Bearer realm="data-plane"` challenge |
| The HTTP edge, when the declared `Content-Length` is over `--max-payload-size` | `413` | The gateway error envelope below, with the code `request_body_too_large` |
| A management request body that does not parse — the [worker](#worker-errors), [tokenizer](#tokenizer-management), [WASM](#wasm-module-management), profiling, `/parse/*`, and [tenant rate-limit policy](#tenant-rate-limit-policy) routes alike | `400`, `413`, `415` | `{"error": "<message>", "code": "<CODE>"}` — [Worker Errors](#worker-errors) says when each status answers |
| [Worker endpoints](#worker-errors) | `400`, `404`, `409`, `500` | `{"error": "<message>", "code": "<CODE>"}` |
| [Tokenizer endpoints](#tokenizer-management) | `400`, `404`, `409`, `503` | `{"error": "<message>", "code": "<CODE>"}` — `BAD_REQUEST` (an empty `name` or `source`), `TOKENIZER_NOT_FOUND`, `TOKENIZER_ALREADY_EXISTS`, or `SERVICE_UNAVAILABLE` |
| [Tenant rate-limit policy](#tenant-rate-limit-policy) | `400`, `409`, `412`, `413`, `428` | `{"error": "<message>", "code": "<CODE>"}` — see [its status table](#replace-the-policy-document) |
| [Routing decisions](#routing-decisions) | `404` | `{"error": "<message>", "code": "<CODE>"}` — `GRAND_CENTRAL_OFF`, `EXPLAIN_SAMPLE_OFF`, or `DECISION_NOT_KEPT` |
| [Key reload](#key-reload) | `409`, `422` | `409` plain text (no key came from a file, nothing to reload); `422` `{"error": "<message>"}` naming the setting and path of the file it refused, never a key value |
| `/parse/function_call`, `/parse/reasoning` | `400` | `{"error": "<message>", "success": false}` from the handler; a body that does not parse answers in the `{"error", "code"}` envelope like the other management routes |
| [Add WASM Module](#add-wasm-module), when a module failed | `400`, `503`, or `504` — the highest status among the modules' failures | The module list, with `"add_result": {"Error": "<message>"}` on each module that failed |
| Every other refusal from the [WASM routes](#wasm-module-management), including any of them without `--enable-wasm` | `400`, `404`, `409`, `500`, `503`, `504` | `{"error": "<message>", "code": "<CODE>"}` |
| The gateway itself, on forwarded routes such as `/get_model_info` | `502`, `503`, `504` | The gateway error envelope below: no healthy worker to ask, a failed transport to the worker, or a worker body over `--max-payload-size`. A worker's own error status is relayed with the worker's body and headers, not in this envelope |

Errors that the gateway generates itself, for example when no worker is available, use this envelope and repeat `code` in the `X-SMG-Error-Code` response header:

```json
{
  "error": {
    "type": "server_error",
    "code": "no_workers",
    "message": "No workers are available",
    "param": null
  }
}
```

`type` is the public API's vocabulary (`invalid_request_error` for a 4xx, `permission_error` for a 403, `rate_limit_error` for a 429, `server_error` for a 5xx), and `param` is always `null`. The inference endpoints use the same envelope; see [Error Responses](openai.md#error-responses) in the OpenAI-compatible API reference.

---

## Authentication

The tokenizer, worker, WASM, cache flush, [routing-decision](#routing-decisions), [diagnostics](#diagnostics), [key reload](#key-reload), [tenant rate-limit policy](#tenant-rate-limit-policy), and deprecated `/get_loads` endpoints on this page are control-plane routes. Send the credential as `Authorization: Bearer <token>`:

1. **With [control-plane auth](../../getting-started/control-plane-auth.md) configured** (`--control-plane-api-keys`, `--control-plane-api-keys-file`, or `--jwt-issuer` with `--jwt-audience`): a control-plane API key or JWT. A missing or invalid credential gets `401`. The `admin` role may use every method; the `user` role may use only `GET` and `HEAD`, and any other method answers it with `403`. The shared `--api-key` is not accepted.
2. **Without it**: the shared `--api-key`. Per-tenant `--tenant-api-key` keys are rejected, so a gateway with tenant keys but no `--api-key` answers `401` to every call. With no keys configured at all, the routes are open.

[`GET /config`](#effective-configuration), [`POST /secrets/reload`](#key-reload), and the [tenant rate-limit policy routes](#tenant-rate-limit-policy) are the exception: without control-plane auth none of them is mounted at all — the paths answer `404` rather than falling back to the shared `--api-key`. Among them, the reads `GET /config` and `GET /rate-limits/tenants` are also kept to the `admin` role, so a `user` credential gets `403` even for `GET`.

Public endpoints need no authentication: the health probes, `/loads`, `/engine_metrics`, and the [Model Information](#model-information) routes. See [Auth Model](extensions.md#auth-model) for every route's tier.

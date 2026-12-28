---
title: Metrics Reference
---

# Metrics Reference

Complete reference for the Prometheus metrics SMG exports. Metrics are grouped by layer, from the gateway's own runtime through HTTP, routing, workers, discovery, and MCP, followed by groups that belong to specific features: routing policies, the priority scheduler, the RL control plane, and the HA mesh. The worker-side servicer's own families (`smg_servicer_*`) are on the [Servicer Metrics Reference](servicer-metrics.md).

A series appears on `/metrics` only after the first event that records it, and several groups exist only when the feature that produces them is enabled. Each entry says when it is emitted.

The gateway publishes the overload-shed, retry, and circuit-breaker transition families at zero before their first event — the overload and retry families at gateway start-up, each worker's breaker transitions when the worker is registered — so `absent()` alerts stay quiet on a healthy process and `increase()` catches the first event after a restart. Their entries below list the exact series.

---

## Metrics Endpoint

Metrics are served at `GET /metrics` on a dedicated listener, `--prometheus-host`:`--prometheus-port`. The port defaults to `29000` and the host to the unspecified address of `--host`'s family (`::` for an IPv6 `--host`, `0.0.0.0` otherwise):

```bash
curl http://localhost:29000/metrics
```

Configure via CLI:

```bash
smg launch --prometheus-port 29000 --prometheus-host 0.0.0.0
```

- The port must be at least `1`. Configuration validation rejects `--prometheus-port 0` at startup with `Port must be > 0 (0 would request an unstable OS-ephemeral port)`.
- Each listener (`--port`, `--prometheus-port`, `--health-check-port`, `--admin-port`, `--mesh-port`) needs its own port.
- The listener binds at startup and logs `Metrics server listening on <address> (/metrics)`. If the port is already taken, startup fails with `failed to bind metrics server on <address>` instead of continuing without metrics.
- `--prometheus-duration-buckets` changes the buckets of the latency histograms (see [Histogram Buckets](#histogram-buckets)).

### Engine Metrics Passthrough

`GET /engine_metrics` returns the HTTP workers' own Prometheus metrics in a single exposition. It is served on the main API listener (`--host`:`--port`, default port `30000`), not on the metrics port, and like `/health` it requires no API key.

```bash
curl http://localhost:30000/engine_metrics
```

- SMG fetches `<worker URL>/metrics` from every registered HTTP worker, once per base URL (data-parallel ranks that share a URL are scraped once), and adds a `worker_addr` label to every sample. The label holds the worker's base URL with any credential masked: `http://user:secret@gpu1:8000` appears as `http://***@gpu1:8000`.
- Metric names, HELP text, and label values are passed through unchanged, colons included (`vllm:num_requests_running`, `sglang:...`), so queries written against an engine's own `/metrics` work against the gateway.
- gRPC and ZMQ workers are not scraped: their base URL points at a gRPC listener or a ZMQ socket, not an HTTP server. Each such address is named in a comment line of the answer instead, for example `# not scraped: grpc://engine-a:50051 (grpc worker): /engine_metrics aggregates the HTTP workers' /metrics`; collect those engines' metrics by scraping their own metrics listeners directly. A fleet whose registered workers are all gRPC or ZMQ answers `200` with the comment lines alone, starting `# no HTTP worker registered`.
- An HTTP worker whose scrape fails or returns a non-success status is left out: the failure is logged as a warning and a comment line (`# not scraped: <address>: GET /metrics failed`) names its masked address. The endpoint returns `500` with a plain-text reason only when no worker at all is registered (`No available workers`), when HTTP workers are registered and every scrape fails (`All backend requests failed`), or when the scraped metrics cannot be merged into one exposition (`Failed to aggregate metrics: ...`).
- Registrations of the same host and port under different credentials share one `worker_addr` and are scraped as one address: SMG tries them in the order of their URLs and moves to the next only on a `401` or `403`, so a registration with stale credentials never hides one that works. Any other failure closes the address: the registrations share the host, so the next one would fail the same way. A comment line in the answer reports which registration answered, which one's failure closed the address, or that none answered.

---

## Label Cardinality

Labels whose values a client can influence are bounded, so unexpected input cannot create an unbounded number of series:

| Label | Bound |
|-------|-------|
| `path` (HTTP metrics) | The matched route template, for example `/v1/responses/{response_id}`. Requests that match no route get a bare `404` from a fallback outside the metrics layer and are not recorded. |
| `method` (HTTP metrics) | `GET`, `POST`, `PUT`, `DELETE`, `PATCH`, `HEAD`, `OPTIONS`; any other method is `OTHER`. |
| `model` | A model the gateway does not serve is reported as `other` before the value reaches the interner. Served names (aliases included) are interned: the first 1,024 distinct values keep their own series, every later new value and any value longer than 256 bytes is reported as `other`. |
| `tool_name` (MCP metrics) | Same interning rule as `model`: 1,024 distinct values and 256 bytes per value, then `other`. |
| `tenant` (priority scheduler) | The first N distinct tenant keys keep their own series, where N is `--priority-scheduler-tenant-metric-top-n` (default 32); every later one is reported as `other`. |
| `op` (RL control plane) | A fixed list of engine control operations; any other path is `other`. |

The `model`, `tool_name`, and `tenant` caps never evict a value once it is admitted, so the set of series stops growing at the cap instead of churning. The priority scheduler's `tenant` label appears on `smg_scheduler_clamp_total` and `smg_scheduler_unknown_priority_value_total`; see the [Priority Scheduler Reference](priority-scheduler.md#metrics). Worker URLs (`worker`), status codes, and gateway error codes come from the gateway itself and are not capped.

### Removed workers

When a worker is removed, every series carrying its `worker` label — `smg_worker_*`, `smg_engine_*`, and every other family with that label — is dropped from `/metrics` with the registration. The scrape does not grow with pod churn, and every per-worker series in it belongs to a currently registered worker, so sums and counts over these series need no filter to exclude removed workers. Writes that race the removal (a late health check, a late request outcome) are discarded. If the same address is registered again, its series start over: gauges are republished with the new worker's state and counters restart from zero.

A worker that stays registered keeps its series through status changes. Its `smg_engine_*` gauges are set to the `-1` sentinel while it is out of `Ready`, so filter those with `>= 0` when you aggregate them (see [Engine Load Metrics](#engine-load-metrics)).

---

## Layer 0: Runtime Metrics

Health of the gateway process itself: the Tokio async runtime that serves requests, and the memory allocator.

### Tokio Runtime Metrics

A background task started with the metrics server observes the runtime that serves requests. An event-loop canary sleeps for 10 ms in a loop and records how late it wakes up; a sampler reads the runtime's counters every second.

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_tokio_event_loop_delay_seconds` | Histogram | None | How late the 10 ms canary sleep woke up |
| `smg_tokio_event_loop_stalls_total` | Counter | None | Canary wake-ups more than 5 ms late |
| `smg_tokio_global_queue_depth` | Gauge | None | Tasks waiting in the runtime's global queue |
| `smg_tokio_alive_tasks` | Gauge | None | Tasks spawned and not yet completed |
| `smg_tokio_workers` | Gauge | None | Runtime worker threads (see `--runtime-worker-threads`) |
| `smg_tokio_worker_busy_ratio` | Gauge | `worker` | Fraction of the last sampling interval each worker thread was busy (0.0-1.0) |
| `smg_tokio_worker_parks_total` | Counter | `worker` | Times each worker thread parked (went idle) |

`worker` is the runtime worker index (`0`, `1`, ...). The delay histogram has its own buckets: `0, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0` seconds.

A stall means every task on the runtime, including accept loops, health checks, and streaming responses, was delayed by at least the measured drift, so a rising stall rate separates "gateway starved" from "backend slow". Busy ratios near 1.0 together with a growing global queue mean the runtime is saturated; a near-zero park rate while busy means sustained overload rather than bursts.

```promql
# Event-loop stalls per second
rate(smg_tokio_event_loop_stalls_total[5m])

# P99 event-loop wake delay
histogram_quantile(0.99, sum by (le) (rate(smg_tokio_event_loop_delay_seconds_bucket[5m])))

# Mean worker-thread utilization
avg(smg_tokio_worker_busy_ratio)
```

### Allocator Metrics

SMG uses jemalloc as its global allocator and exports jemalloc's own accounting, refreshed every 60 seconds by a dedicated thread. The `smg` binary and the Python package both export these gauges: they use jemalloc and build with the `jemalloc-stats` feature, which is on by default. Builds for musl or MSVC targets use the system allocator and do not export them.

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_allocator_allocated_bytes` | Gauge | None | Bytes in live Rust allocations |
| `smg_allocator_active_bytes` | Gauge | None | Bytes in active pages |
| `smg_allocator_resident_bytes` | Gauge | None | Upper bound on resident bytes of the jemalloc heap |
| `smg_allocator_metadata_bytes` | Gauge | None | jemalloc metadata bytes |

Resident bytes that grow while allocated bytes stay flat point at memory the allocator retains; allocated bytes that grow with them point at data the gateway itself holds. The gauges cover only Rust allocations made through SMG's jemalloc instance: memory allocated by the Python interpreter or by bundled C libraries is not included.

```promql
# Memory the allocator holds beyond live allocations
smg_allocator_resident_bytes - smg_allocator_allocated_bytes
```

#### `smg_allocator_prof_dumps_total`

Heap profile dumps asked of `POST /heap_profile`, by outcome (`ok`, `error`). Unlike the gauges above, which need only the default-on `jemalloc-stats` feature, this counter exists only on a build with the `jemalloc-profiling` feature, which is off by default. On such a build both outcome series are published at zero; on any other build the family is absent and `POST /heap_profile` answers `501`.

| Type | Labels |
|------|--------|
| Counter | `outcome` |

---

### Log Writer Metrics

#### `smg_log_dropped_lines`

Log lines the lossy writer queue dropped since the process started, by sink (`smg-log-stdout`, `smg-log-file`). Published together with the warning that reports the lines dropped since the last report.

| Type | Labels |
|------|--------|
| Gauge | `sink` |

---

## Layer 1: HTTP Metrics

Metrics for requests arriving at the gateway's main listener. Probes served on the dedicated `--health-check-port` listener bypass this layer.

### `smg_http_requests_total`

HTTP requests received, counted when the request arrives.

| Type | Labels |
|------|--------|
| Counter | `method`, `path` |

```promql
# Request rate by endpoint
sum by (path) (rate(smg_http_requests_total[5m]))

# Total request rate
sum(rate(smg_http_requests_total[5m]))
```

---

### `smg_http_request_duration_seconds`

Time from receiving the request until the response head is returned. For a streaming response this does not include the time spent streaming the body.

| Type | Labels |
|------|--------|
| Histogram | `method`, `path` |

```promql
# P99 latency by endpoint
histogram_quantile(0.99, sum by (path, le) (rate(smg_http_request_duration_seconds_bucket[5m])))

# Average latency
sum(rate(smg_http_request_duration_seconds_sum[5m])) / sum(rate(smg_http_request_duration_seconds_count[5m]))
```

---

### `smg_http_responses_total`

HTTP responses by path, status code, and gateway error code.

A request is counted once, when its outcome is known: the response's status once the body has gone out in full (at its last frame, or once its bytes add up to the length the response declared), or `499` — nginx's "client closed request" — when the client disconnected first, before the response was produced or while its body was still streaming. The rare request the server itself dropped unanswered, such as on a handler panic or a forced shutdown, is counted as a `499` too.

| Type | Labels |
|------|--------|
| Counter | `path`, `status_code`, `error_code` |

`error_code` is the code carried by error responses the gateway generates (for example `admission_queue_full` or `worker_overload_protection_shed`); it is empty for other responses. The `499` samples carry `client_closed_request`. A response whose body failed after its head went out is counted with the head's status and `stream_error`, unless the head already carried a gateway error code, which is kept.

```promql
# Error rate (5xx responses)
sum(rate(smg_http_responses_total{status_code=~"5.."}[5m])) / sum(rate(smg_http_responses_total[5m]))

# Success rate
sum(rate(smg_http_responses_total{status_code="200"}[5m])) / sum(rate(smg_http_responses_total[5m]))

# Success rate for /v1/responses
sum(rate(smg_http_responses_total{path="/v1/responses",status_code=~"2.."}[5m]))
/
sum(rate(smg_http_responses_total{path="/v1/responses"}[5m]))

# Gateway-generated errors by code
sum by (error_code) (rate(smg_http_responses_total{error_code!=""}[5m]))

# Clients disconnecting before their response completed
sum by (path) (rate(smg_http_responses_total{error_code="client_closed_request"}[5m]))
```

---

### `smg_http_connections_active`

Requests currently in flight on the main listener. A streaming response stays in flight until its body finishes or the client disconnects. Despite the name, it counts requests, not TCP connections.

| Type | Labels |
|------|--------|
| Gauge | None |

---

### `smg_http_connection_timeouts_total`

HTTP connections closed for carrying no request, by the timeout that closed them: `header_read` (no request head arrived in time) or `idle` (a kept-alive connection sent nothing more).

| Type | Labels |
|------|--------|
| Counter | `timeout` |

---

### `smg_http_connections_rejected_total`

HTTP connections closed at accept for arriving beyond the listener's connection limit — `--max-connections` on the data listener, `--admin-max-connections` on the admin listener. Nothing was read from or written to them. Published at zero at start-up.

| Type | Labels |
|------|--------|
| Counter | None |

---

### `smg_http_inflight_request_age_count`

In-flight requests per age bucket, sampled every 20 seconds, for spotting stuck requests and for heatmaps. Unlike Prometheus histogram buckets, these buckets are not cumulative: each series counts requests with `gt` < age <= `le`.

| Type | Labels |
|------|--------|
| Gauge | `gt`, `le` |

Age bounds (seconds): 30, 60, 180, 300, 600, 1200, 3600, 7200, 14400, 28800, 86400. The first bucket has `gt="0"`; the last has `gt="86400"` and `le="+Inf"`.

```promql
# Requests in flight for more than 10 minutes
sum(smg_http_inflight_request_age_count{gt=~"600|1200|3600|7200|14400|28800|86400"})
```

---

### `smg_http_rate_limit_total`

Admission decisions of the concurrency limiter.

| Type | Labels |
|------|--------|
| Counter | `result` |

Values: `allowed`, `rejected`

Recorded unless `--max-concurrent-requests` is `0`. With the priority scheduler enabled, only rejections by the `--rate-limit-tokens-per-second` limiter are counted here; the scheduler's own outcomes are in `smg_scheduler_admit_total`.

```promql
# Rejection ratio
sum(rate(smg_http_rate_limit_total{result="rejected"}[5m])) / sum(rate(smg_http_rate_limit_total[5m]))
```

---

### Admission Queue Metrics

Unless `--max-concurrent-requests` is `0` or the priority scheduler is on, every request to an inference route holds an admission token for its full lifetime, streaming body included. A request that finds no free token waits in a FIFO queue of `--queue-size` slots (default `100`) for up to `--queue-timeout-secs` (default `60`). These metrics expose that queue.

#### `smg_admission_inflight`

Requests currently holding an admission token. Compare it with `--max-concurrent-requests` to see how close the gateway is to its concurrency cap.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_admission_queue_depth`

Requests currently waiting in the admission queue.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_admission_queue_rejected_total`

Requests rejected at admission.

| Type | Labels |
|------|--------|
| Counter | `reason` |

| `reason` | Response | Cause |
|----------|----------|-------|
| `full` | `429 admission_queue_full` | Every queue slot was taken |
| `timeout` | `503 admission_queue_timeout` | The request waited `--queue-timeout-secs` without getting a token |
| `selection_timeout` | `503 selection_queue_timeout` | A gRPC-pipeline request was still ahead of worker selection `--queue-timeout-secs` after its admission (or after its acceptance, when admission control is off); the response carries `Retry-After` and the gateway does not retry it |
| `multimodal_too_large` | `413 multimodal_payload_too_large` | The request's preprocessed media alone exceeds `--multimodal-max-inflight-bytes` |
| `multimodal_inflight` | `429 multimodal_inflight_budget` | The gateway's in-flight media budget stayed full |

The two `multimodal_*` reasons come from the `--multimodal-max-inflight-bytes` budget and are recorded whether or not the concurrency limiter is on. With queuing disabled (`--queue-size 0`), a request that finds no token gets `429 admission_queue_full` but is counted only in `smg_http_rate_limit_total`.

```promql
# Admission rejections per second, by reason
sum by (reason) (rate(smg_admission_queue_rejected_total[5m]))

# Requests waiting for a token
smg_admission_queue_depth
```

---

## Layer 2: Router Metrics

Metrics for request routing and processing.

### `smg_router_requests_total`

Requests processed by the router, counted once at request entry. A request the gateway retries still counts once, however many attempts it takes: retries are counted in the [retry metrics](#retry-metrics) and each dispatch attempt in [`smg_worker_requests_total`](#smg_worker_requests_total).

| Type | Labels |
|------|--------|
| Counter | `router_type`, `backend_type`, `connection_mode`, `model`, `endpoint`, `streaming` |

- `router_type`: `http`, `grpc`, `openai`
- `backend_type`: `regular`, `pd` (prefill-decode and encode-prefill-decode), `external`
- `connection_mode`: `http`, `grpc`, `websocket`, `webrtc`. Requests to ZMQ workers run through the gRPC pipeline and are counted with `router_type="grpc"` and `connection_mode="grpc"`.
- `endpoint`: `chat`, `generate`, `completions`, `responses`, `messages`, `interactions`, `embeddings`, `classify`, `rerank`, `decisions`, `systemone`, `audio_transcriptions`, `realtime`, `realtime_sessions`, `realtime_client_secrets`, `realtime_transcription`, or `other` for routes without a dedicated label
- `streaming`: `true`, `false`

```promql
# Request rate by model
sum by (model) (rate(smg_router_requests_total[5m]))

# Streaming vs non-streaming
sum by (streaming) (rate(smg_router_requests_total[5m]))
```

---

### `smg_router_request_duration_seconds`

Total router request duration, measured from the request's start: a retried request's sample spans all its attempts, including the backoffs between them.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `connection_mode`, `model`, `endpoint` |

---

### `smg_router_request_errors_total`

Router errors by class (`error_type`) and cause (`reason`). Only the failure that becomes the request's response is counted; a failed attempt that the gateway retries is not an error here.

| Type | Labels |
|------|--------|
| Counter | `router_type`, `backend_type`, `connection_mode`, `model`, `endpoint`, `error_type`, `reason` |

Error types: `no_workers`, `timeout`, `backend_error`, `validation_error`, `internal_error`, `rate_limit_error` (capacity pushback, a 429), `unavailable` (a refusal the gateway answered on its own, before any worker took the request), `engine_error` (the engine itself reported that the request failed), and `constraint_error` (the engine could not keep to the request's own constraint; the client reads a 422 `constraint_failed`). The Anthropic Messages provider also reports `parse_error` and `streaming_error`.

Every error also carries a `reason`: the cause behind the class, as far as the router that counted the error could tell. One class can cover several causes — a `backend_error` may be a dropped connection or a failure inside the worker, and a `rate_limit_error` may be the worker's pushback or a limit of the gateway's own. The set of reasons is fixed:

- `deadline`: the call or the stream ran past a time bound — a worker call past its deadline, a side silent past its liveness bound, an upstream call that timed out.
- `transport_disconnect`: the worker's connection failed before or under the call — an HTTP/2 or socket fault, the worker's side cancelling the call, a connect failure, a relayed body cut short.
- `engine_error`: the engine finished the request with an error of its own.
- `engine_internal`: a failure inside the worker — its own 500, a gRPC `INTERNAL` that is not the engine's own report, or a gRPC `UNKNOWN` or `DATA_LOSS`.
- `engine_unavailable`: the worker answered unavailable — its own 503 or a gRPC `UNAVAILABLE`.
- `overloaded`: the worker pushed the request back for capacity — its own 429 or a gRPC `RESOURCE_EXHAUSTED`.
- `rate_limited`: the gateway's own tenant rate limit refused the request.
- `overload_shed`: the gateway shed the request on a capacity bound of its own — its overload protection, a full prefill admission queue, or another budget or cap it holds.
- `selection_queue_timeout`: the request waited longer than an admission bound inside the gateway — the selection queue's timeout, or the prefill admission queue's.
- `no_available_workers`: every worker of the model was unavailable — unhealthy, behind an open circuit breaker, or declined by the policy.
- `no_capable_worker`: no worker of the model has what the request needs (media processing, a compatible prefill/decode pair), or the policy spec binds no plan of the request's kind — a configuration verdict, not a pool state.
- `model_not_found`: no worker serves the model the request named.
- `invalid_request`: the request's own fault — a 400, a worker's `INVALID_ARGUMENT`, `FAILED_PRECONDITION` or `OUT_OF_RANGE`, or missing or malformed credentials.
- `media_fault`: the request's media failed — a reference the worker could not fetch within its budget, or an item over the size limit.
- `constraint_failed`: the engine could not continue the request under the request's own constraint.
- `bad_response`: the worker answered, but its answer could not be read.
- `internal`: the gateway's own processing failed.
- `other`: a failure the reasons above do not cover.

```promql
# Error rate by class
sum by (error_type) (rate(smg_router_request_errors_total[5m]))

# The causes behind one class
sum by (reason) (rate(smg_router_request_errors_total{error_type="backend_error"}[5m]))
```

---

### `smg_router_ttft_seconds`

Time to first token, recorded for streaming responses on the gRPC router. The clock starts at the answering attempt's RPC dispatch; for `backend_type="pd"` that is the prefill dispatch of the pair, so the value includes the prefill and KV-transfer time. For an encode-prefill-decode request whose encode worker pushes its embeddings, the clock starts after the encode call, at the prefill dispatch. [`smg_pd_ttft_seconds`](#smg_pd_ttft_seconds) measures the same span with the pair's `runtime` label, and the [PD disaggregation metrics](#pd-disaggregation-metrics) break the span into phases. The gateway's wait ahead of that dispatch, from the request's entry at the edge, is [`smg_router_dispatch_wait_seconds`](#smg_router_dispatch_wait_seconds).

A collected (non-streaming) answer records no first token.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

```promql
# P50 TTFT by model
histogram_quantile(0.5, sum by (model, le) (rate(smg_router_ttft_seconds_bucket[5m])))
```

---

### `smg_router_dispatch_wait_seconds`

The gateway's wait ahead of dispatch: from the request's entry at the edge to the answering attempt's RPC dispatch, the instant the [`smg_router_ttft_seconds`](#smg_router_ttft_seconds) clock starts. For `backend_type="pd"` that dispatch is the prefill dispatch of the pair; for an encode-prefill-decode request whose encode worker pushes its embeddings, it is the prefill dispatch after the encode call, so the encode call is inside the wait. Everything the gateway does before the dispatch is inside the sample: the read of the request body, authentication, the wait for an admission permit, the run of the WASM modules, parsing, tokenizing, templating, worker selection, and a refused attempt's wait and its retry backoff.

Recorded once per answer on the gRPC router, streamed or collected, under the same labels as `smg_router_ttft_seconds`. For a streamed answer the two add up to the time to first token from the request's receipt. A collected (non-streaming) answer records a dispatch wait but no first token, so this family's count includes the collected answers and is not the count of `smg_router_ttft_seconds`. A background Responses request that is not streamed records no dispatch wait: its generations run in a background task, detached from the request that created them.

A Responses tool loop records one dispatch wait per turn, streamed or collected: the first turn's from the request's entry, a later turn's from that turn's start, so the generations and tool calls before the turn are not in its wait. For a later streamed turn the dispatch wait and the TTFT therefore add up to the time to first token from the turn's start, not from the request's entry.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

```promql
# P95 gateway wait before dispatch, by model
histogram_quantile(0.95, sum by (model, le) (rate(smg_router_dispatch_wait_seconds_bucket[5m])))
```

---

### `smg_router_dispatch_wait_after_body_seconds`

The dispatch wait without the upload of the request body: the observation of [`smg_router_dispatch_wait_seconds`](#smg_router_dispatch_wait_seconds) — recorded wherever that family is, under the same labels and buckets — less the time the read of the body waited for the client. Everything else the gateway does ahead of the dispatch is in both families, on either side of the body read; the body's upload is in `smg_router_dispatch_wait_seconds` alone. A generation whose body arrived in one piece, or that read no body (a later turn of a Responses tool loop), records the same value in both families. A multipart upload (an audio transcription's file) is measured like any other body.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

```promql
# Time spent waiting on client uploads, as a share of the dispatch wait
1 - sum(rate(smg_router_dispatch_wait_after_body_seconds_sum[5m])) / sum(rate(smg_router_dispatch_wait_seconds_sum[5m]))
```

---

### `smg_router_tpot_seconds`

Time per output token (the mean inter-token latency of a request), recorded for streaming responses on the gRPC router that produce more than one token.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

```promql
# Average TPOT
sum(rate(smg_router_tpot_seconds_sum[5m])) / sum(rate(smg_router_tpot_seconds_count[5m]))
```

---

### `smg_router_time_to_first_token_seconds`

Time to first token on edges that resolve it: the same observation as `smg_router_ttft_seconds`, which keeps the request-duration buckets (and so the `le` values existing recording rules were written against). gRPC pipeline only. The buckets are its own, six per decade (1, 1.5, 2, 3, 5, 7.5) from 10 ms to 10 s, then 20 s, 30 s, 60 s and 120 s; a later first token lands in `+Inf`. `--prometheus-duration-buckets` does not apply to it.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

```promql
# P99 time to first token by model, on the fine edges
histogram_quantile(0.99, sum by (model, le) (rate(smg_router_time_to_first_token_seconds_bucket[5m])))
```

---

### `smg_router_request_time_per_output_token_seconds`

Per-request mean time per output token on edges that resolve it: the same observation as `smg_router_tpot_seconds`, which keeps the request-duration buckets. A per-request mean, as the servicer's `request_time_per_output_token` family, not the per-interval gap. gRPC pipeline only. The buckets are its own, six per decade from 1 ms to 1 s, then 2.5 s and 10 s for stalled decodes. `--prometheus-duration-buckets` does not apply to it.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

---

### `smg_router_tokens_total`

Token counts by type. On the gRPC router, recorded at the end of a streamed answer and when a collected (non-streaming) answer is built. Also recorded for non-streaming responses from the Anthropic Messages provider.

| Type | Labels |
|------|--------|
| Counter | `router_type`, `backend_type`, `model`, `endpoint`, `token_type` |

Token types: `input`, `output`, `cached`. `cached` is the prompt tokens the engine reports it served from its cache — a share of `input` counted again, so `cached / input` is the cache hit share. An answer that reports no cached count records nothing for `cached`.

```promql
# Tokens per second
sum by (token_type) (rate(smg_router_tokens_total[5m]))

# Output/input ratio
sum(rate(smg_router_tokens_total{token_type="output"}[5m])) / sum(rate(smg_router_tokens_total{token_type="input"}[5m]))

# Cache hit share
sum(rate(smg_router_tokens_total{token_type="cached"}[5m])) / sum(rate(smg_router_tokens_total{token_type="input"}[5m]))
```

---

### `smg_tenant_tokens_total`

Worker-reported token counts by authenticated tenant, for responses from regular HTTP workers. Opt-in: recorded only with `--tenant-token-metrics-enabled` (off by default), and only for requests authenticated as a tenant configured in `tenant_api_keys`.

| Type | Labels |
|------|--------|
| Counter | `tenant`, `model`, `endpoint`, `token_type` |

Token types: `input`, `output`, `cached`, `cache_write`. `cached` and `cache_write` are subsets of `input`; a response that reports no count for them records nothing, keeping an unreported count distinct from a reported zero.

---

### `smg_tenant_token_usage_outcomes_total`

Responses eligible for the per-tenant token counts above, by whether the worker reported usage: `reported` (the token counts were recorded), `unreported` (the response completed without a usage report), or `interrupted` (the response ended before usage could be read). Recorded under the same opt-in as `smg_tenant_tokens_total`.

| Type | Labels |
|------|--------|
| Counter | `tenant`, `model`, `endpoint`, `outcome` |

---

### `smg_router_generation_duration_seconds`

Total generation time of a gRPC-routed answer, streamed or collected. The clock runs from the answering attempt's RPC dispatch to the answer's end; the dispatch anchor is the same as [`smg_router_ttft_seconds`](#smg_router_ttft_seconds), so for `backend_type="pd"` it is the prefill dispatch of the pair.

| Type | Labels |
|------|--------|
| Histogram | `router_type`, `backend_type`, `model`, `endpoint` |

---

### `smg_router_upstream_responses_total`

Responses from upstream workers, recorded by the HTTP router (`router_type="http"`).

| Type | Labels |
|------|--------|
| Counter | `router_type`, `status_code`, `error_code` |

---

### `smg_router_upstream_send_retries_total`

Requests the HTTP router sent a second time because the first send failed before any response arrived, for example on a pooled connection the worker had already closed. There is at most one such resend per send, it covers both regular and PD HTTP dispatch, and it does not apply to timeouts or to request bodies that cannot be replayed.

| Type | Labels |
|------|--------|
| Counter | `router_type` |

---

### `smg_router_request_body_path_total`

Per-request decision whether the router buffers the request body or streams it to the worker unread. Recorded for `/generate`, `/v1/chat/completions`, `/v1/completions`, `/v1/messages`, `/v1/embeddings`, and `/v1/classify`. See [Request Body Streaming](../concepts/performance/request-streaming.md).

| Type | Labels |
|------|--------|
| Counter | `path`, `reason` |

- `path`: `buffered`, `streamed`
- `reason` for `buffered`: `routing_key_override`, `policy_needs_text`, `model_ambiguous`, `worker_mutates_body`, `wasm_request_hook`, `tenant_rate_limit` (the tenant rate limiter's input-token estimate is read from the body), `message_thread` (a Messages thread turn, named by `anthropic-beta: message-threads-2026-08-12`, so the body is read to resolve the thread), `no_content_length`, `no_available_worker`, `content_encoding` (a gzip-encoded body is decoded by the JSON extractor, never streamed to a worker as it came), `model_selection`, `retryable` (kept replayable for router retries, within `--max-buffered-request-bytes`), or the router family name (for example `pd` or `grpc`) when the active router always parses bodies
- `reason` for `streamed`: `retry_forfeited` (larger than `--max-buffered-request-bytes`, so router retries are given up), `pure_forward` (router retries are off)

```promql
# Body-path decisions by reason
sum by (path, reason) (rate(smg_router_request_body_path_total[5m]))
```

---

### `smg_router_request_buffers_released_early_bytes_total`

Serialized size of request buffers the router freed as soon as the request was dispatched, instead of holding them until the response completed. The HTTP routers release at dispatch when router retries are disabled; the gRPC router counts the built request's wire size when it drops the parsed request at dispatch.

| Type | Labels |
|------|--------|
| Counter | None |

---

### `smg_router_local_stop_aborts_total`

Streamed requests the gateway aborted at the engine because its own stop (a stop string or stop token id matched in the gateway, not by the engine) had ended every choice for the client while the engine was still generating. gRPC pipeline only.

| Type | Labels |
|------|--------|
| Counter | `router_type`, `backend_type`, `model`, `endpoint` |

---

### `smg_router_local_stop_tail_tokens_total`

Output tokens the engine streamed for a choice after the gateway's own stop had ended that choice, read before the request was aborted: the tail generated for nobody. What the abort cuts on the engine side is never read, so never counted. gRPC pipeline only.

| Type | Labels |
|------|--------|
| Counter | `router_type`, `backend_type`, `model`, `endpoint` |

---

### Symphony Tool-Call Parsing Metrics

The gRPC pipeline reads tool calls out of model outputs through Symphony format tables. These families carry a `table` label: the format table's name, `response_template` for a response template's reader, or `other` for a table outside this build's list. Where no table was in play, a caught panic counts in no Symphony family: `none` appears only on the request's log line and span. When a worker whose model parses through a table registers, every series of that table — all six outcomes, every malformed reason, both call counters, the refusal counter, and the bytes histogram as an empty distribution — is published at zero, so rates read from the start.

#### `smg_symphony_outputs_total`

Outputs a table read to their end, by table and outcome.

| Type | Labels |
|------|--------|
| Counter | `table`, `outcome` |

| `outcome` | Meaning |
|-----------|---------|
| `clean` | Read whole with nothing given up |
| `malformed` | A call region the table gave up on, or a stray marker of the table where no row leads, kept as content |
| `failed` | The table refused the output and the request failed |
| `empty` | No text, reasoning or call: whitespace and framing alone, or nothing |
| `unknown_tool` | Read whole, with a call to a function the request did not declare, delivered as the model named it |
| `panicked` | The reading of the output panicked, caught at the request's boundary; the request failed |

#### `smg_symphony_malformed_total`

Malformed runs in the outputs a table read, by table and reason: the parser's own name of the reason (`unterminated_region`, `invalid_arguments`, `unknown_tool`, `tag_out_of_place`, `text_where_the_name_should_be`, `key_without_a_value`, `marker_out_of_place`, `open_at_the_stop`, `stray_closing_tag`, and the rest of its spellings), with `other` for a reason this build does not name. Every reason's series is at zero from the table's registration, so a new reason stands out.

| Type | Labels |
|------|--------|
| Counter | `table`, `reason` |

#### `smg_symphony_malformed_bytes`

Bytes of the malformed runs of one output, by table; observed for every output counted `malformed`. The histogram has buckets of its own, powers of four from 1 byte to 64 KiB.

| Type | Labels |
|------|--------|
| Histogram | `table` |

#### `smg_symphony_calls_suppressed_total`

Tool calls after the first that a table read and the gateway dropped under `parallel_tool_calls: false`, by table.

| Type | Labels |
|------|--------|
| Counter | `table` |

#### `smg_symphony_calls_forbidden_total`

Tool calls a table read and the gateway dropped under a `tool_choice` that forbids them — every call under `none`; a call outside the callable tools under a named function, an allowed list, or `required` — by table. A forbidden call is counted whatever the request's outcome; an output of forbidden calls alone reaches the client empty.

| Type | Labels |
|------|--------|
| Counter | `table` |

#### `smg_symphony_refused_total`

Whole Messages responses a table read that the gateway refused with a `500`, by table and reason: `tool_use_input`, a `tool_use` block that cannot carry the arguments the model wrote. The refused output stays counted in `smg_symphony_outputs_total` under its own outcome.

| Type | Labels |
|------|--------|
| Counter | `table`, `reason` |

---

### PD Disaggregation Metrics

Signals that only the gateway can measure, because it is the one component that sees both the prefill and the decode leg of a disaggregated request. Durations are recorded once per request, not per retry attempt. See [PD Disaggregation](../concepts/routing/pd-disaggregation.md).

The four histograms share the labels `backend_type` (always `pd`), `model`, and `runtime` (the pair's runtime type, for example `sglang`, `vllm`, or `tokenspeed`).

#### `smg_pd_ttft_seconds`

End-to-end time to first token of a disaggregated request, from the prefill dispatch to the first decode token (the decode response head on the HTTP PD router). On gRPC streams it is recorded together with [`smg_pd_decode_ttft_seconds`](#smg_pd_decode_ttft_seconds) from one clock reading, so for a sequential pair the prefill, KV-transfer, and decode phases add up to it exactly. [`smg_router_ttft_seconds`](#smg_router_ttft_seconds) with `backend_type="pd"` shares the prefill-dispatch anchor; this metric adds the `runtime` label.

| Type | Labels |
|------|--------|
| Histogram | `backend_type`, `model`, `runtime` |

#### `smg_pd_prefill_duration_seconds`

Duration of the prefill leg. Recorded by the HTTP PD router and for sequential PD on the gRPC router.

| Type | Labels |
|------|--------|
| Histogram | `backend_type`, `model`, `runtime` |

#### `smg_pd_kv_transfer_duration_seconds`

The relay phase of a sequential (vLLM) pair on the gRPC router, from the end of the prefill response to the decode dispatch. It measures gateway work only; the engines' own KV transfer runs inside [`smg_pd_decode_ttft_seconds`](#smg_pd_decode_ttft_seconds).

| Type | Labels |
|------|--------|
| Histogram | `backend_type`, `model`, `runtime` |

#### `smg_pd_decode_ttft_seconds`

The PD decode phase: from the decode dispatch to the first decode token, the engines' KV transfer and the decode scheduling included (the whole TTFT under parallel dispatch, which sends both legs together). Recorded on gRPC streams together with [`smg_pd_ttft_seconds`](#smg_pd_ttft_seconds); the HTTP PD router records only the end-to-end value.

| Type | Labels |
|------|--------|
| Histogram | `backend_type`, `model`, `runtime` |

#### `smg_pd_kv_connector_mode_total`

KV connector mode chosen for prefill-decode dispatches.

| Type | Labels |
|------|--------|
| Counter | `mode` |

Modes: `mooncake`, `nixl`, `moriio`, `store`, `passthrough`

#### `smg_pd_bootstrap_failures_total`

HTTP PD requests whose body could not take the bootstrap fields (the body is not a JSON object).

| Type | Labels |
|------|--------|
| Counter | None |

#### `smg_pd_kv_transfer_failures_total`

Failed KV handoffs. A vLLM NIXL dispatch whose prefill leg returned no `kv_transfer_params` counts here and goes on, the decode worker recomputing the prompt itself. A MoRI-IO dispatch over HTTP counts here and fails: `503` (`moriio_pair_misconfigured`) when the selected prefill/decode pair is not configured for MoRI-IO, or `502` (`moriio_handoff_invalid`) when the prefill returned no usable KV handoff.

| Type | Labels |
|------|--------|
| Counter | None |

#### `smg_pd_admission_waits_total`

gRPC prefill-decode dispatches that waited for room in the decode worker's running window (the engine's `--max-num-seqs` / `--max-running-requests`) before being sent.

| Type | Labels |
|------|--------|
| Counter | None |

#### `smg_pd_admission_sheds_total`

gRPC prefill-decode dispatches shed with `503 worker_overload_protection_shed`, because no decode room freed within `--pd-admission-wait-secs` (default `30`) or because the request needs more rooms than the window holds. Each shed also increments `smg_worker_overload_shed_total{stage="pd_admission"}`. A decode worker whose window is unknown — no `max_num_seqs`/`max_running_requests` label and no load report stating one — is not gated.

| Type | Labels |
|------|--------|
| Counter | None |

#### `smg_pd_admission_queued`

PD dispatches currently waiting for a decode admission slot.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_pd_admission_wait_seconds`

Time a PD dispatch spent waiting for a decode admission slot. Uses the default duration buckets (`--prometheus-duration-buckets` applies).

| Type | Labels |
|------|--------|
| Histogram | None |

#### `smg_pd_admission_window`

The running window the PD admission gate bounds a decode worker by: the window its `max_num_seqs` / `max_running_requests` label names, else the one its newest complete load report states. Set when the worker registers and moved with each load report that changes the window (a labelled window never moves). `0` while no window is known and the gate abstains for that worker.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

#### `smg_pd_prefill_admission_inflight`

Prefill requests this gateway has admitted to a prefill worker that still hold their admission slot, under the [Prefill Admission](configuration.md#prefill-admission) gate.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

#### `smg_pd_prefill_admission_queued`

Requests waiting in the Prefill admission queue.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_pd_prefill_admission_wait_seconds`

Time a request waited in the Prefill admission queue. No buckets are configured for it, so it is exported as a Prometheus summary (`quantile` series plus `_sum` and `_count`).

| Type | Labels |
|------|--------|
| Summary | None |

#### `smg_pd_prefill_admission_rejections_total`

Requests the Prefill admission gate refused, by reason.

| Type | Labels |
|------|--------|
| Counter | `reason` |

Reasons: `queue_full` (the queue held `--prefill-queue-size` waiters already, `429 pd_prefill_queue_full`), `queue_timeout` (the request waited `--prefill-queue-timeout-secs` without a slot, `429 pd_prefill_queue_timeout`), `unavailable` (no prefill worker could take the request).

#### `smg_pd_rendezvous_failures_total`

PD rendezvous failures, by `leg` (the worker type of the side whose rendezvous failed) and `phase`: `probe` (a bootstrap port that refused the registration probe), `request` (the same probe, run when a decode side's engine failed a request without a reason; counted on the prefill side whose port it is), and the failures the engines report on the gRPC path, `bootstrap` (the sides never met) and `transfer` (the KV handoff after they met failed). Its own family: the injection failure counters above keep their unlabelled series.

| Type | Labels |
|------|--------|
| Counter | `leg`, `phase` |

```promql
# P95 end-to-end TTFT for PD requests, by model
histogram_quantile(0.95, sum by (model, le) (rate(smg_pd_ttft_seconds_bucket[5m])))

# PD dispatches that waited for, or were shed by, decode admission
rate(smg_pd_admission_waits_total[5m])
rate(smg_pd_admission_sheds_total[5m])
```

---

### Multimodal Metrics

Recorded by the gRPC pipeline for requests that carry images, audio, or video; `smg_mm_request_images` also observes requests without media. See [Multimodal](../concepts/architecture/multimodal.md).

#### `smg_mm_tensors_total`

Preprocessed media tensors sent to engines, by transport.

| Type | Labels |
|------|--------|
| Counter | `runtime`, `path` |

- `runtime`: `vllm`, `tokenspeed`
- `path`: `inline` (bytes in the request), `shm` (shared memory, per `--multimodal-tensor-transport`), `remote` (RDMA pixel lane)

#### `smg_mm_tensor_bytes_total`

Bytes of the tensors counted by `smg_mm_tensors_total`.

| Type | Labels |
|------|--------|
| Counter | `runtime`, `path` |

#### `smg_mm_shm_write_failures_total`

Shared-memory tensor writes that failed and fell back to inline transport.

| Type | Labels |
|------|--------|
| Counter | `runtime` |

#### `smg_mm_processing_total`

Where a multimodal request's media was fetched and preprocessed (the `--mm-processing` decision for vLLM and SGLang gRPC workers), and why.

| Type | Labels |
|------|--------|
| Counter | `model`, `mode`, `reason` |

- `mode`: `router`, `worker`

| `reason` | `mode` | Recorded when |
|----------|--------|---------------|
| `config` | either | `--mm-processing` is set explicitly to `router` or `worker` (under `worker`, the plain forward without hints) |
| `hints_forwarded` | `worker` | The request carries media hints (sizing or per-item `detail`) and the fleet applies them, so the references go out with the hints |
| `hint_fallback` | `router` | Under `worker`: the request carries a sizing hint the fleet does not apply, so the gateway preprocesses |
| `detail_fallback` | `router` | The request's `detail` is applied by no worker and the gateway can serve the media, so it preprocesses (under `worker` and `auto`) |
| `detail_steered` | `worker` | The references go out with `detail` kept, steered to the workers that apply it (under `worker` and `auto`) |
| `detail_dropped` | `worker` | The references go out with the per-item `detail` dropped: neither the gateway nor any worker of the fleet applies it (under `worker` and `auto`) |
| `pipeline_workers` | `worker` | Under `worker`: a family the engine's own processor does not expand, forwarded because every media-processing worker of the model runs SMG's own pipeline |
| `auto_uniform` | `worker` | Under `auto`: every worker of the model accepts media references |
| `auto_pipeline` | `worker` | Like `auto_uniform`, for a family that needs those workers' SMG pipeline |
| `auto_epd` | `router` | Under `auto`: an encode-prefill-decode pool whose encode workers do not all take the forwarded references |
| `auto_mixed` | `router` | Under `auto`: some workers of the model accept media references and some do not |
| `auto_none` | `router` | Under `auto`: no registered worker |
| `plan_not_forwardable` | `router` | Under `auto`: the request's media cannot be forwarded as references |
| `model_not_opted_in` | `router` | Under `auto`: the model is not opted into worker-side expansion |

#### `smg_mm_processing_seconds`

Seconds a multimodal request spent in a processing stage, by model: `config_lookup`, `media_fetch_decode`, `preprocess`, `token_expand`, and `total` for the whole pipeline. The `pool_queue` stage is one observation per blocking task — the wait for a pool thread — so its count is tasks, not requests. The histogram has buckets of its own, from 0.5 ms to 30 s.

| Type | Labels |
|------|--------|
| Histogram | `model`, `stage` |

```promql
# P99 of the fetch-and-decode stage, by model
histogram_quantile(0.99, sum by (model, le) (rate(smg_mm_processing_seconds_bucket{stage="media_fetch_decode"}[5m])))
```

#### `smg_mm_media_per_request`

Media items a generation request carried, by model and modality, counted once per request before any refusal or limit (a refused request counts; a token count does not). Buckets from 1 to 64 items.

| Type | Labels |
|------|--------|
| Histogram | `model`, `modality` |

Modalities: `image`, `image_embeds`, `audio`, `video`.

#### `smg_mm_request_images`

Images a generation request carried, by model and the source class of its media, observed once per request that reaches media resolution, before any refusal or limit (a refused request counts; a token count does not). A request without media is observed at 0 under `none`, so the `_count` series counts requests with and without media, and the `le="0"` bucket counts the ones without an image. Buckets from 0 to 200 images.

| Type | Labels |
|------|--------|
| Histogram | `model`, `source_class` |

Source classes, read over every modality of the request rather than its images alone: `none` (no media), `inline` (every item is a `data:` URL or bytes in the request), `remote` (every item is a fetched URL), `hybrid` (a mix, such as inline images beside a fetched audio clip).

```promql
# Share of generation requests whose media includes a fetched URL
sum(rate(smg_mm_request_images_count{source_class=~"remote|hybrid"}[5m])) / sum(rate(smg_mm_request_images_count[5m]))
```

#### `smg_mm_media_items_total`

Media items generation requests carried, by model, modality and source, counted before any refusal or limit.

| Type | Labels |
|------|--------|
| Counter | `model`, `modality`, `source` |

Sources, as the fetch reads them: `url` (fetched over the network), `data_url` (a `data:` URL in the request), `inline` (bytes in the request).

#### `smg_mm_media_fetch_seconds`

Seconds one media fetch and decode took, by model, modality, source and outcome. The histogram has buckets of its own, from 0.5 ms to 30 s.

| Type | Labels |
|------|--------|
| Histogram | `model`, `modality`, `source`, `outcome` |

Outcomes: `ok` (fetched and decoded), `too_large` (the payload, or what it decodes to, is over a size limit), `client_fault` (a URL that cannot be fetched, bytes that do not decode, a host the policy refuses), `host_fault` (a fetch that timed out, a host that failed, a decoder this process lacks). Besides the three sources of `smg_mm_media_items_total`, the fetch families also record `file` (a file of the host).

#### `smg_mm_media_fetch_bytes_total`

Bytes the media fetches brought in, by model, modality and source.

| Type | Labels |
|------|--------|
| Counter | `model`, `modality`, `source` |

#### `smg_mm_pixel_cache_hits_total`

Lookups in the router-side pixel cache (`--mm-pixel-cache-mb`: one cache per process, shared by every model, keyed by image and model configuration) that found the image's preprocessed encoder input, by model. The hit and miss series of a model both exist from its first lookup, so a hit rate reads from the start.

| Type | Labels |
|------|--------|
| Counter | `model` |

```promql
# Pixel cache hit rate, by model
sum by (model) (rate(smg_mm_pixel_cache_hits_total[5m])) / sum by (model) (rate(smg_mm_pixel_cache_hits_total[5m]) + rate(smg_mm_pixel_cache_misses_total[5m]))
```

#### `smg_mm_pixel_cache_misses_total`

Pixel cache lookups that had to preprocess the image, by model.

| Type | Labels |
|------|--------|
| Counter | `model` |

#### `smg_mm_pixel_cache_budget_bypasses_total`

Image requests that bypassed the pixel cache because their working set exceeds its byte budget, by model.

| Type | Labels |
|------|--------|
| Counter | `model` |

#### `smg_mm_pixel_cache_evictions_total`

Entries the pixel cache dropped to stay within its byte budget. This counter and the two gauges below are published at zero when the cache is built, so they are on the first scrape.

| Type | Labels |
|------|--------|
| Counter | None |

#### `smg_mm_pixel_cache_bytes`

Bytes of preprocessed encoder inputs the pixel cache holds.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_mm_pixel_cache_entries`

Images the pixel cache holds.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_mm_inflight_bytes`

Bytes of preprocessed media the gateway holds in flight for engines, summed over every router of the process, set to `0` when a pipeline is built. A gateway in IGW mode builds three routers, each with the configured `--multimodal-max-inflight-bytes` budget, so the gauge may read up to three budgets.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_mm_turbojpeg_available`

`1` when JPEGs decode through libjpeg-turbo, `0` through the pure-Rust fallback.

| Type | Labels |
|------|--------|
| Gauge | None |

#### `smg_mm_webp_available`

`1` when WebP files decode through libwebp, `0` through the pure-Rust fallback.

| Type | Labels |
|------|--------|
| Gauge | None |

---

### Tokenizer Cache Metrics

Process-wide activity of the tokenizer [L0/L1 caches](../concepts/performance/tokenizer-caching.md), summed across all tokenizers. The totals are read on every scrape, so both layers always appear; a disabled layer stays at zero. Labels carry no model IDs or prompt text.

#### `smg_tokenizer_cache_lookups_total`

Cache lookups by layer and result, one outcome per lookup. An L0 hit skips L1, and L1 counts inputs without usable special-token boundaries as misses.

| Type | Labels |
|------|--------|
| Counter | `layer`, `result` |

- `layer`: `l0` (exact match), `l1` (prefix match)
- `result`: `hit`, `miss`

#### `smg_tokenizer_cache_evictions_total`

Entries removed to make room. Clearing a cache, dropping a tokenizer, or replacing an entry does not count.

| Type | Labels |
|------|--------|
| Counter | `layer` |

#### `smg_tokenizer_cache_reused_bytes_total`

UTF-8 input bytes served by cache hits: whole inputs for L0, matched prefixes for L1. This measures reuse volume, not cache memory or CPU time saved.

| Type | Labels |
|------|--------|
| Counter | `layer` |

```promql
# Hit ratio per layer (each layer against its own lookups)
sum by (layer) (rate(smg_tokenizer_cache_lookups_total{result="hit"}[5m]))
/
sum by (layer) (rate(smg_tokenizer_cache_lookups_total[5m]))

# Evictions per second, a sign the cache is too small
sum by (layer) (rate(smg_tokenizer_cache_evictions_total[5m]))
```

---

### Tokenizer Encode Metrics

Process-lifetime totals of the tokenizer's encode and decode paths, read on every scrape like the cache totals.

#### `smg_tokenizer_encode_path_loads_total`

Hugging Face tokenizers loaded, by the encode path chosen at load: `v1` (the opt-in tokenizers v1 pipeline), `native` (the direct byte-level encoder) or `tokenizers` (the reference implementation). A tiktoken vocabulary whose ranks, split pattern and special tokens fit the direct encoder also counts as a `native` load; one that does not fit keeps the file's own encoder for its encodes and is not counted under any path. A tokenizer loaded twice counts twice.

| Type | Labels |
|------|--------|
| Counter | `path` |

#### `smg_tokenizer_encode_fallbacks_total`

Inputs the direct byte-level encoder gave up after the load's choice: a Hugging Face tokenizer's input is then encoded by the reference implementation, and a tiktoken vocabulary's by the file's own encoder. The `reason` is always `piece_declined` (the model declined a piece). Text not in NFC under an NFC normalizer is normalized on the direct path itself and does not fall back.

| Type | Labels |
|------|--------|
| Counter | `reason` |

#### `smg_detokenize_prefix_mismatch_total`

Incremental decode steps and end-of-input finishes whose output no longer started with the text already decoded and went on with the remainder (several per stream are possible; unary responses count too), by kind: `byte_run` (an invalid byte collapsed a ByteFallback run whose characters were already decoded) or `decoder` (another decoder step rewrote the decoded prefix).

| Type | Labels |
|------|--------|
| Counter | `kind` |

---

### Responses Metrics

The Responses API's streams and stores.

#### `smg_responses_stream_failures_total`

Responses streams that ended with a `response.failed` terminal event, by model and reason (`stream_error`, `server_error`, `storage_unavailable`, `other`).

| Type | Labels |
|------|--------|
| Counter | `model`, `reason` |

#### `smg_responses_not_stored_total`

Responses with `store: true` whose record or conversation linking was not written, by mode (`foreground`: the request was answered with the failure; `background`: the record keeps what it had) and step (`record`: nothing is stored; `linking`: the record is stored, its items are not in the conversation).

| Type | Labels |
|------|--------|
| Counter | `mode`, `step` |

#### Responses WebSocket Metrics

A Responses WebSocket (an upgrade on `GET /v1/responses`) dispatches each incoming request through the Responses route and keeps a per-connection cache of previous responses for `previous_response_id` chaining: at most 4 entries and 16 MiB per connection, under a process-wide budget of 128 MiB.

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_responses_ws_requests_total` | Counter | None | Requests dispatched over a Responses WebSocket |
| `smg_responses_ws_cache_hits_total` | Counter | None | `previous_response_id` lookups served from the connection's cache |
| `smg_responses_ws_cache_misses_total` | Counter | None | Lookups whose `previous_response_id` was not cached on the connection; the request is refused with `previous_response_not_found` |
| `smg_responses_ws_cache_evictions_total` | Counter | None | Cached responses dropped, oldest first, to keep a connection within its entry and byte bounds |
| `smg_responses_ws_cache_bytes` | Gauge | None | Bytes the caches hold, summed over every connection |

#### `smg_messages_thread_turns_total`

Message-thread turns on the Messages route (requests under the `anthropic-beta: message-threads-2026-08-12` header), by `op` (`create`, `continue`) and `outcome`: `stored` (the answer is kept under its id), `reissued` (kept under a fresh id, the answer's id being a stored turn's), `unstored` (answered but not kept, a stream cut before its `message_stop` among them), and `not_found` or `mismatch` (a continue refused before the model ran).

| Type | Labels |
|------|--------|
| Counter | `op`, `outcome` |

#### `smg_history_memory_records`

Records the in-memory history backend holds, by kind (`responses`, `conversations`, `items`), sampled every 10 seconds. Memory backend only: a store that cannot count its records without a query (Postgres, Redis, Oracle) sets nothing.

| Type | Labels |
|------|--------|
| Gauge | `kind` |

---

## Layer 3: Worker Metrics

Metrics for worker pool management and resilience.

### `smg_worker_pool_size`

Workers registered, by worker type, connection mode, and primary model.

A worker that serves several models still counts once, under its primary model (the first of its model cards), so the groups add up to the total number of registered workers. A refresh of a worker's model list does not move it to another group: the worker stays counted where it registered. A group whose last worker leaves keeps a `0` sample.

| Type | Labels |
|------|--------|
| Gauge | `worker_type`, `connection_mode`, `model` |

- `worker_type`: `regular`, `prefill`, `decode`, `encode`
- `connection_mode`: `http`, `grpc`, `zmq`
- `model`: the worker's primary model; a worker without a model list counts under its `model_id` label value, or `unknown` without one

---

### `smg_worker_requests_active`

Requests the gateway currently has in flight to each worker.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

```promql
# Load distribution across workers
smg_worker_requests_active / ignoring(worker) group_left sum without (worker) (smg_worker_requests_active)
```

---

### `smg_worker_requests_total`

Requests dispatched to a worker, by worker URL and model, counted at each send: a retried request counts once per attempt.

| Type | Labels |
|------|--------|
| Counter | `worker`, `model` |

---

### `smg_worker_health`

Worker health status.

| Type | Labels | Values |
|------|--------|--------|
| Gauge | `worker` | `1` = Ready, `0` = any other status (pending, not ready, failed, or draining) |

A removed worker's series is dropped from the scrape; see [Removed workers](#removed-workers).

```promql
# Count healthy workers
count(smg_worker_health == 1)

# Alert on unhealthy workers
smg_worker_health == 0
```

---

### `smg_worker_state`

Routing state of a worker: `1` on the series of its current state and reason, `0` on a series it left. `state` is `available` or `excluded`; `reason` is the first fact of the routing decision that excludes the worker: `pending`, `not_ready`, `failed`, `draining` (its status), `overloaded` (the load monitor's veto), `unreachable` or `wedged` (the liveness veto), `circuit_open` (its breaker), or `none` while it is available.

| Type | Labels |
|------|--------|
| Gauge | `worker`, `state`, `reason` |

```promql
# Excluded workers and why
smg_worker_state{state="excluded"} == 1
```

---

### `smg_worker_http2`

Whether the gateway speaks HTTP/2 with prior knowledge to each worker: `1` when it was negotiated at registration under `--upstream-http2` or pinned with `http_pool.http2` on the worker spec, otherwise `0` (HTTP/1.1). Set when the worker is registered.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

---

### `smg_worker_health_checks_total`

Health check results.

| Type | Labels |
|------|--------|
| Counter | `worker_type`, `result` |

Results: `success`, `failure`

---

### `smg_worker_selection_total`

Worker selection events by load balancer.

| Type | Labels |
|------|--------|
| Counter | `worker_type`, `connection_mode`, `model`, `policy` |

`policy` is the routing policy name, for example `cache_aware` or `round_robin`.

---

### `smg_worker_errors_total`

Worker-level errors by type, recorded by the HTTP routers when a request to a worker ends in a server error (a 5xx status from the worker or a failed send), and by the gRPC pipeline — regular mode and the prefill-decode paths, ZMQ workers included — when a dispatch or stream failure is the worker's own. A failure that is not the worker's (the request's own fault, its media, an unkeepable constraint) is not counted.

| Type | Labels |
|------|--------|
| Counter | `worker_type`, `connection_mode`, `error_type` |

Error types: `timeout` (status `504` or `408`, a call past its deadline, or a PD side silent past its silence bound), `backend_error` (other server errors), and `engine_error` (gRPC pipeline: the engine's own report that the request failed).

---

### KV Event Metrics

The subscriptions to gRPC workers' KV cache events, which feed the chain index that event-driven cache-aware routing reads, and the batches they carry (a data-parallel engine's rank workers share one subscription; see [`smg_kv_event_batches_total`](#smg_kv_event_batches_total)). See [KV Events Cache-Aware Routing](../getting-started/kv-events-cache-aware.md). `worker` is the worker URL. When a worker's subscription starts, its gap, missed-batch, resync, failure, parent-less, sub-block, cap-refused and degraded-rank series are published at zero, so a series that is absent means the worker has no subscription, not that nothing happened.

The index the subscriptions fill reports its own size, shape and memory under [KV Index Metrics](#kv-index-metrics).

#### `smg_kv_event_subscriptions_total`

KV event streams connected, by worker. A reconnect counts again, so a worker whose stream keeps dropping shows as a rising counter where the log has one line per attempt.

| Type | Labels |
|------|--------|
| Counter | `worker` |

```promql
# Workers that reconnected their KV event stream in the last hour: connected more than
# once in the gateway's life, and again inside the range (the counter counts the first
# connection too, and a gateway restart resets it)
increase(smg_kv_event_subscriptions_total[1h]) > 0 and smg_kv_event_subscriptions_total > 1
```

#### `smg_kv_event_subscription_failures_total`

Failures of the per-worker tasks that subscribe to gRPC workers' KV cache events for event-driven cache-aware routing. See [Cache-Aware Routing with KV Events](../getting-started/kv-events-cache-aware.md).

| Type | Labels |
|------|--------|
| Counter | `worker`, `reason` |

Reasons: `panic`, `join_error`, `intern_failed`

A worker that records `intern_failed` — the model's chain index had no room left for another worker — is given a loads-only stream in place of an events subscription, so its load records keep reaching the load monitor while its events stay out of the index. When a worker of the model leaves, the freed place goes to one refused worker, which retries the events subscription: events start if the index now has room for it, and a retry the index refuses counts here again.

#### `smg_kv_event_stream_errors_total`

KV event streams that failed after they had connected, by worker and the gRPC status of the error in lower case (`out_of_range`, `unavailable`, `data_loss`, `unimplemented`, ...). A stream that dies on its first message at every reconnect shows here, where the connection counter alone reads as a healthy subscription.

| Type | Labels |
|------|--------|
| Counter | `worker`, `error` |

#### `smg_kv_events_unavailable`

`1` while a worker's backend serves no KV events: its `SubscribeKvEvents` ended with `UNIMPLEMENTED` (the engine's publisher is off) or `FAILED_PRECONDITION` (the servicer's relay to the engine's publisher is down). The worker's subscription falls back to a loads-only stream of its load records, so its load stays monitored, but cache-aware routing is blind to its cache.

`0` once events connect again or the worker leaves. After `UNIMPLEMENTED` the subscription stays loads-only, so the gauge holds until the worker leaves; after `FAILED_PRECONDITION` the gateway reopens an events subscription once the loads-only stream disconnects, and the gauge clears when events connect — restarting the servicer both clears its latched relay failure and drops that stream.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

```promql
# Workers whose cache the router cannot see
smg_kv_events_unavailable == 1
```

#### `smg_kv_event_batches_total`

KV event batches received, by worker and what the subscriber did with each.

| Type | Labels |
|------|--------|
| Counter | `worker`, `disposition` |

Dispositions: `applied` (a live batch applied to the index), `snapshot` (a chunk of a relay's state snapshot, applied in place of the worker's earlier state), `stale` (a sequence number the rank's cursor had already passed, skipped), `load_only` (a batch carrying the engine's load record and no cache events: the load is read, nothing is indexed), `other_rank` (a batch or snapshot chunk naming a data-parallel rank no registered worker covers: its rank's cursor moves, but nothing is indexed), `not_indexed` (a batch carrying cache events on a stream opened for the worker's load records alone, from a servicer too old to honor that request — any load record it carries is read, its events are dropped; also an events batch naming a data-parallel rank that fits no rank of an engine, dropped whole).

An engine's data-parallel ranks register as separate workers, but the engine publishes one event stream carrying every rank's batches, so the gateway opens one subscription for the engine, shared by its ranks' workers. Each batch is indexed for the worker of the rank it names — a batch that names no rank counts as rank 0's — and is counted, like the rank's gaps, resyncs and index blocks, under that worker. Every rank's cursor moves and every rank's gaps are detected on the one stream; `other_rank` is counted, under the worker whose subscription carries the stream, only for a batch naming a rank no registered worker covers.

#### `smg_kv_event_gaps_total`

Sequence gaps in a worker's KV event stream, by outcome.

| Type | Labels |
|------|--------|
| Counter | `worker`, `outcome` |

Outcomes: `replay_requested` (the first sight of a gap: the subscriber reconnects asking the publisher to replay the missing batches), `unrecovered_kept` (the replay did not bring them and the stream went on from the live events with the worker's index kept; the rank counts as degraded), `unrecovered_cleared` (the same for a gap too large to keep the index: the worker's index state was cleared first).

On an engine's shared stream each rank's gap outcomes are counted under that rank's own worker, and an `unrecovered_cleared` clears that worker's index alone. A gap on a rank no registered worker covers asks for no replay and counts nothing: its cursor moves on with the live stream.

#### `smg_kv_event_missed_batches_total`

KV event batches the publisher skipped and could not replay, by worker: a gap's size, counted once, when its replay is known not to bring the batches: the `unrecovered_kept` and `unrecovered_cleared` outcomes of `smg_kv_event_gaps_total`, or a pending replay dropped when the worker's stream is reset or cleared (the `publisher_restart`, `data_loss`, `out_of_range`, `gap_cleared` and `member_joined` reasons of `smg_kv_event_resyncs_total`); the replay request itself adds nothing.

| Type | Labels |
|------|--------|
| Counter | `worker` |

When the publisher of a rank no registered worker covers restarts, a replay pending on that rank is dropped and counted here too, under the worker whose subscription carries the stream — no worker holds that rank's blocks, so no index is cleared and no resync is recorded.

#### `smg_kv_event_resyncs_total`

Times a worker's index state was dropped to be rebuilt from the stream, by reason.

| Type | Labels |
|------|--------|
| Counter | `worker`, `reason` |

Reasons: `publisher_restart` (a rank's sequence numbers started over), `out_of_range` and `data_loss` (the stream ended with that status: the publisher declared its history gone), `gap_cleared` (an unreplayed gap too large to keep the index), `snapshot` (a relay's state snapshot replaced the worker's state), `member_joined` (a rank's worker registered after the engine's shared stream had already carried that rank's batches: the stream is re-read in place, and every attached worker's index state is dropped and counts one resync).

#### `smg_kv_event_degraded_ranks`

Data-parallel ranks of the worker whose index may be stale: a gap that was not replayed, or a relay snapshot that started after the engine's earliest blocks. Back to `0` when the state is resynced.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

On an engine's shared stream each rank's worker reports its own rank alone, so the gauge reads `0` or `1` per rank worker; another rank's unreplayed gap says nothing about this worker's index and does not show here. A worker registered without a data-parallel rank indexes every rank's batches, and its gauge counts each degraded cursor of its stream.

#### `smg_kv_event_lag_seconds`

Age of a KV event batch when it is applied: the router's clock minus the publisher's timestamp, by worker. A batch is normally a few milliseconds old; seconds or more mean a relay replaying history or a router falling behind. The histogram has buckets of its own, eighteen edges from 0.1 ms to 60 s, so its percentiles aggregate across workers.

| Type | Labels |
|------|--------|
| Histogram | `worker` |

```promql
# P99 age of the KV events a worker's batches carry
histogram_quantile(0.99, sum by (worker, le) (rate(smg_kv_event_lag_seconds_bucket[5m])))
```

#### `smg_kv_event_apply_seconds`

Time to apply one live KV event batch to the index, by worker: the batches `smg_kv_event_batches_total` counts as `applied`. A relay snapshot chunk's apply is not timed. The buckets run from half a microsecond to a quarter of a second (edges in [Histogram Buckets](#histogram-buckets)).

| Type | Labels |
|------|--------|
| Histogram | `worker` |

#### `smg_kv_event_blocks_total`

Blocks named by the applied KV events, by worker and op, counted before the monitor's tier and group filters: the rate at which the index is offered blocks.

| Type | Labels |
|------|--------|
| Counter | `worker`, `op` |

Ops: `stored` and `removed` (live events), `snapshot` (the live set a relay's state snapshot listed).

```promql
# Blocks stored per second, by worker
sum by (worker) (rate(smg_kv_event_blocks_total{op="stored"}[5m]))
```

#### `smg_kv_event_parentless_stores_total`

Stores whose parent block the index did not hold for the worker (the parent evicted, dropped or cleared), placed as a new chain from the root instead, by worker.

| Type | Labels |
|------|--------|
| Counter | `worker` |

#### `smg_kv_event_parentless_blocks_total`

Blocks the parent-less stores carried, by worker.

| Type | Labels |
|------|--------|
| Counter | `worker` |

#### `smg_kv_event_sub_block_stores_total`

Stores of blocks narrower than the worker's block of record (a hybrid engine's prefix entries at its hash granularity), left out of the index, by worker.

| Type | Labels |
|------|--------|
| Counter | `worker` |

#### `smg_kv_event_sub_block_blocks_total`

Blocks the sub-block stores carried, by worker.

| Type | Labels |
|------|--------|
| Counter | `worker` |

#### `smg_kv_event_cap_refused_stores_total`

Stores the chain index declined at an arena cap — a run's child table or hash array would outgrow a chunk (the index's fan-out and run-length caps), or the store met the end of the arena or of the run slab — by worker. [`smg_kv_index_cap_refusals`](#smg_kv_index_cap_refusals) counts the same refusals over the model's whole index.

| Type | Labels |
|------|--------|
| Counter | `worker` |

#### `smg_kv_event_cap_refused_blocks_total`

Blocks the declined stores left out of the index, by worker: a declined store's blocks from the first refused one on, not the leading blocks it placed.

| Type | Labels |
|------|--------|
| Counter | `worker` |

#### `smg_kv_block_size_tokens`

Tokens per KV block of a model as the gateway knows it: seeded from a worker's registration, replaced by the size of the first block its KV event stream stores, `0` once the model's last subscription ended and no size is known.

| Type | Labels |
|------|--------|
| Gauge | `model` |

---

### KV Index Metrics

The KV index the event subscriptions fill — the chain index that event-driven cache-aware routing reads — exports its size, shape and memory as gauges, and the time of its lookups as a histogram. `smg_kv_index_blocks` carries the worker URL and is set by the worker's own subscription; every other gauge carries `model`.

The model-labelled series are refreshed by a background task every 30 seconds, and published at once when the model's index is created with its first events subscription, so they exist from the first worker rather than from the first refresh. When the model's last events subscription ends they are set to zero — otherwise a model with no workers would keep reporting its last worker's blocks. The gauges are computed by the event subscriber and the periodic task, never on the request path.

The moved-hash, engine-conflict and cap-refusal counts are cumulative over the index's life but exported as gauges, because they restart from zero with the index.

#### `smg_kv_index_blocks`

Blocks the index holds for a worker. Set each time one of the worker's KV event batches is applied and when its index state is reset, and zeroed when its subscription ends. A removed worker's series leaves the scrape (see [Removed workers](#removed-workers)).

| Type | Labels |
|------|--------|
| Gauge | `worker` |

#### `smg_kv_index_memberships`

Blocks the index holds across a model's workers; a block two workers hold counts twice.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_entries`

Distinct blocks held by at least one of the model's workers. `smg_kv_index_memberships / smg_kv_index_entries` is the mean replication of a cached block across the model's workers.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_runs_live`

Runs linked in the chain index: stretches of consecutive blocks the index stores as one unit. `smg_kv_index_blocks_live / smg_kv_index_runs_live` is the mean run length; a falling ratio under steady traffic is fragmentation.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_blocks_live`

Content hashes held by the chain index's live runs.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_arena_bytes`

Bytes the chain index's word arena has handed out, hash arrays, child tables and free lists included.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_arena_free_bytes`

Bytes of the word arena sitting in free lists, waiting for reuse.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_arena_chunk_bytes`

Bytes the word arena holds from the process allocator: `smg_kv_index_arena_bytes` rounded up to whole 8 MiB chunks, each kept once taken, so the value moves in steps of one chunk and does not fall while the model's index lives. A new index holds no chunk until its first store. This plus `smg_kv_index_slab_bytes` is the memory the chain index holds from the process allocator.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_slab_bytes`

Bytes the chain index's run slab — run headers with their coverage words — holds from the process allocator: whole chunks, used or not.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_moved_hashes`

Held engine hashes a store moved to another place in the chain index (a hash stored again at a different position, as after a parent-less store), cumulative; a store that moves several hashes counts each. The old membership is released, so a worker holds a hash at one place.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_engine_conflicts`

Stored blocks whose engine hash differed from the one the index holds for the same content, cumulative: a fleet whose engines do not name content alike. Such a block is still matched by its content.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_cap_refusals`

Stores the chain index declined because a run's child table or hash array would outgrow an arena chunk (the index's fan-out and run-length caps), or because the store met the end of the arena or of the run slab, cumulative. The engine keeps the blocks; the index does not route by them. The per-worker counters are [`smg_kv_event_cap_refused_stores_total`](#smg_kv_event_cap_refused_stores_total) and [`smg_kv_event_cap_refused_blocks_total`](#smg_kv_event_cap_refused_blocks_total).

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_kv_index_lookup_seconds`

Time of one KV index lookup in cache-aware routing: the overlap scoring of a request's block hashes against the index, recorded on the routing path for event-driven decisions only. `index` is the index implementation, `chain`. The buckets run from half a microsecond to a quarter of a second (edges in [Histogram Buckets](#histogram-buckets)); the apply-side counterpart is [`smg_kv_event_apply_seconds`](#smg_kv_event_apply_seconds).

| Type | Labels |
|------|--------|
| Histogram | `index` |

```promql
# P99 KV index lookup time
histogram_quantile(0.99, sum by (le) (rate(smg_kv_index_lookup_seconds_bucket[5m])))

# Mean replication of a cached block, by model
smg_kv_index_memberships / smg_kv_index_entries

# Memory the chain index holds from the allocator, by model
smg_kv_index_arena_chunk_bytes + smg_kv_index_slab_bytes
```

---

### Overload Protection Metrics

A worker whose load report reaches an overload threshold — waiting requests at or above `--worker-overload-waiting-requests` (default `8`), or KV token usage at or above `--worker-overload-token-usage` (default `0.8`) — is excluded from routing until the signal recovers. Protection is on by default and turned off with `--disable-worker-overload-protection`; a worker spec's `overload` block sets a worker's own thresholds. When every candidate is excluded, the gateway by default places the request on the least-loaded worker anyway and counts the fallback; with `--worker-overload-shed` it refuses the request instead. See [Overload Protection](../concepts/reliability/overload-protection.md).

#### `smg_workers_overloaded`

Workers currently flagged overloaded and excluded from routing, per model. The flag is evaluated on each load poll, and the gauge changes only when a worker's flag flips.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_worker_overload_shed_total`

Requests shed with `503 worker_overload_protection_shed`. The response carries `Retry-After` set to the load-monitor interval, and the gateway does not retry it internally.

| Type | Labels |
|------|--------|
| Counter | `stage` |

| `stage` | Cause |
|---------|-------|
| `selection` | Every worker the request could use was flagged overloaded |
| `dispatch` | The selected worker became overloaded between selection and dispatch |
| `pd_admission` | A gRPC prefill-decode dispatch found no room on the decode engine (see `smg_pd_admission_sheds_total`); this stage does not depend on `--worker-overload-shed` |

The `selection` and `dispatch` stages are recorded only under `--worker-overload-shed`; without it, an all-overloaded pool's requests are placed anyway and counted by `smg_worker_overload_fallback_total` below.

The gateway publishes all three `stage` series at zero when the metrics listener starts, whether or not overload protection is enabled; the same start-up pass zeroes the selection-stage fallback counters below. `smg_workers_overloaded` is not pre-published: the gauge first appears when a load poll flips a worker's overload flag.

```promql
# Overload sheds per second, by stage
sum by (stage) (rate(smg_worker_overload_shed_total[5m]))

# Models with vetoed workers
smg_workers_overloaded > 0
```

#### `smg_worker_overload_fallback_total`

Requests placed on the least-loaded overloaded worker because every eligible worker in the pool was flagged overloaded and shedding is off (`--worker-overload-shed` not set). A prefill/decode pair counts once. The `stage` is `selection`, published at zero at start-up.

| Type | Labels |
|------|--------|
| Counter | `stage` |

#### `smg_worker_liveness_fallback_total`

Requests routed to the least-loaded ready worker because every worker of the model was vetoed and the ready ones were vetoed by the liveness tracker. The `stage` is `selection`, published at zero at start-up.

| Type | Labels |
|------|--------|
| Counter | `stage` |

---

### Liveness Metrics

The liveness veto excludes a worker from routing on what the transport shows rather than on a load report: `unreachable` when its transport fails and nothing has been heard from it for the stall threshold, `wedged` when it answers polls but holds requests that make no progress while its queue grows. A veto that changes reason clears the old reason's series and sets the new one. See [When a Worker Dies or Loses Its Link](../concepts/reliability/overload-protection.md#when-a-worker-dies-or-loses-its-link).

#### `smg_worker_stalled`

`1` while routing skips the worker under the liveness veto, by worker and reason; `0` once the veto lifts.

| Type | Labels |
|------|--------|
| Gauge | `worker`, `reason` |

#### `smg_worker_stall_transitions_total`

Times the liveness veto was set on a worker, by worker and reason.

| Type | Labels |
|------|--------|
| Counter | `worker`, `reason` |

```promql
# Workers vetoed by liveness right now, with the reason
smg_worker_stalled == 1
```

---

### Circuit Breaker Metrics

#### `smg_worker_cb_state`

Circuit breaker state per worker.

| Type | Labels | Values |
|------|--------|--------|
| Gauge | `worker` | `0` = closed, `1` = open, `2` = half-open |

A removed worker's series is dropped from the scrape; see [Removed workers](#removed-workers).

```promql
# Workers with open circuits
count(smg_worker_cb_state == 1)
```

#### `smg_worker_cb_transitions_total`

Circuit breaker state transitions.

| Type | Labels |
|------|--------|
| Counter | `worker`, `from`, `to` |

States: `closed`, `open`, `half_open`

The gateway publishes the five transitions a breaker can make (`closed` → `open`, `open` → `half_open`, `open` → `closed`, `half_open` → `closed`, `half_open` → `open`) at zero for each worker when it is registered, so `increase()` sees a worker's first trip. `smg_worker_cb_outcomes_total` is not pre-published and appears per worker with its first recorded outcome.

#### `smg_worker_cb_outcomes_total`

Request outcomes tracked by the circuit breaker.

| Type | Labels |
|------|--------|
| Counter | `worker`, `outcome` |

Outcomes: `success`, `failure`

#### `smg_worker_cb_consecutive_failures`

Consecutive failures per worker.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

#### `smg_worker_cb_consecutive_successes`

Consecutive successes per worker.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

#### `smg_worker_cb_health_readmissions_total`

Times a worker's open circuit breaker went half-open because the worker's health returned (its promotion to Ready) rather than at the breaker's timeout, by worker. Published at zero before the worker's first return, so the series exists from the start.

| Type | Labels |
|------|--------|
| Counter | `worker` |

---

### Retry Metrics

The gateway publishes these three families at start-up: `smg_worker_retries_total` and `smg_worker_retries_exhausted_total` at zero for every combination of the `regular`, `prefill`, and `decode` worker types and twelve of the `endpoint` values (every value but `interactions`, which appears on its first retry), and the `attempt="1"` series of `smg_worker_retry_backoff_seconds` as an empty distribution (a `_count` of 0; later attempts still appear on their first backoff). The external-provider series (`worker_type="external"`) are not pre-published: each appears on its first respective event — `smg_worker_retries_total` on the first retry against a provider, `smg_worker_retries_exhausted_total` on the first exhaustion.

#### `smg_worker_retries_total`

Retry attempts.

| Type | Labels |
|------|--------|
| Counter | `worker_type`, `endpoint` |

`worker_type` is `regular`, `prefill`, or `decode` for self-hosted workers, or `external` for requests proxied to an [external provider](../getting-started/external-providers.md); a PD retry counts once for the `prefill` and once for the `decode` worker type. `endpoint` is the retried route reduced to `chat`, `generate`, `completions`, `rerank`, `embeddings`, `classify`, `responses`, `decisions`, `systemone`, `messages`, `interactions`, `audio_transcriptions`, or `other` — a narrower set than `smg_router_requests_total` uses.

#### `smg_worker_retries_exhausted_total`

Requests that exhausted all retries.

| Type | Labels |
|------|--------|
| Counter | `worker_type`, `endpoint` |

#### `smg_worker_retry_backoff_seconds`

Backoff before each retry, by retry number: `attempt="1"` is the wait before the first retry, which is the second attempt. The histogram has buckets of its own, twelve edges from 10 ms to 60 s, which span the exponential schedule from the default initial backoff (50 ms) to the default maximum (30 s).

| Type | Labels |
|------|--------|
| Histogram | `attempt` |

```promql
# P99 backoff before the second retry (the third attempt)
histogram_quantile(0.99, sum by (le) (rate(smg_worker_retry_backoff_seconds_bucket{attempt="2"}[5m])))
```

---

### Engine Load Metrics

SMG re-exports every worker load report it receives as `smg_engine_*` gauges. By default the load monitor polls every Ready worker every `--load-monitor-interval` seconds (default `10`), so these gauges exist for any worker that reports load. With `--disable-load-monitoring`, a worker group is polled only when a load-aware routing policy, worker overload protection, or `--engine-metrics` needs the data; `--engine-metrics` forces polling for these gauges alone (see [Load Monitoring Configuration](configuration.md#load-monitoring-configuration)). gRPC and ZMQ workers answer the `GetLoads` load query; HTTP workers are read through their loads endpoint, falling back to parsing vLLM or SGLang `/metrics`.

Core gauges, one series per DP rank:

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_engine_running_requests` | Gauge | `worker`, `model`, `dp_rank`, `role` | Requests running in the engine |
| `smg_engine_waiting_requests` | Gauge | `worker`, `model`, `dp_rank`, `role` | Requests waiting in the engine |
| `smg_engine_token_usage` | Gauge | `worker`, `model`, `dp_rank`, `role` | KV-cache token usage (0.0-1.0) |
| `smg_engine_gen_throughput` | Gauge | `worker`, `model`, `dp_rank`, `role` | Generation throughput (tokens/s) |
| `smg_engine_cache_hit_rate` | Gauge | `worker`, `model`, `dp_rank`, `role` | Prefix-cache hit rate (0.0-1.0) |

On the core gauges (and `smg_engine_kv_capacity_tokens`), `role` is the worker's registered role: `prefill`, `decode`, or `null` for regular and encode workers (`null` being the engines' own spelling of a worker that is neither prefill nor decode).

PD gauges, emitted only for ranks whose report carries a disaggregation section:

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_engine_pd_kv_transfer_latency_ms` | Gauge | `worker`, `role`, `dp_rank` | KV transfer latency (ms) |
| `smg_engine_pd_kv_transfer_speed_gb_s` | Gauge | `worker`, `role`, `dp_rank` | KV transfer speed (GB/s) |
| `smg_engine_pd_prefill_queue_reqs` | Gauge | `worker`, `role`, `dp_rank` | Requests in the prefill queue |
| `smg_engine_pd_decode_queue_reqs` | Gauge | `worker`, `role`, `dp_rank` | Requests in the decode queue |

On the PD gauges, `role` is the engine-reported role (`prefill`, `decode`, or `null`), not the registered one. Values are whatever the engine reports, so which fields are meaningful depends on the engine. The same load snapshot is available as JSON from `GET /loads` on the main port.

While a worker stays registered without a live load feed — its status left `Ready`, or a replacement at the same address has not yet published its own load — its `smg_engine_*` gauges are set to `-1`, so filter with `>= 0` when you aggregate them. A removed worker's series are dropped from the scrape entirely (see [Removed workers](#removed-workers)).

#### `smg_engine_kv_capacity_tokens`

Engine-reported KV cache capacity in tokens, by worker, model and DP rank: the denominator of `smg_engine_token_usage`. Absent while the engine has not reported it (a load record that carries only the core figures keeps the last reported value); divided by `smg_kv_block_size_tokens` it is the engine's total KV blocks.

| Type | Labels |
|------|--------|
| Gauge | `worker`, `model`, `dp_rank`, `role` |

#### `smg_engine_load_polls_total`

Load-monitor tick decisions, by worker and mode: `poll` (no pushed load record on file, the worker is asked), `fallback` (the pushed records are older than the tick interval, the worker is asked), `skipped_fresh_push` (the worker's KV event stream pushed its load within the interval; no load query).

| Type | Labels |
|------|--------|
| Counter | `worker`, `mode` |

#### `smg_engine_load_values_dropped_total`

Named values of pushed load records and polled load answers dropped at the report's bounds, by worker: an entry past the first 64 of a list, an empty name, a name over 63 bytes, a unit over 31 bytes, a value that is not finite, a name the list states again, or an entry of an answer that is no named value.

| Type | Labels |
|------|--------|
| Counter | `worker` |

```promql
# KV-cache usage per worker (a worker out of Ready reports -1)
max by (worker) (smg_engine_token_usage >= 0)

# Requests waiting in engines, per model
sum by (model) (smg_engine_waiting_requests >= 0)
```

---

## Layer 4: Discovery Metrics

Metrics for worker service discovery. A provider selected with `--service-discovery` or `--discovery-provider` emits them, as does the Kubernetes InferencePool provider of Gateway API mode (`--gateway-api`), which needs neither flag. The `source` label names the provider: `kubernetes`, `inference_pool`, `file`, `slurm`, or `consul`. See [Service Discovery](../concepts/architecture/service-discovery.md#monitoring).

### `smg_discovery_registrations_total`

Worker registrations submitted by the discovery reconciler.

| Type | Labels |
|------|--------|
| Counter | `source`, `result` |

Results: `success` (the registration job was queued), `failed`

---

### `smg_discovery_deregistrations_total`

Worker removals submitted by the reconciler.

| Type | Labels |
|------|--------|
| Counter | `source`, `reason` |

Reasons: `reconciled`

---

### `smg_discovery_sync_duration_seconds`

Duration of a reconcile pass that added or removed workers.

| Type | Labels |
|------|--------|
| Histogram | `source` |

---

### `smg_discovery_workers_discovered`

Workers the reconciler currently wants registered.

| Type | Labels |
|------|--------|
| Gauge | `source` |

---

### `smg_discovery_snapshot_errors_total`

Discovery source observations rejected, by source and reason: `unreadable` (the source could not be read: a failed request, a failed command, an unreadable file) or `invalid` (it was read but did not parse as a snapshot). A read that fails leaves the last good snapshot in place, so a broken source never removes a worker.

| Type | Labels |
|------|--------|
| Counter | `source`, `reason` |

---

### `smg_discovery_skipped_total`

Discovered workers left out of an otherwise good snapshot, by source and reason: `invalid` (a record the provider could not turn into a worker) or `conflict` (a record that collides with another). Counted on every read; a skip is logged when it first appears.

| Type | Labels |
|------|--------|
| Counter | `source`, `reason` |

---

## Layer 5: MCP Tool Metrics

Metrics for Model Context Protocol tool execution.

### `smg_mcp_tool_calls_total`

MCP tool invocations.

| Type | Labels |
|------|--------|
| Counter | `model`, `tool_name`, `result` |

Results: `success`, `error`

```promql
# Tool success rate
sum(rate(smg_mcp_tool_calls_total{result="success"}[5m])) / sum(rate(smg_mcp_tool_calls_total[5m]))

# Most used tools
topk(10, sum by (tool_name) (rate(smg_mcp_tool_calls_total[5m])))
```

---

### `smg_mcp_tool_duration_seconds`

Tool execution duration.

| Type | Labels |
|------|--------|
| Histogram | `model`, `tool_name` |

---

### `smg_mcp_servers_active`

MCP servers the gateway is connected to, updated when a server is registered.

| Type | Labels |
|------|--------|
| Gauge | None |

---

### `smg_mcp_tool_iterations_total`

Tool-loop iterations in the Responses API and Anthropic Messages MCP loops.

| Type | Labels |
|------|--------|
| Counter | `model` |

---

## Routing Policy Metrics

Decision counters and state gauges of the routing policies and the policy engine. See [Load Balancing](../concepts/routing/load-balancing.md) for the policies themselves.

### `smg_policy_inflight_reconciled_total`

Bookings a policy released at the per-poll reconciliation of its in-flight accounting because their completion never arrived, by policy name (as `smg_worker_selection_total` carries it).

| Type | Labels |
|------|--------|
| Counter | `policy` |

### `smg_policy_shadow_decisions_total`

Shadow decisions of the policy engine beside live ones. A shadow is due beside each live decision of a binding that names a shadow profile: the engine decides the shadow alongside and counts how the two compare. Only the live decision serves the request.

Under [Grand Central](../concepts/routing/load-balancing.md#grand-central), a binding names its shadow in the policy document under `bindings[].shadow`: a profile name for a `single` binding, or a map of `prefill`/`decode` to profile names for a binding that plans a pair (`pd-pair` or `epd`). A side the map leaves out is not shadowed, and the encode side takes no shadow.

A gateway publishes the family only when it runs a policy engine: a gateway on the classic routing policies publishes no such series, and neither does one whose document names no shadow. The standalone [Grand Central controller](grand-central-controller.md#metrics) publishes the same family, with the same labels, on its own `/metrics`.

| Type | Labels |
|------|--------|
| Counter | `binding`, `side`, `kind` |

`binding` is the binding's position in the policy document, from `0`. `15` stands for every binding from the sixteenth on: those bindings share one count.

`side` is which live decision the shadow was due beside:

| `side` | Meaning |
|--------|---------|
| `single` | Beside a single request's decision |
| `prefill` | Beside the prefill side of a PD pair, at the pair's first decision |
| `decode` | Beside the decode side of a PD pair, at the pair's first decision |
| `decode-again` | Beside a decode decided again after its prefill |

A binding that names a decode-side shadow has series under both `decode` and `decode-again`: the shadow beside a decode decided again counts under `decode-again`, never under `decode`.

`kind` is how the shadow's decision stood beside the live one:

| `kind` | Meaning |
|--------|---------|
| `agreed` | The same first target, or the same outcome without a pick |
| `other-target` | Both picked, and the first targets differ |
| `other-outcome` | One picked, shed or queued where the other did something else |
| `skipped` | The shadow was due and not asked |

A shadow is skipped, for example, when less than 1 ms of the request's stated time budget remains, when the shadow profile would need cached-block data of its own (`cache_aware` is not shadowed behind `least_load` or `random`), or when a pair's side was placed by the binding's sessions rule or its picker's session assignment.

The counts are read from the engine at each scrape, not on any request's path. Every binding that names a shadow has all of its series — the four kinds, for each side its shadow is due beside — at zero from the first scrape, before any request.

Each scrape adds a count's growth since the scrape before, so a series only rises. When a new policy document is put in force, the engine's counts restart at zero but the published series carry on from where they stood: the first counts read under the new document are added whole. What the previous document counted after its last scrape is not published.

A shadow that panics is not counted here: the live decision serves the request as decided, and the panic counts in [`smg_policy_faults_total`](#smg_policy_faults_total) under `kind="decision"`.

```promql
# Shadow disagreement rate by binding and side
sum by (binding, side) (rate(smg_policy_shadow_decisions_total{kind=~"other-target|other-outcome"}[5m]))
  / sum by (binding, side) (rate(smg_policy_shadow_decisions_total{kind!="skipped"}[5m]))
```

### `smg_policy_faults_total`

Panics the policy engine held and counted, by kind. [Grand Central](../concepts/routing/load-balancing.md#grand-central) catches a panic in a decision, in a stage hearing one of the engine's events, or in a step of the engine's own upkeep: the panic is counted here instead of taking the gateway down.

| Type | Labels |
|------|--------|
| Counter | `kind` |

| `kind` | Meaning |
|--------|---------|
| `decision` | A decision — a live one, or a [shadow](#smg_policy_shadow_decisions_total) decided beside a live one |
| `event` | A stage hearing a lease event (the lease's issue, the request's dispatch, the request's completion, the lease's release) or a change of worker membership |
| `upkeep` | A step of the engine's own upkeep: its periodic sweep, a step of following the worker registry, the handling of a worker's load report, or the filling of a worker list |

A live decision that panics places nothing: its request fails with `500` (`grand_central_decision_failed`), which the gateway does not retry, and the gateway logs `Grand Central refused a decision` at `warn`, rate-limited per model. Count faults by this family, not by log lines.

A shadow's panic costs its request nothing — the live decision serves the request as decided — and counts here, not in the shadow family.

A stage's panic at an event also costs the request nothing: the request keeps its decision and its lease, and a registration, removal or document application the event was part of goes on. Only the stages after the one that panicked miss the event.

A panic in an upkeep step cuts that step short for the round — what the step had already done stands — and the upkeep goes on.

A gateway publishes the family only when it runs a policy engine: on the classic routing policies it publishes no such series. The standalone [Grand Central controller](grand-central-controller.md#metrics) publishes the same family, with the same kinds, on its own `/metrics`.

All three series are published at zero from the first scrape, before any fault, so `absent()` alerts stay quiet and `increase()` catches the first one. The counts are read from the engine at each scrape, not on any request's path, and each scrape sets a series to the engine's count as read, so a series never falls.

The engine counts for its whole life, under every policy document: putting a new document in force does not reset the counts. Unlike the shadow counts, these series lose nothing to a document replacement — what the engine counted after the last scrape is published whole at the next.

```promql
# Policy engine faults per second, by kind
sum by (kind) (rate(smg_policy_faults_total[5m]))
```

### `smg_router_controller_ask_duration_seconds`

Time from the start of an ask to the [Grand Central controller](grand-central-controller.md) until the answer or the end of the wait, one sample per newly queued frame, by `kind` (`single`, `pair`, `decode`) and `outcome`: `answered` (a readable decision or Busy within the wait) or `unanswered` (a timeout, cancellation, session loss, or unreadable reply). A placement the gateway makes without asking — no session, no credit, or the session ended before the frame was queued — records no sample. Uses the default duration buckets (`--prometheus-duration-buckets` applies).

| Type | Labels |
|------|--------|
| Histogram | `kind`, `outcome` |

### Grand Central Engine Series

A gateway that runs the Grand Central policy engine appends further `smg_policy_*` families to each `/metrics` scrape as text rendered from the engine at the scrape, so names removed from the policy document disappear from the page. The standalone Grand Central controller publishes the same families on its own `/metrics`; see the [Grand Central Controller Reference](grand-central-controller.md#metrics).

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_policy_spec_generation` | Gauge | None | The generation of the policy spec the engine runs |
| `smg_policy_spec_apply_total` | Counter | `result` | Policy spec documents handed to the engine, by result (`applied`, `rejected`) |
| `smg_policy_hosts` | Gauge | None | Hosts deciding alone under the policy spec, as last stated to the engine (`0`: none stated) |
| `smg_policy_hosts_wait_seconds` | Gauge | None | How long the spec in force waited, or has waited so far, for a first count of hosts (`0`: it never waited) |
| `smg_policy_session_table_full_total` | Counter | None | Keyed decisions a full session table turned away at lookup |
| `smg_policy_sheds_total` | Counter | `reason`, `name` | Sheds answered, by reason (`saturated`, `flow-limit`, `no-endpoints`, `policy-declined`, `deadline`) and the stage or check that stopped the decision; a row shows from its first refusal, and the engine keeps 64 names before counting later ones under `name="other"` |
| `smg_policy_tenant_priority_cut_total` | Counter | None | Requests whose stated priority band was cut to their tenant's highest, counted at their first decision; rendered at zero from the first scrape while the policy document states or reads priority, absent otherwise |
| `smg_policy_placed_without_controller_total` | Counter | `reason` | Requests a gateway under a controller placed by itself, by why (for example `late` or `busy`); zero rows are omitted |
| `smg_policy_without_controller_seconds` | Gauge | None | How long a gateway under a controller has had no session with one (`0` while a session stands); absent until the gateway's controller link starts |
| `smg_policy_worker_list_age_seconds` | Gauge | None | How long ago the gateway last wrote the worker list it follows; absent until the first write |

A policy document that holds an `admitted` section renders its admission families too. `band` is a band's number, or `other` outside the contract's bands:

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_policy_admission_requests_total` | Counter | `admission`, `band`, `result` | Requests of a held band by their first answer (`passed`, `would-hold`, `held`, `full`, `closed`, `band-full`) |
| `smg_policy_admission_tickets_total` | Counter | `admission`, `band`, `end` | Tickets by their end (`turn`, `waited`, `closed`, `client`, `abandoned`, `aged`) |
| `smg_policy_admission_preempted_total` | Counter | `admission`, `band`, `by_band` | Placed requests an arrival put out: `band` is the placed request's, `by_band` the arrival's |
| `smg_policy_admission_held` | Gauge | `admission` | The tickets held now |
| `smg_policy_admission_wait_seconds` | Histogram | `admission` | How long a ticket waited; fixed buckets `0.01, 0.05, 0.1, 0.5, 1, 5, 10, 30, 60, 300, 900, 3600` seconds (`--prometheus-duration-buckets` does not apply) |
| `smg_policy_admission_load_limit_use_ratio` | Gauge | `admission`, `model`, `role`, `load_limit` | The summed load of the workers a load limit counts, over their summed limits; each worker is judged by itself, so a value under 1 does not say every worker has capacity |
| `smg_policy_admission_load_limit_workers` | Gauge | `admission`, `model`, `role`, `load_limit` | The workers a load limit counts; `0` means no worker qualified |
| `smg_policy_admission_load_limit_workers_without_window` | Gauge | `admission`, `model`, `role`, `load_limit` | Counted workers that state no running window: each always has capacity, and the use ratio leaves it out |
| `smg_policy_admission_rate_limit_requests_total` | Counter | `admission`, `rate_limit`, `result` (and `amount` where the limit charges by amount) | Requests at their first decision, by a rate limit's answer |
| `smg_policy_admission_rate_limit_counters` | Gauge | `admission`, `rate_limit` | The counters a rate limit holds now |
| `smg_policy_admission_rate_limit_tokens_total` | Counter | `admission`, `rate_limit`, `kind` | Tokens of a rate limit's charged requests at their ends, by kind |

### Cache-Aware Policy Metrics

The branch counter, the match-ratio histogram, and the two selection families below are recorded for each cache-aware decision made from the approximate prefix trees (`--cache-index tree`, the default) or from the KV-event index (event mode). Decisions in hash mode, and selections made while KV-cache imbalance suspends affinity, record none of them. Each of these series carries a `selection` label: the name of the selection policy that decided (`--selection-policy`, whose default and only catalog entry is `cache-aware-default`), or `engine` where the [Grand Central](../concepts/routing/load-balancing.md#grand-central) policy engine placed the request. The tree gauges are refreshed after each eviction pass (`--eviction-interval`, default `120` seconds; the pip `smg launch` also accepts the spelling `--eviction-interval-secs`). See [Cache-Aware Routing](../concepts/routing/cache-aware.md).

#### `smg_cache_aware_policy_branch_total`

Outcome of each cache-aware routing decision, by selection policy and branch.

| Type | Labels |
|------|--------|
| Counter | `selection`, `branch` |

Tree-mode branches:

| `branch` | Meaning |
|----------|---------|
| `tree_match` | Routed to a worker that holds the matched prefix |
| `spill` | The match ratio was above `--cache-threshold`, but the request went to a worker that does not hold the prefix |
| `expected_wait_fallback` | The match ratio was at or below `--cache-threshold`, so the worker was chosen by load |
| `first_healthy_fallback` | Selection returned no worker and the request fell back to the first healthy worker |

Event-mode branches:

| `branch` | Meaning |
|----------|---------|
| `event_hit` | The chosen worker holds at least one of the request's blocks |
| `event_miss` | No healthy worker held any of the request's blocks |
| `event_spill` | Workers held blocks of the request, but the chosen worker holds none |
| `warmup_slice` | A thin-overlap request routed to a warming worker: a share of the misses is sliced off to warm cold caches |
| `warmup_divert` | A cache hit diverted to a thin (warming) worker |

#### `smg_cache_aware_match_ratio`

The predicted overlap of each cache-aware routing decision as a ratio (0.0-1.0), one observation per decision, by selection. In tree mode it is the best prefix match in the tree (matched length over input length, whatever branch the decision took); in event mode the chosen worker's overlap in blocks over the request's blocks (0 where the chosen worker holds none: a miss, a spill, a warm-up placement). Under `selection="engine"` it is the share of the request's blocks that the policy engine's placement states the chosen worker holds, one observation per placement that states a share. Buckets are the deciles `0, 0.1, ..., 1.0`; the `le="0"` bucket counts decisions with no predicted overlap at all.

| Type | Labels |
|------|--------|
| Histogram | `selection` |

#### `smg_selection_decisions_total`

Prefill and single-worker picks a cache-aware decision made in tree or event mode, by selection policy and the pick's outcome against the deepest prefix any worker the decision read holds, as the tree or KV index held it at the decision (blocks the selection's accounting only predicts are not held). Picks, not requests: a pick a later pass of the same request replaces is counted too, and a pair's decode-side pick is not counted.

| Type | Labels |
|------|--------|
| Counter | `selection`, `outcome` |

| `outcome` | Meaning |
|-----------|---------|
| `miss` | No worker the decision read holds a prefix of the request |
| `deepest_holder` | The pick holds the deepest prefix the decision read |
| `shallower_holder` | The pick holds a shorter prefix than the deepest the decision read |
| `non_holder` | The pick holds no prefix of the request, the decision having read every holder |
| `not_deepest` | The pick is not among the deepest holders gathered and its own depth was not read: it may hold a shorter prefix, none, or one as deep where the gather sampled many tied holders |

#### `smg_selection_time_to_first_token_seconds`

Time to first token of streamed answers, by the selection policy and outcome of the prefill or single-worker pick they answered from, and the model `smg_router_ttft_seconds` labels them with. gRPC pipeline only: the same clock as `smg_router_ttft_seconds`, on the fine buckets of `smg_router_time_to_first_token_seconds` (`--prometheus-duration-buckets` does not apply).

| Type | Labels |
|------|--------|
| Histogram | `model`, `selection`, `outcome` |

#### `smg_cache_tree_chars`

Size of the string tree (HTTP requests) per model, summed across tenants (workers): for each worker, the characters of the nodes it stands on plus 1,024 per node — the measure `--max-tree-size` bounds, not the cached characters alone. A prefix held by three workers counts three times.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_cache_tree_tokens`

Tokens cached in the token tree (gRPC requests) per model, summed across tenants.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_cache_tree_tenants`

Tenants (workers) present in each tree.

| Type | Labels |
|------|--------|
| Gauge | `model`, `tree` |

`tree`: `string`, `token`

#### `smg_cache_placement_entries`

Placement keys with at least one live holder, per model, in hash mode (`--cache-index hash`). Refreshed by the sweep that runs every `--eviction-interval` seconds and drops holders not touched within `--cache-ttl-secs`.

| Type | Labels |
|------|--------|
| Gauge | `model` |

#### `smg_cache_aware_prefix_margin_held_total`

Cache-aware affinity picks that the spill gate's swing-sized margin alone would have spilled, kept on their holder by the price of the prefix it holds (`--balance-prefix-margin-tokens`).

| Type | Labels |
|------|--------|
| Counter | None |

```promql
# Cache-aware decisions by branch
sum by (branch) (rate(smg_cache_aware_policy_branch_total[5m]))

# Median predicted overlap
histogram_quantile(0.5, sum by (le) (rate(smg_cache_aware_match_ratio_bucket[5m])))

# P99 TTFT of answers whose pick held the deepest prefix, against the misses
histogram_quantile(0.99, sum by (outcome, le) (rate(smg_selection_time_to_first_token_seconds_bucket{outcome=~"deepest_holder|miss"}[5m])))

# Token-tree size per model
smg_cache_tree_tokens
```

---

### Sticky Session and Manual Policy Metrics

The `manual` policy and sticky sessions (`--routing-key-override`) share these metrics. See [Sticky Sessions](../concepts/routing/sticky-sessions.md). Under [Grand Central](../concepts/routing/load-balancing.md#grand-central), [`smg_manual_policy_cache_entries`](#smg_manual_policy_cache_entries) is still written, but shows the size of the policy engine's session table; [`smg_routing_key_source_total`](#smg_routing_key_source_total) is still counted for the requests the engine itself places.

#### `smg_manual_policy_branch_total`

Decision branch for keyed routing.

| Type | Labels |
|------|--------|
| Counter | `branch` |

| `branch` | Meaning |
|----------|---------|
| `occupied_hit` | The key is pinned to a healthy worker, which gets the request |
| `occupied_miss` | The key is pinned, but no pinned worker is healthy; a new worker is chosen |
| `vacant` | First request for this key; a worker is assigned and pinned |
| `cap_respill` | Sticky sessions only: the pinned worker is at the per-key in-flight cap, so the request is reassigned |
| `no_routing_id` | `manual` policy only: the request carries no routing key |
| `no_healthy_workers` | No healthy worker is available |

#### `smg_manual_policy_cache_entries`

Entries in the routing-key map of the `manual` policy, or of the sticky-session map when `--routing-key-override` is on.

| Type | Labels |
|------|--------|
| Gauge | None |

Under [Grand Central](../concepts/routing/load-balancing.md#grand-central) (`--grand-central on`), the gauge instead shows the size of the policy engine's session table: the keys the table holds, each recorded when a sessions rule reads the key to decide a request, whether or not the request is placed. Any binding's sessions rule feeds the table — the `manual` preset carries one, `--routing-key-override` becomes one under most other policies, and a supplied document can name its own — so the `manual` in the gauge's name is historical there. A gateway running the engine creates no classic `manual` policy or sticky-session map, so nothing else updates the gauge.

One table holds every model's keys: the same routing key can count once for each model, and once for each side of a pair the rule covers. The table is full at 4,194,304 keys — one shared cap, while each classic `manual` policy's cache has that cap of its own. A full table records no new key, and requests whose keys it does not hold are placed without a pin until keys leave the table. Applying a document with no sessions rule does not clear the table: keys recorded under an earlier document's rule stay until they leave, and the gauge keeps showing them.

The count is read from the engine at each scrape, not on any request's path, and the gauge is set to that reading. It is published from the first scrape, at `0` while the table holds no key — including under a document with no sessions rule. With Grand Central off, scrapes leave the gauge alone: the `manual` policy or sticky-session map updates it as described above.

#### `smg_routing_key_source_total`

Which source supplied the sticky routing key for a keyed request. With Grand Central off, recorded when `--routing-key-override` is on and the policy is not `manual` or `consistent_hashing` (those read the key themselves). The count is taken as the override's sticky selection starts, so a keyed request counts even when no healthy worker is then found.

| Type | Labels |
|------|--------|
| Counter | `source` |

Sources: `rid` (the request body's `rid`, with per-turn and per-retry suffixes stripped), `header` (the `--routing-key-headers`, default `x-smg-routing-key`)

Under [Grand Central](../concepts/routing/load-balancing.md#grand-central) (`--grand-central on`), the gateway keeps counting this metric for the requests its own policy engine places. A placed request counts once for each side whose sessions rule read its key as an override: a single request counts once, a prefill/decode pair once per side the rule covers, and an [EPD](../concepts/routing/pd-disaggregation.md#epd-encode-prefill-decode) request once per covered side of its prefill/decode pair; an encode item never counts.

The count is the same whether the rule is the one `--routing-key-override` becomes or one a supplied document names: a supplied document's rule counts even with the flag off, and `header` then means whichever header that rule reads the key from. The `manual` and `consistent_hashing` presets still count nothing — they place keyed requests by the key themselves, so no rule overrides them.

The engine's count follows its placements. A keyed request the engine refuses counts nothing. Neither does a side steered to the worker with the fewest in-flight requests because every worker in its pool was vetoed ([overload protection](../concepts/reliability/overload-protection.md)): that placement is decided before the rule reads the key. Two more placements count nothing even though the rule read the key: a request whose key a full session table has no room for, and one whose pinned worker is at the per-key in-flight cap and is then placed on another worker also at the cap.

Nothing is counted when a [Grand Central controller](grand-central-controller.md#a-gateway-under-the-controller) decides the request's worker: only the gateway's own placements count, including the ones it decides itself when it has no session with the controller, no answer in time, or no target it can send to.

#### `smg_worker_routing_keys_active`

Distinct routing keys with requests in flight on each worker.

| Type | Labels |
|------|--------|
| Gauge | `worker` |

---

### Hash Policy Metrics

#### `smg_consistent_hashing_policy_branch_total`

Decision branch of the `consistent_hashing` policy.

| Type | Labels |
|------|--------|
| Counter | `branch` |

| `branch` | Meaning |
|----------|---------|
| `target_worker_hit` | `X-SMG-Target-Worker` gave the index of a healthy worker |
| `target_worker_miss` | `X-SMG-Target-Worker` gave an invalid index or an unhealthy worker; no worker is selected |
| `routing_key_hit` | Routed by the consistent hash of the routing key |
| `implicit_key_hit` | No routing key; routed by the consistent hash of an implicit key — the `x-forwarded-for` header, or `cookie` without one |
| `random_fallback` | No routing key and no implicit key; a random healthy worker was chosen |
| `no_healthy_workers` | No workers were available |

#### `smg_prefix_hash_policy_branch_total`

Decision branch of the `prefix_hash` policy.

| Type | Labels |
|------|--------|
| Counter | `branch` |

| `branch` | Meaning |
|----------|---------|
| `ring_hit` | The hash-ring owner of the prefix had acceptable load |
| `load_balance_walk` | The ring owners were overloaded, so the request went to the least-loaded acceptable worker |
| `fallback_least_load` | No hash ring was available; the least-loaded worker was chosen |
| `no_routing_key` | Nothing to hash; the least-loaded worker was chosen |
| `no_healthy_workers` | No healthy worker was available |

---

## Priority Scheduler Metrics

With `--priority-scheduler-enabled`, the priority scheduler replaces the concurrency limiter and exports its own metrics: `smg_scheduler_admit_total`, `smg_scheduler_queue_wait_seconds`, `smg_scheduler_preemption_total`, `smg_scheduler_clamp_total`, `smg_scheduler_unknown_priority_value_total`, `smg_scheduler_starvation_promotion_total`, `smg_scheduler_inflight`, `smg_scheduler_queue_depth`, `smg_scheduler_queue_size_limit`, `smg_scheduler_utilization`, and `smg_scheduler_class_capacity_pressure`. Their types, labels, and values are listed in the [Priority Scheduler Reference](priority-scheduler.md#metrics).

`smg_scheduler_queue_wait_seconds` has no configured buckets, so it is exported as a summary (`quantile` series plus `_sum` and `_count`).

---

## RL Control Plane Metrics

Emitted only when the RL control plane is mounted with `--enable-rl`. See [RL Control Plane](../getting-started/rl-control-plane.md).

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_rl_control_calls_total` | Counter | `op`, `result` | Control calls proxied to engines |
| `smg_rl_control_call_duration_seconds` | Histogram | `op` | Latency of one proxied control call |
| `smg_rl_fanout_total` | Counter | `result` | Fan-out requests |
| `smg_rl_fanout_duration_seconds` | Histogram | None | Wall time of one fan-out request |

- `op`: one of `pause_generation`, `continue_generation`, `update_weights_from_disk`, `update_weights_from_tensor`, `update_weights_from_distributed`, `init_weights_update_group`, `destroy_weights_update_group`, `update_weight_version`, `flush_cache`, `abort_request`, `release_memory_occupation`, `resume_memory_occupation`, `pause`, `resume`, `sleep`, `wake_up`, `collective_rpc`, `server_info`, `get_server_info`, `health`; any other path is `other`
- `result` for control calls: `ok` (2xx from the engine), `upstream_error` (non-2xx), `timeout` (no answer within `--rl-control-timeout-secs`), `unreachable`
- `result` for fan-outs: `ok` (every target succeeded), `partial` (at least one target failed), `no_match` (the selector matched no worker)

```promql
# Failed control calls by operation
sum by (op, result) (rate(smg_rl_control_calls_total{result!="ok"}[5m]))
```

---

## HA Mesh Metrics

Emitted when the HA mesh is enabled (`--enable-mesh`). These names use the `router_` prefix rather than `smg_`. See [High Availability](../concepts/architecture/high-availability.md).

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `router_mesh_peer_connections` | Gauge | `peer` | Recorded by the node that accepts a sync stream: `1` while the stream from the peer is open, `0` after it ends |
| `router_mesh_peer_reconnects_total` | Counter | `peer` | Accepted sync streams from the peer that ended |
| `router_mesh_sync_round_duration_seconds` | Histogram | `peer` | Duration of one outbound sync round to the peer, recorded by the dialing node |

`router_mesh_peer_connections` is set only once the peer has identified itself, so every series carries a peer name:

```promql
# Active peer links
count(router_mesh_peer_connections == 1)
```

---

## Metric Names That Never Appear

The following names do not exist in SMG and never appear on `/metrics`. Remove them from dashboards and alerts carried over from older releases:

- `smg_router_stage_duration_seconds`
- `smg_worker_connections_active`
- `smg_db_operations_total`, `smg_db_operation_duration_seconds`, `smg_db_connections_active`, `smg_db_items_stored`
- `router_mesh_store_cardinality`, `router_mesh_store_hash`, `router_rl_drift_ratio`, `router_lb_drift_ratio`

`router_mesh_peer_ack_total` and `router_mesh_peer_nack_total` are registered and count incoming legacy ACK and NACK stream messages, but SMG nodes never send those messages, so these two series also stay absent.

---

## Dashboard Queries Summary

| Metric | Query |
|--------|-------|
| Request rate | `sum(rate(smg_http_requests_total[5m]))` |
| Error rate | `sum(rate(smg_http_responses_total{status_code=~"5.."}[5m])) / sum(rate(smg_http_responses_total[5m]))` |
| P99 latency | `histogram_quantile(0.99, sum by (le) (rate(smg_http_request_duration_seconds_bucket[5m])))` |
| TTFT P50 | `histogram_quantile(0.5, sum by (le) (rate(smg_router_ttft_seconds_bucket[5m])))` |
| Tokens/sec | `sum(rate(smg_router_tokens_total[5m]))` |
| Healthy workers | `count(smg_worker_health == 1)` |
| Open circuits | `count(smg_worker_cb_state == 1)` |
| Rate limit rejections | `sum(rate(smg_http_rate_limit_total{result="rejected"}[5m]))` |
| Admission queue depth | `smg_admission_queue_depth` |
| Overload sheds | `sum by (stage) (rate(smg_worker_overload_shed_total[5m]))` |
| PD admission sheds | `rate(smg_pd_admission_sheds_total[5m])` |
| Tokenizer cache hit ratio | `sum by (layer) (rate(smg_tokenizer_cache_lookups_total{result="hit"}[5m])) / sum by (layer) (rate(smg_tokenizer_cache_lookups_total[5m]))` |
| Allocator resident memory | `smg_allocator_resident_bytes` |
| Event-loop stalls | `rate(smg_tokio_event_loop_stalls_total[5m])` |
| MCP tool success rate | `sum(rate(smg_mcp_tool_calls_total{result="success"}[5m])) / sum(rate(smg_mcp_tool_calls_total[5m]))` |

---

## Histogram Buckets

Default buckets (29 buckets from 1 ms to 7200 s) apply to every histogram whose name ends in `duration_seconds`, `ttft_seconds`, or `tpot_seconds`, and to `smg_router_dispatch_wait_seconds`, `smg_router_dispatch_wait_after_body_seconds`, and `smg_pd_admission_wait_seconds`:

```
0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0,
10.0, 15.0, 30.0, 45.0, 60.0, 90.0, 120.0, 180.0, 240.0, 300.0,
480.0, 900.0, 1200.0, 1800.0, 2700.0, 3600.0, 5400.0, 7200.0
```

Configure custom buckets for these histograms via CLI:

```bash
smg launch --prometheus-duration-buckets 0.01 0.1 0.5 1 5 10
```

Histograms with buckets of their own, fixed in the code:

| Histogram | Buckets |
|-----------|---------|
| `smg_tokio_event_loop_delay_seconds` | 0, 1 ms, 5 ms, 10 ms, 25 ms, 50 ms, 100 ms, 250 ms, 500 ms, 1 s |
| `smg_cache_aware_match_ratio` | deciles, 0 to 1 |
| `smg_router_time_to_first_token_seconds`, `smg_selection_time_to_first_token_seconds` | 10 ms, 15 ms, 20 ms, 30 ms, 50 ms, 75 ms, 100 ms, 150 ms, 200 ms, 300 ms, 500 ms, 750 ms, 1 s, 1.5 s, 2 s, 3 s, 5 s, 7.5 s, 10 s, 20 s, 30 s, 60 s, 120 s |
| `smg_router_request_time_per_output_token_seconds` | 1 ms, 1.5 ms, 2 ms, 3 ms, 5 ms, 7.5 ms, 10 ms, 15 ms, 20 ms, 30 ms, 50 ms, 75 ms, 100 ms, 150 ms, 200 ms, 300 ms, 500 ms, 750 ms, 1 s, 2.5 s, 10 s |
| `smg_kv_event_lag_seconds` | 0.1 ms, 0.25 ms, 0.5 ms, 1 ms, 2.5 ms, 5 ms, 10 ms, 25 ms, 50 ms, 100 ms, 250 ms, 500 ms, 1 s, 2.5 s, 5 s, 10 s, 30 s, 60 s |
| `smg_kv_index_lookup_seconds`, `smg_kv_event_apply_seconds` | doubling from 0.5 µs to 16.384 ms, then 65.536 ms and 262.144 ms |
| `smg_worker_retry_backoff_seconds` | 10 ms, 25 ms, 50 ms, 100 ms, 250 ms, 500 ms, 1 s, 2.5 s, 5 s, 10 s, 30 s, 60 s |
| `smg_symphony_malformed_bytes` | 1, 4, 16, 64, 256, 1024, 4096, 16384, 65536 bytes |
| `smg_mm_processing_seconds`, `smg_mm_media_fetch_seconds` | 0.5 ms, 1 ms, 2.5 ms, 5 ms, 10 ms, 25 ms, 50 ms, 100 ms, 250 ms, 500 ms, 1 s, 2.5 s, 5 s, 10 s, 30 s |
| `smg_mm_media_per_request` | 1, 2, 3, 4, 5, 6, 8, 10, 16, 32, 64 items |
| `smg_mm_request_images` | 0, 1, 2, 3, 5, 8, 12, 20, 30, 50, 100, 200 images |

A histogram that matches none of these rules is exported as a Prometheus summary instead (`quantile` series over a rolling one-minute window, plus `_sum` and `_count`): `smg_scheduler_queue_wait_seconds` and `smg_pd_prefill_admission_wait_seconds`.

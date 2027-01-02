---
title: Servicer Metrics Reference
---

# Servicer Metrics Reference

The Rust servicer, the worker-side process that serves an engine to the gateway, exports Prometheus families of its own, `smg_servicer_*`, on a listener of its own. They are not on the gateway's `/metrics` (see the [Metrics Reference](metrics.md)): the servicer is another process, with its own recorder, so a process that hosts a servicer beside another metrics user never shares a registry, and two servicers in one process keep two.

The listener serves `GET /metrics` when the servicer is given a metrics address. On the vLLM and SGLang launchers that is `--metrics-port`, with `--metrics-host` for the host, and SMG's TensorRT-LLM launcher (`python -m smg_grpc_servicer.trtllm`) takes the same flags; TensorRT-LLM's own `trtllm-serve --grpc --grpc-protocol smg` entrypoint takes no such flags, so the variables below give its address. On the TokenSpeed launcher it is `--servicer-metrics-port` and `--servicer-metrics-host`: TokenSpeed's `--metrics-port` and `--metrics-host` configure the engine's own metrics endpoint and are forwarded to the engine unchanged under either servicer implementation. Without the flags, the launcher's variables `SMG_<ENGINE>_SERVICER_METRICS_PORT` and `SMG_<ENGINE>_SERVICER_METRICS_HOST` (`ENGINE` the launcher's name in upper case) give the address; without either, no endpoint. When neither the flag nor the variable gives a host, the gRPC listener's host is used, or every interface when that too is unset. Port `0` binds an ephemeral port; the gRPC port itself is refused as a configuration error, and so is a metrics port with the Python servicer selected: only the Rust servicer serves the endpoint. The Rust servicer is the vLLM, SGLang and TokenSpeed launchers' default (their Python servicer is deprecated); the TensorRT-LLM launcher defaults to the engine's own Python servicer, so a TensorRT-LLM endpoint also needs the Rust servicer selected, with `--servicer-impl rust` or `SMG_TRTLLM_SERVICER_IMPL=rust`. The Rust servicer's Python classes (`smg.servicer.VllmGrpcServer` and its peers) take the address as `metrics_bind_address` (`host:port`). The listener binds beside the gRPC listener and before the engine connects, so a scrape during the engine's start answers; a busy port is a start-up error. Without a listener nothing is recorded beyond the token totals the servicer's own stats line reads. Histogram samples are drained into the rendered distributions every 5 seconds and at each scrape.

In the Helm chart, a gRPC `workers[]` entry with `metrics.enabled: true` enables the listener through the launcher's variables: the engine pod gets `SMG_<ENGINE>_SERVICER_METRICS_PORT` set to `metrics.port` (default `29100`), and the port goes on the worker's Service, which the chart's worker ServiceMonitor scrapes under `router.metrics.serviceMonitor.enabled`; see [Monitoring](../getting-started/monitoring.md#kubernetes-servicemonitor). A gRPC worker's `servicerImpl` value names an implementation explicitly and is exported as `SMG_<ENGINE>_SERVICER_IMPL`; when `servicerImpl` is unset, `metrics.enabled` exports `SMG_<ENGINE>_SERVICER_IMPL=rust`, naming the servicer that serves the endpoint. `servicerImpl: "python"` together with `metrics.enabled` is refused by the launcher before the engine starts.

Every family carries `model` (the served model) and `wire` (the engine family the servicer serves: `vllm`, `sglang`, `tokenspeed` or `trtllm`). The request families carry `rank`, the data-parallel rank the request ran on (`other` for a rank beyond the configured width, built on first use). Most series are registered when the servicer starts, per rank and per label value, so they are on the first scrape at zero; the exceptions are named in their entries: a gRPC code's error series at its first error, the cached-by-source and step-telemetry families only on the vLLM wire with the engine's scheduler stats on (the eager-steps series at a rank's first CUDA-graph report), the string-stop family only on a servicer that matches stop strings itself, the media-processing families only on the vLLM wire, the media-identity family only on the SGLang wire, its outcome series at their first count, and the realtime families only on a servicer started with a native realtime session backend. The request path never builds a key, hashes a label or takes a lock: one clock read at arrival, one clock read plus one histogram push and two atomic adds at the first output, one atomic add (and, with the inter-token histogram on, one clock read and one push) per output chunk, and one clock read plus a handful of pushes when the stream ends.

---

## Request Families

On the SGLang and TokenSpeed wires, the servicer answers a `HealthCheck` RPC by sending itself a single-token request through the ordinary request path (see [Health Checks](../concepts/reliability/health-checks.md#probes-by-worker-type)). The probe records nothing in these families — no request in the counters, refused or otherwise, no token total or histogram, no latency, and no error when it fails — so an idle worker's request families read zero however often it is probed. The one exception is the embedding probe of an SGLang model that serves no generation: admitted like a client's request, it appears in `smg_servicer_requests_active` while it is in flight, and in no other family.

### `smg_servicer_requests_total`

Requests whose stream ended, by how they ended. A fan-out (`n > 1`) is one request with the reason of its last choice to end, an abort winning.

| Type | Labels |
|------|--------|
| Counter | `rank`, `finish_reason` |

Finish reasons: `stop`, `length`, `abort`, `error` (the engine or the wire failed the request), `cut` (a shutdown cut the request while it was still open). An unknown wire value counts as `stop`.

```promql
# Requests ending per second, by reason
sum by (finish_reason) (rate(smg_servicer_requests_total[5m]))
```

### `smg_servicer_requests_refused_total`

Requests refused before they reached the engine, by reason: `duplicate_id` (the id names a request still in flight), `draining` (the servicer is draining), `invalid_argument` (the request itself was invalid), `media` (the request's media could not be processed).

| Type | Labels |
|------|--------|
| Counter | `reason` |

### `smg_servicer_requests_active`

Admitted requests still preprocessing, streaming, or unwinding an abort. Of the servicer's own health probes, only the SGLang embedding probe described above counts here while it is in flight.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_request_errors_total`

Requests that failed with a gRPC status, by its code in lower case (`internal`, `unavailable`, `cancelled`, `invalid_argument`, ...). A code's series appears at its first error; a code that never happens renders no series.

| Type | Labels |
|------|--------|
| Counter | `code` |

### `smg_servicer_prompt_tokens_total`

Prompt tokens as the engine reported them at each request's first output.

| Type | Labels |
|------|--------|
| Counter | `rank` |

### `smg_servicer_prompt_tokens_cached_total`

Prompt tokens the engine served from its prefix cache, as it reported them at each request's first output.

| Type | Labels |
|------|--------|
| Counter | `rank` |

### `smg_servicer_prompt_tokens_cached_by_source_total`

Prompt tokens found cached when the engine admitted a request, by the cache tier that supplied them, counted as vLLM's own `vllm:prompt_tokens_cached_by_source` does: the engine's local prefix-cache hits under `device`, and a KV connector's hits under the tier the connector names (`host`, `disk`, `p2p`). `external_unspecified` takes the rest — hits the engine reports without naming a tier, hits under a tier this servicer does not know, and all of a connector's hits from a vLLM before 0.32, which does not split them by tier. A preempted request's re-admission is not counted, matching the engine's own family. Counted at admission rather than at each request's first output, the family need not match `smg_servicer_prompt_tokens_cached_total`.

Registered only on the vLLM wire, and only with the engine's scheduler stats on: under `--disable-log-stats` the engine sends none — unless vLLM's `--otlp-traces-endpoint` keeps them on for tracing — so a family that would only ever read zero is not exported. When the family is registered, each rank's five `source` series are on the first scrape at zero, and each scrape adds what the engine reported since the one before.

| Type | Labels |
|------|--------|
| Counter | `rank`, `source` |

```promql
# Cached prompt tokens per second, by the tier that supplied them
sum by (source) (rate(smg_servicer_prompt_tokens_cached_by_source_total[5m]))
```

### `smg_servicer_generation_tokens_total`

Generated tokens streamed to callers.

| Type | Labels |
|------|--------|
| Counter | `rank` |

```promql
# Generated tokens per second, by rank
sum by (rank) (rate(smg_servicer_generation_tokens_total[1m]))

# Prefix-cache share of the prompt tokens
sum(rate(smg_servicer_prompt_tokens_cached_total[5m])) / sum(rate(smg_servicer_prompt_tokens_total[5m]))
```

### `smg_servicer_string_stops_total`

Requests this servicer ended on a stop string it matched itself. Registered only when the servicer matches stop strings.

| Type | Labels |
|------|--------|
| Counter | `rank` |

### `smg_servicer_time_to_first_token_seconds`

Seconds from a request's arrival at the servicer to its first output. The buckets are the edges of the engines' own time-to-first-token families (1 ms to 2560 s), so a dashboard built for an engine's server reads this family by `le`.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

```promql
# P99 time to first token at the servicer
histogram_quantile(0.99, sum by (le) (rate(smg_servicer_time_to_first_token_seconds_bucket[5m])))
```

### `smg_servicer_e2e_request_latency_seconds`

Seconds from a request's arrival at the servicer to the end of its stream. Buckets from 0.3 s to 7680 s.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

### `smg_servicer_request_time_per_output_token_seconds`

Mean seconds per generated token after the first, per request, on the servicer's clock. Buckets from 10 ms to 80 s.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

### `smg_servicer_inter_token_latency_seconds`

Seconds between consecutive output chunks of a choice, per token when a chunk carries several, on the servicer's clock. Buckets from 10 ms to 80 s. The observations sit behind a pressure sampler: above a bound of pending observations the next one is dropped and counted in `smg_servicer_metrics_dropped_total`, so a servicer nobody scrapes cannot grow the process.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

### `smg_servicer_request_prompt_tokens`

Prompt tokens per request. The token-count histograms take a 1-2-5 series of edges up to the model's context length (32768 when the engine does not report one).

| Type | Labels |
|------|--------|
| Histogram | `rank` |

### `smg_servicer_request_generation_tokens`

Generated tokens per request.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

### `smg_servicer_request_params_max_tokens`

The `max_tokens` parameter of the requests that set it.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

### `smg_servicer_request_params_n`

The `n` parameter of requests. Buckets 1, 2, 5, 10, 20.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

---

## vLLM Step Telemetry Families

Engine-step telemetry the vLLM engine reports beside its scheduler stats: request preemptions, steps run without CUDA graphs, and the KV connector's transfers. Like `smg_servicer_prompt_tokens_cached_by_source_total`, the six families are registered only on the vLLM wire, and only with the engine's scheduler stats on: an engine run with `--disable-log-stats` sends none, unless vLLM's `--otlp-traces-endpoint` keeps them on for tracing. Each carries `rank` (`other` for a rank beyond the configured width). All but `smg_servicer_eager_steps_total` are registered per rank when the servicer starts, so they are on the first scrape at zero. The counting is off the request path, and a scrape's totals are current through the engine's latest report.

### `smg_servicer_preemptions_total`

Request preemptions the engine reported, one count per preemption: a request preempted and re-queued twice counts twice.

| Type | Labels |
|------|--------|
| Counter | `rank` |

```promql
# Preemptions per second, by rank
sum by (rank) (rate(smg_servicer_preemptions_total[5m]))
```

### `smg_servicer_eager_steps_total`

Engine steps that ran eagerly, without a CUDA graph. A rank's series is not registered at start: it appears at the rank's first stats report that names the step's CUDA-graph runtime mode — vLLM reports the mode only with its CUDA-graph metrics enabled (`--cudagraph-metrics`) — so a first graphed report registers it at zero, and an engine that never reports a mode renders no series.

| Type | Labels |
|------|--------|
| Counter | `rank` |

### `smg_servicer_kv_transfer_duration_seconds`

Seconds per completed KV-connector transfer, as the connector reported them. The buckets are the time-to-first-token edges (1 ms to 2560 s). The samples sit behind a per-rank bound of samples awaiting a scrape: above it the next one is dropped and counted in `smg_servicer_metrics_dropped_total`, so a servicer nobody scrapes cannot grow the process.

| Type | Labels |
|------|--------|
| Histogram | `rank` |

```promql
# P99 KV transfer time
histogram_quantile(0.99, sum by (le) (rate(smg_servicer_kv_transfer_duration_seconds_bucket[5m])))
```

### `smg_servicer_kv_transfer_bytes_total`

Bytes the KV connector's transfers moved. The byte samples come paired with the duration samples: a transfer reported with an invalid duration or byte count adds neither, and one reported without a byte count adds its duration alone.

| Type | Labels |
|------|--------|
| Counter | `rank` |

### `smg_servicer_kv_transfer_failures_total`

Failed KV transfers, counting every failure kind the connector reports (a failed handshake counts beside a failed transfer).

| Type | Labels |
|------|--------|
| Counter | `rank` |

### `smg_servicer_kv_transfer_expired_total`

Requests the KV connector reported as expired: held KV a peer did not collect in time.

| Type | Labels |
|------|--------|
| Counter | `rank` |

---

## Lifecycle and Scrape Families

### `smg_servicer_state`

The servicer's lifecycle state, one-hot: `1` on the series of the current state, `0` on the others. States: `starting` (the engine has not completed its handshake), `serving` (the engine is connected and alive, admission is open and readiness is reported), `warming_up` (readiness held back, the warm-up's own requests admitted only), `draining` (admission closed), `engine_down` (the engine connection failed or the engine is no longer alive).

| Type | Labels |
|------|--------|
| Gauge | `state` |

```promql
# Servicers not serving
smg_servicer_state{state="serving"} == 0
```

### `smg_servicer_start_time_seconds`

When the servicer started, in seconds since the Unix epoch.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_metrics_scrapes_total`

Scrapes answered, by HTTP status code: `200`, or `500` for a scrape whose render failed (that scrape alone; the next one renders again).

| Type | Labels |
|------|--------|
| Counter | `code` |

### `smg_servicer_metrics_scrape_seconds`

How long the last scrape took to render.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_metrics_dropped_total`

Observations dropped above a pending bound, by family: `inter_token_latency` (the inter-token pressure sampler) and `kv_transfer_duration` (KV-transfer duration samples; its series is registered only with the [step-telemetry families](#vllm-step-telemetry-families)).

| Type | Labels |
|------|--------|
| Counter | `family` |

---

## Media Families

Requests whose media the worker side handles. The three processing families are registered only on the vLLM wire when the servicer starts, so they are on the first scrape at zero even while no request carries media. The SGLang wire records only `smg_servicer_media_identity_total`, whose outcome series appear at their first count; TokenSpeed and TensorRT-LLM export no media series.

### `smg_servicer_media_items_per_request`

Media references a request carried, by modality (`image`, `video`, `audio`), counted before they are checked (a refused request counts). Buckets 1 to 64 items.

| Type | Labels |
|------|--------|
| Histogram | `modality` |

### `smg_servicer_media_processing_seconds`

Seconds a request's worker-side media spent in a stage: `wait` (for a processing slot) or `process`. The buckets are the time-to-first-token edges.

| Type | Labels |
|------|--------|
| Histogram | `stage` |

### `smg_servicer_media_requests_total`

Requests with worker-side media, by outcome: `ok`, `refused`, `client` (the caller's media), `transient` (a transient failure), `invalid` (an invalid request), `unavailable` (an unavailable processor), `internal` (a failed processor). A request is `refused` either before processing (references this worker does not take, a missing processor, a full queue for a processing slot) or by the processor when this worker's media budget (CPU or input bytes) is spent for now; the processor's other errors keep their own outcomes.

| Type | Labels |
|------|--------|
| Counter | `outcome` |

### `smg_servicer_media_identity_total`

SGLang requests' worker-side media preprocessing and [prefill-decode](../concepts/architecture/multimodal.md#prefill-decode-disaggregation) media reuse, by outcome: `processed` (the servicer handed a request's media references — image or video URLs without pixels — to its media processor; counted at the handoff, so a failed attempt counts), `prepared` (a prefill servicer built a validated pixel-less identity — token ids, placeholder ranges and grid tensors — and returned it early for its decode peer), `reused` (a decode servicer accepted the identity a request carried and skipped refetching and reprocessing the media), `fallback` (the request carried an identity that was not accepted — the servicer is not the decode side, reuse is not enabled, or validation failed — so the original inputs were kept and the media processed as usual).

Recorded only on the `sglang` wire. Nothing is registered up front: an outcome's series appears at its first count. One request can count under more than one outcome: a fallback that then reprocesses also counts `processed`, and a prefill request that preprocesses counts `processed` and then `prepared`.

| Type | Labels |
|------|--------|
| Counter | `outcome` |

---

## Realtime Session Families

Native realtime sessions: the bidirectional `smg.grpc.realtime.v1.RealtimeService` audio stream a servicer serves beside its ordinary request RPCs. The families are registered only on a servicer started with a realtime session backend mounted. Only the vLLM and SGLang servicers take a backend, and only when embedded in Rust through their `start_with_realtime` constructors: the launchers and the Rust servicer's Python classes never mount one, and the TokenSpeed and TensorRT-LLM servicers take none at all. A servicer without a backend answers `RealtimeService` as unsupported and exports none of these series. These are the worker's own series for the sessions it hosts; the gateway's Realtime API traffic appears in the gateway's families (see the [Metrics Reference](metrics.md)).

When the families are registered, every series below — each reason's and each outcome's — is registered with them, so the counters are on the first scrape at zero. None carries `rank`: sessions are accounted worker-wide. The six gauges are set at each scrape from the servicer's lock-free session accounting.

### `smg_servicer_realtime_max_sessions`

The cap on concurrently admitted sessions, from the mounted backend's declared capabilities. Constant while the servicer runs.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_realtime_open_slots`

Sessions holding one of the `max_sessions` slots. A slot is claimed during `OpenSession` admission, before the `OpenAck` — so a stream can briefly count both here and in `smg_servicer_realtime_pending_opens` — and held until the session ends; a rejected open releases its slot at once.

| Type | Labels |
|------|--------|
| Gauge | None |

```promql
# Session slots in use, against the cap
smg_servicer_realtime_open_slots / smg_servicer_realtime_max_sessions
```

### `smg_servicer_realtime_pending_opens`

Accepted session streams whose `OpenSession` admission has not finished.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_realtime_processing_utterances`

Committed utterances currently executing in the engine backend.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_realtime_backlog_seconds`

Seconds of audio queued or in flight across the open sessions.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_realtime_buffered_bytes`

Bytes reserved for queued PCM audio across the open sessions, bounded by a worker-wide reservation cap: by default, each session's buffered-byte limit times `max_sessions`.

| Type | Labels |
|------|--------|
| Gauge | None |

### `smg_servicer_realtime_sessions_opened_total`

Sessions that completed admission, counted at the `OpenAck`.

| Type | Labels |
|------|--------|
| Counter | None |

### `smg_servicer_realtime_sessions_rejected_total`

Session opens rejected before an `OpenAck`, by reason: `capacity_exhausted` (no session slot free), `draining`, `warming_up`, `not_ready` (the servicer or its backend is not serving yet), `unsupported_version` (the protocol version), `unsupported_model` (the model is not served by this worker), `unsupported_operation` (the operation or turn-detection mode), `unsupported_audio_format`, `rank_unavailable` (the requested data-parallel rank), `duplicate_open` (the session id is already active), `invalid_frame` (a malformed opening exchange: a bad or oversized frame, a wrong first frame, a sequence violation), `engine_paused`, `engine_failure` (the backend refused the open; a context-length overflow counts here), `internal`.

| Type | Labels |
|------|--------|
| Counter | `reason` |

```promql
# Session rejections per second, by reason
sum by (reason) (rate(smg_servicer_realtime_sessions_rejected_total[5m]))
```

### `smg_servicer_realtime_sessions_closed_total`

Sessions that ended, by close reason — counted whether or not admission completed, so with the pre-open ends (a setup timeout, a disconnect) the family can outnumber `smg_servicer_realtime_sessions_opened_total`; a rejected open counts only in the rejected family. Reasons: `client_requested` (the client's `CloseSession` frame), `client_half_close` (the client ended its sending side), `client_disconnected` (the transport dropped or the inbound stream failed), `idle_timeout`, `setup_timeout` (setup ran out of time: no `OpenSession` within the setup window, or the backend did not finish opening the session), `draining`, `server_shutdown`, `protocol_error` (a fatal protocol violation), `session_limit_exceeded` (a worker bound was exceeded: the aggregate audio-buffer budget, or an outbound queue stalled beyond its limit), `engine_error` (the backend failed the session), `cancelled`, `unspecified`.

| Type | Labels |
|------|--------|
| Counter | `reason` |

### `smg_servicer_realtime_utterances_total`

Utterances settled, by outcome: `completed` (the backend delivered the final result), `cleared` (discarded by the client's `ClearUtterance`), `cancelled` (ended by the client's `CancelUtterance`), `empty_commit` (a `CommitUtterance` with no audio appended, settled without reaching the backend), `error` (the backend failed it, or a fatal session error ended it unfinished), `aborted` (outstanding work cancelled when the session ended without a fatal error).

| Type | Labels |
|------|--------|
| Counter | `outcome` |

### `smg_servicer_realtime_audio_bytes_total`

Inbound raw PCM audio bytes accepted into session buffers; a refused append adds nothing.

| Type | Labels |
|------|--------|
| Counter | None |

### `smg_servicer_realtime_stale_events_dropped_total`

Late backend events dropped because the utterance they belong to had already settled, been cleared, or been cancelled when they arrived.

| Type | Labels |
|------|--------|
| Counter | None |

### `smg_servicer_realtime_utterance_duration_seconds`

Seconds from an utterance's commit to its settling — completion, error, clearance, cancellation, or the session's end. An outcome without a committed utterance behind it (an `empty_commit`, a cancel of audio not yet committed) counts in the outcome family but records no sample here. Buckets from 0.3 s to 7680 s.

| Type | Labels |
|------|--------|
| Histogram | None |

### `smg_servicer_realtime_session_duration_seconds`

Seconds from a session's `OpenAck` to its end. A stream that ends before admission counts its close reason but records no sample. Buckets from 0.3 s to 7680 s.

| Type | Labels |
|------|--------|
| Histogram | None |

### `smg_servicer_realtime_preprocess_duration_seconds`

Seconds the backend's blocking PCM preprocessing tasks spent executing on the servicer's offload pool. The buckets are the time-to-first-token edges (1 ms to 2560 s).

| Type | Labels |
|------|--------|
| Histogram | None |

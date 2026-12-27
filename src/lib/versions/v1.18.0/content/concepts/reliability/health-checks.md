---
title: Health Checks
---

# Health Checks

Background health checks continuously probe every worker, take unhealthy workers out of the selection pool without waiting for requests to fail, and return them when they recover.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-heart-pulse: Proactive Monitoring

Detect worker failures before they impact requests—not after.

</div>

<div class="card" markdown>

### :material-shield-check: Automatic Isolation

Unhealthy workers stop receiving traffic without manual intervention.

</div>

<div class="card" markdown>

### :material-refresh: Self-Healing

Workers rejoin the pool when they recover, including after a restart on the same address.

</div>

<div class="card" markdown>

### :material-tune: Configurable Sensitivity

Tune detection speed vs. tolerance for temporary issues, globally or per worker.

</div>

</div>

---

## Why Health Checks?

Without proactive health checks:

- **Reactive detection**: Failures only discovered when real requests fail
- **Wasted requests**: Multiple requests may fail before worker is marked unhealthy
- **Slower recovery**: No way to know when a worker has recovered without trying it

With health checks:

- **Proactive detection**: Unhealthy workers leave the pool without waiting for requests to fail
- **Fast recovery**: Workers rejoin the pool as soon as they're healthy
- **Fewer wasted requests**: Real requests only go to verified healthy workers

---

## How It Works

SMG probes each registered worker on its own schedule. A newly registered worker is probed immediately, then once every `--health-check-interval-secs`. Probes run concurrently, up to 128 at a time, so a slow worker does not delay the others.

These probes are the gateway's own. A gateway under a Grand Central controller (`--grand-central-address`) follows the controller's worker list and probes no worker itself; the controller probes the workers it supplies ([A Gateway Under the Controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller)).

<div class="architecture-diagram" markdown>

![Health Check Sequence Diagram](../../assets/images/health-checks-flow.svg)

</div>

### Probes by Worker Type

| Worker | Probe | Healthy when |
|--------|-------|--------------|
| HTTP | `GET` on the worker URL plus `--health-check-endpoint` (default `/health`), sending the worker's API key as a bearer token when one is configured | The response is `2xx` within `--health-check-timeout-secs` |
| gRPC | The engine's `HealthCheck` RPC; `--health-check-endpoint` does not apply | The engine reports healthy within `--health-check-timeout-secs`; what the RPC checks depends on the engine (see below) |
| ZMQ (`ipc://`) | A local check of the engine connection; nothing is sent to the engine | The engine's handshake has completed and its connection is still alive |
| External providers (OpenAI, Anthropic, and others) | Not probed unless the worker spec sets `health.disable_health_check: false` | — |

What a gRPC worker's `HealthCheck` RPC verifies depends on the engine. A vLLM, TensorRT-LLM, or MLX worker answers from its own liveness — its engine connection (for MLX, its generation loop) is alive and the worker is not draining or shutting down — with nothing sent to the engine.

An SGLang or TokenSpeed worker instead probes its scheduler: the worker's [servicer](../../getting-started/grpc-workers.md) sends itself one single-token request through the ordinary request path, under a `HEALTH_CHECK_` request id, and answers healthy once the engine has produced any output since the probe started — the probe's own answer, or output for any other request, so a busy scheduler passes while the probe waits its turn in the queue. With nothing produced since the probe started, the answer is unhealthy: the moment the probe is refused or fails, or at the end of the servicer's wait with still no output. A frozen scheduler therefore fails its health checks even while the worker process stays responsive.

How long the servicer waits is the worker's own setting, not a gateway flag: `SGLANG_HEALTH_CHECK_TIMEOUT` or `TOKENSPEED_HEALTH_CHECK_TIMEOUT` in the worker's environment, in whole seconds, 20 when unset. The gateway still waits at most `--health-check-timeout-secs` for the RPC, so at the defaults (a 5-second gateway timeout against the servicer's 20-second wait) a scheduler with nothing to show fails the check at the gateway's timeout first.

The probe is the servicer's own request, not a client's: it is counted in none of the worker's [`smg_servicer_*` request or token families](../../reference/servicer-metrics.md#request-families) and leaves no sample in the load figures routing reads. An SGLang model that serves no generation is probed with an embedding request instead. That probe is the one exception: admitted like a client's request, it appears in the `smg_servicer_requests_active` gauge while it is in flight — in no other family, and still in no load figure.

A worker running a disaggregated role (prefill, decode, or encode) answers healthy without probing — `Health check passed (disaggregation worker; shallow probe)` — because its requests pair with a peer, so a lone probe would exercise the rendezvous rather than the scheduler.

On the default Rust servicers these answers all sit behind the planned warm-up: while the pass runs over a freshly started vLLM, SGLang, or TokenSpeed engine, the RPC answers unhealthy — `Warming up` — so the worker completes registration, and rejoins routing after a restart, only once the engine serves ([Planned Warm-Up Before Serving](../../getting-started/grpc-workers.md#planned-warm-up-before-serving)).

The ZMQ probe is also what reconnects a restarted engine, so health checks stay on for ZMQ workers even when they are disabled in configuration. Under `--upstream-http2`, HTTP probes use the same protocol as request traffic: HTTP/2 for workers that negotiated it at registration, HTTP/1.1 for the rest (see [Request Streaming](../performance/request-streaming.md)).

The HTTP probe sends the API key in the `Authorization` header, as regular-mode HTTP requests do, so on a plain `http://` worker URL the key crosses the network unencrypted.

### Worker States

| State | Meaning | Traffic |
|-------|---------|---------|
| **Pending** | Freshly registered, not yet verified | No requests |
| **Ready** | Passing health checks | Receives requests |
| **NotReady** | Consecutive probe failures reached the readiness threshold | No requests; still probed |
| **Failed** | Failures continued to the liveness threshold, or `Pending` ran out of probe attempts | No requests; removed when [auto-recovery](#worker-auto-recovery) covers it, otherwise still probed |
| **Draining** | A `Ready` worker being removed (by service discovery or the worker API) | No new requests; not probed |

HTTP and gRPC workers become `Ready` as soon as their registration completes, because registration has already reached the worker. ZMQ workers stay `Pending` until the engine completes its handshake, then become `Ready` immediately.

The `smg_worker_health` gauge collapses these to `1` (Ready) and `0` (anything else), so existing dashboards continue to work.

### State Transitions

| Transition | Condition | At the defaults |
|------------|-----------|-----------------|
| Pending → Ready | One successful probe, if registration or the ZMQ handshake has not already made the worker `Ready` (see above) | 1 probe |
| Pending → Failed | `10 × --health-failure-threshold` probes without a successful probe (keeps misconfigured URLs from lingering) | 30 probes |
| Ready → NotReady | `--health-failure-threshold` consecutive failed probes | 3 probes |
| NotReady → Ready | `--health-success-threshold` consecutive successful probes | 2 probes |
| NotReady → Failed | `3 × --health-failure-threshold` further consecutive failed probes (the liveness threshold, analogous to a Kubernetes liveness probe) | 9 probes |
| Failed → Ready | `--health-success-threshold` consecutive successful probes, if the worker was not removed | 2 probes |

The failure count restarts when a worker enters `NotReady`, so a `Ready` worker that stops answering reaches `Failed` after `4 × --health-failure-threshold` consecutive failed probes: 12 probes, about 12 minutes at the default 60-second interval.

`Failed` is not terminal. A failed worker that is not removed keeps being probed, so an engine that restarts on the same address rejoins without being registered again — with the labels of the engine it fronts now, not the old ones (see below).

### Labels Follow the Engine

A worker that comes into service may front a different engine than the one registration read: a restart on the same address with other settings (tensor-parallel size, context length, vision support, ...), or an engine that was still loading when registration read it, so the read returned provisional answers — or failed and returned none. On every transition into service — a promotion to `Ready` by the probes above, or the ZMQ handshake — the gateway therefore re-reads the worker's engine-discovered labels. When they have changed, it rebuilds the worker in place: the worker stays registered under the same ID and keeps taking requests, and the labels in [`GET /workers`](../../reference/api/admin.md#list-workers) and what is derived from them (the model card's context length and vision flag, for example) describe the engine the worker is running now.

The refresh covers every self-hosted HTTP, gRPC, and ZMQ worker this gateway registered itself. A worker imported from a mesh peer carries the labels its owning gateway publishes, and an external provider is never read for engine metadata, at registration or later.

The re-read uses the sources registration used: an HTTP engine's metadata endpoints, or a gRPC engine's model- and server-info RPCs ([Get Model Info](../../reference/api/admin.md#get-model-info), [Get Server Info](../../reference/api/admin.md#get-server-info)). A ZMQ engine reports its metadata at its handshake, not at an endpoint, so a ZMQ worker's refresh runs on the handshake itself: it takes the context window the engine advertised there and keeps the other labels registration read from the model's files.

The refresh replaces exactly what discovery read from the engine. A label you set yourself — in the worker spec, or with [`PATCH /workers/{worker_id}`](../../reference/api/admin.md#update-worker-partial) — keeps its value even when the engine reports another, and a label the engine no longer reports is dropped only when discovery read it. An engine that answers the re-read with no metadata at all changes nothing.

The labels follow shortly after the worker returns to routing, not at the instant of the promotion: the refresh is a background job (`RefreshWorkerLabels` in the worker's [`job_status`](../../reference/api/admin.md#get-worker)), and while another job for the worker is in flight — its registration, an update — it runs when that job ends. A re-read that fails is retried once and then left to the worker's next transition into service, leaving the labels as they were.

### How Long a Restarted Engine Stays Out

The thresholds above count probes; the schedule turns them into time. Each worker is probed on its own clock, one probe every `--health-check-interval-secs` counted from the start of the previous probe, and a probe with no answer within `--health-check-timeout-secs` is a failure.

One case is paced faster: when a probe on a demoted (`NotReady` or `Failed`) worker passes without reaching the success threshold, the next probe follows at most a probe's timeout later (or an interval, if that is shorter), so the successes that return a worker are consecutive probes close together, not an interval apart. A failed probe, and every probe on a `Pending` or `Ready` worker, keeps the interval pacing.

At the defaults (interval `60`, timeout `5`, `3` failures out, `2` successes back), an engine that stops answering reads as follows.

**Leaving routing.** The first probe after the outage begins falls within one interval, and the third failed probe comes two intervals after it, so a `Ready` worker becomes `NotReady` between two and three intervals after the outage began: 125 to 185 seconds at the defaults, the last probe's timeout included. Until then, requests routed to the worker fail and are retried elsewhere ([Retries](retries.md)), and `--cb-failure-threshold` failures (default `10`) open its [circuit breaker](circuit-breakers.md), which takes it out of selection on its own. A worker whose transport reports the failure (a gRPC worker's load poll or KV event stream failing on a reset connection) leaves routing within `--worker-stall-secs` (default `2`) of the failure, as **unreachable** ([When a Worker Dies or Loses Its Link](overload-protection.md#when-a-worker-dies-or-loses-its-link)); an HTTP worker's failed polls never arm that veto.

**Returning.** Once the engine answers again, how soon the worker takes requests depends on what excluded it:

| What excluded the worker | What brings it back | At the defaults |
|--------------------------|---------------------|-----------------|
| The health check (`NotReady` or `Failed`), with probes as the only contact: an HTTP worker, or any worker nothing else reaches while it is out (the load monitor polls `Ready` workers only) | The first passing probe falls within one interval of the engine's return; the second follows at most a probe's timeout later, promotes the worker, and the promotion readmits its circuit breaker | Within about one interval plus a probe timeout after the engine is back: up to roughly 65 seconds |
| The health check, after an unreachable veto, on a worker with a transport that reconnects on its own (a gRPC worker's KV event stream) | The first successful contact clears the veto and runs the worker's probe at once instead of at its next slot: success 1 now, success 2 at most a probe's timeout later | Within about one probe timeout of the first contact: 5 seconds at the default |
| The health check on a ZMQ worker | The engine's handshake is what the probe reads, so the handshake itself promotes the worker | As soon as the engine completes its handshake |
| The unreachable veto alone (an outage shorter than the probes needed to demote the worker) | Any successful contact: the next answered load poll, within `--load-monitor-interval` (default `10`); the same contact closes a circuit the failures opened | Within about 10 seconds of the engine's return |
| The circuit breaker alone (an HTTP worker whose outage was too short to demote it) | The circuit's own timeout, then a half-open trial ([Circuit Breakers](circuit-breakers.md#state-transitions)) | `--cb-timeout-duration-secs` (default `60`) after the circuit opened |

Two consequences of the thresholds:

- **A short outage never changes the health state.** An engine down for 30 seconds meets at most one probe, and three consecutive failures are needed, so the worker stays `Ready` throughout. What excludes it in the meantime, if anything, is the liveness veto or the circuit breaker, which lift as in the last two rows.
- **One passing probe is deliberately not a return.** The success threshold of `2` keeps a single good answer out of a flapping engine's run from putting it back in rotation: the engine has to keep answering across the gap to the next probe. That gap costs at most one more probe timeout, not another interval, so most of the wait is for the first passing probe, which still falls anywhere within one interval of the engine's return. To shorten the return, lower `--health-check-interval-secs`, which shortens the exclusion as well; lowering `--health-success-threshold` to `1` saves only the probe-timeout gap, at the cost of the flap protection.

A worker that [auto-recovery removal](#worker-auto-recovery) covers (`--remove-unhealthy-workers`, or a discovery-registered worker under the discovery default) is removed at `Failed` instead and comes back through a new registration, which waits for the engine to answer.

---

## Worker Auto-Recovery

`--remove-unhealthy-workers` (alias `--worker-auto-recovery`) decides what happens to a worker that reaches `Failed`:

| Failed worker | What happens | How it comes back |
|---------------|--------------|-------------------|
| Covered by removal | Removed from the registry right away (it is not `Ready`, so there is no drain window) | [Service discovery](../architecture/service-discovery.md) registers it again while its pod is still Ready, and registration waits for the engine to answer |
| Not covered | Stays registered and out of rotation, and keeps being probed | Rejoins in place after `--health-success-threshold` consecutive successful probes |

Unset, the flag follows `--service-discovery`, and removal covers only the workers something would re-add: with discovery on, the workers the discovery provider registered — the provider registers them again, so recovery completes on its own — while workers you registered yourself (static URLs, the [worker API](../../reference/api/admin.md)) stay in place and rejoin through their probes. Passing the flag removes every failed local worker, and `=false` removes none. Without discovery nothing would add a removed worker back, so the unset default removes none instead of permanently shrinking a static fleet.

| Command | Removal covers |
|---------|----------------|
| `smg launch --service-discovery ...` | Workers discovery registered |
| `smg launch --worker-urls ...` | No workers |
| `smg launch ... --remove-unhealthy-workers` | Every failed local worker (bare flag) |
| `smg launch --service-discovery ... --no-remove-unhealthy-workers` | No workers |

`smg launch` (the Python launcher from pip, and the container image) also accepts the alias, as `--worker-auto-recovery` and `--no-worker-auto-recovery`. The `smg` binary has no `--no-` form; turn auto-recovery off there with `--remove-unhealthy-workers=false`.

Re-registration waits because it goes through the same startup-probe gate as every registration: no worker is created until a probe succeeds. An HTTP worker must answer `GET /health` with a `2xx`, a gRPC worker must answer a health RPC and report itself healthy, and a bare `host:port` address with no API key is probed over both protocols, keeping the one that answers — HTTP, if both do. With the gateway's `--api-key` set — startup and discovered workers carry it — a bare address is probed gRPC first, without the key: a worker that answers registers as gRPC, keyless, and HTTP, probed with the key, is kept only when nothing answers gRPC ([Registration Flow](../architecture/service-discovery.md#registration-flow)). The startup probe always uses `/health`; `--health-check-endpoint` changes only the background probes.

Failed probes are retried every `--worker-startup-check-interval` seconds; when `--worker-startup-timeout-secs` elapses first, the job fails and a later reconcile pass submits it again ([Worker Startup](../architecture/service-discovery.md#worker-startup)). An engine that is still down keeps its registration waiting instead of rejoining the pool only to fail out again.

The exception is a ZMQ `ipc://` URL: SMG binds the sockets and the engine dials in, so there is no endpoint to probe. It registers without a probe, as `Pending`, and is promoted to `Ready` when the engine completes its handshake.

Removal targets are resolved from registered worker URLs and pinned to the failed worker's own revision, so only that registration is removed: sibling DP ranks behind the same address stay registered. Workers imported from mesh peers are never removed locally; the gateway that owns them manages them.

---

## Configuration

```bash
smg \
  --worker-urls http://w1:8000 http://w2:8000 \
  --health-check-interval-secs 60 \
  --health-failure-threshold 3 \
  --health-success-threshold 2 \
  --health-check-timeout-secs 5 \
  --health-check-endpoint /health
```

### Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--health-check-interval-secs` | `60` | Interval between probes of each worker |
| `--health-failure-threshold` | `3` | Consecutive failures before a `Ready` worker becomes `NotReady`; also scales the liveness threshold (3×) and the `Pending` probe cap (10×) |
| `--health-success-threshold` | `2` | Consecutive successes before a `NotReady` or `Failed` worker returns to `Ready`; a `Pending` worker enters on its first passing probe |
| `--health-check-timeout-secs` | `5` | Timeout for each probe |
| `--health-check-endpoint` | `/health` | HTTP path for background probes of HTTP workers; the startup probe at registration always uses `/health` |
| `--disable-health-check` | `false` | Disable background probing (ZMQ workers keep their local check) |
| `--remove-unhealthy-workers` | follows `--service-discovery` | Remove workers that reach `Failed`: every local worker when passed, only discovery-registered workers when unset under discovery (alias `--worker-auto-recovery`); see [Worker Auto-Recovery](#worker-auto-recovery) |
| `--drain-settle-secs` | `5` | Seconds a `Ready` worker stays `Draining` before removal; `0` removes immediately |

### Per-Worker Overrides

Workers registered through the [worker API](../../reference/api/admin.md) can override the gateway defaults in a `health` block of the worker spec; unset fields keep the gateway values. The same block can be changed later with `PATCH /workers/{worker_id}`.

```json
{
  "url": "http://worker-3:8000",
  "health": {
    "check_interval_secs": 15,
    "timeout_secs": 3,
    "failure_threshold": 5,
    "success_threshold": 1,
    "drain_settle_secs": 30
  }
}
```

| Field | Overrides |
|-------|-----------|
| `check_interval_secs` | `--health-check-interval-secs` |
| `timeout_secs` | `--health-check-timeout-secs` |
| `failure_threshold` | `--health-failure-threshold` |
| `success_threshold` | `--health-success-threshold` |
| `disable_health_check` | `--disable-health-check` (ignored when a ZMQ worker registers) |
| `drain_settle_secs` | `--drain-settle-secs` |

The probe endpoint and the auto-recovery setting apply gateway-wide. Workers created by service discovery use the gateway defaults.

---

## Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

### :material-lightning-bolt: Fast Detection

Sensitive to failures—detect issues quickly.

```bash
smg \
  --health-check-interval-secs 10 \
  --health-failure-threshold 2 \
  --health-check-timeout-secs 3
```

**Use when**: Critical availability, rapid failure response needed

</div>

<div class="card" markdown>

### :material-shield: Conservative Detection

Tolerant of network blips.

```bash
smg \
  --health-check-interval-secs 120 \
  --health-failure-threshold 5 \
  --health-success-threshold 3
```

**Use when**: Flaky networks, workers with occasional slow responses

</div>

<div class="card" markdown>

### :material-server-network: Production Balanced

Balanced detection for typical deployments.

```bash
smg \
  --health-check-interval-secs 30 \
  --health-failure-threshold 3 \
  --health-success-threshold 2 \
  --health-check-timeout-secs 5
```

**Use when**: Standard production environments

</div>

<div class="card" markdown>

### :material-close-circle: No Health Checks

Disable health checks entirely.

```bash
smg --disable-health-check
```

**Use when**: External health monitoring, testing scenarios

</div>

</div>

---

## Worker Health Endpoint

SMG expects HTTP workers to provide a health endpoint that returns:

- **2xx status code**: Worker is healthy
- **Any other status or timeout**: Worker is unhealthy

### Example Health Endpoint (vLLM)

vLLM workers expose `/health` by default:

```bash
# vLLM automatically provides /health endpoint
vllm serve meta-llama/Llama-3.1-8B-Instruct --port 8000
```

### Example Health Endpoint (SGLang)

SGLang workers expose `/health` by default:

```bash
# SGLang automatically provides /health endpoint
python -m sglang.launch_server --model-path meta-llama/Llama-3.1-8B-Instruct --port 8000
```

### Custom Health Endpoint

If your worker uses a different health endpoint:

```bash
smg \
  --worker-urls http://worker:8000 \
  --health-check-endpoint /api/health
```

The custom path applies to the background probes. The startup probe at registration always sends `GET /health`, so the worker must answer that path with a `2xx` too, or registration fails.

---

## Gateway Probe Endpoints

The probes above are how SMG checks its workers. For Kubernetes, load balancers, and uptime monitors, SMG answers its own probes:

| Endpoint | Response |
|----------|----------|
| `/liveness` | `200 OK` while the process runs, including during shutdown |
| `/health` | Same as `/liveness` |
| `/readiness` | `200` with `{"status":"ready","healthy_workers":N,"total_workers":M}` when SMG can serve traffic, otherwise `503` with a `reason` |

Ready or not, the `/readiness` body also carries a `models` list — each served model judged by the same predicates over its own workers — and, in PD and EPD modes, a `roles` section with each role's healthy count against its [readiness gate](../../reference/configuration.md#readiness-gates).

One EPD configuration degrades rather than failing its encode gate: SGLang EPD started without `--policy-spec` and without `--grand-central-address` — the built-in policies — stays ready through an encoder outage, or with no encode worker at all, while its prefill and decode gates hold and at least one model keeps a compatible prefill-decode pair. When no model has a complete encode pipeline, the `200` body adds `"degraded": true` and `"degraded_mode": "text_only"`: the gateway serves text only, and the `roles` and `models` sections keep naming what is missing (see [SGLang EPD](../routing/pd-disaggregation.md#prepared-input-sglang)).

Under worker-side media placement (`--mm-processing worker`), the ready body also lists `models_without_media_processing`: models where a worker reports a vision encoder but no worker processes media references. Such a model's requests that forward media references are refused with 503 `no_media_ref_capable_worker` (see [Where Media Is Processed](../architecture/multimodal.md#where-media-is-processed)), while its text requests and every other model still serve, so the status stays ready rather than taking the pod out of rotation.

Membership is judged over every registered worker, healthy or not, and a model stays on the list until a worker of it that processes media references registers; an empty list is omitted from the body. A model with an encode worker is never listed: on the encode-prefill-decode pipeline, forwarded references go to vLLM encode workers that process the media themselves, or to SGLang encode workers that process them into prepared input for the prefill worker, or, on TokenSpeed, are refused with 400 `multimodal_not_supported`, never with the 503 this list flags (see [EPD](../routing/pd-disaggregation.md#epd-encode-prefill-decode)).

`/readiness` returns `503` with one of these reasons:

| `reason` | Meaning |
|----------|---------|
| `insufficient healthy workers` | No `Ready` worker. In prefill/decode (PD) and encode-prefill-decode (EPD) modes, a role has fewer `Ready` workers than its [readiness gate](../../reference/configuration.md#readiness-gates) requires (one per role by default; EPD's encode gate is fixed at one). On SGLang EPD under the built-in policies, an encode shortfall degrades the ready body to text-only instead (see above); this reason then appears once no model keeps a compatible prefill-decode pair |
| `tokenizer not yet registered` | A `Ready` gRPC or ZMQ worker's tokenizer is not registered: it is still loading, or loading failed (skipped with `--disable-tokenizer-autoload`) |
| `draining` | [Graceful shutdown](graceful-shutdown.md) has started |
| `no worker list from the controller yet (--grand-central-address)` | The gateway runs under a [Grand Central controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller) and the controller's first worker list has not arrived |
| ``no count of gateways yet for `share: auto` (the mesh, --router-selector or the controller)`` | The policy document in force sizes a tenant limit as a per-gateway share (`share: auto`), and the count of gateways has not arrived yet from the mesh, `--router-selector` discovery, or the controller |

The readiness decision is recomputed from worker registry events (and at least once per second) and served from memory, so probes answer in constant time regardless of fleet size. Probe responses, including the expected `503`s, are logged at DEBUG level, so polling does not flood the log with errors.

Set `--health-check-port <port>` to also serve `/liveness`, `/readiness`, and `/health` on a dedicated plain-HTTP listener with its own runtime thread, so a saturated gateway cannot starve its probes. The routes stay available on the main port. See [Dedicated Probe Port](graceful-shutdown.md#dedicated-probe-port) for a Kubernetes example.

---

## Interaction with Circuit Breakers

Health checks and circuit breakers are independent gates, and a worker is selected only when both allow it:

| Gate | Driven by | Excludes a worker when |
|------|-----------|------------------------|
| Health check | Background probes | Its state is anything other than `Ready` |
| Circuit breaker | Real request outcomes | Its circuit is open (closed and half-open circuits allow requests) |

The gates exclude a worker independently, but recovery is coupled: a promotion back to `Ready` readmits the worker's circuit breaker. An open circuit moves to half-open at once instead of waiting out `--cb-timeout-duration-secs`, so a recovered worker — an engine restarted on the same address, for example — takes traffic as soon as its probes promote it, and a circuit the outage left closed forgets its consecutive-failure count.

The trial follows the usual [half-open rules](circuit-breakers.md#state-transitions): `--cb-success-threshold` consecutive successes close the circuit, and one failure reopens it for a full timeout. Passing probes on a worker that is already `Ready` are not a promotion and start no new trial, so a flapping worker gets one trial per demotion-and-promotion cycle.

**Key differences**:

- **Health checks**: Proactive background monitoring (no request impact)
- **Circuit breakers**: Reactive detection based on real request failures

Both are recommended for production deployments. The hash-based policies (`consistent_hashing` and `prefix_hash`) also skip a worker whose circuit breaker is open, because the router removes unavailable workers before the policy runs.

---

## Monitoring

### Metrics

| Metric | Labels | Description |
|--------|--------|-------------|
| `smg_worker_health_checks_total` | `worker_type`, `result` | Probe results; `result` is `success` or `failure` |
| `smg_worker_health` | `worker` | `1` when the worker is `Ready`, `0` otherwise. A removed worker's series is dropped from the scrape |

### Useful PromQL Queries

<div class="grid" markdown>

<div class="card" markdown>

#### Health Status

```promql
# Current health status per worker
smg_worker_health

# Count of unhealthy workers
count(smg_worker_health == 0)
```

</div>

<div class="card" markdown>

#### Check Results

```promql
# Health check success rate
rate(smg_worker_health_checks_total{result="success"}[5m]) /
rate(smg_worker_health_checks_total[5m])

# Failed checks per minute
rate(smg_worker_health_checks_total{result="failure"}[1m]) * 60
```

</div>

</div>

### Alert Thresholds

| Metric | Warning | Critical | Action |
|--------|---------|----------|--------|
| Unhealthy workers | 1 worker | >50% workers | Investigate worker health |
| Health check success rate | <90% | <70% | Check network connectivity |

### Alerting Example

```yaml
groups:
  - name: smg-health-checks
    rules:
      - alert: WorkerUnhealthy
        expr: smg_worker_health == 0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Worker {{ $labels.worker }} is unhealthy"

      - alert: MajorityUnhealthy
        # Removed workers drop out of the scrape, so every series is a registered worker.
        expr: count(smg_worker_health == 0) > count(smg_worker_health) / 2
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "Majority of workers are unhealthy"
```

---

## Tuning Guidelines

| Symptom | Potential Adjustment |
|---------|---------------------|
| Workers marked unhealthy too quickly | Increase `--health-failure-threshold` |
| Slow failure detection | Decrease `--health-check-interval-secs` |
| Health checks timing out | Increase `--health-check-timeout-secs` |
| Workers slow to rejoin | Decrease `--health-check-interval-secs`: the first passing probe is most of the wait, and each further success adds at most a probe timeout |
| Too many health check requests | Increase `--health-check-interval-secs` |
| Workers vanish for good after an outage in a static fleet | Turn auto-recovery off (`--remove-unhealthy-workers=false`; Python launcher: `--no-remove-unhealthy-workers`) so failed workers rejoin in place |
| Removed workers stay `Draining` too long | Decrease `--drain-settle-secs` |

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-electric-switch: Circuit Breakers

Reactive failure detection based on real request failures.

[Circuit Breakers →](circuit-breakers.md)

</div>

<div class="card" markdown>

### :material-refresh: Retries

Automatic retry with exponential backoff for transient failures.

[Retries →](retries.md)

</div>

<div class="card" markdown>

### :material-power: Graceful Shutdown

Allow in-flight requests to complete during shutdown.

[Graceful Shutdown →](graceful-shutdown.md)

</div>

</div>

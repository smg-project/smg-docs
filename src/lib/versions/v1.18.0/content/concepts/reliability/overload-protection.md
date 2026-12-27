---
title: Overload Protection
---

# Overload Protection

Inference engines accept work past saturation. Once an engine's running batch is full, new requests wait in its scheduler queue, and every request routed there waits a little longer. Load balancing spreads traffic *relative* to the other workers, so when the whole fleet saturates, every engine's queue deepens together until latency collapses, and routing alone never turns a request away. **Worker overload protection** puts an *absolute*, per-worker ceiling on the load each engine reports: a worker at or above its ceiling is left out of routing, while another worker is under it, until its load drops back under; a request whose every candidate worker is over the ceiling goes to the least-loaded of them, or, with `--worker-overload-shed`, is rejected immediately with a `503` and a `Retry-After` hint instead of joining an engine queue.

Overload protection is **on by default**, at `8` waiting requests and `0.8` KV usage, and it steers: a request is never refused for it unless `--worker-overload-shed` is set. `--disable-worker-overload-protection` switches it off. The load monitoring that feeds it is on by default as well.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-gauge-full: Absolute Ceilings

Per-worker thresholds on queued requests and KV cache usage, not a spread relative to the rest of the fleet.

</div>

<div class="card" markdown>

### :material-lightning-bolt: Zero Per-Request Cost

The check runs once per load report, off the request path. Selection only reads a flag it already loads.

</div>

<div class="card" markdown>

### :material-close-octagon: Steer, or Shed on Request

When every candidate worker is overloaded, the request goes to the least-loaded of them; with `--worker-overload-shed` it gets a `503` with `Retry-After` right away instead of queueing.

</div>

<div class="card" markdown>

### :material-tune: Per-Worker Tuning

An `overload` block on a worker spec overrides the gateway thresholds for that worker.

</div>

</div>

---

## Why Overload Protection?

Without it:

1. **Engines queue past saturation**: a worker whose batch is full keeps accepting requests into its waiting queue, so each request routed to it waits longer before its first token.
2. **Relative balancing never refuses**: load-aware policies pick the least-loaded worker, but when every worker is saturated they still pick one.
3. **Gateway admission only counts its own traffic**: [rate limiting](rate-limiting.md) and the [priority scheduler](priority-scheduling.md) count requests in flight through this gateway instance. They cannot see a KV cache filled by long prompts or by another gateway replica sharing the same workers.

Overload protection reads what the engine itself reports, which is the same no matter how many gateway replicas share a worker.

### How It Differs from Other Load Controls

SMG has several controls that react to load. They act at different points and do different things when they trip:

| Control | Where it acts | Signal | When it trips |
|---------|---------------|--------|---------------|
| [Rate limiting](rate-limiting.md) and the [priority scheduler](priority-scheduling.md) | Admission, before routing | Requests in flight through this gateway | Queues the request, then rejects it: `429` when the queue is full, `503` when the queue wait times out, both with `Retry-After: 2` |
| Cache-aware de-ranking (`--overload-token-usage-threshold`) | Inside the `cache_aware` policy | KV usage of the hottest backend, compared with `>` | Drops prefix affinity for that decision and picks by load. The hot worker stays eligible and nothing is rejected |
| **Worker overload protection** (`--worker-overload-*`) | Worker eligibility, for every policy, on the HTTP and gRPC routers | Waiting requests (summed across DP ranks) and mean KV token usage, compared with `>=` | Excludes the worker, while another candidate is under the thresholds, until a report comes back under every threshold. When every candidate is excluded, the request goes to the least-loaded of them, or is shed immediately with `503 worker_overload_protection_shed` under `--worker-overload-shed` |

The layers stack: admission control bounds what the gateway accepts, the routing policy decides where a request goes, and overload protection decides which workers may receive it at all.

---

## How It Works

### Signals

Each load report is scored on two signals:

| Signal | Computed from the report | Threshold flag |
|--------|--------------------------|----------------|
| Waiting requests | `num_waiting_reqs`, summed across the worker's DP ranks | `--worker-overload-waiting-requests` |
| KV token usage | Per rank, `active_token_usage` (0.0–1.0) — the non-evictable share, which excludes reclaimable prefix cache — where the rank reports it, else that rank's `token_usage`; averaged across the worker's DP ranks | `--worker-overload-token-usage` |

A worker is **overloaded** when either signal is at or above its threshold. Token usage is compared as a mean, not rank by rank: a saturated DP rank vetoes the worker only if it lifts the mean to the threshold, and the mean can reach the threshold while some ranks are still below it. The mean is the same signal `--balance-token-usage-threshold` reads, applied as an absolute ceiling instead of a fleet-wide spread.

### Where the Signals Come From

The gateway's load monitor keeps one report per worker, refreshed by polls and, for gRPC workers, by streamed load records. The source depends on how the worker is connected:

| Worker | Load source | Notes |
|--------|-------------|-------|
| HTTP, engine serves a native load route | `GET /v1/loads?include=core,disagg,queues,memory` | The monitor asks `/loads` first (served by an SMG gateway registered as a worker), then `/v1/loads`. The route that answers is remembered, so discovery costs one `404` per worker, once. |
| HTTP vLLM or SGLang without a native route | `GET /metrics` | Waiting requests from `vllm:num_requests_waiting` or SGLang `num_queue_reqs`; KV usage from `vllm:kv_cache_usage_perc` (`vllm:gpu_cache_usage_perc` on older vLLM) or SGLang `token_usage` (`sglang:` or `sglang_` prefix). A scrape without the KV usage gauge counts as no report. |
| HTTP, any other runtime without a native route | None | No report. |
| gRPC SGLang, vLLM, TokenSpeed | `GetLoads` RPC, or the same figures streamed | A current servicer pushes the worker's load records over its gRPC stream; the poll covers what the stream does not (see [Polling](#polling)). SGLang reports every DP rank. vLLM reports every DP rank it serves, each from that rank's latest stats snapshot; a rank with no snapshot (before its first engine step, or always with `--disable-log-stats`) is reported with zero waiting requests and KV usage. The [deprecated Python vLLM servicer](../../getting-started/grpc-workers.md#rust-vllm-servicer) leaves such a rank out instead; when no rank has a snapshot, the poll returns an empty report, which counts as no report (see [When a Worker Does Not Report](#when-a-worker-does-not-report)). |
| gRPC TRT-LLM | `GetLoads` RPC, or the same figures streamed | The [Rust TensorRT-LLM servicer](../../getting-started/grpc-workers.md#rust-tensorrt-llm-servicer) answers the poll and streams the worker's load records; it relays no KV events, so the records ride a loads-only stream under every policy, cache-aware included (see [When a Worker Goes Silent Entirely](#when-a-worker-goes-silent-entirely)). The engine's own servicer is the default: it streams no load records, and one that does not answer the poll leaves the worker without a report (see [When a Worker Does Not Report](#when-a-worker-does-not-report)). |
| gRPC MLX | None | `GetLoads` is not implemented for this backend. |
| ZMQ (`ipc://` or `tcp://`) vLLM, TokenSpeed, SGLang | Load attached to the engine's output batches | No request is sent. A rank has no report until it has produced output, and a TokenSpeed build that does not attach load reports nothing. |

### Polling

- Workers are polled in groups (same model, worker type, and connection mode). A group polls at the smallest `load_monitor_interval_secs` its workers' specs set — whole seconds, never under one — or at the gateway's interval when none sets one: `--load-monitor-interval-ms` milliseconds (at least `100`) when set, else `--load-monitor-interval` seconds (default `10`).
- Only `Ready` workers are polled. HTTP load requests time out after 5 seconds.
- A gRPC worker's streamed load records stand in for the poll. Each record is a load report in its own right, scored on arrival like a poll's report. A worker whose every streaming rank delivered a record within the poll interval is not polled that round; one whose stream has never delivered a record, or whose records have gone quiet on any rank, is polled as usual. The workers that stream records are described under [When a Worker Goes Silent Entirely](#when-a-worker-goes-silent-entirely).
- The overload check runs once per load report of each worker — a poll's, or a streamed record — against that worker's own thresholds, and the verdict is stored on the worker. Selection only reads the stored flag, so the check adds nothing per request. Only a load report can set the flag. A report can also clear it, and so can the events listed under [When a Worker Does Not Report](#when-a-worker-does-not-report).
- There is no hysteresis: the first report under every threshold clears the veto.

### When a Worker Does Not Report

Overload protection **fails open**. A poll that produces no report (an unsupported backend, a timeout, an error, or an empty report) clears the worker's veto: no fresh signal means no opinion, and overload protection keeps the worker routable. The veto is also cleared when a worker leaves `Ready`, is removed, or is replaced (`PUT` or `PATCH` on `/workers/{worker_id}`), and for every worker when the monitor has to rebuild its state (logged as a warning).

A field the backend leaves out reads as `0`, so that signal never trips. `--worker-overload-token-usage` only works for backends that report KV usage.

Failing open is about the overload verdict, not about liveness: a worker whose connection fails, an engine that freezes with its connection still up, and a worker whose pushed load records go silent are each excluded by their own rule, described under [When a Worker Dies or Loses Its Link](#when-a-worker-dies-or-loses-its-link), [When an Engine Freezes](#when-an-engine-freezes), and [When a Worker Goes Silent Entirely](#when-a-worker-goes-silent-entirely).

### When a Worker Dies or Loses Its Link

The [health checker](health-checks.md) needs `--health-failure-threshold` consecutive failed probes to demote a worker — minutes at the default 60-second probe interval. The transport usually knows sooner: a worker that dies or restarts resets its connection, failing its load poll, its load-record or KV-event stream, and its in-flight streams at once, and one whose link drops fails them at the keepalive timeout.

A connection-level failure on the worker's channels (the load poll, or the stream that carries its load records or KV events), while nothing has been heard from the worker for `--worker-stall-secs` (default `2`), excludes the worker from routing as **unreachable**: every routing policy skips it while any un-vetoed worker remains, and requests already running on it are unaffected. A failure that comes while a recent contact still stands is remembered: a background check running several times a second vetoes the worker once the threshold passes without further contact, so the exclusion lands at the threshold rather than at the next failed poll. Vetoing a `Ready` worker also brings its next health probe forward (one early probe per probe timeout), so a worker that is really gone is demoted — or re-admitted by a passing probe — without waiting out the probe interval.

- **Connection failures only.** A request deadline or an engine-side error means the worker is slow or wrong, not gone; neither arms the veto, so a slow worker that still streams does not flap in and out of routing. A failed health probe is likewise left to the health checker. An HTTP worker's failed polls never arm the veto either: HTTP workers are watched by health checks and the [circuit breaker](circuit-breakers.md) instead.
- **Any successful contact clears it.** The first load record, answered poll, passing health probe, token, or response re-admits the worker at once. The same contact closes the worker's circuit breaker if the outage's failures opened it, so re-admission is not held up by the breaker's timeout; fresh failures reopen the breaker as usual.
- **`--worker-stall-secs 0` does not disable the rule.** It removes the silence requirement, so the first transport failure vetoes the worker regardless of recent contact. Raise the threshold instead if a flaky but working link vetoes workers too eagerly. The Python launchers accept the same flag (`--router-worker-stall-secs` under `smg serve`).

### When an Engine Freezes

A frozen or paused engine is the opposite failure: the process is up, the connection stands, health probes and load polls keep answering — and no tokens come. No transport failure will ever report it. The gateway judges such a worker by progress instead: given evidence that it should be producing, no token and no completion for the **wedge bound** excludes the worker from routing as **wedged**. The bound is `--worker-wedge-secs` (default `3`) or, when longer, the time the engine may still need to prefill the prompts in flight on it, capped at 120 seconds — a batch that is still all in prefill streams nothing and is not wedged. Any of three signals is evidence:

- **A waiting queue without progress.** The gateway holds streaming requests in flight on the worker, the worker's load report shows a waiting queue (or one that grew since the previous report), and nothing has arrived within the bound.
- **A pile that grows or is deep.** The gateway's own in-flight streaming requests on the worker grow in number, or stand at least four deep, with nothing arriving within the bound; this needs no load report at all. The pile counts streaming gRPC generations only: HTTP workers, PD legs, and non-streaming generations give no signal between dispatch and completion, so they never form a pile and are never judged by one — though a non-streaming generation's single answer counts as progress like any token.
- **The engine's own silence.** A servicer that pushes load records reports how long its engine has produced nothing for the streaming requests it holds (even on the first request the engine ever receives); a generation the engine reports only at its end, or every so many tokens, is quiet while healthy and counts no silence. Past its bound, the worker is vetoed whatever this gateway has in flight on it, so a frozen engine holding a single streaming request, or loaded only through another gateway replica, is caught too. Older servicers report no silence figure, and this signal stays quiet for them.

The engine's reported silence is allowed to run to `--worker-wedge-secs` or, when longer, to an allowance for the prefill the servicer reports in hand: twice the time that prefill takes at the rate the gateway has measured on the worker (twice, because the rate is an estimate), under the same 120-second cap. The reported prefill sums the prompt tokens of every client's requests the engine has produced nothing for yet, not just this gateway's, so a gateway with nothing of its own on the worker allows for the same prefill — and a frozen engine behind a deep queue of short prompts is caught at twice the queue's prefill time rather than at the threshold.

The wire decides what the rule does when a figure is missing — a rate the gateway has not measured yet, or a pending figure the servicer does not report. An engine whose wire reports every scheduler step (vLLM with stats logging on) is silent for one step at most while it serves, but that one step can be long: the step that starts a long multimodal prompt runs the encoder over the clip's frames inside it, and an engine building a kernel for a new shape within a length it has already run is silent the same way. A missing figure does not stop the verdict on this wire: until the gateway has measured a rate, the allowance is sized by a prior of 10,000 tokens per second, and while the servicer reports nothing pending (an engine frozen in decode) or no pending figure at all (an older servicer), the bare `--worker-wedge-secs` threshold is the whole bound. A wire that carries token batches only (SGLang, TokenSpeed, vLLM with `--disable-log-stats`) is silent through a whole prefill, so it passes no verdict without the pending figure or until the gateway has measured a rate: the prior is a guess, not evidence against an engine that prefills slower than it.

The allowance never lifts a veto already in place: a vetoed worker can still receive requests (a veto steers, it never refuses), and a long prompt landing behind its frozen engine stretches the pending figure without being output. A standing veto is therefore judged at the bare threshold on either wire, whatever the servicer reports pending, until the engine produces again or a token arrives.

One kind of prompt stretches the bound to its cap: while the worker is prefilling a prompt longer than any it has answered since the gateway started (once it has answered at least one), the bound is the whole 120 seconds, whatever the signal — an engine meeting a shape it has not run may stop to build a kernel for it first, and nothing on the wire tells that from a freeze. The grace never clears a veto already in place, and a real freeze met on such a prompt is caught at the cap instead of the threshold, once per new longest prompt.

The veto ends with progress, or when the evidence behind it is gone:

- **Progress**: any token or completion from the worker.
- **Nothing left in flight**: an empty pile lifts the veto (unless the engine's own record still reports it stuck). If the engine is still frozen, the next requests re-arm the veto within the bound.
- **The engine producing again**: a load record that no longer reports a silence past its bound clears the veto, as long as this gateway holds no silent pile of its own on the worker.
- **The connection failing or going silent**: a transport failure followed by silence for `--worker-stall-secs` converts the veto to unreachable, which the first contact clears — a wedged worker whose connection the keepalive tears down is not left waiting for progress from streams that no longer exist. Total silence converts it the same way: a wedged worker that had pushed load records, and from which nothing arrives on any channel for `--worker-stale-secs`, is re-judged as unreachable, as described under [When a Worker Goes Silent Entirely](#when-a-worker-goes-silent-entirely).

`--worker-wedge-secs 0` disables the wedge rule, and with it the per-request bound on how long a disaggregated prefill leg may stay silent before its request fails over. The Python launchers accept the same flag (`--router-worker-wedge-secs` under `smg serve`).

### When a Worker Goes Silent Entirely

A gRPC worker's servicer streams the worker's load records to the gateway: on a worker placed by a cache-aware policy the records ride its KV event batches, and on a worker under any other policy the servicer streams the records alone, on a loads-only stream. A cache-aware-placed worker whose servicer has no KV events to relay refuses the event subscription, and the gateway falls back to the same loads-only stream, so its records keep coming. Either way a heartbeat record fills every quiet spell, so while such a worker is reachable the gateway hears from it every few seconds. (Under [`--disable-load-monitoring`](#load-monitoring), the loads-only stream is opened only when something needs the worker's load — the same gate that decides its polls.)

Once a worker has pushed a load record, it is held to that cadence: when nothing arrives from it on any channel — no load record, no answered poll, no passing health probe, no streamed token — for `--worker-stale-secs` (default `15`), the gateway excludes it from routing as unreachable (the same exclusion a transport failure arms). A total silence that long means a dead worker or a one-way link the transport has not reported yet. The check runs several times a second, so the exclusion lands at the threshold itself rather than waiting for the next failed poll.

- **Only workers that have pushed a load record are judged by silence.** HTTP workers never push one, and a ZMQ worker's load rides its output batches, not a gRPC stream, so neither is judged. The same goes for a gRPC worker whose stream has delivered no record: a servicer too old to serve the stream or to attach load records, or a stream that has not connected yet. From these workers, an answered poll each interval and a passing health probe are all that is expected.
- **Any contact clears the exclusion.** The first load record, answered poll, passing health probe, or streamed token re-admits the worker at once. A worker that is still streaming tokens is never considered stale.
- **Health status is untouched.** The exclusion is independent of the health checker's state machine and of the overload veto; it starts and ends with contact alone.
- **Keep `--worker-stale-secs` above `--load-monitor-interval`.** That way, a worker whose stream stopped while its load poll still answers keeps making contact before the threshold. The default of `15` sits above the default 10-second poll interval and allows for several missed heartbeats; `0` disables the rule. The Python launchers accept the same flag (`--router-worker-stale-secs` under `smg serve`).

### When Every Worker Is Vetoed by Liveness

A liveness veto steers traffic away; it never refuses a request. When every worker a request could use is one the liveness tracker doubts — the single worker of a one-worker model, or a whole pool vetoed at once — the gateway routes the request anyway, to the least-loaded candidate that is healthy with a closed or half-open circuit breaker. Refusing would turn a suspicion into an outage, and a worker that really is gone fails the request as fast as a refusal would. Prefill/decode pairs are steered the same way, to the least-loaded routable pair. Each request that falls back to a doubted worker counts in `smg_worker_liveness_fallback_total`.

No veto touches the worker's health status: the health checker keeps its own state machine, and a veto ends on its own rule's evidence — contact for an unreachable worker, progress for a wedged one.

A veto is visible while it lasts: the `smg_worker_stalled` gauge reads `1` for the worker, labeled with the reason (`unreachable` or `wedged`), and the gateway logs `Worker vetoed by liveness` with the cause when a veto is set and `Worker re-admitted by liveness` when it clears.

---

## Configuration

Protection needs no flag. This example raises the queue ceiling and turns the shed on:

```bash
smg launch \
  --worker-urls http://w1:8000 http://w2:8000 \
  --worker-overload-waiting-requests 16 \
  --worker-overload-shed
```

### Gateway Thresholds

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--worker-overload-protection` | on | Protection is on by default, so the flag changes nothing; it is kept so command lines written for earlier releases parse unchanged. |
| `--disable-worker-overload-protection` | off | Switches both gateway thresholds off: no worker is left out of routing for its waiting queue or KV usage. Per-worker `overload` blocks still apply. |
| `--worker-overload-waiting-requests` | `8` | Waiting requests, summed across DP ranks, at or above which a worker is overloaded. Integer `>= 1`. |
| `--worker-overload-token-usage` | `0.8` | Mean KV token usage at or above which a worker is overloaded. Fraction in `(0.0, 1.0]`. |
| `--worker-overload-shed` | off | Refuses a request with `503 worker_overload_protection_shed` when every worker it could use is overloaded, instead of routing it to the least-loaded one, and refuses it the same way when the worker chosen for it crossed a threshold between selection and dispatch. |

Both thresholds are always set; an explicit value replaces the default for that signal. The command line has no switch for one signal alone: `--disable-worker-overload-protection` turns both off, and a per-worker `overload` block still applies afterwards.

!!! note "Validation"
    Both comparisons are inclusive (`>=`), so a threshold of `0` would veto every worker unconditionally. Startup rejects `--worker-overload-waiting-requests 0` and any `--worker-overload-token-usage` outside `(0.0, 1.0]`, including `0`. A token usage threshold of `1.0` is accepted and vetoes a worker only when its KV cache is full.

The Python launchers accept the same flags; under `smg serve` they take the `--router-` prefix (for example `--router-worker-overload-shed`). See the [Configuration Reference](../../reference/configuration.md#worker-overload-protection) for every flag.

### Per-Worker Thresholds

Fleets that mix GPU types or model sizes saturate at different points. Give a worker its own thresholds with an `overload` block in its worker spec when you register it through the [Admin API](../../reference/api/admin.md):

```bash
curl -X POST http://localhost:30000/workers \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "http://gpu-small:8000",
    "overload": {
      "waiting_requests": 4,
      "token_usage": 0.7
    }
  }'
```

| Field | Type | Description |
|-------|------|-------------|
| `overload.waiting_requests` | integer | Overrides `--worker-overload-waiting-requests` for this worker. Must be `>= 1`. |
| `overload.token_usage` | number | Overrides `--worker-overload-token-usage` for this worker. Must be in `(0.0, 1.0]`. |

- **Per signal**: a field set in the block wins; an omitted field falls back to the gateway value.
- **Applies on its own**: a block keeps protection on for its worker even under `--disable-worker-overload-protection`.
- **Resolved at registration**: out-of-range values fail that worker's registration. The `POST` is still answered with `202 Accepted`, but the worker is not added.
- **Not patchable**: `PATCH /workers/{worker_id}` cannot change the block and keeps it as is. To change it, send the complete spec with `PUT /workers/{worker_id}`, which re-runs registration (data-parallel workers need `DELETE` and a new `POST` instead).
- **Visible**: `GET /workers` returns the block as part of each worker's spec.

Workers without a block, including those from `--worker-urls` and service discovery, use the gateway thresholds. External API workers (OpenAI and other providers) have no load feed, so gateway thresholds are not applied to them.

### Under Grand Central

Under [Grand Central](../routing/load-balancing.md#grand-central) (`--grand-central`), placement follows a policy document, and the document's per-role **load limits** judge overload instead of the worker flags. With no document supplied, the gateway writes each gateway threshold into the generated document as a load limit for every role; a supplied `--policy-spec` states its own load limits, and a `--worker-overload-*` threshold typed beside one is refused at startup. Workers are built with no thresholds of their own, so per-worker `overload` blocks are not read where Grand Central places requests. A worker over a limit returns once its load falls to the limit's reopen mark — 90% of the ceiling unless the document says otherwise — rather than on the first report under it, and the limits are judged at placement only, with no dispatch-time re-check. Whether an all-vetoed request is shed or steered is the document's word too: its bindings' `overload` blocks (`shed_when_all_vetoed`), seeded from `--worker-overload-shed` in the generated document. `--disable-worker-overload-protection` makes the generated document write no limits and switch overload handling off. Under a remote controller (`--grand-central-address`), the controller polls the workers and the pushed document rules the same choices; see [A Gateway Under the Controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller).

---

## Behavior

### Excluding a Worker

While a worker is overloaded:

- **Every routing policy skips it** while another candidate is under the thresholds, on the HTTP and gRPC routers, for regular workers and for each leg of a prefill/decode pair. Hash-based and sticky policies treat it like an unhealthy worker and route the key elsewhere while the veto lasts. Two placements are not steered by the thresholds unless `--worker-overload-shed` is set: a prefill pool placed by `cache_aware`, which the policy's own spill gate balances, and a request that `consistent_hashing` places by routing key on regular (not prefill/decode) workers (a routing-key header, or the override's `rid`-derived key, and no `X-SMG-Target-Worker`), which stays on its ring owner because moving it would discard the conversation's cached prefix there. That keyed request still moves when its owner is not ready, its circuit breaker is open, or a liveness veto excludes it.
- **Requests already running on it are unaffected**. The veto only applies to selection.
- **It returns to routing** on the first load report — a poll's, or a streamed record — under every threshold.

### When Every Worker Is Overloaded

When every worker the request could have been routed to is overloaded, the gateway never queues it. The verdict is judged over the **routable candidates** in the pool that selection drew from (same model, worker type, and transport): the workers that are healthy with a closed or half-open [circuit breaker](circuit-breakers.md). A worker that is out for another reason — unhealthy, or blocked by its circuit breaker — neither suppresses the verdict on the rest of the pool nor receives the request. A pool with no routable worker at all is neither steered nor shed: the request gets the ordinary `503 no_available_workers`, whether or not its workers are also overloaded.

By default the gateway **steers**: the request goes to the routable worker with the fewest requests this gateway has in flight to it (ties drawn at random), and the placement counts in `smg_worker_overload_fallback_total{stage="selection"}`. The two placements exempt above are placed by their policy instead and counted the same way. A fleet that is uniformly over its ceilings is still a fleet, and refusing the request would turn a load signal into an outage.

With `--worker-overload-shed` the gateway **sheds** instead, rejecting the request at once:

```text
HTTP/1.1 503 Service Unavailable
Content-Type: application/json
Retry-After: 10
X-SMG-Error-Code: worker_overload_protection_shed
```

```json
{
  "error": {
    "type": "server_error",
    "code": "worker_overload_protection_shed",
    "message": "All workers for model 'meta-llama/Llama-3.1-8B-Instruct' are overloaded",
    "param": null
  }
}
```

- **`Retry-After`** is the gateway's load-monitor interval, rounded up to whole seconds (at least `1`): the next load report that could clear a worker's veto is at most one poll interval away, though a streamed record may clear the veto sooner. Clients should wait that long before retrying.
- **Not retried internally**: the gateway's retry layer never retries a shed, so the answer comes back immediately rather than after rounds of backoff against the same verdict.
- **Trustworthy code**: `X-SMG-Error-Code` is set only by the gateway and is stripped from responses forwarded from workers, so it always marks a decision this gateway made.
- **Dispatch-time re-check**, under `--worker-overload-shed` only: if the chosen worker is flagged between selection and dispatch, the request is shed with the message `Worker '<url>' for model '<model>' became overloaded before dispatch`. The gateway sheds instead of re-selecting; the flag only moves when a load report arrives, so this window is rare. Without the flag the dispatch stands: the worker was the right choice when it was made.
- **A mixed-cause pool still sheds**: the verdict counts only the routable candidates, so a pool whose every routable worker is overloaded sheds even while its other workers are unhealthy or blocked by their circuit breakers.

---

## Load Monitoring

The load monitor feeds overload protection, the load-aware routing policies (`cache_aware`, `power_of_two`, `least_load`), [`GET /loads`](../../reference/api/admin.md#get-loads), the `engine_load` field of `GET /workers`, and the `smg_engine_*` gauges. It covers every worker from registration onward, whatever the routing policy and whether or not anything consumes the data: each group is polled at `--load-monitor-interval`, and a gRPC worker whose stream delivers load records is served by the stream, with the poll as its fallback (see [Polling](#polling)).

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--load-monitor-interval` | `10` | Seconds between polls of each worker group. Must be `> 0`. The interval, rounded up to whole seconds, is also the `Retry-After` value on overload sheds. |
| `--load-monitor-interval-ms` | unset | The poll interval in milliseconds, `100` at the least. When set, `--load-monitor-interval` is not read. |
| `--disable-load-monitoring` | off | A group is polled only when a load-aware policy (or `--dp-minimum-tokens-scheduler`), `--engine-metrics`, or overload protection on one of its workers needs the data. The same gate decides whether a gRPC worker's loads-only stream is opened: a worker nothing needs load data for is neither polled nor subscribed. It never cuts off a load feed that routing or protection depends on; with the default `cache_aware` policy, groups are still polled. |
| `--engine-metrics` | off | Forces polling so the `smg_engine_*` gauges are populated when nothing else needs the data. Only matters together with `--disable-load-monitoring`: by default every successful poll is already exported. |

See [Load Monitoring Configuration](../../reference/configuration.md#load-monitoring-configuration) for the full reference.

---

## PD Decode Admission Window

In gRPC prefill/decode disaggregation, SGLang-lineage engines (SGLang, TokenSpeed) start a bootstrap deadline on the prefill leg as soon as a request lands, and it only clears once the decode engine has admitted the request. Decode admission is bounded by the engine's running window (`--max-running-requests` / `--max-num-seqs`), so a burst wider than that window lets prefill deadlines expire while requests wait in the decode queue.

The gateway therefore never has more disaggregated requests in flight to a decode worker than that worker's running window holds (counted per gateway instance):

- **Room in the window**: the request is dispatched immediately.
- **Window full**: the request waits in the gateway for up to `--pd-admission-wait-secs` (default `30`). If no room frees, it is shed with the `503 worker_overload_protection_shed` response and `Retry-After` header described above, whether or not `--worker-overload-shed` is set.
- **Wider than the window**: a batched request that needs more rooms than the chosen decode's window holds is shed immediately. One that needs more rooms than even the widest decode window that could serve it is refused with `400 pd_request_wider_than_decode_window` instead: no retry can succeed, so split it into smaller requests.
- **`0`** sheds as soon as the window is full, without waiting.
- **No window known**: a worker with no window label is not gated until one of its load reports states its window.

The gateway learns a worker's window from its `max_num_seqs` or `max_running_requests` label when one names it — the gRPC servicers advertise the label, and a hand-set label pins the window to the operator's figure. A labelled window never moves. A worker whose labels name no window takes it from its newest complete [load report](#load-monitoring) instead: one listing every DP rank, each stating its own window, summed across the ranks. A later report that states a different figure moves the bound, narrower or wider, and requests already waiting are held to the newest one; a report that states none leaves the last window standing.

This gate is on by default and independent of the overload thresholds; `--disable-pd-admission` switches it off. Keep the wait well under the engine's bootstrap deadline (120 s on TokenSpeed) so a request that waits still dispatches with time to spare. `smg_pd_admission_waits_total` counts dispatches that waited and were admitted; `smg_pd_admission_sheds_total` counts sheds; `smg_pd_admission_window` reports the window the gate holds each decode worker to. See [PD Disaggregation](../routing/pd-disaggregation.md) for the rest of the PD request path.

---

## Monitoring

### Metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_workers_overloaded` | Gauge | `model` | Workers of the model currently excluded by overload protection. Updated when a worker's verdict changes. |
| `smg_worker_overload_shed_total` | Counter | `stage` | Requests shed with `worker_overload_protection_shed`. `stage` is `selection` (every routable candidate overloaded), `dispatch` (chosen worker flagged before dispatch), or `pd_admission` (decode window full). |
| `smg_worker_overload_fallback_total` | Counter | `stage` | Requests placed although every worker they could use was overloaded, because shedding is off: routed to the least-loaded worker or, for a cache-aware prefill pool of a prefill/decode pair or a request `consistent_hashing` places by routing key, placed by that policy. `stage` is `selection`. |
| `smg_worker_stalled` | Gauge | `worker`, `reason` | `1` while a liveness veto excludes the worker from routing. `reason` is `unreachable` or `wedged`. |
| `smg_worker_stall_transitions_total` | Counter | `worker`, `reason` | Liveness vetoes set on the worker, counted each time one lands. |
| `smg_worker_liveness_fallback_total` | Counter | `stage` | Requests routed to a worker the liveness tracker vetoed because every routable candidate was vetoed. `stage` is `selection`. |
| `smg_pd_admission_waits_total` | Counter | none | gRPC PD dispatches that waited for decode room and were admitted. |
| `smg_pd_admission_sheds_total` | Counter | none | gRPC PD dispatches shed by the decode admission window. |
| `smg_pd_admission_window` | Gauge | `worker` | The running window the admission gate holds the decode worker to: its label's figure, else its newest complete load report's. `0` while none is known and the gate abstains. |
| `smg_engine_waiting_requests` | Gauge | `worker`, `model`, `dp_rank`, `role` | Engine-reported waiting requests per DP rank, from the worker's load reports (polled or streamed). |
| `smg_engine_token_usage` | Gauge | `worker`, `model`, `dp_rank`, `role` | Engine-reported KV token usage (0.0–1.0) per DP rank, from the worker's load reports (polled or streamed). The gauge carries the report's `token_usage`; the overload verdict reads a rank's `active_token_usage` instead where the rank reports one (see [Signals](#signals)). |

The other `smg_engine_*` gauges (running requests, generation throughput, prefix cache hit rate, and the PD transfer gauges) come from the same reports; `role` is the worker's registered role (`prefill`, `decode`, or `null` for regular and encode workers) — only the PD transfer gauges carry the engine-reported role instead. While a worker stays registered but is out of `Ready`, its `smg_engine_*` gauges are set to `-1`, so the queries below filter with `>= 0`. A removed worker's series are dropped from the scrape entirely. The full list is in the [Metrics Reference](../../reference/metrics.md).

### Useful PromQL Queries

<div class="grid" markdown>

<div class="card" markdown>

#### Vetoes and Sheds

```promql
# Workers currently excluded, per model
smg_workers_overloaded

# Shed rate by stage
sum by (stage) (
  rate(smg_worker_overload_shed_total[5m])
)

# Requests steered onto an all-overloaded pool (shedding off)
sum(rate(smg_worker_overload_fallback_total[5m]))
```

</div>

<div class="card" markdown>

#### Headroom per Worker

```promql
# Mean exported KV usage per worker
avg by (worker, model) (smg_engine_token_usage >= 0)

# Waiting requests per worker (the queue signal)
sum by (worker, model) (smg_engine_waiting_requests >= 0)
```

</div>

</div>

`smg_engine_token_usage` carries each rank's total `token_usage`. On an engine that reports the active, non-evictable share (`active_token_usage` — the TokenSpeed servicers always report one), the verdict scores that share instead, so the gauge can sit at or above the KV signal the threshold judges: a healthy prefix cache keeps the gauge high while the verdict's mean stays low.

### Alerting Example

```yaml
groups:
  - name: smg-overload-protection
    rules:
      - alert: WorkersOverloaded
        expr: smg_workers_overloaded > 0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "{{ $value }} worker(s) for {{ $labels.model }} excluded by overload protection"

      - alert: OverloadShedding
        expr: sum(rate(smg_worker_overload_shed_total[5m])) > 0
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "SMG is shedding requests with worker_overload_protection_shed"
```

With shedding off (the default), `smg_worker_overload_shed_total` moves only for PD admission sheds; an all-overloaded fleet shows in `smg_worker_overload_fallback_total` instead, so alert on that counter as well.

---

## Production Tuning

### Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

#### :material-shield-check: The Defaults

Nothing to pass: a worker leaves routing at 8 waiting requests or 80% KV usage, and an all-overloaded fleet is steered, not refused.

```bash
smg launch
```

**Use when**: Starting out; size the ceilings from your own traffic afterwards

</div>

<div class="card" markdown>

#### :material-tray-full: Ceilings Sized to the Fleet

Move the ceilings to where your engines saturate, read from `smg_engine_waiting_requests` and `smg_engine_token_usage` at healthy peak load.

```bash
smg launch \
  --worker-overload-waiting-requests 16 \
  --worker-overload-token-usage 0.9
```

**Use when**: The defaults veto workers that still have headroom, or never fire

</div>

<div class="card" markdown>

#### :material-server-network: Mixed Fleet

Gateway defaults plus `overload` blocks on the workers that saturate earlier.

```bash
smg launch
# then register small workers with
# "overload": {"waiting_requests": 4}
```

**Use when**: Workers differ in GPU memory or batch size

</div>

<div class="card" markdown>

#### :material-timer-outline: Faster Reaction

Poll more often, so vetoes set and clear sooner and `Retry-After` is shorter.

```bash
smg launch \
  --load-monitor-interval 5
```

**Use when**: Bursty traffic, and workers can take more frequent load polls

</div>

<div class="card" markdown>

#### :material-close-octagon: Shed Instead of Steer

Refuse a request with `503` and `Retry-After` when every worker it could use is over a ceiling.

```bash
smg launch \
  --worker-overload-shed
```

**Use when**: Clients honor `Retry-After`, and a fast `503` is better than a slow answer from a saturated engine

</div>

</div>

The values above are starting points, not recommendations for your hardware. Size the waiting-requests ceiling from `smg_engine_waiting_requests` at healthy peak load, and set it above that normal peak. When sizing the KV ceiling from `smg_engine_token_usage`, remember that on engines reporting an active share the gauge sits at or above the signal the verdict scores (see [Metrics](#metrics)).

### Tuning Guidelines

| Symptom | Potential Adjustment |
|---------|---------------------|
| Workers vetoed (or, under `--worker-overload-shed`, requests shed) while engines still have headroom | Raise the thresholds, or give larger workers their own `overload` block |
| Latency climbs but no worker is ever vetoed | Lower `--worker-overload-token-usage`, or add `--worker-overload-waiting-requests` |
| Bursts overshoot the ceiling before the veto lands | Lower the poll interval (`--load-monitor-interval`, or `--load-monitor-interval-ms` for sub-second polls), or use `least_load`, which also counts requests dispatched since the last poll |
| Protection never engages on some workers | Check that they report load: `GET /loads` omits workers without a report (for example gRPC MLX, or a TensorRT-LLM worker whose servicer does not answer the load poll), and a vLLM gRPC worker started with `--disable-log-stats` never trips a signal — the default servicer reports zero waiting requests and KV usage, and the deprecated Python servicer's polls come back empty |
| Cache-aware keeps piling onto a hot worker until it is vetoed | Set `--overload-token-usage-threshold` below `--worker-overload-token-usage`, so cache-aware spreads load before the veto fires |
| gRPC PD requests shed at stage `pd_admission` | Add decode capacity, or raise `--pd-admission-wait-secs` while keeping it under the engine's bootstrap deadline |
| Every worker is over a ceiling and requests still land on saturated engines | That is the steering default, counted in `smg_worker_overload_fallback_total`; set `--worker-overload-shed` to refuse them with `503`, and bound what the gateway accepts with [rate limiting](rate-limiting.md) |

Overload protection steers, or sheds under `--worker-overload-shed`; it never queues. Keep [rate limiting](rate-limiting.md) or the [priority scheduler](priority-scheduling.md) in front of it to bound what the gateway accepts, and make sure clients honor `Retry-After`.

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-tray-full: Rate Limiting

Gateway-side concurrency limits and queuing, applied before routing.

[Rate Limiting →](rate-limiting.md)

</div>

<div class="card" markdown>

### :material-priority-high: Priority Scheduling

Admit higher-priority traffic first when the gateway is at capacity.

[Priority Scheduling →](priority-scheduling.md)

</div>

<div class="card" markdown>

### :material-scale-balance: Load Balancing

The load-aware policies that read the same load reports.

[Load Balancing →](../routing/load-balancing.md)

</div>

<div class="card" markdown>

### :material-call-split: PD Disaggregation

Prefill/decode routing, where the decode admission window applies.

[PD Disaggregation →](../routing/pd-disaggregation.md)

</div>

<div class="card" markdown>

### :material-api: Admin API

Read the gateway's cached load snapshot with `GET /loads`.

[Get Loads →](../../reference/api/admin.md#get-loads)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Overload, PD admission, and engine load metrics.

[Metrics Reference →](../../reference/metrics.md)

</div>

</div>

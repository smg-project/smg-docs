---
title: Rate Limiting
---

# Rate Limiting

Rate limiting in SMG is gateway admission control. The gateway caps how many requests it runs at once, keeps a bounded number of extra requests waiting in a first-in, first-out queue, and turns the rest away with a status code and a `Retry-After` header that tell clients to back off. It is on by default: with `--max-concurrent-requests` unset (`-1`), the cap is derived from the host, 1024 permits per available core and at least 4096, far above a healthy gateway's in-flight count. Set a value to shape traffic, or `0` to turn admission control off.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-gauge: Standing-Concurrency Cap

At most `--max-concurrent-requests` requests hold a permit at once, from admission until the last byte of the response.

</div>

<div class="card" markdown>

### :material-tray-full: Bounded FIFO Queue

Up to `--queue-size` requests wait for a permit. Each freed permit goes straight to the oldest waiter.

</div>

<div class="card" markdown>

### :material-timer-outline: Back-Off Signals

Sheds answer **429** or **503** with `Retry-After: 2` and an error code, so clients wait instead of retrying at once.

</div>

<div class="card" markdown>

### :material-chart-line: Observable

Gauges for permits in use and queue depth, and counters for every shed.

</div>

</div>

---

## Why Limit Admission?

Without a cap, the gateway forwards every request it receives straight to the workers. During a traffic spike the extra work piles up inside the engines, latency climbs for every request, and clients that time out retry, which adds even more load.

With a cap, the amount of work in the fleet stays bounded. Excess requests wait briefly in the gateway's queue, or are turned away with a clear signal to retry later.

Admission control is gateway-wide: it limits how many requests run at once across all workers, before any worker is chosen. [Overload protection](overload-protection.md) works per worker: it stops routing to a worker whose own load signal (queued requests or KV-cache usage) crosses a threshold. When every candidate worker is over its threshold, the request goes to the least-loaded of them; it is shed with 503 only when `--worker-overload-shed` is set.

---

## How It Works

Admission control covers the inference routes, such as `/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/messages`, `/generate`, `/v1/embeddings`, and `/v1/rerank`. Health, model-listing, admin, and worker-management endpoints bypass it.

For each request:

1. **Take a permit.** If a permit is free, the request is admitted at once.
2. **Wait in the queue.** Otherwise, if a queue slot is free, the request waits there for a permit. Its body is not read until it is admitted, unless a WASM `OnRequest` module is attached, which reads the body first.
3. **Shed.** If the queue is full, or queueing is disabled, the request is rejected at once with **429**. If it waits longer than `--queue-timeout-secs`, it is rejected with **503**.

### Permit Lifetime

A permit is held from admission until the response finishes:

| Case | Permit is released when |
|------|-------------------------|
| Streaming response | The last chunk is sent, the stream fails, or the client disconnects |
| Non-streaming response | The response body has been sent |
| Client disconnects before the response starts | The gateway drops the request |

A request that is still waiting in the queue gives up its queue slot once the gateway notices that its client disconnected. With a small request body that is immediate, but a larger HTTP/1.1 request body that the gateway has not read yet can hide the disconnect until the request is admitted or times out.

Because a stream keeps its permit for as long as it streams, `--max-concurrent-requests` bounds *standing* concurrency: the number of requests in flight at any moment, long streams included.

### Queue

- **Hard bound.** A request that finds no free permit takes one of the `--queue-size` queue slots, or is shed with 429 at once. The queue never holds more than `--queue-size` requests.
- **First in, first out.** A freed permit is handed directly to the oldest waiting request. A new arrival cannot take a permit while others are waiting.
- **Timeout from queue entry.** `--queue-timeout-secs` counts from the moment the request starts waiting. A request that times out is shed with 503.
- **No queue.** `--queue-size 0` disables queueing: a request that finds no free permit is shed with 429 at once.

The FIFO handoff applies in both refill modes. A positive `--rate-limit-tokens-per-second` adds a sustained-rate bound on top of the cap, as described next.

### Token Bucket and Refill

Permits come from a token bucket whose capacity is `--max-concurrent-requests`. `--rate-limit-tokens-per-second` decides what admission spends and how it comes back:

| Behavior | Unset or `0` (default) | Positive rate `N` |
|----------|------------------------|-------------------|
| Admission takes | A token, which is a free slot | A token of rate budget, and a free slot under the cap |
| A finished response returns | Its token | Its slot only; rate budget comes back solely from the refill, `N` tokens per second, up to capacity |
| `--max-concurrent-requests` bounds | Requests in flight | Requests in flight, and the largest admission burst |
| Sustained admission rate | Not bounded | At most `N` requests per second |
| Queue order | Strict FIFO | Strict FIFO: refilled tokens also go to the oldest waiter |
| Longest queue wait | `--queue-timeout-secs` | `--queue-timeout-secs` |

With the default, the bucket's free tokens always equal `--max-concurrent-requests` minus the requests in flight. With a positive rate, a finished response cannot raise the admission rate, and the refill cannot push requests in flight past the cap: concurrency and rate are bounded together.

### Bound Ahead of Worker Selection

On the gRPC and ZMQ worker paths, `--queue-timeout-secs` has a second role: it also bounds how long an admitted request may sit inside the gateway — tokenization, worker selection, a PD request's prefill-admission wait — before a worker is chosen. A request that reaches worker selection later than that, counted from its admission (from its acceptance, when admission control is off), is shed with **503**, the error code `selection_queue_timeout`, and `Retry-After: 2`. These sheds are counted as `smg_admission_queue_rejected_total{reason="selection_timeout"}`. Requests to HTTP workers have no such bound.

### With the Priority Scheduler

When `--priority-scheduler-enabled` is set and the scheduler starts, it replaces this limiter on the same routes:

- The scheduler's slots and per-class queues handle concurrency and queueing. `--queue-size` is not used, and `--queue-timeout-secs` no longer bounds the admission wait — each class's own queue timeout does. Its [bound ahead of worker selection](#bound-ahead-of-worker-selection) still applies, counted from the scheduler's admission.
- `--max-concurrent-requests` no longer caps concurrency. The scheduler uses it as a fallback capacity while no healthy worker is registered, and it bounds the rate check's burst, described next.
- A positive `--rate-limit-tokens-per-second` (unless `--max-concurrent-requests` is `0`) becomes a plain request-rate check in front of the scheduler. Tokens refill at that rate, bursting up to `--max-concurrent-requests`, and are not returned when responses finish; a request that finds the bucket empty is shed with 429 `scheduler_queue_full` and `Retry-After: 2`.

If the scheduler fails to start, the gateway logs an error and falls back to the limiter described on this page. See [Priority Scheduling](priority-scheduling.md).

---

## Configuration

```bash
smg launch \
  --worker-urls http://w1:8000 http://w2:8000 \
  --max-concurrent-requests 100 \
  --queue-size 200 \
  --queue-timeout-secs 30
```

### Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--max-concurrent-requests` | `-1`: 1024 per available core, at least 4096 | Maximum requests holding a permit at once. A permit lasts for the full response, streaming included. `-1` derives the cap from the host; `0` turns admission control off. |
| `--queue-size` | `100` | Maximum requests waiting for a permit. `0` disables the queue. |
| `--queue-timeout-secs` | `60` | Longest time a request waits in the queue before it is shed with 503, and, on the gRPC and ZMQ worker paths, the longest an admitted request may sit [ahead of worker selection](#bound-ahead-of-worker-selection). Must be `> 0` when `--queue-size` is above `0`. |
| `--rate-limit-tokens-per-second` | unset (no rate limit) | Sustained admission rate in requests per second, bursting up to `--max-concurrent-requests`, which keeps bounding requests in flight (a finished response frees its slot, not rate budget). Unset or `0` means no rate limit: the cap alone bounds requests in flight. Must be `>= 0`. |

The limits apply per gateway process. With several gateway replicas in front of the same workers, the fleet-wide cap is the per-replica value times the number of replicas.

`--request-timeout-secs` (default `1800`) is the default timeout for requests the gateway sends to HTTP workers, so it also bounds how long a stalled HTTP request can keep its permit.

---

## What the Client Sees

Every admission shed uses the gateway's standard error format: a JSON body, an `X-SMG-Error-Code` header with the same code, and `Retry-After: 2`.

| Situation | Status | Error code | `Retry-After` |
|-----------|--------|------------|---------------|
| No free permit, and queueing is disabled | 429 | `admission_queue_full` | `2` |
| No free permit, and the queue is full | 429 | `admission_queue_full` | `2` |
| Waited in the queue longer than `--queue-timeout-secs` | 503 | `admission_queue_timeout` | `2` |

```json
{
  "error": {
    "type": "server_error",
    "code": "admission_queue_timeout",
    "message": "timed out waiting for an admission slot",
    "param": null
  }
}
```

Other layers also answer 429 or 503. The error code tells them apart:

| Error code | Status | Source |
|------------|--------|--------|
| `scheduler_queue_full`, `scheduler_queue_timeout`, `scheduler_preempted` | 429, 503 | The [priority scheduler](../../reference/priority-scheduler.md#response-codes), when enabled |
| `selection_queue_timeout` | 503 | The request sat inside the gateway [ahead of worker selection](#bound-ahead-of-worker-selection) longer than `--queue-timeout-secs` (gRPC and ZMQ worker paths; the response carries `Retry-After: 2`) |
| `worker_overload_protection_shed` | 503 | [Overload protection](overload-protection.md) shed the request, for example because every candidate worker is overloaded; see that page for its `Retry-After` |
| `tenant_rate_limit_exceeded` | 429 | [Tenant rate limiting](tenant-rate-limiting.md) |
| `policy_rate_limit_exceeded`, `policy_hold_full`, `policy_hold_timeout`, `policy_preempted` | 429 (or the status the policy spec's refusal block states), 503 for `policy_preempted` | A [Grand Central](../routing/load-balancing.md#grand-central) policy spec's admission: a rate limit, a full hold, a wait in a hold that ran out, or a higher-priority arrival that took the request's place (sent with `X-SMG-Preempted: true`). Never retried inside the gateway; `Retry-After` when the spec supplies one |
| `no_available_workers` | 503 | No worker for the model can take the request, for example because each one is unhealthy or has an open [circuit breaker](circuit-breakers.md); the response carries `Retry-After: 1` |

---

## Request Limits in One Place

Admission control is one of three bounds the gateway puts on a request: how many it holds at once, how large one request body may be, and how many bytes of preprocessed media it keeps in flight for the engines. Each has one flag, one default and one answer to the client. The linked pages hold the details; this table puts the bounds side by side.

| Bound | Flag | Default | Over the bound | Enforced by |
|-------|------|---------|----------------|-------------|
| Requests in flight | `--max-concurrent-requests` | `-1`: 1024 per available core, at least 4096 | `429 admission_queue_full` when no permit is free and the queue is full or off; `503 admission_queue_timeout` after `--queue-timeout-secs` (default `60`) in the queue | Admission, before routing (this page) |
| Requests waiting for a permit | `--queue-size` | `100` | Counted above | The admission queue |
| One request body | `--max-payload-size` | `536870912` bytes (512 MiB) | `413 request_body_too_large`, whether the length is declared up front or the body crosses the limit while it is read; the same limit caps every worker response body the HTTP routers buffer whole (the realtime routes excepted), and an over-limit body fails with `502 upstream_response_too_large` | The HTTP edge's body limit and the streamed-body relays ([Request Streaming](../performance/request-streaming.md)) |
| A body buffered to stay retryable | `--max-buffered-request-bytes` | `1048576` bytes (1 MiB) | Not an error: a larger eligible body streams to the worker and forfeits router-level retries ([Retries](retries.md)) | The request body path |
| Preprocessed media held for the engines | `--multimodal-max-inflight-bytes` | unset: no cap | `413 multimodal_payload_too_large` when one request's media exceed the whole budget; `429 multimodal_inflight_budget` with `Retry-After` when the budget does not free up within 2 seconds | The multimodal pipeline ([Multimodal](../architecture/multimodal.md)) |

How they compose:

- **Admission first, size second.** A request takes its permit before its body is read (a WASM `OnRequest` module reads the body first) and keeps the permit until the response ends, streaming included. The body limit is applied as the body arrives: a declared length over the limit is refused before anything else runs, and an undeclared body is cut off the moment it crosses the limit, so no frame past it is read from the client.
- **The default cap is a ceiling, not a target.** 1024 per core, at least 4096, sits far above a healthy gateway's in-flight count (arrival rate times latency). It exists so that a gateway under more load than it can serve sheds with `429` and `503` instead of parking requests without bound, each one holding its body and its encoding until it is served. Set `--max-concurrent-requests` to shape traffic, following the [Sizing Guidelines](#sizing-guidelines).
- **Memory follows the bounds.** The most a gateway holds for request bodies is the permits in use times the body size, plus the media budget. Size them together, and per gateway process: a fleet of replicas multiplies each bound.

Not bounded here: prompt length, which is the engine's context window; per-tenant token and request budgets, which are [Tenant Rate Limiting](tenant-rate-limiting.md); and the depth an engine's own queue may reach, which is the ceiling of [Overload Protection](overload-protection.md), read from the engine's load reports.

---

## Monitoring

### Metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_admission_inflight` | Gauge | none | Requests holding a permit. A stream counts until its body finishes. |
| `smg_admission_queue_depth` | Gauge | none | Requests waiting in the admission queue. Never exceeds `--queue-size`. |
| `smg_admission_queue_rejected_total` | Counter | `reason`: `full`, `timeout`, `selection_timeout`, `multimodal_too_large`, `multimodal_inflight` | Queue-full (429) and queue-timeout (503) sheds, plus the 503s for requests held too long [ahead of worker selection](#bound-ahead-of-worker-selection). The two `multimodal_*` reasons are the `--multimodal-max-inflight-bytes` budget's refusals ([Multimodal](../architecture/multimodal.md)), recorded whether or not this limiter is on. |
| `smg_http_rate_limit_total` | Counter | `result`: `allowed`, `rejected` | Every admission decision. `rejected` also counts the 429s returned when queueing is disabled, which have no `smg_admission_queue_rejected_total` sample. |

These metrics are per gateway process; sum them across replicas. With the priority scheduler enabled, the admission gauges and the `full` and `timeout` sheds are not recorded (the scheduler exports its own `smg_scheduler_*` metrics), the other rejection reasons still are, and `smg_http_rate_limit_total{result="rejected"}` counts only its request-rate check.

Admission sheds also appear in `smg_http_responses_total` under their `error_code` label, and `smg_http_inflight_request_age_count` shows how long in-flight requests, streams included, have been running.

### Useful PromQL Queries

<div class="grid" markdown>

<div class="card" markdown>

#### Permits and Queue

```promql
# Permits in use (compare with --max-concurrent-requests)
max_over_time(smg_admission_inflight[5m])

# Requests waiting (compare with --queue-size)
max_over_time(smg_admission_queue_depth[5m])
```

</div>

<div class="card" markdown>

#### Sheds

```promql
# Sheds per second, by reason
sum by (reason) (rate(smg_admission_queue_rejected_total[5m]))

# Share of admission decisions that were rejected
sum(rate(smg_http_rate_limit_total{result="rejected"}[5m]))
  / sum(rate(smg_http_rate_limit_total[5m]))
```

</div>

</div>

### What to Watch

| Signal | Meaning | Action |
|--------|---------|--------|
| `smg_admission_inflight` stays at `--max-concurrent-requests` | Every permit is in use, so new requests queue | Add workers, or raise the cap if the workers have headroom |
| `smg_admission_queue_depth` reaches `--queue-size` | The queue is full, so new requests get 429 | Add capacity; a deeper queue only helps if waiters can be admitted before they time out |
| `smg_admission_queue_rejected_total{reason="timeout"}` rises | Requests wait longer than `--queue-timeout-secs` and get 503 | Add capacity, or shorten the queue so clients get a quick 429 instead of a long wait |

---

## Sizing Guidelines

### Concurrent Requests

A permit lasts for the whole response, so size the cap to the number of requests your workers can run at once:

```text
max_concurrent_requests ≈ total running capacity of the workers ÷ number of gateway replicas
```

- A worker's running capacity is its engine's limit on requests running at once, for example `--max-num-seqs` on vLLM or `--max-running-requests` on SGLang.
- The cap applies per gateway process, so divide by the number of replicas that share the workers.
- A higher cap moves queueing into the engines; a lower one leaves engine capacity unused.

### Queue Size

With no token refill, permits free up as responses finish and waiters are admitted in order. A request at queue position *k* waits roughly `k × average response time ÷ max_concurrent_requests`, so waiters deeper than this are likely to time out before they are admitted:

```text
queue_size ≈ max_concurrent_requests × queue_timeout_secs ÷ average_response_secs
```

Use the full response time, streaming included. A longer queue only delays the 503 for requests past this depth.

### Queue Timeout

Set `--queue-timeout-secs` below your clients' own request timeout, so a waiting request gets a 503 with `Retry-After` from SMG before the client gives up on its own.

### Token Refill Rate

Leave `--rate-limit-tokens-per-second` unset. Set it only to cap the sustained admission rate below what the concurrency cap alone allows. A finished response frees its slot but no rate budget, so a rate below your steady arrival rate turns ordinary traffic into queue waits and sheds; requests in flight never exceed `--max-concurrent-requests` either way.

---

## Example Configurations

=== "Interactive API"

    Short queue and timeout, so excess traffic gets a quick answer:

    ```bash
    smg launch \
      --worker-urls http://w1:8000 http://w2:8000 \
      --max-concurrent-requests 50 \
      --queue-size 25 \
      --queue-timeout-secs 5
    ```

=== "Batch Processing"

    Deeper queue and longer timeout, so requests wait their turn:

    ```bash
    smg launch \
      --worker-urls http://w1:8000 http://w2:8000 \
      --max-concurrent-requests 200 \
      --queue-size 500 \
      --queue-timeout-secs 60
    ```

=== "Request-Rate Cap"

    At most 100 requests in flight, and at most 50 admissions per second sustained, bursting up to the cap:

    ```bash
    smg launch \
      --worker-urls http://w1:8000 http://w2:8000 \
      --max-concurrent-requests 100 \
      --rate-limit-tokens-per-second 50
    ```

=== "Disabled"

    Requests are forwarded without an admission cap:

    ```bash
    smg launch \
      --worker-urls http://w1:8000 http://w2:8000 \
      --max-concurrent-requests 0
    ```

---

## Client-Side Handling

### Retry Strategy

Retry 429 and 503 responses after the `Retry-After` delay, and use the `X-SMG-Error-Code` header to tell the cases apart. Add jitter so clients that were shed together don't all retry at the same moment:

```python
import random
import time

import requests

def request_with_retry(url, data, max_retries=5):
    for attempt in range(max_retries):
        response = requests.post(url, json=data)

        if response.status_code in (429, 503):
            # SMG sheds carry Retry-After in seconds; fall back to exponential backoff.
            retry_after = response.headers.get("Retry-After")
            delay = float(retry_after) if retry_after else 2 ** attempt
            time.sleep(delay + random.uniform(0, 1))
            continue

        return response

    raise Exception("Max retries exceeded")
```

### Adaptive Rate

Monitor 429 and 503 responses and adjust the request rate:

```python
class AdaptiveClient:
    def __init__(self, base_rate=10):
        self.rate = base_rate

    def on_success(self):
        self.rate = min(self.rate * 1.1, 100)  # Increase slowly

    def on_rate_limit(self):
        self.rate = self.rate * 0.5  # Decrease quickly
```

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-shield-alert: Overload Protection

Per-worker load thresholds that take a saturated worker out of routing.

[Overload Protection →](overload-protection.md)

</div>

<div class="card" markdown>

### :material-priority-high: Priority Scheduling

Priority-aware admission with per-class queues, reserved slots, and preemption.

[Priority Scheduling →](priority-scheduling.md)

</div>

<div class="card" markdown>

### :material-swap-horizontal: Tenant Rate Limiting

Cap per-tenant LLM token and request consumption per minute — a different axis than this page's worker concurrency limits.

[Tenant Rate Limiting →](tenant-rate-limiting.md)

</div>

<div class="card" markdown>

### :material-electric-switch: Circuit Breakers

Isolate failing workers to prevent cascade failures.

[Circuit Breakers →](circuit-breakers.md)

</div>

<div class="card" markdown>

### :material-refresh: Retries

Automatic retry with exponential backoff for transient failures.

[Retries →](retries.md)

</div>

<div class="card" markdown>

### :material-heart-pulse: Health Checks

Proactive worker monitoring and failure detection.

[Health Checks →](health-checks.md)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Complete list of gateway metrics.

[Metrics Reference →](../../reference/metrics.md)

</div>

</div>

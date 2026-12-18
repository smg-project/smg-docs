---
title: Circuit Breakers
---

# Circuit Breakers

Circuit breakers prevent cascade failures by stopping traffic to unhealthy workers. They're essential for maintaining system stability when workers fail.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-electric-switch: Automatic Isolation

Automatically isolate unhealthy workers to prevent cascade failures across your inference fleet.

</div>

<div class="card" markdown>

### :material-lightning-bolt: Fail Fast

Detect failing workers and stop sending traffic immediately—no wasted requests or timeout waits.

</div>

<div class="card" markdown>

### :material-refresh: Self-Healing

Automatically test recovery and restore traffic when workers become healthy again.

</div>

<div class="card" markdown>

### :material-chart-line: Observable

Prometheus metrics for breaker state, state transitions, and recorded outcomes.

</div>

</div>

---

## Why Circuit Breakers?

Without circuit breakers, a failing worker can cause:

1. **Wasted requests**: Requests sent to failing workers timeout
2. **Increased latency**: Clients wait for timeouts before retry
3. **Resource exhaustion**: Connections pile up to dead workers
4. **Cascade failures**: Retry storms overwhelm remaining workers

Circuit breakers **fail fast**—they detect failing workers and stop sending traffic immediately.

---

## How It Works

Each worker has its own circuit breaker with three states:

<div class="grid" markdown>

<div class="card" markdown>

### :material-check-circle: Closed State

**Normal operation** - requests flow through.

- Each failed request increments a consecutive-failure counter
- A success resets the counter to zero; a failure more than `--cb-window-duration-secs` after the last restarts it at one
- Opens when the counter reaches `--cb-failure-threshold`

</div>

<div class="card" markdown>

### :material-close-circle: Open State

**Circuit tripped** - the worker is out of routing.

- No new requests are sent to the worker
- With no other worker available, requests get 503 `no_available_workers`
- Moves to half-open after `--cb-timeout-duration-secs`, or at once when the worker is promoted back to `Ready`
- Closes outright, with no half-open trial, when a contact clears the worker's `unreachable` liveness veto

</div>

<div class="card" markdown>

### :material-help-circle: Half-Open State

**Testing recovery** - the worker takes traffic again.

- Traffic to the worker is not throttled
- `--cb-success-threshold` consecutive successes close the circuit
- Any failure reopens it

</div>

</div>

---

## State Transitions

### Closed → Open

The circuit **opens** when:

```
consecutive_failures >= failure_threshold
```

`consecutive_failures` counts failed requests, not attempts: however many of a request's retries fail on the same worker, that worker's breaker is charged one failure, so the threshold's meaning does not shift with `--retry-max-retries`. Per-request counting applies to HTTP workers (regular and PD mode) and to gRPC and ZMQ workers (regular, PD, and EPD dispatch). For external provider workers, every failed attempt still counts individually.

A batched `/v1/embeddings` request on a gRPC worker also counts as one request to the breaker, even though the gateway dispatches it as one engine call per input: the breaker judges the whole batch once, on the worst answer among the calls. A worker failure outranks capacity pushback, which outranks a status that is the request's own fault (such as the rejection of one input), which outranks success — so a worker failure on any input reaches the breaker no matter where it sits in the batch. An answer that says nothing about the worker, such as a failed fetch of an input's media, is left out of the comparison. The worst answer is then classified as usual (see [What Counts as a Failure](#what-counts-as-a-failure)), so a batch whose worst answer is capacity pushback still records nothing.

A single successful request resets `consecutive_failures` to zero. `--cb-window-duration-secs` bounds the gap between the failures of a streak: while the circuit is closed, a failed request more than that many seconds after the previous failure starts the count anew at one, so only failures closer together than the window accumulate toward the threshold.

On the HTTP relays — the regular router's streamed answer and the disaggregated (PD) router's decode relay — a closed breaker samples a streamed response once, at the stream's end. A successful head (the `2xx` status and the response headers) records nothing when it arrives. If the worker ends the body with an error before its natural end, that cut is the stream's one sample: one failure, `504` when a timeout cut the body mid-stream and `502` for any other cut (the connection reset or closed, a malformed transfer). A stream the worker did not cut records one success at its end — a clean end and a client that left early count the same. Because no head success resets `consecutive_failures` in between, a worker that cuts every stream mid-body accumulates consecutive failures and opens its circuit. The end's success is taken only by a breaker closed at that point: a breaker that tripped while the stream ran and is still open or half-open at its end records nothing there; one that tripped and closed again in the meantime takes the success.

On a breaker that is not closed, the successful head records one success as soon as it arrives, before the body is relayed: the half-open trial is answered by heads rather than waiting for streams to end, and a stream that began before the breaker tripped is no part of the trial. (A head that finds an open breaker past its timeout moves it to half-open, like any other state check, and counts as the trial's first success.) A cut after such a head is one more sample, a failure recorded after the head's success.

After a failed head, the head's status is the breaker sample, and a cut of the body that follows records nothing more. On these relays, a cut is sampled outside the per-request counting above: if a request's attempt fails at the head and its retry on the same worker gets a successful head whose body is then cut, that worker is charged both for the failed head and for the cut — on a closed breaker, two consecutive failures, since the retry's head records no success between them.

This cut accounting applies on three paths: the two HTTP relays whose sampling is described above — the regular router's relay, and the disaggregated (PD) router's decode relay, where the cut is the decode worker's failure — and gRPC and ZMQ streams, where it charges the worker whose stream ended with the error. On gRPC and ZMQ streams an engine failure mid-stream samples the status it maps to, exactly as a failed dispatch of the same status does (see [What Counts as a Failure](#what-counts-as-a-failure)): a connection the engine's server cut maps to `502` and a deadline to `504`, both failures. The one exemption, described below, is the engine's own report that the request failed, on a non-streamed answer. Capacity pushback mid-stream still records nothing, and a mid-stream rejection of the request, mapped to a plain `400`, is still a success for the breaker. A constraint answer mid-stream — the worker's refusal of a constraint its engine cannot enforce (a grammar it fails to compile only after taking the call) or the report that the engine could not continue the request under its constraint — records nothing either.

A non-streamed gRPC or ZMQ answer's cut is charged under the per-request counting above, not outside it the way a streamed answer's cut is: however many of a request's attempts fail on the same worker, stream cuts included, that worker is charged one failure.

On gRPC and ZMQ streams, the engine's own report that the request failed — the engine finished the request with an error, returned to the client as a `500` — charges the breaker only when the answer is streamed. A streamed answer samples that `500` like any other cut; a non-streamed answer records nothing on the breaker for it, on regular dispatch and on both sides of a disaggregated (PD) pair. The exemption is the engine's explicit report alone: a transport cut, a deadline, or any other mapped failure charges the worker whether or not the answer is streamed.

The exemption has one timing boundary, on a PD pair's prefill side under [parallel dispatch](../routing/pd-disaggregation.md#parallel-dispatch-sglang-tokenspeed) (SGLang and TokenSpeed pairs): a report that ends the prefill stream before the decode side has answered the call that opens its stream fails the attempt at once, and that failure is charged to the prefill worker like any failed dispatch — whether or not the answer is streamed, still once per request. Once the decode side has answered, the report is recorded as above: the `500` when the answer is streamed, nothing when it is not.

A regular (non-PD) dispatch to a gRPC or ZMQ worker records its breaker success at the stream's first response, not when the worker accepts the call: these streams have no response head, and a call the worker took but never answered is no success. With a request deadline armed, every unanswered call ends with the deadline's `504` and no success before it, so a worker that accepts every call and answers nothing opens its circuit after `--cb-failure-threshold` requests in a row. On ZMQ workers the deadline is armed by default: their links carry `--request-timeout-secs` (default `1800`) or the worker's own `timeout_secs`. On gRPC workers it is opt-in: `--grpc-request-timeout-secs` defaults to `0`, which arms no deadline, and without one the gateway waits on a silent worker as long as the client does — a stream the client gives up on records nothing on the breaker.

On the PD HTTP router an attempt runs on two workers, a prefill and a decode. A failure one side causes by itself — its worker's own error status, a transport failure on the call to it, or its body cut after a successful head — is recorded on that side's worker alone; the healthy partner is not charged a failure for that attempt. A request timeout is the request's end rather than either side's own failure: on sequential dispatch (decode contacted only after the prefill answers) and under the opt-in concurrent [MoRI-IO](../routing/pd-disaggregation.md#mori-io-http) WRITE dispatch, its `504` is recorded on the side the timeout cut; a timeout that cuts the parallel dispatch (both sides sent at once) names no side, so its `504` is recorded on both workers. The exception to the double charge is a prefill whose body is already draining in the background (a streamed request without logprobs whose prefill returned a successful head): its worker's outcome is whatever the drain records — nothing, when the request's end cancels it mid-drain — so the `504` reaches only the decode worker. See [PD Disaggregation](../routing/pd-disaggregation.md#failures-cancellation-and-streaming).

External provider workers never charge the breaker for a body cut: on the OpenAI-compatible endpoints their breaker records the head's status when the provider answers and nothing more for the stream, and the native Messages API passthrough for Anthropic-type providers records no breaker sample at all.

### Open → Half-Open

Once the circuit has been open for `--cb-timeout-duration-secs`, the next check of the worker's state (for example, during worker selection) moves it to half-open.

A promotion back to `Ready` is a second trigger: when a demoted worker's [health checks](health-checks.md) pass again and promote it — or any other path returns it to `Ready` — its open circuit moves to half-open at once, so the worker takes traffic as soon as its health returns instead of waiting out the timeout. The trial is the same one the timeout starts: `--cb-success-threshold` consecutive successes close the circuit, and any failure reopens it for a full timeout.

A promotion also resets the consecutive-failure count of a circuit the outage left closed, so the first failure after the worker's return does not open the circuit on the outage's account. Each promotion starts at most one trial: passing probes on a worker that is already `Ready` are not a promotion, so a circuit that reopens during the trial waits for its open timeout, for the worker's next demotion and promotion, or for a contact that clears a new `unreachable` veto.

### Open → Closed

A worker whose connection failures open its circuit usually trips the [liveness veto](overload-protection.md#when-a-worker-dies-or-loses-its-link) in the same outage: its load poll, load-record stream, or KV-event stream fails, and after `--worker-stall-secs` of silence the gateway marks it **unreachable**. The first successful contact from such a worker — a load record or KV-event batch, the reconnect of either stream, an answered poll, a passing health probe, a token, or a response — clears the veto and closes its circuit in the same step: the breaker moves straight to closed from open or half-open, and both consecutive counters are zeroed.

The worker is back in routing at once, with no open timeout and no half-open trial. The contact says the worker is reachable again: fresh failures must reach the failure threshold to reopen the circuit.

If the outage also demoted the worker, [health checks](health-checks.md) still gate its return. A load record, KV-event batch, stream reconnect, or answered poll also runs the demoted worker's probe at once instead of at its next scheduled slot; a token or a response clears the veto without hurrying the probe.

A circuit the outage left closed makes no transition, but the contact still zeroes its failure count, so the first failure after the return does not open it on the outage's account.

The close is recorded in `smg_worker_cb_transitions_total` as an `open` → `closed` (or `half_open` → `closed`) transition. Only a cleared `unreachable` veto closes a circuit this way: the end of a `wedged` veto leaves the breaker where it was, and an HTTP worker, whose failed polls never arm the veto, leaves its open circuit through the timeout or a `Ready` promotion, as described above.

### Half-Open → Closed

If `--cb-success-threshold` consecutive requests succeed, the circuit closes and normal operation resumes. A contact that clears the worker's `unreachable` veto also closes a half-open circuit at once, cutting the trial short (see *Open → Closed*).

### Half-Open → Open

If any request fails during half-open, the circuit reopens immediately and the open timeout starts over.

---

## What Counts as a Failure

The breaker classifies outcomes by the status of the response a worker sends back. Capacity pushback is not a failure:

| Worker outcome | Recorded as |
|----------------|-------------|
| `2xx`, or any status not listed below (for example a plain `400` or a `404`) | Success |
| `408`, `500`, `502`, `503`, `504` | Failure |
| No response (connection error or timeout), recorded as the 5xx the gateway returns for it | Failure |
| The worker cuts a streamed body: on the HTTP relays (after a successful head), recorded as `504` (timeout) or `502` (any other cut) — on a closed breaker, the stream's only sample; on gRPC and ZMQ streams, recorded as the status the cut maps to, whether or not a response has arrived yet — except, on a non-streamed answer, the engine's own report that the request failed, which records nothing unless it fails a PD pair's parallel dispatch before the decode side answers; see [State Transitions](#state-transitions) | Failure |
| `429` (capacity pushback) | Nothing: neither a failure nor a success |
| An oversized request to a gRPC worker, refused at a message-size limit and answered `400` with `media_too_large` | Nothing: neither a failure nor a success |
| A constraint answer from a gRPC or ZMQ worker: the refusal of a constraint its engine cannot enforce, answered `400` with `unsupported_constraint`, or the report that the engine could not continue the request under its constraint, answered `422` with `constraint_failed` | Nothing: neither a failure nor a success |
| A gRPC or ZMQ worker's report that an input's media could not be fetched (answered `400` for a bad reference, `502` when the media's host may answer later), or an answer too large for the gateway to read (answered `502`, never retried) | Nothing: neither a failure nor a success |

- **Why 429 is excluded.** A busy engine answers 429 to say "not now". Counting that as a failure would open the breakers of the busiest workers during a load spike and push their traffic onto the rest. The gateway still retries a 429 when retries are enabled, but the response records no breaker sample in either direction, so it cannot close a half-open breaker either.
- **gRPC workers.** gRPC status codes are mapped to HTTP statuses first: `RESOURCE_EXHAUSTED` becomes 429 (pushback, unless it names a message-size refusal; see the next bullet), `UNAVAILABLE` becomes 503 and `DEADLINE_EXCEEDED` becomes 504 (failures), and `INVALID_ARGUMENT` becomes 400 (a success for the breaker, unless it is a constraint refusal; see the constraint-answers bullet below).
- **Message-size refusals are not pushback.** A `RESOURCE_EXHAUSTED` that names a message-size limit — the gRPC framing's own 4 GiB cap, or the worker's server refusing a request larger than the messages it receives (`grpc.max_receive_message_length`) — is a refusal of the request's own size. It is answered as a 400 with `media_too_large`, [never retried](retries.md#never-retried), and, unlike a plain 400, records no breaker sample in either direction.
- **Constraint answers say nothing about the worker.** A gRPC or ZMQ worker's refusal of a [constraint](../architecture/grpc-pipeline.md#constrained-decoding-xgrammar) its engine cannot enforce — a grammar backend that does not support the request's grammar, or a grammar the engine fails to compile, sometimes only after taking the call — is answered as a 400 with `unsupported_constraint`; the worker's report that the engine admitted the request but could not continue it under its constraint is answered as a 422 with `constraint_failed`. Neither is retried, since every worker of the same kind is presumed to answer the request alike. Unlike a plain 400 or 422, neither records a breaker sample in either direction, so such an answer cannot close a half-open circuit. This holds wherever the answer arrives: at dispatch, mid-stream, or on either side of a disaggregated (PD) pair.
- **Media faults and oversized answers say nothing about the worker either.** A gRPC or ZMQ worker's report that an input's media could not be fetched is the request's own trouble, answered as a 400 for a bad reference or a 502 when the media's host may answer later. An answer too large for the gateway to read is answered as a 502 and never retried, since another worker's answer would be as large. Neither records a breaker sample in either direction, unlike the plain 502 of a transport failure.
- **Gateway sheds never count.** Responses the gateway produces without a worker answering, such as [admission sheds](rate-limiting.md#what-the-client-sees), [overload protection](overload-protection.md) sheds (`worker_overload_protection_shed`), and `no_available_workers`, record nothing on any breaker.
- **503 is still a failure by default**, because a 503 cannot be told apart from an outage. If a backend uses 503 for backpressure, add it to that worker's capacity codes.

### Per-Worker Overrides

The `resilience` block of a worker spec (for example, in a `POST /workers` request body; see the [Admin API](../../reference/api/admin.md)) overrides the breaker settings for that worker:

```json
{
  "url": "http://gpu1:8000",
  "resilience": {
    "capacity_status_codes": [429, 503],
    "cb_failure_threshold": 5,
    "cb_timeout_secs": 30
  }
}
```

| Field | Default | Description |
|-------|---------|-------------|
| `capacity_status_codes` | `[429]` | Statuses treated as capacity pushback, which record no breaker sample |
| `retryable_status_codes` | `[408, 429, 500, 502, 503, 504]` | Statuses that count as breaker failures (codes also listed in `capacity_status_codes` are skipped). Despite the name, it does not change which responses the gateway retries |
| `cb_failure_threshold` | `--cb-failure-threshold` | Consecutive failed requests that open the circuit |
| `cb_success_threshold` | `--cb-success-threshold` | Consecutive half-open successes that close the circuit |
| `cb_timeout_secs` | `--cb-timeout-duration-secs` | Seconds the circuit stays open before it moves to half-open |
| `cb_window_secs` | `--cb-window-duration-secs` | Seconds after the previous failure past which a closed circuit's next failure starts the count anew |
| `disable_circuit_breaker` | `false` | `true` raises this worker's failure threshold to its maximum, as `--disable-circuit-breaker` does for every worker, and wins over `cb_failure_threshold` |

A status list you set replaces the default instead of adding to it, so keep `429` in `capacity_status_codes` if you still want it treated as pushback.

---

## Configuration

```bash
smg launch \
  --worker-urls http://w1:8000 http://w2:8000 \
  --cb-failure-threshold 5 \
  --cb-success-threshold 2 \
  --cb-timeout-duration-secs 30
```

### Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--cb-failure-threshold` | `10` | Consecutive failed requests before the circuit opens |
| `--cb-success-threshold` | `3` | Consecutive successes in half-open state to close circuit |
| `--cb-timeout-duration-secs` | `60` | Seconds before open circuit transitions to half-open |
| `--cb-window-duration-secs` | `120` | While the circuit is closed, a failed request more than this many seconds after the previous failure starts the count anew at one; see *Closed → Open* |
| `--disable-circuit-breaker` | `false` | Breakers never open: the failure threshold is raised to its maximum. Outcomes are still counted in the metrics |

The thresholds must be at least `1`, and the durations must be greater than `0`.

`--cb-failure-threshold` counts failed requests, not attempts; see [State Transitions](#state-transitions).

### Configuration Examples

<div class="grid" markdown>

<div class="card" markdown>

#### :material-lightning-bolt: Fast Circuit Opening

Sensitive to failures—isolate workers quickly.

```bash
smg launch \
  --cb-failure-threshold 3 \
  --cb-timeout-duration-secs 30
```

**Use when**: Critical availability, latency-sensitive applications

</div>

<div class="card" markdown>

#### :material-shield: Tolerant Configuration

Allow occasional failures before tripping.

```bash
smg launch \
  --cb-failure-threshold 20 \
  --cb-success-threshold 5 \
  --cb-timeout-duration-secs 120
```

**Use when**: Flaky workers, network instability, batch processing

</div>

</div>

### Tuning Guidelines

| Scenario | Recommendation |
|----------|---------------|
| **Flaky workers** | Higher `failure_threshold`, shorter `timeout` |
| **Critical availability** | Lower `failure_threshold`, longer `timeout` |
| **Fast recovery workers** | Lower `timeout`, lower `success_threshold` |
| **Slow recovery workers** | Higher `timeout`, higher `success_threshold` |
| **Backends that answer 503 when busy** | Add `503` to the worker's `capacity_status_codes` |

---

## Example Scenarios

### Normal Operation

<div class="architecture-diagram" markdown>

![Circuit Breaker Normal Operation](../../assets/images/circuit-breaker-normal.svg)

</div>

### Worker Fails

<div class="architecture-diagram" markdown>

![Circuit Breaker Worker Failure](../../assets/images/circuit-breaker-failure.svg)

</div>

Once every worker for the model has an open circuit, requests get 503 `no_available_workers`. For external provider workers the code is `service_unavailable`.

### Recovery

<div class="architecture-diagram" markdown>

![Circuit Breaker Recovery](../../assets/images/circuit-breaker-recovery.svg)

</div>

---

## Monitoring

### Metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_worker_cb_state` | Gauge | `worker` | Current state: `0` closed, `1` open, `2` half-open. A removed worker's series is dropped from the scrape |
| `smg_worker_cb_transitions_total` | Counter | `worker`, `from`, `to` | State transitions; `from` and `to` are `closed`, `open`, or `half_open` |
| `smg_worker_cb_outcomes_total` | Counter | `worker`, `outcome` | Recorded outcomes, `success` or `failure`. Capacity pushback records nothing |
| `smg_worker_cb_consecutive_failures` | Gauge | `worker` | Current consecutive-failure count |
| `smg_worker_cb_consecutive_successes` | Gauge | `worker` | Current consecutive-success count |
| `smg_worker_cb_health_readmissions_total` | Counter | `worker` | Open circuits moved to half-open by a promotion back to `Ready` instead of by the open timeout. Published at zero for each worker |

The `worker` label is the worker URL.

### Useful PromQL Queries

<div class="grid" markdown>

<div class="card" markdown>

#### Current States

```promql
# Current circuit breaker states
smg_worker_cb_state

# Workers with open circuits
count(smg_worker_cb_state == 1)
```

</div>

<div class="card" markdown>

#### Transitions and Outcomes

```promql
# State transitions rate
rate(smg_worker_cb_transitions_total[5m])

# Failure share per worker
sum by (worker) (rate(smg_worker_cb_outcomes_total{outcome="failure"}[5m]))
  / sum by (worker) (rate(smg_worker_cb_outcomes_total[5m]))
```

</div>

</div>

### What to Watch

| Signal | Meaning | Action |
|--------|---------|--------|
| `smg_worker_cb_state == 1` for a worker | The worker is out of routing | Check the worker's logs and health |
| Every live worker at `1` | No worker can take traffic; requests get 503 `no_available_workers` | Treat it as an outage |
| Repeated `open` → `half_open` → `open` transitions | The worker fails as soon as traffic returns (flapping) | Investigate the worker before it rejoins |
| `smg_worker_cb_consecutive_failures` near the threshold | The worker is failing right now | Check it before the circuit opens |

### Alerting Example

```yaml
groups:
  - name: smg-circuit-breakers
    rules:
      - alert: CircuitBreakerOpen
        expr: smg_worker_cb_state == 1
        for: 1m
        labels:
          severity: warning
        annotations:
          summary: "Circuit breaker open for {{ $labels.worker }}"

      - alert: AllCircuitsOpen
        # Removed workers drop out of the scrape, so every series is a registered worker.
        expr: count(smg_worker_cb_state == 1) == count(smg_worker_cb_state)
        for: 30s
        labels:
          severity: critical
        annotations:
          summary: "All worker circuit breakers are open"
```

---

## Interaction with Other Features

### Retries

- For local workers, each retry attempt runs worker selection again, so a worker whose circuit is open is skipped.
- A request's retries on the same worker charge its breaker once; a cut of a streamed body is one more sample on top (on the HTTP relays, only after a successful head; on a closed breaker that cut is the stream's only sample, since the head records nothing). A non-streamed gRPC or ZMQ answer's cut falls under the once-per-request charge instead. See [State Transitions](#state-transitions) for the paths this covers.
- If every worker is unavailable, the attempt gets 503 `no_available_workers`.
- A half-open worker is selected like any other; its outcomes decide whether the circuit closes or reopens.
- A 429 from a worker is retried when retries are enabled, but leaves that worker's breaker untouched.

### Health Checks

Circuit breakers and health checks are independent gates: health checks probe workers in the background, while circuit breakers react to real request outcomes. A worker receives traffic only when both allow it, and when [overload protection](overload-protection.md), if enabled, has not vetoed it:

| Health Check | Circuit Breaker | Receives traffic? |
|--------------|-----------------|-------------------|
| Passing | Closed or half-open | Yes |
| Passing | Open | No — traffic returns at the open timeout, on a promotion back to `Ready`, or at a contact that clears the worker's `unreachable` liveness veto |
| Failing | Any | No |

The gates exclude a worker independently, but recovery is coupled in two ways: a promotion back to `Ready` puts the worker's open circuit on trial immediately, and a contact that clears the worker's `unreachable` [liveness veto](overload-protection.md#when-a-worker-dies-or-loses-its-link) closes its open circuit outright, with no trial. An open circuit on a `Ready` worker with no veto to clear waits out `--cb-timeout-duration-secs`. See [State Transitions](#state-transitions) for the trial rules.

---

## Disabling Circuit Breakers

In some cases, you may want to disable circuit breakers:

```bash
smg launch --worker-urls http://w1:8000 --disable-circuit-breaker
```

The breakers keep recording outcomes, so the metrics still move, but no circuit opens unless a worker sets its own `cb_failure_threshold` in its `resilience` block.

!!! warning "Not Recommended"
    Disabling circuit breakers removes an important safety mechanism. Only do this if you have another layer providing similar protection.

---

## What's Next?

<div class="grid" markdown>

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

### :material-traffic-light: Rate Limiting

Cap how many requests the gateway runs at once, with a bounded queue.

[Rate Limiting →](rate-limiting.md)

</div>

<div class="card" markdown>

### :material-shield-alert: Overload Protection

Take a saturated worker out of routing before it fails.

[Overload Protection →](overload-protection.md)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Complete list of circuit breaker metrics.

[Metrics Reference →](../../reference/metrics.md)

</div>

</div>

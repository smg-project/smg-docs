---
title: Admission
---

# Admission

Admission is the step of Grand Central that decides whether a request goes on now, waits, or is refused, before a worker is chosen. This page explains rate limits, load limits, queues and their orders, and preemption, each with a worked example.

This page describes a gateway that runs alone. [Run Modes](run-modes.md) says what changes under a controller. Read [Grand Central Overview](overview.md) and [Bindings](bindings.md) first. To try a rate limit and a queue on your own gateway, follow Steps 6 to 8 of [Grand Central](../../getting-started/grand-central.md) in Getting Started.

---

## What is an admission?

An **admission** is a named block of the policy spec that a binding points to. It holds rate limits, load limits with a queue, or both. An admission is on only where a binding names it with `admission: NAME`. An admission that no binding names does nothing.

A request under an admission goes through these steps in order:

1. The first binding that matches the request picks the admission.
2. The **rate limits** check the request. A request over an enforced rate limit is refused at once.
3. The **load limits** check the request, where the admission has them. A load limit is **crossed** when its use has reached its ceiling. While it is crossed, a request of a band that waits is held in the **queue**. [Load limits](#load-limits) shows when a load limit is crossed and when it clears.
4. The binding's profile chooses the worker.

So a request that a rate limit refused never waits in the queue.

| | A rate limit | A load limit |
|---|---|---|
| What it protects | What a caller, or the admission as a whole, sends in a minute. | What a group of workers takes now. |
| Whose number | Yours. No report moves it. | The workers' load against the capacity that you give. |
| A request over it | Is refused, with the time to try again. | Waits, if its priority band is one that waits. |
| What frees it | Time: the budget refills over each minute. | Work that ends, or a new load report. |

---

## Rate limits

A **rate limit** gives a group of requests a budget for each minute. This admission sets two:

```yaml
apiVersion: smg.policy/v1
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
admissions:
  shared:
    rate_limits:
      - by: tenant
        requests_per_minute: 600
        tokens_per_minute: 2000000
        mode: enforce
      - by: admission
        tokens_per_minute: 30000000
bindings:
  - match: { model: "*" }
    profile: default
    admission: shared
```

Each caller's budget is 600 requests and 2,000,000 tokens a minute. A request that finds no room in either budget is refused. All callers together have a budget of 30,000,000 tokens a minute. That second limit writes no `mode`, so it runs in the default mode, `count-only`: it refuses nothing, and counts the requests that it would refuse.

### How a budget is counted

Each budget is a bucket. It starts full, each request takes from it, and it refills evenly, the whole amount over one minute. `burst_s` sets how many seconds of the amount a full bucket holds. Its default is 60, a whole minute's amount.

Take `requests_per_minute: 600` with `burst_s: 10`:

- The bucket holds 10 seconds of the amount: 100 requests.
- It refills at 600 a minute: 10 requests a second.
- From a full bucket, 100 requests pass at once. After that, 10 pass each second.

Without `burst_s`, the bucket holds a whole minute's amount. So one minute can take the amount and a full bucket more: twice the amount.

These rules decide what a request costs:

- A request takes one from the request budget. It takes its prompt's tokens from a token budget, as the gateway counts them: an estimate over HTTP, the exact count over gRPC.
- When the request succeeds, the gateway corrects the token charge. It adds the answer's tokens, and uses the prompt's true count, where the answer states them.
- Each request is charged once, the first time a worker is sought for it. The gateway's own retry is not charged again.
- A request that an enforced limit refuses is not charged.
- A request with no tenant passes a `by: tenant` limit without being counted.

### By tenant, or by admission

`by: tenant` keeps one budget for each caller. `by: admission` keeps one budget for all requests of the bindings that name the admission. A limit `by: tenant` counts 65,536 callers at most. A new caller past that number passes uncounted until another caller's budget has refilled.

A **tenant** is one caller, as the gateway knows it. Its key is `auth:<id>`, `header:<value>`, `ip:<address>` or `anonymous`. [Bindings](bindings.md#by-caller-and-priority) explains the four forms.

A caller that shows no key, and no tenant header that the gateway trusts, is known by its address. So callers behind one proxy share one budget under `by: tenant`.

To give one caller a budget of its own, put a binding with `match.tenant` ahead of the wide binding, and point it at another admission. That caller's requests then meet only that admission's limits.

### A budget for one kind of token

A limit can also keep a budget for one kind of token, beside its total:

| Field | The kind of token |
|-------|-------------------|
| `uncached_tokens_per_minute` | The part of a prompt that the worker computes. |
| `cached_tokens_per_minute` | The part of a prompt that the worker takes from its cache. |
| `output_tokens_per_minute` | The tokens of the answer. |

The gateway estimates how much of a prompt a worker already holds, and charges that part to the cached budget. It takes that estimate only where the request's profile reads which workers hold a prompt, as `prefix-affinity` does. A prefill-decode request gets no estimate either. Without an estimate, the whole prompt is charged to the uncached budget.

### What the client receives

A request refused by a rate limit gets this answer:

```text
HTTP/1.1 429 Too Many Requests
content-type: application/json
x-smg-error-code: policy_rate_limit_exceeded
retry-after: 1
[...]

{"error":{"type":"rate_limit_error","code":"policy_rate_limit_exceeded","message":"A rate limit of the policy spec in force refused this request: no room in its requests","param":null}}
```

The message ends with the amount that had no room: `requests`, `tokens`, `output_tokens`, `uncached_tokens` or `cached_tokens`. `Retry-After` is the wait until every refusing limit has room, rounded up to a whole second. A request that asks for more than a limit's whole amount for one minute gets no `Retry-After`, because no retry helps it. The gateway does not retry this 429.

The gateway's own tenant rate limiter, `--tenant-rate-limit-enabled`, is a separate mechanism. It answers `429` with the code `tenant_rate_limit_exceeded`, so a client can tell the two apart. A request meets the gateway's limiter first, then the spec's limits. See [Tenant Rate Limiting](../reliability/tenant-rate-limiting.md).

---

## Load limits

A **load limit** compares how busy a pool of workers is with the capacity that you give it. A **pool** is the workers that serve one model. Under a prefill-decode plan, a pool is one side of those workers, such as the prefill workers.

```yaml
apiVersion: smg.policy/v1
view:
  max_report_age_ms: 15000
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
admissions:
  batch:
    load_limits:
      - used: { load.queued: 1, sent.requests: 1 }
        capacity_per_worker: 4
    scheduler:
      mode: enforce
      retry_after_s: { min: 10, max: 30 }
      queues:
        - priority: { max: -1 }
          size: 500
          timeout_ms: 60000
bindings:
  - match: { model: "*" }
    profile: default
    admission: batch
```

Take two workers under this spec:

1. The **ceiling** is the capacity of each worker, added up: 4 + 4 = 8.
2. The **use** adds two values for each worker. `load.queued` is the requests queued in its last load report. `sent.requests` is the requests sent to it since that report that have not ended.
3. The last load reports show 3 and 4 queued requests, so the use is 7.
4. A `bulk` request arrives. With it the use is 8, which fits, so it is sent at once. The load limit is now **crossed**.
5. The next `bulk` request waits, because the load limit is crossed.
6. By default, a crossed load limit clears when its use falls to 9 tenths of the ceiling: 7.2 here. The use counts whole requests, so it clears at 7, and the waiting request is sent.

In this example, only `bulk` requests can wait, because the one queue takes only the bands below 0. A request with no priority header is in band 0, so this admission sends it at once, whatever the load limit shows. A queue that takes band 0 would hold such requests, as the next example shows.

A **load report** is a set of figures that a worker gives about itself, such as its queued requests. The gateway asks each worker for one every 10 seconds by default. Set that with `--load-monitor-interval` in seconds, or `--load-monitor-interval-ms` in milliseconds. [Overload Protection](../reliability/overload-protection.md) lists where each kind of worker's report comes from.

### A load limit's fields

| Field | What it sets | Default |
|-------|--------------|---------|
| `used` | The values to add up for each worker, each with a coefficient. | Required |
| `capacity_per_worker` | One worker's capacity, in the units of `used`. | Required |
| `headroom` | The share of the capacity kept free, from 0 to under 1. The ceiling is `(1 - headroom) × capacity_per_worker`, added up over the workers. | `0` |
| `reopen` | The share of the ceiling at which a crossed load limit clears, above 0 and at most 1. | `0.9` |
| `pool` | The side of the plan whose workers the load limit reads: `single`, `prefill`, `decode` or `encode`. | `single` |

An admission holds up to four load limits. A request must fit every one of them.

### Rules that matter

- **At least one load limit reads a `sent.` value.** That makes a request count from the moment it is sent, before the next load report.
- **A `load.` value needs `view.max_report_age_ms`**, the oldest load report that still counts, in milliseconds. Set it above the time between two reports.
- **A load limit that counts no worker has no room.** This happens when every load report is older than `max_report_age_ms`, or when no worker sends one. Under `enforce`, every request of a band that waits is then held until it times out. Where no worker is registered at all, no request is held: each gets `503` `no_available_workers` at once.
- **A load limit counts a pool, not one worker.** To keep each worker under its own size, add the `has-room` filter with a rule to the profile. [Routing Profiles](profiles.md#filters) lists it.
- **A worker that is unhealthy, draining, behind an open circuit breaker, or doubted by the liveness check is not counted.** An overloaded worker still counts.

---

## Queues and priority bands

The admission's `scheduler` block holds its **queue**: where requests wait while a load limit is crossed. A scheduler lists one to four queues, and each queue takes a range of priority bands.

A **priority band** is a number for how urgent a request is. A client chooses its class with the `x-smg-priority` header, and the gateway caps that class at the caller's highest allowed class:

| Class | Band |
|-------|------|
| `system` | 200 |
| `interactive` | 100 |
| `default` | 0 |
| `bulk` | -100 |

A request with no header, or with a value that is not a class, is `default`. Each caller's highest class is `default` unless you raise it with `--priority-scheduler-default-max-class`, or for one caller in the file that `--priority-scheduler-config` names. The gateway reads both with its priority scheduler on or off. See [Priority Scheduler](../../reference/priority-scheduler.md#tenant-clamp).

This scheduler gives `interactive` and `bulk` a queue each, and a third queue takes the bands between them:

```yaml
apiVersion: smg.policy/v1
view:
  max_report_age_ms: 15000
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
admissions:
  batch:
    load_limits:
      - used: { load.queued: 1, sent.requests: 1 }
        capacity_per_worker: 4
    scheduler:
      mode: enforce
      retry_after_s: { min: 10, max: 30 }
      queues:
        - priority: { min: 100, max: 100 }
          size: 100
          timeout_ms: 10000
        - priority: { min: -99, max: 99 }
          size: 300
          timeout_ms: 60000
        - priority: { max: -100 }
          size: 100
          timeout_ms: 600000
bindings:
  - match: { model: "*" }
    profile: default
    admission: batch
```

- An `interactive` request waits 10 seconds at most, and 100 of them wait at most, where its caller is allowed that class.
- A request with no header is in band 0, so it waits in the middle queue: 60 seconds at most.
- A `bulk` request waits 10 minutes at most.
- A `system` request, where its caller is allowed that class, is in band 200 and in no queue. This admission never holds it.

With the default cap, a header of `interactive` or `system` counts as `default`. The request is then in band 0 and waits in the middle queue.

The rules of queues:

- No band is in two queues, and the queues leave no band out between them.
- A queue that writes no `priority` takes every band, so it is the scheduler's only queue.
- A request whose band no queue takes is never held.
- A queue's `size` is the most requests that wait in it at one time. The scheduler's own `size` bounds all queues together, and its default is the sum of the queues' sizes.
- Held requests leave in order: the higher band first, then the earlier arrival.
- A request that waits past its queue's `timeout_ms` is refused. So is a new request when its queue or the whole scheduler is full.

### Ageing and reserves

Two more queue fields change that order:

| Field | What it does | Default |
|-------|--------------|---------|
| `starvation_threshold_ms` | Once a queue's first request has waited this long, it goes ahead of every higher band where it fits. | Unset: no ageing |
| `reserved_share` | A share of every load limit's ceiling that the bands below the queue leave free. A request that has aged past its threshold ignores it. | `0` |

Take a ceiling of 10 and an upper queue with `reserved_share: 0.2`. Requests of the lower queue wait once the use reaches 8, while the upper queue's requests are still sent up to 10.

### Queue orders

A queue's `order` field says which waiting request of a band leaves next. Every order except `fifo` also needs the queue's `starvation_threshold_ms`.

| `order` | Which waiting request leaves next |
|---------|-----------------------------------|
| `fifo` (the default) | The earliest. |
| `first-fit` | The earliest. If it does not fit, the earliest of the band's first 32 that fits. |
| `best-fit` | Of the band's first 32 waiting requests, the one that fits and leaves the least room free in the fullest load limit. |
| `smallest-first` | The smallest request that fits, among the band's 32 smallest. A request's size is its prompt's tokens, or its tokens still to prefill where a load limit reads those. |
| `tenant-fair` | The callers of the band take turns. The next caller's earliest request that fits leaves. |

Under every order, no request passes one that has waited the queue's `starvation_threshold_ms`. And no request of a lower band passes one of a higher band this way.

---

## Preemption

A queue with `can_preempt: true` lets its requests put out a request of a lower band that is already sent. Take two queues: an upper queue for bands 0 to 100, and a lower queue for every band below 0. The load limit is crossed, and a `bulk` request was sent a moment ago. An `interactive` request arrives and would wait:

1. The `interactive` request puts the `bulk` request out, before the first data of the `bulk` answer.
2. The `bulk` request's client gets `503` with the code `policy_preempted`, the header `X-SMG-Preempted: true` and `Retry-After: 1`.
3. The freed room goes to the first waiting request. That is not always the request that put the other out.

The rules of preemption:

- `can_preempt: true` is allowed only on a queue that has another queue's bands below it.
- It acts only under `mode: enforce`.
- One arriving request puts out one request, and only when it is the next of its queue to leave.
- The gateway looks at up to 32 sent requests that can still be put out, from the lowest band up and the most recent first. Of those, it puts out the most recent request of the lowest band.
- A request that took its turn after ageing past the threshold is never put out.
- If the answer's `200` header has already gone out, the stream ends with no data instead, and no header marks it.

Some requests are never put out:

- A request that the gateway has already placed once. This covers each model call of a tool loop after the first, and a request that the gateway sends again to another worker. In a **tool loop**, the model asks for a tool, and the gateway calls the model again with the tool's result.
- A realtime call.
- A `/v1/responses` request with `background: true`.
- A streamed `/v1/responses` request that runs tools.

---

## Counting before enforcing

A scheduler with no `mode` runs in `count-only`, the default. It checks each request, counts what it would hold, and holds nothing. A rate limit with no `mode` works the same way. Try every limit in `count-only` first:

1. Write the admission, and name it on a binding. Leave `mode` out.
2. Watch the counts. Under a load limit, `smg_policy_admission_requests_total` counts `would-hold`. Under a rate limit, `smg_policy_admission_rate_limit_requests_total` counts `would-refuse`.
3. Change the capacity or the budget until those counts match the requests that you mean to hold or refuse.
4. Then write `mode: enforce`.

A gateway that runs alone checks its spec file once a second. An edit takes effect about two seconds after you save it, with no restart.

---

## What the client receives

| Event | Status and code | Headers |
|-------|-----------------|---------|
| A rate limit refused the request. | `429` `policy_rate_limit_exceeded` | `Retry-After`, unless no retry helps |
| The queue or the whole scheduler is full. | `429` `policy_hold_full` | `Retry-After`, drawn from `retry_after_s` |
| The request waited past its queue's `timeout_ms`. | `429` `policy_hold_timeout` | `Retry-After`, drawn from `retry_after_s` |
| A request of a queue with `can_preempt` put this sent request out, before its answer began. | `503` `policy_preempted` | `X-SMG-Preempted: true`, `Retry-After: 1` |
| The same, after the answer's `200` header went out. | No new status: the stream ends with no data | None |
| The gateway shuts down while the request waits. | `503` `server_shutting_down` | `Retry-After` |

Each answer carries its code in the `X-SMG-Error-Code` header too. A held request has had no byte sent, so the gateway can still answer with any status. A client that leaves gives up its place. The gateway does not retry these answers on another worker.

---

## Admission and the gateway's own limits

| The gateway's mechanism | With an admission in `enforce` |
|-------------------------|--------------------------------|
| The priority scheduler, `--priority-scheduler-enabled` | The gateway refuses the two together, at start-up and in an edit. |
| The request queue, `--queue-size` and `--queue-timeout-secs` | It stays, ahead of the admission. Time spent held does not count toward its timeout. |
| The tenant rate limiter, `--tenant-rate-limit-enabled` | It stays, ahead of the admission. A request is charged there first. |
| The bound on requests in flight, `--max-concurrent-requests` | A held request takes one of its places. The gateway refuses a spec whose schedulers' sizes add up to that bound or more. That bound is on by default: 1,024 requests for each core that the gateway can use, and 4,096 at the least. A value of 0 switches it off. |

---

## Where to go next

- [Run Modes](run-modes.md): rate limits and queues under a controller
- [Grand Central Policy Spec Reference](../../reference/grand-central-policy-spec.md#admissions): every field of an admission
- [Grand Central Gateway Reference](../../reference/grand-central.md#metrics): the admission metrics

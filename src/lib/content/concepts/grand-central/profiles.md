---
title: Routing Profiles
---

# Routing Profiles

A profile is the part of a policy spec that chooses one worker for a request. This page explains its three stages, the built-in filters, scorers and pickers, and what happens when the filters leave no worker. Read [Grand Central Overview](overview.md) first. Each stage's settings are in the [Grand Central Policy Spec Reference](../../reference/grand-central-policy-spec.md#profiles).

---

## What is a profile?

A **profile** is one way to choose a worker. It runs three stages in order over the workers that serve the request's model:

1. **Filter.** Each filter removes the workers that should not take the request.
2. **Score.** Each scorer rates the workers that are left, from 0 to 1.
3. **Pick.** One picker chooses a worker from the ratings.

A **stage** is one filter, one scorer or one picker. Here is a profile named `default` with all three:

```yaml
apiVersion: smg.policy/v1
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    score:
      - least-load: { weight: 3 }
      - least-requests
    pick: best
```

Take three workers, A, B and C. Worker C is over its overload threshold, so `not-overloaded` removes it. A and B are left, and the two scorers rate them:

| Worker | `least-load` (weight 3) | `least-requests` (weight 1) | Combined score |
|--------|-------------------------|-----------------------------|----------------|
| A | 0.8 | 0.4 | (3 × 0.8 + 1 × 0.4) / 4 = 0.7 |
| B | 0.6 | 1.0 | (3 × 0.6 + 1 × 1.0) / 4 = 0.7 |

The combined score is the weighted average of the scorers. A scorer with no `weight` counts 1, so `least-load` counts for three quarters here. Both workers score 0.7, and `best` breaks a tie at random. With no tie, `best` takes the highest score.

A pick names the chosen worker and up to three alternates, best first. The gateway sends the request to an alternate when the chosen worker cannot take it.

A profile needs a picker. Its `filter` and `score` lists are optional, and each is empty by default. A profile with no scorer rates nothing, so its picker chooses by its own rule, such as taking the workers in turn.

---

## Filters

A **hard** filter can remove every worker. A **soft** filter is skipped when it would remove the last workers.

| Filter | Kind | It keeps |
|--------|------|----------|
| `healthy` | Hard | Workers that are ready, not draining, not behind an open circuit breaker, and not judged unreachable or stalled. |
| `not-overloaded` | Hard | Workers under their overload thresholds. |
| `has-capacity` | Hard | Prefill workers under the gateway's limit of prefill requests in flight (`--prefill-max-inflight-requests-per-worker`). With no limit set, every worker. |
| `has-room` | Soft | Decode workers that can run one more request now. With a rule from the spec, the workers whose load fits the rule's capacity. |
| `not-tried` | Soft | Workers that no earlier attempt of this request tried. While the gateway places one request, it also skips a worker that it could not send that request to a moment before. |

Some gateways split each request between two workers, a **prefill-decode pair**. The **prefill** worker reads the prompt, and the **decode** worker writes the answer. `has-capacity` and `has-room` are for those two kinds of worker.

A worker's **KV cache** is the memory where it keeps the work done on the prompts it serves.

A worker is **overloaded** when its queue reaches 8 requests or its KV cache is 0.8 full. Those are the defaults. The gateway's `--worker-overload-waiting-requests` and `--worker-overload-token-usage` flags change them. A worker's registration can set its own.

A **circuit breaker** is a switch that repeated failures open on a worker. `healthy` keeps that worker out while its breaker is open. See [Circuit Breakers](../reliability/circuit-breakers.md).

A worker is **draining** when it is being removed: it gets no new requests. A worker is **unreachable** when its connection failed and nothing came from it for 2 seconds, the default of `--worker-stall-secs`. It is **stalled** when it has requests waiting but sends no token within a time bound, 3 seconds by default (`--worker-wedge-secs`).

[Overload Protection](../reliability/overload-protection.md#when-a-worker-dies-or-loses-its-link) gives the exact rules for both.

---

## Scorers

Each scorer rates workers from 0 to 1. Every scorer takes a `weight`: a number above 0, and 1 by default.

| Scorer | It favors |
|--------|-----------|
| `least-load` | The shortest estimated wait. |
| `least-requests` | The fewest requests in flight. |
| `fewest-sessions` | The fewest sessions with a request in flight. A **session** is the requests that share one routing key, such as one user's chat. |
| `session-affinity` | The worker that the request's session is pinned to: the worker recorded as serving that session. Today it scores every worker 0. See the note under this table. |
| `prefix-affinity` | The workers whose cache holds the longest start of the prompt, unless those workers are much busier than the rest. See [Cache scorers](#cache-scorers). |
| `kv-pressure` | No worker. It sets two limits on KV cache use, past which `prefix-affinity` and `warmup-slice` stop favoring any worker. See [Cache scorers](#cache-scorers). |
| `warmup-slice` | New workers and workers with a small cache, for a share of the cache misses. See [Cache scorers](#cache-scorers). |
| `bucket` | At prefill, the worker whose range of prompt sizes holds the prompt. The scorer sets each range itself, from the sizes of recent prompts. Each range carries a similar share of the traffic. |
| `consistent-hash` | The worker that owns the request's routing key, then the next owners in a fixed order. A **hash ring** sets that order for each key, so a key keeps its worker while the worker list stays the same. |
| `resident-work` | The least work held: the context tokens of a worker's running requests, plus the number of tokens that you set for each of its requests. |
| `least-cost` | The workers with the lowest cost. A worker's cost is a weighted sum of the values that you name. With a `margin`, every worker within that margin of the lowest cost ties for the top. The margin is 0 by default. |

`session-affinity` reads a mark on the worker that a session is pinned to. Nothing in an SMG gateway or in the stock controller writes that mark. So today the scorer gives every worker 0. To keep a session's requests on one worker, give its binding a [`sessions` rule](../../reference/grand-central-policy-spec.md#bindings-sessions).

### Cache scorers

A request whose prompt starts the same way as an earlier one runs faster on a worker whose KV cache still holds that start. Three scorers use this. Their settings are in the [policy spec reference](../../reference/grand-central-policy-spec.md#scorer-settings).

**`prefix-affinity` and its spill limits.** The scorer favors the workers that hold the longest start of the prompt. It stops favoring such a worker when that worker is much busier than the rest. Load then decides where the request goes.

Take workers with 16 requests in flight on average. A holder is passed over only when its requests in flight are above two limits:

- The first limit is 1.5 times the average: 24 here.
- The second limit is the average plus a margin. The margin is twice the square root of the average, rounded up. It is at least 4, and at most 64 by default. Here that is 16 plus 8, also 24.

**`kv-pressure`.** The scorer sets two limits on the share of KV cache that running requests use. They are the gap between the fullest worker and the emptiest, and the use of the fullest worker. Past either limit, `prefix-affinity` and `warmup-slice` stop favoring any worker.

Both limits are off by default.

**`warmup-slice`.** A new worker holds nothing in its cache, so `prefix-affinity` never favors it. `warmup-slice` sends it a share of the cache misses, so that its cache fills. By default the share is one in four.

A request is a **miss** when no worker holds more than 0.3 of its prompt, by default. The scorer warms nobody for a request of text, or while the model has no cache events yet.

A worker counts as new for its first 60 seconds, or until its cache has grown by 1,024 blocks, whichever comes first. A **block** is the fixed run of tokens in which an engine reports its cache.

A worker with a small cache gets the same share. Its cache is small when it holds less than half of the median worker's cache, once that median is 1,024 blocks or more. Such a worker can also get at most one in 8 of the requests that other workers hold.

---

## Pickers

| Picker | How it picks |
|--------|--------------|
| `best` | The highest combined score. A tie is broken at random. |
| `round-robin` | The next worker in turn. |
| `random` | A random worker. |
| `power-of-two` | The better scored of two random workers. It needs a scorer. |
| `count-first` | The fewest requests in flight, then the highest score. |
| `power-of-two-count-first` | Of two random workers, the one with fewer requests in flight. It needs a scorer. |
| `passthrough` | The first worker in the gateway's order. |
| `manual` | The worker that the binding's sessions rule assigns or pins. Its profile has no scorer. |
| `best-with-temperature` | A random worker, weighted by score. A lower `temperature` favors the best worker more. It needs a `temperature`. |

---

## What if the filters remove every worker?

A request is not refused at once when its filters remove every worker. Take two workers that are both over their overload thresholds:

1. The filters run and remove both workers.
2. **The overload retry.** The filters run again, and this time `not-overloaded` removes nobody. Both workers are back, and the profile picks one.
3. **The last-resort retry.** If that still leaves no worker, the filters run once more. This time they also let in workers judged unreachable or stalled. Among those, the worker with the fewest requests in flight is preferred.

Some workers stay out even then. A worker that is draining, not ready, or behind an open circuit breaker is never used.

A prefill-decode pair runs both retries on each of its two sides. An **encode worker** turns an image or other media into input for the model. Encode workers get the overload retry alone.

A binding can turn the overload retry off with `overload.shed_when_all_vetoed: true`. Overloaded workers then stay out, even in the last-resort retry. A request whose usable workers are all overloaded is refused.

The client gets a `503` with the code `worker_overload_protection_shed` and a `Retry-After` header. See [Overload Protection](../reliability/overload-protection.md).

---

## The ten presets behind `--policy`

Each `--policy` value has a spec behind it, called a **preset**. With `--grand-central on` and no spec file, the gateway runs the preset of your `--policy` value. Each preset has one profile with the filters `healthy`, `not-overloaded` and `not-tried`, and these stages:

| `--policy` value | Scorers | Picker |
|------------------|---------|--------|
| `random` | None | `random` |
| `round_robin` | None | `round-robin` |
| `passthrough` | None | `passthrough` |
| `power_of_two` | `least-load` | `power-of-two` |
| `least_load` | `least-load` | `best` |
| `consistent_hashing` | `consistent-hash` | `best` |
| `prefix_hash` | `consistent-hash`, `least-requests` | `best` |
| `manual` | None | `manual` |
| `cache_aware` | `warmup-slice`, `prefix-affinity`, `kv-pressure`, `least-load` | `best` |
| `bucket` | `bucket` | `best` |

On a prefill-decode gateway, Grand Central builds the profiles `prefill` and `decode`, from `--prefill-policy` and `--decode-policy`. One binding with the `pd-pair` plan uses both. Over HTTP it builds a third profile too, the preset of `--policy`, with a `single` binding for the requests that go to one worker. The prefill profile gains the filter `has-capacity`, and the decode profile gains `has-room`, each after `not-overloaded`.

The overload switch, `--worker-overload-protection` or `--disable-worker-overload-protection`, and the shed flag, `--worker-overload-shed`, set the `overload` block of every binding.

Your routing flags set the stages' settings. For example, `--overlap-decay` sets the `decay` setting of `prefix-affinity`. To see the full spec of your flags, run the `smg` binary with `--print-policy-spec`. The output is a valid spec file to start your own from.

---

## Where to go next

- [Bindings](bindings.md): send different requests to different profiles
- [Admission](admission.md): rate limits, load limits and queues
- [Grand Central Policy Spec Reference](../../reference/grand-central-policy-spec.md#profiles): every stage's settings, defaults and ranges

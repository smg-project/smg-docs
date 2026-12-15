---
title: Load Balancing
---

# Load Balancing

SMG ships ten load balancing policies that decide which worker serves each request. Set one with `--policy` (default `cache_aware`); the right choice depends on your workload characteristics.

The policies place requests directly. With [`--grand-central on`](#grand-central), the Grand Central policy engine places every request instead, under a policy document built by default from these same routing flags.

Whatever the policy, only available workers are candidates: healthy, not blocked by an open [circuit breaker](../reliability/circuit-breakers.md), and not excluded by [overload protection](../reliability/overload-protection.md).

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-cached: Cache-Aware

**Production default.** Sends each request to a worker that already holds its prefix; when no worker does, or the holder is far busier than the rest, it picks the lowest expected wait among the workers that are not themselves far busier than the rest.

</div>

<div class="card" markdown>

### :material-timer-sand: Least Load

Routes to the worker with the lowest expected wait: queued token work over throughput, plus a KV-cache pressure penalty. Intended for gRPC workers.

</div>

<div class="card" markdown>

### :material-scale-balance: Power of Two

Samples two workers and routes to the one with the lower expected wait; a flag can switch the comparison to in-flight request counts or resident context tokens. Near-least-load placement for two load reads per request.

</div>

<div class="card" markdown>

### :material-link-variant: Consistent Hashing

Header-based routing with minimal redistribution on scaling. Ideal for session affinity.

</div>

<div class="card" markdown>

### :material-tray-full: Bucket

Request-length buckets with adaptive boundaries, for the prefill leg of PD disaggregation.

</div>

<div class="card" markdown>

### :material-arrow-right-bold: Passthrough

Forwards every request to the single available worker without reading load or cache state. For one-worker gateways.

</div>

</div>

---

## Policy Comparison

| Policy | Load Aware | Cache Affinity | Session Affinity | Complexity | Best For |
|--------|:----------:|:--------------:|:----------------:|:----------:|----------|
| `cache_aware` | :material-check: | :material-check: | :material-close: | O(prefix) | **Production LLM** |
| `least_load` | :material-check: | :material-close: | :material-close: | O(n) | Load-aware routing on gRPC workers |
| `power_of_two` | :material-check: | :material-close: | :material-close: | O(1) | Load balancing on large fleets |
| `bucket` | :material-check: | :material-close: | :material-close: | O(n) | PD prefill leg |
| `consistent_hashing` | :material-close: | :material-close: | :material-check: | O(log n) | Session affinity |
| `prefix_hash` | :material-check: | Partial | :material-close: | O(log n) | Lightweight caching |
| `manual` | :material-close: | :material-close: | :material-check: | O(1) | Stateful chat |
| `round_robin` | :material-close: | :material-close: | :material-close: | O(n) | Even distribution |
| `random` | :material-close: | :material-close: | :material-close: | O(1) | Testing |
| `passthrough` | :material-close: | :material-close: | :material-close: | O(1) | Single worker |

Complexity is the selection cost per request over `n` available workers; `power_of_two` becomes O(n) with the [`least_requests` or `resident_tokens` comparison metric](#comparison-metric), which scores every available worker. [Sticky sessions](sticky-sessions.md) (`--routing-key-override`) add session affinity on top of any policy.

---

## Load Signals

Load-aware policies read one or both of two signals:

- **In-flight requests.** The gateway counts the requests it has sent to each worker that have not finished yet; a streamed response counts until its body ends. The count is kept for every request under every policy, on the HTTP, gRPC and PD paths alike, and is exported as `smg_worker_requests_active`. Each gateway replica counts only its own traffic. `prefix_hash` and the `cache_aware` spill gate compare these counts, `least_load` and `power_of_two` fall back to them for workers without a load report, and [`--power-of-two-load-metric`](#comparison-metric) can make them `power_of_two`'s primary comparison.
- **Load reports.** The gateway polls each worker's load every `--load-monitor-interval` seconds (default `10`). HTTP workers are asked for `/v1/loads` whatever the engine, falling back to the engine's Prometheus `/metrics` (SGLang, vLLM) when that route does not answer; gRPC and ZMQ workers report over their engine connection (`GetLoads`). A gRPC worker also streams its load records over its `SubscribeKvEvents` stream — riding the KV events under `cache_aware`, in loads-only mode under every other policy — and is not polled in a round where every streaming rank's record arrived within the interval; the poll stands in when the stream goes quiet. A report carries the worker's waiting requests and KV-cache usage, plus queued tokens, generation throughput and resident context tokens where the engine exposes them. `least_load`, `power_of_two` and `cache_aware` read these reports. See [Load Monitoring](../../reference/configuration.md#load-monitoring-configuration) for the polling options.

In `least_load`, `power_of_two` and `cache_aware`, expected-wait scores within a millionth of a second of the lowest count as one tie and are broken uniformly at random, so equally idle workers share traffic instead of a hair's width of score handing every tie to the first worker.

---

## Cache-Aware

The **recommended policy** for production LLM inference, and the default. It keeps a per-model prefix tree of the requests it has routed to each worker (for gRPC workers that publish KV-cache events, the engines' reported cache contents instead) and sends each request to a worker that already holds its prefix. When no worker holds enough of it (`--cache-threshold` in tree mode), or every holder is far busier than the fleet mean (over `--balance-rel-threshold` times the mean, and above it by an absolute margin sized to the pool's load and capped by `--balance-abs-threshold`), it picks by the same expected-wait score as [`least_load`](#least-load), among the workers under those same margins.

```bash
smg --policy cache_aware --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Reuses KV cache across requests that share a prefix
- Falls back to the lowest expected wait on a cache miss, skipping workers over its spill margins
- Spills requests off a holder that is far busier than the fleet

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- Memory for one prefix tree per model (bounded by `--max-tree-size`)
- O(prefix) matching per request
- Needs the request's text or token IDs to route

</div>

</div>

**Use when:** Production workloads with repeated prefixes—multi-turn conversations, RAG applications, batch processing with templates.

[**Learn more about Cache-Aware Routing →**](cache-aware.md)

---

## Bucket

Routes prefill requests by size in PD disaggregation. Each prefill worker owns a range of request lengths, counted in characters of prompt text or in tokens when the request carries token IDs; the last worker's range is open-ended. Every `--bucket-adjust-interval-secs` seconds (default `5`) the policy re-checks the ranges. On the first check that sees traffic, and afterwards whenever the load per worker has changed by more than a factor of two since the last adjustment, it recomputes them from recent request sizes so each range carries a similar share of the traffic.

After an adjustment, every bounded range ends at a size some request in the last window of traffic had: the policy walks the window's distinct request sizes in ascending order, and each worker takes whole sizes until it reaches its share of the load. A size is never split between two workers, so traffic with few distinct sizes keeps the shares coarse.

A worker can be left without a range until the next adjustment, but only when the window saw fewer distinct sizes than workers. Each worker stops short of its share rather than leave the workers after it without a size, so even with one fewer distinct size than there are workers, every worker still owns a range. The partition stays contiguous from zero with the last range open-ended, so every request length has an owner, and the balance check below evens out the load in the meantime.

```bash
smg launch \
  --pd-disaggregation \
  --prefill http://prefill1:8000 9001 \
  --prefill http://prefill2:8000 9002 \
  --decode http://decode1:8000 \
  --decode http://decode2:8000 \
  --prefill-policy bucket \
  --decode-policy power_of_two
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Request-length awareness
- Adaptive boundary adjustment
- Falls back to the least-busy worker when imbalanced

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- PD prefill leg only
- No cache locality
- Balances characters routed recently, not engine-reported load

</div>

</div>

Before it uses a request's bucket, the policy checks balance. The load it compares is the characters (or tokens) routed to each available prefill worker over the last adjustment interval: when the busiest and least busy workers differ by more than `--balance-abs-threshold` and the busiest exceeds `--balance-rel-threshold` times the least busy, the request goes to the least busy worker instead. Both flags are shared with `cache_aware`, but here they are measured in characters or tokens, not requests.

A prefill worker that is not currently available — draining before its removal, unhealthy, excluded by overload protection, stalled under a [liveness veto](../reliability/overload-protection.md#when-a-worker-dies-or-loses-its-link), or behind an open circuit breaker — keeps its place in the partition, but requests of the sizes it owns go to the nearest available worker below it in the partition, or the nearest above when none below is available. On the gRPC router, a worker a retry may not return to — one that answered the request with [its own `500`](../reliability/retries.md#when-a-worker-answers-500), or a prefill worker whose silence made the request [fail over](../reliability/overload-protection.md#when-an-engine-freezes) — is walked past the same way, for that request's remaining attempts only. The characters routed this way count against the worker that serves them, and the balance check above compares only the workers the request may go to, so a walked-past owner neither trips the check nor draws the spill. If none of the partition's workers may take the request while other prefill workers may, the request goes to one of those at random.

When a prefill worker is [removed](../reliability/graceful-shutdown.md#worker-draining) — through the admin API, service discovery or worker auto-recovery — it leaves the partition: the neighbor below absorbs its range (the neighbor above, when the removed worker owned the lowest range), so the partition stays contiguous and every request length keeps an owner. The next check that sees traffic re-partitions the ranges among the remaining workers from recent request sizes, without waiting for the factor-of-two load change.

When a prefill worker joins — at startup, or added later through the admin API or service discovery — it is not fitted in beside the learned ranges: the partition returns at once to its starting shape, a fixed span of 4,096 characters (or tokens) split evenly among all the prefill workers, the newcomer included, with the last range open-ended. The workers that stay keep their recent-traffic counts; the newcomer starts at zero. As after a removal, the next check that sees traffic re-partitions the ranges from recent request sizes, without waiting for the factor-of-two load change.

!!! warning "Prefill leg only"
    Only a PD prefill policy is given bucket boundaries. `--decode-policy bucket` is rejected at startup, except outside IGW mode under worker service discovery, where the check is skipped; the Python launcher rejects that flag value outright, as an invalid choice. `--policy bucket` is accepted by the Rust binary and the Python launcher alike, but as `--policy` outside PD mode or on a decode leg that runs it — inherited from `--policy`, or set under service discovery — `bucket` has no buckets: it picks a random available worker and logs a warning on every request. In PD mode, set it with `--prefill-policy bucket` and give the decode leg its own `--decode-policy`.

**Use when:** PD disaggregation where prefill workers should specialize by prompt length, for example with a bimodal request length distribution.

---

## Power of Two Choices

Samples two distinct available workers at random and routes to the one with the lower expected wait, using the same formula as [`least_load`](#least-load): queued token work over throughput plus the KV-pressure penalty, with credit for requests sent since the last load report. If neither sampled worker has a load report, it compares their in-flight requests. It approaches least-load placement while reading only two workers' load per request.

The expected wait is the default comparison; [`--power-of-two-load-metric`](#comparison-metric) can switch it to the gateway's own in-flight request counts or to the workers' resident context tokens.

```bash
smg --policy power_of_two --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Load-aware at two load reads per request
- Counts queue depth, KV pressure and in-flight work
- No full-fleet scan per request (except the `least_requests` and `resident_tokens` metrics)

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- No cache locality
- May miss the single least-loaded worker
- Always uses `least_load`'s default tuning; the `--least-load-*` flags do not apply

</div>

</div>

### Comparison Metric

`--power-of-two-load-metric` sets what the policy compares its candidates by:

| Value | Candidates | Comparison |
|-------|------------|------------|
| `expected_wait` | Two sampled at random | Lower expected wait wins (the default, described above) |
| `requests` | Two sampled at random | Fewer in-flight requests wins; the expected wait breaks a tie |
| `least_requests` | Every available worker | Keeps the workers with the fewest in-flight requests; the expected wait breaks a tie |
| `resident_tokens:<request_tokens>` | Every available worker | Fewest resident context tokens wins, with each request the worker holds priced at `request_tokens` more tokens |

```bash
smg --policy power_of_two --power-of-two-load-metric requests --worker-urls http://w1:8000 http://w2:8000
```

Both in-flight metrics compare the gateway's own per-worker request counts (see [Load Signals](#load-signals)), read without any load report, so they balance on a live signal even where load reports are coarse or absent; only a tie goes on to the expected-wait score.

`resident_tokens:<request_tokens>` balances the memory-resident decode work instead: a worker's score is the resident context tokens (prompt plus output generated so far) its load report carries, plus the prompts the gateway has sent it since that report, plus `request_tokens` for every request it holds; in-flight requests that neither the report nor those prompts account for are estimated at the worker's mean context size. `request_tokens` is the per-request price in tokens and must be a non-negative integer — a bare `resident_tokens` is rejected at startup.

Engines whose load records carry the resident-token count report it; others leave it absent, and a worker's count is read only when every one of its DP ranks reports it. A worker without the count takes the best reporting worker's score plus a token charge for each of its own in-flight requests, so it neither attracts every request nor gets starved; when no candidate reports the count, the fewest in-flight requests decides.

`least_requests` and `resident_tokens` give up the policy's O(1) selection: they sample no pair and score every available worker. Whatever the metric, a single available worker is selected directly.

**Use when:** Large or heterogeneous fleets where cache locality doesn't matter and each pick should read only two workers' load.

---

## Least Load

Scores every available worker by its **expected wait**, meaning how long the work already queued on it will take to drain, plus a penalty that rises steeply as its KV cache fills. It routes to the lowest score. Work sent since a worker's last load report counts too, so a burst that arrives between two polls spreads across workers instead of landing on the one that looked idlest.

```bash
smg launch \
  --policy least_load \
  --worker-urls grpc://worker1:50051 grpc://worker2:50052 \
  --model-path meta-llama/Llama-3.1-8B-Instruct
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Weighs requests by token work, not request count
- Steers away from workers near KV-cache exhaustion
- In-flight credit prevents herding between load polls

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- No cache locality
- Scores every available worker on each request
- Estimates HTTP requests without token IDs at a mean size, so it is intended for gRPC workers

</div>

</div>

### Expected-Wait Score

```text
score = (queued_tokens + in_flight_tokens) / throughput
        + kv_pressure_weight * k / (1 - k)
```

| Term | Meaning |
|------|---------|
| `queued_tokens` | Uncached tokens waiting in the worker's queue, from its load report (summed across DP ranks). An engine that reports a queue depth but no token count, such as one scraped from Prometheus `/metrics`, is estimated at waiting requests × `--least-load-mean-prefill-tokens` |
| `in_flight_tokens` | Work this gateway has sent the worker since its last load report: each request's token count when its token IDs are known (gRPC workers, pre-tokenized requests), otherwise `--least-load-mean-prefill-tokens`. A new report releases the work it already reflects; dispatches after the report's sample stay counted |
| `throughput` | The rate the worker's queued work is priced to drain at, in tokens/s; dividing by it turns token work into seconds. Regular and decode workers always drain at `--least-load-default-throughput`: an engine's reported generation rate grows with how many requests it is running, so dividing by a live rate would price new work lower on busier workers and herd traffic onto them. Prefill workers are priced by a measured prefill capacity, described below |
| `k` | KV-cache usage from 0 to 1 (mean across DP ranks). `k / (1 - k)` stays small until the cache is nearly full, then climbs steeply |

Both terms are in seconds, so they add directly. Ties are broken uniformly at random. The worker's running requests count as queued work too, priced at `--least-load-mean-prefill-tokens` each; and the gateway's own in-flight count on the worker is a floor — requests that neither the report nor the since-report credit accounts for are priced the same way, so a backlog in transit to the engine cannot make a loaded worker read as idle.

For prefill workers, `throughput` is read as input tokens/s: prefill work consumes input tokens, which a generation rate cannot price. A prefill worker whose load report carries a **measured prefill capacity** on every DP rank — the uncached prompt tokens per second of active prefill its servicer measured on that rank — is priced at the sum of those rates. A worker whose report lacks the measurement — a rank without a valid rate, or a report that does not cover every rank — is priced at the mean measured rate of the candidates that have one; `--least-load-default-throughput`, still read as input tokens/s, stands in only when no candidate reports a measured rate.

The measured capacity is an observed service rate, not a hardware constant, and it ages out: each rank's samples expire after 60 seconds, and a rank reports a rate only while at least two valid samples remain, so a worker that has prefilled nothing for a minute returns to the fallback pricing above until fresh prefills rebuild its rate.

The measurement comes from the worker's servicer. The [Rust vLLM servicer](../../getting-started/grpc-workers.md#rust-vllm-servicer) times each request's prefill from the engine's own scheduling events, which vLLM emits only with its scheduler stats (`log_stats`) enabled: uncached prompt tokens per second of active prefill, counting overlapping prefills' time once and skipping preempted requests and pure cache hits. The Rust [SGLang](../../getting-started/grpc-workers.md#rust-sglang-servicer), [TokenSpeed](../../getting-started/grpc-workers.md#rust-tokenspeed-servicer) and TensorRT-LLM servicers measure on their own clock instead, timing every request from hand-off to first output; seconds that several requests' intervals share — a wait in queue behind another prefill — count once. Their interval includes wire hops and, on a PD prefill worker, the KV transfer, so the reading errs low, never high. A worker whose reports never carry a rate — the Python servicers do not measure one — is always priced by the fallback chain above.

Missing signals degrade gracefully:

- A worker that has not reported a load yet, such as one that just joined, scores as the best-scoring reporting worker plus its own in-flight requests, so it neither attracts every request nor gets starved.
- When no worker reports at all (a cold start, or engines that never report), the policy picks the worker with the fewest in-flight requests.

For a per-worker waiting-queue ceiling, use [Overload Protection](../reliability/overload-protection.md): `--worker-overload-waiting-requests` skips a worker whose reported waiting requests have reached it, under every policy, and `--worker-overload-shed` turns a pool with every worker over it into a `503` refusal.

### Tuning Flags

| Flag | Default | Description |
|------|---------|-------------|
| `--least-load-kv-pressure-weight` | `0.15` | Weight of the KV-pressure term, in seconds. Raise it to steer harder away from nearly full KV caches; `0` removes the term |
| `--least-load-default-throughput` | `2000` | The drain rate (tokens/s) of regular and decode workers, and the fallback for a prefill worker when no candidate reports a measured prefill capacity. Set it to your per-replica output rate, or input rate for prefill; it co-tunes with the KV-pressure weight |
| `--least-load-mean-prefill-tokens` | `1024` | Tokens assumed per request when the real count is unknown |

These flags tune only `least_load`; `power_of_two` and `cache_aware` use the same score with its default tuning. Loads are polled every `--load-monitor-interval` seconds (default `10`), and the in-flight term covers the gap between polls. See [Least Load Policy Options](../../reference/configuration.md#least-load-policy-options).

**Use when:** gRPC workers serve prompts of mixed sizes, cache locality doesn't matter, and you want each request on the worker with the shortest expected wait.

---

## Consistent Hashing

Routes each request by its routing key on a consistent hash ring with 150 virtual nodes per worker. Minimizes redistribution when workers scale—only ~1/N keys move when adding/removing workers. Each model has its own ring; requests that name no model, such as `/generate`, use a ring that spans every worker.

```bash
smg --policy consistent_hashing --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Minimal redistribution on scaling
- Automatic failover to next healthy worker
- O(log n) lookup time

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- No load awareness
- No cache locality
- Keyless requests go to a random worker

</div>

</div>

### Routing Headers

| Header | Description |
|--------|-------------|
| `X-SMG-Target-Worker` | Route to a worker by 0-based index into the model's currently available workers, so indices shift when a worker becomes unavailable. An index past the end of that list, or a value that is not a number, fails the request with `503` instead of falling back |
| `X-SMG-Routing-Key` | Hash this key onto the ring for session affinity. Names listed in `--routing-key-headers` are read first. Values must be non-empty UTF-8 of at most 128 bytes |

**Priority order:** `X-SMG-Target-Worker` → routing-key header → body `rid` (with `--routing-key-override`) → implicit keys (`X-Forwarded-For`, `Cookie`) → random fallback

`Authorization` is not an implicit key: a credential identifies a tenant or service account rather than a session, so every client sharing an API key would hash to the same worker. Requests whose only routing signal is an `Authorization` header use the random fallback.

See [Sticky Sessions and Routing Keys](sticky-sessions.md) for how routing keys are derived and validated.

**Use when:** Session affinity needed, user-to-worker pinning, or consistent routing for stateful applications.

---

## Prefix Hash

A lightweight alternative to full cache-aware routing. Hashes the head of each request onto a consistent hash ring, so requests that start the same way land on the same worker, and moves a request off that worker only when it is clearly overloaded.

```bash
smg --policy prefix_hash --prefix-token-count 256 --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Predictable O(log n) performance
- Lower memory than cache_aware
- Groups requests that share a head

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- Prefix grouping, not exact matching
- Less precise than cache_aware
- Load check sees only this gateway's in-flight requests

</div>

</div>

### Hash Key

Each request is hashed on the first of these it carries:

1. A valid routing-key header (`X-SMG-Routing-Key` by default), hashed as is
2. Token IDs (gRPC workers, pre-tokenized requests, or an `x-smg-routing-tokens` header): the first `--prefix-token-count` tokens
3. Prompt text: the first 4 × `--prefix-token-count` characters

A request with none of these goes to the least-loaded worker. On HTTP workers the prompt is available only when the gateway parses the request body. Because `prefix_hash` reads the prompt, the gateway buffers and parses its requests even when router retries are disabled or the body exceeds `--max-buffered-request-bytes`. A request [streams to the worker unparsed](../performance/request-streaming.md) only with a valid `x-smg-routing-tokens` hint, and is then hashed on a routing-key header when it carries one, or on the hinted token IDs otherwise, so a streamed request always has a key.

With `--cache-boundaries` set (ascending token positions, for example `2048,8192`), the key is the request's head up to the deepest boundary it reaches, counting 4 characters per token for text. A short turn and its longer follow-up that share a boundary-aligned head then hash together. Requests shorter than the smallest boundary keep the `--prefix-token-count` key.

### Load Check

A ring worker counts as overloaded when its in-flight requests exceed both `--prefix-hash-load-factor` times the fleet average and the average plus `--prefix-hash-balance-abs-threshold` (default `10`). The absolute margin keeps the check from firing on noise when each gateway replica sees only part of the traffic; `0` makes the check purely relative. For an overloaded target the policy first tries each shallower boundary (with `--cache-boundaries`), then falls back to the least-loaded worker that is not overloaded, or to the ring target anyway if every worker is overloaded. The fallback is counted in the `load_balance_walk` branch of `smg_prefix_hash_policy_branch_total`.

### Comparison with Cache-Aware

| Aspect | prefix_hash | cache_aware |
|--------|-------------|-------------|
| Lookup | O(log n) | O(prefix_len) |
| Memory | O(workers × virtual_nodes) | O(total_tokens) |
| Precision | Same head (fixed length or boundary) | Longest matching prefix |

**Use when:** Need some cache locality with predictable performance and lower memory footprint.

---

## Manual

Pins each routing key to a worker in an explicit key-to-worker map. Keys come from the `X-SMG-Routing-Key` header, or from the request body's `rid` when `--routing-key-override` is also enabled. Unlike consistent hashing, adding workers never moves an existing key; a key moves only when its worker becomes unavailable or the key goes unused for `--max-idle-secs`.

```bash
smg launch --policy manual --assignment-mode min_load --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Strong session stickiness
- Failover to a second worker, and back once the original recovers
- Keys idle longer than `--max-idle-secs` are evicted

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- No load balancing for keys already pinned
- Requests without a key are spread by the assignment mode and never pinned
- Pins live in each gateway replica's memory

</div>

</div>

### Assignment Modes

| Mode | Description |
|------|-------------|
| `random` | Randomly select from available workers (default) |
| `min_load` | Select the worker with the fewest in-flight requests |
| `min_group` | Select the worker with the fewest active routing keys |
| `delegate` | Same as `min_load` under this policy |

To pin conversations while another policy such as `cache_aware` decides where each one starts, use `--routing-key-override` instead. See [Sticky Sessions and Routing Keys](sticky-sessions.md).

**Use when:** Stateful chat sessions where context is stored on workers, or when session continuity is critical.

---

## Round Robin

Rotates through the available workers in order. The rotation is kept per candidate set, the exact list of workers a selection chooses from, so when one policy instance serves several sets (such as the decode partners of each PD prefill), each set is covered evenly. A worker that becomes unavailable changes the set, which then starts its own rotation.

```bash
smg --policy round_robin --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Even distribution within each candidate set
- Predictable routing pattern
- Small state (one counter per candidate set, at most 4,096 sets)

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- No load awareness
- No cache locality
- Ignores request characteristics

</div>

</div>

**Use when:** All workers have equal capacity and you want predictable, even distribution.

---

## Random

The simplest policy—each available worker has equal probability of selection. Zero state overhead.

```bash
smg --policy random --worker-urls http://w1:8000 http://w2:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- Zero state overhead
- O(1) selection time
- Completely stateless

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- No load awareness
- No cache locality
- Can create hot spots

</div>

</div>

**Use when:** Testing environments or completely homogeneous workloads where simplicity is preferred.

---

## Passthrough

Forwards every request to the first available worker. It does no balancing and never reads worker load or cache state, and because only `cache_aware` subscribes to KV-cache events, it feeds no KV index: a gRPC worker's default `SubscribeKvEvents` stream is loads-only, carrying load records for the gateway's load monitor, not events for routing. It is built for a gateway in front of a single worker, where a balancing policy has nothing to choose between.

```bash
smg launch --policy passthrough --worker-urls http://w1:8000
```

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: Advantages

- No scoring or per-request state
- No load or cache state to maintain
- No KV-cache event tracking or index

</div>

<div class="card" markdown>

#### :material-close-circle: Limitations

- With several workers, all traffic goes to the first available one
- Other workers take traffic only while the first is unavailable
- No load awareness or cache locality

</div>

</div>

If more than one worker is registered, the gateway logs a warning once and keeps sending everything to the first available worker. `smg serve` switches to `passthrough` on its own when it launches a single worker (`--data-parallel-size 1`, the default) and no policy document is supplied, overriding `--router-policy`. By default the gateway still monitors worker loads, for engine metrics and overload protection — polling HTTP workers, and streaming a gRPC worker's load records with the poll as fallback; with `--disable-load-monitoring` it does so only when something else, such as `--engine-metrics` or overload protection, needs the data.

**Use when:** The gateway fronts exactly one worker.

---

## Choosing a Policy

### Decision Guide

| Requirement | Recommended Policy |
|-------------|-------------------|
| Production LLM inference | `cache_aware` |
| Load-aware routing without cache affinity | `least_load` (gRPC workers) or `power_of_two` |
| Session affinity (sticky sessions) | `manual` or `consistent_hashing`, or [sticky sessions](sticky-sessions.md) on any policy |
| PD disaggregation | `cache_aware` or `bucket` for prefill, `power_of_two` for decode |
| Lightweight cache locality | `prefix_hash` |
| Even distribution | `round_robin` |
| A single worker | `passthrough` |
| Testing/development | `random` |

### Scenario Guide

<div class="grid" markdown>

<div class="card" markdown>

#### :material-message-text: Conversational AI

**Recommended:** `cache_aware`

Maximizes KV cache reuse for multi-turn conversations with shared system prompts.

</div>

<div class="card" markdown>

#### :material-file-search: RAG Applications

**Recommended:** `cache_aware`

Exploits common document prefixes for faster Time to First Token.

</div>

<div class="card" markdown>

#### :material-account-group: Multi-Tenant Platform

**Recommended:** `consistent_hashing` or `manual`

User-to-worker affinity for tenant isolation or stateful sessions.

</div>

<div class="card" markdown>

#### :material-server-network: PD Disaggregation

**Recommended:** `cache_aware` or `bucket` (prefill) + `power_of_two` (decode)

Prefix affinity or length buckets for prefill, load-based selection for decode workers.

</div>

<div class="card" markdown>

#### :material-chart-bar: Mixed Prompt Sizes

**Recommended:** `least_load`

Scores token work rather than request counts, so long prompts don't pile onto one worker, and steers away from nearly full KV caches.

</div>

<div class="card" markdown>

#### :material-server: Single Worker

**Recommended:** `passthrough`

Nothing to balance, so skip the selection and cache bookkeeping entirely.

</div>

</div>

---

## Policy Scope

### Per-Model Policies

`--policy` applies to every model unless a worker names another policy. A worker registered with a `policy` label, for example `"labels": {"policy": "least_load"}` in its [worker spec](../../getting-started/multiple-workers.md), sets the policy for its model. The first worker registered for a model decides, and the model keeps that policy until its last worker is removed.

A label that names the same policy as `--policy` gets a per-model instance built from your flags. A label naming any other policy gets that policy's built-in defaults, which can differ from the CLI defaults; its flags are not applied. In PD and EPD mode, the legs always use the leg policies below, whatever the labels say.

Under [Grand Central](#grand-central), labels still apply when the gateway runs the document the routing flags mean, with the same first-registration rule. The gateway rebuilds the document with a profile of the labelled model's own — named for the label's policy and the model's id, as in `least_load:my-model` — and a binding that places that model's single requests under it, then puts the rebuilt document in force on the running engine. A label naming a policy other than `--policy` gets that profile at the same built-in defaults as above; a label naming `--policy` itself gets it built from your flags, like the main profile. A stage that keeps a history therefore keeps one per labelled model, as the classic per-model instances do: `round_robin`'s rotation state and the cache-aware warm-up's miss and hit counts are the model's own.

Every other model's placement is unchanged — models without a label share the main profile — and PD and EPD legs keep the plan's leg policies. When the model's last worker is removed, the document is rebuilt without the label.

Under Grand Central, a label the gateway cannot build into the document — a model id containing `*`, for example — fails alone: the worker still registers, the document in force stays, one warning names the reason, and the label is not tried again while the model is served. One exception: a label naming `--policy` itself for a model id no binding can name — empty, or containing `*` — does not fail; it adds nothing, and the model runs the main profile. The document holds at most 65,535 profiles, and each labelled model's profile counts toward that bound beside the profiles the flags themselves build, so a label whose profile would be one more fails the same way.

On a gateway whose document binds no single requests (a single-router PD gateway over gRPC or ZMQ, which plans the pair alone), a label binds nothing. Beside a supplied `--policy-spec`, no label is read: the supplied document places every model's requests.

### PD and EPD Legs

In PD mode, `--prefill-policy` and `--decode-policy` set each leg's policy and default to `--policy`. Both accept `least_load`. `--decode-policy bucket` is rejected at startup (see [Bucket](#bucket)), and the Rust binary also rejects `passthrough` on either leg. Startup does not count a leg's worker URLs: a URL can register one worker per data-parallel rank, so a policy that compares two workers, such as `power_of_two`, simply picks the one it has where only one is available. In EPD mode, `--encode-policy` accepts `random`, `round_robin` or `consistent_hashing` and defaults to `consistent_hashing`. See [PD Disaggregation](pd-disaggregation.md).

---

## Grand Central

`--grand-central on|off` (default `off`) chooses who places requests. With `off`, the classic policies above place them. With `on`, the gateway starts **Grand Central**, a policy engine that places every request under a **policy document**: a description of placement built from profiles of filter, score and pick stages, bindings that tie profiles to models (and, where you choose, to [callers](#matching-requests-by-their-caller) or to [labelled workers](#holding-a-binding-to-labelled-workers)), and plans for PD pairs and EPD requests.

You do not have to write a document. With `on` alone, Grand Central runs the document your routing flags mean: each of the ten policies is a document preset of the same name, your policy's tuning flags land in the preset's stages, and the [overload protection](../reliability/overload-protection.md) on/off switch and shed choice land on every binding. Placement follows your flags as before, now decided by Grand Central.

```bash
smg --grand-central on --policy cache_aware --worker-urls http://w1:8000 http://w2:8000
```

In PD mode the prefill and decode presets are planned as a pair, with an admission filter in front of each side (capacity for prefill, room for decode); in EPD mode the encode preset joins them under the `epd` plan, with those two filters still in front of the pair's sides.

Over HTTP a PD gateway also places one request outside its pairs — the token-count request that takes one prefill worker — and its document binds that request behind the pair under the main policy's preset. A single-router PD gateway over gRPC or ZMQ counts tokens without a worker, and its document plans the pair alone.

The document in force is validated at startup, before the gateway opens its store or starts listening; if the document is refused, startup fails with the refusal's message. Grand Central itself starts last and follows worker registrations and removals, the newest load reports and the KV-cache events.

### Printing the Document

`--print-policy-spec` prints the policy document your routing flags mean, as YAML on stdout, and exits. Nothing is started and no secret or key is read; the one file it reads is the `--priority-scheduler-config` file, when the command line names it. The routing flags, the discovery flags and the tenant header's name are checked as startup checks them; a Consul address and the Consul environment are resolved only at a real start.

A malformed flag value is refused first, and a setting that no document can express is named in one sentence on stderr, with a failing exit and nothing printed. The document is also checked as the gateway checks the document it runs: one the check refuses — for naming a stage this build of Grand Central does not run, or for reading the gateway's tenant header — still prints in full, with the refusal in one sentence on stderr and the same failing exit.

The printed document is the natural starting point for one you edit and supply with `--policy-spec`:

```bash
smg --policy least_load --print-policy-spec > routing.yaml
```

`--print-policy-spec` cannot be combined with `--policy-spec`: it prints what the flags mean, never a supplied file.

### Supplying a Document

`--policy-spec FILE` runs a supplied document in place of the one the routing flags mean. A file named `.json` is read as JSON, any other name as YAML. The flag requires `--grand-central on`: with Grand Central off, startup fails with `a policy document is run by Grand Central: set --grand-central on`.

The document **replaces** the routing flags. Typing any of the 43 flags it replaces beside `--policy-spec` is refused at startup with an error naming both flags — even when the typed value is the flag's default. The replaced flags are the policy names (`--policy`, `--prefill-policy`, `--decode-policy`, `--encode-policy`), every policy's own tuning flags, the overload-protection switch and shed flags, the cache-aware warm-up flags, `--routing-key-override`, `--grouped-dp-sticky`, `--dp-minimum-tokens-scheduler` and `--pd-pairing-mode`.

The routing flags the gateway still reads beside a document are `--grand-central`, `--routing-key-headers`, `--enable-igw` and the two overload thresholds, `--worker-overload-waiting-requests` and `--worker-overload-token-usage`: no document carries a threshold (one that names a number is refused), and the gateway builds its workers with them when the document's overload blocks are on.

The supplied document decides, in its bindings' `overload` blocks, whether those thresholds veto at all and whether a request is shed when every worker it could use is vetoed. The gateway builds its workers with one default set of thresholds and its routes read one shed setting, so a document whose bindings disagree on either setting is refused; one that switches the block off leaves the two thresholds unused (per-worker `overload` blocks on a worker spec still apply).

A supplied document is validated at startup: one that names a stage this build does not run is refused by the stage's name, and one that reads the gateway's tenant header is refused by the header's name — the gateway keeps that header to itself.

`--check-policy-spec` runs that validation on a supplied `--policy-spec` and exits, without starting a listener, a worker or a controller connection; the priority-scheduler, tenant-header and overload settings are checked as startup checks them. A document that passes lists each profile's stages and the built-in pickers' settings on stdout and exits `0`; one that is refused prints the startup error on stderr and exits `1`. Warnings go to stderr without changing the exit code. The flag requires `--policy-spec` and cannot be combined with `--print-policy-spec`.

In PD mode, the [pairing strictness](pd-disaggregation.md) is read from the document's `plans.pd-pair.pairing` instead of `--pd-pairing-mode`.

### Issued Session IDs

A supplied document can pin keyed requests with `sessions` rules: the policy engine's own [sticky sessions](sticky-sessions.md). The document lists each rule by name under `sessions`, a binding names the rule it follows, and the rule reads the request's key from the headers it names and pins each key to a worker. By default a request that brings no key is placed by the binding's profile and nothing is pinned. A rule that sets `issue_session_id: true` issues such a request a session id instead:

```yaml
apiVersion: smg.policy/v1
view:
  headers: [x-session-id]
profiles:
  chat:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
sessions:
  sticky:
    sticky_header: x-session-id
    issue_session_id: true
bindings:
  - match: { model: "*" }
    profile: chat
    sessions: sticky
```

- The id is the request's routing key: the request is placed under it and pinned by the rule, exactly as if the client had sent the key. The response hands the id to the client under the binding's **sticky header**, the first header the rule reads the key from: its `sticky_header` (`x-session-id` here) or, where the rule also names a `headers` list, the first name of that list. The gateway's value replaces any value an upstream set under that name.
- A client pins its next turn by sending the id back under the same header. That request follows the pin and is issued nothing — the gateway writes no id on its response. A request that brings any key of its own is issued nothing either. [Sticky Sessions and Routing Keys](sticky-sessions.md#issued-session-ids) shows the exchange from the client's side.
- The id is 32 lowercase hex digits derived from the gateway's request ID — the one the response's `x-request-id` header shows — so every attempt of a retried request is issued the same id and follows one pin. It is a routing key, not a credential: any client that sends it is placed with the session, and a client that sets its own request IDs can compute the session id from them, so treat neither as a secret.
- A client that never sends its id back leaves one pin per request. A pin idle for the rule's `ttl_s` (default `14400` seconds, four hours) is dropped by the rule's next sweep, and the engine's session table stops recording new keys at 4,194,304 entries ([`smg_manual_policy_cache_entries`](../../reference/metrics.md#smg_manual_policy_cache_entries)). A rule that issues ids but never expires them (`ttl_s: 4294967295`) is refused: the pin of an id that is never sent back would never leave.
- The issued id cannot come back under `x-request-id`: the gateway writes its own request ID under that header on every response, so an issued id there would never reach the client. A document whose issued id would return there is refused at `sessions.<name>.issue_session_id` — at startup, and in a document a [Grand Central controller](../../reference/grand-central-controller.md) pushes, where a refused push is answered with the refusal and the document in force stays. Name another header ahead of it; a rule that reads `x-request-id` behind the header its id comes back under is accepted.
- Ids are issued whether the gateway's own engine decides the request or the gateway asks its controller for the decision; the controller pins the issued id as it pins any key.
- A [Realtime API](../../reference/api/openai.md#realtime-api) session's set-up is issued nothing: no gateway response carries its answer, so an issued id could never reach the client. A [background Responses](../../reference/api/responses.md#background-mode) request that does not stream is issued an id its client never sees when the [gRPC pipeline](../architecture/grpc-pipeline.md) serves it — the gateway answers the `queued` object before the request is placed — and that pin expires at the rule's `ttl_s`. Over HTTP workers the request is forwarded and answered like any other, so its response carries the issued id.

### Matching Requests by Their Caller

A document's bindings can take requests by who sent them, beside the model: `match.tenant` names one tenant, and `match.priority` a range of priority bands. Bindings are tried in order, and a request a binding does not take goes to the next one that takes it:

```yaml
bindings:
  - match: { model: "chat-*", tenant: "auth:team-red" }
    profile: reserved
  - match: { model: "chat-*", priority: { min: 100 } }
    profile: rush
  - match: { model: "*" }
    profile: shared
```

`match.tenant` is one tenant key, compared byte for byte: the gateway's canonical key for the caller, the same one [tenant rate limiting](../../reference/tenant-rate-limiting.md#yaml-configuration) matches on, in one of four forms.

| Key | The caller |
|-----|------------|
| `auth:<id>` | A caller authenticated with a per-tenant API key (`--tenant-api-key`): the key's tenant ID. A caller using the shared `--api-key`: `auth:` followed by the key's hex SHA-256. |
| `header:<value>` | The trusted tenant header's value. Needs `--trust-tenant-header`; the header's name is set by `--tenant-header-name` (default `x-smg-tenant-id`). |
| `ip:<address>` | A caller known by its IP address alone. The address must be written in its canonical form: `ip:2001:DB8::1` is refused because every request resolves to the lowercase compressed spelling. |
| `anonymous` | A caller the gateway cannot identify at all. |

Matching on the trusted header's value goes through the resolved `header:` key alone: a document that names the tenant header itself is still refused, as [Supplying a Document](#supplying-a-document) says.

`match.priority` is an inclusive range of priority bands — `min`, `max`, or both, and a bound left out is open. A request's band is read through the document's own priority table (`view.priority`), never its header's value alone. The table names one request header — `x-smg-priority`, unless the document names another — and maps its values, read trimmed and without regard to ASCII case, to bands; a value the table lacks states nothing. The document the routing flags mean keeps the table's defaults:

| Value | Band |
|-------|------|
| `bulk` | `-100` |
| `default` | `0` |
| `interactive` | `100` |
| `system` | `200` |

A request whose header states nothing takes the `priority` written for its tenant under the document's `tenants` — its own entry's, or the `"*"` entry's cut to the tenant's cap — and with neither, the table's `default` (`0` unless the document sets another). The tenant's `max_priority` cap then cuts the band, ahead of every match: a request may lower its band freely and is raised no higher than the cap. A tenant whose entry writes no cap takes the `"*"` entry's cap, and with none there the table's `default`.

The document the routing flags mean writes the [priority scheduler's](../../reference/priority-scheduler.md) tenant ceilings as those caps, with the scheduler on or off: each tenant of `--priority-scheduler-config` takes a `max_priority` at its [`max_class`](../../reference/priority-scheduler.md#tenant-clamp)'s band, and `--priority-scheduler-default-max-class` becomes the `"*"` entry's cap where that class is not `default`. So `priority: { min: 100 }` in the example takes the interactive and system classes, and a tenant whose `max_class` is `default` never matches it, whatever header its requests send. A request that carries no priority header is read as `default`, under the same cap: band `0`, or `-100` for a tenant whose `max_class` is `bulk`. A scheduler file that cannot be read there is one startup warning, the document writes no cap, and no request is raised above band `0`. A supplied document states its own table and caps and takes none of these. `--priority-scheduler-enabled` itself is refused beside `--grand-central on` where the flags make a prefill–decode pair wait: see [With Grand Central](../../reference/priority-scheduler.md#with-grand-central).

`match.priority` needs no scheduler, and no particular bands: a range is refused only when it is empty (`{}`) or its `min` is above its `max`, like every range in a `match`.

Two values are refused — at startup, and in a document a [Grand Central controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller) pushes, where a refused push is answered with the refusal and the document in force stays. Each refusal names the field's path, its value, and the reason:

- A `match.tenant` in none of the four forms: a bare ID without its prefix could never match a request, so it is refused rather than silently never matching.
- A `header:` key while `--trust-tenant-header` is off: no request resolves to that form then.

A binding's canary that lists tenants (`canary.tenants`) has each listed key held to the same two rules, under its own path.

The caller is read only where the document asks for it, and its identity stays the gateway's own:

- A tenant is compared by a 64-bit fingerprint of its key. The policy engine, any plugin stage, and a controller the gateway asks see the fingerprint, never the key's text.
- The caller's tenant is looked up only when the document matches on `match.tenant`, lists tenants in a canary, states a `priority` or `max_priority` for a tenant under `tenants` (as the document the routing flags mean does from the priority scheduler's tenant ceilings), or holds an admission that limits by tenant or orders requests fairly across tenants. Its band is looked up only when the document matches on `match.priority`, caps a band, or holds an admission. Under a document with none of these, nothing of the caller is looked up or handed on.

A request whose route resolves no caller is of no tenant and in band `0`: no `match.tenant` takes it, not even `anonymous`, and neither does a band range that excludes `0`. Over HTTP, a PD gateway's deep [`/health_generate`](../../reference/api/extensions.md) probe is such a request, and it is placed as a pair: keep a `pd-pair` binding it can take — no `match.tenant`, and no band range that excludes `0` — or the probe is refused. A realtime session's set-up and the PD gateway's token-count request are not such requests: each states its caller as any single request does.

A `pd-pair` binding can match by both fields: a pair's request states its caller on the HTTP and gRPC pair routes alike. An `epd` binding can match by neither — an encode request states no caller — and a document that sets either field on one is refused by the field's path.

A document in which any binding matches by a fact of the request — `match.tenant`, `match.priority`, a header or the prompt size — still takes a [shadow](#shadow-profiles), on that binding and on the others alike. Two are refused beside such a match, each by its path: a shadow whose profile reads who holds a prompt, and a pair side's shadow whose profile reads a hash ring (see [Shadow Profiles](#shadow-profiles)).

### Matching Requests by the Prompt and Headers

Beside the model and the caller, a binding's `match` can take requests by three facts of the request itself. Each range is inclusive — write `min`, `max` or both, and a bound left out is open; a range with neither bound, or a `min` above its `max`, is refused by its path.

- **`match.header`** takes requests by a header: a `name` that `view.headers` lists, and the `values` that match. With `values`, the header must equal one of them byte for byte; with none, the header only has to be present, an empty value included. A header whose value is not text counts as absent, and of a header sent twice the first is read.
- **`match.prompt_tokens`** takes requests by the size of their prompt: the count of its token IDs, or for a request of text alone its text's bytes over four. A request with no prompt has size `0`.
- **`match.uncached_tokens`** takes requests by how much of their prompt no worker holds yet: the prompt's size less the deepest prefix a worker of the request's list holds, read in the model's index of KV-cache events in whole blocks and no deeper than `view.max_block_hashes` blocks (256 by default). Where the index names no worker of the list — a prompt of text, or a model without KV events — the estimate is the whole prompt. A pair's estimate reads its prefill list, one estimate is taken per placing call, and a decode decided again after its prefill keeps the first decision's estimate.

### Holding a Binding to Labelled Workers

A document's binding can hold its requests to the workers that carry **labels**. `view.labels` declares the label selectors the document may use: up to 64 unique selectors, each a `key` or a `key=value` with no empty side. A binding names its selectors in `match.labels`: each is an entry of `view.labels`, written the same way and listed at most once.

A worker's labels are the `labels` map of its [worker spec](../../getting-started/multiple-workers.md#worker-configuration-options): `key=value` asks for that exact value, a bare `key` takes the label under any value, and a worker must carry every selector the binding lists.

The document the routing flags mean lists no labels; the field is one for a [supplied document](#supplying-a-document), or one a [Grand Central controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller) pushes.

```yaml
view:
  labels: [tier=gold]
bindings:
  - match: { model: "chat-*", labels: [tier=gold] }
    profile: reserved
  - match: { model: "chat-*" }
    profile: shared
```

Here every `chat-` request runs `reserved`, on a worker whose `tier` label is `gold`, and the second binding takes none of them. `match.labels` is the one `match` field that chooses no request: a binding takes the requests its other fields take, holds them to the labelled workers, and no later binding is read for them. An empty list is the same as leaving `labels` out.

Each request is held to the labels of the binding that takes it: where a fact of the request — [the caller](#matching-requests-by-their-caller), say — chooses between a labelled binding and one without labels, each binding's requests are held to its own labels, or to none.

Under `pd-pair` and `epd` alike, a fact of the request can choose the labels a pair is held to: each of the pair's decisions — including a decode decided again after its prefill — holds the pair's sides to the labels of the binding that takes its request, and a request that carries media holds its encoders to the same binding's labels.

The whole decision runs among the labelled workers — scoring, session pins and overload vetoes alike:

- **When no worker of the request's pool carries the labels**, the request is shed rather than spilled to an unlabelled worker: a `503` with the `no_available_workers` code and a `Retry-After`, terminal for [retries](../reliability/retries.md); its [refusal log line](../../getting-started/logging.md) names the shed, `binding-labels`. A worker that registers with the labels takes the next request. A pool with no workers at all, or a model no binding takes, is refused as it always is.
- **Under the `pd-pair` and `epd` plans** the labels hold each of the request's lists on its own: the prefills, the decodes and the encoders. The shed names the first side left without a labelled worker — the prefills, then the decodes; a shed for the encoders names no side. A request that carries no media item is held to no encoder.
- **An [`X-SMG-Target-Worker`](#routing-headers) index** still counts every worker of the list, including the ones the labels leave out. An index that reaches a labelled worker takes the request there; one that reaches any other worker sheds it, under `target-worker`, instead of moving it. A pair that names a worker counts each side the same way.
- **A session pin** (a document's `sessions` rule) is followed only among the workers that carry the labels. A pin on a worker outside them is not followed: the request is placed among the labelled workers and pinned there. The key keeps both pins; under the rule's default `recovery` (`original`), a binding without the labels still follows the first.
- **The [overload](../reliability/overload-protection.md) verdict** counts the labelled workers alone: under a binding that sheds when every worker it could use is vetoed, a request whose labelled workers are all over their thresholds is shed as saturated even while an unlabelled worker has room.

Under a Grand Central controller the labels hold either way a request is decided: the controller holds the requests the gateway asks it for, and the gateway's own engine holds the ones it decides itself.

#### Labels and the Router-Family Draw

In [IGW mode](../../getting-started/multiple-workers.md#dynamic-workers-with-igw-mode) the gateway runs several **router families** at once — regular HTTP and gRPC, PD over either wire, and EPD — and draws one per request, by default with probability proportional to each family's worker-pool sizes. With Grand Central on, the document in force shapes that draw for a model's requests:

- The draw first asks the model's plan, where families of both kinds have weight: a model bound to the single plan alone is drawn among the regular families, and one bound to `pd-pair` or `epd` among the pair families. Where no binding places the model at all, the pools' sizes stand.
- Under a labelled binding, each family the binding places is weighed by the workers of its pools that carry the labels, so a family that holds none takes no request of the model. A pair family weighs its two sides' labelled workers together, and weighs nothing where either side holds none; under `epd` its labelled encoders add to its weight but never empty it — a family whose encoders carry no label still takes requests, and its route sheds only the ones that carry a media item.
- Two draws keep the sizes instead of the label counts: a request that names no model keeps the pools' sizes (the draw has no model to find a binding by), and a model whose first binding matches on a fact of the request — its prompt size, a header, [the caller](#matching-requests-by-their-caller) or the priority band — keeps them among the families a binding of the model places. The drawn family's router then holds each request to its binding's labels, or sheds it under `binding-labels` as above.
- A family that a second binding places with no label keeps its pools' sizes beside the labelled weights, and takes every request of the model where the labelled families hold no labelled worker. With no such family, a model whose labels leave no family a worker is drawn on the placed families' sizes, and the drawn family sheds its requests under `binding-labels`.

A request to an [external provider](../../getting-started/external-providers.md) reads no binding, and neither does a call the gateway sends to every worker or to the first healthy one. A request that names no model is placed under the one model the gateway serves; where it serves several, it is placed under the wildcard `unknown`, which a labelled binding that names a model does not take.

### Shadow Profiles

A supplied document can name a **shadow** on a binding: a second profile that decides the binding's requests beside the live profile, for comparison. Only the live profile's decision serves the request. The shadow reads the same worker rows, load counts and session pins the live decision read; it issues no lease, claims no session pin and writes no record of where the prompt went. A shadowed request waits for each shadow's decision on its path.

`bindings[].shadow` takes two forms. A `single` binding names one profile. A binding that plans a pair (`pd-pair`, or the pair in `epd`) names a profile per side — `prefill`, `decode` or both; a side the map leaves out is not shadowed, and the encode side takes no shadow. Each name must be a profile the document's `profiles` map defines:

```yaml
bindings:
  - match: { model: "chat-*" }
    profile: live
    shadow: candidate
  - match: { model: "*" }
    plan: pd-pair
    profiles: { prefill: prefill, decode: decode }
    shadow: { prefill: trial-prefill, decode: trial-decode }
```

A form that does not match the binding's plan is refused; so are an empty map, a side other than `prefill` or `decode`, and a side written twice.

A `single` binding's shadow decides beside each of the binding's decisions. A pair's shadows decide by side beside the pair's first decision, and when the document sets `plans.pd-pair.decode: after-prefill` (see [Under Grand Central](#under-grand-central)), the decode side's shadow also decides beside the decode decided again.

A shadow that is due is sometimes not asked, and is then counted as `skipped`:

- A request with less than 1 ms of its stated time budget left skips its shadow and keeps the budget for its answer. A request that states no budget is never skipped for budget.
- A shadow profile that would need cached-block data of its own is skipped: `cache_aware` is not shadowed behind `least_load` or `random`.
- Beside a pair's side placed by the binding's sessions rule or by its picker's session assignment, the side's shadow is still counted: it is put to the same worker or runs its own profile.
- A pair's shadow due beside a live decision that picked nothing — a pair that was shed, or a decode decided again that picked no decode — is skipped.

A shadow that panics costs its request nothing: the live decision serves the request as decided, and the panic counts in `smg_policy_faults_total` under `kind="decision"`.

The shadow must be a profile no binding uses live — not one named as a binding's `profile`, nor under any side of its `profiles` — because stages may change their state when they decide; naming one is refused with `a profile unused by live decisions`. A shadow profile may hold a plugin stage, on a `single` binding and on each side of a pair. Such a shadow is asked only of a request that has more of its stated budget left: the 1 ms floor plus one frame for each plugin stage of the shadow profile. A request with less skips the shadow, counted as `skipped`. In a document in which any binding matches by a fact of the request — the [caller](#matching-requests-by-their-caller), a header or the [prompt size](#matching-requests-by-the-prompt-and-headers) — a shadow is still taken, on every binding alike, with two refusals, each by the shadow's path: a shadow whose profile reads who holds a prompt (a prefix-affinity profile, as the `cache_aware` preset's) is refused on any binding, and on a `pd-pair` or `epd` binding a side's shadow whose profile reads a hash ring (as the `consistent_hashing` and `prefix_hash` presets') is refused too.

Typically the shadow is a twin of the live profile — it agrees wherever its stages keep no state of their own — or the candidate profile you are evaluating before making it live.

The gateway publishes what each shadow said as [`smg_policy_shadow_decisions_total`](../../reference/metrics.md#routing-policy-metrics), by the binding's position, the side the shadow decided beside and how its decision stood against the live one (`agreed`, `other-target`, `other-outcome` or `skipped`). The counts are read from the engine at each scrape, never on a request's path, and every series a binding's shadow can count under is published at zero from the first scrape.

### Settings Refused Under Grand Central

A setting that decides a placement but has no place in a document is refused at startup by its name, never silently dropped:

- `--dp-minimum-tokens-scheduler` is refused whenever Grand Central is on: the document has no rank policy — under Grand Central, a data-parallel rank is a candidate of the profile.
- `--routing-key-override` ([sticky sessions](sticky-sessions.md)) lands in the document as a session rule under every policy except `manual` and `consistent_hashing`, which place keyed requests by the key themselves. The rule stands on a single request's binding, on a PD pair's and on the three-sided EPD binding — in IGW mode too, where the gateway's routers share one sticky map. It pins a pair's two legs independently, as outside Grand Central, and never an EPD plan's encode side: no session rule places an encode item. A pair with `consistent_hashing` on one leg (the legs default to `--policy`) leaves that leg's keyed requests to its ring, and the rule covers the other leg alone; with that policy on both legs, no rule is written. One combination is refused at startup: a `manual` leg beside a leg the rule places, because a binding holds one rule.
- `--grouped-dp-sticky` is refused beside a supplied document: the pin reads the gateway's own routing key, and a supplied document names its own key sources. Under the document the flags mean, the pin still works: it runs after Grand Central's decision, on the worker the decision names.
- On a gateway serving an [external provider](../../getting-started/external-providers.md) (an OpenAI-compatible, Anthropic or Gemini router) outside IGW mode, a supplied `--policy-spec` is refused: a provider mode places its requests by no routing policy. `--grand-central on` alone is not refused there — Grand Central does not start, the gateway serves as before, and startup says so in one log line.

### Under Grand Central

- A worker's `policy` label still sets its model's policy under the document the routing flags mean: the gateway rebuilds the document with a profile and binding of the labelled model's own and puts it in force on the running engine (see [Per-Model Policies](#per-model-policies)). Beside a supplied `--policy-spec`, no label is read.
- An EPD request that carries media is placed by Grand Central too: the gateway asks it for the encode workers and the prefill/decode pair in one decision under the document's `epd` plan. Each media item is placed by the same key the classic encode selection reads (see [EPD](pd-disaggregation.md#epd-encode-prefill-decode)), so under the default `consistent_hashing` a repeated item still lands on the same encode worker, and several items are spread across encode workers as the classic selection spreads them. An encode worker that cannot apply a forwarded item's [per-item hints](../architecture/multimodal.md#where-media-is-processed) is not offered the request. EPD requests without media are still served as pairs.
- When Grand Central's decision for a media-carrying EPD request places no workers, the gateway falls back to the classic encode selection: a problem that selection finds fails the request with the same error a classic request gets; when it finds no problem, Grand Central decides once more over the pair candidates the classic selection allows, and what it places answers the request. Under a supplied document that binds the model no plan with an encode side, that fallback is never reached: a request that carries media is refused with `501` (`no_policy_plan_for_model`), terminal for [retries](../reliability/retries.md); bind the model an `epd` plan to serve media.
- A PD pair's two sides are picked in one decision under the document's `plans.pd-pair.decode: with-prefill` — the default, and what the document the flags mean uses. A supplied document can set `after-prefill`: the pair's first decision then books the prefill alone, and the decode is decided again once the prefill has answered, so a decode that became a poor choice while the prefill ran can move. A route that sends both sides at once keeps the first decision's decode.
- `smg_worker_selection_total` counts each selection under the document profile that picked it; a labelled model's profile is counted under its policy's preset name, not its `<policy>:<model id>` name. Under the document the flags mean, a single request's selections keep the placing policy's name — `--policy`, or the policy a [worker's label](#per-model-policies) named; a pair's sides are counted as `prefill` and `decode`.

Everything else stays the gateway's own, exactly as under the classic policies: the worker pools and their registration, [service discovery](../architecture/service-discovery.md), health probes, load polling, [retries](../reliability/retries.md), [circuit breakers](../reliability/circuit-breakers.md), and the PD prefill admission queue. [Overload protection](../reliability/overload-protection.md) is still enforced — its two thresholds stay the gateway's own, set on each worker as it registers, while the document carries its on/off switch and shed choice (see [Supplying a Document](#supplying-a-document)).

---

## Observability

- `smg_worker_selection_total` counts every policy selection by `worker_type`, `connection_mode`, `model` and `policy`.
- `smg_cache_aware_policy_branch_total`, `smg_prefix_hash_policy_branch_total`, `smg_consistent_hashing_policy_branch_total` and `smg_manual_policy_branch_total` count which branch each decision took (label `branch`), for example a `prefix_hash` request moved off its ring worker (`load_balance_walk`). The cache-aware counter covers tree-mode and KV-event decisions; hash-mode and KV-pressure decisions are not counted.
- `smg_worker_requests_active` is the per-worker in-flight count that load-aware policies compare.
- At `--log-level debug`, `cache_aware`, `prefix_hash`, `least_load`, `power_of_two` and sticky-session selections log each routing decision with the chosen worker. See [Logging](../../getting-started/logging.md).

See the [Metrics Reference](../../reference/metrics.md) for the full list.

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-cached: Cache-Aware Routing

Deep dive into the radix tree architecture and routing algorithm.

[Cache-Aware Routing →](cache-aware.md)

</div>

<div class="card" markdown>

### :material-shield: Circuit Breakers

How SMG handles worker failures gracefully.

[Circuit Breakers →](../reliability/circuit-breakers.md)

</div>

</div>

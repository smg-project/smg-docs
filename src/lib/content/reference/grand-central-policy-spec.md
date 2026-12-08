---
title: Grand Central Policy Spec Reference
---

# Grand Central Policy Spec Reference

This page lists every field of a Grand Central policy spec, in the order of the file. Each field has its type, its allowed values and its default. Each block has an example. For what the fields mean together, read the [Grand Central concepts](../concepts/grand-central/overview.md) first.

A **policy spec** is the YAML or JSON file that Grand Central reads. Older pages of this site call it the policy document.

A **profile** is one way to choose a worker. A **binding** says which requests use which profile. An **admission** holds a binding's rate limits, load limits and queue. A **stage** is one filter, scorer or picker of a profile.

The gateway reads the file given with `--policy-spec`. A file whose name ends in `.json` is read as JSON, and any other file as YAML. In YAML, quote a string that looks like a number, a boolean or a null. Write `[]` or `{}` for an empty list or map.

A spec that writes a field these tables do not list is refused, and the refusal names the field. A spec that fits these tables can still be refused by a rule between fields. To check a spec before a start, run the `smg` binary with `--check-policy-spec`. See [Grand Central Gateway Reference](grand-central.md#flags).

---

## A complete small spec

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
        mode: enforce
bindings:
  - match: { model: "*" }
    profile: default
    admission: shared
explain:
  sample: 1
```

---

## Top level

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `apiVersion` | string | Exactly `smg.policy/v1` | Required | Names the format. | `apiVersion: smg.policy/v1` |
| `generation` | integer | 0 or above | `0` | The spec's number. A gateway that watches its file numbers each edit itself, whatever this line says. | `generation: 3` |
| `view` | map | See [view](#view) | Empty | What a decision may read of a request and of a worker. | `view: { headers: [x-tier] }` |
| `index` | map of model pattern to settings | A pattern is an exact id, `prefix*`, `*suffix` or `*` | Empty | Each model's prefix index: the record of which workers hold which prompt starts. | `index: { "*": { kind: tree } }` |
| `signals` | map of name to signal | At most 64 | Empty | Extra named values of a worker's load report, for stages to read. | `signals: { kv_tokens_used: { unit: tokens } }` |
| `plugins` | map of name to plugin | Each a plugin loaded under that name | Empty | The plugin stages that the profiles name. | `plugins: { team-scorer: { failure: open } }`, refused today: see [plugins](#plugins) |
| `profiles` | map of name to profile | 1 to 65,535. A name has one character or more, and does not begin with `audit/`. | Required | The profiles. | `profiles: { default: { pick: random } }` |
| `admissions` | map of name to admission | At most 16. A name is a lowercase letter, then lowercase letters, digits and `_`, 63 bytes at most. | Empty | The admissions that bindings name. | `admissions: { shared: { ... } }` |
| `tenants` | map of tenant key to tenant | At most 1,024 keys, plus the key `"*"` | Empty | The highest priority band of each caller. | `tenants: { "auth:batch": { max_priority: -100 } }` |
| `plans` | map | See [plans](#plans) | Each field's default | Settings of a prefill-decode pair. | `plans: { pd-pair: { pairing: strict } }` |
| `bindings` | list of bindings | Must not be empty when the spec has more than one profile | `[]` | The bindings, in order. The first that matches decides. With none, the one profile serves every request, on a gateway whose requests each go to one worker. | See [bindings](#bindings) |
| `explain` | map | See [explain](#explain) | `sample: 0` | Which decisions are kept for `/policy/explain`. | `explain: { sample: 1 }` |

---

## view

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `headers` | list of strings | Up to 256 unique lowercase names. Credential headers are refused: `authorization`, `proxy-authorization`, `cookie`, `set-cookie`, `x-api-key`, `api-key` and `x-goog-api-key`. | `[]` | The request headers that a binding or a stage may read. | `headers: [x-tier]` |
| `block_size` | integer | 1 or above | Unset: the prefix stages use 16 | The token block size used to hash prompt starts, until a worker reports its own. | `block_size: 32` |
| `boundaries` | list of integers | Each 1 or above, strictly ascending | `[]` | The token positions at which a `hash` index, and the hash ring of the `prefix_hash` preset, key a prompt. | `boundaries: [256, 1024]` |
| `max_block_hashes` | integer | 1 to 8190 | `256` | How many prompt block hashes a request carries into a decision. | `max_block_hashes: 512` |
| `max_report_age_ms` | integer | 1 to 3599999 | Unset: no limit | The age in milliseconds past which a load report counts as missing. A report exactly at the limit still counts. | `max_report_age_ms: 15000` |
| `labels` | list of strings | Up to 64 unique entries, each `key` or `key=value` with no empty side | `[]` | The worker labels that a binding or a stage may read. | `labels: [tier=gold]` |
| `zones` | list of strings | Up to 256 unique entries, none empty | `[]` | The zones that a stage may tell apart. | `zones: [us-east-1a]` |
| `runtimes` | list of strings | Up to 64 unique entries, none empty | `[]` | The runtime families that a stage may tell apart. The older name `engines` is still read for one release. A spec that writes both is refused. | `runtimes: [vllm, sglang]` |

---

## index

`index` maps a model pattern to the settings of that model's prefix index.

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `kind` | string | `tree` or `hash` | `tree` | `tree` keeps radix trees of the prompts seen. `hash` keeps a record of sent prompt starts, keyed at `view.boundaries`, which then needs one entry at least. | `kind: hash` |
| `ttl_s` | integer | 1 or above | `180` | Under `hash`, how many seconds a placement lives in the gateway's map of placements. | `ttl_s: 300` |
| `max_size` | integer | 1 or above | `67108864` | A tree's size bound, summed over its workers. The unit is tokens, or for a text prompt its characters plus 1,024 for each tree node. For a record of sent prompt starts, divide it by the block size. | `max_size: 33554432` |
| `sweep_s` | integer | 1 or above | `120` | The seconds between sweeps. `4294967295` starts no sweep. | `sweep_s: 60` |

---

## signals

`signals` declares named values of a worker's load report, for stages to read as `signal.<name>`. A name is a lowercase letter, then lowercase letters, digits and `_`, 63 bytes at most.

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `unit` | string | 1 to 31 ASCII characters, no space | Required | The unit that the report must give for its value to count. | `unit: tokens` |
| `max_age_ms` | integer | 1 to 3599999 | Unset: no limit | The age past which a value counts as missing. | `max_age_ms: 15000` |
| `across_ranks` | string | `sum`, `max`, `min` or `mean` | `sum` | How one value is made for a worker that reports several ranks. | `across_ranks: max` |

Two names work with no change to a worker: `kv_tokens_used` and `kv_tokens_capacity`, in the unit `tokens`.

---

## plugins

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `failure` | string | `open` or `closed`. `closed` is refused for a scorer. | `open` | What the plugin's stage does when the plugin cannot answer. | `failure: closed`, refused today: see below |

A plugin stage runs as a WebAssembly component or a gRPC service that a Rust program loads in its own code. Neither the SMG gateway nor the controller loads a plugin, so both refuse a spec that names one.

---

## profiles

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `filter` | list | Each a filter name, or `has-room` with a rule | `[]` | The filters, in order. | `filter: [healthy, not-tried]` |
| `score` | list | Each a scorer name, or a name with its settings | `[]` | The scorers. Their combined score is the weighted average. | `score: [least-load: { weight: 3 }, least-requests]` |
| `pick` | string or map | One picker | Required | The picker: a name, or `best` or `best-with-temperature` with settings. | `pick: best` |
| `sent_ttl_ms` | integer | 1 or above | Unset: a send never expires by age | How long a send counts, in milliseconds. | `sent_ttl_ms: 30000` |
| `sent_report_delay_ms` | integer | 1 or above | Unset | A send counts in the `sent.` values until a load report covers it. This sets how long after the send a report must be measured to cover it, in milliseconds. | `sent_report_delay_ms: 500` |

The filters are `healthy`, `not-overloaded`, `has-capacity`, `has-room` and `not-tried`. [Routing Profiles](../concepts/grand-central/profiles.md) explains each filter, scorer and picker.

### `has-room` with a rule

`has-room` keeps a worker whose use is at most its capacity. Where no worker has room, it keeps every worker.

```yaml
filter:
  - healthy
  - has-room:
      used: { load.queued: 1, sent.requests: 1 }
      capacity_per_worker: 3
```

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `used` | map of value name to coefficient | One entry at least. No coefficient of 0. Each from -1e15 to 1e15. | Required | The worker's use: each named value times its coefficient, added up. |
| `capacity_per_worker` | number, or `signal.<name>` | A number above 0 | Required | A worker's capacity, in the units of `used`. |
| `headroom` | number | 0 to under 1 | `0` | The share of the capacity kept free. |

The value names of `used`, and of a load limit's `used`:

| Value name | What it reads |
|------------|---------------|
| `load.queued` | The requests queued in the worker's last load report. |
| `load.running` | The requests running in the worker's last load report. |
| `load.waiting_uncached_tokens` | The token work of the worker's queue, in the last load report. It is 0 where the engine reports a queue length alone. |
| `load.kv_usage_permille` | The KV cache in use, in thousandths. |
| `load.active_kv_permille` | The KV cache that running requests use, in thousandths. |
| `load.resident_tokens` | The context tokens of the worker's running requests, where its report counts them. |
| `sent.requests` | The requests sent to the worker since its last load report. Under an admission with a load limit, a request that ended is left out. |
| `sent.tokens` | The tokens of those requests. |
| `candidate.in_flight` | The requests that the gateway has in flight on the worker. |
| `request.prompt_tokens` | The prompt tokens of the request being placed. |
| `request.max_output_tokens` | The output tokens that the request asks for at most. |
| `signal.<name>` | A value that `signals` declares. |

A load limit that reads a `load.` value needs `view.max_report_age_ms`. A `has-room` rule takes one without it, and a load report then counts at any age. A rule that writes the old word `capacity` is refused, and the refusal names `capacity_per_worker`.

### Scorer settings

Every scorer has a `weight`: a number above 0, `1` by default. `least-requests`, `fewest-sessions` and `session-affinity` have no other setting. Today `session-affinity` gives every worker 0, because nothing in an SMG gateway or the stock controller marks a session's worker. A binding's [`sessions` rule](#bindings-sessions) keeps a session on one worker.

| Scorer | Field | Type | Allowed values | Default | What it does |
|--------|-------|------|----------------|---------|--------------|
| `least-load` | `kv_pressure_weight` | number | 0 or above | `0.15` | The weight of the penalty that grows as active KV use nears full. |
| `least-load` | `mean_prefill_tokens` | integer | 1 or above | `1024` | The token work assumed for a request whose count is unknown. |
| `least-load` | `default_throughput` | number | Above 0 | `2000` | The tokens a second assumed where no worker reports a rate. |
| `prefix-affinity` | `threshold` | number | 0 to 1 | `0.3` | A match from the record of sent prompt starts must cover more than this share of the request. A match from cache events counts at any length. |
| `prefix-affinity` | `decay` | number | 0 or above | `0`: off | How much a holder's waiting work lowers its match. |
| `prefix-affinity` | `temperature` | number | 0 or above | `0`: off | The temperature of a random pick among the workers that hold part of the prompt. |
| `prefix-affinity` | `source` | string | `index`, `predictor` or `merged` | `merged` | Which record it reads: cache events, sent prompt starts, or both. |
| `prefix-affinity` | `accounting_ttl_ms` | integer | 0 or above | `0`: off | How many milliseconds a sent prompt start counts for its worker before the worker reports it. |
| `prefix-affinity` | `spill.abs` | integer | 0 or above | `64` | The largest margin of the second spill limit, in requests. See [The spill limits](#the-spill-limits). |
| `prefix-affinity` | `spill.rel` | number | 1 or above | `1.5` | The first spill limit, as a multiple of the workers' average requests in flight. See [The spill limits](#the-spill-limits). |
| `prefix-affinity` | `spill.prefix_margin_tokens` | integer | 0 or above | `0` | Raises a holder's margin by one request for every this many tokens of its match. `0` does not count the match. |
| `prefix-affinity` | `spill.uncached_credit` | boolean | `true` or `false` | `false` | Whether a request sent to a holder adds only the unmatched part of its prompt to the sent tokens. |
| `kv-pressure` | `spread` | number | Above 0. 1 or above is off. | `1` | The KV-use spread above which load wins over cache affinity. |
| `kv-pressure` | `ceiling` | number | Above 0. 1 or above is off. | `1` | The KV use of the busiest worker at which load wins over cache affinity. |
| `warmup-slice` | `secs` | integer | 0 or above. 0 is off. | `60` | How many seconds after it joins a worker counts as young, unless its cache index grows by `blocks` blocks first. |
| `warmup-slice` | `share` | number | 0 to 1 | `0.25` | The share of misses offered to young or thin workers. See [Hits and misses](#hits-and-misses). |
| `warmup-slice` | `blocks` | integer | 0 or above | `1024` | The cache index growth that ends a worker's youth, in blocks. Also the median index size from which the thin rule applies. |
| `warmup-slice` | `thin_ratio` | number | 0 to 1. 0 leaves only the age rule. | `0.5` | The share of the median index size under which a worker is thin. |
| `warmup-slice` | `divert_every` | integer | 0 or above. 0 is off. | `8` | At most one hit in this many goes to a thin worker. |
| `warmup-slice` | `miss_share` | number | 0 to 1 | `0.3` | A request whose share held in a cache is this or less is a miss. See [Hits and misses](#hits-and-misses). |
| `bucket` | `abs_threshold` | integer | 0 or above | `64` | The gap in booked tokens between the most and the least booked worker. See [The bucket thresholds](#the-bucket-thresholds). |
| `bucket` | `rel_threshold` | number | 1 or above | `1.5` | The ratio of the most booked worker's tokens to the least booked worker's. See [The bucket thresholds](#the-bucket-thresholds). |
| `bucket` | `adjust_interval_s` | integer | 1 or above | `5` | The window in which booked tokens count, and how often the size ranges are checked, in seconds. |
| `consistent-hash` | `prefix_tokens` | integer | 1 or above | Unset | The depth, in tokens, at which a request with no routing key is keyed by its prompt. |
| `consistent-hash` | `bounded_load.factor` | number | 1 or above | `1.25` | The multiple of the workers' average requests in flight. See [The bounded-load rule](#the-bounded-load-rule). |
| `consistent-hash` | `bounded_load.abs_margin` | integer | 0 or above | `10` | The margin over the workers' average, in requests. See [The bounded-load rule](#the-bounded-load-rule). |
| `resident-work` | `request_tokens` | integer | 0 or above | Required | What one request adds to a worker's resident tokens. |
| `least-cost` | `terms` | map of value name to coefficient | One entry at least. No coefficient of 0. Each from -1e15 to 1e15. | Required | The values whose weighted sum is a worker's cost. It takes the value names of `has-room` except the two `request.` names. |
| `least-cost` | `margin` | number, or a map of `absolute` and `relative` | `absolute` 0 to 1e15, `relative` 0 to 1e6 | `0` | How far above the least cost a worker still ties for the top score. |
| `least-cost` | `unreported` | `missing-as-zero`, or `over-least` with `request_cost` | `request_cost` 0 to 1e15 | Unset | What a worker costs when a value is missing. Required for terms that read a load report or a signal. |

Example: `score: [least-load: { weight: 3, kv_pressure_weight: 0.3 }]`.

#### The spill limits

`prefix-affinity` favors the workers whose cache holds the longest start of the prompt. It stops favoring such a worker when that worker's requests in flight are above two limits:

- The first limit is `spill.rel` times the workers' average requests in flight.
- The second limit is that average plus a margin. The margin is twice the square root of the average, rounded up, at least 4 and at most `spill.abs`.

At an average of 16 requests in flight, both limits are 24 under the defaults. Above both, load decides where the request goes. [Routing Profiles](../concepts/grand-central/profiles.md#cache-scorers) explains this with the other cache scorers.

#### Hits and misses

`warmup-slice` sorts each request as a hit or a miss. A **miss** is a request whose share held in a cache is `miss_share` or less. A request whose longest match is 4 blocks or fewer, and under half the prompt, is a miss too. Every other request is a **hit**.

Young and thin workers get `share` of the misses. A thin worker also gets at most one hit in `divert_every`.

#### The bucket thresholds

`bucket` books each prompt's tokens to the worker that it went to, over the last `adjust_interval_s` seconds. A request normally goes to the worker whose range of sizes holds its prompt. It goes to the least booked worker instead when both of these are true:

- The most booked worker has more than `abs_threshold` tokens over the least booked worker.
- The most booked worker has more than `rel_threshold` times the least booked worker's tokens.

#### The bounded-load rule

A **hash ring** gives each routing key an owner worker, then a fixed order of next workers. With a `bounded_load` block, `consistent-hash` passes over a key's owner when the owner's requests in flight are above two limits. The limits are `factor` times the workers' average, and that average plus `abs_margin`.

The request then has no owner, and the profile's next scorer places it: under the `prefix_hash` preset, `least-requests`. The ring's next worker takes a key only where its owner is down or was already tried.

### Picker settings

| Picker | Field | Type | Allowed values | Default | What it does |
|--------|-------|------|----------------|---------|--------------|
| `best` | `sample` | integer | 1 to 64 | Required when the map is written | Scores a random sample of this many workers. The sample is used only when the pool has at least 16 workers, and more than twice the sample size. |
| `best-with-temperature` | `temperature` | number | 0 or above | Required | The temperature of a random pick by score. `0` picks as `best` does. |

Example: `pick: { best-with-temperature: { temperature: 0.5 } }`.

---

## admissions

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `load_limits` | list of load limits | At most 4. Only with a `scheduler`. | `[]` | The limits on the workers' load. While one is crossed, the queue holds requests. | See below |
| `scheduler` | map | Only with a load limit | Unset. Required with a load limit. | The queue that holds requests while a load limit is full. | See below |
| `share` | number | Above 0, at most 1 | `1` | The part of each load limit's room and each rate limit's budget that one gateway uses. Set it to one over the number of gateways. A controller ignores it, but each gateway uses it for the requests that it decides by itself. | `share: 0.5` |
| `rate_limits` | list of rate limits | At most 4 | `[]` | Budgets of requests or tokens a minute. | See below |

An admission that a binding names is on. One that no binding names is checked for its shape and does nothing. An admission that a binding names must have a load limit or a rate limit.

### admissions.NAME.load_limits

```yaml
load_limits:
  - used: { load.queued: 1, sent.requests: 1 }
    capacity_per_worker: 4
    reopen: 0.9
```

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `pool` | string | A side of the plan of each binding that names the admission: `single`, `prefill`, `decode` or `encode` | `single` | The side whose workers the load limit reads. |
| `used` | map of value name to coefficient | One entry at least. No coefficient of 0. One load limit at least reads a `sent.` value. | Required | The pool's use. For each worker, each named value times its coefficient is added up. Those sums are then added up over the pool's workers. |
| `capacity_per_worker` | number, or `signal.<name>` | A number above 0 | Required | One worker's capacity, in the units of `used`. |
| `headroom` | number | 0 to under 1 | `0` | The share of the capacity kept free. The ceiling is `(1 - headroom) × capacity_per_worker`, summed over the workers. |
| `reopen` | number | Above 0, at most 1 | `0.9` | The share of the ceiling at which a crossed load limit clears. |

One more value name is a load limit's own: `sent.uncached_tokens`, the sent tokens less what the worker holds of them. A load limit of the `single` side takes it. A load limit of the `prefill` or `decode` side takes it in the gateway, where only `pd-pair` and `epd` bindings name the admission. A load limit of the `encode` side refuses every `sent.` value.

### admissions.NAME.scheduler

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `mode` | string | `count-only` or `enforce` | `count-only` | `enforce` holds requests. `count-only` holds none and counts what it would hold. | `mode: enforce` |
| `retry_after_s` | map of `min` and `max` | Each 1 to 65535, `min` at most `max` | Required | The range in seconds from which a refusal's `Retry-After` is drawn. | `retry_after_s: { min: 10, max: 30 }` |
| `size` | integer | 1 to 65535 | The sum of the queues' sizes, 65535 at most | The most requests held at one time over all queues: in one gateway, or at a controller for all its gateways. | `size: 500` |
| `queues` | list of queues | 1 to 4 | Required | The queues, each for a range of priority bands. | See below |

A gateway refuses `mode: enforce` while `--priority-scheduler-enabled` is on.

### admissions.NAME.scheduler.queues

```yaml
queues:
  - priority: { min: 0, max: 100 }
    size: 300
    timeout_ms: 30000
    starvation_threshold_ms: 10000
    order: first-fit
    can_preempt: true
  - priority: { max: -1 }
    size: 100
    timeout_ms: 600000
```

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `priority` | map of `min` and `max` | Signed 32-bit integers, both inclusive. No band in two queues, and no band left out between two queues. | Every band | The priority bands that wait in the queue. |
| `size` | integer | 1 to 65535, at most the scheduler's `size` where one is written | Required | The most requests of the queue's bands held at one time. |
| `timeout_ms` | integer | 1 to 3599999 | Required | The longest that a request of the queue waits, in milliseconds. |
| `reserved_share` | number | 0 to under 1. The shares of a scheduler sum under 1. Above 0 only where another queue's band is below the queue. | `0` | The share of every load limit's ceiling that the bands below the queue leave free, except for a starved request. |
| `starvation_threshold_ms` | integer | 1 to under the queue's `timeout_ms` | Unset: no ageing | The age at which the queue's first request is starved. It is then tried ahead of every higher band, against each load limit's whole ceiling. |
| `order` | string | `fifo`, `first-fit`, `best-fit`, `smallest-first` or `tenant-fair`. Each but `fifo` needs `starvation_threshold_ms`. | `fifo` | Which waiting request of a band goes next. [Queue orders](../concepts/grand-central/admission.md#queue-orders) explains each order. |
| `can_preempt` | boolean | `true` only where another queue's band is below the queue | `false` | Whether a request of the queue that would wait puts out one sent request of a lower band, before that request's first data frame. |

### admissions.NAME.rate_limits

```yaml
rate_limits:
  - by: tenant
    requests_per_minute: 600
    tokens_per_minute: 2000000
    burst_s: 10
    mode: enforce
```

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `by` | string | `tenant` or `admission` | `tenant` | `tenant` keeps a budget for each caller. `admission` keeps one budget for all requests of the bindings that name the admission. |
| `requests_per_minute` | integer | 1 to 4294967295 | Unset: no budget | The budget in requests a minute. |
| `tokens_per_minute` | integer | 1 to 4294967295 | Unset: no budget | The budget in tokens of every kind together a minute. |
| `uncached_tokens_per_minute` | integer | 1 to 4294967295 | Unset: no budget of its own | The budget in uncached prompt tokens a minute: the part of a prompt that the worker computes. |
| `cached_tokens_per_minute` | integer | 1 to 4294967295 | Unset: no budget of its own | The budget in cached prompt tokens a minute: the part that the worker takes from its cache. |
| `output_tokens_per_minute` | integer | 1 to 4294967295 | Unset: no budget of its own | The budget in answer tokens a minute. |
| `burst_s` | integer | 1 to 60 | `60` | The seconds of each amount that a full bucket holds. |
| `mode` | string | `count-only` or `enforce` | `count-only` | `enforce` refuses a request over a budget. `count-only` refuses nothing and counts. |

A limit sets one amount at least. A spec refuses `mode: enforce` where an amount times the admission's `share` is under 1, because the limit would refuse every request.

### Old admission fields that are refused

An older spec writes some fields that have left this block. Each is refused at its path, and the refusal names where the field went. These words are still recognized for one release.

| Old field | Write it now as |
|-----------|-----------------|
| `admissions.NAME.enabled` | Leave it out. An admission is on where a binding names it. |
| `admissions.NAME.mode` | `scheduler.mode` |
| `admissions.NAME.priority` | Each queue's own `priority` |
| `admissions.NAME.queue_size` | A queue's `size`. Where the admission wrote no `priority`, that queue writes `priority: { max: -1 }`. |
| `admissions.NAME.queue_timeout_ms` | That queue's `timeout_ms` |
| `admissions.NAME.retry_after_s` | `scheduler.retry_after_s` |
| `admissions.NAME.bands` | `scheduler.queues` |
| `admissions.NAME.load_limits[].capacity` | `capacity_per_worker` |

---

## tenants

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `max_priority` | integer | A signed 32-bit integer | Unset: no bound | The caller's highest priority band. A request of the caller in a higher band is lowered to it. | `"auth:batch": { max_priority: -100 }` |

A key is a tenant key, such as `auth:batch`. The key `"*"` means every request that no key names, including a request with no tenant.

---

## plans

`plans.pd-pair` holds the settings of a prefill-decode pair.

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `pairing` | string | `off`, `lenient` or `strict` | `lenient` | How strictly a prefill worker pairs with a decode worker. See the list below. In a gateway that runs alone, an edit that changes it is refused: it takes a restart. Under a controller, the gateway pairs by each spec that the controller pushes. | `pairing: strict` |
| `decode` | string | `with-prefill` or `after-prefill` | `with-prefill` | When the decode worker is picked: with the prefill, or again once the prefill has answered. | `decode: after-prefill` |

The three `pairing` values:

- `off` skips the checks of the KV handoff between the two workers.
- `lenient` refuses a pair whose two workers are known to differ.
- `strict` also refuses a pair where a runtime, a transport or another fact is missing on one side, or where both sides state different versions.

---

## bindings

```yaml
bindings:
  - match: { model: "chat-*", prompt_tokens: { min: 4096 } }
    profile: long
    admission: shared
  - match: { model: "*" }
    profile: short
```

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `match` | map | See [match](#bindings-match) | `{ model: "*" }` | Which requests the binding takes. |
| `profile` | string | A profile's name | Unset | The profile of a `single` decision. |
| `plan` | string | `single`, `pd-pair` or `epd` | `single` | How many workers one decision picks: one, a prefill-decode pair, or a pair plus encode workers. |
| `profiles` | map of side to profile name | `single`, or every side of the plan: `prefill` and `decode` under `pd-pair`, and `encode`, `prefill` and `decode` under `epd` | Empty | The profile of each side, as in `profiles: { prefill: p, decode: d }`. |
| `overload` | map | See [overload](#bindings-overload) | Unset | The binding's settings for the overload check. |
| `routing_key` | map | See [routing_key](#bindings-routing_key) | Unset | Where the binding's requests take their routing key from. |
| `sessions` | map | See [sessions](#bindings-sessions) | Unset | The rule that keeps a session's requests on one worker. |
| `shadow` | string, or a map of side to profile name | A profile that no binding uses live | Unset | A second profile that decides beside the live one, and is only counted. |
| `canary` | map | See [canary](#bindings-canary) | Unset | A second profile that decides a share of the requests. |
| `override` | string | `allowed` or `locked` | `locked` | Whether a request is allowed to name its profile in the `x-smg-policy-profile` header. |
| `admission` | string, or `{ enabled: false }` | An admission's name | Unset | The admission of the binding's requests. `{ enabled: false }` names no admission, as leaving the field out does. |

### bindings match

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `model` | string | An exact id, `prefix*`, `*suffix` or `*` | `*` | The request's model id, after any model alias. |
| `phase` | list of strings | `single`, `prefill`, `decode`, `encode` | `[]`: every phase | The kinds of worker decision that the binding covers. |
| `tenant` | string | One of the four tenant key forms: `auth:`, `header:`, `ip:` or `anonymous` | Unset | The caller. A `header:` key needs `--trust-tenant-header`. |
| `priority` | map of `min` and `max` | Signed 32-bit integers. The range must hold one of the bands 200, 100, 0 or -100. | Unset | The request's priority band, as a closed range. |
| `header.name` | string | Lowercase, and listed in `view.headers` | Required in `header` | A request header. |
| `header.values` | list of strings | Unique | `[]`: present is enough | The values that match. |
| `prompt_tokens` | map of `min` and `max` | 0 to 4294967295 | Unset | The prompt size, as a closed range. |
| `uncached_tokens` | map of `min` and `max` | 0 to 4294967295 | Unset | The estimated prompt tokens that no worker holds, as a closed range. A controller takes it only on a `single` binding whose `override` is `locked`. |
| `labels` | list of strings | Unique, each listed in `view.labels` | `[]`: no limit | Worker labels. The binding's requests go only to workers that carry all of them. |

### bindings overload

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `enabled` | boolean | `true` or `false` | `true` | Whether the gateway's overload thresholds keep a worker out at all. In a gateway that runs alone, an edit that changes it is refused: it takes a restart. |
| `shed_when_all_vetoed` | boolean | `true` or `false` | `false` | Whether to refuse with `503` when every usable worker is overloaded, instead of sending the request to one of them. |
| `waiting_requests`, `token_usage` | null | A number is refused | Unset | Kept so that a number written here is refused. The thresholds are the gateway's flags `--worker-overload-waiting-requests` and `--worker-overload-token-usage`. |

All bindings of a gateway's spec must agree on `enabled` and on `shed_when_all_vetoed`.

### bindings routing_key

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `sources` | list | 1 to 8 plain entries, plus up to 4 `client` and 1 `target` entry, 13 at most | Required | The places to read the key from, in order. The first with a value is the key. |
| `sources[].header` | string | Lowercase. Credential headers are refused. | Unset | A request header to read. |
| `sources[].rid` | boolean | `true` or `false` | `false` | `true` reads the request's own id. |
| `sources[].max_bytes` | integer | 1 to 8192 | `128` | The longest value the source accepts, in bytes. |
| `sources[].client` | boolean | `true` or `false` | `false` | The header tells one client from another, not one session. |
| `sources[].target` | boolean | `true` or `false` | `false` | The header picks one worker by its number among the workers that serve the request, and gives no key. |
| `strip_lineage` | boolean | `true` or `false` | `false` | Whether to cut the turn and retry suffixes off a key, so that `conv_t2_r1` is keyed as `conv`. |

Example: `routing_key: { sources: [{ header: x-smg-routing-key }] }`.

### bindings sessions

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `sticky_header` | string | Lowercase, listed in `view.headers` | Required without `routing_key` | The header whose value is the session key. |
| `headers` | list of strings | Unique, each listed in `view.headers` | `[]`: the sticky header alone | The headers read in order for the key. |
| `ttl_s` | integer | 1 or above. `4294967295` keeps a key for ever. | `14400` | How many seconds an idle key stays pinned. |
| `sweep_s` | integer | 1 or above | `120` | The seconds between sweeps of idle keys. |
| `assignment` | string | `delegate`, `random`, `min_load` or `min_group` | `delegate` | How a new key finds its worker. `delegate`: the profile decides, except that under the `manual` picker it takes the fewest requests in flight. `random`: a random worker. `min_load`: the fewest requests in flight. `min_group`: the fewest active sessions. |
| `inflight_cap` | integer | 1 to 65535. `65535` is no cap. | `2` | How many requests of one key a worker has in flight before the next one is placed again. |
| `issue_session_id` | boolean | `true` or `false` | `false` | Whether a request that carries no key is given one. The gateway refuses this where the id would return under `x-request-id`. |
| `recovery` | string | `original` or `latest` | `original` | A key keeps up to two pins: two workers on record for it. This says which leads once both are usable again: `original`, the older, or `latest`, the newer. |
| `rule_placed` | string | `told` or `untold` | `told` | Whether the profile's stages are told of a request that the rule placed without asking the profile. The gateway's sticky sessions use `untold`. |
| `sides` | list of strings | `prefill`, `decode` or both, each once | Unset: both sides | The sides of a pair that the rule covers. |

Example: `sessions: { sticky_header: x-session-id, ttl_s: 3600 }`.

### bindings canary

| Field | Type | Allowed values | Default | What it does |
|-------|------|----------------|---------|--------------|
| `profile` | string | A profile's name | Empty | The canary's profile under the `single` plan. |
| `profiles` | map of side to profile name | Sides of the binding's plan, or `single` | Empty | The canary's profiles by side. A `pd-pair` or `epd` binding names its canary this way. |
| `percent` | integer | 1 to 100 | Unset | The share of routing keys, and of requests with no key, that the canary decides. |
| `tenants` | list of strings | Unique tenant keys | `[]` | The callers whose requests the canary decides. |
| `header.name`, `header.values` | as in `match.header` | | Unset | A request header that selects the canary. |

A canary sets exactly one of `percent`, `tenants` and `header`. Example: `canary: { profile: next, percent: 5 }`.

---

## explain

| Field | Type | Allowed values | Default | What it does | Example |
|-------|------|----------------|---------|--------------|---------|
| `sample` | integer | 0 or above | `0`: none | Keeps every Nth decision for `/policy/explain/{request_id}`. An edit cannot turn it on while the gateway runs. | `sample: 1` |

---

## What is not built in this release

- A plugin loaded by the SMG gateway or the controller.
- A `sent.` value in a load limit of the `encode` side.
- An `overload` block chosen by the request. This one is not planned.
- Under a controller: `match.uncached_tokens` on a `pd-pair` or `epd` binding, and `sent.uncached_tokens` on the `prefill` or `decode` side.

[Run Modes](../concepts/grand-central/run-modes.md#what-remote-mode-cannot-do-yet) lists the other limits of remote mode.

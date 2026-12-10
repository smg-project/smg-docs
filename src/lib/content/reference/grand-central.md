---
title: Grand Central Gateway Reference
---

# Grand Central Gateway Reference

This page lists what the SMG gateway offers for Grand Central: its flags, the answers a client receives, the log lines and the metrics. It is a page to look things up.

For what Grand Central is, read [Grand Central Overview](../concepts/grand-central/overview.md). The fields of a policy spec are in the [Grand Central Policy Spec Reference](grand-central-policy-spec.md). The standalone controller has its own page: [Grand Central Controller Reference](grand-central-controller.md).

A **policy spec** is the YAML or JSON file of rules that Grand Central reads. Older pages of this site call it the policy document.

---

## Flags

| Flag | Default | What it does | Example |
|------|---------|--------------|---------|
| `--grand-central on\|off` | `off` | Whether Grand Central chooses the workers, for the whole gateway. `--policy-controller` is a second spelling of the same flag. | `--grand-central on` |
| `--policy-spec FILE` | Unset | Runs this spec in place of the one the routing flags mean. It needs `--grand-central on`. A file whose name ends in `.json` is read as JSON, any other as YAML. A relative path is read from the folder you start the gateway in. | `--policy-spec policy.yaml` |
| `--print-policy-spec` | Off | Prints the spec that the routing flags mean, as YAML, and exits. It starts nothing, opens no port and reads no file. It needs no `--grand-central on`. It is refused beside `--policy-spec`. | `--policy round_robin --print-policy-spec` |
| `--check-policy-spec` | Off | Checks the file of `--policy-spec` as a start-up would, prints one line, and exits. It needs `--policy-spec`, and is refused beside `--print-policy-spec`. | `--policy-spec policy.yaml --check-policy-spec` |
| `--grand-central-address HOST:PORT` | Unset | Puts the gateway under a controller: remote mode, a preview in this release. It needs `--grand-central on`, and runs on Linux and macOS alone. | `--grand-central-address 127.0.0.1:30100` |
| `--grand-central-ca-cert-path PATH` | Unset | Connects to the controller over TLS, and trusts only this PEM root certificate. It needs `--grand-central-address`. | `--grand-central-ca-cert-path /etc/smg/ca.crt` |

### `--check-policy-spec` results

| Result | Output | Exit code |
|--------|--------|-----------|
| The gateway would accept the spec at start-up. | `Grand Central: the policy spec FILE passes this gateway's checks` on stdout | 0 |
| The gateway would refuse the spec. | The same `Error:` line that a refused start prints, on stderr | 1 |
| The command line itself is refused. | The command line's error | 2 |

A warning that a start logs while it checks the spec is printed on stderr as a `WARNING:` row. It does not change the exit code. Keep the rest of your start line as it is, because some checks read other flags. For example, a spec with a queue in `enforce` mode is refused beside `--priority-scheduler-enabled`.

### `--print-policy-spec` results

`--print-policy-spec` reads the routing flags, the discovery flags and the tenant header's name, and checks them as a start-up does. It reads no file and needs no secret or key. A Consul address and the Consul environment are resolved only at a real start.

| Case | Output | Exit code |
|------|--------|-----------|
| The flags make a spec that the gateway accepts. | The spec, as YAML, on stdout | 0 |
| A flag has a value of the wrong form. | The command line's error, and no spec | 2 |
| A flag sets something that no spec can say. | One sentence on stderr, after `error: `, and no spec | 1 |
| The spec is made, and the gateway's check refuses it. | The spec in full on stdout, and the refusal in one sentence on stderr, after `error: ` | 1 |

The printed spec is a valid spec file to start your own from:

```bash
smg --policy least_load --print-policy-spec > routing.yaml
```

### Flags that the spec replaces

With `--policy-spec`, the spec replaces 43 routing flags. The gateway binary refuses each one beside `--policy-spec`, and names it, even at its default value. The Python launcher differs, as [the launcher table](#the-python-launcher-and-the-helm-chart) says. These are all 43:

- The policy names: `--policy`, `--prefill-policy`, `--decode-policy` and `--encode-policy`.
- The cache and balance settings: `--cache-threshold`, `--balance-abs-threshold`, `--balance-rel-threshold`, `--balance-prefix-margin-tokens`, `--balance-uncached-credit`, `--balance-token-usage-threshold`, `--overload-token-usage-threshold`, `--overlap-decay`, `--selection-temperature`, `--selection-policy`, `--selection-accounting-ttl-ms`, `--eviction-interval`, `--max-tree-size`, `--block-size`, `--cache-boundaries`, `--cache-index` and `--cache-ttl-secs`.
- The warm-up settings: `--worker-warmup-secs`, `--worker-warmup-share`, `--worker-warmup-blocks`, `--worker-warmup-thin-ratio` and `--worker-warmup-divert-every`.
- The `bucket` setting: `--bucket-adjust-interval-secs`.
- The `prefix_hash` settings: `--prefix-token-count`, `--prefix-hash-load-factor` and `--prefix-hash-balance-abs-threshold`.
- The `least_load` and `power_of_two` settings: `--least-load-kv-pressure-weight`, `--least-load-default-throughput`, `--least-load-mean-prefill-tokens` and `--power-of-two-load-metric`.
- The session settings: `--routing-key-override`, `--max-idle-secs` and `--assignment-mode`.
- The overload switch, `--worker-overload-protection` and `--disable-worker-overload-protection`, and the shed flag, `--worker-overload-shed`.
- The prefill-decode and data-parallel settings: `--pd-pairing-mode`, `--grouped-dp-sticky` and `--dp-minimum-tokens-scheduler`.

A flag's other names are refused too, such as `--cache-match-threshold` for `--cache-threshold`, and `--sticky-sessions` for `--routing-key-override`.

The binary refuses such a flag with exit code 2:

```text
error: the argument '--policy <POLICY>' cannot be used with '--policy-spec <FILE>'
```

These routing flags stay on the line beside a spec: `--dp-aware`, `--routing-key-headers`, `--enable-igw`, and the two overload thresholds, `--worker-overload-waiting-requests` (default 8) and `--worker-overload-token-usage` (default 0.8).

### The Python launcher and the Helm chart

| Where | What it takes |
|-------|---------------|
| Python launcher (`pip install smg`, and the gateway image's entrypoint) | `--grand-central`, `--policy-spec`, `--grand-central-address` and `--grand-central-ca-cert-path`, under the same names. It has no `--print-policy-spec` and no `--check-policy-spec`. It refuses a replaced setting only when the setting is not at its default value. |
| Helm chart, `router.grandCentralAddress` | A controller's address. The chart then passes `--grand-central on` and `--grand-central-address`. |
| Helm chart, `router.grandCentralCaCert` | `existingSecret` and `secretKey` name a Secret that holds the controller's root certificate. The chart mounts it at `/etc/smg/grand-central-ca/ca.crt` and passes `--grand-central-ca-cert-path`. |
| Helm chart, `router.extraArgs` | Extra flags. The chart always passes `--policy`, so a `--policy-spec` given here is refused. |

[Python Launcher Differences](configuration.md#python-launcher-differences) lists the launcher's other differences.

### What the gateway refuses at start-up

The gateway checks the spec before it serves a request, and names the field at fault. Among the specs it refuses:

| What the spec holds | Why |
|---------------------|-----|
| Bindings that differ on `overload.enabled` or `overload.shed_when_all_vetoed` | The gateway builds its workers with one set of overload thresholds, and reads one shed setting. |
| A `match.tenant` that is not of the form `auth:`, `header:`, `ip:` or `anonymous` | No request has another form. |
| A `header:` tenant while `--trust-tenant-header` is off | No request has that form then. |
| A `match.priority` range that holds none of the bands 200, 100, 0 and -100 | No request states a band in such a range. The check reads the four bands alone. So it also refuses a range that only a `tenants` entry's `max_priority` reaches. |
| A queue in `enforce` mode beside `--priority-scheduler-enabled` | Only one of the two holds requests. |
| A profile whose name begins with `audit/` | A controller keeps that prefix for its own profiles. |
| A plugin stage | Neither the gateway nor the controller loads a plugin. |

The gateway starts with a spec that binds no plan for some of its requests. It says so in one warning, and answers each such request `501` with the code `no_policy_plan_for_model`.

Beside `--grand-central-address`, the gateway refuses `--grand-central off`, its own worker URLs (`--worker-urls`, `--encode`, `--prefill`, `--decode`), `--service-discovery`, `--discovery-provider`, `--enable-mesh`, and a system other than Linux or macOS.

### Other gateway settings under Grand Central

| Setting | Under Grand Central |
|---------|---------------------|
| `--dp-minimum-tokens-scheduler` | Refused whenever Grand Central is on. That flag picks an engine's data-parallel rank by its token count. Under Grand Central, each rank is a worker that the profile can choose, so no separate rank choice is left. |
| `--routing-key-override` | It turns on [sticky sessions](../concepts/routing/sticky-sessions.md): the requests that share a routing key stay on one worker. With no spec file, Grand Central writes this as a `sessions` rule on each binding. Under `manual` and `consistent_hashing` it writes no rule, because those policies place a request by its key already. There the flag adds the request's own id as a key source, right after the routing-key headers. On a prefill-decode gateway, the rule keeps the prefill side and the decode side each on its own worker, and never covers an encode side. A side under `consistent_hashing` is left to its ring, and the rule covers the other side alone. With that policy on both sides, no rule is written for the pair. A gateway with `manual` on one side and sticky sessions on the other is refused at start-up. |
| `--grouped-dp-sticky` | Refused beside `--policy-spec`. With no spec file, the pin runs after Grand Central's decision, on the worker that the decision names. |
| A worker's `policy` label | With no spec file, the label still sets the policy of its model's single requests, those that one worker answers alone. The gateway adds a profile and a binding for that model, and puts the new spec in force. Beside `--policy-spec`, the `policy` label is not read. |
| `--backend openai`, `anthropic` or `gemini` without `--enable-igw` | Grand Central does not start, and the gateway says so in one log line. A `--policy-spec` there is refused, because no routing policy places those requests. |
| The tenant header, `--tenant-header-name` | A spec cannot read it. A spec whose `view.headers` names it is refused. Match the caller with `match.tenant` and a `header:` key instead. |
| The overload thresholds | In a gateway alone, they stay the gateway's flags, set on each worker as it registers. Under a controller, they are the controller's flags, under the same names. The spec carries only the on and off switch, `overload.enabled`, and the shed choice, `overload.shed_when_all_vetoed`. |

In a gateway alone, some things stay the gateway's own, as under the built-in policies. These are the worker pools and their registration, service discovery, health checks and load polling. Retries and circuit breakers stay too.

Under a controller, the controller holds the worker list, checks the workers' health and polls their load. It takes the two overload thresholds as its own flags, under the same names. The gateway keeps its retries and its circuit breakers.

So does a prefill-decode gateway's [prefill queue](../concepts/routing/pd-disaggregation.md#prefill-admission-queue), set by `--prefill-max-inflight-requests-per-worker`. That queue is not a spec's admission.

Under a prefill-decode plan, `plans.pd-pair.decode: with-prefill`, the default, picks both sides in one decision. `after-prefill` picks both sides first, and picks the decode a second time once the prefill has answered. If the second pick names no decode, the route sends the first one. A route that sends both sides at once keeps the first decision's decode.

An EPD request that carries media is placed by Grand Central too, under the spec's `epd` plan. Under a spec that binds the model no plan with an encode side, such a request is refused with `501` and the code `no_policy_plan_for_model`.

When Grand Central places no worker for such a request, the gateway falls back to the built-in encode selection. A problem that this selection finds fails the request with the same error as without Grand Central. Otherwise Grand Central decides once more, over the pairs that the selection allows.

If that places nobody either, the request is refused. The gateway asks for the pair alone once more, only to name the fault. If that ask fails, its error is the answer. Otherwise the gateway releases the pair, and answers `503` while the model's workers are still registered.

---

## What a client receives

With Grand Central on, the gateway answers these refusals. Each one carries its code in the JSON error body. All but the two `409` answers carry it in the `X-SMG-Error-Code` header too.

| Status | Code | When | Extra headers |
|--------|------|------|---------------|
| `400` | `unknown_policy_profile` | The request's `x-smg-policy-profile` header names a profile that its binding cannot use. | None |
| `409` | `WORKER_CONTROLLER_OWNED` | A caller adds, changes or removes a worker on a gateway under a controller. | None |
| `409` | `LOADS_CONTROLLER_OWNED` | A caller reads `/loads` or `/get_loads` on a gateway under a controller. | None |
| `429` | `policy_rate_limit_exceeded` | A rate limit of the spec refused the request. | `Retry-After`, the seconds until the budget has room. Absent when the request asks for more than the limit's whole amount for one minute. Where a gateway counts the request itself under a `share` below 1, the bound is that share of the amount. A controller reads no `share`. |
| `429` | `policy_hold_full` | The queue that the request would wait in is full, or the scheduler is full for all its queues together. | `Retry-After`, drawn from the scheduler's `retry_after_s`. Under a controller, a gateway that already keeps as many held requests as `--max-concurrent-requests` allows answers this code with `Retry-After: 1`. |
| `429` | `policy_hold_timeout` | A held request waited longer than its queue's `timeout_ms`. | `Retry-After`, drawn from `retry_after_s` |
| `500` | `grand_central_decision_failed` | Grand Central could not decide the request. This is a fault of the gateway, not a state of its workers. | None |
| `501` | `no_policy_plan_for_model` | No binding matches the request, or the first that matches has a plan that does not cover it. | None |
| `503` | `no_available_workers` | No worker can take the request. | `Retry-After: 1` |
| `503` | `worker_overload_protection_shed` | Every usable worker is overloaded, and the binding sets `overload.shed_when_all_vetoed: true`. With that setting on every binding, a request whose chosen worker became overloaded before the send gets the same answer. A prefill-decode request over gRPC gets it under any setting, when its decode worker frees no room in time. | `Retry-After` |
| `503` | `policy_preempted` | A request of a queue with `can_preempt` put this sent request out, before the head of its answer. | `X-SMG-Preempted: true`, `Retry-After: 1` |
| `200`, already sent | None | The same, after the answer's `200` head went out. The stream ends with no data, and no header marks it. | None |
| `503` | `server_shutting_down` | The gateway shuts down while the request waits in a queue, or the request arrives then and would wait. | `Retry-After`, drawn from `retry_after_s` |

The gateway does not retry a spec's refusal on another worker. Some answers come from other parts of the gateway, with Grand Central on or off:

- The gateway's own tenant rate limiter answers `429` with the code `tenant_rate_limit_exceeded`.
- The gateway's own request queue answers `429` with `admission_queue_full`, and `503` with `admission_queue_timeout`.

---

## Log lines

| Line | When |
|------|------|
| `Grand Central decides in process, by the policy spec that the routing settings mean` | Start-up with `--grand-central on` and no spec file. |
| `Grand Central decides in process, by the policy spec FILE` | Start-up with `--policy-spec FILE`. |
| `Grand Central decides in remote mode: this gateway asks the controller at ADDRESS, and runs ... until that controller sends its own` | Start-up with `--grand-central-address`. |
| `the policy spec file is watched: an edit takes force with no restart` | Start-up of a gateway alone with a spec file. |
| `an edit of the policy spec file is in force` | A saved edit was accepted. The line carries the new `generation`. |
| `an edit of the policy spec file is refused: the spec in force stays` | A saved edit failed the check. The line ends with the reason. |
| `a pushed policy spec is in force` | A gateway under a controller accepted the controller's spec. |
| `a pushed policy spec is refused: the spec in force stays` | A gateway under a controller refused the controller's spec. |

A gateway alone checks its spec file once a second. An edit takes effect about two seconds after the file is written.

In a gateway alone, two fields need a restart: `plans.pd-pair.pairing` and a binding's `overload.enabled`. An edit that changes either one is refused. An edit cannot turn on `explain.sample` or `issue_session_id` while the spec in force has neither.

---

## Decision records

With `explain: { sample: N }` in the spec, the gateway keeps every Nth decision. `GET /policy/explain/{request_id}` returns the record of a request, by the id that its response's `x-request-id` header shows. It is an admin route. [Routing Decisions](api/admin.md#routing-decisions) describes the record, its fields and its `404` codes.

---

## Metrics

A gateway that runs Grand Central publishes these families on its metrics port, 29000 by default. A gateway on the built-in policies publishes none of them.

| Family | Labels | What it counts |
|--------|--------|----------------|
| `smg_policy_sheds_total` | `reason`, `name` | Refusals that Grand Central answered, by `reason` (see the list under this table). `name` is the stage or check that refused. |
| `smg_policy_spec_generation` | None | The number of the spec in force. |
| `smg_policy_spec_apply_total` | `result` | Specs put in force (`applied`) and refused (`rejected`). |
| `smg_policy_faults_total` | `kind` | Panics that Grand Central caught: `decision`, `event` or `upkeep`. |
| `smg_policy_shadow_decisions_total` | `binding`, `side`, `kind` | What each shadow profile said: `agreed`, `other-target`, `other-outcome` or `skipped`. |
| `smg_policy_tenant_priority_cut_total` | None | Requests whose band a spec's `tenants` section lowered. Shown only under a spec with that section. |
| `smg_policy_admission_requests_total` | `admission`, `band`, `result` | Requests of a queued band, by first answer: `passed`, `would-hold`, `held`, `full`, `band-full` or `closed`. |
| `smg_policy_admission_tickets_total` | `admission`, `band`, `end` | Waits that ended: `turn`, `aged`, `waited`, `closed`, `client` or `abandoned`. |
| `smg_policy_admission_held` | `admission` | Requests that wait now. |
| `smg_policy_admission_wait_seconds` | `admission` | How long each held request waited. A histogram. |
| `smg_policy_admission_load_limit_use_ratio` | `admission`, `model`, `load_limit` | A load limit's use divided by its ceiling. At 1 it is full. |
| `smg_policy_admission_load_limit_workers` | `admission`, `model`, `load_limit` | The workers a load limit counts. 0 means that it counts none. |
| `smg_policy_admission_preempted_total` | `admission`, `band`, `by_band` | Sent requests put out by a request of a higher band. |
| `smg_policy_admission_rate_limit_requests_total` | `admission`, `rate_limit`, `result`, `amount` | Requests by a rate limit's answer: `passed`, `refused`, `would-refuse`, `no-tenant` or `past-bound`. |
| `smg_policy_admission_rate_limit_counters` | `admission`, `rate_limit` | The budgets a rate limit holds now. |
| `smg_policy_admission_rate_limit_tokens_total` | `admission`, `rate_limit`, `kind` | Tokens of charged requests at their good ends: `uncached`, `cached` or `output`. |

`load_limit` and `rate_limit` are the limit's place in its list, from 0. No label names a tenant.

The five values of `smg_policy_sheds_total`'s `reason`:

| `reason` | When |
|----------|------|
| `saturated` | Every worker that could serve the request is over its overload thresholds, and the spec refuses such a request. |
| `flow-limit` | A queue or the whole scheduler is full, or a rate limit has no room for the request. |
| `no-endpoints` | The filters and checks left no worker for the request. |
| `policy-declined` | Grand Central refused the request by name, or the profile's picker took none of the workers left. |
| `deadline` | The request's time budget ran out before a decision. |

`smg_worker_selection_total{policy}` stays. Its `policy` label holds these names:

- Under a spec of your own: the name of the profile that picked the worker.
- Under the spec that matches your routing flags: the name of the policy that placed the request, or the side of a pair. For a pair's side, that is the side's policy, such as the `--prefill-policy` value.
- For a request that a controller placed, and each side of its pair: `controller`.
- For an encode worker: the encode side's policy name, under any spec.

Its `worker_type` label holds `prefill` and `decode` for a pair's two selections, whatever `policy` holds. `smg_routing_key_source_total` stays too. Under Grand Central it counts a request once for each side whose sessions rule read its key. It counts nothing for a request that a controller placed.

These families stop under Grand Central, because only the built-in policies write them:

- `smg_cache_aware_policy_branch_total`, `smg_manual_policy_branch_total`, `smg_consistent_hashing_policy_branch_total` and `smg_prefix_hash_policy_branch_total`.
- `smg_kv_index_lookup_seconds`, `smg_cache_aware_prefix_margin_held_total` and `smg_policy_inflight_reconciled_total`.

The shipped dashboard's panel "Cache-aware decisions by branch" reads one of them, and stays empty. The request, HTTP, worker health, cache-event and prefill-decode families keep their names. See the [Metrics Reference](metrics.md).

---

## What is not built in this release

- A plugin loaded by the gateway or the controller.
- TLS on the channel to a gRPC worker.
- A `sent.` value in a load limit of the `encode` side.
- Cache events from an engine that requires an API key.
- An `overload` block chosen by the request. This one is not planned.

[Run Modes](../concepts/grand-central/run-modes.md#what-remote-mode-cannot-do-yet) lists the limits of remote mode.

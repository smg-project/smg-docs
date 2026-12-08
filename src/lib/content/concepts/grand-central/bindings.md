---
title: Bindings
---

# Bindings

A binding is the rule in a policy spec that says which requests use which profile. This page explains how the gateway finds a request's binding, what a binding can match on, and how to try a new profile safely. Read [Grand Central Overview](overview.md) and [Routing Profiles](profiles.md) first. Every field is listed in the [Grand Central Policy Spec Reference](../../reference/grand-central-policy-spec.md#bindings).

---

## How does a request find its profile?

This spec sends long chat prompts to one profile and short ones to another:

```yaml
apiVersion: smg.policy/v1
profiles:
  long:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
  short:
    filter: [healthy, not-tried]
    pick: round-robin
bindings:
  - match: { model: "chat-*", prompt_tokens: { min: 4096 } }
    profile: long
  - match: { model: "chat-*" }
    profile: short
```

Here is what it does with four requests:

| Request | First binding that matches | Profile |
|---------|----------------------------|---------|
| `chat-small`, prompt of 5,000 tokens | The first | `long` |
| `chat-small`, prompt of exactly 4,096 tokens | The first, because both bounds are inclusive | `long` |
| `chat-small`, prompt of 300 tokens | The second | `short` |
| `embed-1`, any prompt | None | Refused |

Grand Central reads the bindings in order, and the first binding that matches on every field decides. It reads no later binding. So put the narrow bindings first and the wide ones last.

A request that no binding matches is refused with `501` and the code `no_policy_plan_for_model`. End the list with a binding of `model: "*"` if every model should be served.

A spec with one profile and no bindings sends every request to that profile, on a gateway whose requests each go to one worker. A prefill-decode gateway needs bindings, as [Plans](#plans-one-worker-or-a-pair) explains. A spec with more than one profile must have bindings.

---

## What can a binding match on?

A binding's `match` block takes these fields. A request must meet every field that the binding writes.

| Field | What it matches | Default |
|-------|-----------------|---------|
| `match.model` | The model id: an exact id, `prefix*`, `*suffix` or `*`. | `*` |
| `match.phase` | The kind of worker that the decision is for: `single`, `prefill`, `decode` or `encode`. | Every kind |
| `match.prompt_tokens` | A prompt size, from `min` to `max` tokens. | Every size |
| `match.uncached_tokens` | An estimate of the prompt's tokens that no worker holds in its cache, from `min` to `max`. | Every request |
| `match.header` | A request header, by name and, optionally, by value. | Every request |
| `match.tenant` | One caller, by the gateway's key for it. | Every caller |
| `match.priority` | A range of priority bands. | Every band |
| `match.labels` | Not a match on the request. It limits the workers, as [Keeping requests on labelled workers](#keeping-requests-on-labelled-workers) explains. | No limit |

### By prompt size

`prompt_tokens: { min: 4096 }` matches prompts of 4,096 tokens or more. A bound that you leave out is open.

The size is the count of the request's token ids. A request of text alone is sized at its text's bytes divided by four, rounded down. A request with no prompt has size 0.

A spec that matches on prompt size makes the gateway work out the size of every request.

### By a header

List the header under `view.headers` first, then match on it:

```yaml
apiVersion: smg.policy/v1
view:
  headers: [x-tier]
profiles:
  reserved:
    filter: [healthy, not-tried]
    pick: round-robin
  shared:
    filter: [healthy, not-tried]
    pick: round-robin
bindings:
  - match: { model: "*", header: { name: x-tier, values: [gold, silver] } }
    profile: reserved
  - match: { model: "*" }
    profile: shared
```

A request whose `x-tier` header is `gold` or `silver` uses `reserved`. Every other request uses `shared`.

- With `values`, the header must equal one of them, byte for byte.
- Without `values`, the header only has to be present. A header with an empty value counts as present.
- When a request sends the header twice, the first one is read.
- `view.headers` cannot list seven credential headers, `authorization`, `cookie` and `x-api-key` among them. The [spec reference](../../reference/grand-central-policy-spec.md#view) lists all seven.

### By caller and priority

A binding can match on who sent the request, with `match.tenant`, and on how urgent it is, with `match.priority`:

```yaml
apiVersion: smg.policy/v1
profiles:
  reserved:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
  rush:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
  shared:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
bindings:
  - match: { model: "chat-*", tenant: "auth:team-red" }
    profile: reserved
  - match: { model: "chat-*", priority: { min: 100 } }
    profile: rush
  - match: { model: "*" }
    profile: shared
```

Every `chat-` request of the caller `auth:team-red` uses `reserved`. Another caller's `chat-` request in band 100 or above uses `rush`. Every other request uses `shared`.

A **tenant** is one caller, as the gateway knows it. `match.tenant` names one tenant key, compared byte for byte. The key has one of four forms:

| Key | The caller |
|-----|------------|
| `auth:<id>` | A caller with a per-tenant API key (`--tenant-api-key`): that tenant's id. A caller with the shared `--api-key`: `auth:` followed by the key's SHA-256, in hex. |
| `header:<value>` | The value of the trusted tenant header. It needs `--trust-tenant-header`. The header's name is set by `--tenant-header-name`, and its default is `x-smg-tenant-id`. |
| `ip:<address>` | A caller known by its IP address alone. |
| `anonymous` | A caller that the gateway cannot identify. |

A tenant API key is written as `tenant_id:key`. So a caller whose key was given as `--tenant-api-key team-red:KEY` is `auth:team-red`.

A **priority band** is a number for how urgent a request is. The client chooses its class with the `x-smg-priority` header. The gateway then caps that class at the highest class that the caller is allowed:

| Class | Band |
|-------|------|
| `bulk` | -100 |
| `default` | 0 |
| `interactive` | 100 |
| `system` | 200 |

A request with no `x-smg-priority` header is in band 0. Each caller's highest class comes from the [priority scheduler's settings](../../reference/priority-scheduler.md#tenant-clamp). It is `default` unless you raise it.

So by default no request is above band 0, and `priority: { min: 100 }` matches nothing until you raise a caller's cap. The gateway reads these settings whether the priority scheduler is on or off.

The gateway refuses three values, at start-up and in a spec that a controller sends. Each refusal names the field's path, its value and the reason:

- A `match.tenant` in none of the four forms. A bare id without its prefix could never match a request.
- A `header:` key while `--trust-tenant-header` is off. No request has that form then.
- A `match.priority` range that holds none of the four bands. No request states a band in such a range. A spec's [`tenants`](../../reference/grand-central-policy-spec.md#tenants) section can lower a caller's band to a number between them, but the check reads the four bands alone. So it also refuses a range that only such a lowered band reaches.

A canary's `tenants` list is held to the first two rules too.

The caller's identity stays inside the gateway. Grand Central compares a tenant by a 64-bit fingerprint of its key, never by its text. A request whose route finds no caller has no tenant and is in band 0.

---

## Keeping requests on labelled workers

A worker's **labels** are the `key=value` pairs that it registers with, in the `labels` map of its [worker spec](../../getting-started/multiple-workers.md#worker-configuration-options). A binding can hold its requests to the workers that carry certain labels:

```yaml
apiVersion: smg.policy/v1
view:
  labels: [tier=gold]
profiles:
  reserved:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
  shared:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
bindings:
  - match: { model: "chat-*", labels: [tier=gold] }
    profile: reserved
  - match: { model: "chat-*" }
    profile: shared
```

Every `chat-` request uses `reserved`, on a worker whose `tier` label is `gold`. The second binding takes none of them. `match.labels` chooses no requests: the binding takes the requests that its other fields match, and holds them to the labelled workers.

- List each label under `view.labels` too, as `key` or `key=value`. A bare `key` matches the label under any value. `view.labels` holds 64 labels at most.
- A worker must carry every label that the binding lists.
- **When no worker carries the labels**, the request is refused, not sent to an unlabelled worker. The client gets `503` with the code `no_available_workers` and `Retry-After: 1`. The refusal's name is `binding-labels`. A [decision record](../../reference/api/admin.md#routing-decisions) shows the name as `emptied_by`. The next request reaches a worker that registers with the labels.
- **A session pin** is followed only among the labelled workers. A **pin** is the record, kept by a binding's `sessions` rule, of the worker that a session's requests go to. A pin on any other worker is not followed. The request is placed among the labelled workers and pinned there.
- **A request that names its worker by a number** still counts every worker of the list. A number that reaches an unlabelled worker refuses the request with the same `503`, under the name `target-worker`. A request names its worker this way through a binding's `routing_key` with a `target` source. A **routing key** is a value in the request, such as a header, that keeps related requests on one worker.
- **Overload**: when every labelled worker is overloaded, the request still goes to one of them. Where the binding sets `overload.shed_when_all_vetoed: true`, it is refused with `503`, the code `worker_overload_protection_shed` and a `Retry-After` header. An unlabelled worker with room does not take it.
- **Under a prefill-decode plan**, the labels hold each side on its own: the prefill workers, the decode workers and the encode workers.

### Labels when the gateway runs several routers

In [IGW mode](../../getting-started/multiple-workers.md#dynamic-workers-with-igw-mode), one gateway serves several kinds of worker at once: regular HTTP, gRPC, and prefill-decode over either. Each kind has a router of its own inside the gateway. For each request, the gateway first draws one router. By default, a router's chance of being drawn is in proportion to its number of workers.

With Grand Central on, the spec in force changes that draw:

- A model that only `single` bindings place is drawn among the regular routers. A model of a `pd-pair` or `epd` binding is drawn among the prefill-decode routers.
- Under a labelled binding, each router counts only its workers that carry the labels. A router with no labelled worker gets no request of that model.
- A prefill-decode router counts the labelled workers of its two sides together. It counts none when either side has none. Under `epd`, labelled encode workers add to its count, but encode workers without the labels never bring it to 0.
- A router that a second binding places with no labels keeps its plain worker count. It takes every request of the model when the labelled routers have no labelled worker.

Two kinds of request are drawn by the plain worker counts, with the labels left out:

- A request that names no model.
- A request for a model whose first binding matches on a fact of the request, such as its prompt size or its caller.

The router that is drawn then holds the request to its labelled workers. If it has none, it refuses the request under the name `binding-labels`.

A request to an [external provider](../../getting-started/external-providers.md) reads no binding. Neither does a call that the gateway sends to every worker, or to the first healthy one. A request that names no model is placed under the one model that the gateway serves.

When the gateway serves several models, the request is placed under the model name `unknown`. A labelled binding that names a model does not take it.

---

## Plans: one worker, or a pair

A binding's **plan** says how many workers one decision picks:

| Plan | What one decision picks | The profiles that the binding names |
|------|-------------------------|-------------------------------------|
| `single` (the default) | One worker, with alternates. | `profile` |
| `pd-pair` | A prefill worker and a decode worker that pair. | `profiles.prefill` and `profiles.decode` |
| `epd` | A prefill-decode pair, then an encode worker for each media item. | `profiles.encode`, `profiles.prefill` and `profiles.decode` |

A **prefill** worker reads the prompt, and a **decode** worker writes the answer from it. An **encode** worker turns an image or other media item into input for the prefill. Each side of a plan runs its own profile.

A gateway with separate prefill and decode workers needs a `pd-pair` or `epd` binding. See [PD Disaggregation](../routing/pd-disaggregation.md). Over HTTP, such a gateway's token-count request, `/v1/messages/count_tokens`, is a single request. Give it a `single` binding too, or it is refused with `501` and the code `no_policy_plan_for_model`.

This spec places every model's requests as a pair, and still serves the token-count request over HTTP:

```yaml
apiVersion: smg.policy/v1
profiles:
  prefill:
    filter: [healthy, not-overloaded, has-capacity, not-tried]
    score: [least-load]
    pick: best
  decode:
    filter: [healthy, not-overloaded, has-room, not-tried]
    score: [least-load]
    pick: best
  single:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
bindings:
  - match: { model: "*", phase: [prefill, decode] }
    plan: pd-pair
    profiles: { prefill: prefill, decode: decode }
  - match: { model: "*" }
    profile: single
```

The first binding takes the pairs. Its `phase` list keeps single requests out of it. That matters because a request is refused when the first binding that matches it has no side for it. The second binding takes the single requests, such as the token count.

Over HTTP, a prefill-decode gateway that builds its spec from its routing flags writes the same two bindings.

---

## Letting a request name its profile

A binding's `override` field says whether a request chooses its own profile:

| `override` | What it does |
|------------|--------------|
| `locked` (the default) | The binding's profile decides every request. A profile name in the request is ignored. |
| `allowed` | A request that names a profile of the spec in the `x-smg-policy-profile` header is decided by that profile. |

The named profile replaces the binding's profile, and the binding's canary is dropped for that request. The binding's other fields stay. A name that the binding cannot use is refused with `400` and the code `unknown_policy_profile`.

This is not the gateway's `--routing-key-override` flag. That flag turns on [sticky sessions](../routing/sticky-sessions.md).

---

## Trying a profile safely: shadow and canary

Two fields let you try a new profile before it serves all traffic:

| Field | What the second profile does | Who gets its answer |
|-------|------------------------------|---------------------|
| `shadow` | Decides beside the live profile, for comparison only. | Nobody. Only the live profile's decision serves the request. |
| `canary` | Decides a share of the binding's requests. | The requests that the canary takes. |

### Shadow

```yaml
apiVersion: smg.policy/v1
profiles:
  live:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
  candidate:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-requests]
    pick: best
bindings:
  - match: { model: "chat-*" }
    profile: live
    shadow: candidate
```

Every `chat-` request is decided by `live`, and `candidate` decides beside it. The shadow reads the same worker data that the live decision read. No request goes to the shadow's pick, and the shadow pins no session.

The shadow decides on the request's own path, before the request is sent. So each shadowed request also waits while the shadow's stages run.

- A `single` binding names one shadow profile. A `pd-pair` or `epd` binding names one by side, for `prefill`, `decode` or both, as in `shadow: { prefill: trial-prefill, decode: trial-decode }`. A side that the map leaves out is not shadowed. The encode side takes no shadow.
- The shadow must be a profile that no binding uses live. A live profile is refused, with the reason `a profile unused by live decisions`.
- In a spec where a binding matches on a fact of the request, such as `match.tenant` or `match.prompt_tokens`, some shadows are refused. These are a shadow profile that holds `prefix-affinity` or `warmup-slice`, and on a side of a pair also `consistent-hash`. These stages need worker data of their own, and in such a spec nothing hands that data to a shadow.

The gateway counts what each shadow said in the metric `smg_policy_shadow_decisions_total`, by the binding's position, from 0, and by its side. Under a controller, the controller counts it on its own metrics endpoint, under the same name:

| `kind` | Meaning |
|--------|---------|
| `agreed` | The same first worker, or the same outcome without a pick. |
| `other-target` | Both picked, and the first workers differ. |
| `other-outcome` | The outcomes differ, and at least one is not a pick. It is a pick beside a refusal or a queue, or a refusal beside a queue. |
| `skipped` | The shadow was due but was not decided, so there is nothing to compare. The list under this table gives five of the cases. |

The cases in which a shadow is counted as `skipped` include these:

- The request has less than 1 ms left of a time budget that it states. It keeps that time for its answer. A request that states no budget is never skipped for this reason.
- The shadow needs worker data of its own that the live profile does not read. So the `cache_aware` preset's profile is not shadowed behind the `least_load` or `random` preset's.
- The two profiles read worker data in different ways, such as a different sample, warm-up rule or record of sent prompt starts.
- A pair's worker list holds no worker. Each side is then counted as `skipped`.
- A pair's shadow is due beside a live decision that picked nothing, such as a pair that was refused.

A side of a pair that the binding's `sessions` rule places is still shadowed, under the same rule. Its shadow starts from the session pins that the live side read, and writes none.

A shadow that crashes costs its request nothing. The live decision serves the request, and the crash counts in `smg_policy_faults_total` under `kind="decision"`.

### Canary

```yaml
apiVersion: smg.policy/v1
profiles:
  live:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
  next:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-requests]
    pick: best
bindings:
  - match: { model: "chat-*" }
    profile: live
    canary: { profile: next, percent: 5 }
```

`next` decides 5 in every 100 of the binding's routing keys, and 5 in every 100 of its requests that carry no key. A routing key, as above, is a value in the request that keeps related requests on one worker. Its decisions serve those requests. A canary takes exactly one of three selectors:

| Selector | Which requests the canary takes |
|----------|---------------------------------|
| `percent` | A share from 1 to 100. A request with a routing key is drawn by its key, so a session stays on one side while the share stays the same. |
| `tenants` | The requests of the listed tenant keys. |
| `header` | The requests whose header matches, as in `header: { name: x-canary, values: ["on"] }`. List the header under `view.headers` first, as for `match.header`. |

Raising `percent` only moves keys to the canary. Lowering it only moves keys back.

A binding can name a canary and a shadow together. The shadow then decides beside the requests that the canary does not take. Beside a shadow, `percent` stays under 100.

---

## Where to go next

- [Admission](admission.md): rate limits, load limits and queues on a binding's requests
- [Run Modes](run-modes.md): bindings in a gateway, and under a controller
- [Grand Central Policy Spec Reference](../../reference/grand-central-policy-spec.md#bindings): every field of a binding

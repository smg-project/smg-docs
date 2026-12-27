---
title: Sticky Sessions and Routing Keys
---

# Sticky Sessions and Routing Keys

A multi-turn conversation runs fastest when each turn lands on the worker that served the turn before it, because that worker still holds the conversation's prefix in its KV cache. Sticky sessions give SMG that property: each request carries a **routing key**, taken from the request body's `rid` or from a header, and SMG pins the key to one worker for as long as the key stays in use.

SMG provides stickiness in three forms:

- The **`manual` policy** pins every keyed request in its own key-to-worker map.
- The **routing-key override** (`--routing-key-override`, alias `--sticky-sessions`) adds the same pinning on top of any other policy. Keyed requests stick; requests without a key, and by default the first request for each new key, are still placed by the configured policy, such as `cache_aware`.
- Under [Grand Central](load-balancing.md#grand-central), a supplied policy document's `sessions` rule pins keyed requests per binding, and can also [issue a session id](#issued-session-ids) to a request that brings no key, handing the id to the client on the response.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-source-branch: Conversation Lineage

The key comes from the body `rid` with turn and retry suffixes stripped, so `conv_t1`, `conv_t2`, and `conv_t2_r1` all pin as `conv`.

</div>

<div class="card" markdown>

### :material-tag-outline: Routing-Key Headers

SMG reads the first valid value from an ordered list of headers, `x-smg-routing-key` by default; under the override, the body `rid` is the fallback when no header carries one.

</div>

<div class="card" markdown>

### :material-routes: Any Policy

With the override, keyed requests stick on every policy, and by default the configured policy still chooses where a new key starts.

</div>

<div class="card" markdown>

### :material-gauge: Bounded and Observable

Idle pins expire, a key's requests beyond two in flight are placed again instead of going straight to its pinned worker, and under `--debug-headers` inference responses name the worker that served them.

</div>

</div>

---

## What a Routing Key Guarantees

A routing key is a promise with bounds. While the key's pinned worker is available, a request that carries the key goes to it, up to the override's in-flight threshold described below; the moment the worker is not available, the request is placed elsewhere, with one bound: when every worker the request could use is vetoed at once, the gateway places it on the least-loaded of them (the pin included) rather than refuse it, and counts the fallback; under `--worker-overload-shed` an all-overloaded pool is refused with `503 worker_overload_protection_shed` instead, while a liveness veto still steers. In full:

- **Same key, same worker.** Every request that resolves to the key (the first valid routing-key header, `x-smg-routing-key` by default, or, under the override, the body `rid`; see [Key Precedence](#key-precedence)) goes to the key's pinned worker, on every policy, with one exception: `consistent_hashing` honours a valid `X-SMG-Target-Worker` header (a healthy worker's index) over the key, as the policy table below states. Under `manual` and the override, each key remembers a primary worker and one failover candidate ([Reuse and Failover](#reuse-and-failover)); `consistent_hashing` keeps no map and recomputes the key's place on its ring, which moves about one key in N when a worker joins or leaves.
- **Available means routable.** A pinned worker takes the request only while it is healthy (`Ready`), its circuit breaker is not open, and no veto excludes it. Two vetoes are on by default: [overload protection](../reliability/overload-protection.md) takes a worker out of routing while its last load report shows `8` or more waiting requests or KV-cache usage at or above `0.8` (`--worker-overload-waiting-requests`, `--worker-overload-token-usage`; `--disable-worker-overload-protection` switches it off), and the [liveness vetoes](../reliability/overload-protection.md#when-a-worker-dies-or-loses-its-link) exclude a worker whose transport failed and has gone silent, or whose engine has stopped producing. Outside prefill/decode mode, `consistent_hashing` does not apply the overload veto to a keyed request (a routing-key header, or the override's `rid`-derived key, and no `X-SMG-Target-Worker`): it stays on its ring owner however long the owner's queue, and moves only when the owner is not `Ready`, its circuit breaker is open, or a liveness veto excludes it, and `--worker-overload-shed` restores the overload veto. When none of a key's remembered workers is available, the request is placed again: in the override's default `delegate` mode the new worker becomes the primary and the old one its failover candidate; in the other modes the earlier worker stays first and the key returns to it once it is available (`occupied_miss` in the [metrics](#metrics)). When every candidate is vetoed at once there is no elsewhere: the request goes to the least-loaded worker that is routable but for its veto, overloaded ones before stalled ones (a keyed `consistent_hashing` request ignores the overload veto here too, so it is placed on its ring unless every worker is stalled), counted in `smg_worker_overload_fallback_total` or `smg_worker_liveness_fallback_total` (`stage="selection"`); under `--worker-overload-shed` an all-overloaded pool is refused with `503 worker_overload_protection_shed` instead, while a liveness veto still steers.
- **The spill is bounded.** Under the override, once a key has `2` of its requests in flight on its pinned worker, the next concurrent request for the key is placed again (`cap_respill`) rather than queued behind the pin, so one busy conversation cannot stack every turn on one worker ([In-Flight Threshold](#in-flight-threshold)). The threshold triggers a new placement; it is not a cap on the worker: the placement may choose the pinned worker again when the policy prefers it, for example because it holds the conversation's prefix, so more than `2` of a key's requests can run there.
- **A failure moves when it can.** A request that fails on the pinned worker with a retryable answer is retried, and the retry skips the workers the request already failed on — the pin included — as long as another available worker is left. When every worker the retry may use has been tried, a single-worker pool included, it selects among them all again, so it can return to the one that just failed; only a worker that answered with its own `500` is never selected for that request again ([Retries](../reliability/retries.md)).
- **Pins expire.** Under `manual` and the override, when eviction is enabled (`--max-idle-secs` and `--eviction-interval` both above zero), a key idle for longer than `--max-idle-secs` (default `14400`, four hours) is dropped by the next eviction sweep, and its next request starts over as a new key; `0` on either flag disables eviction ([Idle Eviction](#idle-eviction)). `consistent_hashing` keeps no pins to evict.

What a routing key does not guarantee:

- **One pin across gateway replicas.** Each replica keeps its own map ([Scoping](#scoping)). Send a conversation to one replica, or use `consistent_hashing`, which computes the same placement on every replica that sees the same workers.
- **A warm cache.** The pin keeps a conversation on the worker that served it; whether that worker still holds the conversation's prefix is the engine's cache policy. For requests without a key, cache-aware routing follows the prefix instead.
- **Order between concurrent turns.** Two requests for one key in flight at once are served in whichever order the worker schedules them, and, under the override, a third may run elsewhere (the bounded spill above).

A minimal configuration, and what each flag changes:

```bash
# Keyed requests stick on top of cache-aware placement; a new key starts where
# cache-aware puts it, and the default overload veto and the two-in-flight spill stay on
smg launch --worker-urls http://w1:8000 http://w2:8000 http://w3:8000 \
  --policy cache_aware --routing-key-override
```

| What you set | What you get |
|--------------|--------------|
| `--routing-key-override` alone | Keys from `x-smg-routing-key` or, when no header carries a valid value, the body `rid` (lineage stripped, at most 128 bytes); the first request of a key is placed by the configured policy, then pinned |
| `--routing-key-headers a b` | The first of `a`, `b` carrying a valid value (non-empty UTF-8, at most 128 bytes) is the key; under the override, a body `rid` that yields a key (at most 128 bytes after suffix removal) is the fallback when none does |
| `--disable-worker-overload-protection` | A pinned worker stays the pin however deep its queue; the two-in-flight spill still applies |
| `--max-idle-secs N` | A key idle for `N` seconds is dropped by the next eviction sweep, which runs every `--eviction-interval` seconds; `0` on either flag disables eviction |

---

## Deriving the Routing Key

### Key Precedence

For each request, SMG uses the first of these that yields a key:

1. **Routing-key headers**: the first header named in `--routing-key-headers` that carries a valid value (non-empty UTF-8, at most 128 bytes); the override's pin key is that value with its lineage suffixes stripped (without the override, `manual` and `consistent_hashing` place on the raw value, see the warning below).
   `manual` and `consistent_hashing` also try `X-SMG-Routing-Key` when no configured header carries a valid value; the override map reads the configured names only.
2. **Body `rid`** (override enabled only): the `rid` with its lineage suffixes stripped, when the result is at most 128 bytes.
3. **No key**: the configured policy places the request, and nothing is pinned.

A valid routing-key header wins even when the body carries a `rid`: an explicit key outranks request-ID lineage, so the client or proxy that sets the header chooses the pin, and a proxy must not stamp a per-request value into a routing-key header. `manual` and `consistent_hashing` apply this order themselves, with the same validity rules and the extra `X-SMG-Routing-Key` step.

!!! note "Request IDs are not routing keys"
    `X-Request-ID` and the other request-ID headers identify a request in logs, traces, and backend request IDs, but never route it. Only the body `rid` field and the configured routing-key headers feed sticky routing. The one exception is opt-in: a Grand Central document whose sessions rule [issues session ids](#issued-session-ids) keys a request that brings no key by an id derived from the gateway's request ID — and even then the id travels in one of the key's own header sources, never in `x-request-id`.

### Body `rid` Lineage

`rid` is an SGLang-style request ID accepted in the body of chat completions, completions, messages, `/generate`, embeddings, classify, and rerank requests (for rerank, the first ID of a list). The Responses API has no `rid`, so Responses requests can pin only through a header. SMG reads `rid` for routing only when `--routing-key-override` is enabled.

SMG removes one trailing retry suffix, then one trailing turn suffix:

```text
<base>[_t<digits>][_r<digits>]  ->  <base>
```

- A suffix is an underscore, a lowercase `t` (turn) or `r` (retry), and one or more ASCII digits, at the very end of the `rid`.
- The retry suffix is removed first, so it has to come last: `conv_t2_r1` becomes `conv`, while `conv_r1_t2` becomes `conv_r1`.
- Each suffix is removed at most once.
- If nothing would be left, the whole `rid` is the key.
- If the resulting key is longer than 128 bytes, SMG ignores the `rid`; a request whose headers carried no valid key is then placed without a key.

| `rid` | Routing key |
|-------|-------------|
| `conv` | `conv` |
| `conv_t2` | `conv` |
| `conv_t2_r1` | `conv` |
| `conv_r1` | `conv` |
| `conv_t1_t2` | `conv_t1` |
| `conv_r1_t2` | `conv_r1` |
| `conv_t`, `conv_tx1`, `conv_T2` | Unchanged |
| `under_scored_id` | `under_scored_id` |
| `_t1` | `_t1` |

Stripping only computes the key; the request keeps its full `rid`. On gRPC workers outside PD mode, SMG sends the `rid` as the engine request ID, so the suffixes let every turn and retry carry a distinct ID while sharing one key.

!!! note "Message thread turns"
    On a [message thread](../../reference/api/messages.md#message-threads) turn — a Messages request with `thread` — SMG replaces the body `rid` with a minted `msg_` ID before any policy reads it. With the override enabled, the client's `rid` still pins the conversation: when no configured routing-key header carries a valid value, SMG carries the original `rid` in the first header named in `--routing-key-headers`, where it gets the same lineage stripping as any header key. A thread's create and continue turns therefore pin under the same key as plain requests sending the same `rid`s. A valid routing-key header on the request wins instead, following [Key Precedence](#key-precedence).

    A `rid` longer than 128 bytes is over the header value cap, so SMG carries its stripped key instead. The carried key is then stripped once more, like any header key, so a nested `rid` over the cap pins one level coarser than on a plain request: an over-cap `rid` shaped like `conv_t1_t2` pins as `conv`, not `conv_t1`. A conversation whose nested `rid` grows past 128 bytes moves to that coarser pin from the turn that crosses the cap.

    A `rid` SMG cannot carry — its stripped key exceeds 128 bytes, or it is not a valid header value (it contains a newline, for example) — leaves the turn routing under its minted `msg_` ID: a fresh key on every turn, so the turn shares no pin with the rest of the conversation.

### Routing-Key Headers

`--routing-key-headers` takes an ordered list of header names; the default is `x-smg-routing-key`. SMG refuses to start when a name is not a valid HTTP header name, or when it is a credential header name (`authorization`, `proxy-authorization`, `cookie`, `set-cookie`, `x-api-key`, `api-key`, or `x-goog-api-key`, in any letter case): a routing key is never a credential.

For each request, SMG walks the list (names match case-insensitively) and takes the first header whose value is:

- non-empty,
- valid UTF-8, and
- at most 128 bytes.

A value that fails these checks is skipped without an error, and SMG tries the next name. With the override enabled, header keys get the same lineage stripping as a `rid`, so a proxy that forwards `conv_t2` in a header pins the same entry as a body `rid` of `conv_t2`.

```bash
# Read an upstream proxy's header first, and keep the SMG header as a fallback
smg launch --worker-urls http://w1:8000 http://w2:8000 \
  --routing-key-override \
  --routing-key-headers x-routing-key x-smg-routing-key
```

!!! warning "`manual` and `consistent_hashing` read headers their own way"
    These two policies apply the header-first order themselves, even with the override enabled, with the same validity rules as every policy (non-empty UTF-8, at most 128 bytes): the first valid header of the `--routing-key-headers` list, then `X-SMG-Routing-Key`, then the body `rid`. Without the override, their placement key is the raw header value, with no lineage stripping. With the override enabled, a configured header's key is stripped on these two policies as on every other; only a value read through the extra `X-SMG-Routing-Key` step stays raw. The body `rid` is read only under the override; it is stripped and is the fallback on both when no header carries a key and the stripped result is at most 128 bytes.

---

## Configuration

Enable the override on top of any policy, here `cache_aware`:

```bash
smg launch --worker-urls http://w1:8000 http://w2:8000 http://w3:8000 \
  --policy cache_aware \
  --routing-key-override
```

Then give each turn of a conversation a `rid` that shares a base:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "rid": "chat-7f3a_t1",
    "messages": [{"role": "user", "content": "Plan a three-day trip to Kyoto."}]
  }'
```

The next turn sends `"rid": "chat-7f3a_t2"`, and a retry of that turn sends `"rid": "chat-7f3a_t2_r1"`. All three pin under the key `chat-7f3a`. A client that cannot set `rid` sends `-H "x-smg-routing-key: chat-7f3a"` instead.

| Flag | Default | Description |
|------|---------|-------------|
| `--routing-key-override` | Off | Pin keyed requests on any policy. Alias: `--sticky-sessions` |
| `--routing-key-headers` | `x-smg-routing-key` | Ordered header names to read the key from; the first valid value wins |
| `--assignment-mode` | `delegate` for the override, `random` for `--policy manual` | How a new key picks its worker: `random`, `min_load`, `min_group`, or `delegate` |
| `--max-idle-secs` | `14400` | Seconds a pin can go unused before it is evicted. Alias: `--sticky-key-idle-secs` |
| `--eviction-interval` | `120` | Seconds between eviction sweeps. Also sets the cache-aware tree eviction interval |

`--assignment-mode`, `--max-idle-secs`, and `--eviction-interval` apply to both the `manual` policy and the override. See the [Configuration Reference](../../reference/configuration.md#manual-policy-and-sticky-sessions) for every routing option.

### Manual Policy or Override?

| Aspect | `--policy manual` | `--routing-key-override` |
|--------|-------------------|--------------------------|
| First worker for a new key | `--assignment-mode` (default `random`) | The configured policy (`delegate`, the default) |
| Requests without a key | Placed by `--assignment-mode`, not pinned | Placed by the configured policy, unchanged |
| Key sources | The first valid header of `--routing-key-headers`, then `X-SMG-Routing-Key`, then the body `rid` when the override is also enabled (lineage stripped, at most 128 bytes) | `--routing-key-headers`, then the body `rid` (lineage stripped, at most 128 bytes) |
| Lineage stripping of header keys | No (yes when the override is also on) | Yes |
| Pins scoped by model | No (by PD leg only) | Yes (by model and PD leg) |
| Per-key in-flight threshold | No | Yes |

Choose the override to keep another policy, usually `cache_aware`, in charge of where conversations start. Choose `manual` when placement should depend only on the assignment mode.

---

## How the Override Composes with Each Policy

| Configured policy | With `--routing-key-override`, a keyed request is | Without the override, a routing key is |
|-------------------|---------------------------------------------------|----------------------------------------|
| `cache_aware`, `round_robin`, `random`, `power_of_two`, `least_load`, `bucket`, `passthrough` | Pinned in the override's sticky map; under `delegate`, the policy chooses a new key's first worker | Ignored |
| `prefix_hash` | Pinned in the override's sticky map; under `delegate`, the policy chooses a new key's first worker | Hashed onto the ring in place of the prompt's token IDs or text, which `prefix_hash` otherwise hashes |
| `manual` | Pinned in the manual policy's own map, from the first valid routing-key header (`--routing-key-headers`, then `X-SMG-Routing-Key`) and the body `rid` as the fallback (at most 128 bytes after stripping) | Pinned from the first valid routing-key header |
| `consistent_hashing` | Hashed onto the ring, from the routing-key header first and the body `rid` as the fallback (at most 128 bytes after stripping); `X-SMG-Target-Worker` still wins | Hashed onto the ring |

Requests without a key go to the configured policy unchanged. Under `delegate` assignment, the override's default, the first request of a conversation is placed exactly as it would be without the override (by prefix match under `cache_aware`, for example), and later turns follow it. Pinning keeps the worker's cached prefix reachable on every turn; it does not make the engine keep that cache any longer.

In PD mode, the prefill and decode legs are pinned independently.

---

## Assignment Modes and Eviction

### Assignment Modes

`--assignment-mode` decides where a key goes the first time SMG sees it, and where it moves when none of its remembered workers is available.

| Mode | A new key goes to |
|------|-------------------|
| `random` | A random available worker |
| `min_load` | The available worker with the fewest in-flight requests |
| `min_group` | The available worker with the fewest active routing keys (distinct keys with requests in flight on it) |
| `delegate` | The worker the configured policy selects. `--policy manual` has nothing to delegate to, so there it behaves like `min_load` |

`min_load` and `min_group` break ties at random, and each gateway replica counts only the requests it dispatched. The default is `random` for `--policy manual` and `delegate` for the override. One flag sets both, so leave `--assignment-mode` unset to keep delegation under the override.

### Reuse and Failover

Each key remembers up to two workers: a primary and one failover candidate. A request goes to the first remembered worker that is **available**: healthy, with its circuit breaker not open, and not vetoed by [overload protection](../reliability/overload-protection.md). Adding workers never moves a key.

When no remembered worker is available, SMG places the request again and records the result:

- Under the override in `delegate` mode, the configured policy picks the worker, which becomes the new primary; the previous primary is kept as the failover candidate.
- In the other modes, and in every mode under `--policy manual`, the assignment mode picks the worker and adds it behind the existing candidate, dropping the older one when two are already remembered. The earlier worker stays first, so the key returns to it as soon as it is available again.

### In-Flight Threshold

Under the override, when a key already has **2** requests in flight on its pinned worker, SMG places the next concurrent request for that key again: through the configured policy in `delegate` mode, otherwise through the assignment mode. The request goes wherever that placement lands. The threshold triggers a new placement; it is not a hard limit. The placement can pick the pinned worker again, for example when `cache_aware` finds the conversation's prefix there, so a key can have more than 2 requests in flight on one worker. The pin moves only if the placement picks a different worker that has fewer than 2 of the key's requests in flight, so fleet-wide pressure cannot walk a conversation away from the worker that holds its prefix. Other traffic on the worker never triggers a new placement, and each gateway replica counts its own requests. The `manual` policy has no such threshold.

### Idle Eviction

Every `--eviction-interval` seconds (default `120`), SMG removes pins that have not been used for `--max-idle-secs` (default `14400`, four hours). Each request that reuses a pin refreshes it. A key whose pin was evicted is placed like a new key on its next request.

The map holds one entry per key used within the idle window (per model and PD leg under the override), and each entry remembers at most two workers. Setting `--max-idle-secs` to `0` disables eviction, and so does `--eviction-interval 0`, though SMG refuses to start with that value when the policy is `cache_aware`, the default.

The map stops recording new keys once it holds 4,194,304 entries (concurrent inserts can push it slightly past). While it is full, keys already in the map keep their pins, and a request whose key is not in the map is still served: it is placed as any new key would be, by the assignment mode or, in the override's default `delegate` mode, by the configured policy. Because the key is not recorded, each of its requests is placed anew (counted as `vacant`) until eviction frees room. When `smg_manual_policy_cache_entries` sits at the cap, lower `--max-idle-secs` so idle keys make room sooner. With eviction disabled, a map that reaches the cap never pins a new key again.

---

## Scoping

- **By model (override):** a key used with several models keeps an independent pin for each, so a conversation that switches models cannot evict its own pins. The `manual` policy's map is not scoped by model.
- **By PD leg:** prefill and decode pins are independent, under both `manual` and the override.
- **By gateway replica:** pins live in each replica's memory. They are not shared through [mesh HA](../architecture/high-availability.md), and a restart clears them. With several replicas, send each conversation to the same replica upstream, or use `consistent_hashing`, which computes the same placement on every replica that sees the same workers as available.
- **Self-hosted workers only:** requests to external providers are placed by SMG's least-load selector and are never pinned. With Grand Central off, a [Realtime API](../../reference/api/openai.md#realtime-api) session's set-up is placed by the same least-load selector, over the workers advertising the `realtime` label, and is never pinned by these maps. With [`--grand-central on`](load-balancing.md#grand-central), the policy engine places the set-up as a single request of its model, still over the realtime-labeled workers. The policy document does not tell it apart from any other request — its sessions rule included — so a set-up that carries a routing key in a header sticks by that key like any other request. One exception: under a rule that [issues session ids](#issued-session-ids), a set-up that brings no key is issued none, because no gateway response carries a set-up's answer. A set-up's key can come only from its headers: the engine never reads a set-up's body, so a body `rid` never keys one.

---

## Issued Session IDs

The `manual` policy and the override pin a key the client brings; a request without a key is never pinned. Under [Grand Central](load-balancing.md#grand-central), a supplied policy document closes that gap: a binding whose `sessions` rule sets `issue_session_id: true` makes the gateway issue a **session id** to each request that brings no key, pin the request under it, and hand the id to the client on the response. [Load Balancing](load-balancing.md#issued-session-ids) covers the document side; the rule is a named entry in the document's `sessions` block, a binding names it, and the rule pins the key that the document's `view.routing_key` sources read:

```yaml
view:
  routing_key:
    sources:
      - header: x-session-id
sessions:
  sticky:
    issue_session_id: true
```

- **The first turn is answered with an id.** A request that brings no valid key (non-empty UTF-8, within the source's byte cap, 128 bytes by default) in the headers the document reads the key from is placed under a session id — 32 lowercase hex digits — and pinned, exactly as if the client had sent that key. The response carries the id under the first plain header source of the key that takes the id's 32 bytes (`x-session-id` above; a source marked `client` or `target` never carries it), replacing any value an upstream set under that name. A document whose key has no such header is refused at `sessions.<name>.issue_session_id`.
- **Next turns send it back.** A request that brings the id back under that header follows the pin, like any keyed request, and is issued nothing: the gateway writes no id on its response. A request that brings a key of its own is issued nothing either, and pins by its key.
- **Retries share the pin.** The id is derived from the gateway's request ID — the one the response's `x-request-id` header shows — so every attempt of a retried request is issued the same id and follows one pin, and two requests sent under one client-set request ID are one session. Keep client-set request IDs unique per request, as you would for logging.
- **The id is a key, not a credential.** Any client that sends it is placed with the session, and a client that sets its own request IDs can compute the session id from them; treat neither as a secret.
- **Pins expire.** A client that never sends an id back leaves one pin per request. A pin idle for the rule's `ttl_s` (default `14400` seconds, four hours) is dropped by the rule's next sweep, and the engine's session table stops recording new keys at 4,194,304 entries ([`smg_manual_policy_cache_entries`](../../reference/metrics.md#smg_manual_policy_cache_entries)); each keyed decision a full table turns away is counted in `smg_policy_session_table_full_total`. A rule with no expiry cannot issue ids: `issue_session_id` beside `ttl_s: 4294967295` is refused.
- **`x-request-id` cannot carry the id.** The gateway writes its own request ID under that header on every response, so an issued id there would never reach the client: a document whose issued id would come back under `x-request-id` is refused at `sessions.<name>.issue_session_id`, at startup and in a document a [Grand Central controller](../../reference/grand-central-controller.md) pushes. Name another header ahead of it.
- **Two kinds of request can leave the client without the id.** A [Realtime API](../../reference/api/openai.md#realtime-api) session's set-up is issued none: no gateway response carries its answer. A [background Responses](../../reference/api/responses.md#background-mode) request that does not stream is issued an id its client never sees when the [gRPC pipeline](../architecture/grpc-pipeline.md) serves it — the gateway answers the `queued` object before the request is placed — and that pin expires at the rule's `ttl_s`. Over HTTP workers the request is forwarded and answered like any other, so its response carries the issued id.

```bash
# The first turn brings no key: the response carries the issued id
curl -s -D - -o /dev/null http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "meta-llama/Llama-3.1-8B-Instruct", "messages": [{"role": "user", "content": "Plan a three-day trip to Kyoto."}]}' \
  | grep -i x-session-id
# x-session-id: 5f2d8c9f3a614b7e9d0c1b2a3f4e5d6c

# The next turn sends the id back and lands on the pinned worker
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "x-session-id: 5f2d8c9f3a614b7e9d0c1b2a3f4e5d6c" \
  -d '{"model": "meta-llama/Llama-3.1-8B-Instruct", "messages": [{"role": "user", "content": "Now add a day in Nara."}]}'
```

---

## Request Body Streaming

SMG can stream a large request body straight to an HTTP worker instead of buffering it, when nothing in the gateway needs to read the body; see [Request Streaming](../performance/request-streaming.md). Sticky routing changes that decision:

- **Override enabled:** SMG buffers every request body so it can read the `rid`, even when the request carries routing hints. These requests are counted in `smg_router_request_body_path_total{path="buffered", reason="routing_key_override"}`.
- **Override disabled:** a valid `x-smg-routing-tokens` header lets the policies that otherwise read the prompt — `cache_aware`, `bucket`, and `prefix_hash` — place the request without its body, so a large body can stream. A routing-key header does not lift that requirement, even on `prefix_hash`, which hashes a carried key in place of the prompt: the body is still buffered.

The hint header format is in the [Request Headers reference](../../reference/api/openai.md#routing-hint-headers).

---

## Observability

### Routed Worker Header

When the gateway runs with `--debug-headers`, inference responses from HTTP workers carry `x-smg-routed-worker-id`: the URL of the worker that served the request, including the `@<rank>` suffix for data-parallel workers. For a prefill/decode pair it names the decode worker. Compare it across turns to confirm that a conversation sticks.

The flag is off by default — the header names a worker's address, which a client outside the deployment should not see — and without it the gateway removes the header from every response. The access log records the same value either way under [`--access-log-fields worker`](../../getting-started/logging.md#optional-access-log-fields).

The header carries the URL exactly as registered when it has no userinfo, query, or fragment, so it can be matched byte for byte against the registered address. A URL registered with credentials has its userinfo masked whole, a bare username or token included, with the `@<rank>` suffix kept: a worker registered as `http://user:secret@w2:8000` is named `http://***@w2:8000`. A query or fragment may carry a token, so the value is cut at the path. This is the same [masked form](../../getting-started/logging.md#worker-address-masking) the gateway's logs use.

Responses served by gRPC and ZMQ workers carry the header too, on streaming and non-streaming requests alike, with the same decode-worker rule. The value keeps the worker's registered scheme: `grpc://` for a gRPC worker, `ipc://` or `tcp://` for a ZMQ worker. From these workers, only successful responses carry the header; error responses and Responses API responses do not.

```bash
# Gateway started with --debug-headers
curl -s -D - -o /dev/null http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "x-smg-routing-key: user-1234" \
  -d '{"model": "meta-llama/Llama-3.1-8B-Instruct", "messages": [{"role": "user", "content": "Hi"}]}' \
  | grep -i x-smg-routed-worker-id
# x-smg-routed-worker-id: http://w2:8000
```

### Metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_manual_policy_branch_total` | Counter | `branch` | Sticky decisions by outcome: `occupied_hit` (pin reused), `occupied_miss` (remembered workers unavailable, key placed again), `vacant` (new key), `cap_respill` (in-flight threshold reached, request placed again), `no_routing_id` (`manual` request without a key), `no_healthy_workers` |
| `smg_manual_policy_cache_entries` | Gauge | — | Entries in the sticky map, updated as they are added and evicted; a plateau can be eviction balancing new keys, or the map's 4,194,304-entry cap ([Idle Eviction](#idle-eviction)) |
| `smg_routing_key_source_total` | Counter | `source` | Where the key came from: `rid` or `header`. Counted as a keyed request enters the override's sticky selection; under [Grand Central](load-balancing.md#grand-central), once per placed side whose sessions rule read the key as an override, and never when a [controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller) places the request ([Metrics Reference](../../reference/metrics.md#smg_routing_key_source_total)) |
| `smg_worker_routing_keys_active` | Gauge | `worker` | Distinct routing keys with requests in flight on each worker; the value `min_group` balances |
| `smg_consistent_hashing_policy_branch_total` | Counter | `branch` | `consistent_hashing` outcomes: `target_worker_hit`, `target_worker_miss`, `routing_key_hit`, `implicit_key_hit` (a keyless request hashed by its `X-Forwarded-For` or `Cookie` value), `random_fallback`, `no_healthy_workers` |
| `smg_router_request_body_path_total` | Counter | `path`, `reason` | `reason="routing_key_override"` counts bodies buffered because the override is enabled |

The `manual` policy and the override both report through the `smg_manual_policy_*` metrics. The full list is in the [Metrics Reference](../../reference/metrics.md).

### Debug Logs

At `--log-level debug`, every decision the override makes logs one `Sticky routing decision` line with the key source (`rid` or `header`), the key (prefixed internally with the model and PD leg), the branch, the chosen worker, and the model ID. An eviction sweep that removes pins logs `ManualPolicy TTL eviction` at `info`.

---

## Troubleshooting

??? question "Turns of one conversation land on different workers"
    Check these causes in order:

    - **The override is off.** Without `--routing-key-override`, SMG ignores the body `rid`, and every policy except `manual`, `consistent_hashing`, and `prefix_hash` ignores routing-key headers.
    - **The `rid` does not match the suffix grammar.** `conv-t2`, `conv_turn2`, and `conv_T2` are each a key of their own. A high `vacant` rate in `smg_manual_policy_branch_total` under steady traffic points here.
    - **The key is invalid.** A key longer than 128 bytes, or an empty or non-UTF-8 header value, is ignored, on every policy.
    - **The header name is not configured.** The routing-key headers are the names in `--routing-key-headers` (`x-smg-routing-key` by default) on every policy; `manual` and `consistent_hashing` also read `X-SMG-Routing-Key` when none of the configured names carries a valid value.
    - **The pinned worker became unavailable.** Look for `occupied_miss`, then check worker health, circuit breakers, and overload vetoes (overload vetoes do not move `consistent_hashing` keys).
    - **A key has more than two requests in flight.** The extra requests are placed again; look for `cap_respill`.
    - **The pin expired.** A key idle for longer than `--max-idle-secs` starts over.
    - **The map is full.** At the 4,194,304-entry cap, a new key's requests are served but not pinned, so every turn is placed anew until eviction frees room: `smg_manual_policy_cache_entries` sits at the cap and `vacant` stays high. Lower `--max-idle-secs`.
    - **Several gateway replicas.** Each replica pins keys independently.

??? question "Load is uneven across workers"
    A pinned key stays on its worker while that worker is available; only new keys and keys placed again see current load. Choose `min_load` or `min_group`, or keep `delegate` with a load-aware policy such as `cache_aware`.

??? question "Large request bodies are always buffered"
    With the override enabled, SMG buffers every body to read the `rid`; check `smg_router_request_body_path_total{reason="routing_key_override"}`. To stream large bodies, disable the override and route with `x-smg-routing-tokens` instead.

??? question "The sticky map keeps growing"
    Each distinct key (per model and PD leg under the override) keeps an entry until it has been idle for `--max-idle-secs`. Watch `smg_manual_policy_cache_entries`, make sure neither `--eviction-interval` nor `--max-idle-secs` is `0`, and lower `--max-idle-secs` if conversations are short-lived. Growth stops on its own at the 4,194,304-entry cap, but not harmlessly: a full map serves new keys without pinning them until eviction makes room ([Idle Eviction](#idle-eviction)).

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-scale-balance: Load Balancing

Every routing policy, including `manual` and `consistent_hashing`.

[Load Balancing →](load-balancing.md)

</div>

<div class="card" markdown>

### :material-cached: Cache-Aware Routing

The policy that usually places a conversation's first turn.

[Cache-Aware Routing →](cache-aware.md)

</div>

<div class="card" markdown>

### :material-transfer-right: Request Streaming

When SMG buffers a request body and when it streams it.

[Request Streaming →](../performance/request-streaming.md)

</div>

<div class="card" markdown>

### :material-format-list-bulleted: Request Headers

Every header SMG reads or adds, including the routing hints.

[Request Headers →](../../reference/api/openai.md#request-headers)

</div>

<div class="card" markdown>

### :material-cog: Configuration Reference

All routing policy options.

[Configuration Reference →](../../reference/configuration.md#manual-policy-and-sticky-sessions)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Sticky routing, consistent hashing, and body-path metrics.

[Metrics Reference →](../../reference/metrics.md)

</div>

</div>

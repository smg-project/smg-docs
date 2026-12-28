---
title: Cache-Aware Routing
---

# Cache-Aware Routing

`cache_aware` is SMG's default routing policy. For each request it looks up which workers are likely to hold the request's prefix in their KV cache and sends the request to one of them, unless that worker is already much busier than the rest of the fleet. Requests with no usable cached prefix go to the worker with the lowest expected wait, again skipping workers already much busier than the rest.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-tree: Per-Model Prefix Index

A radix tree per model remembers which workers served which prompt prefixes. With KV events from gRPC workers, the index follows what the engines actually cached instead.

</div>

<div class="card" markdown>

### :material-scale-balance: Pressure-Aware Selection

Warm-cache workers keep receiving their prefixes until they heat up. A per-request load gate then spills requests to other workers, which become additional holders of the hot prefix.

</div>

<div class="card" markdown>

### :material-timer-sand: Expected-Wait Fallback

Cache misses, spills and ties between equally good holders go to the worker with the lowest expected wait, scored the same way as the `least_load` policy. Misses and spills skip workers the spill gate counts as hot.

</div>

<div class="card" markdown>

### :material-memory: Bounded Memory

A shared per-model tree budget, immediate cleanup when workers leave, and an optional TTL'd hash index keep gateway memory bounded. The KV-event index holds what the engines report and shrinks as they evict.

</div>

</div>

---

## Why Cache-Aware Routing?

LLM inference workers keep a **KV cache** of the attention states they have already computed. When a new request shares a prefix with an earlier request on the same worker, the engine reuses that part of the cache instead of recomputing it, which cuts prefill work and time to first token.

<div class="grid" markdown>

<div class="card" markdown>

### :material-message-text: Multi-Turn Conversations

Same system prompt across turns. Growing context benefits from cached prefixes.

</div>

<div class="card" markdown>

### :material-file-document-multiple: RAG Applications

Common document snippets. Shared retrieval prefixes across queries.

</div>

<div class="card" markdown>

### :material-tray-full: Batch Processing

Similar prompts in sequence. Template-based generation with variable suffixes.

</div>

<div class="card" markdown>

### :material-account-group: Shared System Prompts

Multiple users with same instructions. Amortized prefill cost across sessions.

</div>

</div>

**The Challenge:** If requests with shared prefixes go to different workers, each worker must recompute the same prefix independently, wasting GPU cycles.

**Cache-Aware Solution:** Route requests to workers that already have the relevant prefix cached, and move load elsewhere only when those workers get too busy.

---

## How the Prefix Index Works

### Index Modes

`cache_aware` looks each request up in one of four indexes:

| Index | Used for | Keys on | Reflects |
|-------|----------|---------|----------|
| **KV-event index** | Requests with token IDs, once the model's KV-event index has data | Full blocks of token IDs | Blocks each engine reports it has stored or evicted |
| **Token tree** | Requests with token IDs when the model has no KV-event data | Token IDs, in whole pages of `--block-size` tokens; a gRPC prefill/decode deployment's prefill key tells gateway-processed images apart by their content (see below) | Where the gateway sent earlier requests |
| **String tree** | Requests without token IDs | Request text; a Chat Completions or Messages request carries a marker in place of each media or file part, and a Responses request's text starts with its instructions (see below) | Where the gateway sent earlier requests |
| **Hash index** | Requests with token IDs, when `--cache-index hash` replaces the other three | Token-ID heads cut at `--cache-boundaries` | Where the gateway sent each head within `--cache-ttl-secs` |

A request carries token IDs when:

- it is routed to a gRPC or ZMQ worker, because the gateway tokenizes the prompt itself;
- it is an HTTP `/generate` request with non-empty `input_ids`. The IDs win when `text` is also present, and a batch routes on its first sequence;
- it is an HTTP request with a valid `x-smg-routing-tokens` header, on the regular and the prefill/decode HTTP routes alike: the prompt's leading token IDs as comma-separated decimals, at most 512 IDs and 4,096 bytes. The hint replaces body-derived tokens and text for worker selection; a malformed or oversized value is ignored.

Every other HTTP request routes on its text. Text and token requests for the same model build separate trees and never match each other.

For a Chat Completions request, the text is the messages' text in order, with a 256-character marker in place of each part that is not text: an image, an audio or video part, or a part of an unknown kind such as a file.

For a Messages request — `/v1/messages` and `/v1/messages/count_tokens` alike — the text is the system prompt and the messages' text in order, with the same 256-character marker in place of each image, document and `container_upload` block. A `tool_result` or `mcp_tool_result` block contributes no text to the key, but the images and documents nested in it are marked, as is the document a `web_fetch_tool_result` block carries. Every other block — a tool call, a thinking block, a search or code-execution result — adds neither text nor a marker.

Each marker is a digest of the part's reference as the request carries it — the URL, file ID or inline data, a document's title, context and content, or an unknown part's fields, reading at most 1,024 bytes — never of the media behind it. Requests that differ only in one such part therefore stop sharing the key at that part's place, while requests carrying identical parts keep sharing it. The same image under two different URLs is keyed as two different images, and kinds never mix: an image, a document and a container upload naming the same file ID are keyed as three different blocks.

A request carries at most 32 markers; further parts that would be marked are left out of the key, so a conversation's key stays a prefix of its next turn's. The markers are ordinary characters of the key: they count toward `--max-tree-size` and the match ratio like the text around them.

For a Responses request, the text starts with its `instructions`, when set and non-empty, followed by the input's text: the input string, or the text of a list input's messages and reasoning items in order. The worker renders the instructions as the system message ahead of the input, so two requests that share instructions share a routed prefix, as two chat requests sharing a system prompt do. Responses parts are never marked: an image or file part, a tool call and its output add neither text nor a marker, so requests that differ only there keep sharing the key.

On the prefill leg of a gRPC [prefill/decode](pd-disaggregation.md) deployment, the token tree also tells images apart by their content. When three conditions hold — the prefill selection is cache-affine (the prefill policy is `cache_aware` under the classic policies, or the gateway routes with [Grand Central](load-balancing.md#grand-central)), the gateway processed the request's media itself (see [Where Media Is Processed](../architecture/multimodal.md#where-media-is-processed)), and that media is images only — the prefill key replaces the first four tokens of each image's placeholder span with a marker derived from the image's content hash, the span's length and the four tokens it replaces.

Requests whose prompts differ only in an image stop sharing the prefill key at that image's span, while requests carrying the same image keep sharing it, even under two different URLs: where the string tree keys a part's reference, the prefill key is derived from the image's content. The hash is taken over the image's bytes and the settings they are decoded under, so the same bytes sent under a different [`max_long_side_pixel`](../architecture/multimodal.md#frame-sampling) hint count as a different image.

The marker IDs sit in a range reserved above real token IDs, so they never match ordinary tokens; the key keeps its length and pages, and the markers count toward the match ratio like the IDs they replace. A retry reuses its first selection's markers.

Everything else keeps the plain token-ID key: decode selection, regular (non-PD) and [EPD](pd-disaggregation.md#epd-encode-prefill-decode) selection, other classic prefill policies, forwarded media references, and requests whose media includes audio or video. So does a request with an image placeholder span shorter than four tokens, with two spans starting less than four tokens apart, or with prompt IDs already in the markers' reserved range. The KV-event and hash indexes never carry the markers.

!!! note "Request bodies"
    Because `cache_aware` needs the request's text and media-part references, the gateway buffers and parses HTTP request bodies before routing them. A request with a valid `x-smg-routing-tokens` hint may instead be forwarded without body parsing (see [Request Streaming](../performance/request-streaming.md)); it then routes on the hint alone and without a [cache partition](#cache-partitions).

### Approximate Trees

The string and token trees are multi-tenant radix trees. Each node lists its tenants: the workers the gateway has sent that prefix to.

```text
root
├── "You are a helpful assistant."           tenants: worker-a, worker-b
│   ├── " Answer in French. ..."             tenants: worker-a
│   └── " Write Python code for ..."         tenants: worker-b
└── "Summarize the following report: ..."    tenants: worker-c
```

A lookup walks the request down the tree and returns the length of the longest matching prefix together with up to eight tenants of the deepest matched node. Every one of them holds the matched prefix, so any of them is a valid cache-affinity target. The gateway then inserts the request for the worker it finally chose, in the same pass, so the tree learns from every dispatch.

The trees record routing decisions, not engine state. An engine may already have evicted a prefix that the tree still lists, so a tree match is a prediction. To route on what the engines actually cached, stream KV events from gRPC workers; see [KV Events Cache-Aware Routing](../../getting-started/kv-events-cache-aware.md).

The token tree counts only whole pages of `--block-size` tokens (default 16), because engines reuse KV cache in whole pages; a request shorter than one page never matches. Set `--block-size` to your engines' page size (see [Block Size](#block-size)).

### Tree Size and Eviction

- `--max-tree-size` (default 67,108,864) is a per-model budget shared by all of that model's workers: characters for the string tree, tokens for the token tree. A prefix held by several workers counts once per worker, so total tree memory grows with the number of models times `--max-tree-size`.
- Every `--eviction-interval` seconds (default 120), each tree that is over budget evicts leaf entries, least recently used first, until it is back within budget. A tree within budget skips the walk.
- When a worker is removed, its entries are purged from every tree immediately instead of waiting for eviction.
- After each eviction cycle, the `smg_cache_tree_chars`, `smg_cache_tree_tokens` and `smg_cache_tree_tenants` gauges report each model's tree size (see [Monitoring](#monitoring)).

### Hash Index Mode

`--cache-index hash` replaces the trees with a TTL'd exact-match placement map. It suits engines that reuse cached prefix state only at fixed token positions, and only for a few minutes:

```bash
smg launch \
  --policy cache_aware \
  --cache-index hash \
  --cache-boundaries 2048,8192,32768 \
  --cache-ttl-secs 180 \
  --worker-urls grpc://worker-1:50051 grpc://worker-2:50051 \
  --model-path meta-llama/Llama-3.1-8B-Instruct
```

- A request's *applicable* boundaries are the `--cache-boundaries` positions its token IDs reach. At each one, the gateway hashes the request's head (its first N token IDs).
- Selection probes the deepest applicable boundary first and stops at the first head with a live, eligible holder: a worker that was sent the same head within `--cache-ttl-secs` (default 180). The [spill gate](#decision-flow) then applies to those holders.
- Every dispatch records the chosen worker at each applicable boundary. A head keeps at most three holders; recording a fourth evicts the stalest. A short first turn and its longer follow-up that share a boundary-aligned head therefore land on the same worker.
- Requests without token IDs, and requests shorter than the smallest boundary, route like a cache miss and are not recorded.
- Expired holders are dropped when read and by a sweep every `--eviction-interval` seconds, which also updates the `smg_cache_placement_entries` gauge.

`--cache-boundaries` takes positive, strictly ascending token positions, comma-separated, and SMG refuses to start with `--cache-index hash` and no boundaries. Set `--cache-ttl-secs` close to how long your engines keep cached prefixes. The same `--cache-boundaries` setting also controls the hashing depth of the `prefix_hash` policy. In hash mode the trees, the KV-event index, `--cache-threshold`, `--overlap-decay`, `--selection-temperature` and `--selection-accounting-ttl-ms` are not used.

### Cache Partitions

Engines keep separate prefix caches for requests that differ in a cache salt, an extra cache key or a LoRA adapter, even when the prompts are identical. `cache_aware` mirrors this: it derives a cache namespace from the request's partition fields and keys the trees and the hash index under it, so requests in different namespaces never match each other.

The partition fields are `cache_salt`, `extra_key` and the LoRA adapter (`lora_path`, or `lora_id` on `/generate`), read from Chat Completions, Completions, Messages and `/generate` request bodies. An empty string counts as unset, and a request without any of these fields routes without a cache partition.

- HTTP workers receive the fields in the forwarded request body, as the client sent them.
- To gRPC and ZMQ workers, the gateway forwards `cache_salt` and `extra_key` on the wires whose engines apply them: the vLLM wire carries `cache_salt`, the SGLang wire carries `cache_salt` and `extra_key`, and the TokenSpeed, TRT-LLM and MLX wires carry neither.
- The worker's `cache_partition_fields` label must also list each field: the label names the fields the worker's servicer gives to the engine, and the servicers and ZMQ worker discovery set it automatically. A worker without the label, for example one running an older servicer, counts as applying none.
- Worker selection sends a request that carries `cache_salt` or `extra_key` only to workers that give every carried field to their engine — single workers as well as both sides of a prefill/decode pair. Encode workers never receive the fields.
- When none of the model's otherwise fitting workers qualifies, the request is refused with 400 `cache_partition_not_supported` rather than run on an engine that would drop a field and share its prefix cache across that field's values. The refusal names the field, never its value, and is not retried.
- On the gRPC and ZMQ paths, only Chat Completions, Completions, Messages and `/generate` requests forward the fields: a non-empty `cache_salt` or `extra_key` on an Embeddings, Classify or Decisions request is refused with 400 `cache_partition_not_supported`. On any of these request kinds, forwarding or not, a `cache_salt` or `extra_key` that is neither a string nor `null` is refused with 400 `invalid_request_parameters`. Both refusals come before the request is routed.
- The KV-event index keys each engine-reported block under the cache salt and LoRA adapter it was stored with, and hashes a partitioned request's blocks the same way, so a salted or LoRA request matches only blocks stored under its own partition. `extra_key` is not part of those hashes: requests that differ only in their extra key are scored together in the event index, though the engine keeps their caches separate.
- Each namespace keeps its own copy of a shared prefix, and all copies count against `--max-tree-size`. A unique salt on every request makes every request a new path, so size the budget for namespaces times working set.
- The namespace marker does not count toward the match ratio, and only hashes derived from the fields are stored: no client value reaches the trees, the hash index, the event index or mesh gossip.

---

## Routing Algorithm

### Decision Flow

Every request goes through the same steps. Cache affinity comes first; load decides only when affinity cannot, or when the preferred worker is too busy.

1. **Collect eligible workers:** healthy workers whose circuit breaker allows traffic and that [worker overload protection](../reliability/overload-protection.md) has not excluded. Their mean in-flight request count is the fleet baseline for the spill gate; workers with a fresh pushed load report also contribute their reported running and waiting requests and their waiting-prefill backlog ([Spill Gate](#spill-gate)).
2. **Check KV pressure** (off by default). If the hottest backend's KV-cache usage is above `--overload-token-usage-threshold`, or the hottest minus the coldest is above `--balance-token-usage-threshold`, the request skips cache affinity and goes to the lowest-expected-wait eligible worker. The tree or hash index still records the request for that worker.
3. **Find affinity candidates** in the request's index:
    - *Trees:* the match ratio is the matched length divided by the request length (UTF-8 bytes for the string tree; whole matched pages over request tokens for the token tree). If it is **greater than** `--cache-threshold` (default 0.3), the candidates are the eligible tenants of the matched node. Otherwise the request is a cache miss.
    - *KV-event index:* every eligible worker that holds at least the request's first full block is a candidate, scored by how many consecutive leading blocks it holds. `--cache-threshold` gates no candidates here; it only draws the cache-miss line the [warm-up picks](../../reference/configuration.md#cache-aware-policy-options) use: a best overlap share at or below it counts as a miss.
    - *Hash index:* the eligible live holders of the deepest head that has any.
4. **Rank candidates** (tree and KV-event modes). With `--overlap-decay` above 0, a candidate's score shrinks with its waiting-prefill backlog. The top-scoring group is kept; with `--selection-temperature` above 0, a group is sampled instead, weighted toward higher scores. With both at their default of 0, the tree keeps every matched tenant and the KV-event index keeps the workers with the most cached blocks.
5. **Apply the spill gate.** A candidate is *hot* when its in-flight request count — raised to its reported running plus waiting requests when it pushes fresh load reports — exceeds both `--balance-rel-threshold` times the fleet mean (default 1.5) and the fleet mean plus an absolute margin sized to the pool's load — the in-flight count's natural swing at that mean, raised when `--balance-prefix-margin-tokens` prices the prefix the candidate holds, and capped by `--balance-abs-threshold` (default 64). With fresh reports, a candidate whose waiting-prefill backlog far exceeds the fleet's lowest is hot too; [Spill Gate](#spill-gate) details the sizing and the reports. The request goes to the lowest-expected-wait candidate that is not hot. If every candidate is hot, the request spills to the lowest-expected-wait eligible worker that is not hot (or to the lowest-expected-wait eligible worker when every worker is hot).
6. **Cache miss:** the request goes to the lowest-expected-wait eligible worker that is not hot by the same gate (or to the lowest-expected-wait eligible worker when every worker is hot), so a burst of misses is bounded by the same margins a hit spills at.
7. **Record.** Tree and hash modes record the final worker as a holder of the request's prefix, so a spill makes the spill target an additional holder: a hot prefix replicates instead of queueing behind one worker. The gateway never records its routing decisions in the KV-event index, which changes only through engine events and worker removal.

On a hybrid model — one whose engine keeps sliding-window attention or recurrent-state (Mamba-style) layers in KV cache groups beside the full-attention layers — the engine publishes each group's stores and removals, and the KV-event index tracks per worker which blocks each sliding-window or state group still retains. A worker's overlap from step 3 is bounded by those groups before candidates are ranked, with the same reuse rule the engine applies to its own cache: a sliding-window group must still retain the window's blocks ending at the match (or a shorter run from the start of the request), a state group needs a retained checkpoint block at or below the match, and each group only shrinks the match until nothing moves. A worker bounded to zero blocks is no longer a candidate.

A group the gateway cannot interpret — an unknown kind, or a block width that is not a whole multiple of the model's block size — neither shrinks nor grows the overlap, and a worker whose group events began only after its first blocks were indexed is scored at the plain overlap until its next cache clear. Plain full-attention models publish no cache groups and are unaffected. Bounded or not, the overlap remains an upper bound of what the engine will actually reuse.

The KV-event index learns a pick's blocks only when the engine's events arrive, so for a short window after each dispatch the index does not yet hold that request's blocks, and a burst of requests sharing a new prefix — best-of-N sampling, agent fan-out, a replayed session — would route as misses. With `--selection-accounting-ttl-ms` above 0 (default `0`, off), every KV-event-mode pick — [warm-up picks](../../reference/configuration.md#cache-aware-policy-options) aside — is booked on the chosen worker: the request's predicted uncached prefill and the prefix it is expected to leave cached there. A later request sharing that prefix sees the booked worker among its candidates before the engine has reported the blocks, so the burst follows the first pick instead of scattering.

A booking is a prediction, not confirmed engine state: it lasts at most the TTL, and a finished request releases its prefill charge early. Set the TTL a little above the engines' KV-event lag, so the engine's own reports have taken over before a booking lapses. Booked holders still go through steps 4 and 5 — a booked worker that heats up spills like any other holder — and tree- and hash-mode decisions are unaffected.

### Expected-Wait Selection

Misses, spills, KV-pressure fallbacks and ties among equally good candidates are all resolved by the scorer the `least_load` policy uses: the worker's queued and in-flight token work divided by its reported throughput, plus a penalty that grows as its KV cache fills. Misses and spills score only the eligible workers that are not hot by the spill gate; the KV-pressure fallback scores every eligible worker. Each dispatch is credited to the chosen worker until its next load report, so a burst of arrivals does not all land on the worker that looked idlest at the last poll. In KV-event mode, `--selection-accounting-ttl-ms` gives the cache lookup a counterpart to this credit, booking each pick's predicted prefill and prefix placement on the chosen worker ([Decision Flow](#decision-flow)). When no worker reports load, the scorer compares in-flight request counts. `cache_aware` runs the scorer with its built-in defaults; the `--least-load-*` flags configure only `--policy least_load`. See [Load Balancing](load-balancing.md) for the scoring details.

The credit is normally the request's whole prompt: its token count when known, otherwise the scorer's mean prefill of 1,024 tokens. With `--balance-uncached-credit` (off by default), a pick that lands on a worker holding the request's prefix is instead credited the prompt it still has to prefill — the token count less the tokens the worker holds, never under the mean prefill nor over the whole prompt. A hit on a long cached conversation is therefore not booked as the whole context's work and does not steer the next miss away from that worker. Misses, spills, KV-pressure fallbacks and decode picks keep the whole-prompt credit, and a request without token IDs keeps the mean-prefill credit.

### Tuning Knobs

| Flag (alias) | Default | Effect | Input |
|--------------|---------|--------|-------|
| `--cache-threshold` (`--cache-match-threshold`) | `0.3` | Tree affinity only when the match ratio is above this (0.0-1.0); in KV-event mode, the warm-up picks' cache-miss line ([Cache Threshold](#cache-threshold)) | Tree match; KV-event overlap |
| `--balance-abs-threshold` (`--spill-abs-threshold`) | `64` | Spill gate: caps the load-sized absolute margin over the fleet mean | In-flight counts and fresh pushed load reports |
| `--balance-rel-threshold` (`--spill-rel-threshold`) | `1.5` | Spill gate: multiple of the fleet mean (must be at least 1.0) | In-flight counts and fresh pushed load reports |
| `--balance-prefix-margin-tokens` | `0` (off) | Spill gate: raises a holder's absolute margin to its held-prefix tokens divided by this price, rounded up, up to `--balance-abs-threshold` | Matched prefix length |
| `--balance-uncached-credit` | `false` | Expected wait: credits a pick on a holder with the prompt it still has to prefill instead of the whole prompt ([Expected-Wait Selection](#expected-wait-selection)) | Matched prefix length |
| `--balance-token-usage-threshold` | `1.0` (off) | Skip affinity when the hottest backend's KV usage exceeds the coldest's by more than this | Backend KV usage |
| `--overload-token-usage-threshold` | `1.0` (off) | Skip affinity when any backend's KV usage exceeds this; best set high, for example `0.9` | Backend KV usage |
| `--overlap-decay` | `0.0` (off) | Divide a candidate's score by `1 + overlap_decay * x`, where `x` is its waiting-prefill backlog above the least-backlogged candidate, in blocks, per block of the request | Backend waiting-prefill tokens |
| `--selection-temperature` | `0.0` (argmax) | Softmax temperature over min-max normalized scores; spreads picks across near-equal candidates | Candidate scores |
| `--selection-accounting-ttl-ms` | `0` (off) | KV-event mode: books each pick's predicted prefill and prefix placement on the chosen worker for up to this long, so a burst sharing a new prefix follows its first pick ([Decision Flow](#decision-flow)) | Gateway dispatches |

The token-usage thresholds must be above 0 (a value of 1.0 or more disables them), and `--overlap-decay` and `--selection-temperature` must be 0 or more. In the trees every matched tenant starts with the same score, so `--selection-temperature` changes nothing there unless `--overlap-decay` separates them.

!!! warning "Per-model policies from worker labels"
    When the first worker registered for a model carries a `policy` label, that model gets its own policy. A `cache_aware` label inherits the flags on this page only when the gateway's `--policy` is also `cache_aware`. Otherwise the model runs built-in defaults: a `cache_threshold` of 0.5, a spill gate of 1.1x the mean with the absolute margin capped at 32 requests, eviction every 30 seconds, and a `max_tree_size` of 10,000.

    Under the classic policies the label builds a per-model policy instance. Under [Grand Central](load-balancing.md#grand-central) the gateway rebuilds the document the routing flags mean with a `cache_aware` profile of the model's own: at those same defaults when `--policy` is another policy, and from the flags on this page when `--policy` is `cache_aware`. Each labelled model's profile keeps a warm-up history of its own — the miss and hit counts behind the [`--worker-warmup-*` warm-up picks](../../reference/configuration.md#cache-aware-policy-options) — as the classic per-model instances do. Either way the label places only the model's single requests — PD and EPD legs keep their leg policies. Beside a supplied `--policy-spec`, no label is read.

### Backend Load Reports

The KV-pressure triggers, `--overlap-decay`, the expected-wait scorer and the [spill gate](#spill-gate) read the load reports the gateway polls from every worker each `--load-monitor-interval` seconds (default 10). gRPC workers also push load records between polls — attached to their KV-event batches, or on a loads-only stream when the servicer relays no KV events, as TRT-LLM's Rust servicer does not — and ZMQ workers stream them between polls; the spill gate reads only such fresh reports. `cache_aware` always receives the reports: polling is on by default, and `--disable-load-monitoring` still polls for load-aware policies, which include `cache_aware`.

| Signal | Used by | Reported by |
|--------|---------|-------------|
| KV-cache usage | Token-usage thresholds, expected wait | gRPC workers (SGLang, vLLM, TokenSpeed, and TRT-LLM under its Rust servicer) through `GetLoads`; ZMQ workers; HTTP SGLang and vLLM workers through `/v1/loads` or their Prometheus `/metrics` |
| Running and waiting requests | Spill gate (fresh reports), expected wait | Every load report |
| Waiting uncached (prefill) tokens | `--overlap-decay`, expected wait, the spill gate's queue test | SGLang, vLLM and TokenSpeed gRPC workers, and TRT-LLM under its Rust servicer — as the engine's own figure where the engine states one (TokenSpeed, and SGLang under its Python servicer), otherwise as the servicer's estimate from the requests it forwards; the deprecated Python TokenSpeed servicer reports none. ZMQ workers; HTTP workers only if their `/v1/loads` response includes it. |

A worker without a signal is never penalized for it: `--overlap-decay` skips it, and the KV-pressure check compares only the workers that reported.

---

## Block Size

`--block-size` (default 16) is the match granularity for token routing:

- **Token tree:** the page size. Matches count only whole pages, and prompts shorter than one page never match.
- **KV-event index:** the block size used to cut a request into blocks, until the model's real block size is known.

For the KV-event index, SMG uses the first of these that is available for the model:

| Source | Notes |
|--------|-------|
| Block size reported in the model's KV events | Learned from the stored blocks: the first stored block a worker's subscription receives replaces the provisional size, and a larger block raises it; a smaller block (hybrid engines publish partial entries at their hash granularity beside full blocks) never lowers it |
| `--block-size` | Router-wide fallback |

The worker spec's `kv_block_size` field seeds the model's block size until the KV events name it. Set `--block-size` to the engines' KV page size (SGLang `--page-size`, vLLM `--block-size`, TokenSpeed `--prefix-granularity`) and keep one page size per model. The token tree always uses `--block-size`; only the KV-event index learns from events.

---

## When Cache-Aware Routing Helps

<div class="grid" markdown>

<div class="card" markdown>

#### :material-check-circle: High Impact

- Multi-turn conversations with shared system prompts
- RAG applications with common document prefixes
- Batch processing with template-based prompts
- Multiple users with identical instructions

</div>

<div class="card" markdown>

#### :material-close-circle: Lower Impact

- Completely random, unique prompts
- Single-turn diverse queries
- Very short prompts, which leave little to reuse
- Highly variable system prompts

</div>

</div>

!!! note "Results vary by workload"
    Workloads with repeated prefixes (chatbots, RAG, agents) gain the most. With diverse, unique prompts, most requests are cache misses and `cache_aware` behaves like expected-wait load balancing.

---

## Tuning Guidelines

### Cache Threshold

`--cache-threshold` sets how much of a request must match a tree prefix before its holders are preferred:

| Value | Behavior | Use Case |
|-------|----------|----------|
| **Low (0.1-0.2)** | Affinity on shorter shared prefixes; more requests go to holders | Long shared prompts with varying suffixes |
| **Default (0.3)** | Balanced approach | Most deployments |
| **High (0.5-0.8)** | Affinity only on long matches; more requests are load-balanced | Diverse workloads |

!!! tip "Recommendation"
    Start with the default. The `smg_cache_aware_match_ratio` histogram shows how requests' match ratios are distributed, and therefore how many requests a threshold change would move. The threshold gates no KV-event or hash-index candidates; in KV-event mode it only marks a decision's overlap as thin for the warm-up picks.

### Spill Gate

`--balance-abs-threshold` and `--balance-rel-threshold` decide how busy a holder may get before its requests spill. Both margins must be exceeded, so the gate ignores small fluctuations at low load (absolute margin) without missing a deep queue at high load (relative margin). The same margins bound cache misses, which pick only among the workers under the gate.

The absolute margin adapts to the pool's load rather than sitting at the flag's value. It is the in-flight count's natural swing at the current fleet mean — two standard deviations, that is twice the square root of the mean, rounded up to whole requests — with a floor of 4 requests so a handful of requests on an otherwise idle fleet keep their affinity. `--balance-abs-threshold` caps the margin: the default of 64 leaves the swing in charge in most pools, a lower value spills sooner under heavy load, a value below 4 becomes the margin itself, and `0` disables the absolute test so the relative one decides alone. Because the margin shrinks with the mean, small pools balance too: at a fleet mean of 16 in-flight requests the margin is 8, so a holder spills above 24 in flight instead of above 80.

Where workers push load reports, the gate reads more than the gateway's own counts. A report fresher than six seconds — the load records gRPC workers push, riding their KV-event batches or a loads-only stream, and the reports ZMQ workers stream; the default 10-second poll is too old — raises a candidate's count to its reported running plus waiting requests, compared against the reported fleet mean with the same margins. A holder whose whole waiting queue is no more than the prefix it holds counts only its running requests, so a queue the hit will skip does not spill it. Fresh reports also add a queue test: a candidate whose waiting-prefill backlog exceeds the fleet's least-backlogged eligible worker by more than the prefix it holds there — at least the scorer's 1,024-token mean prefill — is hot even when its request counts pass.

`--balance-prefix-margin-tokens` (default `0`, off) additionally prices the prefix a spill gives up: with a price set, a holder's margin is raised to the request's held-prefix tokens divided by the price, rounded up, still capped by `--balance-abs-threshold`. A spill makes the target recompute the prefix, so a deep prefix — a long conversation's follow-up holds nearly all of its context — keeps its holder through a skew that moves a shallow one. A price near the typical prefill per request, for example `1024`, suits prefill pools serving long multi-turn sessions.

The price counts the holder's whole match even when the spill target holds part of it, and decode picks are never priced: a decode worker prefills nothing again. Without KV events the held length is the tree's routing history, not confirmed engine residency. `smg_cache_aware_prefix_margin_held_total` counts the picks the price alone kept on their holder.

| Scenario | Recommendation |
|----------|---------------|
| **Long shared prefixes, prefill-bound** | Higher `--balance-rel-threshold`, or price held prefixes with `--balance-prefix-margin-tokens` (hold affinity longer) |
| **Bursty, latency-sensitive traffic** | Lower thresholds (spill sooner; hot prefixes replicate faster) |
| **Uneven request sizes** | Also set `--balance-token-usage-threshold`, which request counts cannot replace |

### KV Pressure

Request counts miss long-context imbalance: a few long requests can fill one engine's KV cache. `--overload-token-usage-threshold` (for example `0.9`) stops cache affinity while any engine is that full, and `--balance-token-usage-threshold` (for example `0.5`) stops it while one engine is much fuller than another. The request then goes to the lowest-expected-wait worker, which already accounts for KV usage. Unlike `--worker-overload-token-usage`, which removes a worker from routing entirely, these flags only suspend affinity.

### Memory

`--max-tree-size` bounds each model's string tree (characters) and token tree (tokens). When `smg_cache_tree_chars` or `smg_cache_tree_tokens` sits at the budget, eviction is trimming the working set; raise the budget if memory allows. `--eviction-interval` sets how often eviction runs (and, in hash mode, the placement sweep).

---

## Monitoring

### Key Metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `smg_cache_aware_policy_branch_total` | counter | `selection`, `branch` | Decisions by branch. Tree mode: `tree_match` (affinity kept), `spill` (the match cleared the threshold but the request went to a worker outside the matched set), `expected_wait_fallback` (match ratio at or below `--cache-threshold`), `first_healthy_fallback` (no worker could be selected). KV-event mode: `event_hit`, `event_miss`, `event_spill`, and the warm-up picks `warmup_slice` and `warmup_divert`. `selection` is the `--selection-policy` name (`cache-aware-default` by default), or `engine` where [Grand Central](load-balancing.md#grand-central) placed the request |
| `smg_cache_aware_prefix_margin_held_total` | counter | none | Affinity picks kept on their holder only by the held prefix's price (`--balance-prefix-margin-tokens`); the swing-sized margin alone would have spilled them |
| `smg_cache_aware_match_ratio` | histogram | `selection` | Predicted overlap of each decision: in tree mode the best prefix match ratio, whatever branch the decision took; in KV-event mode the chosen worker's cached blocks over the request's blocks (0 when it holds none). Buckets `0`, `0.1`, ... `1.0` |
| `smg_selection_decisions_total` | counter | `selection`, `outcome` | Prefill and single-worker picks of tree- and KV-event-mode decisions, by outcome against the deepest prefix a read worker held at the decision: `miss`, `deepest_holder`, `shallower_holder`, `non_holder`, `not_deepest` |
| `smg_selection_time_to_first_token_seconds` | histogram | `model`, `selection`, `outcome` | Time to first token of streamed gRPC answers, by the pick's selection policy and outcome |
| `smg_cache_tree_chars` | gauge | `model` | String-tree size in characters, summed across workers |
| `smg_cache_tree_tokens` | gauge | `model` | Token-tree size in tokens, summed across workers |
| `smg_cache_tree_tenants` | gauge | `model`, `tree` | Workers (tenants) tracked by the model's `string` or `token` tree |
| `smg_cache_placement_entries` | gauge | `model` | Hash-mode heads with a live holder |
| `smg_kv_event_subscription_failures_total` | counter | `worker`, `reason` | KV-event subscription tasks that failed: `panic`, `join_error`, `intern_failed` |
| `smg_engine_cache_hit_rate` | gauge | `worker`, `model`, `dp_rank`, `role` | Engine-reported prefix cache hit rate, from the load poll |
| `smg_engine_token_usage` | gauge | `worker`, `model`, `dp_rank`, `role` | Engine-reported KV usage, the signal the token-usage thresholds read |
| `smg_worker_requests_active` | gauge | `worker` | In-flight requests per worker, the spill gate's gateway-side input |

The branch counter and the match-ratio histogram cover tree- and KV-event-mode decisions; hash-mode and KV-pressure decisions appear only in the debug log. The tree gauges update after each eviction cycle, and the placement gauge after each hash-mode sweep. See the [Metrics Reference](../../reference/metrics.md) for all gateway metrics.

### Debug Logs

With `RUST_LOG=info,smg::policies::cache_aware=debug` (which overrides `--log-level`), each tree and hash decision logs a `Cache-aware selection` line with its `index`, `branch`, `worker` and `model_id`. Tree decisions add `matched_ratio` and `threshold`, plus `matched_units` and `input_units` — the lengths of the matched prefix and the request, in UTF-8 bytes for the string tree and tokens for the token tree. They also add `credited_units`, how much of that prefix the chosen worker is expected to have cached: `matched_units` on `tree_match`, `0` on every other branch. Hash decisions add `level`, the matched boundary (`0` on the fallback branches).

When [KV pressure](#kv-pressure) suspends affinity outside hash mode, the `Cache-aware selection` line carries only `branch` (`kv_pressure_expected_wait`), `worker` and `model_id`; in hash mode the pressure fallback is an ordinary hash decision with that branch.

KV-event decisions log an `Event-driven routing` line with its `branch`, `worker`, `overlap_blocks`, `request_blocks`, `policy` (the `--selection-policy` name) and `model_id`. Warm-up picks (controlled by the [`--worker-warmup-*` flags](../../reference/configuration.md#cache-aware-policy-options), on by default) log `Cache miss routed to a warming worker` or `Cache hit diverted to a thin worker` instead.

For a dispatch's full decision record in the log (candidates, gates, scores, the prediction and the chosen worker), or its reduced per-selection record in the `x-smg-cache-trace` response header (omitted when it would exceed 2048 bytes or is not plain ASCII), see [Routing Trace Variables](../../reference/configuration.md#routing-trace-variables).

### Useful PromQL Queries

<div class="grid" markdown>

<div class="card" markdown>

#### Affinity Hit Share (Tree Mode)

```promql
sum(rate(smg_cache_aware_policy_branch_total{branch="tree_match"}[5m]))
/
sum(rate(smg_cache_aware_policy_branch_total{
  branch=~"tree_match|spill|expected_wait_fallback|first_healthy_fallback"}[5m]))
```

</div>

<div class="card" markdown>

#### Spill Share (Tree Mode)

```promql
sum(rate(smg_cache_aware_policy_branch_total{branch="spill"}[5m]))
/
sum(rate(smg_cache_aware_policy_branch_total{
  branch=~"tree_match|spill|expected_wait_fallback|first_healthy_fallback"}[5m]))
```

</div>

<div class="card" markdown>

#### Median Match Ratio

```promql
histogram_quantile(0.5,
  sum by (le) (rate(smg_cache_aware_match_ratio_bucket[5m])))
```

</div>

<div class="card" markdown>

#### Engine Prefix Cache Hit Rate

```promql
avg by (worker) (smg_engine_cache_hit_rate)
```

</div>

<div class="card" markdown>

#### Load Distribution

```promql
stddev(smg_worker_requests_active) /
avg(smg_worker_requests_active)
```

</div>

<div class="card" markdown>

#### Tree Size per Model

```promql
max by (model) (smg_cache_tree_tokens)
```

</div>

</div>

### Signals to Watch

| Signal | Meaning | Action |
|--------|---------|--------|
| Spill share rising | Hot prefixes are saturating their holders | Add capacity; if spills happen at low load, raise `--balance-rel-threshold` or price held prefixes with `--balance-prefix-margin-tokens` |
| Mostly `expected_wait_fallback` | Few requests share prefixes above the threshold | Check the match-ratio histogram; lower `--cache-threshold`, or accept load-based routing |
| High tree match ratios but low `smg_engine_cache_hit_rate` | Tree predictions do not match engine state (evicted prefixes, mismatched page size) | Align `--block-size` with the engines; stream KV events from gRPC workers |
| Tree gauges pinned at `--max-tree-size` | Eviction is trimming the working set | Raise `--max-tree-size` if memory allows |
| `smg_kv_event_subscription_failures_total` increasing | A worker's KV-event stream stopped feeding the index | Check the gateway logs for that worker |

---

## Running Several Gateways

Each gateway keeps its own trees and hash index. Without [mesh synchronization](#mesh-state-synchronization), gateways learn affinity independently, and the same prefix can end up cached on different workers by different gateways. The KV-event index is not affected: every gateway subscribes to every worker and sees the same engine events.

If you do not enable mesh, you can keep each client on one gateway with session affinity at the external load balancer:

=== "NGINX"

    ```nginx
    upstream smg {
        hash $http_x_user_id consistent;  # Affinity by user
        server smg-1:30000;
        server smg-2:30000;
    }
    ```

=== "HAProxy"

    ```haproxy
    backend smg
        balance hdr(X-User-ID)
        hash-type consistent
        server smg-1 smg-1:30000 check
        server smg-2 smg-2:30000 check
    ```

=== "Kubernetes"

    ```yaml
    apiVersion: networking.k8s.io/v1
    kind: Ingress
    metadata:
      annotations:
        nginx.ingress.kubernetes.io/upstream-hash-by: "$http_x_user_id"
    ```

---

## Mesh State Synchronization

With mesh HA enabled (`--enable-mesh`), gateways share tree updates:

- When a tree lookup records the chosen worker, the gateway broadcasts a compact delta: the tree kind, a hash of the request's path, and the chosen worker. Deltas are batched per model and gossip round. Inserts made by the KV-pressure fallback are not broadcast.
- A peer that already knows the path adds the worker as a tenant. A peer that does not requests a repair from a random live peer, which sends that model's tree in pages.
- Only the string and token trees are synchronized. The KV-event index (each gateway subscribes to the engines itself) and the hash index (`--cache-index hash`) stay local to each gateway.
- ZMQ workers are never shared with peers, so they receive traffic only from the gateway that registered them. A prefix whose only holder is another gateway's ZMQ worker routes like a cache miss.

Synchronization is best effort and approximate: trees on different gateways can differ. Inserts are shared but evictions are not: each gateway evicts its own trees against its own `--max-tree-size`. Each delta batch is sent once; a batch that cannot be delivered right away, for example because a peer's stream is backed up, is dropped and not resent. The peer catches up only through a repair, which starts the next time a delta names a path it does not know. A repair that makes no progress for 5 seconds is retried, preferably with another peer, up to three times, then abandoned until the next unknown path. A gateway can also route a few requests before a peer's delta arrives. For mesh setup and configuration, see [High Availability](../architecture/high-availability.md).

---

## Comparison with Other Policies

| Aspect | cache_aware | prefix_hash | consistent_hashing |
|--------|-------------|-------------|-------------------|
| **Affinity key** | Longest prefix in the tree, engine-reported blocks, or boundary heads (hash index) | Hash of the first `--prefix-token-count` tokens, or of the deepest `--cache-boundaries` head | `X-SMG-Routing-Key` header |
| **Memory** | Up to `--max-tree-size` per model and tree | Hash ring, O(workers) | Hash ring, O(workers) |
| **Learns from traffic** | Yes | No | No |
| **Load balancing** | Per-request spill gate, expected-wait fallback, optional KV-pressure triggers | Load factor and absolute threshold, then least loaded | None |

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-scale-balance: Load Balancing

Compare all available routing policies.

[Load Balancing →](load-balancing.md)

</div>

<div class="card" markdown>

### :material-lightning-bolt: KV Events

Route on what the engines actually cached.

[KV Events Cache-Aware Routing →](../../getting-started/kv-events-cache-aware.md)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Complete list of routing metrics.

[Metrics Reference →](../../reference/metrics.md)

</div>

</div>

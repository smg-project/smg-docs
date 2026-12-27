---
title: Tokenizer Caching
---

# Tokenizer Caching

SMG provides a two-level tokenizer cache that reduces tokenization overhead for repeated content. It applies only where the gateway tokenizes: requests to gRPC and ZMQ workers, and `/v1/tokenize`. The flags cover the tokenizers the gateway loads at startup and for each worker's model; a tokenizer added with `POST /v1/tokenizers` is loaded without the cache.

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- Using gRPC or ZMQ workers (tokenization happens at the gateway)
- A tokenizer the gateway can load: from `--model-path` or `--tokenizer-path`, or loaded automatically for each gRPC or ZMQ worker's model

</div>

---

## How It Works

| Cache Level | Strategy | Best For |
|-------------|----------|----------|
| **L0** (Exact Match) | Hash-based O(1) lookup for identical whole inputs | Identical prompts, such as repeated batch inputs or resent requests |
| **L1** (Prefix Match) | Boundary-aligned prefix matching, tokenizes only the suffix | Multi-turn conversations, growing contexts |

On a multi-turn conversation, L1 avoids re-tokenizing the entire history — only new messages are tokenized.

An L1 lookup scans the whole input on the thread handling the request, so L1 helps when requests mostly arrive with long cached prefixes and can cost more than it saves when they don't; see [L1 Sizing](#l1-sizing).

---

## Enable Caching

Both cache levels are disabled by default. Enable them with CLI flags:

### L0 Only (Exact Match)

Best for workloads that send the same whole prompt many times (batch processing, resent requests):

```bash
smg \
  --worker-urls grpc://worker:50051 \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-l0-max-entries 10000
```

### L0 + L1 (Exact + Prefix Match)

Best for multi-turn chat applications:

```bash
smg \
  --worker-urls grpc://worker:50051 \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-l0-max-entries 20000 \
  --tokenizer-cache-enable-l1 \
  --tokenizer-cache-l1-max-memory 104857600
```

---

## Configuration Reference

### L0 Cache

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--tokenizer-cache-enable-l0` | `false` | Enable exact match cache |
| `--tokenizer-cache-l0-max-entries` | `10000` | Maximum number of cached entries |
| `--tokenizer-cache-l0-max-memory` | `268435456` (256 MiB) | Byte budget for cached texts, token IDs, and per-entry overhead |

Each entry keeps the full input text and its token IDs, so its size grows with prompt length. With L0 enabled, both limits must be greater than 0.

### L1 Cache

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--tokenizer-cache-enable-l1` | `false` | Enable prefix match cache |
| `--tokenizer-cache-l1-max-memory` | `52428800` (50 MB) | Maximum memory in bytes |

With L1 enabled, the memory limit must be greater than 0.

---

## Memory Planning

### L0 Sizing

L0 caps both the number of entries and their total bytes. Each entry is charged its text bytes plus 4 bytes per token plus a small fixed overhead. When a new entry would pass either bound, SMG evicts approximately least recently used entries (sampling 8 at a time). An input whose entry alone would take more than a quarter of the byte budget is not cached at all.

Size `--tokenizer-cache-l0-max-entries` from the number of distinct whole prompts that repeat in your traffic, and `--tokenizer-cache-l0-max-memory` from the memory you can spare. The budget counts the cache's contents, not process memory, so watch process memory as you raise either limit.

### L1 Sizing

| Memory | Recommended For |
|--------|-----------------|
| 25 MB | Memory-constrained environments |
| 50 MB | Standard deployments (default) |
| 100 MB | Multi-turn conversation heavy |
| 200 MB | Long context applications |

On a miss, L1 stores entries for a selection of the input's special-token boundaries, not all of them: geometrically spaced checkpoints — each stored prefix at least doubling the token length of the one before — plus the input's deepest boundary. Each entry holds the token IDs of the whole prefix up to its boundary. On a hit it stores the prefix up to the input's own deepest boundary when that boundary lies past the match, so each turn of a conversation leaves the entry its next turn matches. When boundaries lie between the match and the deepest, it also stores a speculative entry at the boundary right after the match; eviction removes that entry ahead of matched entries unless another request matches it first.

Because each entry holds the token IDs of its whole prefix, every turn of a conversation stores that conversation's history again: a conversation's cache footprint grows in proportion to its length times its turns.

Each entry is charged 4 bytes per token of its prefix plus a small fixed overhead — entries keep token IDs, not text. With the geometric spacing, a miss's entries together hold at most about twice the tokens of its deepest prefix, and hits as well as misses grow the cache toward the memory bound.

Every lookup — hit or miss — scans the whole input for special-token boundaries and computes a key at each one, on the thread handling the request. That cost grows with the text's length, and the encoder's thread pool does not shorten it: the pool serves only the encoding itself.

A hit pays the lookup back by skipping the encode of the matched prefix, so L1 helps when requests arrive with long cached prefixes: the next turn of a conversation reaching the same process while the turn before is still cached, or a request repeating a system prompt (with its tool schemas) that many requests share.

A request whose cached prefix is short relative to its text — a new conversation behind a shared system prompt, a turn served by another replica, a turn whose prefix was evicted — pays the lookup and the stores on top of encoding most of its text, and can take longer than with the cache off. If such requests dominate, leave L1 disabled.

---

## Recommended Configurations

=== "High-Throughput Chat"

    For workloads that resend identical prompts:

    ```bash
    smg \
      --worker-urls grpc://worker:50051 \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --tokenizer-cache-enable-l0 \
      --tokenizer-cache-l0-max-entries 50000
    ```

=== "Multi-Turn Conversations"

    For chat applications with growing conversation history:

    ```bash
    smg \
      --worker-urls grpc://worker:50051 \
      --model-path Qwen/Qwen2.5-7B-Instruct \
      --tokenizer-cache-enable-l0 \
      --tokenizer-cache-l0-max-entries 20000 \
      --tokenizer-cache-enable-l1 \
      --tokenizer-cache-l1-max-memory 104857600
    ```

=== "Memory-Constrained"

    Moderate benefit with minimal memory (a 64 MiB L0 byte budget):

    ```bash
    smg \
      --worker-urls grpc://worker:50051 \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --tokenizer-cache-enable-l0 \
      --tokenizer-cache-l0-max-entries 5000 \
      --tokenizer-cache-l0-max-memory 67108864
    ```

---

## Monitor Cache Activity

SMG exports cache counters on its Prometheus endpoint, each labeled by `layer` (`l0` or `l1`): `smg_tokenizer_cache_lookups_total` (with a `result` label, `hit` or `miss`), `smg_tokenizer_cache_evictions_total`, and `smg_tokenizer_cache_reused_bytes_total`. Check each layer's hit ratio:

```promql
sum by (layer) (rate(smg_tokenizer_cache_lookups_total{result="hit"}[5m]))
/
sum by (layer) (rate(smg_tokenizer_cache_lookups_total[5m]))
```

A low hit ratio together with a steady eviction rate means the cache is too small for the workload. See the [Metrics Reference](../reference/metrics.md#tokenizer-cache-metrics) for the full definitions.

---

## Next Steps

- [Tokenizer Caching Concepts](../concepts/performance/tokenizer-caching.md) — Cache architecture, special token boundaries, monitoring metrics, PromQL queries
- [gRPC Workers](grpc-workers.md) — Enable gateway-level tokenization with gRPC mode
- [Load Balancing](load-balancing.md) — Choose a routing policy (cache-aware routing uses tokenizer results)

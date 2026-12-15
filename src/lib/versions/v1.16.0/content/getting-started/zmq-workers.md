---
title: ZMQ Direct Workers
---

# ZMQ Direct Workers

SMG can connect straight to the engine core over ZMQ. No engine HTTP server or gRPC servicer sits in the path: the engine runs headless (scheduling and model execution only), SMG does everything else — tokenization, chat templates, parsing, stop handling, and routing — and the two exchange token IDs over ZMQ sockets: local `ipc://` sockets when they share a host, or plain `tcp://` sockets to an engine on another host on a trusted network.

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- For `ipc://` workers, SMG and the engine on the same host (in containers, they must share a network namespace, as in one pod, and a volume for the socket directory); a `tcp://` worker serves an engine on another host (see [Workers on Another Host](#workers-on-another-host))
- vLLM, TokenSpeed, or SGLang (see [Supported Engines](#supported-engines))
- A HuggingFace model ID or local model path for SMG's `--model-path`: over ZMQ the engine reports neither its model name nor a tokenizer

</div>

---

## When to Use ZMQ

| | HTTP | gRPC | ZMQ |
|---|------|------|-----|
| Worker URL | `http://host:port` | `grpc://host:port` | `ipc:///path` or `tcp://host:port` |
| Engine-side process | Engine's OpenAI-compatible server | Engine with a gRPC servicer | Headless engine core only |
| Tokenization, chat templates, parsers | Engine | Gateway | Gateway |
| Engine location | Any reachable host | Any reachable host | Same host (`ipc://`) or a trusted network (`tcp://`) |
| Prefill-decode disaggregation | Yes | Yes | TokenSpeed only |
| KV-event stream for cache-aware routing | No | Yes | No |

Compared with gRPC, the direct path drops the servicer process, a serialization round-trip, and a context switch per message. The `ipc://` form is the same-host fast path; a `tcp://` worker reaches an engine on another host, but its sockets carry no authentication or TLS, so it belongs on a trusted network. Use [gRPC](grpc-workers.md) for authenticated cross-host links, or when you need KV-event routing, embeddings, vLLM or SGLang disaggregation, or vLLM engine admin operations (see [Limits](#limits)).

---

## How It Works

For each ZMQ worker URL:

1. For `ipc://<path>`, SMG binds two data-plane sockets, `ipc://<path>-in.sock` (requests) and `ipc://<path>-out.sock` (outputs), plus a handshake listener at `tcp://127.0.0.1:<port>`, where the port is derived from `<path>` (see [Handshake Address](#handshake-address)). For `tcp://<host>:<port>`, SMG binds the handshake at that address itself and the two data-plane sockets on OS-assigned ports of the same host (see [Workers on Another Host](#workers-on-another-host)).
2. The headless engine dials the handshake address. SMG answers with the data-plane addresses (a HELLO, INIT, READY exchange); the engine connects to them and reports its context length and data-parallel size.
3. SMG marks the worker ready as soon as the handshake completes.
4. Requests go to the engine as token IDs. Outputs come back as token IDs, with the engine's scheduler load piggybacked on the output batches.

The engine never sees text, so SMG also does the work that the engine's API server or gRPC servicer would otherwise do:

| Task | What SMG does |
|------|---------------|
| Tokenization, chat templates, reasoning and tool-call parsing | Same as in [gRPC mode](grpc-workers.md) |
| String stops | Sends a stop string that encodes to a single token as a stop token ID, and matches longer stop strings on the decoded text and trims them. For Harmony (gpt-oss) models, stops are matched on the parsed channel text |
| EOS (vLLM) | Attaches the model's EOS token IDs to every request: from `config.json` and `generation_config.json` when `--model-path` is a local directory, otherwise from the tokenizer. TokenSpeed and SGLang stop at EOS on their own |
| Default `max_tokens` (vLLM) | Uses the context length the engine reported at handshake minus the prompt length |
| `n > 1` | Sends `n` single-sample requests and merges the results; an explicit `seed` becomes `seed + i` for sample `i`, so samples differ but stay reproducible (vLLM and TokenSpeed; the SGLang wire carries no `seed`) |
| Data-parallel ranks | A group of engines behind one worker URL registers as one routable worker per rank by default, each pinning its requests to its rank; a group kept as one grouped worker gets the least-loaded engine per request, or the sticky key's engine under `--grouped-dp-sticky hash` (see [Data-Parallel Engines](#data-parallel-engines)) |

---

## Supported Engines

| Engine | Runtime | Headless engine command | Notes |
|--------|---------|-------------------------|-------|
| vLLM | `vllm` | `vllm serve <model> --headless ...` | Assumed when a ZMQ worker declares no runtime |
| TokenSpeed | `tokenspeed` | `python -m tokenspeed.cli serve --headless ...` | Must be declared. Needs `--grammar-backend xgrammar` for structured outputs (checkpoints TokenSpeed defaults to xgrammar enforce without it) and `--enable-output-logprobs` for logprobs |
| SGLang | `sglang` | `python -m smg_grpc_servicer.sglang.headless ...` | Must be declared. Needs `smg-grpc-servicer[sglang]` (SGLang 0.5.21 or newer): its plugin dials SMG from inside the scheduler, and SGLang itself is unchanged |

All of these engines use the same handshake, so SMG can't tell which one dialed in. Declare the runtime with `--backend` (startup workers) or `runtime_type` (worker API). A ZMQ worker without a runtime is treated as vLLM, and SMG logs `runtime_type unspecified for ZMQ worker; defaulting to vLLM EngineCore`.

These are the only three ZMQ runtimes: `smg serve` accepts `--connection-mode zmq` only with `--backend vllm`, `--backend tokenspeed`, or `--backend sglang`, and the gateway rejects any other runtime with `ZMQ worker ... has unsupported runtime ...: only vllm, tokenspeed and sglang are supported over the ZMQ direct backend`. TensorRT-LLM and MLX can't use ZMQ; connect those engines over [gRPC](grpc-workers.md).

SMG never refuses an engine for its version, but it does check wire layout. An engine can declare the field order of its positional (array-encoded) request structs in its ready response — the SGLang launcher does — and SMG compares the fields it encodes against that order once per engine at connect, before the first request. If a field sits in a different slot than the one SMG encodes it in, the connection fails with a `wire layout mismatch` error naming the engine, the struct, and the field that differs (for example, that `SamplingParams` field 2 is `stop_token_ids` on SMG's side and `watermark` on the engine's). An engine release whose wire moved under SMG is refused at connect rather than failing every request one by one.

Only the fields SMG sends are compared, so an engine release that appends new fields after them still connects, and an engine that declares no layouts connects unchecked. SMG's decoders likewise accept fields that newer engine releases append. SMG's CI runs the ZMQ suites against vLLM 0.31.0, SGLang 0.5.21, and a pinned TokenSpeed revision.

How a vLLM engine reads one request field — an add-request's prompt token IDs — depends on its release. SMG reads the vLLM version the engine reports at the handshake and writes each engine's requests in the form its release reads: an `int32` array for 0.34 and later, a list of integers for earlier releases and for a version that names no release (a vLLM source build reports `dev`). The choice is per engine: during a rolling engine upgrade, the ranks of an [engine group](#data-parallel-engines) can report releases on both sides of 0.34, and each rank is sent the form its own release reads. Such a group logs `the engines of this connection declare different layouts ...` once, which is expected mid-upgrade.

0.34 is the newest vLLM release whose add-request SMG has been checked against. A release above it still connects: it is sent 0.34's form, and SMG logs a warning as the engine connects. If the newer release changed the add-request, the engine's input thread ends at the first request it can't decode and every later request fails, so serve such an engine with an SMG release that has been checked against its vLLM release. Only vLLM picks a request form from the reported version; a TokenSpeed or SGLang wire layout comes only from what the engine declares in its ready response.

---

## Quick Start with `smg serve`

`smg serve --connection-mode zmq` starts headless engines and the gateway together:

=== "vLLM"

    ```bash
    smg serve \
      --backend vllm \
      --connection-mode zmq \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --router-model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "TokenSpeed"

    ```bash
    smg serve \
      --backend tokenspeed \
      --connection-mode zmq \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --router-model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "SGLang"

    ```bash
    smg serve \
      --backend sglang \
      --connection-mode zmq \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

!!! warning "Pass `--router-model-path` for vLLM and TokenSpeed"
    vLLM and TokenSpeed take the model as `--model`, which `smg serve` does not forward to the gateway. Over ZMQ the gateway gets the model name and tokenizer only from its own model path, so without `--router-model-path` the worker registration fails with `ZMQ worker ... has no model identity`. SGLang takes the model as `--model-path`, which `smg serve` parses itself and forwards, so the SGLang tab needs no `--router-model-path`.

What `smg serve` sets up in ZMQ mode:

| Item | Behavior |
|------|----------|
| Worker URL | `ipc://<socket dir>/engine-<worker port>` per replica. The socket directory is `$SMG_ZMQ_SOCKET_DIR`, default `/tmp/smg-zmq-<uid>` |
| Engine command | A headless engine that dials the handshake port derived from its worker URL (commands below) |
| TokenSpeed defaults | Adds `--grammar-backend xgrammar` and `--enable-output-logprobs` unless you pass your own value for either flag |
| Engine health wait | Skipped. The gateway starts at once, and `/readiness` returns 503 until a worker has completed its handshake and the tokenizer has loaded |
| Gateway runtime | `--backend` is forwarded so the gateway speaks the engine's wire protocol |
| Replicas | `--data-parallel-size N` starts `N` independent single-engine workers, each with its own socket path and GPU slice. The launch stops early if two replicas' paths derive the same handshake port (`ZMQ handshake port collision on ...`); change `--worker-base-port` |
| Engine groups | An engine-level `--data-parallel-size N` passed after `--` (vLLM and TokenSpeed) starts each worker's engine as an `N`-engine group on one socket set and hands the gateway the count, so each group registers as one worker per rank (see [Data-Parallel Engines](#data-parallel-engines)) |

The launcher builds these engine commands. If you pass a flag the launcher sets, your copy is dropped, except for the engine-level `--data-parallel-size`, whose value the launcher adopts as the group size, and the two TokenSpeed defaults above, where your value is used:

```text
# vLLM
python -m vllm.entrypoints.cli.main serve <model> --headless \
  --data-parallel-size 1 --data-parallel-size-local 1 \
  --data-parallel-address 127.0.0.1 --data-parallel-rpc-port <handshake port>

# TokenSpeed
python -m tokenspeed.cli serve --headless --model <model> \
  --port <worker port> --dist-init-addr 127.0.0.1:<store port> \
  --data-parallel-address 127.0.0.1 --data-parallel-rpc-port <handshake port> \
  --zmq-engine-index 0 --grammar-backend xgrammar --enable-output-logprobs

# SGLang
python -m smg_grpc_servicer.sglang.headless \
  --zmq-handshake-address tcp://127.0.0.1:<handshake port> --zmq-engine-index 0 \
  --model-path <model> --port <worker port>
```

With `--backend sglang`, the launcher refuses an engine-level `--dp-size` above 1 with `--dp-size > 1 is not supported over the SGLang ZMQ wire yet; use --connection-mode grpc for data parallelism`.

To shape the groups yourself, start the engines manually and register them with `smg launch --engine-count` (see [Data-Parallel Engines](#data-parallel-engines)).

---

## Manual Setup with `smg launch`

### Socket Path

Pick a path for each worker, for example `ipc:///tmp/smg-zmq/engine-0`. SMG creates the parent directory with mode `0700` if it doesn't exist. An existing directory must be a real directory (not a symlink) owned by the user SMG runs as, or SMG refuses to bind, so don't place sockets directly in a shared directory such as `/tmp`. The engine must be able to reach the directory: run it as the same user, or create the directory yourself with the access the engine needs.

Before binding, SMG deletes any socket files already at `<path>-in.sock` and `<path>-out.sock`, treating them as leftovers from an earlier gateway run. Give each gateway process its own socket paths: a second gateway configured with the same worker URL would delete the first one's live sockets.

### Handshake Address

SMG binds the handshake on `127.0.0.1` at a port in 20000–29999, computed from the path after `ipc://` as `20000 + FNV-1a-64(path) mod 10000`. Compute it before starting the engine:

```bash
python3 - <<'EOF'
path = "/tmp/smg-zmq/engine-0"  # the worker URL without "ipc://"
h = 0xCBF29CE484222325
for b in path.encode():
    h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
print(20000 + h % 10000)
EOF
```

For this path it prints `22670`. SMG also logs the address when it binds:

```text
Binding ZMQ client for worker ipc:///tmp/smg-zmq/engine-0 (handshake=tcp://127.0.0.1:22670, engines=Declared)
```

`engines=` shows how many engines the handshake waits for: `Exactly(N)` for a worker given an explicit engine count, or `Declared` when the gateway takes the count from the first engine to dial (see [Data-Parallel Engines](#data-parallel-engines)).

Two paths can hash to the same port; SMG rejects the second worker at registration. Workers added through the [worker API](#register-workers-at-runtime) can set a fixed `zmq_handshake_address` instead.

### Workers on Another Host

A worker URL `tcp://<host>:<port>` serves an engine on another host. SMG binds the handshake at that address itself — the URL is the address the engines dial, so such a worker takes no separate `zmq_handshake_address` — and binds the input and output sockets on OS-assigned ports of the same host, which the handshake hands the engines. Name a host the engines can reach: a wildcard such as `0.0.0.0` is refused. Start the engine with `--data-parallel-address <host>` and `--data-parallel-rpc-port <port>` (for the SGLang launcher, `--zmq-handshake-address tcp://<host>:<port>`).

These sockets carry no authentication or TLS: anything that reaches the ports can submit requests or read outputs, so keep `tcp://` workers on a trusted network. The socket-directory and stale-socket-file rules above apply only to `ipc://` workers.

### Start the Engine

=== "vLLM"

    ```bash
    vllm serve meta-llama/Llama-3.1-8B-Instruct \
      --headless \
      --data-parallel-size 1 \
      --data-parallel-size-local 1 \
      --data-parallel-address 127.0.0.1 \
      --data-parallel-rpc-port 22670
    ```

=== "TokenSpeed"

    ```bash
    python -m tokenspeed.cli serve \
      --headless \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --data-parallel-address 127.0.0.1 \
      --data-parallel-rpc-port 22670 \
      --zmq-engine-index 0 \
      --grammar-backend xgrammar \
      --enable-output-logprobs
    ```

    Without `--grammar-backend`, TokenSpeed turns its grammar backend on only for checkpoints it defaults to xgrammar; the rest run with `none`, and the engine then refuses a request that needs constrained decoding — a forced `tool_choice` or a `json_schema` response format — at admission, as a TokenSpeed engine abort (see [Limits](#limits)). `--grammar-backend xgrammar` turns enforcement on for any model. Output logprobs are off by default. When several TokenSpeed engines share a host, give each its own `--port`; TokenSpeed derives its internal control ports from it.

=== "SGLang"

    ```bash
    python -m smg_grpc_servicer.sglang.headless \
      --zmq-handshake-address tcp://127.0.0.1:22670 \
      --zmq-engine-index 0 \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --port 31000
    ```

    The launcher comes with `pip install "smg-grpc-servicer[sglang]"` and starts SGLang's own scheduler ranks with no HTTP server, tokenizer manager, or detokenizer; the package's plugin dials SMG's handshake from inside the scheduler once the model has loaded. Every flag other than the two `--zmq-*` options is an ordinary SGLang server arg. When several SGLang engines share a host, give each its own `--port`; SGLang derives its internal control ports from it.

Add your usual engine flags, such as `--tensor-parallel-size`.

### Start the Gateway

```bash
smg launch \
  --worker-urls ipc:///tmp/smg-zmq/engine-0 \
  --backend vllm \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 30000
```

Use `--backend tokenspeed` or `--backend sglang` to match the engine. `--model-path` is required: it names the model and loads the tokenizer.

SMG binds the sockets as soon as it registers the worker, then waits up to `--zmq-startup-timeout-secs` (default 3600 seconds; with `smg serve`, `--router-zmq-startup-timeout-secs`) for each handshake message. SMG sees nothing from the engine except those messages, so this one bound must cover everything the engine does between its HELLO and its READY — loading weights, profiling the KV cache, capturing graphs. `--worker-startup-timeout-secs` bounds registration, not the handshake. If the handshake fails, the next health probe starts a new attempt. An engine that dialed in during an earlier attempt still connects: the new attempt accepts its READY.

To serve several engines, list one `ipc://` (or `tcp://`) URL per engine. They are independent workers balanced by `--policy`.

### Register Workers at Runtime

Add a ZMQ worker to a running gateway with `POST /workers`. An `ipc://` or `tcp://` scheme selects ZMQ, so `connection_mode` can be left out:

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{
    "url": "ipc:///tmp/smg-zmq/engine-1",
    "runtime_type": "tokenspeed"
  }'
```

ZMQ-related worker fields:

| Field | Description |
|-------|-------------|
| `url` | `ipc://<path>` (the path is required), or `tcp://<host>:<port>` for an engine on another host |
| `runtime_type` | `vllm`, `tokenspeed`, or `sglang` (`runtime` is accepted as an alias). Unset means vLLM |
| `zmq_handshake_address` | A `tcp://` address to bind for the handshake instead of the one derived from an `ipc://` path. Rejected on non-ZMQ workers and on `tcp://` workers, whose URL is already the address their engines dial |
| `dp_size` | Number of data-parallel engines that dial the worker's socket set; the handshake awaits exactly this many. A count above 1 registers one [rank worker](#rank-workers) per engine (a prefill, decode, or encode worker keeps one [grouped worker](#data-parallel-engines) when its role's DP awareness is off). If omitted, the handshake takes the group size declared by the first engine to dial (one for an engine that declares none), and a connected group is expanded into rank workers when every rank can take a pin. Leave `dp_rank` unset |
| `labels.model_path` | Model ID and tokenizer source, for gateways started without `--model-path` |

`zmq_handshake_address` pairs a worker with an engine that dials a fixed address. A TokenSpeed engine started without `--data-parallel-rpc-port` dials `tcp://127.0.0.1:30500`, so this worker pairs with it:

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{
    "url": "ipc:///tmp/smg-zmq/tokenspeed-0",
    "runtime_type": "tokenspeed",
    "zmq_handshake_address": "tcp://127.0.0.1:30500"
  }'
```

Registration runs in the background (the API answers `202 Accepted`), so a rejected worker shows up only in the gateway log; see [Troubleshooting](#troubleshooting). For the full request schema, see [Worker Management](../reference/api/admin.md#worker-management).

---

## Data-Parallel Engines

There are three ways to run data parallelism over ZMQ:

- **Replicas:** several single-engine workers, each with its own socket path. The gateway's routing policy spreads requests across them. `smg serve --data-parallel-size N` sets this up.
- **Rank workers:** one worker URL and one socket set, with `N` data-parallel engines behind it, registered as one routable worker per rank — the default for an engine group. The routing policy picks the rank by picking the worker (see [Rank Workers](#rank-workers)).
- **Grouped worker:** the same engine group kept as one worker, with the connection picking the engine (rank) for each request itself (see [Rank Selection](#rank-selection)). A prefill, decode, or encode group registers this way when its role's DP awareness — `--prefill-dp-aware`, `--decode-dp-aware`, or `--encode-dp-aware`, each on by default — is set to `false`; a regular worker's group stays grouped only when its ranks can't all take a pin (see [Rank Workers](#rank-workers)). The older global `--dp-aware` flag is deprecated: the gateway accepts it, ignores it, and warns at startup.

Replicas work with every ZMQ engine. Engine groups — rank workers and grouped workers — are a vLLM and TokenSpeed setup: data parallelism over the SGLang ZMQ wire isn't supported yet, and `smg serve` refuses to start an SGLang engine with a data-parallel size above 1 in ZMQ mode (use gRPC for SGLang data parallelism).

### Configure an Engine Group

Start the engine group with its data-parallel size. A TokenSpeed attention-DP group declares its size when it dials in, so `--engine-count` can stay unset and the gateway waits for the whole declared group. A vLLM engine declares no group size, so a vLLM group needs the explicit count:

=== "vLLM"

    ```bash
    vllm serve meta-llama/Llama-3.1-8B-Instruct \
      --headless \
      --data-parallel-size 2 \
      --data-parallel-size-local 2 \
      --data-parallel-address 127.0.0.1 \
      --data-parallel-rpc-port 22670

    smg launch \
      --worker-urls ipc:///tmp/smg-zmq/engine-0 \
      --backend vllm \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --engine-count 2
    ```

=== "TokenSpeed"

    ```bash
    python -m tokenspeed.cli serve \
      --headless \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --data-parallel-size 2 \
      --dist-init-addr 127.0.0.1:31233 \
      --data-parallel-address 127.0.0.1 \
      --data-parallel-rpc-port 22670 \
      --zmq-engine-index 0 \
      --grammar-backend xgrammar \
      --enable-output-logprobs

    smg launch \
      --worker-urls ipc:///tmp/smg-zmq/engine-0 \
      --backend tokenspeed \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --engine-count 2
    ```

    Each TokenSpeed rank dials in with its own identity (`--zmq-engine-index` plus its rank). TokenSpeed requires an explicit `--dist-init-addr` when `--data-parallel-size` is above 1; pick a free port outside the 20000–29999 handshake range.

- `--engine-count` applies to every worker registered without its own count; `--prefill-engine-count`, `--decode-engine-count`, and `--encode-engine-count` override it for that role's workers, and the old `--zmq-engine-count` spelling is a hidden alias. For a worker added through the API, set `"dp_size"` on the worker instead.
- An explicit count must be a positive integer, and the handshake awaits exactly that many engines — a count of 1 awaits a single engine. Left unset, the count settles on what the first engine to dial declares, and an engine that declares no group size counts as one: a vLLM group with the count unset therefore settles at a single engine, and the rest of its ranks dial in as extras.
- The count the gateway waits for must match the number of engines that dial in. An extra engine can fail the handshake with `duplicate HELLO ... after INIT phase`; a missing one leaves the handshake waiting until it times out.
- An engine may declare a group size that differs from the count the handshake awaits, whether that count was set explicitly or settled by the first engine. The engine still connects; the gateway logs `engine declares a group of a different size than this handshake awaits` and keeps the count it was waiting for.
- The engine process needs `N` times its tensor-parallel size in GPUs.
- A group given an explicit count above 1 registers as one worker per rank up front; a group left to declare its size registers as one pending worker and is expanded once its engines connect (see [Rank Workers](#rank-workers)).

### Rank Selection

Inside a [grouped worker](#data-parallel-engines), output batches carry the producing rank's scheduler load: running requests, waiting requests, and KV-cache usage (vLLM's scheduler stats, or TokenSpeed's load snapshot). For each request that isn't pinned to a rank (pinning is off by default; see below), SMG scores every rank in the group and sends the request to the lowest score:

```text
score = max(requests SMG has in flight on the rank, running + waiting)
        + waiting × 6 × max(0, kv_cache_usage − 0.5)
```

- The in-flight floor keeps a stale report from making a busy rank look idle, so a burst of requests between reports spreads across ranks.
- Engines report load only while they produce output. When a rank's last in-flight request finishes, SMG resets that rank's running and waiting counts to zero and keeps its last reported KV usage.
- Ties rotate across ranks. A TokenSpeed build that sends no load snapshot is scored on SMG's in-flight counts alone.
- vLLM MoE models run their data-parallel ranks in lockstep and pause the whole group when idle. SMG sends the wake-up that vLLM's data-parallel coordinator process would otherwise send, so no coordinator runs. Ranks of dense models run independently.

Rank selection happens inside the connection, and routing policies see the group as one worker. By default (`--grouped-dp-sticky off`), no request is pinned to a rank: every request goes to the least-loaded engine, so a multi-turn conversation's requests scatter across the engines' separate prefix caches.

`--grouped-dp-sticky hash` (with `smg serve`, `--router-grouped-dp-sticky hash`) pins each request that carries a sticky key to the key's engine instead: rank `xxh3(key) mod N`, counted from 0, where `N` is the group's engine count — `--engine-count` or `dp_size`, or, for a group given no count, the ranks its connection can place a pin on. The key is the [sticky-session key](../concepts/routing/sticky-sessions.md): the first valid `--routing-key-headers` header (`x-smg-routing-key` by default), or the body `rid` when `--routing-key-override` is on.

xxh3 is fixed by its specification, so a key keeps its engine across requests, gateway restarts, and gateway replicas, and a conversation that sends the same key every turn keeps hitting one engine's prefix cache. The trade-off is balance: keys may fall unevenly across the engines, and hash placement never rebalances them.

Even under `hash`, these requests keep the least-loaded pick:

- A request without a sticky key.
- Every prompt of a completion request that batches several prompts.
- A request whose key hashes to a rank the worker's connection can't place a pin on; each such request is logged at debug. A vLLM pin names an engine's index, so pins reach the indices from 0 up to the first one the group lacks, and a vLLM group launched at a non-zero data-parallel start rank takes no pins at all. A TokenSpeed pin goes to the connection's rank-th engine, so every engine of the group takes pins.

On a disaggregated TokenSpeed pair whose prefill side is a grouped ZMQ worker, the pin rides in the request's [bootstrap room](../concepts/routing/pd-disaggregation.md) instead of a rank field: the gateway moves the room so that the room modulo the prefill group's engine count equals the key's rank, and the prefill engine runs the request on the rank its room names. The decode side gets the same room, so a decode group of the same size follows the prefill rank. The samples of an `n > 1` request get rooms of their own with the same remainder, so they all follow the key's rank. A batched or EPD request, or a disaggregated request on another runtime, keeps its randomly minted room, unpinned (logged once per gateway process).

!!! note "TokenSpeed attention-DP rank affinity over gRPC"
    Rank affinity for TokenSpeed attention data parallelism keeps multi-turn requests on the rank that holds their prefix cache. Over gRPC it is the default: the TokenSpeed gRPC servicer advertises a `dp_size` label only when the engine and its protocol stubs support rank pinning (the capability handshake) and the width is above 1, and the gateway then registers one worker per rank and pins `data_parallel_rank` on each request. Single-rank engines register as ordinary, unpinned workers. Over ZMQ, a group's engine count expands the worker into rank workers the same way (see [Rank Workers](#rank-workers)); for a group kept as one grouped worker, the alternative is `--grouped-dp-sticky hash`, described above.

### Rank Workers

A ZMQ worker given an engine count above 1 — `--engine-count` or a role's count flag, or `dp_size` on the worker spec — registers as one routable worker per rank instead of as one grouped worker (a prefill, decode, or encode worker keeps one grouped worker when its role's `--<role>-dp-aware` is set to `false`). Each rank worker appears in `/workers` at `<url>@<rank>` (for example `ipc:///tmp/smg-zmq/engine-0@0`, `ipc:///tmp/smg-zmq/engine-0@1`) with its `dp_rank`, `dp_size`, and `dp_base_url` fields set by the gateway, like the rank workers registered for data-parallel gRPC and HTTP engines.

A worker with no explicit engine count registers as one pending worker, because the group size its engines declare isn't known until the handshake. Once the engines connect, a declared group of more than one whose every rank can take a pin is republished as rank workers on the same connection; a group whose ranks can't all be pinned stays one grouped worker, served by the in-connection [rank selection](#rank-selection). A gateway that takes its workers from a [Grand Central controller](../reference/grand-central-controller.md) skips this expansion and keeps undeclared groups whole.

The rank workers share the group's one socket set and one engine connection: whichever rank's probe runs first performs the handshake, every rank uses the connection it made, and a connection one rank loses is lost — and later re-established — for the whole group. A request routed to a rank worker is pinned to that worker's rank, and each rank worker reports its own rank's scheduler load, so the gateway's routing policy spreads load across the ranks as it does across separate workers. The in-connection [rank selection](#rank-selection) above applies only to grouped workers, and `--grouped-dp-sticky` does nothing for rank workers: an expanded group is not a grouped worker, and the routing policy's pick is the rank.

A vLLM pin names an engine's ZMQ index, so a vLLM group whose engines' indices don't run from 0 — one launched at a non-zero data-parallel start rank — can't serve rank workers: a rank at or past the gap would have no engine. Registered with an explicit count, such a group is refused when its rank workers connect — the handshake fails with `a rank worker pins a request to its rank, which reaches only ... of the ... engines connected: their ZMQ indices do not run from 0. Launch the group at data-parallel start rank 0, or register it with no engine count, as one grouped worker` — and the workers stay pending; left to declare its size, it connects but stays one grouped worker. A TokenSpeed pin goes to the connection's rank-th engine, so a TokenSpeed group serves rank workers whatever its indices.

---

## Worker Lifecycle

| Stage | What happens |
|-------|--------------|
| Registered | The worker starts as `pending`. SMG binds its sockets and starts the handshake right away |
| Connected | SMG promotes the worker to `ready` the moment the handshake completes, without waiting for the health-check success threshold |
| Serving | Health probes read a local liveness flag; the engine has no health RPC. `/readiness` stays at 503 with `tokenizer not yet registered` until the model's tokenizer has loaded |
| Engine lost | SMG marks the connection dead when the engine signals that it died (vLLM does so on a fatal error, TokenSpeed also on shutdown, and SGLang whenever its scheduler's event loop exits), the socket fails, three outputs in a row can't be decoded, the engine leaves a frame unaccepted on its input for 300 seconds, or in-flight requests spend a combined 300 seconds — past the prefill allowance for the prompt tokens the engine holds — without any output from the engine. In-flight requests fail with a retryable `503` (the lost link is the worker's unavailability, not its answer to their payloads), so a retry can replay them on another worker; a response that has already started streaming instead ends with an error event (see [Retries](../concepts/reliability/retries.md)). The one exception is the undecodable-output trigger: the requests that were in flight when decoding failed saw the protocol mismatch itself, so they fail with the worker's own `500`, which is never replayed on that worker. The next health probe drops the dead connection, and a later probe binds the sockets again so a restarted engine can reconnect |
| Removed | `DELETE /workers/{worker_id}` drains the worker, then removes it; a handshake still in progress is cancelled and its sockets are released |

- Health checks stay on for ZMQ workers even with `--disable-health-check` or a per-worker `disable_health_check`, because the probe is what reconnects a restarted engine. SMG logs `Ignoring disabled health checks for ZMQ worker ...`.
- With `--remove-unhealthy-workers`, a ZMQ worker whose engine stays down is removed and nothing re-adds it. The flag is off by default unless service discovery is enabled; leave it off for ZMQ workers so they rejoin when their engine restarts.
- An engine that stops reading its input (a paused or frozen engine core) fails requests, not the connection. A request the engine does not accept within 10 seconds fails with a retryable `503`, and a retry can select a different worker (see [Retries](../concepts/reliability/retries.md)); the requests the engine already holds keep streaming. The unaccepted frame is still delivered when the engine reads again, followed by an abort, so the engine drops the failed request instead of generating output nobody is waiting for. While the input is blocked, 256 requests or 32 MiB of request payload may wait behind it; a request that would take the waiting requests past either bound gets the `503` immediately instead of after the 10-second wait.
- The 10-second and 300-second windows are fixed, and so is the prefill allowance's rate: the prompt tokens of requests the engine has accepted but not yet produced output for extend the 300-second bound at 2,000 tokens per second — 500 extra seconds per million pending prompt tokens, and none when no prefill is pending. The TokenSpeed and SGLang wires carry token batches only, as does vLLM's with `--disable-log-stats`: such a wire says nothing for a prompt until its first token, so a batch of long prompts is silent for as long as its prefill takes. The allowance keeps that silence from counting, so a single request whose prefill outlasts 300 seconds is not failed as a dead engine. A vLLM engine with stats logging on reports every scheduler step, so it is never silent through a prefill. The rate is a bound on how slowly a healthy engine may prefill, not an estimate of how fast it does, so the verdict on a genuinely dead engine comes later in proportion to the prompt it was handed.
- Only silence past the allowance counts, and it accumulates across requests: the in-flight time since the engine's last output, beyond its pending prefill work, adds up over consecutive busy periods, and only an output of any kind — or 300 seconds with nothing in flight — resets the count. A request cancelled before its first output leaves its prefill allowance in place until it has passed: the engine may still be mid-prefill on the cancelled prompt.
- Updating a ZMQ worker's properties, such as labels or priority, keeps its live connection.

---

## Features and Limits

### Supported over ZMQ

| Feature | vLLM | TokenSpeed | SGLang |
|---------|------|------------|--------|
| Chat Completions, Completions, Responses, and Messages, including streaming | Yes | Yes | Yes |
| Tool-call and reasoning parsing | Yes | Yes | Yes |
| Structured outputs (`response_format`, constrained `tool_choice`, regex, grammar) | Yes | Yes, with `--grammar-backend xgrammar` set on the engine (checkpoints TokenSpeed defaults to xgrammar enforce without it) | Yes |
| String stops and EOS | Yes | Yes | Yes |
| Harmony (gpt-oss) stop strings | Yes | Yes | Yes |
| Multimodal inputs | Yes, one modality per request | Yes; media whose `image_grid_thw`/`video_grid_thw` grids feed MRoPE positions are served only for the Qwen3.5 lineage (Qwen3.5, Qwen3.5-MoE, Qwen4-Exp), and only when the engine's handshake declares the checkpoint's `spatial_merge_size`, `image_token_id`, and `video_token_id`; patch-layout grids (Muse Spark) pass | Yes, images; video and audio are refused with a `400` (see [Limits](#limits)) |
| Output logprobs | Yes, including `top_logprobs` | Sampled-token logprobs, with `--enable-output-logprobs`; `top_logprobs` above 1 is served when every engine behind the worker declares the top-k output columns at its handshake, and rejected otherwise (see [Limits](#limits)) | Yes, including `top_logprobs` |
| Prompt logprobs | Forwarded to the engine, but no API field requests them | Yes, requested through `/generate`'s `logprob_start_len`, when every engine behind the worker declares the prompt-logprob output columns at its handshake (see [Limits](#limits)); `token_ids_logprob` is rejected | Yes, requested through `/generate`'s `logprob_start_len`; `token_ids_logprob` is refused with a `501` (see [Limits](#limits)) |
| `n > 1` and sampling `seed` | Yes | Yes | `n > 1` yes; the SGLang wire carries no `seed` |

### Limits

| Limit | What you see |
|-------|--------------|
| Engine placement | `ipc://` sockets are same-host; a `tcp://` worker serves engines on another host over sockets with no authentication or TLS, so it belongs on a trusted network (see [Workers on Another Host](#workers-on-another-host)). ZMQ workers are never synced to [high-availability mesh](../concepts/architecture/high-availability.md) peers; each belongs to the gateway that registered it |
| Disaggregation is TokenSpeed-only | A TokenSpeed ZMQ worker can register as a prefill, decode, or encode worker. Its engine must declare the role at its handshake, a prefill or encode engine must declare its bootstrap address, and an encode engine must list the encode request, or the connection fails naming the gap. A vLLM or SGLang ZMQ worker must be `regular`: registration as any other type fails with `ZMQ worker ... cannot serve worker type ...` |
| No KV-event stream | `cache_aware` tracks ZMQ workers with its approximate prefix tree, and SMG logs `... the ZMQ transport has no KV-event stream ...` |
| No embeddings | `501` with code `unsupported_backend`: `ZMQ backend does not support embeddings yet` |
| Engine admin operations | The vLLM ZMQ wire carries no admin calls: `POST /flush_cache` skips such workers, a per-worker profile request fails with `... is not supported over this engine's ZMQ wire`, and LoRA loading isn't available over ZMQ for any runtime. An SGLang scheduler — and a TokenSpeed scheduler that declares the control reply at its handshake — takes the cache flush and the profiler over the connection, and the TokenSpeed control wire also carries the [RL control plane's](rl-control-plane.md) weight updates and generation pause/resume |
| No tokenizer from the engine | The gateway loads it from `--model-path` or `--tokenizer-path` (or the worker's `model_path`/`tokenizer_path` labels). A tokenizer loaded by the worker's registration is unloaded when the model's last worker is removed; entries loaded at startup or added with `POST /v1/tokenizers` stay |
| Rank pinning inside a grouped worker | Sticky keys only: a group kept as one worker sends every request to the least-loaded engine, and `--grouped-dp-sticky hash` pins requests by their sticky key (see [Rank Selection](#rank-selection)). For the routing policy to place requests per rank, give the group its engine count so it registers as [rank workers](#rank-workers), the default |
| vLLM multimodal | Mixed image and video in one request: `400`, `the vLLM ZMQ backend takes one modality per request ...`. Worker-side media processing (media references) needs a gRPC vLLM worker: `400`, `multimodal_not_supported` |
| TokenSpeed logprobs | Top-k candidates (`top_logprobs` above 1) and prompt logprobs ride output columns the engine's handshake declares: a request asking for what any engine behind the worker declares no column for fails with `400`, `... not supported over the TokenSpeed ZMQ backend`, rather than coming back short. `token_ids_logprob` gets that `400` from every engine: none reports selected-token logprobs over this wire |
| TokenSpeed MRoPE models | Outside the Qwen3.5 lineage and Qwen3-Omni: `400`, `... MRoPE position tensors of this model are not derivable over the TokenSpeed ZMQ wire (the Qwen3.5 lineage's and Qwen3-Omni's are); use the gRPC transport for this model`. A multimodal request to a Qwen3.5-lineage engine whose handshake omits any of the layout facts: `400`, `... need its MRoPE position table, which the launcher's model facts (spatial_merge_size, image_token_id, video_token_id) did not provide ...`. The handshake has no field for the clock Qwen3-Omni's rule needs, so every multimodal request to a Qwen3-Omni engine gets that refusal, naming `thinker_config.vision_config.spatial_merge_size`, `thinker_config.position_id_per_seconds`, and `thinker_config.seconds_per_chunk`; serve Qwen3-Omni media on a [gRPC worker](grpc-workers.md#rust-tokenspeed-servicer) |
| TokenSpeed engine aborts | A request the engine's scheduler aborts — an admission refusal such as an over-long input, or a full queue — fails with an error, never an empty completion. The error keeps the status the engine attached to the abort: an admission refusal's `400` stays `400`, a full queue's `429` stays `429`, a `404` stays `404`, a `503` stays `503`, a `408` or `504` becomes `504`, and any other status — or an abort without one — is a `500`. Its message is the engine's own when the wire carried it, otherwise `the engine aborted the request (its reason stays in the engine's log on this wire)`. Both ride output columns the engine's handshake declares, so from an engine that declares none, every abort is that bare `500` |
| SGLang non-image media | Video or audio to an SGLang worker: `400`, `multimodal_not_supported`, naming the modality (`backend sglang does not support video inputs`). Images are the one modality SGLang takes (see [Multimodal](../concepts/architecture/multimodal.md#engine-support)) |
| SGLang `token_ids_logprob` | `501`, `selected-token logprobs require the SGLang gRPC servicer`; request them on a [gRPC worker](grpc-workers.md#rust-sglang-servicer) |
| SGLang data parallelism | The wire has no DP yet; `smg serve` refuses it (see [Data-Parallel Engines](#data-parallel-engines)) |

---

## Verify

```bash
# Ready once the handshake has completed and the tokenizer has loaded
curl http://localhost:30000/readiness

# Transport, runtime, and status of each worker
curl -s http://localhost:30000/workers | jq '.workers[] | {url, connection_mode, runtime_type, status}'
```

Expected worker entry:

```json
{
  "url": "ipc:///tmp/smg-zmq/engine-0",
  "connection_mode": "zmq",
  "runtime_type": "vllm",
  "status": "ready"
}
```

Send a request:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

Gateway metrics label ZMQ workers with `connection_mode="zmq"`:

```bash
curl -s http://localhost:29000/metrics | grep 'connection_mode="zmq"'
```

---

## Troubleshooting

??? question "Worker stays pending"

    **Symptoms:** `/readiness` returns 503 with `insufficient healthy workers`, and `/workers` shows `"status": "pending"`.

    **Solutions:**

    1. Check that the engine dials the address SMG bound: compare the engine's `--data-parallel-rpc-port` and `--data-parallel-address` with the `handshake=` value in SMG's `Binding ZMQ client for worker ...` log line. With no engine, once `--zmq-startup-timeout-secs` expires, SMG logs `ZMQ backend handshake failed for ...: ... startup handshake timed out while waiting for HELLO after 3600s; will retry on the next health probe`.
    2. For an engine group, check that an explicit `--engine-count` (or `dp_size`) matches the engine's `--data-parallel-size`. With no explicit count, the gateway waits for the group size declared by the first engine to dial, so the worker stays pending until that many engines have dialed in.
    3. A vLLM group registered with an engine count is refused at connect when its engines' ZMQ indices don't run from 0: the log shows `ZMQ backend handshake failed for ...: a rank worker pins a request to its rank, which reaches only ... of the ... engines connected: their ZMQ indices do not run from 0`. Launch the group at data-parallel start rank 0, or register it with no engine count, as one grouped worker (see [Rank Workers](#rank-workers)).
    4. A worker added through the API to a gateway started with `--disable-health-check` and no ZMQ workers at startup is never promoted. Restart the gateway without that flag.

??? question "Socket bind errors or stale socket files"

    **Symptoms:** The worker stays pending, and the gateway log shows `ZMQ backend handshake failed for ...` followed by a socket or directory error.

    **Solutions:**

    SMG deletes leftover socket files at `<path>-in.sock` and `<path>-out.sock` before binding, so a crashed gateway doesn't block a restart. Other causes:

    1. `ipc socket path ... exists but is not a socket; refusing to unlink`: a regular file sits at the socket path. Move it away.
    2. `ipc socket dir ... is owned by uid ...` or `ipc socket dir ... exists but is not a directory`: use a directory owned by SMG's user, not `/tmp` itself or a symlink.
    3. Another process holds the handshake port. Choose a different socket path, or register the worker with `zmq_handshake_address`.
    4. The socket path is too long. Unix socket paths have a small length limit (108 bytes on Linux), so keep `<path>-out.sock` short.

??? question "Registration rejected"

    **Symptoms:** The worker never appears in `/workers`, and the gateway log shows `Failed job: type=AddWorker, worker=ipc://...` with the reason.

    **Solutions:**

    1. `has no model identity`: start SMG with `--model-path` (with `smg serve`, `--router-model-path`), or set a `model_path` label on the worker.
    2. `has unsupported runtime`: use `vllm`, `tokenspeed`, or `sglang`.
    3. `would bind handshake address ..., already claimed by worker ...`: two socket paths hash to the same port. Rename one, or set `zmq_handshake_address`.
    4. `zmq_handshake_address must be a tcp:// address` or `ZMQ worker URL must be ipc://<path> or tcp://<host>:<port>`: fix the address or URL. A `tcp://` worker URL also needs a non-wildcard host its engines can reach.
    5. `cannot serve worker type`: vLLM and SGLang ZMQ workers must be `regular`; only TokenSpeed engines serve prefill, decode, or encode over ZMQ.

??? question "TokenSpeed or SGLang requests fail or hang"

    **Symptoms:** The worker connects, but requests error or time out.

    **Solutions:**

    1. Look for `runtime_type unspecified for ZMQ worker; defaulting to vLLM EngineCore` in the gateway log. A TokenSpeed or SGLang worker must be declared with `--backend tokenspeed` / `--backend sglang` or an explicit `runtime_type`, or SMG speaks the vLLM wire protocol to it.
    2. A TokenSpeed engine whose grammar backend resolved to `none` — the resolution for checkpoints it doesn't default to xgrammar — refuses requests that need constrained decoding, and output logprobs are off by default: start the engine with `--grammar-backend xgrammar` and `--enable-output-logprobs`.

??? question "Readiness reports tokenizer not yet registered"

    **Symptoms:** `/readiness` returns 503 with `tokenizer not yet registered` after the worker is ready.

    **Solutions:**

    1. Wait for the tokenizer download from `--model-path` to finish, and check the gateway log for load errors.
    2. Set `--tokenizer-path` if the tokenizer lives somewhere other than the model path.

---

## Next Steps

- [gRPC Workers](grpc-workers.md) — Authenticated links to other hosts, vLLM and SGLang disaggregation, and KV-event routing
- [Multiple Workers](multiple-workers.md) — Mix worker types and register workers at runtime
- [Load Balancing](load-balancing.md) — Policies for spreading traffic across ZMQ replicas
- [Architecture Overview](../concepts/architecture/overview.md#zmq-path) — Where the ZMQ path sits in the gateway
- [Configuration Reference](../reference/configuration.md#worker-configuration) — `--worker-urls` and related worker flags
- [Monitoring](monitoring.md) — Gateway and engine-load metrics

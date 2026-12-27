---
title: gRPC Workers
---

# gRPC Workers

When workers connect via gRPC instead of HTTP, SMG becomes a full OpenAI-compatible server: it handles tokenization, chat templates, reasoning extraction, and tool calling at the gateway level. Workers run raw inference only.

For vLLM, TokenSpeed, or SGLang engines, the [ZMQ direct backend](zmq-workers.md) is an alternative: it runs the same gateway pipeline over local `ipc://` sockets when the engine shares the gateway's host, or `tcp://` sockets that remote engines dial.

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- A gRPC-capable inference worker: vLLM, SGLang, TensorRT-LLM, TokenSpeed, or MLX (Apple Silicon)
- Access to the model weights or a HuggingFace model path (for tokenizer loading)

</div>

---

## What gRPC Mode Enables

| Capability | HTTP Mode (worker handles) | gRPC Mode (gateway handles) |
|------------|---------------------------|----------------------------|
| Chat templates | Worker | Gateway |
| Tokenization | Worker | Gateway (with optional caching) |
| Cache-aware routing | On request text, or token IDs for pre-tokenized requests | On the token IDs the gateway produced |
| Reasoning extraction | Worker | Gateway |
| Tool call parsing | Worker | Gateway, with per-model parser overrides |
| Constrained tool calls | Worker | Gateway builds the grammar, worker enforces it |
| Image and video preprocessing | Worker | Gateway; vLLM and SGLang workers can take it over (`--mm-processing`, see [Multimodal Pipeline](../concepts/architecture/multimodal.md)) |
| MCP tool execution (Responses API) | Not handled by the gateway | Gateway |

In HTTP mode, SMG is a smart proxy that handles routing and failover only. In gRPC mode, SMG takes over the full request processing pipeline.

---

## Start a gRPC Worker

The vLLM, SGLang, TokenSpeed and MLX gRPC servers come from the `smg-grpc-servicer` Python package. Install the extra for your engine: `pip install "smg-grpc-servicer[vllm]"`, `[sglang]` or `[mlx]`. For TokenSpeed, install TokenSpeed first, then `smg-grpc-servicer`. SMG's engine container images already include the package. TensorRT-LLM serves gRPC from its own `serve` command; its Rust request path is opt-in (see [Rust TensorRT-LLM Servicer](#rust-tensorrt-llm-servicer)).

=== "vLLM"

    ```bash
    python -m vllm.entrypoints.grpc_server \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051
    ```

    This starts the Rust servicer, the default. Setting `SMG_VLLM_SERVICER_IMPL=python` in the worker's environment serves the same contract from the deprecated Python servicer instead; see [Rust vLLM Servicer](#rust-vllm-servicer).

    After the engine loads, the worker holds its gRPC health at `NOT_SERVING` while a planned warm-up runs over the engine — about a minute by default; `SMG_VLLM_SERVICER_WARMUP` tunes or disables it (see [Planned Warm-Up Before Serving](#planned-warm-up-before-serving)).

=== "SGLang"

    ```bash
    python -m smg_grpc_servicer.sglang \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051
    ```

    The package's standalone entrypoint takes SGLang's own server flags, needs SGLang 0.5.21 or later, and works across SGLang releases without `--grpc-mode`. On SGLang releases before 1.0, `python -m sglang.launch_server` with the same flags plus `--grpc-mode` launches the same worker; SGLang 1.0 and later restricts `--grpc-mode` to encoder-only workers, so use the standalone entrypoint there.

    This starts the Rust servicer, the default. Adding `--servicer-impl python` — or setting `SMG_SGLANG_SERVICER_IMPL=python` in the worker's environment — serves the same contract from the deprecated Python servicer instead; see [Rust SGLang Servicer](#rust-sglang-servicer).

    Launched through `sglang.launch_server --grpc-mode`, the Python servicer also serves SGLang's HTTP sidecar (admin and profiling endpoints, plus `/metrics` with `--enable-metrics`); the standalone entrypoint attaches no sidecar and refuses `--enable-metrics` under the Python servicer. The Rust servicer does not start the sidecar on either entrypoint — its admin and profiling endpoints stay off — but under `--enable-metrics` it still serves SGLang's scheduler metrics at the sidecar's address.

    After the engine loads, the worker holds its gRPC health at `NOT_SERVING` while a planned warm-up runs over the engine — about a minute by default; `SMG_SGLANG_SERVICER_WARMUP` tunes or disables it (see [Planned Warm-Up Before Serving](#planned-warm-up-before-serving)).

=== "TensorRT-LLM"

    ```bash
    # Enable XGrammar guided decoding for forced tool calls and response_format
    echo "guided_decoding_backend: xgrammar" > trtllm-config.yaml

    python -m tensorrt_llm.commands.serve serve \
      meta-llama/Llama-3.1-8B-Instruct \
      --grpc \
      --host 0.0.0.0 \
      --port 50051 \
      --backend pytorch \
      --extra_llm_api_options trtllm-config.yaml
    ```

=== "TokenSpeed"

    ```bash
    python -m smg_grpc_servicer.tokenspeed \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051 \
      --grammar-backend xgrammar
    ```

    TokenSpeed's grammar backend defaults to none for every checkpoint but the Beam family, which current TokenSpeed releases default to `xgrammar`, so without `--grammar-backend xgrammar` other models don't enforce forced tool calls or `response_format`. Add `--enable-output-logprobs` if clients request `logprobs`; TokenSpeed leaves output logprobs off by default.

    This starts the Rust servicer, the default. Adding `--servicer-impl python` — or setting `SMG_TOKENSPEED_SERVICER_IMPL=python` in the worker's environment — serves the same contract from the deprecated Python servicer instead; see [Rust TokenSpeed Servicer](#rust-tokenspeed-servicer).

    After the engine loads, the worker holds its gRPC health at `NOT_SERVING` while a planned warm-up runs over the engine. A one-process engine takes about a minute, as on the other engines; an engine of more than one process takes ten minutes or more, since the pass then also warms every prompt length up to the chunk size. `SMG_TOKENSPEED_SERVICER_WARMUP` tunes or disables it (see [Planned Warm-Up Before Serving](#planned-warm-up-before-serving)).

=== "MLX"

    ```bash
    python -m smg_grpc_servicer.mlx.server \
      --model mlx-community/Qwen3-0.6B-4bit \
      --host 0.0.0.0 \
      --port 50051
    ```

    MLX workers are gRPC-only and run on Apple Silicon. They don't support constrained decoding: chat requests with a forced `tool_choice` or a `response_format` get a 400, as do requests with `n` greater than 1 or string `stop` sequences.

### Planned Warm-Up Before Serving

vLLM, SGLang and TokenSpeed gRPC workers run a planned warm-up over the engine before they report `SERVING` on the standard gRPC health service (`grpc.health.v1`) — the signal Kubernetes gRPC startup and readiness probes read. Both the Python and Rust servicer implementations run the pass; MLX and TensorRT-LLM workers have no such pass, and a model that generates nothing (a pooling or embedding model) takes none.

TokenSpeed workers skip the pass on a disaggregation role. An encoder-only SGLang worker skips it too: the engine runs that role on its own encoder server, never on a servicer. The one exception is the managed encode worker of SGLang EPD, which runs an image warm-up of its own before it reports healthy (below). A language-only SGLang worker runs the pass as on a single engine — its text requests carry no media, so the encoders see nothing of them — and on the Rust path the plan also ends with one image through the encoders (the media leg below).

On an SGLang prefill or decode leg the Python servicer skips the pass; the Rust path runs it, every request carrying a stand-in transfer to nobody, so the leg warms up without its peer. A decode leg runs the whole pass, as on a single engine. A prefill leg never runs the decode staircase — its decode steps run on its peer — and whether it runs the rest of the pass is `SMG_SGLANG_SERVICER_WARMUP_PREFILL_STEP`'s choice (`auto` by default; below). With the prefill ladder enabled, every prefill shape of the pass is paid before `SERVING`; without it, the plan is one request of the smallest shape per rank, which pays the first forward and the transfer path and leaves each prompt-length class to its first request during serving. The media leg, when the worker has one, follows either plan.

The three worker roles of [SGLang EPD](pd-disaggregation.md#sglang-epd-grpc) all warm up before they serve. The managed prefill and decode workers run the pass as the legs above, the prefill-ladder knob included, on text alone: the managed roles have no frontend encoder dispatch, so their plans never carry a media leg.

The managed encode worker serves no standard health service and never reports `SERVING`: a gRPC startup or readiness probe pointed at it only ever fails. Its hold shows on the engine's own `HealthCheck` RPC instead — the signal the gateway reads (below) — which answers healthy only after its warm-up ran. That warm-up is one minimal image through Rust preprocessing and the encoder forward on every rank, under the same `SMG_SGLANG_SERVICER_WARMUP` knob as the pass (below): `off` skips it, and the budget bounds it. A failed or timed-out image is a logged line, never a blocked start.

A worker whose health stays `NOT_SERVING` for a while after the engine loaded is warming up, not stuck. The pass logs `Planned warm-up starts (...): readiness is held until it ran`, one INFO line per shape with its time (TokenSpeed's chunk remainders log at DEBUG, with an INFO progress line every 500 remainders), and `Planned warm-up over: N of M steps covered ...` at the end.

Engines select and compile kernels lazily: the first scheduler step at a token count the engine has not seen pays a kernel search or a compile of up to several seconds, and every request in flight during that step waits with it. The warm-up visits those token counts before the worker reports `SERVING`; without it, the first traffic ramp pays them — on every worker of a fleet at once when the workers start together. The pass covers, in order:

- a **decode staircase**: as many concurrent requests as the running window holds, each asking for one more output token than the last, so every running-batch size runs once;
- on an SGLang model whose generation defaults set a repetition penalty, one short request — and, with it, one two-request batch — carrying that penalty, so the penalty-scaling kernels compile before the longer shapes can spend the budget;
- a **prefill ladder**: one request per 128-token prompt-length class up to the engine's admission step (its chunk size or prefill token budget), plus the kernel tuners' bucket grid, the engine's graph-capture sizes (which a vLLM launch may have raised — see [vLLM CUDA-Graph Capture Cap](#vllm-cuda-graph-capture-cap)), and lengths one above each bucket;
- on SGLang workers, **multi-sequence prefill batches** — up to four concurrent prompts at a 64-token length and at one token above it, clamped to the running window and the admission step — and one short request asking for **logprobs** over its prompt, so the multi-sequence prefill kernels and the input-logprob path pay their first use here too;
- a **second pass** over the bucket grid, whose logged timings show what the first pass paid;
- on a language-only SGLang worker on the Rust path, the **media leg**: one request carrying one image through the encoders — the engine's own minimal warm-up image, sent as a data URL with the prompt the model's chat template renders around it — because no text request reaches the scheduler's media path, whose first use costs a fresh worker a few seconds. A chat template that renders no image placeholder leaves the leg out (a logged line says why), and the leg runs at the `fast` level too;
- on a TokenSpeed engine of more than one process, the **chunk remainders**: every remaining prompt length up to the chunk size, because on this engine a prompt length's first use during serving can deadlock the forward pass under a collective still in flight. A one-process engine has no peer to wait on and keeps to the length classes, like the other engines. The remainders run last, in an order whose every prefix spreads evenly over the range, so a budget cut leaves even coverage rather than a missing tail. `SMG_TOKENSPEED_SERVICER_WARMUP_REMAINDERS` overrides whether they are planned (see below).

Every request carries its own token IDs, so prefix caching never hides a prefill, and the pass flushes the engine's prefix cache at the end. A servicer that cannot carry that flush to its engine (the Rust TokenSpeed servicer, on a TokenSpeed whose handshake declares no control reply) refuses it, and the end line then says the warm-up's blocks stay cached.

The gateway's [health checks](../concepts/reliability/health-checks.md) read a different signal: each engine's own `HealthCheck` RPC, not the standard health service. While the pass runs, a Rust servicer mirrors the hold there — not healthy, with the message `Warming up`, distinct from `Draining` — and admits only the warm-up's own requests, refusing anything else with gRPC `UNAVAILABLE` ("servicer is warming up"), so the gateway neither finishes registering a warming worker nor routes traffic to it.

A Python servicer answers that RPC healthy throughout (vLLM answers from engine liveness; SGLang and TokenSpeed serve the check's one-token probe like any other request) and refuses nothing, so it registers and passes the gateway's health checks while it warms: a request routed to it in that window is served, sharing the engine with the warm-up. On both implementations the hold is released when the pass ends, whatever its outcome — health flips to `SERVING`, and a failed warm-up request is a logged line, never a worker kept out of rotation.

`SMG_VLLM_SERVICER_WARMUP`, `SMG_SGLANG_SERVICER_WARMUP` and `SMG_TOKENSPEED_SERVICER_WARMUP` tune the pass per engine:

| Value | Effect |
|-------|--------|
| `full` | The default: the whole pass above, every 128-token length class included — about a minute at a 16,384-token step. On a multi-process TokenSpeed engine, also the chunk remainders — about 12 minutes for the whole pass, measured at a 4,096-token chunk size on a four-GPU node |
| `fast` | Skips the 128-token length classes and keeps the rest of the pass (the staircase, the bucket grid with its one-above lengths and second pass, the capture sizes, SGLang's batch and logprob steps), finishing in seconds. On a multi-process TokenSpeed engine it also skips the chunk remainders and leaves their first-use hazard open, which the start log warns about |
| `off` | No planned warm-up: the worker reports `SERVING` once the engine is up and answering |
| A number (`120`) | The pass's time budget in seconds, at the `full` level |
| `<level>:<seconds>` (`fast:30`) | Level and budget together |

The budget defaults to 300 seconds — 900 for TokenSpeed, whose plan can include the chunk remainders. When it runs out, the pass ends between shapes (the end line names the shape it stopped before), and each request's timeout is clamped to what is left of the budget (never below one second), so a shape that hangs cannot hold readiness past it. A multi-process TokenSpeed worker with no chunk size set plans about 23 minutes of remainders at its default 8,192-token step, and the budget then cuts the pass about halfway through them (evenly, thanks to the spread order): set a chunk size or a larger budget to cover every length.

A value the knob does not take fails a Rust-path worker at startup with an error naming the variable; a Python servicer logs a warning and serves without the warm-up.

Whether the `full` level plans TokenSpeed's chunk remainders has its own knob, `SMG_TOKENSPEED_SERVICER_WARMUP_REMAINDERS`. `auto`, the default, keeps the rule above: the remainders are planned on an engine of more than one process — or one whose layout the server arguments do not state — and not on a one-process engine. `on` plans them whatever the layout, so even a one-process engine's start pays for the remainders — ten minutes or more instead of about a minute. `off` never plans them, for an engine that loads those kernels itself before it reports ready; on an engine of more than one process (or of an unknown layout) the start log then warns that the first-use hazard stays open. That the engine captures prefill graphs is no reason to set `off`: the library GEMMs that the remainders warm run eagerly, outside those graphs, at each forward's real token count.

`on` and `off` take the usual boolean spellings (`1`, `true`, `yes`; `0`, `false`, `no`, `none`). Unlike the warm-up knob above, a value this knob does not take fails startup on the Python servicer as on the Rust path — one error naming the variable and exit code 2, before the engine launches — whatever the warm-up level, and on a disaggregation role too, though that role plans no warm-up.

Whether an SGLang prefill leg runs the prefill ladder has its own knob as well, `SMG_SGLANG_SERVICER_WARMUP_PREFILL_STEP`. `auto`, the default, probes the installed SGLang: when the release is confirmed to free the KV its stand-in transfers hold (its stand-in sender accepts an empty final KV chunk), the leg runs the full ladder — the prefill shapes, the multi-sequence batches, the logprob request and the second pass, everything but the decode staircase; on a release where that is unconfirmed, the leg keeps to the single small request, so the KV its stand-in transfers hold stays bounded. `on` enables the ladder regardless — set it only where the installed SGLang frees stand-in KV, since on a release that keeps it, a ladder of stand-in transfers runs the leg's KV pool dry — and `off` keeps the single-request plan. The start log names the choice and its reason (`Prefill warm-up: full prefill ladder enabled ...` or `Prefill warm-up: minimal single-request stand-in ...`).

`on` and `off` take the usual boolean spellings, as above. A value the knob does not take fails a Rust-path SGLang worker at startup with an error naming the variable — the knob is read before any engine work, whatever the warm-up level, on single engines and decode legs too, whose plans it never changes. The managed encode worker plans only its image and never reads the knob, and neither does the Python servicer, which plans no warm-up on a disaggregation role.

Under data parallelism, a vLLM worker — and, on the Rust path, an SGLang worker — runs the staircase once per rank and every prefill shape on every rank at once, each request pinned to its rank, so the log's step count is per rank. The Python SGLang servicer sends no rank pin (the engine's own load balancing places each request), and a TokenSpeed worker routes each warm-up request to the least-loaded rank on both paths; either way each prefill shape warms one rank, the other ranks pay its first-time cost on their first request of that shape, and a logged warning says so.

### vLLM CUDA-Graph Capture Cap

vLLM replays a captured CUDA graph for a scheduler step that fits one of its capture sizes and runs a larger step eagerly, kernel by kernel from Python. The engine's own default for the largest captured size is twice `--max-num-seqs`, at most 512 (1024 on one newer GPU platform) — it covers the decode-only steps and little else. With a window of 32 the default is 64 tokens, so a step that admits a prefill chunk beside the running decodes is above it and runs eagerly, every such step, for as long as the engine runs; a model whose eager step is expensive (a sparse-attention or MoE model, hundreds of kernel launches per rank) spends that time on the host.

A vLLM gRPC launch — `python -m vllm.entrypoints.grpc_server`, `vllm serve --grpc`, and the `vllm serve --headless` ranks of a multi-node engine, on both servicer implementations — therefore derives the cap from what the scheduler can admit per step when the operator set no cap of their own: `--max-num-batched-tokens` (left unset, the engine's own step-size defaults are 2048 or more, so the ceiling applies), at most a ceiling of 512. The derived cap applies only where it raises the engine's default, and the decision is logged once at start (`CUDA-graph capture cap: ...`). The value is the step size itself or a value of the engine's capture grid (1, 2, 4, multiples of 8 to 248, multiples of 16 from 256), so the engine takes it as given. An HTTP `vllm serve` is not this package's launch and keeps the engine's own defaults.

| Settings | Engine default | Launch default |
|---|---|---|
| `--max-num-seqs 32 --max-num-batched-tokens 16384` | 64 | 512 |
| `--max-num-seqs 32 --max-num-batched-tokens 300` | 64 | 300 |
| `--max-num-seqs 32`, step size unset | 64 | 512 |
| `--max-num-seqs 32 --max-num-batched-tokens 48` | 48 | the engine's |
| `--max-num-seqs 256` | 512 | the engine's |
| `--max-num-seqs` above 256 | 512, or twice the window up to 1024 on one platform | the engine's |
| `--max-num-seqs` unset | 512 or 1024 by platform (the engine's window defaults) | the engine's |
| `--max-num-seqs` unset, `--max-num-batched-tokens 16384`, `SMG_VLLM_CUDAGRAPH_CAPTURE_CAP=2048` | 512 or 1024 by platform | 2048 |

The engine's settings are kept as given, its default untouched, under any of: an explicit `--max-cudagraph-capture-size` or `--cudagraph-capture-sizes` (or the same keys of `--compilation-config`); `--enforce-eager` or a `cudagraph_mode` of `NONE` (no graphs); a `--speculative-config` (the engine's default adds the uniform-decode sizes an explicit cap drops).

`SMG_VLLM_CUDAGRAPH_CAPTURE_CAP` in the worker's environment tunes the derivation:

| Value | Effect |
|-------|--------|
| `auto` | The default: the derivation above, with the ceiling at 512 — the engine's own default ceiling, so the launch never spends more on graphs than the engine chooses for itself at a large window |
| `engine` | The opt-out: the engine's own defaults everywhere, as if the derivation did not run |
| A number (`2048`) | The ceiling in place of 512, rounded down to the capture grid; the derived cap is still at most `--max-num-batched-tokens` |

Any other value fails the launch at startup with a usage error naming the variable.

A ceiling above 512 applies only where it does not lower the engine's default on any platform — the launch cannot tell the platform whose default ceiling is 1024 apart from the others. With `--max-num-seqs` unset or set to 512 or more, a ceiling of 1024 or more applies; for a window between 257 and 511, a ceiling of at least twice the window (on the capture grid) applies; a smaller ceiling is kept out, and the logged line says why. A `--max-num-batched-tokens` between 512 and those marks lowers the bar to the step itself (the engine clamps that platform's default to its admission step): a ceiling whose grid-rounded value reaches the step applies, and the derived cap is then the step.

Each captured size costs capture time at start and graph memory per rank: the engine captures 11 sizes at a cap of 64, 51 at 512, 83 at 1024, 147 at 2048. A higher ceiling lets larger mixed prefill-and-decode steps replay graphs instead of running eagerly; whether that pays depends on the recipe's running window and workload, so the launch keeps its default ceiling at the engine's own 512 and leaves anything higher to the operator.

On a multi-node engine, each rank derives the cap on its own from the same engine flags, so a ceiling must reach the environment of every rank's process — the leader and every `--headless` worker pod; set on one pod only, it leaves the ranks with different capture lists. The engine's own `--max-cudagraph-capture-size N` travels with the command line to every rank instead, and the derivation keeps it as given.

### Rust vLLM Servicer

vLLM gRPC workers serve the gRPC contract from a Rust implementation by default; the deprecated Python implementation serves the same contract and runs only when selected explicitly. The switch lives in the `smg-grpc-servicer` package and needs no vLLM change: vLLM's gRPC launcher imports the package's servicer classes before it defines `serve_grpc`, and that import installs the switch over `serve_grpc`.

The selection requires SMG v1.12.0 or newer wheels and engine images.

Select an implementation explicitly with `--servicer-impl` on `vllm serve --grpc` — a flag the package adds to vLLM's parser as a `vllm.general_plugins` plugin — or with the `SMG_VLLM_SERVICER_IMPL` environment variable. `rust` names the default; selecting `python` runs the deprecated Python servicer, and the launcher logs a deprecation warning:

```bash
vllm serve meta-llama/Llama-3.1-8B-Instruct \
  --grpc \
  --host 0.0.0.0 \
  --port 50051 \
  --servicer-impl python

# The environment variable selects it for python -m vllm.entrypoints.grpc_server too:
SMG_VLLM_SERVICER_IMPL=python python -m vllm.entrypoints.grpc_server \
  --model meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051
```

When both are set, the flag wins: the parsed `--servicer-impl` is read ahead of the environment, and the decision is written back to `SMG_VLLM_SERVICER_IMPL` so the worker's own guard agrees with it. A `VLLM_PLUGINS` setting that leaves out the `smg-servicer` plugin only removes the flag; the environment variable works regardless.

In Rust mode, the servicer starts vLLM's engine core processes from its own process — the same cores `vllm serve --headless` would start, built from the launcher's parsed arguments — and talks to them over a same-host ZMQ connection (over TCP instead when the [data-parallel ranks span hosts](#vllm-multi-node-data-parallelism)); Python keeps only the process lifecycle. That ZMQ hop is inside the worker — the gateway still connects over `grpc://`, so this is not the [ZMQ direct backend](zmq-workers.md). The gateway cannot tell the two implementations apart.

Two launches run vLLM's headless launcher in a spawned child process instead of starting the cores from the servicer: the worker ranks of a multi-node engine, and the `ray` data-parallel backend. Otherwise the servicer sets vLLM's `VLLM_WORKER_MULTIPROC_METHOD` to `spawn` unless the environment already sets it, so the cores are spawned rather than forked; an explicit other value is kept, with a logged warning. One core's exit ends the engine: the servicer shuts the remaining cores down and the worker exits with code 1.

With `smg serve`, an unset `--servicer-impl` leaves the choice to the workers: an `SMG_VLLM_SERVICER_IMPL` exported in your shell reaches them unchanged, and without one they run the servicer package's own default, the Rust servicer. An explicit `--servicer-impl` value — `rust`, or the deprecated `python` — is valid only with `--backend vllm --connection-mode grpc` (any other backend or connection mode is rejected at startup) and is authoritative: it is set as `SMG_VLLM_SERVICER_IMPL` in each worker's environment, overriding an inherited value. A worker on another connection mode (`http` or `zmq`) gets no servicer variable: `smg serve` removes it from that worker's environment.

```bash
smg serve \
  --backend vllm \
  --connection-mode grpc \
  --model meta-llama/Llama-3.1-8B-Instruct \
  --data-parallel-size 2
```

For the Rust servicer to run, the worker's environment needs:

- the `smg` wheel, which carries the Rust servicer binding (`smg.servicer.VllmGrpcServer`)
- `smg-grpc-servicer[vllm]`, which carries the switch and the Rust request path
- a vLLM whose gRPC launcher imports the package's servicer classes at module level — the stock shape, so an unmodified vLLM qualifies — or carries the check (`smg_grpc_servicer.vllm.resolve_servicer_impl`) in its own `serve_grpc`

Misconfiguration fails loudly instead of silently serving Python. `smg serve` refuses to start when the installed vLLM's launcher would not be switched; the check runs whenever the Rust servicer is the effective choice — the default, an explicit `--servicer-impl rust`, or an inherited `SMG_VLLM_SERVICER_IMPL=rust` — and only a `python` chosen by the flag or the variable skips it. An explicit or inherited `rust` also fails startup when `smg-grpc-servicer` is not importable; on the default, a missing package is left to the worker, whose gRPC entrypoint needs the package for either servicer and says so itself. On a worker where the switch never ran (a launcher file executed directly as `__main__`, or one that didn't import the package's servicer before defining `serve_grpc`), the Python servicer itself refuses to start unless `python` was selected explicitly.

Because the servicer's ZMQ connection to the engine cores bypasses vLLM's own frontend, the Rust servicer applies the frontend's token-ID bounds itself, reading the vocabulary off the engine's model configuration and tokenizer. An out-of-vocabulary token ID is an index past the engine's embedding table or logits tensor — one that reached the engine would fault the GPU and take the engine down — so a request carrying one is refused with gRPC `INVALID_ARGUMENT`, a 400 through the gateway, before it reaches the engine:

- **Refused**: prompt token IDs outside the model's vocabulary (on embedding requests too), and `stop_token_ids` entries or `logit_bias` keys outside it. The error message names the offending IDs — for a prompt, the largest one.
- **Dropped instead of refused**: out-of-vocabulary IDs the caller never sent. EOS IDs from the model's configuration or tokenizer, and the stop IDs the servicer derives from single-token string `stop` entries, are dropped when they lie past the vocabulary: the model can never sample them, and a string stop is still matched on the decoded text.
- **Media positions**: a prompt position an attached media item fills may hold any ID up to the tokenizer's largest, added tokens included, even past the model's vocabulary — some multimodal models' placeholder token lies there, and the position takes the item's embedding instead of an embedding-table row. Asking for `prompt_logprobs` removes the allowance: it scores every prompt ID after the first against the model's logits, so such a placeholder is then refused.
- **PD decode leg**: in [PD disaggregation](pd-disaggregation.md), a single-sample (`n` of 1) request claiming `do_remote_prefill: true`, on a worker whose KV connector pulls the prompt's KV on that claim (NIXL, Mooncake or MoRIIO as `kv_consumer` or `kv_both`), has its prompt held to that same tokenizer bound: it carries the prefill side's expanded prompt, and the pulled KV supplies those positions. Only the trailing tokens the engine still computes itself (at least the last; more under a speculative drafter's prefill lookahead) keep the model's bound. On any other connector configuration the claim changes nothing, and `prompt_logprobs` restores the ordinary bounds here too.

`SubscribeKvEvents` relays vLLM's ZMQ KV-event publisher, which the servicer turns on by itself — on this path as on the Python one — when the launcher is given no `--kv-events-config`, at a port found free on the host rather than vLLM's fixed default, so two engines on one host do not collide. An explicit `--kv-events-config` is kept exactly as given, whether it names an endpoint or turns publishing off; without one, `SMG_VLLM_SERVICER_KV_EVENTS=0` in the worker's environment leaves the publisher off. With the publisher off, `SubscribeKvEvents` answers `UNIMPLEMENTED`. On a [multi-node data-parallel launch](#vllm-multi-node-data-parallelism) the automatic publisher stays off, and publishing needs an explicit `--kv-events-config` whose endpoint is exactly `"tcp://*:0"`. See [KV Events Cache-Aware Routing](kv-events-cache-aware.md).

### vLLM Multi-Node Data Parallelism

A vLLM gRPC worker can run its data-parallel ranks across hosts behind one gRPC endpoint. The Rust servicer on the leader node serves the whole engine: it binds the engine handshake at `tcp://<address>:<port>` instead of the same-host IPC wire, starts the leader's own engine cores, and waits for every rank — the remote nodes' included — to dial in before the worker serves (the startup bounds `SMG_VLLM_SERVICER_STARTUP_TIMEOUT_SECS` and `SMG_VLLM_SERVICER_STARTUP_CEILING_SECS` cover that wait). The gateway still connects to `--host` and `--port` over `grpc://` as usual.

On the leader node, give the launch the engine's full width, the leader's share of it, and the TCP endpoint remote engine cores dial:

```bash
python -m vllm.entrypoints.grpc_server \
  --model meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051 \
  --data-parallel-size 4 \
  --data-parallel-size-local 2 \
  --data-parallel-address 10.0.0.5 \
  --data-parallel-rpc-port 13345
```

Start the remaining ranks on the other nodes with vLLM's own headless launcher, aimed at the same address and port; `--data-parallel-start-rank` names each node's first rank:

```bash
vllm serve meta-llama/Llama-3.1-8B-Instruct \
  --headless \
  --data-parallel-size 4 \
  --data-parallel-size-local 2 \
  --data-parallel-start-rank 2 \
  --data-parallel-address 10.0.0.5 \
  --data-parallel-rpc-port 13345
```

The launcher resolves the data-parallel flags on the leader as follows, failing startup on an invalid or conflicting value:

| Flag | Meaning on the leader |
|---|---|
| `--data-parallel-size` | The engine's full data-parallel width, across every node. |
| `--data-parallel-size-local` | How many of those ranks the leader runs. A value equal to the full size — or a `--data-parallel-size` of 1 — keeps the same-host IPC launch; a value above the size fails startup. |
| `--nnodes` | Stands in for an unset `--data-parallel-size-local`: a size that divides evenly over the nodes gives each node `size ÷ nodes` ranks; a node count that is itself a multiple of the size, with the total parallel world size (data × tensor × pipeline × prefill-context) dividing evenly over the nodes, gives the leader one rank. Any other combination fails startup and asks for an explicit `--data-parallel-size-local`. |
| `--data-parallel-address` | A bare host or IP every node can reach — IPv4, a hostname, or an IPv6 literal (brackets accepted). A scheme, path, port or userinfo is refused, as are loopback and wildcard addresses. |
| `--data-parallel-rpc-port` | The TCP port the handshake binds, 1–65535, and required: `SMG_VLLM_SERVICER_HANDSHAKE_PORT` stands in when the flag is unset, and setting both to different ports fails startup. It must differ from the worker's gRPC and metrics ports. |

The leader is rank 0: `--data-parallel-start-rank` and `--node-rank` must be 0 or unset on the gRPC launch — higher ranks belong on the headless nodes. Not supported: `--data-parallel-hybrid-lb`, `--data-parallel-external-lb` and `--data-parallel-rank` (one servicer fronts the whole group), `--data-parallel-backend ray` (its engine actors skip the leader's TCP handshake; use `mp`), and an `ECMooncakeConnector` encoder-cache consumer (remote ranks' encoder-cache endpoints cannot be derived from the leader's single `ec_ip`).

For an MoE model, whose data-parallel ranks step together through one process group, the launcher reads vLLM's rendezvous facts off the leader's parallel config — `data_parallel_master_ip`, `data_parallel_master_port` and `data_parallel_size`, plus the master-port list and coordinator-store port where the installed vLLM has them — and the servicer hands them to every rank, remote and local, in the engine handshake, so all engine cores join the same rendezvous. The fields are validated when the server starts: an empty master IP, a port outside its range, or a size that does not match the engine count fails with an error naming the field. A dense model's ranks run independently, and no rendezvous is sent.

On a multi-node launch the automatic KV-event publisher stays off: a port probed free on the leader means nothing on the other nodes. Without an explicit `--kv-events-config` nothing publishes — the start log says `KV event publishing left off: multi-node data-parallel worker nodes run on separate hosts ...` — and `SubscribeKvEvents` answers `UNIMPLEMENTED`. To publish, pass a `--kv-events-config` that names `"endpoint": "tcp://*:0"` explicitly: vLLM then binds an ephemeral port on each node's own reachable IP (set `VLLM_HOST_IP` on a node whose detected IP is not the reachable one) and reports the concrete address at the handshake, and the servicer subscribes to each rank's reported publisher, keeping each rank's own topic.

Any other endpoint is refused at startup with a message saying why it cannot be both bound and dialed across nodes: a fixed-port wildcard or a loopback host resolves to the wrong host for remote ranks, a concrete IPv4 or hostname address makes vLLM's publisher connect instead of bind (leaving nothing to subscribe to), a fixed IPv6 endpoint does not get ZMQ's IPv6 mode, port 0 on a concrete host is never resolved, and `ipc://` or `inproc://` is node-local. A `replay_endpoint` may be `"tcp://*:0"` too, or a fixed non-loopback IPv4 or hostname `tcp://` address whose per-rank port range — its port through port + local ranks − 1 — stays within 1–65535 and clear of the worker's gRPC and metrics ports. The range must avoid the handshake port as well, unless the replay address and `--data-parallel-address` are two different IP literals and so cannot be the same host. A config that turns publishing off, or names a publisher other than `zmq`, is accepted as given.

Until the handshake completes, `SubscribeKvEvents` answers `UNAVAILABLE` — the publishers' addresses are not yet known — and the gateway's KV-event monitor retries rather than giving up. A rank whose reported endpoint cannot be dialed across hosts, a group where only some ranks report a publisher, or two ranks reporting the same endpoint leaves the relay uninstalled: a warning says why, and `SubscribeKvEvents` answers `UNIMPLEMENTED`. See [KV Events Cache-Aware Routing](kv-events-cache-aware.md) for what the relay feeds.

### Rust SGLang Servicer

SGLang gRPC workers make the same choice: the Rust servicer is the default, and the deprecated Python servicer serves the same gRPC contract when selected explicitly.

Like the vLLM switch, the selection requires SMG v1.12.0 or newer wheels and engine images.

Select an implementation explicitly with `--servicer-impl` on either launch — `python -m smg_grpc_servicer.sglang`, or `python -m sglang.launch_server --grpc-mode` on SGLang releases before 1.0 — a flag the `smg-grpc-servicer` package adds to SGLang's parser as an `sglang.srt.plugins` plugin — or with the `SMG_SGLANG_SERVICER_IMPL` environment variable. `rust` names the default; selecting `python` runs the deprecated Python servicer, and the launcher logs a deprecation warning:

```bash
python -m smg_grpc_servicer.sglang \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051 \
  --servicer-impl python

# The environment variable selects it on the same entrypoint:
SMG_SGLANG_SERVICER_IMPL=python python -m smg_grpc_servicer.sglang \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051
```

When both are set, the flag wins: `--servicer-impl python` overrides an exported `rust`. The decision a flag makes is written back to `SMG_SGLANG_SERVICER_IMPL`, so the processes the worker spawns inherit the same choice. The selection defaults to `rust`, and a value other than `python` or `rust` fails startup. At startup the worker logs which implementation it chose and whether the flag, the environment or the default decided it.

`python -m smg_grpc_servicer.sglang --help` and `python -m sglang.launch_server --help` list the flag. SGLang's `sglang serve` wrapper prints its help before plugins load, so the flag is missing from that listing but still accepted. A `SGLANG_PLUGINS` setting that leaves out the `smg-servicer` plugin only removes the flag; the environment variable works regardless.

`smg serve`'s `--servicer-impl` stays scoped to vLLM: it rejects an explicit value for every other backend. An `SMG_SGLANG_SERVICER_IMPL` exported before `smg serve --backend sglang --connection-mode grpc` reaches its workers too, since worker environments inherit the shell's, and no `smg serve` flag overrides an inherited value the way `--servicer-impl` does for vLLM.

In Rust mode, the entrypoint hands the process to the Rust servicer (`smg.servicer.SglangGrpcServer`, which needs the `smg` wheel installed alongside `smg-grpc-servicer[sglang]`) before any Python gRPC machinery exists: the Rust server speaks the gRPC contract on the worker's host and port, the scheduler runs headless in a spawned child over a same-host msgpack ZMQ connection (over TCP instead when the [attention-DP ranks span hosts](#sglang-multi-node-engines)), and Python keeps only the process lifecycle. As with vLLM, that ZMQ hop is inside the worker — the gateway still connects over `grpc://`, so this is not the [ZMQ direct backend](zmq-workers.md), and the gateway cannot tell the two implementations apart.

What the scheduler's msgpack wire does not carry, the Rust path reports rather than emulates:

- An encoder-only worker refuses to start on the Rust path (SGLang runs that role on its own encoder server, not on a servicer), as does a language-only worker on the `zmq_to_tokenizer` encoder transfer backend (the frontend itself receives and processes the embeddings there, which neither servicer runs). A language-only worker on the backends whose scheduler ranks receive the embeddings is served as on the Python servicer.
- A prefill leg of several plain data-parallel replicas — `--dp-size N` without attention DP — is served when it follows the bootstrap room, the engine's default placement on a prefill side (`--load-balance-method auto` or `follow_bootstrap_room`): each request tells the engine's KV sender which replica it runs on, and the decode leg derives that replica from the room. `SGLANG_DISAGGREGATION_FORCE_QUERY_PREFILL_DP_RANK` must stay off on both legs; the prefill worker reads its own value at launch in place of the decode side's, which it cannot see. Under any other load-balance method, or with that variable on, the prefill worker refuses to start: run attention DP (`--tp-size N --attn-dp-size N`) or one rank per leg instead. Any other prefill or decode leg is served as on the Python servicer.
- A multimodal payload of image, video or audio references without preprocessed tensors — the encoders' input in encode/prefill disaggregation — is refused per request on every worker but two: a language-only one, whose encode dispatch hands the references to the encoders, and one running SMG's own media pipeline (`SMG_SGLANG_MM_PROCESSOR=smg`), which fetches and processes image and video references itself (see [SMG's Pipeline on the SGLang Servicer](../concepts/architecture/multimodal.md#smgs-pipeline-on-the-sglang-servicer)); combining the two refuses the worker's start. Which modalities the encoders take depends on the receiver mode the worker was started in (`SGLANG_ENCODER_MM_RECEIVER_MODE`, `http` by default): `http` encoders take every modality the encoder runtime runs (image, video and audio), while the `grpc` encoder service takes images only. Under `grpc`, a request naming video or audio references is refused before any dispatch. A receiver mode other than `http` or `grpc` fails the language-only worker's startup. The tensors the gateway preprocesses in gRPC mode reach the scheduler as its own processor's output on every worker, whatever the receiver mode. LoRA loading answers UNIMPLEMENTED (the Python servicer does not serve it either).
- SGLang's HTTP sidecar is not started: its admin and profiling endpoints stay off. SGLang's scheduler metrics are still served under `--enable-metrics` (see below).

`Embed`, `FlushCache` and profiling answer as on the Python servicer.

Hidden states are served on the Rust path only. A request that asks for them (`return_hidden_states`) gets the model's final hidden layer back on the gRPC response stream, one row per position a forward pass ran on: the prompt positions the prefill computed (a prefix served from the cache has none), then each generated token the engine fed back. The last generated token is never fed back, so a request gets (prompt − cached prefix) + generated − 1 rows. Each response chunk carries the rows its step added, flattened into one float array the caller splits by the model's hidden size. The completion carries the whole list again, one entry per row with its absolute position in the sequence and its layer — always `-1`, the final hidden layer.

The engine must be launched to capture hidden states for every token: add `--return-hidden-states-mode full` to the worker's launch (the legacy `--enable-return-hidden-states` flag reads as `full`). On an engine launched below `full` — `last`, or no mode set — both servicers refuse the request before the scheduler sees it, answering `INVALID_ARGUMENT` (a 400 through the gateway) with SGLang's own error text naming that flag. An engine release whose server arguments know neither flag has no such cap, and the Rust servicer leaves the decision to the scheduler. The deprecated Python servicer returns no hidden states on any launch: even on an engine launched with `full`, it refuses the request — again `INVALID_ARGUMENT` — with a message pointing at the Rust servicer.

Under `--enable-metrics`, the scheduler ranks record SGLang's scheduler series — running and queued requests, KV cache usage, generation throughput, queue time, cache hit rate — and the worker serves them where the sidecar would: `GET /metrics` on `--host`, at `--smg-http-sidecar-port` when set and `--port + 1` otherwise. The series carry SGLang's own metric names, so a scrape set up for the sidecar keeps the scheduler's series. The sidecar's frontend series (requests, aborts, time to first token, inter-token latency) are not recorded on this path; their counterparts are the Rust servicer's own `smg_servicer_*` families, served on `--metrics-port` when one is given (see the [Servicer Metrics Reference](../reference/servicer-metrics.md)). When the scheduler-metrics listener cannot start — its port taken, for example — the worker logs a warning and serves on without it.

`SubscribeKvEvents` relays SGLang's ZMQ KV-event publisher, which the servicer turns on by itself — on this path as on the Python one — when the launcher is given no `--kv-events-config`, at a port found free on the host rather than SGLang's fixed default. An explicit configuration is kept exactly as given, whether it names an endpoint or turns publishing off; without one, `SMG_SGLANG_SERVICER_KV_EVENTS=0` leaves the publisher off. With the publisher off, `SubscribeKvEvents` answers `UNIMPLEMENTED`. On a [multi-node attention-DP launch](#sglang-multi-node-engines) the automatic publisher stays off, and publishing needs an explicit `--kv-events-config` at a wildcard fixed-port endpoint. See [KV Events Cache-Aware Routing](kv-events-cache-aware.md).

### SGLang Multi-Node Engines

An SGLang gRPC worker can run one engine across nodes behind one gRPC endpoint, on the Rust servicer. The launch takes SGLang's own multi-node flags — `--nnodes`, `--node-rank` and `--dist-init-addr <host>:<port>`, where the host is the leader node's address, reachable from every node (an IPv4 literal, a hostname, or a bracketed IPv6 literal; loopback and wildcard addresses are refused) — on the same `python -m smg_grpc_servicer.sglang` command on every node, only `--node-rank` differing. Node 0 is the leader: its servicer serves the whole engine on `--host` and `--port`, and waits for every scheduler rank — the other nodes' included — to dial in before the worker serves (the startup bounds `SMG_SGLANG_SERVICER_STARTUP_TIMEOUT_SECS` and `SMG_SGLANG_SERVICER_STARTUP_CEILING_SECS` cover that wait). The gateway connects to the leader over `grpc://` as usual.

On the leader node, with two nodes of eight GPUs each:

```bash
python -m smg_grpc_servicer.sglang \
  --model-path deepseek-ai/DeepSeek-V3 \
  --host 0.0.0.0 \
  --port 50051 \
  --tp-size 16 \
  --enable-dp-attention \
  --dp-size 16 \
  --nnodes 2 \
  --node-rank 0 \
  --dist-init-addr 10.0.0.5:20000
```

The other node runs the same command with `--node-rank 1`.

A follower node (`--node-rank` 1 and up) binds no gRPC server: its `--port` goes unused and it runs only its local scheduler ranks — though under `--enable-metrics` it serves SGLang's scheduler metrics at the sidecar's address, as the leader does. On a prefill leg of [PD disaggregation](pd-disaggregation.md), the KV bootstrap server starts on the leader node only.

A health probe pointed at a follower's unused gRPC port only ever fails; its liveness probe is `python3 -I -m smg_grpc_servicer.sglang.worker_probe`, which passes while the node's ranks hold their connection to the leader's `--dist-init-addr` store and fails once that connection is gone — a leader restart, for example — so the orphaned follower is restarted instead of waiting on a dead store. Without arguments the probe reads the leader off the follower's own command line; `--leader` names it by a DNS name instead, re-resolved on every run, so a recreated leader at a new address fails the probe even while stale connections linger.

On the first SIGTERM or SIGINT a follower keeps its ranks alive for up to `SMG_SGLANG_SERVICER_DRAIN_SECS` seconds (default `30`), so the leader can finish draining in-flight requests through them; a local rank exiting during that window, or a second signal, ends the drain at once. A rank that exits unasked fails the follower with exit code 1, as on the leader.

Where the scheduler wire runs depends on the layout:

- **Attention DP across nodes** — more than one scheduler rank (`--enable-dp-attention` with `--dp-size`, or `--attn-dp-size`, above 1) under an `--nnodes` above 1. The wire leaves the same-host IPC sockets: the leader binds the engine handshake at the `--dist-init-addr` host, on that address's port plus 29 (minus 29 when plus 29 passes 65535) — `tcp://10.0.0.5:20029` in the example above — every node's ranks dial it, and the data-plane sockets bind ephemeral TCP ports on the same address, which each rank learns from the handshake. `SMG_SGLANG_SERVICER_HANDSHAKE_PORT` replaces the derived port: set it to the same value on every node. A handshake port that lands on one of SGLang's own distributed ports fails startup with an error naming the variable.
- **TP/PP alone across nodes** — one scheduler rank. The leader keeps the same-host wire, and a follower's processes hold their share of the tensor- or pipeline-parallel group without ever dialing the servicer.

Not supported, each refused at startup with an error naming the flag: `--use-ray`; elastic EP (`--ep-join-mode scale` or `--elastic-ep-backend`); DWDP (`--dwdp-size` above 1); and plain data-parallel replicas across nodes (`--dp-size` above 1 without attention DP) — enable attention DP, or keep the replicas on one host. A `--tp-size` × `--pp-size` product that is not evenly divisible by `--nnodes` fails too, as do a missing or malformed `--dist-init-addr` (it must be `<host>:<port>` without a scheme, credentials or path) and, with attention DP, a `--dist-init-addr` port above 65522 (SGLang's own attention-DP broadcast port, 13 above it, must fit in the port range).

On a multi-node attention-DP launch the automatic KV-event publisher stays off: a port probed free on the leader means nothing on the other nodes. Without an explicit `--kv-events-config` nothing publishes — the start log says `KV event publishing left off: multi-node data-parallel scheduler ranks run on separate hosts ...` — and `SubscribeKvEvents` answers `UNIMPLEMENTED`. To publish, pass a config whose endpoint is a wildcard at a fixed port, such as `"tcp://*:5557"`: each rank binds its own port — the endpoint's port plus its rank — on its own node, resolves its node's reachable address (toward the leader; `SGLANG_HOST_IP` overrides the detection) and reports the concrete address at the engine handshake, and the servicer subscribes to each rank's reported publisher, keeping each rank's own topic. A multi-node TP/PP launch keeps the single-host behavior instead: the automatic publisher turns on at a free port on the leader, clear of SGLang's distributed ports.

Any other attention-DP endpoint is refused at startup with a message saying why: `ipc://` and `inproc://` are node-local; port 0 is never resolved (unlike the [vLLM multi-node endpoint](#vllm-multi-node-data-parallelism), SGLang offsets a fixed port by rank rather than binding ephemeral ports); a loopback host resolves to the wrong host for remote subscribers; an IPv6 endpoint does not get ZMQ's IPv6 mode from SGLang's publisher; and a concrete host makes SGLang's publisher connect instead of bind — leaving nothing to subscribe to — so it is refused unless the installed SGLang honors `"bind": true` (its `KVEventsConfig` gained the field in v0.5.23). On releases that honor the field, an explicit `"bind": false` is refused whatever the endpoint's host. The per-rank port range — the endpoint's port through port + ranks − 1 — must stay within 65535 and clear of SGLang's distributed ports, the handshake port and the worker's other listeners. A `replay_endpoint` may come too, under the same fixed-port rules, its per-node ports clear of the publisher's. A config that turns publishing off, or names a publisher other than `zmq`, is accepted as given.

Until every rank's handshake completes, `SubscribeKvEvents` answers `UNAVAILABLE` — the publishers' addresses are not yet known — and the gateway's KV-event monitor retries rather than giving up. A rank that resolves no reachable address of its endpoint's family reports the wildcard unresolved (a warning on that rank says to set `SGLANG_HOST_IP`), and the relay is then left uninstalled, as it is when only some ranks report a publisher or two ranks report the same endpoint: a warning says why, and `SubscribeKvEvents` answers `UNIMPLEMENTED`. See [KV Events Cache-Aware Routing](kv-events-cache-aware.md) for what the relay feeds.

### Rust TokenSpeed Servicer

TokenSpeed gRPC workers make the same choice: the Rust servicer is the default, and the deprecated Python servicer serves the same gRPC contract when selected explicitly.

Like the vLLM and SGLang switches, the selection requires SMG v1.12.0 or newer wheels and engine images.

Select an implementation explicitly with `--servicer-impl` on `python -m smg_grpc_servicer.tokenspeed` — this launcher's own flag, which `--help` lists ahead of TokenSpeed's `ServerArgs` flags — or with the `SMG_TOKENSPEED_SERVICER_IMPL` environment variable. `rust` names the default; selecting `python` runs the deprecated Python servicer, and the launcher logs a deprecation warning:

```bash
python -m smg_grpc_servicer.tokenspeed \
  --model meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051 \
  --servicer-impl python

# The environment variable selects it on the same entrypoint:
SMG_TOKENSPEED_SERVICER_IMPL=python python -m smg_grpc_servicer.tokenspeed \
  --model meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051
```

When both are set, the flag wins: `--servicer-impl python` overrides an exported `rust`. The decision a flag makes is written back to `SMG_TOKENSPEED_SERVICER_IMPL`, so the processes the worker spawns inherit the same choice. The selection defaults to `rust`, and a value other than `python` or `rust` fails startup. At startup the worker logs which implementation it chose and whether the flag, the environment or the default decided it.

This launcher is also the process `ts serve` spawns for its gRPC worker. `smg serve` offers no path here: its `--servicer-impl` stays scoped to vLLM, and it drives TokenSpeed workers over `--connection-mode zmq` only — start the worker directly and connect it with `smg launch`.

In Rust mode, the entrypoint hands the process to the Rust servicer (`smg.servicer.TokenSpeedGrpcServer`, which needs the `smg` wheel installed alongside `smg-grpc-servicer`) before any TokenSpeed engine or Python gRPC machinery exists: the Rust server speaks the gRPC contract on the worker's host and port, the scheduler(s) run headless in a spawned child — TokenSpeed's own headless launch, what `ts serve --headless` runs — over a same-host msgpack ZMQ connection, and Python keeps only the process lifecycle. As with vLLM and SGLang, that ZMQ hop is inside the worker: the gateway still connects over `grpc://`, so this is not the [ZMQ direct backend](zmq-workers.md), and the gateway cannot tell the two implementations apart.

What the scheduler's msgpack wire does not carry, the Rust path reports rather than emulates:

- `FlushCache` and profiling answer UNIMPLEMENTED on a TokenSpeed whose handshake declares no control reply; one that declares it gets them as control calls, each scheduler rank's own handler answering.
- `top_logprobs` above 1 and prompt logprobs each ride their own output columns: a TokenSpeed whose handshake declares a feature's columns (every scheduler rank must declare them) serves it, and one that does not declare them refuses it per request with `INVALID_ARGUMENT`. Selected-token logprobs (`token_ids_logprob`) are refused on every TokenSpeed.
- The msgpack wire bypasses the engine's input processor, which computes a multimodal item's MRoPE position table on the Python path. Items of the Qwen3.5 lineage (Qwen3.5, Qwen3.5-MoE, Qwen4-Exp) and of Qwen3-Omni are served anyway: the Rust servicer computes each family's table itself, as the engine would. The Qwen3.5 lineage's rule reads the checkpoint's `vision_config.spatial_merge_size`, `image_token_id`, and `video_token_id`. Qwen3-Omni's rule reads its facts under the checkpoint's `thinker_config`: `vision_config.spatial_merge_size`, plus the clock facts `position_id_per_seconds` and `seconds_per_chunk`, which take the engine's defaults (13 and 2.0) when the thinker config leaves them unsaid. On a checkpoint missing a fact its family's rule needs, every multimodal request is refused with an error naming the facts. Items of other MRoPE families (for example Qwen3-VL) are refused per request; the Python servicer serves those models through the engine's own input processor.
- The [RL control plane](rl-control-plane.md) extras stay with the Python servicer: the `rl.*` capability advertisement, the live `weight_version` on generate responses, and `is_paused`.

PD and EPD disaggregation are served, with the same `--disaggregation-*` flags as on the Python servicer (launch commands in [PD Disaggregation](pd-disaggregation.md#tokenspeed-pd-and-epd-grpc)): a disaggregated request's KV bootstrap fields ride the wire as the Python servicer forwards them, and a prefill launch starts the engine's KV bootstrap server — the rendezvous the decode side discovers its KV at (`--disaggregation-bootstrap-port`) — before the scheduler ranks start.

The EPD encode role needs an engine build whose msgpack wire carries the encode request: the Rust servicer mounts the encoder service and hands each encode request to the engine over the wire. On a build whose wire predates the encode request, an encode launch fails at startup with an error naming the gap and pointing at the deprecated Python servicer, which serves the role on that engine. The other roles run on either engine build.

Credentials are redacted from the `server_args` the worker reports exactly as on the Python servicer.

`SubscribeKvEvents` relays TokenSpeed's ZMQ KV-event publisher, which the servicer turns on by itself — on this path as on the Python one — when the launcher is given no `--kv-events-config`, at a port found free on the host rather than TokenSpeed's fixed default. An explicit configuration is kept exactly as given, whether it names an endpoint or turns publishing off; without one, `SMG_TOKENSPEED_SERVICER_KV_EVENTS=0` leaves the publisher off. With the publisher off, `SubscribeKvEvents` answers `UNIMPLEMENTED`.

A hybrid model (Gated DeltaNet, Mamba or KDA layers) keeps its recurrent state in State groups of TokenSpeed's cache, and whether the publisher turns on by itself for such a model depends on the engine installed beside the servicer. An engine whose KV events name their cache group — its `KVEvent.BlockStored` carries `group_idx` — publishes the model's history chain beside its State checkpoints, and the publisher turns on as for any other model. An engine whose events carry no group publishes a boundary only while every group holds it, so the model's history chain would never reach the router: on such an engine the servicer leaves the publisher off and logs why once (`KV event publishing left off: ...`, naming the model's State layers). An explicit `--kv-events-config` turns the publisher on anyway.

Tuning environment variables: `SMG_TOKENSPEED_SERVICER_HANDSHAKE_PORT` (default: a free port) pins the port the headless scheduler dials, and `SMG_TOKENSPEED_SERVICER_DRAIN_SECS` (default `30`) is the most a shutdown signal waits for in-flight streams to finish; the drain ends as soon as none is left, so an idle worker does not wait the bound out.

A stream still open when the worker shuts down — the drain bound ran out, a second signal cut the drain short, or the engine itself exited — ends with gRPC `UNAVAILABLE` and the message `servicer shutting down: the engine went away before the request completed`, never with a completion a caller could read as a short answer. The gateway counts that as a worker failure, and the worker records the request in [`smg_servicer_requests_total`](../reference/servicer-metrics.md#smg_servicer_requests_total) with finish reason `cut`. Completions already produced are kept: a choice that the engine or a stop-string match had finished just before the shutdown still sends its completion, and a request whose every choice had finished ends cleanly, with no error. Only the caller's own abort — the `Abort` RPC the gateway sends when a client cancels — ends an open choice with a completion whose finish reason is `abort`.

Two bounds cover startup. `SMG_TOKENSPEED_SERVICER_STARTUP_TIMEOUT_SECS` (default `1800`) bounds the wait for a sign of life from the scheduler during the handshake: the launcher reports the scheduler process alive each time it polls it, and the handshake's own messages count too, so a slow but living start — model load and kernel JIT compilation on a cold cache — can outlast this bound and still complete, while a scheduler process that died fails fast instead of waiting it out. `SMG_TOKENSPEED_SERVICER_STARTUP_CEILING_SECS` (default `14400`, four hours) is the most a start may take however alive the scheduler is; `0` lifts the ceiling.

Once the scheduler is connected, `SMG_TOKENSPEED_SERVICER_SILENCE_TIMEOUT_SECS` (default `300`) is how long the scheduler may hold requests in flight, in total since its last sign of life, with nothing pending prefill, before the servicer treats it as dead, fails them and closes the link for the launcher to restart the pair. An output of any kind is a sign of life, and so is a KV-event batch the scheduler's publisher sends: storing or freeing KV blocks is the scheduler's own work, so a chunked prefill that publishes its blocks chunk by chunk is not read as a dead scheduler, even though this wire carries token batches only and says nothing for a prompt until its first token. Only a batch read live off the publisher, in the publisher's sequence, counts — a batch filled in from gap replay, a repeat of a sequence already relayed, a state-snapshot chunk and the relay's load-only heartbeats are not the scheduler's current work and end no silence. Prompt tokens pending prefill — those of requests the scheduler has accepted and produced nothing for yet — extend that bound at `SMG_TOKENSPEED_SERVICER_PREFILL_TOKENS_PER_SEC` (default `2000` tokens per second: 500 s per million pending prompt tokens); that allowance is what keeps a long prefill from reading as a dead scheduler when it publishes no KV events. The rate is a bound on how slowly a healthy scheduler may prefill, not an estimate of how fast it does; `0` allows nothing.

The vLLM and SGLang Rust servicers take the same drain, startup and silence knobs under their `SMG_VLLM_SERVICER_*` and `SMG_SGLANG_SERVICER_*` names, and their shutdowns end a still-open stream the same way.

After the handshake, the [planned warm-up](#planned-warm-up-before-serving) runs before the worker reports `SERVING`; `SMG_TOKENSPEED_SERVICER_WARMUP` tunes or disables it.

### Rust TensorRT-LLM Servicer

TensorRT-LLM is the one engine whose default stays Python: its own `serve` command serves the gRPC contract in-process from the engine's tree. Setting `SMG_TRTLLM_SERVICER_IMPL=rust` in that launch's environment — or starting the worker with the package's launcher, `python -m smg_grpc_servicer.trtllm --model <model> --port 50051 --servicer-impl rust`, whose `--llm-args` carries the LLM API's keywords as JSON text or `@file` — serves the same contract from a Rust servicer instead: the engine runs behind a wire shim in a spawned child over a same-host msgpack ZMQ connection, Python keeps only the process lifecycle, and the gateway cannot tell the two apart. The Rust path needs the `smg` wheel and an engine build that carries the shim (`tensorrt_llm.grpc.smg.shim`, or the `trtllm_smg_shim` package installed beside it).

What the wire does not carry, the Rust path refuses by name rather than drops: beam search, the logits-returning flags, KV-cache retention, prompt-tuning and lookahead configs. `Embed` answers UNIMPLEMENTED, as the engine's own servicer answers it. A full `SubscribeKvEvents` answers UNIMPLEMENTED with the reason — this launcher hands the servicer no KV-event publisher — while a loads-only subscription streams the servicer's own load records. The drain, startup and silence knobs are the shared ones under the `SMG_TRTLLM_SERVICER_*` names, and `--metrics-port` serves the Rust servicer's own metric families (see the [Servicer Metrics Reference](../reference/servicer-metrics.md)). Neither implementation runs a planned warm-up.

---

## Connect SMG

Point SMG at the gRPC worker with a `grpc://` URL. SMG detects the engine on its own by probing for SGLang, vLLM, TensorRT-LLM, TokenSpeed and MLX in turn:

```bash
smg launch \
  --worker-urls grpc://localhost:50051 \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --host 0.0.0.0 \
  --port 30000
```

!!! note "How the gateway finds the tokenizer"
    The gateway needs each model's tokenizer to apply chat templates, count tokens, and parse tool calls. When a worker registers, SMG loads the tokenizer from the `tokenizer_path` or `model_path` the worker reports (vLLM, SGLang, TokenSpeed and MLX report one), and falls back to `--tokenizer-path` or `--model-path`. If that path doesn't load on the gateway host, for example because it's a directory on the worker's machine, SMG fetches the tokenizer files from the worker over gRPC. TensorRT-LLM workers report no path, so pass `--model-path` or `--tokenizer-path` for them.

    A tokenizer loaded by a worker's registration is unloaded when the model's last worker is removed; the model's next worker registration loads it afresh. Tokenizers loaded at startup or registered through the tokenizer API stay loaded. `--disable-tokenizer-autoload` turns the automatic loading and unloading off; tokenizers then come only from the [tokenizer API](../reference/api/admin.md).

!!! warning "The gateway-to-worker gRPC hop is plaintext"
    The gateway dials gRPC workers without TLS: a `grpcs://` URL is refused wherever it is given — at startup, at the worker API, and from a discovery manifest — and the client-certificate flags (`--client-cert-path`, `--client-key-path`, `--ca-cert-paths`) act on the gateway's HTTPS connections only, changing nothing on a gRPC dial. To encrypt and authenticate this hop, run the gateway and the workers in a service mesh. See [Gateway to gRPC Workers](tls.md#gateway-to-grpc-workers).

The API is still OpenAI-compatible, so clients send the same requests as with HTTP workers:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [
      {"role": "user", "content": "Hello!"}
    ]
  }'
```

---

## Multiple gRPC Workers

```bash
smg launch \
  --worker-urls grpc://worker1:50051 grpc://worker2:50052 \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --policy round_robin
```

---

## Reasoning Extraction

For thinking models (DeepSeek-R1, Qwen3, and others), SMG moves chain-of-thought content into a separate field. One format table per model reads both the reasoning and the tool calls in its output, and SMG resolves the table from the checkpoint itself — its registry knows the published checkpoints by repository name, under any organisation or local path — so a known model needs no flag:

```bash
smg launch \
  --worker-urls grpc://worker:50051 \
  --model-path deepseek-ai/DeepSeek-R1
```

`--reasoning-parser` names a table for the models the registry does not know (DeepSeek-R1's is `deepseek_v3`); set alone with a table name, it never overrides a known checkpoint's own table. Separation is on by default, so a plain request is enough:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-ai/DeepSeek-R1",
    "messages": [{"role": "user", "content": "What is 25 * 37?"}]
  }'
```

The response includes both fields:

```json
{
  "choices": [{
    "message": {
      "role": "assistant",
      "content": "925",
      "reasoning_content": "Let me calculate 25 * 37 step by step..."
    }
  }]
}
```

Send `"separate_reasoning": false` to keep the reasoning in `content`.

### Format Tables

`--reasoning-parser` and `--tool-call-parser` take the same names: a format table (`qwen3`, `qwen2.5`, `json`, `deepseek_v3.1`, `kimi_k2`, `glm4`, `minimax_m3`, and the rest) or `hf`, which reads the model with the parser compiled from its own response template (`hf` owns both channels, so the other flag must name `hf` or nothing). Any other name fails startup. A table reads both channels — the thought and the calls — so a name on either flag selects the table for both, and when the two flags name different tables, `--tool-call-parser` wins. `plain` is the no-parsing table: every byte of the output stays in `content`. The [gRPC Pipeline](../concepts/architecture/grpc-pipeline.md) page lists every table and the checkpoints each one reads.

---

## Tool Calling

In gRPC mode, SMG parses function calls from model output with the same per-model table that reads the reasoning. The registry covers the published checkpoints — Llama-3.2-3B-Instruct reads with the `json` table — so a known model needs no flag:

```bash
smg launch \
  --worker-urls grpc://worker:50051 \
  --model-path meta-llama/Llama-3.2-3B-Instruct
```

For a checkpoint the registry does not know, name its table with `--tool-call-parser` (for example `--tool-call-parser json` for a model that emits plain JSON calls). Unlike a `--reasoning-parser` set alone, a `--tool-call-parser` reads ahead of the registry: it selects the table for every model without a [per-model override](#per-model-parsers), except one whose card marks its table (the gpt-oss family), which keeps it.

To have the gateway execute MCP tools on `/v1/responses`, add `--mcp-config-path`; see [MCP in Responses API](mcp.md).

### Per-Model Parsers

When one gateway serves several model families, set the table per model through the worker API. A `tool_parser` or `reasoning_parser` label on the worker registration takes the same names as the flags and reads ahead of the registry and the flags for that worker's model (GLM-4.7's table is `glm`):

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -d '{
    "url": "grpc://glm-worker:50051",
    "labels": {"tool_parser": "glm"}
  }'
```

One table reads both channels, so one label is enough; a worker that sets both labels with different names reads with the `tool_parser` one. An unknown name fails the registration. See the [gRPC Pipeline](../concepts/architecture/grpc-pipeline.md) page for the full precedence rules.

---

## HTTP vs gRPC: When to Use Which

| Use Case | Recommended Mode |
|----------|-----------------|
| Workers already run OpenAI-compatible HTTP servers | HTTP |
| You need gateway-level tool parsing, reasoning extraction, or Responses MCP | gRPC |
| You serve several model families and want parsers chosen per model | gRPC |
| You want cache-aware routing on token IDs | gRPC |
| Simplest possible setup | HTTP |

---

## Troubleshooting

| Symptom | Cause | Solution |
|---------|-------|----------|
| 404 `model_not_found` | No registered worker serves the requested model name | Check `GET /v1/models` and send a served model name or alias |
| 503 `no_available_workers` | Every worker for the model is unhealthy or has an open circuit breaker | Check worker health and logs |
| A `grpcs://` URL is refused — startup fails, or `POST /workers` answers 400 — with `grpcs:// workers are not supported without TLS configured on this host` | The gateway's gRPC channel has no TLS, so TLS gRPC endpoints are refused by name | Use `grpc://`, and a service mesh when the hop must be encrypted ([Gateway to gRPC Workers](tls.md#gateway-to-grpc-workers)) |
| A worker's gRPC health stays `NOT_SERVING` after the engine loaded; on the Rust path requests get `UNAVAILABLE` `servicer is warming up` | The [planned warm-up](#planned-warm-up-before-serving) is still running — about a minute by default, ten minutes or more on a multi-process TokenSpeed engine | Wait for the worker's `Planned warm-up over` log line, or set its warm-up variable to `fast` or `off` |
| 503 `tokenizer_not_ready` | The model's tokenizer is still loading (the gateway loads it after the worker registers) | Retry; the response carries `Retry-After: 1`, and `/readiness` reports the same state |
| 503 `tokenizer_load_failed` | The model's tokenizer won't load on its own — no `tokenizer_path` or `model_path` to load from, the load failed, or the tokenizer was removed; the message names the reason, and the gateway log has the details | Pass `--model-path` or set a `tokenizer_path` label and re-register the worker, or register a tokenizer with `POST /v1/tokenizers`; retrying the request changes nothing until a tokenizer registers |
| 500 `tokenizer_not_found` | The model has no tokenizer and `--disable-tokenizer-autoload` is set, so the gateway won't load one itself | Register a tokenizer with `POST /v1/tokenizers` |
| Tool calls or reasoning left in `content` | No table reads the model: the registry does not know the checkpoint and no flag or label names a table | Set `--tool-call-parser` / `--reasoning-parser` or a per-model label to a [format table](#format-tables) name |

---

## Next Steps

- [gRPC Pipeline Concepts](../concepts/architecture/grpc-pipeline.md) — Pipeline architecture, table selection, and every supported format table
- [ZMQ Workers](zmq-workers.md) — vLLM, TokenSpeed, and SGLang engines over the ZMQ direct backend
- [Multimodal Pipeline](../concepts/architecture/multimodal.md) — Image and video processing on the router or the worker
- [Tokenizer Caching](../concepts/performance/tokenizer-caching.md) — Two-level cache for reduced CPU overhead
- [MCP in Responses API](mcp.md) — Configure Model Context Protocol servers for `/v1/responses`
- [PD Disaggregation](pd-disaggregation.md) — Separate prefill and decode with gRPC workers

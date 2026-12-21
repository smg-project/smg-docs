---
title: PD Disaggregation
---

# PD Disaggregation

Prefill-Decode (PD) disaggregation runs the two phases of LLM inference on separate workers. Prefill workers process the prompt and build its KV cache. Decode workers take over that cache and generate the output tokens. For every request, SMG picks a prefill/decode pair, runs the KV handoff the way the engine expects, and returns the decode worker's output to the client.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-lightning-bolt: Optimized TTFT

Prefill workers only process prompts, so a new prompt never waits behind a decode batch.

</div>

<div class="card" markdown>

### :material-speedometer: Optimized TPOT

Decode workers only generate tokens, so their batches are not interrupted by prompt processing.

</div>

<div class="card" markdown>

### :material-arrow-expand-all: Independent Scaling

Size and scale the prefill and decode pools separately, each with its own routing policy.

</div>

<div class="card" markdown>

### :material-memory: KV Handoff

SMG speaks each engine's handoff protocol: bootstrap rooms for SGLang and TokenSpeed, `kv_transfer_params` relay for vLLM.

</div>

</div>

---

## Why Disaggregate?

Traditional LLM inference has two distinct phases with different characteristics:

| Phase | Compute Pattern | Bottleneck | Optimization |
|-------|-----------------|------------|--------------|
| **Prefill** | Compute-bound, parallel | GPU compute | Batch similar-length prompts |
| **Decode** | Memory-bound, sequential | Memory bandwidth | Maximize batch size |

Running both phases on the same worker creates inefficiencies:

- Prefill batches are delayed waiting for decode slots
- Decode batches are small due to prefill memory pressure
- Neither phase is optimally configured

**PD disaggregation solves this** by dedicating workers to each phase.

---

## Supported Engines

| Engine | Worker transport | Dispatch | KV transfer |
|--------|------------------|----------|-------------|
| **SGLang** | HTTP or gRPC | Parallel, bootstrap room | Mooncake or NIXL (engine flag `--disaggregation-transfer-backend`) |
| **vLLM** | HTTP or gRPC | Sequential, `kv_transfer_params` relay; MoRI-IO WRITE optionally concurrent | `NixlConnector` or `MooncakeConnector` (engine flag `--kv-transfer-config`); [`MoRIIOConnector`](#mori-io-http) over HTTP; shared-store connectors run storage-side (see [Connector Modes](#connector-modes)) |
| **TokenSpeed** | gRPC or ZMQ | Parallel, KV bootstrap room | Mooncake |

- **The worker URL scheme selects the path.** `http://` workers go through the HTTP PD router, which forwards the client's JSON body to both legs and adds the handoff fields. `grpc://` workers go through the [gRPC pipeline](../architecture/grpc-pipeline.md), where SMG tokenizes the prompt and parses the output itself.
- **Other runtimes have no PD protocol.** TensorRT-LLM and MLX cannot serve as PD legs. A gRPC PD request that lands on another runtime fails with 400 `runtime_pd_not_supported`.
- **Direct ZMQ legs are TokenSpeed only.** A TokenSpeed engine serves prefill, decode, and encode over direct ZMQ (an `ipc://` or `tcp://` URL). These legs go through the [gRPC pipeline](../architecture/grpc-pipeline.md) like `grpc://` workers, and the rendezvous reaches the engine as KV bootstrap fields on the ZMQ wire. A vLLM or SGLang ZMQ worker registered as prefill, decode, or encode fails registration, because those engines' ZMQ wires carry no KV-transfer metadata. See [ZMQ Workers](../../getting-started/zmq-workers.md).
- **EPD adds an encode leg.** For multimodal models on SGLang, vLLM, or TokenSpeed, [EPD](#epd-encode-prefill-decode) moves the media encoding onto separate encode workers.

---

## How It Works

### Parallel Dispatch (SGLang, TokenSpeed)

<div class="architecture-diagram" markdown>

![SGLang PD Parallel Dispatch Sequence](../../assets/images/pd-sglang.svg)

</div>

1. **Select a pair.** The prefill policy picks a prefill worker, then the decode policy picks one of the decode workers that can pair with it (see [Pairing](#prefilldecode-pairing)).
2. **Mint a rendezvous.** SMG generates a bootstrap room and points both legs at the prefill worker's bootstrap server: its host and the bootstrap port the worker was registered with. Over HTTP, SMG adds `bootstrap_host`, `bootstrap_port`, and `bootstrap_room` to the JSON body of both legs. Over gRPC, SGLang receives them as disaggregation parameters and TokenSpeed as KV bootstrap fields.
3. **Dispatch both legs at once.** The engines use the room to find each other, and the prefill engine transfers the KV cache it computes to the decode engine.
4. **Stream the decode output** back to the client.

Register every prefill worker with its bootstrap port (`--prefill <url> <port>`). Over gRPC, a prefill worker without one is addressed on port 8998. Over HTTP, SMG forwards the registered value as it is.

A data-parallel SGLang engine registers one worker per DP rank by default (see [Flags](#flags): `--prefill-dp-aware`, `--decode-dp-aware`), and each leg carries the DP rank of its selected rank worker. Over HTTP, SMG also mints every room — the request's single room, or one per prompt in a batch — to land on the selected prefill worker's rank: SGLang's prefill engine, under its default `follow_bootstrap_room` placement, fails a request whose `bootstrap_room % dp_size` is not the rank it runs on. Over gRPC, SGLang legs carry the rank in their `data_parallel_rank` field, and SMG mints the room to land on the prefill worker's rank as well.

When TokenSpeed workers register per rank (likewise the default), each TokenSpeed leg carries its selected rank in `data_parallel_rank` — the prefill leg its prefill worker's, the decode leg its decode worker's — and SMG still mints the room to land on the prefill worker's rank, which tells the decode engine where its KV comes from. A TokenSpeed engine with PD pin support honors the decode leg's pin, so the decode leg runs on its own selected rank; an engine without that support ignores the pins in disaggregation mode and dispatches both legs by `bootstrap_room % dp_size`.

Once a prefill or encode worker is registered, SMG probes the bootstrap port its partners will be handed — the registered port, or the default 8998 for a worker registered without one — with a single TCP connection and a 2-second timeout. The probe runs in the background and is not a registration gate: the worker is registered and serves whether or not the port answers. A port that does not accept the connection is reported once: a gateway warning names the worker, the port and its source (`registered` or `default`), and the error; the failure is counted in `smg_pd_rendezvous_failures_total{phase="probe"}` (see [Monitoring](#pd-metrics)).

A vLLM prefill worker registered without a port is probed only on the Mooncake connector; on any other connector, or none, its partners are handed no bootstrap port and there is nothing to probe. A port registered on a prefill worker whose KV connector writes to a shared store is reported unused instead of probed: its decode partners read the KV blocks back from the store, and no rendezvous happens on the port.

On the gRPC path, SMG also re-runs the same probe during a request: when the decode engine fails a request before its first token without giving a reason, SMG probes the bootstrap port the decode leg was handed — the pair's prefill port. A port that does not accept the connection at that moment is reported to the client as the reason the legs could not rendezvous, under the `pd_rendezvous_failed` error code or in the SSE error event of a response that was already streaming (see [Error Codes](#error-codes)). The failure is counted in `smg_pd_rendezvous_failures_total{leg="prefill",phase="request"}` — on the prefill leg, whose port it is.

### Sequential Dispatch (vLLM)

<div class="architecture-diagram" markdown>

![vLLM PD Sequential Dispatch Sequence](../../assets/images/pd-vllm.svg)

</div>

1. **Send prefill a one-token request.** The prefill leg carries the prompt with the output capped at one token, streaming off, and `n` set to 1. Over HTTP, SMG sets the endpoint's own cap field (`max_tokens`, `max_completion_tokens` when the chat request used it, or `max_output_tokens` on `/v1/responses`) and drops `min_tokens` and `stream_options`. It also tags the leg with the connector's `kv_transfer_params` (see below).
2. **Wait for prefill to finish.** The prefill engine computes the KV cache and holds it for the handoff.
3. **Relay the handoff.** SMG adds `kv_transfer_params` to the original request and sends it to decode.
4. **Decode** receives the KV cache from prefill and streams tokens back to the client.

#### Connector Modes

The prefill worker's KV connector decides how SMG tags the prefill leg and what the decode leg carries:

| Prefill connector | Prefill leg | Decode leg `kv_transfer_params` |
|-------------------|-------------|---------------------------------|
| `NixlConnector` | `{"do_remote_decode": true, "do_remote_prefill": false}` | The params the prefill response returns (for example `remote_engine_id`, `remote_request_id`, `remote_block_ids`, `remote_host`/`remote_port`, `tp_size`), forwarded verbatim |
| `MooncakeConnector` | The same tag plus a `transfer_id` that SMG mints | Synthesized by SMG, because Mooncake pushes the KV and returns nothing: `{"do_remote_decode": false, "do_remote_prefill": true}` plus `transfer_id`, `remote_engine_id` (the prefill's KV engine id), and `remote_bootstrap_addr` = `http://<bootstrap_host>:<bootstrap_port>` (port 8998 when the worker has none) |
| `MoRIIOConnector` (HTTP) | The same tag plus a minted `transfer_id`, the decode's `remote_dp_size`, the pinned `remote_dp_rank` for DP>1, and the decode's TP as `remote_tp_size` when the decode has a `tp_size` label. WRITE mode also names the decode's side channel: `remote_host`, `remote_handshake_port`, `remote_notify_port`. The leg also gets `ignore_eos: true` and loses `stop` and `stop_token_ids` | The params the prefill response returns, forwarded verbatim only after SMG checks that they carry the minted `transfer_id` and the prefill peer (`remote_engine_id`, `remote_block_ids`, `remote_host`, `remote_handshake_port`, `remote_notify_port`), each in a shape the decode engine parses. Under concurrent WRITE dispatch, minted up front by SMG instead: `{"do_remote_decode": false, "do_remote_prefill": true}` plus the minted `transfer_id`, the prefill's `remote_dp_size`, the pinned `remote_dp_rank` for DP>1, the prefill's side channel (`remote_host`, `remote_handshake_port`, `remote_notify_port`), and the prefill's `tp_size` label as `remote_tp_size` when set. See [MoRI-IO](#mori-io-http) |
| A store-profile connector: `MooncakeStoreConnector`, `SharedStorageConnector`, or the FlexKV and 3FS families | No tag — the legs meet in the store the deployment shares, and the decode engine reads the prefill's blocks back by prefix hash | Whatever `kv_transfer_params` the prefill response returns, if any, for a store that runs a handoff of its own |
| None or any other connector | No tag ("passthrough") | Whatever `kv_transfer_params` the prefill response returns, if any |

The handoff falls back to a local recompute in these cases:

- **NIXL prefill returns nothing.** SMG increments `smg_pd_kv_transfer_failures_total` and decode recomputes the prompt. The usual causes are an outdated servicer or a worker without `--kv-transfer-config`.
- **Mooncake without an engine id.** Minting needs the prefill's KV engine id. Without it, gRPC falls back to injecting the bootstrap host and port, and over HTTP decode recomputes the prompt.
- **`n>1`.** The handoff is single-consumer, so no KV is handed off and decode computes the prompt itself. Over HTTP, SMG skips the prefill leg entirely. Over gRPC, the prefill leg still runs, untagged, and a Mooncake decode leg still receives the legacy bootstrap host and port.

A MoRI-IO decode engine never recomputes the prompt, so MoRI-IO has no such fallback: SMG fails the request instead (see [MoRI-IO](#mori-io-http)). A stripped multimodal decode leg on the gRPC path cannot fall back either — its media KV exists only on the prefill worker (a decode pool running `--language-model-only`, or forwarded media references; see [Multimodal Requests](#multimodal-requests)) — so a prefill that returns no handoff for such a request fails it with a non-retryable 502 `pd_decode_missing_kv_transfer_params` rather than dispatching a decode leg that would answer image-blind.

#### Where the Connector Comes From

| Worker transport | Source |
|------------------|--------|
| gRPC | The vLLM servicer reports `kv_connector`, `kv_role`, and `kv_engine_id` from the engine's `--kv-transfer-config`. A `MultiConnector` is reported as the child that moves the KV between the legs: its single P2P child (`NixlConnector`, `MooncakeConnector`, or `MoRIIOConnector`), whatever store or offloading connectors ride along — or, with no P2P child, its single store child. A sole MoRI-IO child beside exactly one store child steps aside for that store child, because the gRPC pipeline refuses MoRI-IO. The projected child's engine id is reported, or the parent's when the child sets none. Any other `MultiConnector` — no projectable child, two of a kind, or a malformed wrapper — is reported as is and runs passthrough. |
| HTTP | The vLLM OpenAI server reports no connector, so set it when you register the worker: the `kv_connector` field of `POST /workers` (plus `kv_engine_id` and `bootstrap_port` for Mooncake), or the `smg.ai/kv-connector` and `smg.ai/kv-engine-id` pod annotations under [service discovery](../architecture/service-discovery.md#pd-disaggregation-discovery). A vLLM HTTP worker registered by URL alone runs passthrough, and decode recomputes every prompt. |

A restarted vLLM process without a pinned `engine_id` comes back with a new KV engine id. When a gRPC prefill worker recovers from the failed or not-ready state, SMG re-reads its engine id before routing to it again. Workers registered over HTTP keep the engine id they were registered with.

#### MoRI-IO (HTTP)

vLLM's `MoRIIOConnector` moves the KV cache over RDMA with MoRI-IO in one of two modes. In READ mode (`"read_mode": true` in `kv_connector_extra_config` on both engines), the decode engine pulls the KV after the prefill leg returns. In WRITE mode, the default, the prefill engine pushes the KV into blocks the decode engine allocates. SMG sends the legs sequentially by default in both modes; a WRITE pair can opt into concurrent dispatch with the decode worker's `moriio_write_dispatch` label (see below).

!!! warning "READ mode and vLLM's default CUDA graph mode"
    SMG's initial MoRI-IO validation ran vLLM `0.30.1rc1.dev396+gac68c3087` (ROCm nightly image) with MoRI `v1.2.3.post1` on two MI355X nodes, serving `Qwen/Qwen3-0.6B` at TP1 and TP8 and `deepseek-ai/DeepSeek-R1-0528` (FP8) at TP8 with bf16 and fp8 KV. In READ mode under that build's default `cudagraph_mode` (`FULL_AND_PIECEWISE`), the decode engine serving `Qwen/Qwen3-0.6B` returned text that did not match the prefill engine's own output, also through vllm-router, although all of the KV arrived. With `--compilation-config '{"cudagraph_mode":"PIECEWISE"}'` on both engines, READ returned the expected text at TP1 and TP8. Use that setting with this build. These graph-mode results do not establish correctness for other builds, models, or GPUs; SMG cannot detect this engine behavior.

!!! note "Different tensor-parallel sizes"
    WRITE with different prefill and decode TP sizes requires both engines to use a vLLM build containing commit `e7023e596d94443014bae65065aefd0c3c933fb9`, or its heterogeneous-TP changes backported in full. vLLM v0.32.0 does not contain these changes. On the older `ac68c3087` build, TP4 prefill → TP8 decode works in READ mode but hangs in WRITE mode. Keep the same TP on both engines, or use the validated READ configuration, until the WRITE implementation is present. Set `tp_size` on both worker registrations to their actual engine sizes.

One TP size must be a multiple of the other, both engines must use the same number of tokens per attention block, and each TP size must divide or be divisible by the model's KV head count. For hybrid models whose automatic block size changes with TP, set the same `--block-size` on both engines, at least the larger of their automatic sizes. On a single node, the xGMI backend still cannot serve WRITE with a larger decode TP than prefill TP; the required sessions to additional decode GPUs cannot be opened. A larger prefill TP works on xGMI. The RDMA backend does not have this xGMI restriction.

The validated heterogeneous-TP WRITE configurations use `deepseek-ai/DeepSeek-R1-0528` (FP8 weights and fp8 KV), TP4 → TP8 and TP8 → TP4, on two MI355X nodes over RDMA. Other GPUs, xGMI, and combined heterogeneous TP with DP>1 require separate validation.

A MoRI-IO decode engine never recomputes the prompt. Without a valid handoff it answers with text computed over KV that never arrived (READ) or waits for a push that never comes (WRITE). SMG therefore takes the MoRI-IO path whenever the decode worker is a `MoRIIOConnector` worker, and fails a request rather than sending a decode leg without its handoff.

HTTP vLLM workers report none of the MoRI-IO settings, so set them as worker labels when you register each leg, matching the engine's `kv_connector_extra_config`:

| Label | Default | Meaning |
|-------|---------|---------|
| `moriio_mode` | none (required) | `read` or `write`. Both legs of a pair must use the same mode |
| `moriio_host` | The worker URL's host | The address on which the peer engine reaches this worker's MoRI-IO side channel (used in WRITE mode). The prefill engine pushes to the decode worker's; under concurrent dispatch the decode engine also dials the prefill worker's |
| `moriio_handshake_port` | `6301` | The engine's `handshake_port` |
| `moriio_notify_port` | `61005` | The engine's `notify_port` |
| `moriio_write_dispatch` | `sequential` | `sequential` or `concurrent`: whether SMG sends the two WRITE legs one after the other or at once. Honored on the decode worker; a READ pair stays sequential. Any other value on either worker refuses the pair |
| `tp_size` | Unset: both legs have the same TP | The engine's tensor-parallel size. The decode's value is sent to prefill as `remote_tp_size`; under concurrent dispatch, the prefill's value is likewise sent to decode. For different TP sizes, label both workers and meet the vLLM build requirement above |
| `dp_size` | The worker's DP size, otherwise `1` | The engine's data-parallel size. Both engines must have the same value. Register each engine once; workers registered one per DP rank are refused |

For DP>1, SMG selects one rank per request, round-robin, and pins both legs to it with `X-data-parallel-rank`. It also includes that rank in the transfer params and rejects a handoff from another rank. This applies to READ, sequential WRITE and concurrent WRITE. For DP1, SMG sends no rank header and keeps `remote_dp_size: 1`.

If either engine combines DP>1 with TP>1, both engines additionally need the MoRI-IO port-offset correction from vLLM source revision `4e123050ee6ff2a8c86ccf678735380ad87eea6f`, or an equivalent backport. Listeners and peer notifications must consistently use the listening instance's TP size in `dp_rank * tp_size + tp_rank`. Without that correction, two ranks can bind the same port or notifications can reach the wrong rank. The separate DP8/TP1 and DP1 heterogeneous-TP results do not exercise this combined configuration.

For example, register two engines already configured with DP8 and TP1 as follows. These labels describe the running engines; they do not configure vLLM. For DP1, omit `dp_size` or set it to `"1"` on both registrations.

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{"url": "http://prefill-0:8000", "worker_type": "prefill", "runtime_type": "vllm",
       "kv_connector": "MoRIIOConnector",
       "labels": {"moriio_mode": "write", "dp_size": "8", "tp_size": "1"}}'
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -d '{"url": "http://decode-0:8000", "worker_type": "decode", "runtime_type": "vllm",
       "kv_connector": "MoRIIOConnector",
       "labels": {"moriio_mode": "write", "dp_size": "8", "tp_size": "1"}}'
```

The engines do not need `proxy_ip` and `proxy_ping_port`, which only register them with vllm-router.

DP8 with expert parallelism was validated separately on two MI355X nodes with `deepseek-ai/DeepSeek-R1-0528` (FP8), vLLM `ac68c3087` and MoRI `v1.2.3.post1`: READ and both WRITE dispatch modes completed with the legs pinned to the same rotating rank, full KV transfer over RoCE and no cross-request output. This DP result and the heterogeneous-TP result above cover separate configurations.

Before either leg is contacted, SMG refuses:

- **A misconfigured pair** with 503 `moriio_pair_misconfigured`: a leg that is not a `MoRIIOConnector` worker, legs in different modes, engines with different `dp_size` values, workers registered one per DP rank, a missing, unparsable, or invalid label (including a `moriio_write_dispatch` value other than `sequential` or `concurrent`), or, in WRITE mode, a decode side channel the prefill cannot reach: a loopback or unspecified decode host (`localhost`, `127.0.0.1`, `0.0.0.0`, `[::]`) while the prefill is not, or the prefill's own side channel. Under concurrent dispatch the decode engine dials the prefill's side channel as labeled, so the same refusal applies to a loopback or unspecified prefill host while the decode is not. The reason is in the gateway log. [Pairing](#prefilldecode-pairing) already keeps READ and WRITE workers apart, because their transports are `moriio-read` and `moriio-write`.
- **Requests that would share one handoff** with 400 `moriio_fanout_unsupported`: `n>1`, a batched `prompt` or `prompt_embeds` list, and `use_beam_search`.
- **Request ids carrying peer addresses** with 400 `moriio_request_id_reserved`: the connector reads its peer from markers in the request id (`___prefill_addr_`, `___decode_addr_`) before the explicit fields, and vLLM takes the request id from `X-Request-Id` or, without that header, from the body's `request_id`. SMG checks every `X-Request-Id` value it forwards and the body field.
- **Other routes** with 501 `moriio_route_unsupported`: only `/v1/chat/completions` and `/v1/completions` are supported.

The connector returns a handoff only when the prefill leg ends at its one-token cap. That token is discarded, so SMG sets `ignore_eos` and removes stop conditions on the prefill leg; the decode leg keeps the client's. A prefill response whose handoff is missing, carries a `transfer_id` other than the minted one, or has a field the decode engine cannot parse fails the request with 502 `moriio_handoff_invalid`: under sequential dispatch no decode leg is sent, and under concurrent dispatch SMG drops the decode leg already in flight. The decode engine's connector parses these fields in its scheduler step, where a value of the wrong shape raises instead of failing one request — a relayed malformed handoff could break the decode engine's scheduling, not just this request. SMG therefore refuses a handoff unless:

- `remote_engine_id` is a non-empty string.
- `remote_block_ids` is one list per KV cache group, containing non-negative JSON integer block ids and at least one block overall. Flat lists are refused.
- `remote_host` is a non-empty string without whitespace. It is **not** compared with the prefill worker's `moriio_host` label: a hostname or an address on another interface is accepted, and a sequential decode leg dials the address the prefill engine reports. A concurrent decode leg was already told the label.
- `remote_handshake_port` and `remote_notify_port` are non-zero ports, each written as a number or a string.
- `remote_dp_size`, `remote_dp_size_local`, `remote_dp_rank`, `tp_size`, and `remote_tp_size`, when present and not `null`, are non-negative JSON integers. Decimal strings, floats and booleans are refused. These handoff fields differ from worker labels, whose values are strings.
- For DP>1, `remote_dp_rank` must equal the rank SMG selected for both legs.

The gRPC pipeline does not speak MoRI-IO and refuses such pairs with 501 `moriio_grpc_pd_unsupported`.

!!! note "WRITE dispatch: sequential by default, concurrent opt-in"
    SMG sends the WRITE decode leg after the prefill leg returns, so the prefill engine pushes the KV only after its forward pass. Label the decode worker `moriio_write_dispatch: concurrent` to dispatch both WRITE legs at once, as vllm-router does: the prefill engine pushes the KV layer by layer into blocks the decode engine has already allocated, which lowers the time to first token. The trade-off is on failures. With the tested vLLM `0.30.1rc1.dev396+gac68c3087`, a decode request aborted after block allocation but before `write_done` kept its blocks for at least 15 minutes. This includes a queued or dead prefill that never pushes, and a completion arriving after the abort. SMG cancels the concurrent decode leg on client disconnect, prefill failure, or invalid handoff, once per retry. Keep concurrent WRITE opt-in unless your engine build has separately validated cancellation and block reclamation. Heterogeneous-TP WRITE support alone does not resolve these failure paths.

Under concurrent dispatch, SMG mints the decode leg's `kv_transfer_params` up front instead of relaying the prefill's handoff (see [Connector Modes](#connector-modes)): the decode engine dials the side channel named by the prefill worker's `moriio_host`, `moriio_handshake_port`, and `moriio_notify_port` labels, which must therefore match the prefill engine's configuration. SMG still validates the handoff the prefill returns, with one extra check: it must report the same handshake and notify ports the decode leg was told. The decode response — even one that has already arrived — is forwarded only after the handoff passes; otherwise the request fails with 502 `moriio_handoff_invalid` and SMG drops the decode leg, whose engine would wait for a push that never comes.

With both legs in flight, the first leg to fail ends the request, and SMG drops the other leg, which makes its engine abort it. A prefill error status passes through as `prefill_worker_failed_to_start`, a decode transport error answers 502 `decode_worker_failed_to_start`, and a decode engine that refuses the request takes no push, so its error status is returned under that same code without waiting for the prefill.

### Failures, Cancellation, and Streaming

- **Retries re-select both legs.** Each attempt picks a new pair under the router's [retry](../reliability/retries.md) settings. On both transports, a worker that answered the request with [its own `500`](../reliability/retries.md#when-a-worker-answers-500) is the one the retry excludes — its partner stays selectable. Over HTTP, when that worker is the last of its side that can still form a pair, the retry excludes its partner instead and keeps the worker. A lone pair's request gets the `500` back after one attempt; a side's other error statuses, a `503` included, are replayed as usual.
- **A failed leg fails fast (gRPC, parallel dispatch).** The first leg that fails to start answers the client right away. SMG drops the other leg as soon as its dispatch lands, which aborts its bootstrap room instead of leaving it to the engine's deadline. Over HTTP, a transport error on either leg cancels the other.
- **A silent prefill leg is given up on after a prompt-sized bound (gRPC).** A prefill leg that returns no stream and no first output does not hold its request — or the [decode admission room](#decode-admission-window-grpc) claimed for it — until the request timeout. Each gRPC prefill leg gets a silence bound at dispatch, sized like the wedge rule described in [Overload Protection](../reliability/overload-protection.md#when-an-engine-freezes): `--worker-wedge-secs` (default `3`; `0` disables the bound) or, when longer, twice the time the prompt's prefill should take behind what the worker is already prefilling, at the prefill rate observed on that worker (a default assumption until one is measured). While the worker is on a prompt longer than any it has answered (once it has answered one), the bound is the full 120-second grace instead; the bound never exceeds 120 seconds unless the configured threshold itself does. A leg past its bound keeps waiting while its worker looks backed up rather than frozen: while the worker keeps answering other legs (on parallel dispatch, a KV handoff shown by the decode leg's first output counts as the prefill worker answering, for at most one extra bound and never for a worker that has never answered); while a run of prompts that reached an idle or never-answered worker has not yet gone unanswered for the time the worker's backlog takes at its prefill rate (the backlog is read once and capped at 120 seconds, so prompts that keep arriving at a frozen worker do not extend the wait); or, when a prompt longer than any the worker has answered lands behind the leg, while the 120-second grace counted from the leg's dispatch has time left. In [EPD](#epd-encode-prefill-decode) mode, a prefill leg whose embeddings come from an encode worker has its bound stretched, while its worker has never answered, to what is left of that 120-second grace less the time the worker's prompts have already gone unanswered: its first prompt is also the encoder's first, and waits out the encode worker's first forward.
- **A silence verdict fails the attempt over to a fresh pair (gRPC).** Once a leg is judged silent, SMG logs one warning naming the worker and the window it was judged against, retires the leg off the request path — its engine-side room is aborted rather than left to the engine's deadline — and fails the attempt with a 504 under the judged side's code, `prefill_worker_silent` or `decode_worker_silent` (see [Error Codes](#error-codes)), that a [retry](../reliability/retries.md) may replay on a fresh pair. The retry excludes the silent leg's worker alone: its partner stays selectable, and the answer is terminal only when no other worker of the silent leg's kind is available. On parallel dispatch, a prefill leg silenced by a decode partner that stalled mid-stream puts the verdict — and the retry exclusion — on the decode worker instead.
- **The sequential decode leg of a streaming request owes its first token within the same kind of bound (gRPC).** It is counted from the decode dispatch — the prefill leg has answered by then — and sized from the worker whose prefill stands before that first token (the prefill worker when its KV is handed off, the decode worker when it recomputes the prompt), with the prefill time counted once. There is no reprieve: an admitted decode leg holds a room, so none of the worker's other legs stands between it and its first token. A decode leg given up on while the KV handoff may still be written into it is retired with its abort deferred, so the handoff is not torn down mid-write. A non-streaming decode leg's one response is its whole answer — there is no first token to owe — so it has no silence bound, and `--grpc-request-timeout-secs` bounds it when set. HTTP PD legs have no per-leg silence bound either; `--request-timeout-secs` bounds them.
- **A side's own failure stays on that side's worker.** A failure one leg causes by itself — its worker's own error status, a transport failure on the call to it, or its body cut after a successful head — is charged to that leg's worker's [circuit breaker](../reliability/circuit-breakers.md#state-transitions) alone; the healthy partner is not charged a failure for that attempt. On sequential dispatch a failed prefill leg never reaches the decode worker's breaker, because decode was never contacted; on parallel dispatch both legs are in flight, but the failing side's status is still recorded on its worker alone. Over HTTP, a request timeout is the request's end rather than either side's own failure: on sequential dispatch its `504` is recorded on the side the timeout cut, and one that cuts the parallel dispatch names no side, so its `504` is recorded on both workers. The exception to the double charge is a prefill whose body is already draining in the background (a streamed request without logprobs whose prefill returned a successful head; see the HTTP streams bullet below): its worker's outcome is whatever the drain records — nothing, when the request's end cancels it mid-drain — and the `504` lands on the decode worker alone. Under concurrent MoRI-IO WRITE dispatch (see [MoRI-IO](#mori-io-http)), the first leg to fail answers the client, and SMG drops the other leg, which records no outcome on its worker; a request timeout's `504` is recorded on the leg it cut, as on sequential dispatch.
- **Decode aborts wait for the handoff (gRPC).** When the client disconnects, a prefill leg still running is aborted at once. The decode leg's abort waits for the leg's first response or a terminal event, for at most 30 seconds, to avoid tearing a decode engine down mid-transfer.
- **A refused vLLM decode request still frees the prefill side's blocks (gRPC).** A decode request refused before its engine holds it — an invalid parameter, or a client that gives up while the worker is still admitting the request (a media fetch can take seconds) — would leave the prefill side's KV blocks pinned for the handoff. The vLLM gRPC worker therefore sends its engine the same release notice vLLM's own frontend would send, so those blocks are freed right away; once the engine holds the request, the engine's own abort covers it. Where a Mooncake connector runs in the decode engine (the top-level connector of `--kv-transfer-config`, or any child a `MultiConnector` lists, at any depth), the notice is withheld and the worker logs one warning line, `KV-transfer rejection notice withheld on the Mooncake connector`; the prefill side's blocks are released at the connector's own abort timeout instead.
- **HTTP streams start on the response heads (parallel dispatch).** For a streamed request that does not ask for logprobs, SMG starts streaming decode output as soon as both legs return a 2xx response head. It drains the prefill body in the background, because closing it early would abort the KV transfer, and records the prefill worker's outcome when the drain ends. Requests with logprobs wait for the prefill body.
- **Non-streaming HTTP responses keep a JSON content type.** Streamed HTTP PD responses are sent as `text/event-stream`. A non-streaming decode body without logprobs is relayed with the decode worker's response headers, so its `Content-Type` comes from the engine. When the request asks for logprobs, SMG builds the response body itself — the logprob-merged body, or the plain decode body when the prefill body is missing or the merge fails — and sets `Content-Type: application/json` on it, rather than the `application/octet-stream` default of a raw byte response.

### Parallel Sampling (`n>1`)

On the gRPC path, a text-only `n>1` request to SGLang or TokenSpeed fans out into `n` single-sample PD dispatches. Each sample gets its own bootstrap room and request id (`<id>-<i>`); on TokenSpeed, a pinned `seed` is also offset by the sample index. The dispatches fail fast together, and their responses merge back into one response with one choice per sample. Multimodal requests keep a single dispatch. The exception is [SGLang prepared-input EPD](#prepared-input-sglang): the media go to the encode workers instead of riding in the dispatch, so a multimodal `n>1` request fans out like a text-only one, each sample with its own encode job.

The HTTP PD router has no per-sample fan-out: a `/v1/completions` request with one prompt and `n>1` sends every sample to the same rendezvous, and on SGLang the extra samples stall. Serve `n>1` SGLang traffic through gRPC workers. vLLM needs no fan-out, because `n>1` skips the KV handoff (see above).

### Multimodal Requests

Over HTTP, both legs receive the request's media as sent. On the gRPC path:

- The decode leg is a copy of the request without pixel tensors, so pixels travel only to prefill. TokenSpeed decode keeps the per-item metadata it needs.
- vLLM decode keeps each image's identity and its M-RoPE grid tensors (`image_grid_thw`, `video_grid_thw`, and the video timing tensor), so it computes the same positions as prefill.
- With worker-side media processing, vLLM processes each image or video once, on the prefill leg. Prefill returns a media identity without pixels, and SMG passes it to decode. With `n>1` there is no handoff, so decode processes the media itself.
- vLLM decode workers started with `--language-model-only` receive only the prefill-expanded token ids, the KV handoff, and per-image content hashes. Requests such a pool cannot serve fail with a non-retryable 400: M-RoPE models (`pd_decode_language_model_only_mrope`), worker-side media references (`pd_decode_language_model_only_media_refs`), and multimodal `n>1` (`pd_decode_language_model_only_n_samples`).
- A decode leg stripped this way — a `--language-model-only` pool, or worker-side media references — cannot recompute the prompt's media KV, so a prefill that returns no KV handoff fails the request with a non-retryable 502 `pd_decode_missing_kv_transfer_params` instead of letting the decode engine answer image-blind.

See [Multimodal](../architecture/multimodal.md) for media processing modes and tensor transport.

---

## Supported APIs

| API | HTTP PD | gRPC PD |
|-----|---------|---------|
| Chat Completions (`/v1/chat/completions`), Completions (`/v1/completions`), `/generate` | :material-check: | :material-check: |
| Anthropic Messages (`/v1/messages`) | :material-check: | :material-check: |
| Responses (`/v1/responses`) | :material-check: proxied; stored-response features belong to the engine | :material-check: |
| Messages token counting (`/v1/messages/count_tokens`) | :material-check: one prefill worker, no decode leg | :material-check: answered by SMG, no leg involved |
| Rerank (`/v1/rerank`) | :material-check: | :material-close: |
| Embeddings, classification | :material-close: | :material-close: |

Token counting generates nothing. Over HTTP, SMG sends it to a single prefill worker and adds no bootstrap fields. Over gRPC, SMG answers it from the model's tokenizer and contacts no leg at all. See the [Messages API](../../reference/api/messages.md#count-tokens).

---

## Configuration

### Flags

| Flag | Default | Description |
|------|---------|-------------|
| `--pd-disaggregation` | off | Enable PD mode |
| `--prefill <url> [bootstrap_port]` | — | Prefill worker. Repeat per worker. The optional second value is the worker's bootstrap port (SGLang, TokenSpeed, vLLM Mooncake) or `none` |
| `--decode <url>` | — | Decode worker. Repeat per worker |
| `--prefill-policy` | `--policy` | Routing policy for the prefill leg |
| `--decode-policy` | `--policy` | Routing policy for the decode leg |
| `--pd-pairing-mode` | `lenient` | `off`, `lenient`, or `strict`: how strictly the legs must share a KV transfer protocol. See [Pairing](#prefilldecode-pairing) |
| `--pd-admission-wait-secs` | `30` | gRPC only: how long a dispatch waits for a free decode slot before it is shed |
| `--disable-pd-admission` | off | Turn the [decode admission window](#decode-admission-window-grpc) off: the gateway claims no rooms, and the decode engine admits PD requests itself |
| `--prefill-max-inflight-requests-per-worker` | `-1` (off) | Cap on this gateway's in-flight prefill requests per prefill worker. A positive value turns on the [prefill admission queue](#prefill-admission-queue); incompatible with `--priority-scheduler-enabled` |
| `--prefill-queue-size` | `100` with the gate on | Requests that may wait for prefill admission; `0` refuses at once instead of queueing. Requires the gate |
| `--prefill-queue-timeout-secs` | `60` with the gate on | Longest a request waits for prefill admission before it is refused. Requires the gate |
| `--prefill-dp-aware`, `--decode-dp-aware`, `--encode-dp-aware` | `true` | Register one worker per data-parallel rank of that leg's engines, for engines whose DP size the gateway learns at registration; `false` routes the engine as one grouped worker. vLLM Mooncake needs rank workers to mint engine ids for DP>1 prefill engines. The global `--dp-aware` flag is deprecated: it is accepted, warned about at startup, and ignored |
| `--model-path`, `--tokenizer-path` | — | gRPC only: a tokenizer SMG loads at startup, also used for workers that report no tokenizer or model path |

The startup worker lists may be empty: add legs at runtime with `POST /workers` and `"worker_type": "prefill"` or `"decode"` (see [Worker Management](../../reference/api/admin.md)). For every option, see the [configuration reference](../../reference/configuration.md#pd-disaggregation-configuration).

### Examples

=== "SGLang (HTTP)"

    ```bash
    smg launch \
      --pd-disaggregation \
      --prefill http://prefill-0:8000 8998 \
      --prefill http://prefill-1:8000 8998 \
      --decode http://decode-0:8000 \
      --decode http://decode-1:8000 \
      --prefill-policy cache_aware \
      --decode-policy power_of_two
    ```

=== "SGLang (gRPC)"

    ```bash
    # Workers launched with python -m smg_grpc_servicer.sglang
    smg launch \
      --pd-disaggregation \
      --prefill grpc://prefill-0:50051 8998 \
      --decode grpc://decode-0:50052 \
      --model-path meta-llama/Llama-3.1-8B-Instruct
    ```

=== "vLLM (gRPC)"

    ```bash
    # NIXL: no bootstrap port
    smg launch \
      --pd-disaggregation \
      --prefill grpc://prefill-0:50051 \
      --decode grpc://decode-0:50052 \
      --model-path meta-llama/Llama-3.1-8B-Instruct

    # Mooncake: pass each prefill worker's VLLM_MOONCAKE_BOOTSTRAP_PORT
    smg launch \
      --pd-disaggregation \
      --prefill grpc://prefill-0:50051 8998 \
      --prefill grpc://prefill-1:50051 8999 \
      --decode grpc://decode-0:50052 \
      --model-path meta-llama/Llama-3.1-8B-Instruct
    ```

=== "vLLM (HTTP)"

    ```bash
    # Start PD mode without startup workers...
    smg launch --pd-disaggregation --host 0.0.0.0 --port 30000

    # ...then register each leg with its KV connector
    curl -X POST http://localhost:30000/workers \
      -H "Content-Type: application/json" \
      -d '{"url": "http://prefill-0:8000", "worker_type": "prefill", "kv_connector": "NixlConnector"}'
    curl -X POST http://localhost:30000/workers \
      -H "Content-Type: application/json" \
      -d '{"url": "http://decode-0:8000", "worker_type": "decode", "kv_connector": "NixlConnector"}'
    ```

=== "TokenSpeed (gRPC)"

    ```bash
    smg launch \
      --pd-disaggregation \
      --prefill grpc://prefill-0:50051 8998 \
      --decode grpc://decode-0:50052 \
      --model-path meta-llama/Llama-3.1-8B-Instruct
    ```

Worker launch commands for each engine are in [Getting Started: PD Disaggregation](../../getting-started/pd-disaggregation.md).

### Per-Phase Policies

The prefill and decode legs each run their own policy instance, so a stateful policy such as `round_robin` keeps a separate rotation per leg. The prefill policy chooses among prefill workers that have an available compatible decode worker, then the decode policy chooses among that prefill's compatible decode workers. A leg without its own policy uses `--policy`. Both legs take the same tuning flags as `--policy`, such as `--cache-threshold` or the `--least-load-*` flags.

| Policy | Prefill | Decode | Notes |
|--------|---------|--------|-------|
| `cache_aware` | :material-check: | :material-check: | Prompt-prefix affinity; the prompt's KV cache is computed on prefill |
| `prefix_hash`, `consistent_hashing` | :material-check: | :material-check: | Hash-based affinity |
| `power_of_two`, `least_load` | :material-check: | :material-check: | Load-based. Startup counts no worker URLs — a URL can register one worker per DP rank — so `power_of_two` on a leg with one worker simply picks it |
| `round_robin`, `random` | :material-check: | :material-check: | Even or random spread |
| `manual` | :material-check: | :material-check: | Sticky keys are tracked per leg |
| `bucket` | :material-check: | :material-close: | Rejected as a decode policy at startup |

```bash
smg launch \
  --pd-disaggregation \
  --prefill http://prefill-0:8000 8998 \
  --prefill http://prefill-1:8000 8998 \
  --decode http://decode-0:8000 \
  --decode http://decode-1:8000 \
  --prefill-policy cache_aware \
  --decode-policy least_load
```

---

## Prefill/Decode Pairing

A prefill worker can hand its KV cache only to a decode worker that speaks the same KV transfer protocol. SMG gives each prefill and decode worker a pairing descriptor and pairs a prefill only with decode workers whose descriptor is compatible. Compatibility is worked out when workers join or leave, not on every request.

On gRPC, two workers whose detected runtimes differ never pair, in any pairing mode. One gateway still serves pairs on several runtimes: every available prefill worker with an available decode partner of its own detected runtime is a candidate and hands off to a decode worker of that runtime. In a fleet that mixes SGLang and TokenSpeed pairs, for example, requests reach the pairs of both runtimes.

On gRPC, a pair that includes a worker whose runtime was not detected is used only while no prefill can pair on its own detected runtime. This order applies when the [per-phase policies](#per-phase-policies) place the pair; when [every worker a request could use is overloaded](../reliability/overload-protection.md#when-every-worker-is-overloaded), the least-loaded fallback chooses among the compatible pairs by load alone.

### What Is Compared

| Component | Source |
|-----------|--------|
| Runtime | The detected engine: `sglang`, `vllm`, or `tokenspeed` |
| Transport | vLLM: the worker's KV connector, reduced to `nixl`, `mooncake`, or `moriio`; a store variant of those names (`MooncakeStoreConnector`, for example) becomes `<transport>-store`, so store and rendezvous workers never pair; any other connector name is compared as is, lower-cased. A `moriio` worker with a `moriio_mode` label becomes `moriio-read` or `moriio-write`. SGLang: the `disaggregation_transfer_backend` label. TokenSpeed: the same label, `mooncake` when absent |
| KV layout | The `kv_cache_dtype`, `page_size` (vLLM's `block_size`), `attention_backend`, and `model_dtype` labels, each compared on its own |
| Engine version | The `version` label. Compared only in `strict` mode, and only when both legs report one |

gRPC workers report these facts at registration. SGLang reports its transfer backend, `kv_cache_dtype`, `page_size`, `attention_backend`, and version. TokenSpeed reports the same except `page_size`. vLLM reports its connector, `kv_cache_dtype`, `block_size`, `attention_backend`, and `model_dtype`, but no version. HTTP workers report no transport or KV layout, only the runtime and engine version, so an HTTP vLLM worker's transport comes from its registered `kv_connector`.

`GET /workers` shows each prefill and decode worker's key in `pd_pairing`: the explicit protocol if one is set, otherwise `runtime/transport/layout` with `?` for an unknown part, for example `vllm/nixl/dtype=auto,page=16,attn=flash_attn,model=bfloat16`. The version is not part of the key. A managed [prepared-input](#prepared-input-sglang) worker's key carries a `+prepared=` suffix naming its contract; prepared-input contracts must match in every pairing mode, `off` included, so a managed worker never pairs with an unmanaged one.

### Pairing Modes

| `--pd-pairing-mode` | A prefill and a decode do not pair when |
|---------------------|------------------------------------------|
| `off` | Never. Every prefill may pair with every decode, although two legs whose detected runtimes differ still never pair on gRPC |
| `lenient` (default) | Both legs report a runtime, transport, or KV layout fact and the values differ. Unknown components and engine versions are ignored |
| `strict` | As `lenient`, and also when the runtime or transport is unknown on either leg, a KV layout fact is reported by only one leg, only one leg has an explicit protocol, or the legs report different engine versions |

`lenient` keeps a fleet that reports nothing pairing as before, and lets a rolling engine upgrade mix versions. Under `strict`, HTTP workers need an explicit protocol (or, for vLLM, a registered `kv_connector`), because they report no transport.

### Explicit Pairing Protocol

Set a pairing protocol to declare compatibility yourself. Two legs that both carry one pair only when the values are equal, and nothing except the runtime is compared. When only one leg carries one, `lenient` falls back to the derived facts and `strict` refuses the pair. SMG reads it from these sources, highest precedence first:

1. The worker spec's `pairing_protocol` field, for example in `POST /workers`.
2. A `pairing_protocol` worker label, for example in the `labels` of `POST /workers`.
3. The `SMG_PAIRING_PROTOCOL` environment variable of the engine process. The vLLM, SGLang, and TokenSpeed gRPC servicers report it in their server info, where it arrives as the same label; a label set in configuration wins over the reported value.

On Kubernetes, [service discovery](#kubernetes-service-discovery) reads the protocol from the `smg.ai/pairing-protocol` pod label (the key is configurable with `--pairing-protocol-label`); setting `SMG_PAIRING_PROTOCOL` in the engine container works as well.

When no prefill shares a protocol with any decode, requests fail with 503 `no_compatible_pd_pair`. The message names the components that differ and each leg's keys, and SMG logs the same at warn level. A prefill worker with no compatible decode is skipped as long as other prefill workers can pair.

---

## Admission and Errors

### Decode Admission Window (gRPC)

Before a gRPC PD or EPD dispatch goes out, SMG claims one room for each backend request on the decode worker, within that worker's running window — the most requests its engine runs at once (the engines' `--max-running-requests` and `--max-num-seqs` flags). When the window is full, the request waits up to `--pd-admission-wait-secs` (default `30`) and is then shed with 503 `worker_overload_protection_shed` and a `Retry-After` header. `0` sheds immediately. The wait is first come, first served: a room that frees goes to the request that has waited longest for one. Keep the wait well under the engine's bootstrap deadline (120 seconds on TokenSpeed). `--disable-pd-admission` turns the gate off for every decode worker: the gateway claims no rooms, and the decode engine admits PD requests itself.

A plan that needs more rooms than the widest window of any decode the request can pair with — an [`n>1` fan-out](#parallel-sampling-n1) or batch wider than every eligible decode's running window — can never be admitted, so it is refused with 400 `pd_request_wider_than_decode_window`, telling the client to split the request. A plan that only exceeds the selected decode's window is shed with the 503 instead.

SMG reads the window from the worker's labels when one names it: a `max_num_seqs` or `max_running_requests` label holding a count above zero. The gRPC servicers advertise the label themselves, and an operator can set one by hand, which pins the window to the operator's figure; a labelled window never moves. A TokenSpeed worker that serves one attention-DP rank advertises its rank's share of the engine's window — `max_num_seqs` divided by the attention-DP size, rounded down — so each rank is bounded by what it can run, not by the whole engine's figure.

A worker whose labels name no window takes it from its newest complete load report instead: one that lists every data-parallel rank, each rank stating its own window, which SMG sums. Each later report that states a different figure moves the window, narrower or wider, and the gate reads the current window on every claim — a request already waiting is held to the newest figure, and one that a narrowed window can no longer fit is shed at once rather than at the end of its wait. A report that states no window leaves the last one standing, and a worker that re-registers starts over with none. Until a label or a load report states a window, the worker is not gated — a burst wider than its scheduler runs at once queues at the engine — and SMG warns once when such a worker registers. Load reports come from [load monitoring](../reliability/overload-protection.md#load-monitoring), which covers every worker by default; under `--disable-load-monitoring`, a group nothing asks load data for is never polled, so an unlabelled worker there stays ungated.

The decode pick prefers a partner with a free room — a room in its window that no claim holds and no waiting request is in line for. When some of the pick's candidates have one and others are full, the full ones are skipped for that pick; a candidate whose window is not yet known always counts as having a room. When every candidate is full, the policy chooses as usual and the dispatch waits at its pick's gate.

The `smg_pd_admission_window` gauge publishes each decode worker's window as the gate reads it, following each move a load report makes; it reads `0` while no window is known and the gate is off for that worker. `smg_pd_admission_waits_total` counts dispatches admitted after a wait, and `smg_pd_admission_sheds_total` counts the sheds. See [Overload Protection](../reliability/overload-protection.md).

### Prefill Admission Queue

The decode window above enforces a limit the decode engine reports; the prefill side has a gateway-enforced counterpart, the prefill admission gate. A positive `--prefill-max-inflight-requests-per-worker` turns it on, in PD mode on both transports and in EPD mode, and caps how many prefill requests this gateway keeps in flight on each prefill worker; each gateway counts only its own dispatches. The default (`-1`) leaves prefill load unbounded.

Startup validation rejects a positive cap outside PD or EPD mode, rejects it in combination with [`--priority-scheduler-enabled`](../../reference/priority-scheduler.md), rejects either queue flag while the cap is off, and rejects a timeout of `0` while the queue is on.

A request that finds every eligible prefill worker at the limit waits in one FIFO queue per gateway process — the queue is not per worker, and a waiting request holds no worker. Only the queue head runs the prefill policy, over the workers with a free slot at that moment, so a queued request can be admitted to a different worker than its first look would have picked, and a newer request cannot slip past the queue even when a slot is free.

An admitted request holds its slot for its whole prefill phase; releasing it — or cancelling the request — wakes the queue head, as do worker registrations, removals, and health changes. On the gRPC path, the sub-requests of an [`n>1` fan-out](#parallel-sampling-n1) share one slot.

The gate refuses with its own 429s, each sent with a `Retry-After` header:

- **429 `pd_prefill_queue_full`** — the queue already holds `--prefill-queue-size` waiters (default `100`). With `--prefill-queue-size 0` nothing queues: a request that cannot be admitted at once gets this refusal.
- **429 `pd_prefill_queue_timeout`** — the request waited `--prefill-queue-timeout-secs` (default `60`) without getting a slot.

Both refusals are this gateway's own backpressure, so the [retry](../reliability/retries.md) layer never replays them: a replay would only line the request up behind the same limit again. A worker's own 429 or 503, arriving under any other error code, is retried as usual — the error code decides, not the status. A request with no healthy prefill worker to wait for is refused with the role's own error (for example 503 `no_available_workers`), not a queue code.

On the gRPC path the wait also counts against `--queue-timeout-secs` (default `60`), which bounds how long a request may be held inside the gateway ahead of worker selection, counted from its admission into the gateway. A wait that outlives that bound is refused with 503 `selection_queue_timeout` and a `Retry-After` header instead of the queue's own 429; see [Rate Limiting](../reliability/rate-limiting.md) for the gateway's admission queue. HTTP PD requests are bounded by the prefill queue's own timeout alone.

Monitor the gate with the `smg_pd_prefill_admission_*` series (see [Monitoring](#pd-metrics)); the flags are detailed in the [configuration reference](../../reference/configuration.md#prefill-admission).

### Context Length (gRPC)

On the gRPC path, SMG counts the prompt tokens itself and rejects a prompt longer than the model's context window with 400 `context_length_exceeded` before dispatch. In PD mode the prompt must fit the smaller window of the two legs, and the requested completion budget (`max_tokens` and its per-endpoint spellings) must additionally fit the decode leg's window, under the same error code. Workers that advertise no window are not checked, and the HTTP path leaves the check to the engine.

### Error Codes

| Status | Code | Meaning |
|--------|------|---------|
| 503 | `no_available_workers` | A leg has no available worker: all of its workers are unhealthy or circuit-open, or no worker is registered on it at all while the other leg has workers (the pair is incomplete). Sent with `Retry-After`. Same code as the regular HTTP and gRPC routers |
| 503 | `no_compatible_pd_pair` | No prefill shares a KV transfer protocol with any decode |
| 503 | `worker_overload_protection_shed` | The decode admission window stayed full, or [overload protection](../reliability/overload-protection.md) vetoed a leg. Sent with `Retry-After` |
| 429 | `pd_prefill_queue_full` | The [prefill admission queue](#prefill-admission-queue) is full, or the gate is on with the queue off (`--prefill-queue-size 0`). Sent with `Retry-After`; never retried by the gateway |
| 429 | `pd_prefill_queue_timeout` | A queued request waited `--prefill-queue-timeout-secs` for prefill admission without getting a slot. Sent with `Retry-After`; never retried by the gateway |
| 400 | `pd_request_wider_than_decode_window` | gRPC: the plan needs more concurrent backend requests than the widest running window of any decode the request can pair with (see [Decode Admission Window](#decode-admission-window-grpc)); split the request |
| 503 | `selection_queue_timeout` | gRPC: the request was still ahead of worker selection — a prefill admission wait included — `--queue-timeout-secs` after its admission into the gateway (see [Rate Limiting](../reliability/rate-limiting.md)). Sent with `Retry-After` |
| 400 | `context_length_exceeded` | gRPC: the prompt exceeds the smaller context window of the two legs, or the requested completion budget exceeds the decode leg's |
| 400 | `runtime_pd_not_supported` | gRPC: the selected runtime has no PD protocol |
| Worker status, or 502 | `prefill_worker_failed_to_start`, `decode_worker_failed_to_start` | That leg failed to start. Both transports share these codes. Over HTTP, a worker's error status passes through with its message, and a call that failed below HTTP — a transport error — answers 502. Over gRPC, the status follows the engine's gRPC status (see [Error Codes](../../reference/api/openai.md#error-codes)) |
| 504 | `prefill_worker_silent`, `decode_worker_silent` | gRPC: that side was judged [silent](#failures-cancellation-and-streaming) — no stream and no first output within its silence bound — and retired. A [retry](../reliability/retries.md) may replay the attempt on a fresh pair, excluding the judged worker alone; the answer is terminal only when no other worker of its kind is available |
| Engine status, or 502 | `prefill_stream_error`, `decode_stream_error` | That side's stream failed after it began, while the router could still answer with a whole response. Both transports share these codes. Over gRPC, the status follows the engine's gRPC status; over HTTP, a response body cut mid-read answers 502. A response that was already streaming ends with the usual [SSE error event](../../reference/api/openai.md#streaming-response) instead |
| 500 | `pd_rendezvous_failed` | gRPC: the decode engine failed the request before its first token without giving a reason, and the prefill leg's bootstrap port, probed at that moment, did not accept a connection — the legs could not rendezvous. The message gives the decode stream's failure, then why the probe failed; the port and host are in the gateway log. A response that was already streaming ends with the usual [SSE error event](../../reference/api/openai.md#streaming-response), whose message carries the same explanation; the event has no `code` |
| 503 | `moriio_pair_misconfigured` | vLLM MoRI-IO over HTTP: the selected pair is not configured for MoRI-IO. The reason is in the gateway log |
| 400 | `moriio_fanout_unsupported` | MoRI-IO: `n>1`, a batched prompt or prompt embeddings, or beam search |
| 400 | `moriio_request_id_reserved` | MoRI-IO: a request id carries the connector's peer-address markers |
| 501 | `moriio_route_unsupported` | MoRI-IO: the route is not `/v1/chat/completions` or `/v1/completions` |
| 502 | `moriio_handoff_invalid` | MoRI-IO: the prefill returned no usable handoff — missing, foreign, or with fields the decode engine cannot parse. Sequential dispatch sends no decode leg; concurrent dispatch drops the one already sent |
| 501 | `moriio_grpc_pd_unsupported` | gRPC: MoRI-IO PD is supported only by the HTTP PD router |
| 502 | `pd_decode_missing_kv_transfer_params` | gRPC: the prefill worker returned no KV handoff for a multimodal request whose stripped decode leg cannot recompute the prompt (see [Multimodal Requests](#multimodal-requests)). Never retried by the gateway |

The `no_available_workers` message names the missing leg of an incomplete pair (prefill, decode, or, in EPD mode, encode) on both transports, instead of calling the registered leg unhealthy; retry once that leg is back. When a leg's workers are all unhealthy or circuit-open, the message names the leg over HTTP but not over gRPC.

A model whose only workers are the legs of an incomplete pair is answered by the pair's own router — the gRPC PD or EPD router for gRPC legs, the HTTP PD router for HTTP legs — with that retryable 503. Only a model with no worker on any leg answers 404 `model_not_found`, as for any unknown model.

`/readiness` reports ready only when at least one prefill worker and one decode worker are healthy. EPD mode also requires a healthy encode worker, except on [SGLang EPD](#prepared-input-sglang) under the built-in policies: there a standing prefill/decode pair keeps the gateway ready through an encoder outage, and the body reports `degraded: true` with `degraded_mode: "text_only"` (see [Gateway Probe Endpoints](../reliability/health-checks.md#gateway-probe-endpoints)); an SGLang EPD gateway running a policy document or standing under a Grand Central controller requires the encode role like the other runtimes. The [readiness gates](../../reference/configuration.md#readiness-gates) (`--prefill-min-ready-workers`, `--prefill-expected-workers`, `--prefill-min-ready-percent` and their `--decode-*` counterparts) raise that bar per role to an absolute minimum, a percentage of an expected fleet size, or both.

---

## EPD (Encode-Prefill-Decode)

EPD adds a third worker role for multimodal models. Encode workers run the media encoding, and prefill and decode workers run the language model. EPD requires gRPC workers running SGLang, vLLM, or TokenSpeed — a TokenSpeed leg may also be a [direct ZMQ worker](../../getting-started/zmq-workers.md) — and SMG refuses to start an EPD router for HTTP workers. vLLM and TokenSpeed EPD follow from the workers' detected runtime; SGLang EPD is selected explicitly, with `--backend sglang` beside `--epd-disaggregation` (see [Prepared Input (SGLang)](#prepared-input-sglang)).

| Flag | Default | Description |
|------|---------|-------------|
| `--epd-disaggregation` | off | Enable EPD mode (instead of `--pd-disaggregation`) |
| `--backend sglang` | unset | With `--epd-disaggregation`, selects SGLang's managed prepared-input protocol and registers every leg as a gRPC worker. Required for SGLang EPD; vLLM and TokenSpeed need no backend flag |
| `--encode <url> [bootstrap_port]` | — | Encode worker. Repeat per worker. The port is a TokenSpeed encode worker's Mooncake bootstrap port, where prefill reads the embeddings (8998 when omitted); a vLLM or SGLang encode worker does not use one |
| `--prefill <url> [bootstrap_port]`, `--decode <url>` | — | Prefill and decode workers, as in PD mode |
| `--encode-policy` | `consistent_hashing` | `random`, `round_robin`, or `consistent_hashing`. The default keys each media item by its content hash (by its reference, when media references are forwarded), so a repeated image goes to the same encode worker; under [prepared input (SGLang)](#prepared-input-sglang) that pick is load-bounded |
| `--encode-selector` | — | Kubernetes label selector for encode pods. EPD discovery needs all three role selectors |

```bash
smg launch \
  --epd-disaggregation \
  --encode grpc://encode-0:50060 8995 \
  --prefill grpc://prefill-0:50061 8998 \
  --decode grpc://decode-0:50062 \
  --model-path "$MODEL"
```

- Text-only requests skip the encode leg.
- EPD mode does not serve `/v1/responses` (501).
- EPD keeps all three legs on one runtime and pairs prefill with decode under [`--pd-pairing-mode`](#pairing-modes), as in PD.

How the encoded media reach the prefill worker depends on the runtime.

### Embeddings over Mooncake (TokenSpeed)

SMG fetches and preprocesses the media itself and assigns each item to an encode worker by `--encode-policy`, each with its own rendezvous, so the items of one request can be encoded on different workers. The encode worker runs the vision tower and ships the resulting embeddings to the prefill worker over Mooncake, and prefill and decode then proceed as in PD. TokenSpeed encode workers never take raw media references, so with `--mm-processing worker` an EPD request that carries media fails with 400 `multimodal_not_supported`.

Encode calls are dispatched alongside the prefill/decode pair:

- An encode call in flight counts in its encode worker's load, just as prefill and decode calls count in their workers' loads; the per-worker `smg_worker_requests_active` gauge (see [Monitoring](#monitoring)) shows it.
- Encode calls end with their request: when the request is over — answered, failed, or the client disconnected — a call the encode worker still holds is cancelled rather than left running, and the load it counted is released with it.

A failed encode dispatch fails the attempt at once: when an encode worker does not take its call — the connection failed, or the worker refused the request — the embeddings will never reach the prefill worker's rendezvous, so SMG gives up on the prefill side instead of waiting out its [silence bound](#failures-cancellation-and-streaming), retires the decode side with it, and answers 502 `encode_dispatch_failed`. The answer is final for the [retry layer](../reliability/retries.md) — the gateway never replays the request on another pair, though the client can send it again — and the failure is charged to neither the prefill worker's nor the decode worker's [circuit breaker](../reliability/circuit-breakers.md). The client reads one fixed message; the failure's own words stay in the gateway log.

### Encoder-Cache Handoff (vLLM)

vLLM encode workers process the media themselves and hand the encoder cache to the prefill worker through the engines' encoder-cache (EC) connector. The encode worker answers first, with the expanded prompt's identity (token ids, content hashes, placeholder ranges, grid tensors) and the transfer handles; the prefill worker consumes a pixel-less prompt that names them, and SMG then relays prefill's KV handoff to decode as in [vLLM PD](#sequential-dispatch-vllm).

The legs qualify by what their engines advertise through gRPC server info, visible as worker labels in `GET /workers`:

- The encode worker runs the EC connector as producer: `supports_ec_transfer`, an `ec_role` of `ec_producer` (or `ec_both`), and a named `ec_connector`. To take forwarded media references it also advertises a media processor (`mm_processor`; see [Where Media Is Processed](../architecture/multimodal.md#where-media-is-processed)).
- The prefill worker runs the **same** `ec_connector` as consumer: `supports_ec_transfer` and an `ec_role` of `ec_consumer` (or `ec_both`).
- On the push connector (`ECMooncakeConnector`), the consumer advertises one ZMQ destination per data-parallel rank in `ec_zmq_addrs`; SMG hands the encoder the selected replica's address, mints one transfer id per media item, and releases reservations the prefill side never takes. A pull connector (`ECCPUConnector`, for example) returns its handles from the encode worker instead.

Where the media is processed follows `--mm-processing`: under `auto`, references are forwarded to the encode workers when every encode worker of the model advertises the transfer (`supports_ec_transfer`) and a media processor — the prefill and decode workers consume the expanded identity and need no processor; under `router`, SMG preprocesses the media and the encode worker takes the pixels.

An image-only request that forwards references can fan its images out across encode workers when the model expands each image behind a single anchor token: `--encode-policy` assigns each image its encode worker, the images that share one are encoded together, and the groups' expanded prompts and transfer handles merge back in prompt order before prefill runs. Mixed-modality requests, router-preprocessed media, and models whose prompt updates extend beyond the image anchors keep the whole prompt on one encode worker.

A vLLM EPD attempt that has encoded is never replayed on another pair: a push handoff reserves buffers on — and is bound to — the prefill replica it was encoded for, so a failed dispatch is answered to the client instead of retried, and a retry that would have to re-encode is answered with 502 `ec_retry_unsupported`.

| Status | Code | Meaning |
|--------|------|---------|
| 400 | `ec_multiple_samples` | A multimodal vLLM EPD request must use `n=1` |
| 503 | `ec_consumer_unsupported` | The selected prefill worker does not support EC transfer |
| 503 | `ec_incompatible_pair` | No compatible EC producer/consumer pair; check the encode and prefill workers' connector and role configuration. Never retried |
| 502 | `ec_retry_unsupported` | A replica-bound EC handoff cannot be replayed from the pre-encode request. Never retried |

### Prepared Input (SGLang)

SGLang EPD runs a managed prepared-input protocol that must be selected explicitly: start SMG with `--backend sglang` beside `--epd-disaggregation`. The two flags together pin the gateway to gRPC, so every leg registers as a gRPC worker whether its URL is written `grpc://` or plain `http://`. An `https://` URL on any leg, an `ipc://` or `tcp://` (ZMQ) encode worker, and IGW mode (`--enable-igw`) are refused at startup, each with the same error: `SGLang prepared-input EPD requires plain gRPC/HTTP E/P/D routing (no https://, ipc:// or tcp:// encoder, or IGW)`. Because IGW is refused, [service discovery](#kubernetes-service-discovery) — which normally turns IGW on — leaves it off in this mode.

SMG hands each media item to its encode worker, which processes the media itself and passes the prepared input on to the prefill worker; prefill and decode then rendezvous as in [SGLang PD](#parallel-dispatch-sglang-tokenspeed). Text-only requests use the ordinary PD dispatch, as in the other runtimes' EPD.

When a request with media carries something the prepared-input handoff cannot take, it is refused before any encode, prefill, or decode worker is asked. Each refusal is a 400; all but the hint refusal use error code `sglang_epd_capability` with the message shown:

- Audio parts: `backend sglang does not support audio inputs`.
- `session_params` or `return_hidden_states`, or more than 1024 media items: `prepared-input requires at most 1024 media items without session params or hidden states`.
- A Chat Completions request that names a LoRA adapter (`lora_path`): `prepared-input does not support a LoRA adapter`.
- Per-item `fps` or `max_long_side_pixel` hints (see [Frame Sampling](../architecture/multimodal.md#frame-sampling)): the prepared-input handoff carries no per-item hints, so a hinted request is refused with `multimodal_hint_unsupported_in_worker_mode` rather than served with the hints dropped.
- Media references totaling more than 255 MiB: `managed media references exceed the 255 MiB control payload limit`. A remote URL counts at its URL text length, not the media behind it; inline media counts at its base64-encoded `data:` URL size.

`--encode-policy` picks the encode workers. With the default `consistent_hashing`, the pick is load-bounded: a repeated image still lands on its usual encode worker, but an item whose encoder is hot — above its share of the pool's in-flight load, or at its advertised `max_running_requests` — spills to the next encoder on the ring instead of queueing.

A request with several media items fans out: when at least two of its compatible encoders are lightly loaded (fewer than two in-flight requests each), the items are split into contiguous chunks over distinct encoders, the first chunk keyed by the first item so a multi-turn conversation keeps its encoder affinity. With one or no encoder lightly loaded, all of the request's items go to a single encoder, so a saturated fleet is not slowed by extra transfer overhead.

Each managed encode worker bounds its host memory with its own CPU memory budget, separate from the GPU memory the native engine manages itself. The budget is half the memory available to the worker (its container memory limit, or the host's RAM), or 48 GiB when neither can be read. Reserves for queued controls and the worker's caches come off the top; the rest is a shared work budget charged with the host bytes of in-flight requests: fetched and decoded media, the prepared pixel input and the copies that hand it to the native encoder, and embeddings staged on the host for transfer. An encode worker whose reserves alone use up the budget refuses to start: `managed E context limit cannot admit queued controls and native work`, or `managed E CPU budget cannot fit its host caches and work`.

A request whose work cannot fit in what remains of the work budget is refused by its encode worker with `encoder CPU memory budget exhausted (requested ..., available ... bytes)`. Because the refusal reflects the worker's capacity rather than a fault of the request or its media, the gateway answers it with the fixed 502 `encode_dispatch_failed` from the [Encode Failures](#encode-failures) table, and the budget message stays in the gateway log. The bytes return as requests finish — a cancelled encode keeps its charge until the native engine confirms it released the request's buffers — so the refusal is the worker's admission bound at that moment, not a per-request size limit.

Launch commands are in Getting Started: [TokenSpeed PD and EPD](../../getting-started/pd-disaggregation.md#tokenspeed-pd-and-epd-grpc), [vLLM EPD](../../getting-started/pd-disaggregation.md#vllm-epd-grpc), and [SGLang EPD](../../getting-started/pd-disaggregation.md#sglang-epd-grpc).

#### Encode Failures

A request the prepared-input handoff takes can still fail on its encode worker. A failed encode fails the attempt at once: the prepared input the prefill worker waits for is not coming, so SMG gives up on the prefill side instead of waiting out its [silence bound](#failures-cancellation-and-streaming), and the decode side is retired with it. The gateway never replays a failed encode on another pair — every answer below is final for the [retry layer](../reliability/retries.md) — and the failure is charged to neither the prefill worker's nor the decode worker's [circuit breaker](../reliability/circuit-breakers.md).

The answer depends on what failed. A failure of the request or its media is answered under the failure's own HTTP status and one of the first four codes below; every other failure is answered with the fixed 502 in the last row:

| Status | Code | Meaning |
|--------|------|---------|
| 400 | `invalid_multimodal_request` | The encode worker refused the media as sent: a corrupt or undecodable payload, or a shape its preprocessing refuses (an extreme aspect ratio, for example). The message is the worker's own |
| 400 | `media_too_large` | The media is over one of the encode worker's size caps. The message is the worker's own |
| 400 or 502 | `media_fetch_failed` | The encode worker could not fetch the request's media reference. The [media fetch split](../architecture/multimodal.md#errors) applies: a 400 is the reference's own mistake to fix; a 502 is the host's trouble for now, so a client retry may succeed. The message is the gateway's sentence for whose fault it is; the worker's words stay in the gateway log |
| 400 | `invalid_request` | The encode worker refused the request itself without naming a media code — an item count above the encoder's own bound, for example. The message is the worker's own |
| 502 | `encode_dispatch_failed` | Every other encode failure: a failure inside the encode worker, its unavailability, a timeout, a connection that failed, or a refusal on the worker's capacity (an exhausted [CPU memory budget](#prepared-input-sglang), for example). One fixed message saying the client can retry the request; the failure's own words stay in the gateway log |

A failing encode can bring the prefill and decode sides down before its own error reaches the gateway: the prepared input never arrives at the prefill worker, and a failing prefill takes the decode side down in turn. When the cascade's failure arrives first, SMG waits briefly for the encode worker's own error before answering, so the client normally reads the encode failure's answer above rather than the cascade's internal failure.

---

## Kubernetes Service Discovery

```bash
smg launch \
  --service-discovery \
  --pd-disaggregation \
  --prefill-selector app=sglang role=prefill \
  --decode-selector app=sglang role=decode \
  --service-discovery-namespace inference \
  --service-discovery-port 8000 \
  --prefill-policy cache_aware \
  --decode-policy least_load
```

SMG assigns each pod the role of the selector it matches. Prefill (and encode) pods advertise their bootstrap port with the `sglang.ai/bootstrap-port` annotation. vLLM pods declare their KV connector and engine id with the `smg.ai/kv-connector` and `smg.ai/kv-engine-id` annotations. Service discovery turns on IGW mode automatically — except in [SGLang EPD](#prepared-input-sglang), which refuses IGW and runs discovery without it; PD and EPD mode and the per-role policies are kept either way. See [PD Disaggregation Discovery](../architecture/service-discovery.md#pd-disaggregation-discovery) for the annotation formats and a pod example.

---

## Sizing Guidelines

### Prefill Workers

Prefill is **compute-bound**. Its cost grows with prompt length, and every request's time to first token includes the prefill and the KV transfer. Add prefill capacity when time to first token (`smg_pd_ttft_seconds`) climbs while the decode workers have headroom, or when requests wait in or are refused by the [prefill admission queue](#prefill-admission-queue) (`smg_pd_prefill_admission_queued`, `smg_pd_prefill_admission_rejections_total`).

### Decode Workers

Decode is **memory-bandwidth-bound**. Its throughput depends on how many sequences fit in the decode batch, which the KV cache capacity limits. Add decode capacity when dispatches wait for or are shed at the decode admission window (`smg_pd_admission_waits_total`, `smg_pd_admission_sheds_total`), or when time per output token grows.

### Prefill:Decode Ratio

Long prompts with short outputs need relatively more prefill capacity. Short prompts with long outputs need relatively more decode capacity. Start from your workload's prompt and output lengths, then scale each pool independently based on the signals above.

---

## Monitoring

### PD Metrics

| Metric | Type | Labels | Recorded |
|--------|------|--------|----------|
| `smg_pd_ttft_seconds` | Histogram | `backend_type`, `model`, `runtime` | Prefill dispatch to the first decode output. HTTP PD, and gRPC streaming on SGLang, vLLM, and TokenSpeed pairs |
| `smg_pd_prefill_duration_seconds` | Histogram | `backend_type`, `model`, `runtime` | Prefill-leg duration. HTTP PD and gRPC vLLM |
| `smg_pd_kv_transfer_duration_seconds` | Histogram | `backend_type`, `model`, `runtime` | Prefill completion to decode dispatch. gRPC vLLM |
| `smg_pd_decode_ttft_seconds` | Histogram | `backend_type`, `model`, `runtime` | Decode dispatch to the first decode token, the engines' KV transfer included. gRPC streaming, recorded together with `smg_pd_ttft_seconds` |
| `smg_pd_kv_connector_mode_total` | Counter | `mode` (`nixl`, `mooncake`, `moriio`, `store`, `passthrough`) | vLLM dispatches, sequential and MoRI-IO concurrent |
| `smg_pd_kv_transfer_failures_total` | Counter | — | A NIXL prefill returned no `kv_transfer_params`, so decode recomputed the prompt; or a MoRI-IO pair or handoff check failed, so the request failed |
| `smg_pd_bootstrap_failures_total` | Counter | — | HTTP bootstrap injection failed |
| `smg_pd_rendezvous_failures_total` | Counter | `leg` (the worker type of the leg whose rendezvous failed), `phase` | A rendezvous failed: a bootstrap port did not accept the registration probe (`probe`); or, on the gRPC path, the same probe — re-run when a decode engine failed a request before its first token without a reason — found the prefill leg's port dead (`request`, counted on the prefill leg), or an engine reported that the legs never met (`bootstrap`) or that the KV handoff after they met failed (`transfer`) |
| `smg_pd_admission_waits_total` | Counter | — | gRPC dispatches admitted after waiting for a decode slot |
| `smg_pd_admission_sheds_total` | Counter | — | gRPC dispatches shed at the decode admission window |
| `smg_pd_admission_window` | Gauge | `worker` | Each decode worker's running window as the admission gate reads it, set when the worker registers and moved with each load report that changes it; `0` while no label or load report has stated a window and the gate is off for that worker |
| `smg_pd_prefill_admission_inflight` | Gauge | `worker` | Prefill requests this gateway has admitted to the worker under the [prefill admission queue](#prefill-admission-queue) and that still hold their slot |
| `smg_pd_prefill_admission_queued` | Gauge | — | Requests waiting in the prefill admission queue |
| `smg_pd_prefill_admission_wait_seconds` | Summary | — | Time a request waited in the prefill admission queue, recorded when it leaves the queue |
| `smg_pd_prefill_admission_rejections_total` | Counter | `reason` | Prefill admission refusals: `queue_full` (429 `pd_prefill_queue_full`), `queue_timeout` (429 `pd_prefill_queue_timeout`), or `unavailable` (no prefill worker could take the request) |

Related series:

- `smg_worker_selection_total` counts picks per leg (`worker_type` is `prefill`, `decode`, or `encode`), with `connection_mode`, `model`, and `policy` labels.
- `smg_worker_requests_active` shows in-flight requests per worker (`worker` label).
- `smg_router_ttft_seconds` with `backend_type="pd"` (gRPC) anchors at the same prefill dispatch as `smg_pd_ttft_seconds`, so the two report the same time to first token; `smg_pd_ttft_seconds` adds the `runtime` label, and the table above breaks the span into phases. `smg_router_generation_duration_seconds` starts its clock at the same dispatch.
- `smg_engine_pd_kv_transfer_latency_ms`, `smg_engine_pd_kv_transfer_speed_gb_s`, `smg_engine_pd_prefill_queue_reqs`, and `smg_engine_pd_decode_queue_reqs` (labels `worker`, `role`, `dp_rank`) are published when an engine's load report includes disaggregation statistics, as the SGLang gRPC servicer's does.

See the [Metrics Reference](../../reference/metrics.md) for every metric.

### PromQL Queries

<div class="grid" markdown>

<div class="card" markdown>

#### Time to First Token

```promql
# p95 PD time to first token by model
histogram_quantile(0.95,
  sum by (le, model) (rate(smg_pd_ttft_seconds_bucket[5m])))
```

</div>

<div class="card" markdown>

#### vLLM Dispatches Without a KV Connector

```promql
# Share of vLLM PD dispatches running passthrough
sum(rate(smg_pd_kv_connector_mode_total{mode="passthrough"}[5m]))
  / sum(rate(smg_pd_kv_connector_mode_total[5m]))
```

</div>

<div class="card" markdown>

#### Decode Admission Sheds

```promql
# gRPC PD dispatches shed at the decode window
rate(smg_pd_admission_sheds_total[5m])
```

</div>

<div class="card" markdown>

#### Active Requests by Worker

```promql
# In-flight requests per worker
smg_worker_requests_active
```

</div>

</div>

---

## Troubleshooting

| Symptom | Cause | Solution |
|---------|-------|----------|
| 503 `no_available_workers` | A leg has no healthy worker with a closed circuit (over HTTP, the message names it) | Check `/workers`; restore or add workers on that leg |
| 503 `no_available_workers` naming a missing leg | No worker is registered on that leg while the other leg has workers: the pair is incomplete (a leg restarting or not yet discovered) | Register or bring back the missing leg; clients can retry after `Retry-After` |
| 503 `no_compatible_pd_pair` | No prefill shares a KV transfer protocol with any decode | Compare the `pd_pairing` keys in `/workers`; align the engines or set a shared [pairing protocol](#explicit-pairing-protocol) |
| 503 `worker_overload_protection_shed` | The decode admission window stayed full, or a leg is overloaded | Add decode workers or raise the engine's running window |
| 400 `context_length_exceeded` (gRPC) | The prompt exceeds the smaller context window of the two legs, or the completion budget the decode leg's | Shorten the prompt, reduce `max_tokens`, or give both legs the same context length |
| vLLM PD answers correctly but decode recomputes prompts | The prefill worker has no KV connector (`mode="passthrough"`), or a NIXL prefill returned no params (`smg_pd_kv_transfer_failures_total`) | Register HTTP workers with `kv_connector`; check `--kv-transfer-config`; upgrade the servicer |
| SGLang `n>1` completions stall over HTTP | The HTTP PD router has no per-sample fan-out | Serve `n>1` traffic through gRPC workers |
| High TTFT with idle decode workers | The prefill pool is saturated | Add prefill workers |
| Slow KV transfer and high TTFT on a cross-host NIXL pair without RDMA | NIXL moves the KV over UCX's TCP transport, and workers outside the SMG engine images fragment it at UCX's 8 KiB default segment | Raise the UCX TCP segment size to 1 MiB; see [Cross-Host KV Transfer over TCP](#cross-host-kv-transfer-over-tcp-ucx-segment-size) |

### Cross-Host KV Transfer over TCP (UCX Segment Size)

A NIXL prefill/decode pair on different hosts without an RDMA device moves the KV cache over UCX's TCP transport, and the data travels in fragments of the transport's send segment, each staged through host memory on both ends. At UCX's 8 KiB default the fragment count, not the link, sets the rate. The SMG engine images (see [Getting Started](../../getting-started/index.md#install)) therefore ship `/etc/ucx/ucx.conf` with:

```
UCX_TCP_TX_SEG_SIZE=1m
UCX_TCP_RX_SEG_SIZE=1m
```

The receive segment (64 KiB by UCX's default) must be at least the send segment; UCX refuses the combination otherwise.

On the one measured pair (a hybrid-attention checkpoint whose linear-attention state moves whole, TP 2, about 100 MB moved per rank per request), 1 MiB segments raised the pull from about 2.2 Gbit/s to about 11 Gbit/s per rank stream, the rate of a plain socket between the same pods. At 4 req/s offered, the same change took the pair from a 2.7 req/s ceiling with a median first token of 33 s to 3.93 req/s with 0.35 s. Treat those figures as one measurement, not a guarantee.

Segments of 256 KiB already give most of the gain, and segments above 1 MiB buy nothing on a single socket. The cost is host memory, not GPU memory: UCX stages TCP transfers through per-process buffer pools of the segment size.

**Scope.** The two keys configure only UCX's TCP transport: a pair over RDMA, or on one host over CUDA IPC, is unaffected. The pip NIXL wheels compile `/etc/ucx` in as their configuration directory, so the UCX that NIXL bundles — the one behind vLLM's `NixlConnector` and SGLang's NIXL transfer backend — reads the file in every process that creates a UCX context, the engine's tensor-parallel workers included. Mooncake and MoRI-IO do not use UCX. TensorRT-LLM's release images build their own UCX under `/usr/local/ucx`, and that UCX never opens the file; TensorRT-LLM cannot serve as a PD leg in any case (see [Supported Engines](#supported-engines)). Workers launched outside the SMG engine images do not have the file and run UCX's defaults.

**Overriding and verifying.** The image sets the segment size in a file rather than an environment variable because UCX reads its settings in each worker process, and worker processes do not always inherit the container's environment. UCX layers its configuration, each source overriding the one before: the image's `/etc/ucx/ucx.conf` (lowest), a `ucx.conf` in a directory named by `UCX_CONFIG_DIR`, a `ucx.conf` in the process's working directory, and `UCX_*` variables in the worker processes' environment (highest). To check what is in force, set `UCX_PROTO_INFO=y` in any of those layers: UCX prints its protocol selection once per peer at the first transfer.

### Debug Logging

```bash
RUST_LOG=smg=info,smg::routers=debug smg launch --pd-disaggregation ...
```

At debug level SMG logs each selected pair and, on the gRPC vLLM path, whether it relayed the prefill's `kv_transfer_params`.

### Verify Configuration

```bash
# Role, health, and pairing key of every worker
curl -s http://localhost:30000/workers | jq '.workers[] | {url, worker_type, is_healthy, pd_pairing}'

# Ready only when both legs have a healthy worker
curl -i http://localhost:30000/readiness
```

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-kubernetes: Service Discovery

Automatic worker discovery in Kubernetes.

[Service Discovery →](../architecture/service-discovery.md)

</div>

<div class="card" markdown>

### :material-cached: Cache-Aware Routing

Optimize prefill with cache-aware routing.

[Cache-Aware Routing →](cache-aware.md)

</div>

<div class="card" markdown>

### :material-scale-balance: Load Balancing

All available routing policies.

[Load Balancing →](load-balancing.md)

</div>

<div class="card" markdown>

### :material-shield-check: Overload Protection

Admission windows and overload sheds.

[Overload Protection →](../reliability/overload-protection.md)

</div>

</div>

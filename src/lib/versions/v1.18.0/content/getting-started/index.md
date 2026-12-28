---
title: Getting Started
---

# Getting Started

Shepherd Model Gateway (SMG) routes and manages LLM traffic across workers. This page gives you a fast path to a working gateway, then points you to feature-specific setup guides.

## Install

=== "pip (recommended)"

    ```bash
    pip install smg
    ```

    The wheels on [PyPI](https://pypi.org/project/smg/) target the stable ABI (`abi3`), so each one works on CPython 3.9 and newer:

    | Platform | Wheels |
    |----------|--------|
    | Linux x86_64 | manylinux2014 (glibc 2.17+), musllinux 1.1 |
    | Linux aarch64 | manylinux 2.28 (glibc 2.28+), musllinux 1.1 |
    | macOS | Intel (10.12+), Apple Silicon (11.0+) |
    | Windows | x86_64 |

    The package installs the `smg` command:

    - `smg launch` starts the gateway alone, for workers you run yourself
    - `smg serve` starts engine workers and then the gateway; the engine (vLLM, SGLang, TensorRT-LLM, or TokenSpeed) must be installed in the same environment

    `smg launch` parses its flags in Python (`smg.launch_router`, which is also the gateway Docker image's entrypoint) and runs the Rust gateway in-process. This launcher takes almost the same flags as the Rust binary; [Python Launcher Differences](../reference/configuration.md#python-launcher-differences) lists the flags and defaults that differ between the two.

    Nightly Linux x86_64 wheels are attached to dated prereleases in [smg-project/artifacts](https://github.com/smg-project/artifacts/releases). Install one with `pip install <wheel URL>`.

=== "Cargo (crates.io)"

    ```bash
    cargo install --locked smg
    ```

    This compiles the gateway from [crates.io](https://crates.io/crates/smg) and installs the `smg` binary (and its `amg` alias) into `~/.cargo/bin`. `--locked` builds with the `Cargo.lock` published with the release. The binary takes the full Rust flag set through `smg launch` (or plain `smg`); `smg serve` is only in the Python package.

    The build needs `protoc`, a C/C++ toolchain, and OpenSSL headers:

    ```bash
    # Debian/Ubuntu
    sudo apt-get install -y build-essential pkg-config libssl-dev protobuf-compiler

    # macOS (Homebrew)
    brew install protobuf openssl@3
    ```

    To compile OpenSSL from source instead of linking the system library, add `--features vendored-openssl` (needs `perl` and `make`).

=== "Docker"

    **Gateway only** (no inference engine), for `linux/amd64` and `linux/arm64`:

    ```bash
    docker pull lightseekorg/smg:latest

    # Same image on GitHub Container Registry
    docker pull ghcr.io/smg-project/smg:latest
    ```

    Release tags are the bare version with no `v` prefix, for example `lightseekorg/smg:1.18.0`, and `latest` points at the newest release. GHCR carries gateway releases from 1.10.1 on; older release tags are on Docker Hub. Nightly builds are on GHCR only: `ghcr.io/smg-project/smg:nightly`, or `nightly-<YYYYMMDD>-<short-sha>` to pin one night. Dated nightly tags are pruned after a short retention window.

    An Oracle Linux 9 build of the gateway ships under the same tags with `-ol9` appended, for `linux/amd64` only. Releases publish `lightseekorg/smg:<version>-ol9` and `ghcr.io/smg-project/smg:<version>-ol9`, and `latest-ol9` points at the newest final release; releases that predate the variant have no `-ol9` tags. Nightlies publish `ghcr.io/smg-project/smg:nightly-ol9` and the dated `nightly-<YYYYMMDD>-<short-sha>-ol9`.

    Apart from the base OS, the `-ol9` image works like the default image: the same entrypoint and non-root user (UID 65532), the same FFmpeg/OpenCV video support and TurboJPEG/WebP image decoders, and no Slurm clients.

    Two more variants take every gateway tag with a suffix appended, on both registries and from 1.16.0 on: `-slurm`, the gateway image with the Slurm clients that [Slurm worker discovery](../concepts/architecture/service-discovery.md) runs, and `-grand-central`, the standalone [Grand Central controller](../reference/grand-central-controller.md). Their nightlies are `nightly-slurm` and `nightly-grand-central`.

    **Gateway + engine** (all-in-one images that route and serve), for `linux/amd64` only:

    ```bash
    docker pull ghcr.io/smg-project/smg:<version>-<engine>-<engine_version>
    ```

    Each release builds these engine images from the listed base images:

    | Engine | Tag suffix | Base image | Nightly tag |
    |--------|-----------|------------|-------------|
    | vLLM | `vllm-v0.35.0`, `vllm-v0.31.0`, `vllm-v0.27.1`, `vllm-v0.26.0` | `vllm/vllm-openai` | `nightly-vllm` |
    | SGLang | `sglang-v0.5.23`, `sglang-v0.5.21` | `lmsysorg/sglang` | `nightly-sglang` |
    | TensorRT-LLM | `trtllm-1.3.0rc24`, `trtllm-1.3.0rc23`, `trtllm-1.3.0rc22` | `nvcr.io/nvidia/tensorrt-llm/release` | `nightly-trtllm` |
    | TokenSpeed | `tokenspeed-<x.y.z.postYYYYMMDD>` | dated TokenSpeed nightly build | `nightly-tokenspeed` |

    For example, v1.18.0 publishes `ghcr.io/smg-project/smg:1.18.0-vllm-v0.35.0` and `ghcr.io/smg-project/smg:1.18.0-sglang-v0.5.23`, both built from SMG 1.18.0. Browse every tag on [GHCR](https://github.com/smg-project/smg/pkgs/container/smg) or [Docker Hub](https://hub.docker.com/r/lightseekorg/smg). Engine images for 1.9.0 and earlier were published as `ghcr.io/lightseekorg/smg`.

    Each release's TokenSpeed image is built from the dated TokenSpeed nightly pinned in the SMG repository at build time, and its tag suffix carries that nightly's version. The older `tokenspeed-tml` release images belong to 1.11.0 and earlier, and they do not contain that release's SMG: they were built from SMG 1.7.0, so `1.11.0-tokenspeed-tml` contains SMG 1.7.0. `nightly-tokenspeed` is built from current SMG.

=== "From Source"

    ```bash
    # Install Rust
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
    source "$HOME/.cargo/env"

    # Clone and build (needs the protoc and OpenSSL packages from the Cargo tab)
    git clone https://github.com/smg-project/smg.git
    cd smg
    cargo build --release
    ```

    The gateway binary is at `./target/release/smg`. To build and install the Python package (which adds `smg serve`) from the same checkout:

    ```bash
    pip install maturin
    make python-install
    ```

## Step 1: Start SMG

Choose one of these startup paths.

### Option A: All-in-one with `smg serve`

`smg serve` launches backend worker process(es) and then starts SMG with generated worker URLs.

=== "vLLM"

    ```bash
    smg serve \
      --backend vllm \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --data-parallel-size 2 \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "TensorRT-LLM (gRPC)"

    ```bash
    smg serve \
      --backend trtllm \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --data-parallel-size 2 \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "TokenSpeed (ZMQ)"

    ```bash
    smg serve \
      --backend tokenspeed \
      --connection-mode zmq \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --router-model-path meta-llama/Llama-3.1-8B-Instruct \
      --data-parallel-size 2 \
      --host 0.0.0.0 \
      --port 30000
    ```

    TokenSpeed runs headless, and SMG connects to its engine core over ZMQ. `--router-model-path` gives the gateway the model name and tokenizer, which the engine doesn't report over ZMQ.

=== "SGLang"

    ```bash
    smg serve \
      --backend sglang \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --data-parallel-size 2 \
      --connection-mode grpc \
      --host 0.0.0.0 \
      --port 30000
    ```

This starts `--data-parallel-size` worker replicas, waits for each to become healthy, then starts the gateway. With `--connection-mode zmq` there is no wait: the gateway starts at once, and `/readiness` returns 503 until a worker has completed its handshake and the tokenizer has loaded.

To connect vLLM to its engine core directly instead of through gRPC, add `--connection-mode zmq` and `--router-model-path <model>`. See [ZMQ Direct Workers](zmq-workers.md).

| Option | Default | Description |
|--------|---------|-------------|
| `--backend` | `sglang` | Inference backend: `sglang`, `vllm`, `trtllm`, or `tokenspeed`. The `SMG_DEFAULT_BACKEND` environment variable changes the default |
| `--connection-mode` | `grpc` | Worker connection mode: `grpc`, `http`, or `zmq`. TensorRT-LLM supports only `grpc` and TokenSpeed only `zmq`; `zmq` also works with `vllm` and `sglang` |
| `--servicer-impl` | `rust` | Implementation of the vLLM gRPC servicer: `rust` or the deprecated `python`. When unset, the workers follow an `SMG_VLLM_SERVICER_IMPL` exported in your shell, else the servicer package's own default, the Rust servicer. An explicit value requires `--backend vllm --connection-mode grpc`; see [Rust vLLM Servicer](grpc-workers.md#rust-vllm-servicer) |
| `--host` | `127.0.0.1` | Router host |
| `--port` | `8080` | Router port |
| `--data-parallel-size`, `--dp-size` | `1` | Number of worker replicas, each on its own GPU slice |
| `--worker-host` | `127.0.0.1` | Host for worker processes |
| `--worker-base-port` | `31000` | Base port for worker processes |
| `--worker-startup-timeout` | `300` | Seconds to wait for each worker to become healthy |
| `--enable-token-usage-details` | off | In `http` mode, start the engine with cached-token reporting (`--enable-cache-report` for SGLang, `--enable-prompt-tokens-details` for vLLM) |

Gateway options take a `--router-` prefix (for example `--router-policy` or `--router-model-path`); other flags are passed to the engine. `--host` and `--port` set the gateway's listener even when the backend's own CLI defines the same names, and their defaults stay `127.0.0.1:8080` with every backend; the workers' addresses come from `--worker-host` and `--worker-base-port`.

!!! note "Single-worker defaults"
    With `--data-parallel-size 1`, `smg serve` disables gateway retries and the circuit breaker and, unless a policy document is given with `--router-policy-spec`, forces the `passthrough` routing policy, overriding any `--router-policy`: with one worker there is nothing to fail over to or balance across.

### Option B: Launch gateway only with `smg launch`

Use this when workers are already running or managed by another platform.

For gRPC workers:

```bash
smg launch \
  --worker-urls grpc://localhost:50051 \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --policy round_robin \
  --host 0.0.0.0 \
  --port 30000
```

For HTTP workers:

```bash
smg launch \
  --worker-urls http://localhost:8000 \
  --policy round_robin \
  --host 0.0.0.0 \
  --port 30000
```

## Step 2: Verify Core Endpoints

Health:

```bash
curl http://localhost:30000/health
curl http://localhost:30000/readiness
```

OpenAI-compatible chat completions:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [{"role": "user", "content": "Say hello in one sentence."}]
  }'
```

Responses API:

```bash
curl http://localhost:30000/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "input": "Say hello in one sentence."
  }'
```

## Step 3: Choose Your Setup Track

### Core Deployment

- [Multiple Workers](multiple-workers.md)
- [gRPC Workers](grpc-workers.md)
- [ZMQ Direct Workers](zmq-workers.md)
- [PD Disaggregation](pd-disaggregation.md)
- [Service Discovery](service-discovery.md)

### Operations and Security

- [Monitoring](monitoring.md)
- [Logging](logging.md)
- [TLS](tls.md)
- [Control Plane Auth](control-plane-auth.md)
- [Control Plane Operations](control-plane-operations.md)

### Reliability and Data

- [Reliability Controls](reliability-controls.md)
- [Data Connections](data-connections.md)
- [Tokenization and Parsing APIs](tokenization-and-parsing.md)

### Advanced Features

- [Load Balancing](load-balancing.md)
- [KV Events Cache-Aware Routing](kv-events-cache-aware.md)
- [Tokenizer Caching](tokenizer-caching.md)
- [MCP in Responses API](mcp.md)
- [External Providers](external-providers.md)
- [RL Control Plane](rl-control-plane.md)

---

## Worker Startup Recipes (Standalone)

Use these when workers are not started via `smg serve`. Each command starts one worker; register it with `smg launch --worker-urls` using a `grpc://` or `http://` URL, as in [Option B](#option-b-launch-gateway-only-with-smg-launch). The SMG engine images for vLLM, SGLang, TensorRT-LLM, and TokenSpeed already contain the engine and the SMG gRPC servicer (see [Install](#install)).

=== "vLLM"

    gRPC mode needs the SMG servicer: `pip install "vllm[grpc]"` adds `smg-grpc-servicer[vllm]`.

    ```bash
    # gRPC worker (grpc://<host>:50051)
    python -m vllm.entrypoints.grpc_server \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051 \
      --tensor-parallel-size 1

    # HTTP worker (http://<host>:8000)
    python -m vllm.entrypoints.openai.api_server \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 8000
    ```

    The gRPC worker runs the Rust servicer (which needs the `smg` wheel) by default. Setting `SMG_VLLM_SERVICER_IMPL=python` in its environment serves the same contract from the deprecated Python servicer instead; see [Rust vLLM Servicer](grpc-workers.md#rust-vllm-servicer).

=== "SGLang"

    SGLang depends on `smg-grpc-servicer`, so gRPC mode works after `pip install sglang`. The servicer supports SGLang 0.5.21 and later.

    ```bash
    # gRPC worker (grpc://<host>:50051)
    python -m sglang.launch_server \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051 \
      --grpc-mode

    # HTTP worker (http://<host>:8000)
    python -m sglang.launch_server \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 8000
    ```

    The gRPC worker runs the Rust servicer (which needs the `smg` wheel) by default. Setting `SMG_SGLANG_SERVICER_IMPL=python` in its environment serves the same contract from the deprecated Python servicer instead; see [Rust SGLang Servicer](grpc-workers.md#rust-sglang-servicer).

    On the Python servicer, SGLang also serves an HTTP sidecar (admin and profiling endpoints, plus `/metrics` with `--enable-metrics`). The Rust servicer does not start the sidecar — its admin and profiling endpoints stay off — but under `--enable-metrics` it still serves SGLang's scheduler metrics at the sidecar's address.

=== "TensorRT-LLM"

    gRPC serving is built into TensorRT-LLM, so it needs no SMG servicer.

    ```bash
    # gRPC worker (grpc://<host>:50051)
    python -m tensorrt_llm.commands.serve serve \
      meta-llama/Llama-3.1-8B-Instruct \
      --grpc \
      --host 0.0.0.0 \
      --port 50051 \
      --backend pytorch \
      --tp_size 1
    ```

=== "TokenSpeed"

    Install TokenSpeed from [source](https://github.com/lightseekorg/tokenspeed), then `pip install "smg-grpc-servicer[tokenspeed]"`.

    ```bash
    # gRPC worker (grpc://<host>:50051)
    python -m smg_grpc_servicer.tokenspeed \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051 \
      --grammar-backend xgrammar
    ```

    TokenSpeed's default grammar backend is `none`, which makes it reject requests that need constrained decoding, such as `tool_choice` set to `required` or a named function, or a JSON `response_format`. Add `--enable-output-logprobs` if clients request logprobs; without it they come back empty.

    The gRPC worker runs the Rust servicer (which needs the `smg` wheel) by default. Setting `SMG_TOKENSPEED_SERVICER_IMPL=python` in its environment serves the same contract from the deprecated Python servicer instead; see [Rust TokenSpeed Servicer](grpc-workers.md#rust-tokenspeed-servicer).

=== "MLX"

    Apple Silicon only. Install the servicer with `pip install "smg-grpc-servicer[mlx]"`.

    ```bash
    # gRPC worker (grpc://<host>:50051)
    python -m smg_grpc_servicer.mlx.server \
      --model mlx-community/Qwen3-0.6B-4bit \
      --host 0.0.0.0 \
      --port 50051
    ```

For ZMQ direct workers (`ipc://` or `tcp://` URLs), the engine runs headless and connects to the gateway instead; see [ZMQ Workers](zmq-workers.md).

### PD Disaggregation Workers

For prefill-decode disaggregation, start separate prefill and decode workers, each on its own GPUs (on one host, pin them with `CUDA_VISIBLE_DEVICES`):

=== "SGLang PD (gRPC)"

    ```bash
    # Prefill worker
    python -m sglang.launch_server \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051 \
      --grpc-mode \
      --disaggregation-mode prefill \
      --disaggregation-bootstrap-port 8998

    # Decode worker
    python -m sglang.launch_server \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50052 \
      --grpc-mode \
      --disaggregation-mode decode
    ```

    Start SMG with the prefill worker's bootstrap port after its URL:

    ```bash
    smg launch \
      --pd-disaggregation \
      --prefill grpc://localhost:50051 8998 \
      --decode grpc://localhost:50052 \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "SGLang PD (HTTP)"

    ```bash
    # Prefill worker
    python -m sglang.launch_server \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 8000 \
      --disaggregation-mode prefill \
      --disaggregation-bootstrap-port 8998

    # Decode worker
    python -m sglang.launch_server \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 8001 \
      --disaggregation-mode decode
    ```

    Start SMG with the prefill worker's bootstrap port after its URL:

    ```bash
    smg launch \
      --pd-disaggregation \
      --prefill http://localhost:8000 8998 \
      --decode http://localhost:8001 \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "vLLM PD (gRPC + NIXL)"

    vLLM uses NIXL for KV cache transfer between prefill and decode workers:

    ```bash
    # Prefill worker
    VLLM_NIXL_SIDE_CHANNEL_PORT=5600 \
    python -m vllm.entrypoints.grpc_server \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50051 \
      --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_producer"}'

    # Decode worker
    VLLM_NIXL_SIDE_CHANNEL_PORT=5601 \
    python -m vllm.entrypoints.grpc_server \
      --model meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 50052 \
      --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_consumer"}'
    ```

    Start SMG (no bootstrap ports needed — NIXL handles KV transfer):

    ```bash
    smg launch \
      --pd-disaggregation \
      --prefill grpc://localhost:50051 \
      --decode grpc://localhost:50052 \
      --model-path meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "vLLM PD (HTTP + NIXL)"

    SMG drives vLLM disaggregation over the OpenAI-compatible HTTP server too, with no gRPC servicer:

    ```bash
    # Prefill worker
    VLLM_NIXL_SIDE_CHANNEL_PORT=5600 \
    vllm serve meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 8000 \
      --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_producer"}'

    # Decode worker
    VLLM_NIXL_SIDE_CHANNEL_PORT=5601 \
    vllm serve meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 8001 \
      --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_consumer"}'
    ```

    Start SMG in PD mode without startup workers:

    ```bash
    smg launch --pd-disaggregation --host 0.0.0.0 --port 30000
    ```

    The vLLM HTTP server does not report its KV connector, so register both workers with it. Without `kv_connector`, requests still succeed but decode recomputes every prompt:

    ```bash
    curl -X POST http://localhost:30000/workers \
      -H "Content-Type: application/json" \
      -d '{"url": "http://localhost:8000", "worker_type": "prefill", "kv_connector": "NixlConnector"}'

    curl -X POST http://localhost:30000/workers \
      -H "Content-Type: application/json" \
      -d '{"url": "http://localhost:8001", "worker_type": "decode", "kv_connector": "NixlConnector"}'
    ```

See [PD Disaggregation](pd-disaggregation.md) for the Mooncake backend, TokenSpeed and EPD, Kubernetes discovery, and scaling.

## Send a Request

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [
      {"role": "user", "content": "What is the capital of France?"}
    ],
    "max_tokens": 50
  }'
```

Expected response:

```json
{
  "id": "chatcmpl-abc123",
  "object": "chat.completion",
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "choices": [
    {
      "index": 0,
      "message": {
        "role": "assistant",
        "content": "The capital of France is Paris."
      },
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 14,
    "completion_tokens": 8,
    "total_tokens": 22
  }
}
```

## Verify Health

```bash
# Gateway health
curl http://localhost:30000/health

# Worker status
curl http://localhost:30000/workers
```

## Deploy with Docker

For local deployment, run the gateway image and point it at your worker. Container arguments go to the image's entrypoint, `python3 -m smg.launch_router`, so they are the same flags as `smg launch` from pip:

```bash
docker run -d \
  --name smg \
  -p 30000:30000 \
  -p 29000:29000 \
  --add-host=host.docker.internal:host-gateway \
  lightseekorg/smg:latest \
  --worker-urls http://host.docker.internal:8000 \
  --policy cache_aware
```

The gateway listens on `0.0.0.0:30000` and serves Prometheus metrics on `0.0.0.0:29000` by default. `--add-host` makes `host.docker.internal` resolve to the Docker host on Linux; Docker Desktop provides that name already. The container runs as a non-root user (UID 65532), so files you mount into it must be readable by that user. `ghcr.io/smg-project/smg:latest` is the same image.

Verify:

```bash
docker ps | grep smg
curl http://localhost:30000/health
```

### All-in-one with engine images

Engine images use `smg` as their entrypoint, so pass `serve` to start the worker and the gateway in one container. Set `--host 0.0.0.0`: `smg serve` binds the gateway to `127.0.0.1` by default, which a published port cannot reach. The Docker tab under [Install](#install) lists the engine tags each release builds.

=== "SGLang"

    ```bash
    docker run -d --gpus all \
      --name smg \
      -p 30000:30000 \
      -v /path/to/models:/models \
      ghcr.io/smg-project/smg:1.18.0-sglang-v0.5.23 \
      serve \
      --backend sglang \
      --model-path /models/meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

=== "vLLM"

    ```bash
    docker run -d --gpus all \
      --name smg \
      -p 30000:30000 \
      -v /path/to/models:/models \
      ghcr.io/smg-project/smg:1.18.0-vllm-v0.35.0 \
      serve \
      --backend vllm \
      --model /models/meta-llama/Llama-3.1-8B-Instruct \
      --host 0.0.0.0 \
      --port 30000
    ```

Each engine image sets `SMG_DEFAULT_BACKEND` to its engine, so `--backend` is optional. Workers connect over gRPC by default. TensorRT-LLM images take `--backend trtllm` and support only gRPC. TokenSpeed needs `--connection-mode zmq` and `--router-model-path` (see [ZMQ Workers](zmq-workers.md)).

The TokenSpeed release images from 1.11.0 and earlier cannot serve TokenSpeed this way: the SMG 1.7.0 they contain has no TokenSpeed backend or ZMQ mode in `smg serve`.

Verify:

```bash
curl http://localhost:30000/health
curl http://localhost:30000/v1/models
```

## Deploy to Kubernetes (Quick Start)

Run SMG in the cluster with the Helm chart, or with your own manifests.

### Helm

The chart is published to GHCR as an OCI artifact, versioned with SMG releases (1.9.0 and later):

```bash
helm install smg oci://ghcr.io/smg-project/charts/smg \
  --version 1.18.0 \
  --namespace inference --create-namespace \
  -f values.yaml
```

A minimal `values.yaml` either lists workers or discovers them:

=== "Static workers"

    ```yaml
    router:
      policy: cache_aware
      workerUrls:
        - http://worker-1.inference.svc:8000
        - http://worker-2.inference.svc:8000
    ```

    For gRPC workers, use `grpc://` URLs. The gateway loads the tokenizer from the tokenizer or model path each worker reports, and fetches it from the worker if that path doesn't load on the gateway. TensorRT-LLM workers report no path, so for them set `router.model` to the model's Hugging Face ID or path.

=== "Service discovery"

    ```yaml
    router:
      policy: cache_aware
      discovery:
        provider: kubernetes
        kubernetes:
          selector: "app=sglang-worker"
          port: 8000
    ```

    `router.discovery.provider` selects where the gateway finds its workers at runtime: `kubernetes` (worker pods found by label through the Kubernetes API), `file` (workers listed in a JSON manifest the gateway rereads when it changes), `slurm` (workers on the nodes of running Slurm jobs), or `consul` (instances of a Consul service with passing health checks). Each provider's settings sit under its own key:

    - `file` needs its manifest: an existing ConfigMap named in `router.discovery.file.configMap.name`, or a `path` already in the pod.
    - `slurm` needs `router.discovery.slurm.port`, at least one job name (`jobNames`, or a disaggregated fleet's role job names), and a `global.image.tag` ending in `-slurm`, the image variant that carries the Slurm clients.
    - `consul` needs the service name in `router.discovery.consul.service`.

    Under `kubernetes`, the gateway watches pods with the `selector` label in the release namespace. Set `router.discovery.kubernetes.namespace` to watch another namespace — the chart creates its `Role` and `RoleBinding` there, so the gateway can read those pods without extra grants — or `clusterWide: true` to watch all namespaces with a `ClusterRole`.

    `router.serviceDiscovery` is the legacy spelling of `provider: kubernetes`, and `router.discovery.kubernetes` takes the `serviceDiscovery` settings; set one spelling or the other — the chart refuses the two together.

    [Service Discovery](../concepts/architecture/service-discovery.md) explains how the Kubernetes, file, and Slurm providers register and remove workers; the [configuration reference](../reference/configuration.md#file-consul-and-slurm-providers) covers the Consul provider and documents the flags these values render.

The chart creates these resources (names assume the release is called `smg`):

| Resource | When |
|----------|------|
| `Deployment` `smg-router` running `docker.io/lightseekorg/smg:<chart appVersion>` | Always; a `StatefulSet` plus a headless `Service` when `router.mesh.enabled` |
| `Service` `smg-router` (`ClusterIP`): port 80 to the gateway's 30000, and 29000 for metrics | Always |
| `Service` `smg-router-admin` (`ClusterIP`): port 9001 to the gateway's admin listener; `router.adminService` overrides its type, port, and annotations | `router.adminPort` is set |
| `ServiceAccount` `smg` | `serviceAccount.create` (default `true`) |
| `Secret` `smg-hf-token`, passed to the router and workers as `HF_TOKEN` | `huggingface.token` is set |
| `Secret` `smg-history` holding the history store's connection URL, or `smg-secrets` holding the Oracle credentials | `history.backend` is `postgres` or `redis` with `url` set, or `oracle` with `dsn`, `user`, or `password` set, and no `existingSecret` replaces it |
| `Secret` `smg-auth` holding the shared API key the inference routes require, mounted into the router pod as the file the gateway reads with `--api-key-file`; the key itself is never in the pod's arguments | `auth.apiKey` is set and no `auth.existingSecret` replaces it |
| `Secret` `smg-control-plane` holding the control-plane API keys, mounted into the router pod as the file the gateway reads | `auth.controlPlane.apiKeys` is set and no `auth.controlPlane.existingSecret` replaces it |
| `Role` and `RoleBinding` allowing `get`, `list`, and `watch` on pods, created in the namespace Kubernetes discovery watches (the release's unless its `namespace` setting names another) | `router.discovery.provider: kubernetes` (or the legacy `router.serviceDiscovery.enabled`), `router.mesh.enabled` without `peerUrls`, or `rbac.create`; a `ClusterRole` and `ClusterRoleBinding` when discovery is cluster-wide (`clusterWide`) |
| `GatewayClass` `smg` (`controllerName: smg.ai/gateway-controller`; `router.gatewayApi.gatewayClassName` renames it) plus Gateway API RBAC named `<release namespace>.smg-gateway-api`: a `ClusterRole` and `ClusterRoleBinding` for reading `GatewayClass`es and writing the named class's status, and a `Role` and `RoleBinding` in the namespace the `Gateway` lives in (`router.gatewayApi.gatewayNamespace`, the release's by default) for the namespaced Gateway API resources, `InferencePool`s, `EndpointSlice`s, pods, `Service`s, `ConfigMap`s, and the status-writer election `Lease` — `Secret` reads only when `router.gatewayApi.secretResourceNames` lists them or `allowAllSecrets` opts in | `router.gatewayApi.enabled`; `router.gatewayApi.createGatewayClass: false` skips the `GatewayClass`; the render refuses the `default` ServiceAccount, so set `serviceAccount.create: true` or name a dedicated one. The chart renders only these manifests: Gateway API mode itself runs on a router image built with the `gateway-api` Cargo feature (the published image's launcher does not take the `--gateway-*` flags), configured through `router.extraArgs` |
| `ServiceMonitor` | `router.metrics.serviceMonitor.enabled` (needs the Prometheus Operator CRDs) |
| `PrometheusRule` `smg-router` with the chart's [alerting rules](monitoring.md#alerting-rules) | `prometheusRule.enabled` (needs the Prometheus Operator CRDs) |
| `Ingress`, `HorizontalPodAutoscaler`, `PodDisruptionBudget`, Grafana dashboard `ConfigMap` | `router.ingress.enabled`, `router.autoscaling.enabled`, `router.podDisruptionBudget.enabled`, `grafana.dashboard.enabled` |
| `Deployment` and `Service` for an engine worker | One per `workers[]` entry |
| `Deployment` and `Service` `smg-grand-central` running the standalone Grand Central controller, with its required policy document from `grandCentral.spec` rendered as a `ConfigMap` | `grandCentral.enabled`; `grandCentral.election.enabled` adds a `Lease`, a `ServiceAccount`, and a `Role` and `RoleBinding` on that one Lease; `grandCentral.podDisruptionBudget.enabled` adds a `PodDisruptionBudget`; `router.metrics.serviceMonitor.enabled` adds a `ServiceMonitor` on the controller's `metrics` port |

A few chart behaviors to know:

- The router container runs the gateway image, so it accepts the same flags as `smg launch` from pip. `router.extraArgs` appends flags the values file does not cover.
- The chart's schema limits `router.policy` to the launcher's `--policy` choices: `cache_aware` (the default), `round_robin`, `power_of_two`, `least_load`, `passthrough`, `consistent_hashing`, `prefix_hash`, `manual`, `random`, and `bucket`.
- `router.disaggregation` deploys a prefill/decode or encode/prefill/decode fleet from values. `mode: pd` renders `--pd-disaggregation` and `mode: epd` renders `--epd-disaggregation`; empty, the default, is a regular fleet. The role policies `prefillPolicy`, `decodePolicy`, and `encodePolicy` render `--prefill-policy`, `--decode-policy`, and `--encode-policy`, each limited by the schema (`bucket` among them only for `prefillPolicy`; `encodePolicy` takes `random`, `round_robin`, or `consistent_hashing`). The role workers are either listed or discovered. The static lists `prefill`, `decode`, and `encode` take entries with a `url` and, for prefill and encode, an optional `bootstrapPort`, rendered as `--prefill URL [BOOTSTRAP_PORT]`, `--decode URL`, and `--encode URL [BOOTSTRAP_PORT]`. Under Kubernetes discovery, the pod selectors `router.discovery.kubernetes.prefillSelector`, `decodeSelector`, and `encodeSelector` find each role's pods instead; under Slurm discovery, the role job names `router.discovery.slurm.prefillJobNames`, `decodeJobNames`, and `encodeJobNames` name the jobs whose nodes serve each role. Values a disaggregated gateway would ignore at startup fail the render instead: a role given without its mode, the encode role outside `epd`, `router.workerUrls` or the regular Slurm `jobNames` under a mode, and `workers[]` engines when no role list or discovery selector addresses them. A mistyped role key fails the schema. [PD Disaggregation](pd-disaggregation.md) covers setting up the role workers and their bootstrap ports; [the PD routing concept](../concepts/routing/pd-disaggregation.md) explains what the modes do.
- Symphony reads a chat completion's reasoning and tool calls with one table per model family on gRPC and ZMQ workers; an HTTP worker's engine parses its own output. `router.toolCallParser`, rendered as `--tool-call-parser`, names a registered Symphony table (for example `qwen3_tagged`) to select it explicitly; when both flags name formats, it reads reasoning too. `router.reasoningParser`, rendered as `--reasoning-parser`, supplies a fleet-wide default for unregistered checkpoints; a checkpoint Symphony knows keeps its native format when only this flag names one. Worker parser labels take precedence over both settings, and `hf` — alone or on both settings — selects a tokenizer's own `response_template`. There is no parser engine to choose: when upgrading a deployment that selected one, remove `router.parser` from the values and any `--parser` entry in `router.extraArgs` — the gateway rejects the flag and exits at startup. [Parser Selection](../concepts/architecture/grpc-pipeline.md#parser-selection) covers the tables and per-model overrides.
- `router.mmTurbojpeg`, rendered as `--mm-turbojpeg`, sets what the gateway does when libjpeg-turbo (`libturbojpeg.so.0`) cannot be loaded. The chart's default is `require`: the gateway refuses to start rather than decode JPEGs with the pure-Rust fallback, whose pixels differ from the engine's by a few levels. That is stricter than the flag's own default of `prefer`, under which the gateway decodes with the fallback, says so once at startup, and sets the gauge `smg_mm_turbojpeg_available` to `0`. The published gateway image ships the library, so the default matters only for a custom router image: if yours lacks the library, set `router.mmTurbojpeg: prefer` or add the library to the image. The schema rejects values other than `require` and `prefer`; [Media Processing and Limits](../reference/configuration.md#media-processing-and-limits) documents the flag itself.
- `global.image.tag` overrides the gateway version, which defaults to the chart's `appVersion`.
- Engine images for `workers[]` resolve to `ghcr.io/smg-project/smg:<tag>` by default; `workers[].image.registry` and `image.repository` override the path. Set each worker's `image.tag` to the engine-specific tag (for example `1.18.0-vllm-v0.35.0`); without it the tag falls back to `global.image.tag` or the chart's `appVersion`, a bare gateway version rather than an engine image tag.
- The engine images for `workers[]` are published for `linux/amd64` only, so a worker pod scheduled on a node of another architecture fails its image pull (`ImagePullBackOff`). Keep the workers on amd64 nodes with `workers[].nodeSelector` (`kubernetes.io/arch: amd64`), or set `workers[].image` to an image built for that node's architecture.
- The router's probes are `httpGet` requests on the pod's HTTP port: liveness `/health`, which answers 200 while the process serves, and readiness `/readiness`, which answers 503 while the gateway cannot take traffic. `router.livenessProbe` and `router.readinessProbe` set each probe's `path`, `initialDelaySeconds`, and `periodSeconds`.
- With one worker thread in the gateway's runtime, `/health` and `/readiness` on the HTTP port wait while one request's CPU-bound work runs, so the liveness probe can time out on a healthy process — and enough timeouts in a row restart the container. One thread is what `--runtime-worker-threads 1` sets, and what the unset flag yields on a pod with one CPU: the runtime sizes itself to the CPUs available to the process, and a CPU limit below 2 counts as one. Set `--health-check-port <port>` through `router.extraArgs` to serve `/liveness`, `/readiness`, and `/health` on a [dedicated probe listener](../concepts/reliability/graceful-shutdown.md#dedicated-probe-port) with an OS thread of its own, which answers while the request runtime is busy. The chart's probes always name the HTTP port — `router.livenessProbe` and `router.readinessProbe` take no `port` key, and one set there is silently ignored — so pointing the liveness probe at the listener takes a post-renderer (`helm install --post-renderer`, for example with kustomize) that patches the router container's `livenessProbe.httpGet.port`.
- The router Deployment's rollout progress deadline (`router.progressDeadlineSeconds`) defaults to 1920 s instead of the Kubernetes default of 600: the router's `/readiness` answers 503 until a worker's engine reports healthy — tens of minutes for a large checkpoint — and the gateway waits up to `--worker-startup-timeout-secs` (1800 s) for it, so the deadline covers that bound plus a margin for the registration, the image pull, and the container start. Kubernetes takes no action when the deadline passes, but `kubectl rollout status`, Argo CD, and Flux report the rollout as failed; if you raise `--worker-startup-timeout-secs` (through `router.extraArgs`), raise the deadline in step. With `router.mesh.enabled` the router is a StatefulSet, which has no progress deadline.
- Each worker Deployment's progress deadline defaults to its startup probe's budget (`initialDelaySeconds + failureThreshold * periodSeconds`) plus 600 s for what runs on the rollout's clock before the probe starts: node provisioning, the image pull, and the container start. At the probe's chart defaults of 60, 30, and 10 — a 360 s budget — the deadline is 960 s, and a raised probe budget raises the deadline with it. `workers[].progressDeadlineSeconds` overrides the default for a worker that needs more than the 600 s margin before its probe starts: a node provisioned on demand in an autoscaled GPU pool, or a multi-GB image pulled onto a cold node.
- `helm install --wait` and `helm upgrade --wait` time out on a clock of their own, 5 minutes by default, which the progress deadlines above do not extend: pass `--timeout` covering the engine's bring-up, especially with `--atomic`, which would otherwise roll back the upgrade (or remove the install) while the engine loads.
- Each `workers[]` pod gets `terminationGracePeriodSeconds: 90`. On SIGTERM a gRPC worker's Rust servicer drains in-flight streams for up to `SMG_<ENGINE>_SERVICER_DRAIN_SECS` (default `30` seconds; set it through `workers[].extraEnv`; see [gRPC Workers](grpc-workers.md)), then stops its server and terminates the engine — up to about 70 s in all, past Kubernetes' own default grace of 30 s, which would cut streams mid-drain. `workers[].terminationGracePeriodSeconds` overrides the default per worker as a whole number of seconds, `0` included (the schema refuses a duration such as `"90s"` rather than reading it as no grace at all). If you raise the drain bound, raise the grace in step: the 90 s default leaves 60 s past the drain, which covers the server stop and the engine's termination with margin.
- `history.backend` selects the conversation-history backend: `memory` (the default), `none` (history off), `postgres`, `redis`, or `oracle`. For `postgres` and `redis`, set the store's `url` under `history.<backend>`, or name a Secret you manage in `existingSecret`; for `oracle`, set `history.oracle.dsn`, `user`, and `password`, or `existingSecret`. The connection URL and credentials reach the router from a Secret through environment variables, never in the pod's arguments. [Data Connections](data-connections.md) covers each backend, including schema migrations.
- `router.adminPort`, rendered as `--admin-port`, moves the control-plane routes to an [admin listener](control-plane-auth.md#admin-listener) of their own, exposed inside the cluster by the `smg-router-admin` Service; the `Ingress` names only the data Service. `router.adminHost`, rendered as `--admin-host`, binds the listener on another address; unset, it binds on `0.0.0.0` like the data listener. The chart refuses at render an `adminPort` equal to another rendered listener's port (`router.port`, `router.metrics.port`, or, when the mesh is enabled, `router.mesh.port`), a collision the gateway would refuse at start; the refusal names the colliding listener, for example `router.adminPort 30000 equals router.port: the gateway refuses two listeners on one port`. `adminHost` set without `adminPort` configures nothing: the chart renders `--admin-host` only beside `--admin-port`, so the lone value is silently dropped (the gateway itself refuses a bare `--admin-host` at start, but the chart never renders one). Avoid a loopback `adminHost` (`127.0.0.1`, `::1`): Service traffic reaches the pod IP, so the admin Service would have nowhere to send it.
- The control-plane API keys reach the gateway as a file, never in the pod's arguments: `auth.controlPlane.apiKeys` (one `id:name:role:key` entry per line, role `admin` or `user`) is written into the `smg-control-plane` Secret, or `auth.controlPlane.existingSecret` names a Secret you manage. The Secret is mounted at `/etc/smg/control-plane` and the file read with `--control-plane-api-keys-file`; `auth.controlPlane.secretKey` names the key within the Secret that holds the file (`control-plane-api-keys` by default). A mistyped `auth.controlPlane` key fails the schema. The chart's `examples/with-admin-plane.yaml` sets the admin port and the keys together; [Control Plane Auth](control-plane-auth.md) covers which routes the listener serves and how the keys authenticate.
- A changed `auth.controlPlane.apiKeys` rolls the router pods, which read the new keys as they start. The gateway reads the key file at startup, so a rotated existing Secret reaches the mounted file but not the running gateway: put rotated keys in force with a rollout restart or an admin's `POST /secrets/reload`, or start the gateway with `--secrets-auto-reload` (through `router.extraArgs`) so it watches the file and reloads a change on its own.
- Per-tenant [rate limiting](../reference/tenant-rate-limiting.md) and the [priority scheduler](../reference/priority-scheduler.md) read their YAML from ConfigMaps you manage. `router.tenantRateLimit.enabled` renders `--tenant-rate-limit-enabled`, and `router.tenantRateLimit.configMap.name` names your ConfigMap, mounted read-only at `/etc/smg/rate-limit` and read with `--tenant-rate-limit-config`; `router.priorityScheduler` works the same way with `/etc/smg/scheduler` and `--priority-scheduler-enabled`/`--priority-scheduler-config`. `configMap.key` names the file within the ConfigMap (`rate-limit.yaml` and `scheduler.yaml` by default). The chart refuses at render what the gateway would refuse or ignore at start: `tenantRateLimit.enabled` without `configMap.name` (the gateway requires the file with the flag), and `priorityScheduler.configMap.name` without `enabled` (the gateway would ignore the file with a warning). The scheduler enabled without a ConfigMap is valid — the built-in class defaults apply — and a rate-limit ConfigMap without `enabled` renders the file flag alone, which the gateway leaves unread. The chart's `examples/with-admission-config.yaml` sets up both; the reference pages cover each file's contents.
- The rate-limit and scheduler ConfigMap volumes are not optional, so a pod naming a ConfigMap that doesn't exist yet waits for it instead of starting without it. The gateway reads both files once at start: an edited ConfigMap reaches the mounted file, but the change takes effect only on the next `kubectl rollout restart` of the router. For rate limits, [`PUT /rate-limits/tenants`](../reference/tenant-rate-limiting.md#replacing-the-policy-at-runtime) replaces the running policy without a restart, though only on the replica that serves the write: each gateway holds its own policy document.
- `grandCentral.enabled` deploys the standalone Grand Central controller beside the router: the [policy engine](../concepts/routing/load-balancing.md#grand-central) as a Deployment of its own, running a policy document. Its Service, `smg-grand-central`, exposes three ports: `grpc` (the gateways' listener), `control` (the operators'), and `metrics` (the admin listener, the scrape target); the standbys' replication listener is reached pod to pod and has no Service port. The listeners' container ports are `grandCentral.ports.gateway`, `.control`, `.replication`, and `.admin` (30100–30103 by default).
- `router.grandCentralAddress` puts the router under a controller: it names a controller's gateway listener as `host:port` — the release's own controller is reached at `smg-grand-central:<grandCentral.ports.gateway>` — and the chart then passes the router `--grand-central on` and `--grand-central-address`. Empty, the default, leaves the router on its own. The gateway follows the controller's worker list and runs the policy document the controller pushes; the controller decides a request's worker on the routes that ask it, and the gateway's own engine places every other request. The controller supplies the workers, so the gateway refuses the address at startup beside worker URLs (`router.workerUrls`, the role workers, or `workers[]` engines), a discovery provider, or the mesh. The gateway states its name as its identity, so the controller takes the session only when `grandCentral.identityAsTold` names `gateway`. By default it dials the listener in clear; `router.grandCentralCaCert.existingSecret` names a Secret whose key (`secretKey`, `ca.crt` by default) holds the root that proves the controller's certificate, and the gateway then dials under TLS, trusting that root alone — for a controller handed `--tls-cert` through `grandCentral.extraArgs`. The chart renders `router.extraArgs` after its own flags and the gateway takes a repeated flag's last value, so a `--grand-central off` there overrides the chart's switch — the gateway then refuses the address at startup. [A Gateway Under the Controller](../reference/grand-central-controller.md#a-gateway-under-the-controller) covers what the gateway does and refuses under a controller.
- The controller's image defaults to the router's with `-grand-central` appended to the tag, the tag each release publishes the controller under (a `-slurm` or `-ol9` router suffix is cut first). The chart refuses to default the tag where that default cannot name a controller image, so set `grandCentral.image.tag` yourself beside a `grandCentral.image.repository` of your own, a router image named by digest, or a `global.image.tag` older than 1.16.0, the first release with a controller image.
- `grandCentral.spec` holds the policy document the controller runs, as a map; it is required with the controller on, and an empty one is refused at render. The chart renders it as a ConfigMap read with `--spec-file`, and the controller watches the mounted document: a changed document applies in place with no rollout, and one that does not run is rejected — the running generation stays, but a pod that starts on such a document refuses to start. The chart's `examples/with-grand-central.yaml` deploys the controller with a document under `grandCentral.spec`.
- The `control` listener, which admits callers only once `grandCentral.identityAsTold` names it, serves reads and dry runs alone: `GetPolicySpec` answers the running document with its generation and digest, and `ApplyPolicySpec` in its dry-run mode says whether a document would run without applying anything; enforced applies and `RollbackPolicySpec` return `UNIMPLEMENTED`. Change or roll back the document by editing `grandCentral.spec` and upgrading the release. `grandCentral.specStoreClaim`, the spec store of charts 1.16.0–1.17.1, was removed: the chart refuses a non-empty claim at render with migration guidance — move the enforced base policy from the claim into `grandCentral.spec`.
- `grandCentral.replicas` above one requires `grandCentral.election.enabled`, which elects a leader over one `coordination.k8s.io` `Lease`. `grandCentral.identityAsTold` lists the listeners (`gateway`, `control`, `replication`) that take a caller's stated identity unverified — whoever reaches a listed port acts as any principal of its scopes, so list one only behind a mesh or network policy that admits its callers alone. None is listed by default, and an unlisted listener refuses every call except `Leader`, the query for the current leader. With the election on, a replica that does not lead stands by; it copies the leader's worker list and policy generations only with a replication credential — mutual TLS through `grandCentral.extraArgs`, or plaintext with `replication` named in `identityAsTold` — and a standby that follows nobody is ready at once and takes over with no workers (a new leader polls them for load). The chart's `examples/with-grand-central-standby.yaml` sets up the election with a plaintext following standby.
- `grandCentral.logging.level` and `.json` set the controller's log level and JSON output, and `grandCentral.runtimeWorkerThreads` (default 2) its async runtime's worker threads — raise it with the pod's CPU limit. `grandCentral.shutdownGracePeriodSeconds` (default 30) bounds the graceful shutdown after SIGTERM; the pod's `terminationGracePeriodSeconds` is that plus `grandCentral.terminationGraceMarginSeconds` (10).

Verify:

```bash
helm test smg -n inference
kubectl -n inference port-forward svc/smg-router 30000:80 &
curl http://localhost:30000/workers
```

The chart's README and commented `values.yaml` cover engine workers, multiple models, mesh HA, monitoring, and ingress; read the published chart's copies with `helm show readme oci://ghcr.io/smg-project/charts/smg --version 1.18.0` and `helm show values oci://ghcr.io/smg-project/charts/smg --version 1.18.0`. The example values files named above are not packaged into the chart; they sit in the SMG repository under `deploy/helm/smg/examples/`.

### Without Helm

Start SMG with service discovery:

```bash
smg launch \
  --service-discovery \
  --selector app=sglang-worker \
  --service-discovery-namespace inference \
  --service-discovery-port 8000 \
  --policy cache_aware
```

In a pod, pass the same flags as container `args` to the gateway image. SMG needs permission to watch pods in the namespace:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: smg-discovery
  namespace: inference
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list", "watch"]
```

Bind the `Role` to the gateway pod's service account with a `RoleBinding`; [Service Discovery](service-discovery.md) has the full manifests. Without `--service-discovery-namespace`, SMG watches pods in all namespaces and needs a `ClusterRole` instead.

Verify:

```bash
kubectl get pods -n inference -l app=sglang-worker
curl http://localhost:30000/workers
```

## Navigate by Category

### Core Setup

- [Multiple Workers](multiple-workers.md) — connect local or external worker endpoints
- [gRPC Workers](grpc-workers.md) — gateway-side tokenization, parsing, and tool handling
- [ZMQ Direct Workers](zmq-workers.md) — headless engines with no engine API server in the path
- [PD Disaggregation](pd-disaggregation.md) — split prefill and decode paths
- [Service Discovery](service-discovery.md) — Kubernetes pod-based worker registration

### Operations

- [Monitoring](monitoring.md) — Prometheus metrics, tracing, and alerts
- [Logging](logging.md) — structured logs and aggregation patterns
- [TLS](tls.md) — HTTPS gateway configuration
- [Control Plane Auth](control-plane-auth.md) — secure worker/tokenizer/WASM management endpoints

### Reliability and Data

- [Reliability Controls](reliability-controls.md) — concurrency limits, retries, and circuit breakers
- [Data Connections](data-connections.md) — history backend setup for PostgreSQL, Redis, and Oracle
- [Tokenization and Parsing APIs](tokenization-and-parsing.md) — tokenize, detokenize, and parser endpoints

### Advanced Features

- [Load Balancing](load-balancing.md) — policy selection and tuning
- [KV Events Cache-Aware Routing](kv-events-cache-aware.md) — prefix routing driven by engine KV cache events
- [Tokenizer Caching](tokenizer-caching.md) — L0/L1 cache setup for gRPC mode
- [MCP in Responses API](mcp.md) — configure and execute MCP tools through `/v1/responses`
- [External Providers](external-providers.md) — route to OpenAI, Anthropic, Gemini, and xAI backends
- [RL Control Plane](rl-control-plane.md) — pause, refit, and resume inference engines from an RL training loop

## Troubleshooting

??? question "Gateway starts but can't connect to worker"

    **Symptoms:** Gateway logs show connection errors.

    **Solutions:**

    1. Verify the worker is running: `curl http://localhost:8000/health`
    2. Check network connectivity between gateway and worker
    3. If using Docker, ensure proper network configuration (`--network host` or Docker network)

??? question "Request times out"

    **Symptoms:** Requests hang or return 504 errors.

    **Solutions:**

    1. Check worker health: `curl http://localhost:30000/workers`
    2. Raise the gateway's timeout if long generations exceed it. `--request-timeout-secs` (default `1800`) bounds each attempt at an HTTP worker and a ZMQ worker's link; a request to a gRPC worker is bounded by `--grpc-request-timeout-secs` instead, whose default of `0` arms no deadline
    3. Check worker logs for errors

??? question "Model not found error"

    **Symptoms:** a `404` response with error code `model_not_found` and the message `No worker available for model '<model>'`.

    **Solutions:**

    1. The `model` field in requests should match the model loaded on the worker
    2. Check available models: `curl http://localhost:30000/v1/models`

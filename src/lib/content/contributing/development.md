---
title: Development Guide
---

# Development Guide

This guide covers setting up a development environment, building and testing SMG, and the checks CI runs. For the contribution workflow (commits, pull requests, and review), see [Contributing](index.md).

---

## Prerequisites

| Tool | Version | Used for |
|------|---------|----------|
| Rust | 1.100.0 | Building the workspace. Pinned by the checked-in `rust-toolchain.toml`; the CI runners install the same version through `scripts/ci_install_rust.sh` |
| Rust nightly with `rustfmt` | nightly | Formatting only: `rustfmt.toml` uses unstable options |
| `protoc` | — | Compiling the gRPC (`crates/grpc_client`) and mesh (`crates/mesh`) protobuf definitions at build time |
| C toolchain, `pkg-config`, OpenSSL headers | — | Native dependencies |
| Python with `maturin` | 3.12+ | The Python bindings (`make python-dev`), Python lint, and the e2e harness |
| `pre-commit` | — | Git hooks |
| OpenCV and libclang | optional | `--all-features` builds; install with `make opencv-deps` |
| Docker | optional | Running the Postgres storage tests locally |

The Python bindings themselves support Python 3.9 and later, but ruff and mypy target 3.12 and the e2e harness requires it. Building and testing smg needs no Node.js; only `make generate-java-types`, which runs the OpenAPI generator through `npx`, and the [documentation site](#documentation) do.

---

## Setting Up

### 1. Clone the Repository

```bash
git clone https://github.com/smg-project/smg.git
cd smg
```

To contribute, clone your fork instead (see [Quick Start](index.md#quick-start)).

### 2. Install Rust

```bash
# Install rustup
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh

# Nightly, used only for rustfmt
rustup toolchain install nightly --profile minimal --component rustfmt
```

The checked-in `rust-toolchain.toml` pins Rust 1.100.0 with the `clippy` and `rustfmt` components: rustup installs and selects that toolchain on your first `cargo` command in the checkout, so there is no stable toolchain to install by hand.

A directory override (`rustup override set`) takes precedence over the pin, and newer stable toolchains can report clippy lints that 1.100.0 does not. If your clippy results differ from CI's, remove the override with `rustup override unset`.

### 3. Install System Packages

=== "Debian/Ubuntu"

    ```bash
    sudo apt-get update
    sudo apt-get install -y build-essential libssl-dev pkg-config protobuf-compiler
    ```

=== "macOS"

    ```bash
    xcode-select --install
    brew install protobuf pkg-config openssl@3
    ```

The Debian packages are the ones CI installs (`scripts/ci_install_rust.sh`). For `--all-features` builds, also run `make opencv-deps` (see [Linting and Formatting](#linting-and-formatting)).

### 4. Install the Git Hooks

```bash
pip install pre-commit
pre-commit install
```

A single `pre-commit install` installs all three hook types named in the repository's configuration: the commit-time hooks (`pre-commit`), the commit-message checks (`commit-msg`), and the push-time branch-name check (`pre-push`).

| Hook | Runs on | Checks |
|------|---------|--------|
| `rustfmt` | commit (Rust files) | `cargo +nightly fmt --all` |
| `clippy` | commit (Rust files) | `cargo clippy --workspace --all-targets --all-features -- -D warnings`, which needs OpenCV |
| `ruff`, `ruff-format` | commit (Python files) | Python lint with `--fix`, and formatting |
| `codespell` and file-hygiene hooks | commit | Spelling, trailing whitespace, final newlines, YAML and TOML syntax, merge-conflict markers, private keys, and large files; `no-commit-to-branch` blocks commits on `main` |
| `unit-test-layout` | commit (Rust and TOML files) | `scripts/check_unit_test_layout.py`: every `.rs` file under a package's `tests/` folder is built by some target, and in a package that holds a `tests/unit/` folder, unit tests stand there rather than under `src/` (tests not yet moved are allowed while the package's `tests/unit/MOVING.md` exists — see [Rust Unit and Integration Tests](#rust-unit-and-integration-tests)) |
| `dco-check` | commit message | A `Signed-off-by` line that exactly matches your `git config` `user.name` and `user.email` |
| `no-ai-co-author` | commit message | No `Co-authored-by` or `Signed-off-by` lines naming Claude or `noreply@anthropic.com` |
| `branch-name-check` | push | `<type>/<description>` or `<username>/<description>`, lowercase, with one or more `/`-separated segments after the first; a `dependabot/` branch keeps the tool's own case |

`branch-name-check` is the only hook that runs at push time. It runs `scripts/branch-name-check.sh`, the same script behind the `Branch Naming Convention` PR check, so a name the hook accepts also passes the check (see [Branch Names](index.md#branch-names)). CI's `pre-commit` job runs the same hooks on all files, except `rustfmt`, `clippy`, and the branch and commit-message hooks, which CI checks in other jobs.

### 5. Cache Compilation (Optional)

The Makefile uses [sccache](https://github.com/mozilla/sccache) automatically when it is on your `PATH`. `make setup-sccache` installs it; to use it with plain `cargo` as well, export `RUSTC_WRAPPER=sccache` in your shell profile.

---

## Building

```bash
# Debug build of the whole workspace
cargo build --locked

# Only the gateway binary: target/debug/smg
cargo build --locked --bin smg

# Optimized build (`make build` runs `cargo build --release`)
cargo build --locked --release
```

The gateway is the `smg` package in `model_gateway/`. It builds two binaries from the same `src/main.rs`, `smg` and `amg`, so `cargo run` needs `--bin smg`. Both `smg launch [OPTIONS]` and plain `smg [OPTIONS]` start the gateway.

| Profile | Select with | Settings | Notes |
|---------|-------------|----------|-------|
| `dev` | default | `opt-level = 0` for workspace crates, `opt-level = 2` for dependencies | Day-to-day development |
| `release` | `--release` | `opt-level = "z"`, fat LTO, `codegen-units = 1`, symbols kept | Slow to compile; symbols stay so CPU profiles are readable (smg-project/smg#1582) |
| `ci` | `--profile ci` | `opt-level = 2`, thin LTO, 16 codegen units, stripped | What CI builds wheels with; a faster optimized build |
| `bench` | `cargo bench` | `opt-level = 3`, thin LTO | Benchmarks |

### Cargo.lock and `--locked`

`Cargo.lock` is committed, so every build resolves the same dependency graph. Pass `--locked` to `cargo build`, `cargo test`, `cargo clippy`, and `cargo run`: cargo then fails instead of silently re-resolving dependencies.

```text
error: cannot update the lock file .../Cargo.lock because --locked was passed to prevent this
```

This error means a `Cargo.toml` changed without a matching `Cargo.lock` update. When you add or bump a dependency on purpose, run cargo once without `--locked` (or run `cargo update -p <crate>`) and commit the updated `Cargo.lock` in the same PR. The `make` targets, CI's clippy and `cargo test` runs, and the `clippy` pre-commit hook all call cargo without `--locked`; the flag is fail-fast protection for your own builds.

### Baked Version Information

`smg --version` (or `-V`) prints the version from `model_gateway/Cargo.toml`. `smg --version-verbose` adds the details the gateway's build script baked in when it last ran: the build time, build mode, and target platform; the git branch, commit, and clean/dirty status of the checkout; and the rustc and cargo versions.

Cargo re-runs that build script only when a declared trigger changes, and by default its only file trigger is `model_gateway/Cargo.toml`. In a reused target directory the baked details therefore go stale: after checking out another commit and rebuilding, `--version-verbose` still reports the first build's commit, branch, and build time. The version number itself never goes stale, because a version bump edits `Cargo.toml`.

When `SMG_VERSION_FOLLOWS_HEAD` is set to any non-empty value, the build script also watches the git files that change when `HEAD` comes to name another commit (worktrees are handled), so the baked details follow the checked-out commit. Setting or clearing the variable itself rebakes on the next build:

```bash
SMG_VERSION_FOLLOWS_HEAD=1 cargo build --locked --bin smg
```

The variable is meant for a local or self-hosted pipeline that builds consecutive commits in one warm target directory; the repository's CI checks out fresh and does not need it. It is off by default on purpose: the watched files include the `HEAD` reflog, which also moves on a `git stash`, a bare `git reset --hard`, and a checkout of the branch you are already on, each of which would recompile the gateway's library, binary, and test targets with no commit change.

Two limits remain even with the variable set. The index and the working tree are not watched, so the clean/dirty status is only as fresh as the last build-script run: editing a file and rebuilding does not flip it to `dirty`. And outside a git checkout (a source archive, for example), the git fields fall back to `unknown`.

### Cargo Features

Features of the `smg` package (`model_gateway/Cargo.toml`):

| Feature | Default | Effect |
|---------|---------|--------|
| `grpc-client` | yes | Marker feature that gates no code; gRPC worker support is always compiled in |
| `jemalloc-stats` | yes | Exports jemalloc allocator gauges: `smg_allocator_allocated_bytes`, `smg_allocator_active_bytes`, `smg_allocator_resident_bytes`, and `smg_allocator_metadata_bytes` |
| `providers` | yes | Umbrella for the three provider features below |
| `provider-openai` | via `providers` | The OpenAI-compatible router, which also serves xAI and custom providers |
| `provider-anthropic` | via `providers` | The Anthropic router |
| `provider-gemini` | via `providers` | The Gemini router |
| `opencv-video` | no | Video decoding through system OpenCV for multimodal requests |
| `mm-rdma` | no | The real NIXL transport for multimodal pixel RDMA; without it the gateway compiles a no-op stub |
| `jemalloc-profiling` | no | Builds jemalloc with heap-profiling support |
| `vendored-openssl` | no | Builds OpenSSL from source instead of linking the system library; `make python-build` uses it for wheels |
| `tokenizers-v1` | no | Encode acceleration only: supported BPE tokenizers encode through the `tokenizers` 1.0 release candidate's pipeline; decoding and streaming are identical in every build. A tokenizer the pipeline declines falls back to the tokenizer crate's direct byte-level encoder, then to `tokenizers` 0.23 — the only encode paths in a build without this feature. CI covers the feature in the tokenizer shard of the `rust-tests` job, which runs the tokenizer crate's tests with it |
| `test-util` | no | Test and benchmark seams for the gateway's out-of-package tests and benches: exposes the library's test-gated helpers and turns on the worker, service-discovery, and Grand Central crates' test support. `smg-gateway-tests` and `smg-test-harness` enable it, and `smg-gateway-benches` forwards it for the benches that require it; production builds never do |

The provider routers live in `crates/external_router` and are compiled per provider (smg-project/smg#2449). IGW mode registers every router the build contains. To build a gateway for self-hosted engines only:

```bash
# Self-hosted engines only: no third-party provider routers
cargo build --locked -p smg --no-default-features --features grpc-client,jemalloc-stats --bin smg

# Self-hosted engines plus Anthropic
cargo build --locked -p smg --no-default-features \
  --features grpc-client,jemalloc-stats,provider-anthropic --bin smg
```

A build without a provider's router refuses that provider. Registering a worker whose traffic needs a missing router returns `400` with the error code `PROVIDER_NOT_COMPILED`, and selecting the router with `--backend` fails at startup. For `--backend anthropic` on a self-hosted-only build:

```text
Anthropic routing is not compiled into this build; rebuild with the `provider-anthropic` Cargo feature
```

CI lints both of these builds in addition to the default one (see [Linting and Formatting](#linting-and-formatting)).

---

## Repository Layout

```text
smg/
├── model_gateway/              # The gateway: package `smg`, binaries `smg` and `amg`
│   ├── src/
│   │   ├── main.rs             # Binary entry; delegates to the library's `smg::main_from_args`
│   │   ├── cli/                # The command line: argument definitions, `main_from_args`, flag value parsers, secrets resolution, and flag-to-config assembly
│   │   ├── lib.rs              # Library root
│   │   ├── server.rs           # Startup and its phases, the route table, listeners, graceful shutdown
│   │   ├── server/             # Listener limits and TLS; health.rs: liveness and readiness
│   │   ├── app_context.rs      # Shared application state
│   │   ├── admin/              # Control-plane documents and the management endpoints' extractors
│   │   ├── config/             # RouterConfig types, builder, and validation
│   │   ├── routers/            # HTTP, gRPC and ZMQ, PD, and external-provider routing
│   │   ├── policies/           # Load-balancing policies and the KV index the cache-aware policy reads
│   │   ├── discovery_host.rs   # The gateway as the host of worker discovery (crates/service_discovery)
│   │   ├── mesh/               # HA mesh adapters and router-peer discovery (crates/mesh does the gossip)
│   │   ├── middleware/         # Auth, request IDs, concurrency limits, admission scheduler, tenant resolution
│   │   ├── rate_limit/         # Per-tenant token and request rate limiting
│   │   ├── endpoints/          # Non-inference endpoints: models, tokenize, parse, conversations, responses
│   │   ├── workflow/           # Registration workflows for workers, tokenizers, MCP servers, WASM modules
│   │   ├── observability/      # Logging, metrics, and tracing
│   │   ├── wasm/               # WASM plugin support
│   │   ├── tenant/             # Tenant identity, keys, and per-request metadata
│   │   ├── secrets.rs          # Reload of the serving, tenant, and control-plane key files at runtime
│   │   ├── rl_adapter.rs       # Glue to the RL control plane (crates/rl)
│   │   └── version.rs          # Version information
│   ├── test_harness/           # smg-test-harness: mock workers, app builders, and launch helpers for the integration tests
│   ├── tests/unit/             # Unit tests moved out of src/; a source file declares its moved tests with a #[cfg(test)] #[path] pointer
│   ├── integration/            # smg-gateway-tests: the gateway's integration tests
│   └── benches/                # smg-gateway-benches: the gateway's Criterion benchmarks
├── crates/                     # Library crates (directory: package name)
│   ├── auth/                   # smg-auth: control-plane authentication and authorization
│   ├── data_connector/         # data-connector: conversation and response storage backends
│   ├── engine_servicer/        # engine-servicer: Rust gRPC servicers for each engine's own proto, reaching the engine over same-host ZMQ
│   ├── engine_zmq_adapter/     # engine-zmq-adapter: translates each engine's gRPC proto to the same-host ZMQ engine wire
│   ├── engine_zmq_client/      # engine-zmq-client: ZMQ transport for same-host engine connections
│   ├── external_router/        # smg-external-router: third-party provider routers
│   ├── gateway_e2e/            # gateway-e2e: behaviour cells and policy-document cases — the real gateway in front of mock workers (the gateway-cells job)
│   ├── gateway_perf/           # gateway-perf: the gateway's cost per request, base against head, on a CPU mock bed (the perf-* make targets)
│   ├── grand_central/          # smg-grand-central: Grand Central, the routing policy engine (filter, score, and pick stages under one versioned spec) and its standalone controller binary
│   ├── grpc_client/            # smg-grpc-client: engine gRPC clients, .proto files, and the Python proto package
│   ├── kv_index/               # kv-index: radix trees for cache-aware routing
│   ├── mcp/                    # smg-mcp: Model Context Protocol client
│   ├── mesh/                   # smg-mesh: HA mesh gossip and state synchronization
│   ├── mm_rdma/                # smg-mm-rdma: multimodal pixel RDMA (NIXL) transport
│   ├── mock_worker/            # mock-worker: mock HTTP, gRPC, and ZMQ workers for local and scale testing
│   ├── multimodal/             # llm-multimodal: image, video, and audio preprocessing
│   ├── protocols/              # openai-protocol: OpenAI-compatible API types
│   ├── reasoning_parser/       # reasoning-parser: reasoning output extraction
│   ├── response_template/      # smg-response-template: Rust port of the transformers response-template parser
│   ├── rl/                     # smg-rl: RL control plane
│   ├── service_discovery/      # smg-service-discovery: worker discovery providers (Kubernetes, file, Slurm, Consul) and their reconciler
│   ├── symphony/               # smg-symphony: parses model output into content, reasoning, and tool-call events
│   ├── tokenizer/              # llm-tokenizer: tokenizers, caching, and chat templates
│   ├── tool_parser/            # tool-parser: tool-call parsing
│   ├── wasm/                   # smg-wasm: WebAssembly runtime for plugins
│   ├── worker/                 # smg-worker: the worker domain — identity, registry, health, load monitoring, job queue, KV event subscriptions
│   └── workflow/               # wfaas: workflow engine for multi-step operations
├── bindings/
│   └── python/                 # PyPI package `smg`: `smg launch` / `smg serve` and the Rust extension
├── clients/
│   ├── rust/                   # smg-client: Rust HTTP client
│   ├── python/                 # smg-client: Python client (types generated from OpenAPI)
│   ├── java/                   # Generated Java types
│   └── openapi-gen/            # Generates the OpenAPI spec from the protocol types
├── grpc_servicer/              # smg-grpc-servicer: Python gRPC servicers for vLLM, SGLang, TokenSpeed, MLX
├── e2e_test/                   # End-to-end tests (pytest) against real engines or the mock worker
├── deploy/helm/smg/            # Helm chart
├── docker/                     # Dockerfiles for the gateway, engine, and Grand Central controller images
├── examples/                   # RL, Grand Central, and WASM plugin examples
├── scripts/                    # Dev and CI scripts (e2e-test.sh, install_opencv.sh, ci_*.sh, ...)
├── Cargo.toml                  # Workspace manifest and shared lints
├── Cargo.lock                  # Committed lockfile
├── rust-toolchain.toml         # Pinned Rust toolchain and components
├── clippy.toml, rustfmt.toml   # Rust lint and format configuration
├── ruff.toml, mypy.ini         # Python lint configuration
└── Makefile                    # Development shortcuts (make help)
```

The documentation is not part of this tree: it lives in [smg-project/smg-docs](https://github.com/smg-project/smg-docs) and is published at [lightseek.org/smg](https://lightseek.org/smg).

---

## Running Locally

You don't need a GPU to exercise the gateway: `crates/mock_worker` serves canned responses on the same HTTP surface the engines expose.

```bash
# Terminal 1: two mock HTTP workers on 127.0.0.1:9000 and 127.0.0.1:9001
cargo run --locked -p mock-worker -- --http-count 2

# Terminal 2: the gateway, round-robin across them
cargo run --locked --bin smg -- launch \
  --worker-urls http://127.0.0.1:9000 http://127.0.0.1:9001 \
  --policy round_robin --log-level debug

# Terminal 3: a request
curl http://127.0.0.1:30000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "mock-model", "messages": [{"role": "user", "content": "Hello"}]}'
```

The gateway listens on port `30000` and serves Prometheus metrics on port `29000` by default. The mock worker also has gRPC and ZMQ modes and a realistic engine simulator (`--engine realistic`) that exercises load- and cache-aware routing; see `crates/mock_worker/README.md`.

---

## Linting and Formatting

### Rust

```bash
# Format (nightly, because rustfmt.toml uses unstable options)
cargo +nightly fmt --all

# Check formatting without changing files, as CI does
cargo +nightly fmt --all -- --check

# Lint the way CI and the pre-commit hook do
cargo clippy --all-targets --all-features -- -D warnings

# Apply clippy's machine-applicable fixes, then re-run the lint above
cargo clippy --all-targets --all-features --fix --allow-dirty
```

After clippy, the same CI job, `rust-lint (all-features)`, builds the workspace's public documentation with rustdoc warnings as errors, so a dangling or private intra-doc link — for example, one left behind by a moved or renamed item — fails the pull request:

```bash
RUSTDOCFLAGS='-D warnings' cargo doc --workspace --no-deps --all-features
```

CI also lints two reduced builds, so code that only one provider router uses cannot hide behind the default feature set. Each leg lints the `smg-gateway-tests` integration-test package and the `smg-gateway-benches` benchmark package too; their features mirror the gateway's, so the `smg-gateway-tests/*` and `smg-gateway-benches/*` spellings select the same reduced set for the test and benchmark code:

```bash
# Self-hosted-only build (no provider routers)
cargo clippy -p smg -p smg-gateway-tests -p smg-gateway-benches -p smg-external-router \
  --no-default-features \
  --features smg/grpc-client,smg/jemalloc-stats,smg-gateway-tests/grpc-client,smg-gateway-tests/jemalloc-stats,smg-gateway-benches/grpc-client,smg-gateway-benches/jemalloc-stats \
  --all-targets -- -D warnings

# Anthropic-only build
cargo clippy -p smg -p smg-gateway-tests -p smg-gateway-benches -p smg-external-router \
  --no-default-features \
  --features smg/grpc-client,smg/jemalloc-stats,smg/provider-anthropic,smg-gateway-tests/grpc-client,smg-gateway-tests/jemalloc-stats,smg-gateway-tests/provider-anthropic,smg-gateway-benches/grpc-client,smg-gateway-benches/jemalloc-stats,smg-gateway-benches/provider-anthropic \
  --all-targets -- -D warnings
```

Clippy runs with `-D warnings`, so every workspace lint set to `warn` fails CI too; see [Code Style](code-style.md#linting).

!!! note "`--all-features` needs OpenCV and libclang"
    `--all-features` turns on `opencv-video`, which links system OpenCV, and `mm-rdma`, whose NIXL bindings are generated with bindgen; both need libclang at build time. `make opencv-deps` runs `scripts/install_opencv.sh`, which installs `opencv` and `pkg-config` with Homebrew on macOS (libclang comes with the Xcode Command Line Tools), or `clang`, `libclang-dev`, `cmake`, `ninja-build`, `pkg-config`, and `libopencv-dev` with apt on Debian/Ubuntu. To run these checks without them, drop `--all-features`:

    ```bash
    cargo clippy --workspace --all-targets -- -D warnings
    RUSTDOCFLAGS='-D warnings' cargo doc --workspace --no-deps
    ```

### Python

Python code in `e2e_test/`, `bindings/python/`, and `scripts/` is linted and formatted with [ruff](https://docs.astral.sh/ruff/); `e2e_test/` and `bindings/python/` are also type-checked with [mypy](https://mypy-lang.org/). CI's `python-lint` job runs:

```bash
ruff check e2e_test/ bindings/python/ scripts/
ruff format --check e2e_test/ bindings/python/ scripts/
mypy e2e_test/ --config-file mypy.ini
mypy bindings/python/ --config-file mypy.ini
```

`ruff check --fix` and `ruff format` (without `--check`) apply the fixes. The configuration lives in `ruff.toml` and `mypy.ini` at the repository root. The pre-commit hooks run ruff on every commit; mypy runs only in CI or by hand.

---

## DCO Sign-Off

Every commit needs a `Signed-off-by` line certifying the [Developer Certificate of Origin](https://developercertificate.org/):

```bash
git commit -s -m "feat(policies): add a weighted policy"
```

`-s` appends `Signed-off-by: Your Name <you@example.com>` from your git `user.name` and `user.email`. The `dco-check` hook rejects a commit whose sign-off does not exactly match your git config, and the required `DCO` check rejects a PR with unsigned commits. To sign off commits you already made:

```bash
git rebase HEAD~N --signoff   # N = the number of commits to sign
git push --force-with-lease
```

---

## Testing

### Rust Unit and Integration Tests

The gateway's unit tests compile into the `smg` library and are moving from inline `#[cfg(test)] mod tests` blocks under `src/` to files under `model_gateway/tests/unit/`, one folder at a time; `model_gateway/tests/unit/MOVING.md` marks the move, and the `unit-test-layout` pre-commit hook (`scripts/check_unit_test_layout.py`) checks the layout. A moved test module is a file under `tests/unit/` that its source file declares with a test-gated `#[path]` pointer; a source file whose tests have not moved yet still holds its inline block. New and moved unit tests go under `tests/unit/`, not under `src/`.

Integration tests are the `smg-gateway-tests` package in `model_gateway/integration/`: each top-level `.rs` file in `model_gateway/integration/tests/` is a separate test binary, and a binary named for a subdirectory — `routing_tests.rs` for `tests/routing/`, `api_tests.rs` for `tests/api/`, and so on — pulls that subdirectory's test files in. The helpers the test binaries share — mock workers, app builders, launch helpers — are the `smg-test-harness` crate in `model_gateway/test_harness/`, which test binaries import as `common`.

```bash
# Everything (what `make test` runs; CI splits the same suite into
# shards — see CI Test Shards below)
cargo test

# The gateway's unit tests only
cargo test --locked -p smg --lib

# One integration test binary: integration/tests/routing_tests.rs and integration/tests/routing/
cargo test --locked -p smg-gateway-tests --test routing_tests

# The gateway's tests whose names contain a string, with their output shown
cargo test --locked -p smg -p smg-gateway-tests round_robin -- --nocapture
```

For a unit test, the source file ends with the pointer that declares its test module:

```rust
// model_gateway/src/policies/round_robin.rs
#[cfg(test)]
#[path = "../../tests/unit/policies/round_robin/tests.rs"]
mod tests;
```

and the tests live in that file, where `super::*` is the module under test — from `model_gateway/tests/unit/policies/round_robin/tests.rs` (abridged):

```rust
use super::*;
use crate::policies::test_support::make_workers;

#[test]
fn test_round_robin_selection() {
    let policy = RoundRobinPolicy::new();
    let workers = make_workers(&["http://w1:8000", "http://w2:8000", "http://w3:8000"]);

    let info = SelectWorkerInfo::default();
    assert_eq!(policy.select_worker(&workers, &info), Some(0));
    assert_eq!(policy.select_worker(&workers, &info), Some(1));
    assert_eq!(policy.select_worker(&workers, &info), Some(2));
    assert_eq!(policy.select_worker(&workers, &info), Some(0));
}
```

An integration test drives the full router against in-process mock workers, from `model_gateway/integration/tests/routing/load_balancing_test.rs` (abridged):

```rust
use crate::common::{AppTestContext, TestRouterConfig, TestWorkerConfig};

#[tokio::test]
async fn test_round_robin_distribution() {
    let config = TestRouterConfig::round_robin(3100);
    let ctx =
        AppTestContext::new_with_config(config, TestWorkerConfig::healthy_workers(19001, 3))
            .await;

    let app = ctx.create_app();
    // ... send 30 POST /generate requests through `app` and count the 200s ...

    assert_eq!(
        success_count, num_requests,
        "All requests should succeed with round robin"
    );

    ctx.shutdown().await;
}
```

These tests bind fixed local ports for their mock workers (this one uses 19001 to 19003; the router itself runs in-process through `app`), so run one test process at a time on a machine.

### CI Test Shards

CI's `rust-tests` job runs the Rust tests as shards: one job per shard, each testing a group of workspace crates with a common dependency closure. The shard table and each shard's exact `cargo` invocations live in `scripts/ci_rust_tests.sh`, and CI calls that script, so running it locally runs the same commands as the CI job. The `detect-changes` job computes the shard matrix per pull request: a shard runs only when the pull request touches a path that can change what it tests, while scheduled runs, pushes to `main` or a release branch, and manual dispatches run every shard.

```bash
# The shard table: shard, path filter, extra setup, test step timeout (minutes)
bash scripts/ci_rust_tests.sh list

# One shard's cargo invocations, one per line
bash scripts/ci_rust_tests.sh commands tokenizer

# Compile a shard's tests, then run them (with cargo test)
bash scripts/ci_rust_tests.sh build tokenizer
bash scripts/ci_rust_tests.sh run tokenizer

# Run a shard as CI runs it when nextest is available: SMG_CI_NEXTEST=1
# switches the multi-binary invocations to cargo-nextest
SMG_CI_NEXTEST=1 bash scripts/ci_rust_tests.sh run tokenizer
```

Shards whose setup column lists `nextest` run their multi-binary test invocations with [cargo-nextest](https://nexte.st/) instead of `cargo test`: nextest schedules the tests of all the invocation's binaries together under one thread limit, and `.config/nextest.toml` makes the tests that pick local ports run alone and the ones that share tokenizer cache files run one at a time. Not every invocation runs under nextest: doctests always run under `cargo test` (nextest does not run them), as does an invocation that runs a single test binary or passes arguments to the test binary.

CI sets `SMG_CI_NEXTEST=1` only after it installs cargo-nextest, so a runner that cannot download the pinned binary — or has none for its architecture — falls back to `cargo test` and still runs the same tests. Locally the variable is the same switch: set it only where cargo-nextest is installed.

The setup column also names the tools and fixtures CI sets up before a shard runs; without them, the tests that need them skip or fail. The exception is `policy-import`, which marks a CI-only check and needs no local setup. The sections below describe the local setup for the [Postgres database](#postgres-storage-tests) and the [WASM fixtures](#wasm-fixtures).

### Postgres Storage Tests

The Postgres backend tests are `#[ignore]`d because they need a live database. CI runs them against a shared instance; locally:

```bash
docker run -d -e POSTGRES_PASSWORD=test -e POSTGRES_DB=smg_test -p 5432:5432 postgres:16
DATA_CONNECTOR_TEST_POSTGRES_URL=postgres://postgres:test@localhost:5432/smg_test \
  cargo test --locked -p data-connector --test postgres_integration -- --ignored --test-threads=1
```

`--test-threads=1` matters: each test runs schema migrations against the same fresh database.

### WASM Fixtures

The storage-hook tests in `crates/wasm/tests/` skip silently unless their guest fixture is built. CI builds the fixtures first; locally:

```bash
bash crates/wasm/tests/fixtures/build_fixtures.sh   # adds the wasm32-wasip2 target if missing
cargo test --locked -p smg-wasm
```

### Bellwether Fixture Tests

The tests named `bellwether_*` in `crates/tokenizer/tests/`, `crates/symphony/tests/`, and `model_gateway/integration/tests/` compare the tokenizer's encode and incremental decode, Symphony's output parsers, and the gateway's chat-template rendering with reference fixtures recorded by [bellwether](https://github.com/smg-project/bellwether): for each model at a pinned Hugging Face revision, what the checkpoint's own template and tokenizer produce. The tests are opt-in: without the `BELLWETHER_FIXTURES` environment variable each one prints a skip notice and passes, so a plain `cargo test` never exercises them.

The same tree also holds an oracle for the response-template crate: its `patterns/` directory records what Python's `regex` module gives for the patterns that public response templates write, and tests in the crate's unit-test target and its `layout` integration test check the crate's lowering to Symphony against those recordings. The tests that read the oracle skip with a notice when `BELLWETHER_FIXTURES` is unset, like the `bellwether_*` tests.

CI runs all of these tests in the `Bellwether Fixtures` workflow when a PR touches the code they cover — `crates/protocols/`, `crates/worker/`, `crates/tokenizer/`, `crates/symphony/`, `crates/response_template/`, `model_gateway/src/routers/grpc/`, or the `bellwether_*` test files — or `Cargo.toml`, `Cargo.lock`, or the fixture pin. The fixtures come from the bellwether commit in `.github/versions/bellwether.ref`; a PR that changes that hash runs against the new fixtures.

To reproduce the lane locally, check out bellwether at the pinned commit and unpack the fixture tree with [uv](https://docs.astral.sh/uv/); bellwether is public, so no token is needed. The unpack step fetches the compressed sets through [Git LFS](https://git-lfs.com/), so install `git-lfs` and run `git lfs install` once first.

CI runs the `bellwether_*` tests with the default feature set, the one production builds ship, so the recorded prompts check the encode path a default build uses; run them the same way. The opt-in `tokenizers-v1` encode pipeline is covered separately, by the tokenizer shard of the `rust-tests` job (see [Cargo Features](#cargo-features)).

CI also sets `SOURCE_DATE_EPOCH` for the test step: some of the recorded templates write the day of the render into the prompt with `strftime_now`, so their reference prompts carry the day they were recorded. With the variable set (seconds since the Unix epoch), the gateway renders that instant instead of today — it reads the variable once, at the first render — so the comparison does not depend on the day the tests run. The value is noon UTC of the day the pinned fixtures' dated references were recorded, and it moves with the fixture pin; the current value is in the test step of `.github/workflows/bellwether-fixtures.yml`. `strftime_now` formats the instant in the machine's local time, and noon UTC falls on the recorded day in any zone west of UTC+12; in a zone at or past UTC+12, set `TZ=UTC` as well.

```bash
# Check out bellwether at the commit CI pins. GIT_LFS_SKIP_SMUDGE keeps the
# clone from downloading the compressed sets; the unpack step fetches just
# the ones it writes
export GIT_LFS_SKIP_SMUDGE=1
git clone https://github.com/smg-project/bellwether.git .bellwether
git -C .bellwether checkout "$(cat .github/versions/bellwether.ref)"

# Unpack the fixture tree into the plain JSON Lines the tests read, with
# CI's flags: --plain writes the hand-written sets, and --sample-sets 3500
# adds one benchmark set in 3,500, picked by a hash of the set's own id,
# so every run of the same pin writes the same sets. Without the flags
# the whole tree unpacks: hundreds of GB of benchmark sets
uv run --locked --project .bellwether bellwether unpack \
  --fixtures .bellwether/fixtures --out .bellwether/fixtures-plain \
  --plain --sample-sets 3500

# Point the tests at the unpacked tree, and pin the render day to the one
# the pinned fixtures' dated references carry (CI's value; see above)
export BELLWETHER_FIXTURES=$PWD/.bellwether/fixtures-plain
export SOURCE_DATE_EPOCH=1791979200   # 2026-10-14 12:00 UTC

# Run every bellwether_* test against the unpacked tree
cargo test --locked -p llm-tokenizer -p smg-gateway-tests -p smg-symphony \
  --test 'bellwether_*' -- --nocapture

# Run the response-template targets CI runs beside the bellwether_* tests:
# the crate's unit tests and its layout test
cargo test --locked -p smg-response-template --features symphony \
  --lib --test layout -- --nocapture
```

Keep the three packages in one `cargo test` invocation, as CI does, so every `bellwether_*` target builds with the same features. The response-template targets run in a separate invocation, as in CI: the crate builds with its own `symphony` feature, which compiles the lowering the oracle tests check.

On the first run the tests download each model's tokenizer files from Hugging Face into the gitignored `.tokenizer_cache/bellwether/`.

Pointing `BELLWETHER_FIXTURES` at bellwether's raw `fixtures/` directory fails the run: its benchmark sets are compressed, and the tests read the unpacked tree only.

### Python Bindings

The Python package in `bindings/python` wraps the gateway (`smg launch`, `smg serve`). Build it into a virtualenv and run its unit tests:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install maturin pytest
make python-dev          # maturin develop: a debug build of bindings/python

cd bindings/python
pytest -q tests
```

CI runs the same tests against the wheel it builds and requires 80% coverage (`--cov=smg --cov-fail-under=80`). `make python-test` is a different suite: it runs the e2e tests in `e2e_test/` (see [End-to-End Tests](#end-to-end-tests)). The Python gRPC servicers in `grpc_servicer/` have their own tests (CI runs `pytest -q grpc_servicer/tests -rs`) and development notes in `grpc_servicer/DEVELOPMENT.md`.

### End-to-End Tests

The harness in `e2e_test/` starts inference engines and the gateway, then drives them with the OpenAI SDK and `smg-client`. On a real engine it needs GPUs, the engine under test installed in the same environment (CI uses `scripts/ci_install_<engine>.sh`), and the model weights; the mock runtime below needs none of the three.

```bash
# One-time setup, in the virtualenv that has the engine installed
make python-dev                       # the harness launches `python3 -m smg.launch_router`
make generate-python-types            # generate the smg_client types (uses uvx)
bash scripts/ci_install_e2e_deps.sh   # pip install e2e_test/ and clients/python/

# One suite, on vLLM, 1-GPU tests only
E2E_RUNTIME=vllm E2E_ENGINE=vllm E2E_GPU_TIER=1 ROUTER_LOCAL_MODEL_PATH=$HOME/models \
  pytest e2e_test/chat_completions -s -vv
```

`E2E_RUNTIME=mock` runs the tests marked for the mock engine on the scripted mock worker (`crates/mock_worker`) instead of a real engine: the test states the model's answer before it sends the request (the `mock_answers` fixture, a no-op on a real engine), and the gateway's tokenization, wire protocol, decoding, and parsing run against the mock worker on CPU.

The mock runtime needs only each model's tokenizer and configuration JSON files under `ROUTER_LOCAL_MODEL_PATH/<model id>`. The mock-marked classes' models live in ungated Hugging Face repositories, so `hf download <model id> --include '*.json' --local-dir <path>/<model id>` fetches the files without a token. Leave `E2E_GPU_TIER` unset to run every mock-marked class, including those marked for multi-GPU tiers:

```bash
# The mock-marked chat tests, on CPU, no engine or weights
cargo build --locked -p mock-worker --bin mock-worker
E2E_RUNTIME=mock E2E_ENGINE=mock MOCK_WORKER_BIN=target/debug/mock-worker \
  ROUTER_LOCAL_MODEL_PATH=$HOME/models pytest e2e_test/chat_completions -s -vv
```

`scripts/e2e-test.sh <suite>` wraps pytest with two reruns per failure for the `router`, `chat`, `responses`, `embeddings`, `realtime`, and `benchmarks` suites; without an argument it runs the router, embeddings, chat, and responses suites.

| Variable | Effect |
|----------|--------|
| `E2E_RUNTIME` | Engine for local workers: `sglang` (default), `vllm`, `trtllm`, `tokenspeed`, `mlx` (Apple silicon), or `mock` (the scripted mock worker, CPU only) |
| `E2E_ENGINE` | Keep only the tests marked for this engine |
| `E2E_GPU_TIER` | Keep only the tests for this GPU count (`1`, `2`, `4`, ...); unmarked tests count as 1 |
| `E2E_CONNECTION_MODE` | Run the local cases over `http`, `grpc`, or `zmq`; PD and EPD cases keep their own transport |
| `E2E_MOCK_WIRE` | The scheduler protocol the mock runtime's gRPC workers serve: `tokenspeed` (the mock's default), `vllm`, or `sglang`; a class that pins its own wire keeps it |
| `ROUTER_LOCAL_MODEL_PATH` | Directory of downloaded models, laid out as `<path>/<org>/<model>`; a missing model falls back to its Hugging Face ID |
| `SHOW_ROUTER_LOGS`, `SHOW_WORKER_LOGS` | Set to `1` to stream gateway or worker logs |

The harness also has CPU-only unit tests of its own:

```bash
pip install ./e2e_test
PYTHONPATH=e2e_test pytest -q --noconftest e2e_test/infra e2e_test/fixtures
```

On a pull request, CI runs each GPU and third-party-provider lane only when the files it covers change; the `e2e-cpu-mock` lane skips only when the pull request is documentation-only. A scheduled run on `main` (every 6 hours), a push to `release/**`, and a manual dispatch all run every lane of the matrix:

| GPUs | Lanes (engines) |
|------|-----------------|
| None (CPU) | Classes marked for the mock engine in the chat, completions, router, and Responses suites, on the scripted mock worker (`e2e-cpu-mock`) |
| 1 | Chat (SGLang, vLLM, TensorRT-LLM, TokenSpeed); chat on the deprecated Python gRPC servicer (SGLang, vLLM); chat over ZMQ (vLLM, TokenSpeed, SGLang); worker-side multimodal processing (vLLM); completions and embeddings (SGLang, vLLM); realtime (vLLM); router suite (SGLang, vLLM); Responses API (SGLang) |
| 2 | PD disaggregation (SGLang, vLLM with NIXL or Mooncake, TokenSpeed); PD multimodal (vLLM); ZMQ data-parallel chat (vLLM, TokenSpeed) |
| 4 | Chat (SGLang, vLLM, TensorRT-LLM); router suite (SGLang); EPD multimodal (TokenSpeed); PD topologies (SGLang, vLLM, TokenSpeed) |
| Other | Third-party provider lanes on CPU runners (Anthropic Messages, OpenAI Responses and Realtime, xAI Responses); Kubernetes discovery on a kind cluster and MLX on Apple silicon, in separate workflows with triggers of their own |

The exception to a push's full run is a version-bump push, one that changes nothing but version strings: it runs the CPU lanes alone and inherits the GPU lanes from the tip it replaced, provided that tip has a passed push, schedule, or dispatch run of the matrix. A pull request's run does not qualify, because it can pass with the GPU lanes skipped; without a qualifying run, the push runs every lane.

### Gateway Behaviour Cells

`crates/gateway_e2e` checks what a policy spec makes the gateway do: which worker serves a request, what is refused, what waits. Each behaviour cell starts the real gateway binary in front of mock workers under a small policy spec, sends scripted traffic, and holds every answer against what the cell expects — on CPU, with no engine and no model files. The crate's `documents/` cases check policy files, controller refusals, and the policies that routing flags produce; refusal and print-only cases need no worker or traffic.

CI runs the documents cases and the behaviour cells in the `gateway-cells` job of the `PR Test (SMG)` workflow. On a pull request the job runs when a crate, the gateway, the Rust build setup, or its own CI script changes, or when the pull request carries the `ci:full` label; every scheduled run, release push, and manual dispatch runs it too. The job builds the gateway, the mock worker, the Grand Central controller, and the harness, then runs the documents cases followed by the behaviour cells.

On a pull request a failed documents case or a failed cell fails the job, and `finish` counts its result, so the failure blocks the merge. Outside a pull request a failed case or cell leaves the job green, reported by a warning annotation, the job summary, and the uploaded run folder; any other failure, such as a run that could not be made, fails the job on every event.

In the `Run the cells` step's log, a failed cell prints one line for each expectation that did not hold and one for each finding of the rules every cell keeps, and a failed documents case prints one line saying why it failed. The job summary names the failed cases and cells. On a failure, the run folder is uploaded as the `gateway-e2e-run` artifact: each cell's folder there holds each program's log, the spec the gateway ran, and what the cell saw, and the documents cases' outputs sit under `documents/`.

The harness runs on Unix only. To reproduce a failure locally, build the four binaries the job builds and run the harness; `gateway-e2e` finds `smg`, `mock-worker`, and `smg-grand-central` beside itself:

```bash
cargo build --locked -p smg -p mock-worker -p gateway-e2e \
  --bin smg --bin mock-worker --bin gateway-e2e
cargo build --locked -p smg-grand-central --features controller,discovery \
  --bin smg-grand-central

./target/debug/gateway-e2e documents      # the policy-document and routing-flag cases
./target/debug/gateway-e2e run            # every behaviour cell
./target/debug/gateway-e2e run plans/single-least-load   # the cells named
./target/debug/gateway-e2e list           # list the cells, each with what it shows
```

Both `documents` and `run` take case or cell names to run a subset, print the location of the run folder when a run fails, and exit 0 when everything passed and 1 when a case or cell failed. Any other failure — a run that could not be made, a stopping signal, or for `run` a bed cleanup that failed — exits with another code, even when a case or cell failed too. `--out DIR` names the run folder and keeps it whatever the outcome; `documents` needs it new or empty, while `run` writes over what its earlier run left there. `crates/gateway_e2e/README.md` describes the cell format and the harness's guarantees, and `crates/gateway_e2e/docs/documents.md` the documents cases.

### Benchmarks

The gateway's Criterion benchmarks live in the bench-only `smg-gateway-benches` package in `model_gateway/benches/`; several crates, such as `crates/kv_index` and `crates/multimodal`, have benches of their own. Run a gateway bench by name, passing `-p smg-gateway-benches`:

```bash
cargo bench --locked -p smg-gateway-benches --bench manual_policy_benchmark

# Benches built on the gateway's test seams require the package's test-util feature
cargo bench --locked -p smg-gateway-benches --features test-util --bench stream_state_machines
```

Two heavier benches require an opt-in feature of their own: `kv_index_decision` needs `--features kv-index-bench` and `decision_paths` needs `--features decision-paths-bench`. Each opt-in feature includes `test-util`, so no other feature is needed.

When a PR touches benchmarked code, the matching `benchmark-*` workflow gates it: it builds the benchmark from the PR and from its base branch, runs the two binaries interleaved on the same runner, compares their results id by id through `scripts/bench_gate.py` against the thresholds in `.github/bench-gates/`, and fails when a benchmark regresses past its threshold. There is no separate tool-parser benchmark; a change under `crates/tool_parser/src/` triggers the stream-state-machines workflow, whose benchmarks exercise the gateway's per-token stream paths, parsers included.

One gating `benchmark-*` workflow uses a harness of its own instead of `bench_gate.py`: `benchmark-grand-central-perf` measures what one Grand Central decision costs, base against head — every pull-request cell of `crates/grand_central_perf/cells.toml` at every pool size (8, 64, and 512 workers), with instructions counted under valgrind because the hosted runner has no hardware counter. It runs on a PR that touches Grand Central's code or benches, the KV index, the `grand_central_perf` harness or the `gateway_perf` library it builds on, one of those crates' manifests, the workspace manifest, or the lockfile.

The workflow fails when allocation calls per decision regress past their 1% gate on any cell, when valgrind-counted instructions per decision regress past their 1% gate on any cell but the nine unsteady clock and queue ones (`eviction`, `ticket`, `scheduler-pass`, `rate-limit-refused`, and the five `turn-` cells), when a gated cell disappears from the head, when a cell's instructions grow across pool sizes past its bound, or when the head build fails the layout check, which counts twelve cheap cells with and without strings planted outside the decision path and fails a cell whose count moves with them. The thresholds are `crates/grand_central_perf/gates.toml`'s and `growth.toml`'s, and a cell over an instruction gate or growth bound is re-counted in a second repeat before it fails. Memory and time are reported and never fail.

Each run writes the failure, summary, scaling, numbers, and gate pages to the step summary and uploads those pages, the raw results (`cells.json`, `head-cells.json`, `results.json`, `results.txt`), and the run's log as a 30-day artifact; a run on a pull request from the repository's own branches also posts a comment, updated in place, holding the failure and summary pages with the cell-by-cell numbers page collapsed beneath them where the comment limit allows. A run that could not measure fails the job and says it is no verdict on the PR's cost.

To reproduce it locally, build both sides and run the harness:

```bash
cargo run --release -p grand-central-perf -- build             # the head's bench programs
cargo run --release -p grand-central-perf -- base origin/main  # the base's
cargo run --release -p grand-central-perf -- run               # the pull-request cells at every pool size
```

A plain `run` is stricter than CI's: it fails on every gated metric, memory included, and on a missed speed bar (`bars.toml`, whose times want a quiet machine); CI's run reads no speed bar and fails only on the allocation-call and instruction gates. The growth bounds apply to both. A plain `run` counts instructions with `perf stat`, and none on a machine without a hardware counter; pass `--counters valgrind` for the figure CI gates. `crates/grand_central_perf/README.md` describes the cells, the metrics, the thresholds, and the run's switches.

Gateway-perf is the one advisory `benchmark-*` workflow: instead of gating, it measures the gateway's per-request cost (allocations, RSS, CPU time) on the CPU mock bed of `crates/gateway_perf` (described below) and reports its table in the step summary, as a pull-request comment, and as an artifact; it never fails on a regression.

The GPU `benchmarks` job (`e2e_test/benchmarks`, driven by genai-bench) runs only when started by hand: no push, pull request, label, or schedule triggers it. To get its numbers, dispatch the `PR Test (SMG)` workflow with its `benchmarks` input set — from the Actions tab, or with `gh workflow run pr-test-rust.yml --ref <branch> -f benchmarks=true`. The manual run measures whatever the ref holds: even a documentation-only or version-only change gets real numbers. A later push does not cancel the run. The job is advisory: a missed performance threshold is reported as a warning annotation and in the run's step summary, never as a failure; the results are still uploaded as an artifact and summarized.

When the repository variables `SMG_RUN_AMD_LEGS` and `SMG_RUN_AMD_PR_BENCHMARK` are set to `true`, the same dispatch also runs an advisory AMD slice of the suite — the regular HTTP/gRPC benchmark — on a 4-GPU MI300x runner.

To measure what a gateway change costs or saves per request — on CPU alone, with no GPU and no engine — `crates/gateway_perf` (the `perf-*` make targets) runs an A/B bed that compares a base revision with your working tree: one release-build gateway in front of mock engines that answer from a script, loaded by an open-loop client. Run `make perf-base` once to build the base gateway (`origin/main`, or `PERF_BASE_REV=<rev>`), then `make perf-alloc` (allocation calls and KiB requested per request, which don't move with machine load) and `make perf-cpu` (instructions and cycles per request where `perf stat` can count them, and CPU time per request always). Each run prints a Numbers table ready for a pull-request body; `make perf-report PERF_OUT=target/gateway-perf/<stamp>/<target>` reprints it.

`make perf-mem` watches RSS growth across request windows on one gateway per side (base against head), `make perf-live` ramps the offered rate to find the capacity under SLO flags, and `make perf-bed` smoke-tests the bed. `PERF_PATHS` selects the request paths to measure (one cell per path), `PERF_REQUESTS` sets the requests per cell (`perf-mem` takes `PERF_MEM_PATHS` and `PERF_MEM_REQUESTS` instead), `PERF_REPEATS` sets the interleaved repeats per side on `perf-cpu` and `perf-alloc`, and `PERF_GATES` names a threshold file for a verdict column. `crates/gateway_perf/README.md` describes the available request paths and engine fleets and how to read the numbers.

---

## Adding a New Feature

### Example: Adding a Routing Policy

Routing policies implement the `LoadBalancingPolicy` trait from `model_gateway/src/policies/mod.rs`. A new policy touches these files:

| Step | File | Change |
|------|------|--------|
| 1 | `model_gateway/src/policies/<name>.rs` | Implement `LoadBalancingPolicy`, with unit tests in `model_gateway/tests/unit/policies/<name>/tests.rs`, declared by a `#[path]` pointer (see [Rust Unit and Integration Tests](#rust-unit-and-integration-tests)) |
| 2 | `model_gateway/src/policies/mod.rs` | `mod <name>;` and a `pub use` |
| 3 | `model_gateway/src/config/types.rs` | A `PolicyConfig` variant with its serialized name and options |
| 4 | `model_gateway/src/policies/factory.rs` | Construct it in `PolicyFactory::create_from_config` and `create_by_name` |
| 5 | `model_gateway/src/cli/mod.rs` | Add the name to the `--policy` value list (and to `--prefill-policy`/`--decode-policy` if it applies to PD) |
| 6 | `model_gateway/src/cli/configure.rs` | Map it in `parse_policy` |
| 7 | `bindings/python/src/lib.rs`, `bindings/python/src/smg/router.py`, `bindings/python/src/smg/router_args.py` | Mirror it in `PolicyType` and its config conversion, the `policy_from_str` map, and the CLI choices, then run `make python-dev` |
| 8 | `model_gateway/integration/tests/routing/` | An integration test through the router |
| 9 | smg-docs | The [configuration reference](../reference/configuration.md) and [load balancing](../concepts/routing/load-balancing.md) pages |

The trait requires `select_worker`, `name`, and `as_any`; every other method has a default. The state hooks (`on_request_complete`, `set_load_receiver`, `remove_worker`, `reconcile_in_flight`, and `reset`) default to no-ops, and the capability predicates (`needs_request_text`, `needs_backend_loads`, `needs_kv_events`, `balances_load_against_affinity`, `routes_by_session_key`, and `honors_routing_key`) answer `false`. `hears_request_complete` answers `true`, and `select_worker_bounded` and `needs_request_text_with_tokens` delegate to `select_worker` and `needs_request_text`. A stateful or load-aware policy overrides the ones it uses. An illustrative skeleton:

```rust
// model_gateway/src/policies/my_policy.rs (illustrative)
use std::sync::Arc;

use smg_worker::identity::basic::Worker;

use super::{get_healthy_worker_indices, LoadBalancingPolicy, SelectWorkerInfo};

#[derive(Debug, Default)]
pub struct MyPolicy;

impl LoadBalancingPolicy for MyPolicy {
    fn select_worker(
        &self,
        workers: &[Arc<dyn Worker>],
        info: &SelectWorkerInfo,
    ) -> Option<usize> {
        // Return an index into `workers`, or None when no worker is available.
        get_healthy_worker_indices(workers, info).first().copied()
    }

    fn name(&self) -> &'static str {
        "my_policy"
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}
```

Config changes are the number one source of bugs: a new option has to reach the CLI arguments in `cli/mod.rs`, `config/types.rs`, both conversion paths in `cli/configure.rs`, and the Python bindings.

---

## Debugging

### Logging

```bash
# --log-level takes debug, info (default), warn, or error
cargo run --locked --bin smg -- launch --worker-urls http://127.0.0.1:9000 --log-level debug

# RUST_LOG replaces the whole filter, which allows per-module and trace levels
RUST_LOG=info,smg::policies=trace \
  cargo run --locked --bin smg -- launch --worker-urls http://127.0.0.1:9000
```

Without `RUST_LOG`, `--log-level` applies to the crates listed in `WORKSPACE_CRATES` in `model_gateway/src/observability/logging.rs`, and everything else logs at `warn`. Add a new workspace crate to that list.

### Debugger

```bash
cargo build --locked --bin smg
lldb target/debug/smg -- launch --worker-urls http://127.0.0.1:9000
```

The `dev` profile builds workspace crates with limited debug info (`debug = 1`) and dependencies without it.

### Profiling

Release builds keep their symbols (`strip = false`, smg-project/smg#1582), so CPU profiles of a release binary are readable:

```bash
cargo install flamegraph
cargo flamegraph --bin smg -- launch --worker-urls http://127.0.0.1:9000
```

For memory, the gateway uses jemalloc as its global allocator (except on MSVC and musl targets). Default builds export the `smg_allocator_*_bytes` gauges on the metrics endpoint. `--features jemalloc-profiling` compiles in jemalloc's heap profiler, which reads its options from the `_RJEM_MALLOC_CONF` environment variable because SMG's jemalloc uses prefixed symbols.

---

## Documentation

These docs live in [smg-project/smg-docs](https://github.com/smg-project/smg-docs) and are published at [lightseek.org/smg](https://lightseek.org/smg). The smg repository no longer has a `docs/` folder (smg-project/smg#2012). The site is built with SvelteKit: pages are Markdown files in `src/lib/content/<section>/`, and navigation is defined in `src/lib/config/*-nav.ts`.

```bash
git clone https://github.com/smg-project/smg-docs.git
cd smg-docs
pnpm install
pnpm dev     # local dev server
pnpm lint    # prettier + eslint
pnpm check   # type checks
pnpm build   # production build
```

The docs site needs Node 22 and pnpm 10 (`pnpm node:use` installs Node with fnm). CI runs lint, type checks, and a production build on every docs PR.

### Writing Documentation

- Put each page where readers look for it: **Getting Started** for task guides, **Concepts** for how things work, **Reference** for flags, APIs, and metrics.
- Verify every flag, default, endpoint, and metric name against the smg source (or `smg launch --help`) for the release you document.
- Include runnable examples, and run them.
- The Markdown pipeline supports mkdocs-material admonitions, collapsible blocks, content tabs, and card grids; copy the syntax from a neighboring page.

---

## Release Process

Releases are cut by the core maintainers from `main` onto a `release/<x.y>` branch, tagged there, and published only by manually dispatched workflows. Nothing publishes on a merge or a push, and `main` never pauses for a release. The `make release-*` targets drive each step; `scripts/release/README.md` in the smg repository holds the step-by-step detail.

1. `make release-plan` previews the versions the next cut will write, and changes nothing. Every workspace crate and gRPC Python package changed since the baseline tag moves by the level its conventional commits ask for; the gateway and the files that mirror its version are set to the cut's version whatever the commits say; a component that changed but is already bumped is listed and left as it is. `TAG=vX.Y.Z` picks the baseline, by default the highest final release tag (never a candidate) — the same baseline a cut compares against. `VERSION=X.Y.Z-rc.N` names the cut's version, by default the first candidate of `main`'s development version (a `main` at `1.15.0-dev` previews `1.15.0-rc.1`). The output is the proposal alone, without the per-component verdicts and issue count that `make check-versions` prints, and the exit code stays 0 whatever the plan finds.
2. `make release-cut VERSION=X.Y.Z-rc.1` creates `release/<x.y>` from `main`, commits the version bump on it, and opens the PR that moves `main` to the next development version: the gateway and the files that mirror its version to the `-dev` version above the branch (`1.15.0-dev` for a `1.14` cut), and every crate and package to at least the version the cut gave the branch, so the next cut's bump starts from the versions crates.io and PyPI will hold. `main` moves by that PR alone; a cut from a `main` that reads below the previous final release's version is refused — merge the pending PR that moves `main` first, or cut from a commit after it. After the cut, the branch moves only by pull requests: `make release-pick` cherry-picks fixes from `main`, and `make release-bump` opens the version-bump PR for the next candidate or the final.
3. `make release-check VERSION=X.Y.Z` prints the release gate: CI green on the branch head itself, consistent versions, no crate or package sitting at a version already on crates.io or PyPI with changes landed after it, and a recorded verifier run for each of the four model providers (DeepSeek, GLM, Kimi, MiniMax). The `PR Test (SMG)` matrix runs on pushes to `release/**` and on pull requests against it; on `main` the matrix runs on a 6-hour schedule and on pull requests, not on pushes. For the registry item, `release-check` compares the branch head's versions with crates.io (every publishable workspace crate) and PyPI (the gRPC Python packages): a version a registry already holds is skipped by its publish dispatch, so the release would ship none of the changes landed after it. A version-bump PR against the release branch moves such a crate or package to a new version. For an offline rehearsal, `REGISTRY=0` makes `release-check` and `release-publish-plan` skip the registry reads; the gate then reports the item as not read rather than passing. Once the gate is green, `make release-tag VERSION=X.Y.Z` tags the branch head; it refuses when the versions are inconsistent.
4. Publishing is a set of manual dispatches against the tag; `make release-publish-plan` prints the dispatches to run and the artifacts they produce, and marks any version a registry already holds as skipped by its dispatch. `release-pypi`, `release-helm`, `release-crates`, and `release-grpc` run on `workflow_dispatch` only; a crate publishes when its exact version is not on crates.io yet. The two image workflows have extra triggers that never publish: `release-engine-docker` runs as a dry run on a pull request that touches the engine image's build files, and `release-docker` builds the gateway image on a push to `main` or `release/**` that touches the Dockerfile. Both push images only on a dispatch, and the gateway image's `latest` tag moves only for a final release.
5. After a final, `make release-bump-main` opens the PR that moves `main`'s crates and packages to at least the release's versions (the bumps its candidates and final added on the branch since the cut); the gateway keeps its development version, and moves to the one after the release only when `main` still reads below it (the PR from its cut never merged). Between releases `main` reads the next development version (`X.Y.Z-dev`), above every release before it and below the `X.Y.Z` line it leads; `main` never carries an `-rc` suffix and never goes back — after a patch of an older line, `release-bump-main` keeps the gateway's version and moves only the crates and packages the patch raised.

A bump, whether from `release-cut` or `release-bump`, writes the same version string to every version file (`model_gateway/Cargo.toml`, `bindings/python/Cargo.toml`, `bindings/python/pyproject.toml`, `bindings/python/src/smg/version.py`, `deploy/helm/smg/Chart.yaml`, and the `SMG_RELEASE_TAG` line of the `release-engine-docker` workflow) and raises the version of every workspace crate and gRPC Python package changed since the previous tag and not yet bumped.

Crate and package versions follow [Semantic Versioning](https://semver.org/). `make check-versions` checks that every workspace crate and gRPC Python package changed since the previous tag has a version bump, and derives the required level from conventional commits: a `!` after any type (such as `feat!` or `fix!`) or `BREAKING CHANGE` in the message for major, `feat` for minor, anything else for patch. A version counts as bumped only when no release tag — neither the tag compared against nor one from another release line — carries that version with different code: the registries accept a version once. A proposed version that a release tag already carries is stepped past, patch by patch, until a free one is found.

On `main` between releases, every crate and package changed since the last release reads as unbumped by design: the next cut's bump is what raises those versions. `make check-versions` run on `main` therefore lists them all as issues; that is the expected state, not a problem to fix. Run `make release-plan` instead to see the versions the next cut will write.

---

## CI at a Glance

| Workflow or job | What it checks | Run it locally |
|-----------------|----------------|----------------|
| `pre-commit` | The pre-commit hooks on all files, minus rustfmt, clippy, and the branch and commit-message hooks | `pre-commit run --all-files` |
| `python-lint` | ruff and mypy | [Python](#python) |
| `rust-lint` | Clippy (all features, self-hosted-only, and Anthropic-only builds), the workspace rustdoc with warnings as errors, and `cargo +nightly fmt -- --check` | [Linting and Formatting](#linting-and-formatting) |
| `rust-tests` | The Rust tests and the Postgres tests, split into shards that each group crates; a pull request runs only the shards it can affect | [CI Test Shards](#ci-test-shards) |
| `cargo-audit` | `Cargo.lock` against the [RustSec advisory database](https://rustsec.org/), when the dependency graph changes (`Cargo.lock`, any `Cargo.toml`, `.cargo/audit.toml`, the audit script, or the workflow) | `bash scripts/ci_cargo_audit.sh` |
| `rust-aarch64` | Clippy and `cargo test` for the crates with AArch64-only code (`llm-multimodal`, `kv-index`) on a GitHub-hosted arm64 runner, on the same pull requests `rust-lint` runs for; libjpeg-turbo is installed so the TurboJPEG decode tests run instead of skipping, and `SMG_REQUIRE_TURBOJPEG=1` turns any remaining skip into a failure | On an arm64 machine with libjpeg-turbo installed: `cargo clippy -p llm-multimodal -p kv-index --all-targets -- -D warnings`, then `SMG_REQUIRE_TURBOJPEG=1 cargo test -p llm-multimodal -p kv-index` |
| `build-wheel`, `python-unit-tests` | The Python wheel; binding, servicer, and e2e-harness unit tests | [Python Bindings](#python-bindings) |
| `e2e-*` | GPU lanes against real engines, a CPU lane against the scripted mock worker (`e2e-cpu-mock`), and CPU lanes against third-party providers | [End-to-End Tests](#end-to-end-tests) |
| `gateway-cells` | The policy-document and routing-flag cases, then the behaviour cells of `crates/gateway_e2e`: the real gateway binary in front of mock workers, on CPU with no engine or model files | [Gateway Behaviour Cells](#gateway-behaviour-cells) |
| `finish` | Fails if any job above failed; required for merge | — |
| `API review approval` | Approval of the current head commit by a designated API reviewer, when the PR touches an API surface by path (protocol types, routes, handlers, gateway configuration and CLI, gRPC schemas and servicers, WIT interfaces, client SDKs, bindings) or carries the `api-change` label; other PRs pass automatically; required for merge — see [Merge Requirements](index.md#merge-requirements) | — |
| `Bellwether Fixtures` | The `bellwether_*` fixture tests and the response-template crate's unit and `layout` tests, when the protocol, worker, tokenizer, Symphony, or response-template crates, the gRPC router, or the dependency manifests change | [Bellwether Fixture Tests](#bellwether-fixture-tests) |
| `PR Grand Central Image` | The Grand Central controller image, the Helm chart's controller cases on the image's binary, and the example controller's image, when `docker/grand-central.Dockerfile`, the `grand_central` crate (source, manifest, build script, or contracts), the `kv_index` crate, the shared engine proto (`crates/worker/proto/common.proto`), the toolchain pin, `.cargo/config.toml`, the chart's controller cases with their pytest configuration and the chart files `helm template` reads, or the example controller (`examples/grand-central/`) change | `docker build -f docker/grand-central.Dockerfile -t smg-grand-central .`, then `SMG_GRAND_CENTRAL_BIN=<binary> pytest bindings/python/tests/test_helm_chart_grand_central.py` |
| `benchmark-*`, `benchmarks` | Performance; the `benchmark-*` workflows fail on a regression against the PR's base branch; `benchmark-grand-central-perf` gates what one Grand Central decision costs — allocation calls per decision on every cell, valgrind-counted instructions per decision on the steady cells, cross-pool-size instruction growth, and a layout check on the head build — and uploads its report pages and raw results as the run's artifact; gateway-perf and the GPU `benchmarks` job are advisory; the GPU job runs only on a manual `PR Test (SMG)` dispatch with its `benchmarks` input | [Benchmarks](#benchmarks) |

`cargo-audit` fails on any vulnerability that `.cargo/audit.toml` does not ignore, and passes when only warnings (unmaintained or yanked crates) remain. Every ignore entry needs a reason and is removed once the fixed release is in the lockfile. `scripts/ci_cargo_audit.sh` downloads the same pinned `cargo-audit` release that CI uses, so running the script from the repository root reproduces the job. A nightly workflow runs the same audit against `main`, catching advisories published after the last dependency change.

`PR Grand Central Image` builds the Grand Central controller image from `docker/grand-central.Dockerfile` and runs what it ships: the container must start under the security context the Helm chart gives the controller, answer its probes, and stop cleanly. The chart's controller cases (`bindings/python/tests/test_helm_chart_grand_central.py`) then run on the binary copied out of the image, and the example controller's image (`examples/grand-central/`) is built, started, and cross-built for arm64.

To reproduce the chart cases locally, copy the binary out of the image (it ships at `/usr/local/bin/smg-grand-central`), install `pytest` and `pyyaml`, and run the test file with `SMG_GRAND_CENTRAL_BIN` pointing at the binary. The binary cases skip without the variable and the render cases skip without `helm`; the CI job treats any skip as a failure.

On pull requests, a `detect-changes` job skips work whose inputs did not change: the `rust-lint` legs run only when Rust code, manifests, or lint configuration change, each `rust-tests` shard only when a path that can affect what it tests does, each GPU and provider e2e lane only when its paths do (`e2e-cpu-mock` skips only documentation-only pull requests), and `gateway-cells` only when a crate, the gateway, the Rust build setup, or its own CI script changes. Forks can run CI on their own runners by setting repository variables such as `SMG_RUNNER_CPU` and `SMG_RUNNER_GPU_1`; the "Running CI on your own runners" section of `CONTRIBUTING.md` in the smg repository describes the setup.

---

## Common Issues

### `protoc` Not Found

The `smg-grpc-client` and `smg-mesh` build scripts compile `.proto` files and fail when `protoc` is missing. Install `protobuf-compiler` (apt) or `protobuf` (Homebrew), or point the `PROTOC` environment variable at the binary.

### OpenSSL Not Found on macOS

```bash
brew install openssl@3
export OPENSSL_DIR="$(brew --prefix openssl@3)"
```

Alternatively, build OpenSSL from source with the `vendored-openssl` feature: `cargo build --locked -p smg --features vendored-openssl`.

### `Failed to find installed OpenCV package`

The `--all-features` build (used by `make check`, `make pre-commit`, the `clippy` pre-commit hook, and CI's lint step) enables `opencv-video`, which links system OpenCV. Install it, or lint without `--all-features`:

```bash
# Install OpenCV (Homebrew on macOS, apt on Debian/Ubuntu)
make opencv-deps

# ...or skip the feature for a quick lint
cargo clippy --workspace --all-targets -- -D warnings
```

### `cannot update the lock file ... because --locked was passed`

A `Cargo.toml` changed without a matching `Cargo.lock` update. See [Cargo.lock and `--locked`](#cargolock-and---locked).

### `--version-verbose` Shows an Old Commit After Rebuilding

In a reused target directory the baked build details are cached until a rebuild trigger changes. See [Baked Version Information](#baked-version-information).

### Tests Fail with "Address already in use"

The integration tests bind fixed local ports. Make sure no other test run (from another worktree, for example) or local service is using them, and run one `cargo test` process at a time.

### Clippy Passes Locally but Fails in CI

- CI uses Rust 1.100.0, the version `rust-toolchain.toml` pins for the checkout. A `rustup override` or a `+<toolchain>` argument bypasses the pin and can report different lints.
- CI lints with `--all-features` and also lints the self-hosted-only and Anthropic-only builds.
- The `rust-aarch64` job lints `llm-multimodal` and `kv-index` on an arm64 runner, where their AArch64-only code compiles. An x86_64 machine never builds that code, so a warning in it surfaces only in that job; [CI at a Glance](#ci-at-a-glance) lists the commands to reproduce the run on an arm64 machine.
- `-D warnings` turns every `warn`-level workspace lint into an error.

---

## Getting Help

- **Stuck?** Open a [Discussion](https://github.com/smg-project/smg/discussions) or ask in `#sig-smg` on [Slack](https://slack.lightseek.org)
- **Found a bug?** Open an [Issue](https://github.com/smg-project/smg/issues)
- **Questions about a PR?** Ask its reviewers or the code owners of the files it changes

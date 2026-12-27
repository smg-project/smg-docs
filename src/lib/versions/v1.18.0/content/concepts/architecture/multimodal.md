---
title: Multimodal Pipeline
---

# Multimodal Pipeline

With gRPC workers, SMG runs the multimodal front end for the engine. It fetches each image or video, preprocesses it the way the model's reference processor does, expands the prompt's placeholder tokens to the right length, and sends the encoder tensors to the worker. vLLM and SGLang gRPC workers can instead receive the media URLs and process them on the worker.

!!! note "HTTP workers"
    With HTTP workers, SMG forwards content parts as they are, and the engine's own OpenAI-compatible server fetches and processes the media. This page covers gRPC workers and, where noted, the direct ZMQ backends.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-image-multiple: Router-Side Preprocessing

The default. SMG fetches, decodes, and preprocesses media in Rust, following each model's reference processor, and sends ready-to-encode tensors.

</div>

<div class="card" markdown>

### :material-server-network: Worker-Side Processing

Workers that advertise a media processor receive media URLs instead. vLLM workers run vLLM's own processor (in process or in a Redis sidecar) or, on the Rust servicer, SMG's own pipeline; SGLang workers run SMG's own pipeline.

</div>

<div class="card" markdown>

### :material-filmstrip: Reference-Rate Video

Clips are sampled at the model's reference frame rate, decoded with ffmpeg or OpenCV, and preprocessed in parallel.

</div>

<div class="card" markdown>

### :material-swap-horizontal: Transport Options

Tensors travel inline in the gRPC message, through same-host shared memory, or over an RDMA pixel lane to TokenSpeed workers.

</div>

</div>

---

## Request Flow

SMG accepts media on these APIs:

| API | Media input |
|-----|-------------|
| Chat Completions (`/v1/chat/completions`) | `image_url`, `video_url`, `audio_url`, and `input_audio` content parts in any non-assistant message |
| Messages (`/v1/messages`) | `image` blocks with a `base64` or `url` source, in user messages — directly or inside a tool result block, where the images enter the prompt in the tool result's place |
| Responses (`/v1/responses`) | `input_image` content parts that carry an `image_url` |

Media URLs can be `http://`, `https://`, or base64 `data:` URLs.

On the gRPC path, a media request goes through these steps:

1. **Plan and validate.** SMG lists the media parts in the order the rendered prompt holds them (see below) and picks the model's processor from the model name and its `config.json` `model_type`. A modality the model does not take, or more items than the per-request limit, is rejected before anything is fetched; so is a request whose model has no processor, unless its media can go to a worker that processes media itself (see below).
2. **Render and check anchors.** The chat template renders one placeholder anchor per item (for example `<|image_pad|>` for Qwen3-VL). After tokenizing, SMG checks that the prompt holds exactly one anchor per item.
3. **Choose where to process.** `--mm-processing` decides between the router and a worker (see [Where Media Is Processed](#where-media-is-processed)).
4. **Fetch and decode.** Items are fetched concurrently. Images are decoded and videos are sampled into frames.
5. **Preprocess and expand.** The model's processor turns each item into encoder tensors and a feature-token count. SMG replaces each anchor with the model's full placeholder run, including any per-frame markers and timestamps.
6. **Select a worker.** The request is refused if the selected engine does not accept one of its modalities.
7. **Assemble and send.** The tensors are serialized for that engine and sent inline, through shared memory, or over RDMA. With `--multimodal-max-inflight-bytes` set, the request first reserves room for its media.

Media bind to the prompt's placeholders by position — the first item listed fills the prompt's first placeholder — so SMG lists media in the order the rendered prompt holds the messages that carry them. That is the request's own order unless the renderer merges messages: when the template this request renders through has no branch for a `developer` or `root` message (see [Chat Templates and Native Renderers](grpc-pipeline.md#chat-templates-and-native-renderers)), the renderer hands that message to the template as a `system` message and merges the conversation's system messages into one at the front. When the only system message after the rewrite already stands first, nothing merges and the media stay in request order.

On a template that takes one string per message, each message's media anchors are written into its text before the merge, so the merged messages' media stay in the prompt and bind to the prompt's leading placeholders, in those messages' request order — except that when developer and root messages both merge, the developer messages' media come last in that group.

On a template that takes message content as a list of parts, the merged system message carries the merged messages' texts alone, so the media of a merged message would reach no placeholder. Such a request is refused with 400 `unsupported_content_part` before anything is counted, fetched, or sent; the error message names the role and says the model's chat template renders that message as text alone and carries none of its media.

One path is stricter: SGLang EPD's prepared input (see [EPD](#epd-encode-prefill-decode)) lists media in request order, so it takes media parts in user and tool messages only — roles the merge never moves — and refuses a media part in a system, developer, or root message under either template format. The refusal is the same 400 `unsupported_content_part`, with a message saying media parts are taken in user and tool messages.

A model SMG has no processor for can still serve media when the media go to a worker that processes them itself (see [Where Media Is Processed](#where-media-is-processed)). The decision is made before any render or fetch, by the chat template the request renders through: a template that takes message content as a list of parts writes the engine's own placeholders into the prompt, so the request goes on to the worker, and SMG checks no anchors of its own — the worker's engine checks its placeholders against the media it fetches. A template that takes one string per message leaves the anchors to SMG, which knows none for this model, so the request is refused with 400 `multimodal_not_supported`, with a message naming the request's modalities and the model.

A checkpoint can ship one template for requests that declare tools and another for the rest; the decision follows the template this request renders through (see [Chat Templates and Native Renderers](grpc-pipeline.md#chat-templates-and-native-renderers)). The rule is the same on Chat Completions, the Messages API (`/v1/messages/count_tokens` included) and the Responses API.

The processor configuration (`config.json`, `preprocessor_config.json`, and, when present, `processor_config.json` and `video_preprocessor_config.json`) comes from the tokenizer bundle the gRPC worker serves, or from the tokenizer source (a local directory or a Hugging Face download).

---

## Where Media Is Processed

`--mm-processing` decides, per request, whether SMG preprocesses the media or forwards media references to a gRPC worker that processes them itself. Only vLLM gRPC workers that advertise a media processor and SGLang gRPC workers running [SMG's own pipeline](#smgs-pipeline-on-the-sglang-servicer) take forwarded references; every other engine receives router-preprocessed media. SGLang EPD encode workers bypass the flag entirely: under any setting, they take the request's media directly (see [EPD](#epd-encode-prefill-decode)).

| Mode | Behavior |
|------|----------|
| `auto` (default) | Forward references when the request is forwardable, the model supports worker-side expansion, and every registered worker of the model processes media references itself (a vLLM gRPC worker that advertises a media processor, or an SGLang gRPC worker running SMG's own pipeline) — or, on an EPD pool, every encode worker of the model takes references (a vLLM worker that advertises a media processor and the encoder-cache transfer, or an SGLang encode worker on the prepared-input handoff); the prefill and decode workers consume the expanded identity and need no processor (see [EPD](#epd-encode-prefill-decode)). A model without the worker-side expansion opt-in still forwards when every one of those workers runs SMG's own pipeline (`mm_processor=smg`), which expands image and video anchors exactly as the router would. Otherwise preprocess on the router. |
| `router` | Always preprocess on the router. |
| `worker` | Forward references. A family the engine's own processor does not expand still forwards when every media-processing worker of the model runs SMG's own pipeline; worker selection then places the request on those workers only. A request with per-item hints (`fps`, `max_long_side_pixel`) forwards them with its references when every media-processing worker of the model applies them itself (a vLLM worker that advertises `mm_item_hints` — never an SGLang worker), and selection then places the request on such a worker; otherwise it is preprocessed on the router when SMG can apply the hints itself, and refused with 400 `multimodal_hint_unsupported_in_worker_mode` when it cannot (SMG has no processor for the model's family, or an item's modality is one only a worker can process). Any other request that cannot be forwarded is refused with 400; when no worker of the model advertises a media processor, SMG returns 503 `no_media_ref_capable_worker`. |

A request is forwardable when every media part is an image or video part without per-item hints (`fps`, `max_long_side_pixel`) — a Messages-API base64 `image` block rides as an inline payload — or an audio part (`audio_url`, or `input_audio`, which is forwarded as a base64 `data:` URL). Audio is forwarded only when the model supports worker-side expansion of its audio anchor (Qwen3-Omni, Qwen3-ASR, Qwen2.5-Omni, or Gemma 4, for example), and only to a worker running `--mm-processor inprocess` or `redis`: a worker running [SMG's own pipeline](#smgs-pipeline-on-the-rust-servicer) (`smg`) takes image and video references, never audio.

OpenAI's `detail` field (read on `image_url` and `video_url` parts alike) counts as a per-item hint only where it changes the pixels: for families whose processor resizes source media (MiniMax-M3, which maps `low` and `high` to sizing tiers — see [Frame Sampling](#frame-sampling)) and for models SMG has no processor for. Forwarded, it rides to vLLM workers that advertise `mm_item_detail` and to SGLang EPD encode workers on the prepared-input handoff; for every other family, `detail` is dropped from the forwarded references, since the engines' own processors ignore it. A detail-only request SMG cannot serve itself is still forwarded on a mixed fleet: placed on the workers that apply `detail` when there are any, and otherwise sent without it.

The flag falls back to `SMG_MM_PROCESSING` (deprecated; env support ends in the next minor release), then `auto`. An unreadable `SMG_MM_PROCESSING` stops the gateway at startup.

In `auto`, SMG consults every registered worker of the model, healthy or not, so a health flap does not move a model between modes. Each decision is counted in `smg_mm_processing_total{model,mode,reason}`, with reason `config`, `pipeline_workers` (under `worker`: a family forwarded because every media-processing worker runs SMG's own pipeline), `hints_forwarded` (hints or `detail` rode the references), `hint_fallback` and `detail_fallback` (the router preprocessed a hinted request), `detail_steered` and `detail_dropped` (a detail-only request forwarded to the workers that apply `detail`, or without it), `plan_not_forwardable`, `model_not_opted_in`, `auto_none` (no registered workers), `auto_uniform`, `auto_pipeline` (like `auto_uniform`, for a family that needs the workers' SMG pipeline), `auto_epd` (an EPD pool whose encode workers do not all take references), or `auto_mixed`.

On the worker path:

- The request carries the unexpanded prompt (one anchor per item) and the media URLs in prompt order.
- An inline `data:` URL larger than `SMG_IMAGE_MAX_INPUT_BYTES`, `SMG_VIDEO_MAX_INPUT_BYTES`, or `SMG_AUDIO_MAX_INPUT_BYTES` (each capping its own modality) is refused with `media_ref_too_large`.
- Every URL scheme must be one the selected worker advertises in its `mm_media_ref_schemes` label: `http`, `https`, and `data`, plus `file` when vLLM runs with `--allowed-local-media-path` (never with the `smg` processor).
- Direct ZMQ workers and TokenSpeed EPD encode workers never take references. On a vLLM EPD pool, forwarded references go to the encode workers, which fetch and process the media themselves (see [EPD](#epd-encode-prefill-decode)).

!!! warning "Routing sees unexpanded prompts on the worker path"
    When media is forwarded, SMG never expands the placeholders, so routing that weighs prompt length (cache-aware policies, load estimates) counts one token per media item while the worker schedules the full placeholder run.

### Worker-Side Processing on vLLM

A vLLM gRPC worker processes references when its servicer runs a media processor:

```bash
SMG_VLLM_MM_PROCESSOR=inprocess \
  vllm serve Qwen/Qwen3-VL-8B-Instruct --grpc --allowed-media-domains example.com
```

The servicer reads each setting below from its `--mm-*` flag, and otherwise from the matching `SMG_VLLM_MM_*` variable. The `smg-grpc-servicer` package adds the flags to both gRPC launchers' parsers (`vllm serve --grpc` and `python -m vllm.entrypoints.grpc_server`) as a `vllm.general_plugins` plugin, so either form works on the worker's command line.

On a launcher that offers the flag, a value read from the matching variable logs a deprecation warning, and env support there ends in the next minor release. `SMG_VLLM_MM_TURBOJPEG`, the fetch budget and retry variables (`SMG_VLLM_MM_FETCH_TIMEOUT_MS`, `SMG_VLLM_MM_VIDEO_FETCH_TIMEOUT_MS`, `SMG_VLLM_MM_FETCH_MAX_RETRIES`, `SMG_VLLM_MM_FETCH_INITIAL_BACKOFF_MS`, `SMG_VLLM_MM_FETCH_MAX_BACKOFF_MS`), and `SMG_MM_ALLOW_PRIVATE_MEDIA_HOSTS` are the exceptions: they stay supported settings beside their flags and never log the warning. Where the flags are absent — a `VLLM_PLUGINS` setting that leaves the `smg-servicer` plugin out, or a servicer built directly rather than by a launcher — the variables are the supported settings and no warning is logged.

| Servicer flag | Env fallback | Default | Description |
|---------------|--------------|---------|-------------|
| `--mm-processor` | `SMG_VLLM_MM_PROCESSOR` | `off` | `off`, `inprocess` (fetch and process inside the vLLM process), `redis` (hand jobs to a sidecar), or `smg` (SMG's own pipeline, [Rust servicer](../../getting-started/grpc-workers.md#rust-vllm-servicer) only) |
| `--mm-max-inflight` | `SMG_VLLM_MM_MAX_INFLIGHT` | `64` | Multimodal jobs the worker runs at once, whichever processor runs; once as many are waiting, further requests are shed with a retryable error |
| `--mm-max-items` | `SMG_VLLM_MM_MAX_ITEMS` | unset | Overrides the per-modality item limits the worker takes from vLLM's `--limit-mm-per-prompt` |
| `--mm-max-item-bytes` | `SMG_VLLM_MM_MAX_ITEM_BYTES` | 32 MiB | Cap on one inline `data:` payload |
| `--mm-fetch-timeout-ms` | `SMG_VLLM_MM_FETCH_TIMEOUT_MS` | `10000` | Download budget per image or audio URL, for each fetch attempt (`smg` processor only); must be positive |
| `--mm-video-fetch-timeout-ms` | `SMG_VLLM_MM_VIDEO_FETCH_TIMEOUT_MS` | `30000` | Download budget per video URL, for each fetch attempt (`smg` processor only); must be positive |
| `--mm-fetch-max-retries` | `SMG_VLLM_MM_FETCH_MAX_RETRIES` | `0` | Retries for transient media URL fetch failures (`smg` processor only); `0` leaves a single attempt. Retried failures and backoff are as on the gateway (see [Sizes and Timeouts](#sizes-and-timeouts)) |
| `--mm-fetch-initial-backoff-ms` | `SMG_VLLM_MM_FETCH_INITIAL_BACKOFF_MS` | `50` | Wait before the first fetch retry (`smg` processor only); the waits grow exponentially, with jitter; must be positive |
| `--mm-fetch-max-backoff-ms` | `SMG_VLLM_MM_FETCH_MAX_BACKOFF_MS` | `5000` | Cap on the wait between fetch retries (`smg` processor only); must be at least the initial backoff |
| `--mm-turbojpeg` | `SMG_VLLM_MM_TURBOJPEG` | `prefer` | What SMG's own pipeline (`smg` processor only) does when the worker's process cannot load libjpeg-turbo: `prefer` decodes JPEGs with the pure-Rust fallback, `require` refuses to start the worker (see [SMG's Pipeline on the Rust Servicer](#smgs-pipeline-on-the-rust-servicer)) |
| `--mm-redis-url` | `SMG_VLLM_MM_REDIS_URL` | `redis://127.0.0.1:6379/0` | Sidecar Redis (`redis` mode) |
| `--mm-sidecar-timeout-ms` | `SMG_VLLM_MM_SIDECAR_TIMEOUT_MS` | `30000` | How long the worker waits for a sidecar result |
| `--mm-sidecar-max-queue` | `SMG_VLLM_MM_SIDECAR_MAX_QUEUE` | `256` | Fail fast once this many jobs are queued for the sidecar |
| `--mm-sidecar-namespace` | `SMG_VLLM_MM_SIDECAR_NAMESPACE` | derived | Overrides the Redis key namespace |

`SMG_VLLM_MM_MAX_VIDEO_FRAMES` (env only; default `0`, which leaves it to vLLM's `--media-io-kwargs`) caps the frames a video is sampled to.

The worker advertises its processor in the `mm_processor`, `mm_processor_source`, and `mm_media_ref_schemes` labels, which appear in `GET /workers`; a worker running the `smg` processor also advertises `mm_item_hints` and `mm_item_detail`, saying it applies a forwarded reference's per-item hints and `detail` itself, while `inprocess` and `redis` workers never do and refuse a hinted or detailed reference. An engine started with `--language-model-only` never advertises one. With `inprocess` and `redis`, vLLM's own `--allowed-media-domains`, `--allowed-local-media-path`, `--media-io-kwargs`, `--limit-mm-per-prompt`, and `VLLM_*_FETCH_TIMEOUT` govern fetching on the worker; without `--allowed-media-domains` the worker fetches from any host. The `smg` processor fetches with SMG's own connector instead (see [SMG's Pipeline on the Rust Servicer](#smgs-pipeline-on-the-rust-servicer)).

Failures keep their cause. The caller's own mistakes (a bad URL, a disallowed host, an oversized payload) come back as 400, and a saturated worker or a sidecar that is down or overloaded as a retryable 503. A sidecar timeout is not retried, because the worker already spent the whole budget on that input.

Each processor answers a fetch that fails on the wire — a name that does not resolve, a refused connection, a timeout, an origin 5xx — in its own way. The `redis` sidecar answers with a 400 whose message includes `fetch_failed`. `smg` reports whose fault the fetch is, so the request gets the same 400-or-502 split as on the router path (see [Errors](#errors)).

How `inprocess` answers depends on the servicer that runs it. On the deprecated Python servicer, every fetch that fails on the wire is a retryable 503. The [Rust servicer](../../getting-started/grpc-workers.md#rust-vllm-servicer), the default, reports whose fault the fetch is, as `smg` does: a name the resolver says does not exist, a refused connection, or a TLS handshake the origin fails is a 400, and a timeout or an origin 5xx is a 502, both under `media_fetch_failed`. A failure that names the worker itself rather than the reference's host — its proxy, its own resolver, its routes or egress rules — stays a retryable 503 even on the Rust servicer, since another worker may fetch what this one cannot.

On the Rust servicer, `inprocess` also answers the caller's other media mistakes under the router path's codes, each a 400: `invalid_multimodal_request` for a reference refused before the download or bytes that do not decode, `media_fetch_failed` for a download the origin refused (a 4xx) or redirected to a disallowed host, and `media_too_large` for media over a size cap.

### Redis Media-Processing Sidecar

The sidecar moves fetching and processing out of the vLLM process. It is a GPU-free process that runs next to the worker with a private Redis: it pops jobs, fetches with vLLM's `MediaConnector`, runs vLLM's multimodal processor over the unexpanded prompt, and pushes full tensors back.

```bash
pip install "smg-grpc-servicer[vllm,vllm-redis]"

python -m smg_grpc_servicer.vllm.mm_sidecar --model Qwen/Qwen3-VL-8B-Instruct \
  --redis-url redis://127.0.0.1:6379/0 --allowed-media-domains example.com

SMG_VLLM_MM_PROCESSOR=redis SMG_VLLM_MM_REDIS_URL=redis://127.0.0.1:6379/0 \
  vllm serve Qwen/Qwen3-VL-8B-Instruct --grpc
```

- The sidecar takes `--redis-url` (falls back to `SMG_VLLM_MM_REDIS_URL`, then localhost), `--namespace` (falls back to `SMG_VLLM_MM_SIDECAR_NAMESPACE`), `--concurrency` (default `2`), and vLLM's engine flags. It has no timeout flag: the worker's `--mm-sidecar-timeout-ms` travels with each job as its deadline.
- The worker and the sidecar must agree on the model, vLLM version, dtype, video backend, media and processor kwargs, and `--limit-mm-per-prompt` (pass it to both; the sidecar's limit is the one that applies). The worker advertises `mm_processor=redis` only while a sidecar with a matching fingerprint keeps its `hello` key alive (refreshed every 5 seconds, 15-second TTL). SMG reads the label when it registers the worker, so start the sidecar first: a worker registered while no sidecar was up keeps the model on the router path in `auto` until that worker is registered again.
- Jobs and results travel over Redis lists under `smg:mm:v1:{namespace}`, and results expire after 120 seconds. An encoded result at or above `SMG_VLLM_MM_MAX_RESULT_BYTES` (default 512 MiB, lowered to Redis's `proto-max-bulk-len` when that is smaller) is not pushed; the request fails with a 400 whose message includes `media_too_large`.

### SMG's Pipeline on the Rust Servicer

`--mm-processor smg` runs SMG's own media pipeline — the same fetch, decode, preprocess, and placeholder expansion the router runs for `--mm-processing router` — inside the worker, with no Python on the request path. The resulting batches reach the engine as a router-preprocessed request's would. The mode exists only in the [Rust vLLM servicer](../../getting-started/grpc-workers.md#rust-vllm-servicer); the Python servicer refuses the value at startup with an error pointing to `--servicer-impl rust` / `SMG_VLLM_SERVICER_IMPL=rust`.

```bash
SMG_VLLM_SERVICER_IMPL=rust SMG_VLLM_MM_PROCESSOR=smg \
  vllm serve Qwen/Qwen3-VL-8B-Instruct --grpc
```

- The worker serves the model families SMG's pipeline supports (see [Supported Models](#supported-models)); a multimodal model outside them is refused at startup, while a text-only model ignores the setting as it does the other processors. The router still decides per model whether to forward references at all (see [Where Media Is Processed](#where-media-is-processed)): `smg` changes what runs once references arrive, not which models they are forwarded for.
- The pipeline takes image and video references, never audio: a request carrying audio is placed on the model's `inprocess` or `redis` workers instead.
- The worker applies a forwarded reference's per-item hints (`fps`, `max_long_side_pixel`) and `detail` itself, bounding them as the router's pipeline does, and advertises that in the `mm_item_hints` and `mm_item_detail` labels; that is what lets hinted requests forward under `--mm-processing worker` (see [Where Media Is Processed](#where-media-is-processed)).
- The pipeline reads the model's `config.json` and preprocessor configs from the model directory, or from the tokenizer directory the launcher resolved. The engine's `mm_processor_kwargs` are applied as overrides of the preprocessor config; a key the config has no field for fails the launch rather than being ignored.
- The worker advertises `mm_processor=smg` and `mm_media_ref_schemes=http,https,data`, and fetches from any host: vLLM's `--allowed-media-domains` and `--allowed-local-media-path` do not apply, and `file` URLs are never accepted.
- `--mm-fetch-timeout-ms` and `--mm-video-fetch-timeout-ms` set the worker's download budgets (10 and 30 seconds by default); each budget covers one fetch attempt on one URL, from connecting through the last byte, not decoding or inference. `--mm-fetch-max-retries` (default `0`, a single attempt) lets the worker retry a transient fetch failure, with the waits between attempts starting at `--mm-fetch-initial-backoff-ms` and capped at `--mm-fetch-max-backoff-ms`, exactly as on the gateway (see [Sizes and Timeouts](#sizes-and-timeouts)).
- JPEGs decode with libjpeg-turbo when the worker's process can load it, as on the gateway (see [JPEG decoding](#performance)). `--mm-turbojpeg` sets what happens when the process cannot: `prefer` (the default) warns once at startup and decodes with the pure-Rust fallback, whose pixels differ from the reference decoder's by a few levels; `require` refuses to start the worker, with an error naming the missing library. A worker given neither the flag nor `SMG_VLLM_MM_TURBOJPEG` reads `SMG_MM_TURBOJPEG` from its own environment, as the gateway does; an unreadable value under any of these names stops startup rather than passing as the default.
- `--mm-max-inflight` and `--mm-max-item-bytes` apply as above. `--mm-max-items` overrides the model's built-in per-request limits rather than vLLM's `--limit-mm-per-prompt`, but the engine's limits stay a ceiling: where the engine reports them, the pipeline never admits more items of a modality than the engine's own server takes. `SMG_VLLM_MM_MAX_VIDEO_FRAMES` can lower, never raise, the engine frame budget Gemma 4 clips are sampled under (see [Frame Sampling](#frame-sampling)). The Redis sidecar settings are not used.
- The engine's video-loader settings (`VLLM_VIDEO_LOADER_BACKEND`, the sampling entries of `--media-io-kwargs`) must not change how the pipeline samples a clip: a setting the model's sampler cannot follow refuses the worker's start, and a MiniMax-M3 worker takes a stated `video.fps` from 0.2 to 5.0 as its sampling rate (see [Frame Sampling](#frame-sampling)).
- An engine that normalizes pixels on device (vLLM's `mm_device_do_normalize`, on by default for the Qwen-VL family) takes raw `uint8` pixels, and the pipeline writes those for it. A model whose processor produces only normalized floats is refused at startup under that setting: start the engine with `--mm-device-do-normalize=false` or use `inprocess`. Otherwise pixels are written in the engine's own dtype.
- The in-flight cap, the saturation refusal, and the PD prefill leg's `media_identity` behave as with the Python backends.

### SMG's Pipeline on the SGLang Servicer

SGLang gRPC workers can run the same pipeline: with `SMG_SGLANG_MM_PROCESSOR=smg` in its environment (on the [Rust SGLang servicer](../../getting-started/grpc-workers.md#rust-sglang-servicer), the default implementation), the worker fetches, decodes, preprocesses and expands forwarded image and video references itself and hands the scheduler the tensors SGLang's own processor would build. The router treats such a worker as one that processes media references (see [Where Media Is Processed](#where-media-is-processed)), so an SGLang worker can serve video and mixed image-and-video requests — modalities router-preprocessed SGLang media never include (see [Engine Support](#engine-support)).

```bash
SMG_SGLANG_MM_PROCESSOR=smg python -m sglang.launch_server \
  --model-path zai-org/GLM-5.3-Flash --grpc-mode --port 50051
```

- The processor serves GLM-5.3-Flash and MiniMax-M3 (M3.1 included); a model outside these families refuses the worker's start with an error naming the supported ones. The variable takes `smg` or stays unset; any other value fails startup.
- It takes image and video references, mixed in one request in either order; never audio, raw media bytes, or preprocessed tensors. Per-item hints (`fps`, `max_long_side_pixel`) and a `detail` the family reads never ride to an SGLang worker: a hinted request SMG can serve is preprocessed on the router instead (see [Where Media Is Processed](#where-media-is-processed)).
- It needs the worker's tokenizer directory for placeholder expansion, and it cannot be combined with encode disaggregation (`--language-only`): either gap refuses the worker's start.
- `SMG_SGLANG_MM_MAX_INFLIGHT` (default `64`) caps the preprocessing jobs the worker runs at once; further requests wait on the cap, and an aborted request keeps its slot until its decoder actually finishes. `SMG_SGLANG_MM_DTYPE` sets the dtype the pixel tensors are written in — `float32`, `bfloat16` or `float16` — and defaults to the engine's own model dtype (an engine dtype outside those three keeps `float32`, with a warning).
- The worker advertises `mm_processor=smg` and `mm_media_ref_schemes=http,https,data`, and fetches from any host, so restrict its outbound network access for untrusted clients; `file` URLs are never accepted. The worker holds a request to the engine's own per-modality item limits (`--limit-mm-data-per-request`). JPEG decoding follows `SMG_MM_TURBOJPEG` read from the worker's own environment, as on the gateway (see [JPEG decoding](#performance)).
- Each fetch attempt has a 10-second budget per image URL and 30 seconds per video URL (`SMG_SGLANG_MM_FETCH_TIMEOUT_MS`, `SMG_SGLANG_MM_VIDEO_FETCH_TIMEOUT_MS`), and `SMG_SGLANG_MM_FETCH_MAX_RETRIES` (default `0`, a single attempt) lets the worker retry a transient fetch failure, with the waits between attempts starting at `SMG_SGLANG_MM_FETCH_INITIAL_BACKOFF_MS` and capped at `SMG_SGLANG_MM_FETCH_MAX_BACKOFF_MS`, exactly as on the gateway (see [Sizes and Timeouts](#sizes-and-timeouts)). Each of the five settings reads the matching `SMG_MM_*` variable from the worker's own environment when its own name is unset. An SGLang EPD encode worker (see [EPD](#epd-encode-prefill-decode)) fetches under the same settings.
- MiniMax-M3 images and frames are sized and resized the way SGLang's own processor sizes them, which differs from vLLM's source-size policy, so answers can differ between a vLLM and an SGLang worker serving the same checkpoint.

On a prefill-decode pair, both legs carry the references and each side normally processes them itself, in parallel. When both workers advertise the same media-reuse fingerprint (the same model, processor and media configuration), the prefill leg answers first with the processed identity — the expanded prompt tokens and per-item feature hashes, no pixels — and SMG waits up to five seconds for it and hands it to the decode leg, which then skips its own fetching and processing. When no usable identity arrives — the prefill's processing outlasts the wait, or validation fails — the decode leg processes its own references only after waiting, instead of in parallel with the prefill's processing, so a slow fetch or a long clip can take up to about five seconds longer than without reuse; `SMG_SGLANG_PD_MEDIA_REUSE=0` on the workers turns reuse off and keeps the two legs processing in parallel. A mixed image-and-video request or one with `n > 1` never uses reuse: both legs process the references.

---

## Supported Models

SMG picks a model's processor from the model name and its `config.json` `model_type`. These families have vision support. Most families set no per-request media count of their own (*no limit of its own* below): such a modality is bounded by the deployment's [media-count settings](#media-counts), never above the per-request limit the model's workers advertise for their engine; with neither, the context length is the practical bound. The counts in the table are the limits a family keeps of its own:

| Model family | Images | Video | Worker-side expansion on vLLM |
|--------------|--------|-------|-------------------------------|
| Qwen3-VL, Qwen3.5, Qwen3.6, Qwen4-Exp (`qwen4_exp`) | No limit of its own | No limit of its own ¹ | Images and video |
| Qwen2-VL, Qwen2.5-VL | No limit of its own | No limit of its own ¹ | — |
| Qwen3-Omni | No limit of its own | No limit of its own | Images, video, and audio |
| Qwen2.5-Omni (`qwen2_5_omni`) | No limit of its own | No limit of its own | Images, video, and audio |
| EXAONE 4.5 (`exaone4_5`) | No limit of its own | No limit of its own ¹ | — |
| Cosmos3-Omni (`cosmos3_omni`) | No limit of its own | No limit of its own ¹ | Images and video |
| LFM2-VL (`lfm2_vl`) | No limit of its own | — | Images |
| LFM3-VL (`lfm3_vl`) | No limit of its own | No limit of its own ¹ | Images and video |
| MiniMax-M3 | 200 | 20 clips ¹ | Images and video ² |
| Muse Spark ⁴ | No limit of its own | No limit of its own | — |
| Nemotron-H Omni ⁴ | No limit of its own | No limit of its own | — |
| GLM-5.3-Flash | 64 | 2 clips ¹ | Images |
| Kimi-K3 | No limit of its own | — | — ³ |
| Kimi-K2.5 | No limit of its own | — | — |
| DeepSeek-V4.1 | No limit of its own | — | Images |
| Mistral 3 (`mistral3`) ⁶ | No limit of its own | — | Images |
| Step3-VL (`step3_vl`, `step5_vl`, `step3p7`) | 8 | — | Images |
| HunYuan-VL (`hunyuan_vl`) | No limit of its own | — | Images |
| dots.ocr (`dots_ocr`) | No limit of its own | — | Images |
| Gemma 4 ⁵ | No limit of its own | No limit of its own ¹ | Images, video, and audio |
| Llama 4 | 8 | — | Images |
| LLaVA 1.5, LLaVA-NeXT | 4 | — | Images |
| Phi-3 and Phi-3.5 vision | 4 | — | — |
| Inkling | No limit of its own (when the checkpoint enables its vision tower) | — | — |
| Inkling2 (`inkling2`, `inkling2_loop`) | 10 | — | — |

¹ When the checkpoint declares the tokens its video layout needs.

² vLLM currently sizes some MiniMax-M3 images differently from SMG, so answers on the two paths can differ.

³ Kimi-K3 media stay on the router path: vLLM's Kimi-K3 processor expands a different anchor than the one SMG renders.

⁴ Muse Spark and Nemotron-H Omni media are served on TokenSpeed workers only: the tensors are packed in a layout the other engines do not read. Each Muse Spark checkpoint's config declares the modalities it takes: images with `image_token_id`, video with `video_token_id`, and audio with the audio tower (an `audio_config` plus `audio_token_id`). Every Nemotron-H Omni checkpoint takes images and video, and a checkpoint whose config carries the sound tower (`sound_config`) also takes audio; a config whose vision or sound geometry differs from the one SMG's processors implement for the family is refused rather than served with the wrong grids.

⁵ Each Gemma 4 checkpoint's config declares the modalities it takes: images with `image_token_id` (and its begin/end marker tokens), video with `video_token_id`, and audio with the audio tower (an `audio_config` plus `audio_token_id`).

⁶ A `mistral3` checkpoint whose `config.json` `architectures` lists LightOnOCR (`LightOnOCRForConditionalGeneration`) is excluded: the serving engine prepares that architecture's images in a flat layout of its own, so SMG treats the checkpoint as a model without a processor, whose media can only go to a worker that processes media itself (see [Request Flow](#request-flow)). A checkpoint that ships `tekken.json` and no `config.json` is still served: SMG derives the family's image geometry from the file's `image` block (or, up to tekken v11, its deprecated `multimodal` block); a tekken file without one is read as text-only.

The worker-side expansion column is the opt-in for vLLM's own processor (`--mm-processor inprocess` or `redis`). A model whose media-processing workers all run SMG's own pipeline — `--mm-processor smg` on vLLM, or `SMG_SGLANG_MM_PROCESSOR=smg` on SGLang — forwards image and video references regardless of the column: that pipeline expands any family in this table the way the router would (see [Where Media Is Processed](#where-media-is-processed)).

Audio (`audio_url`, `input_audio`) is accepted on TokenSpeed workers for Qwen3-Omni, Qwen3-ASR, Inkling, Muse Spark, and Nemotron-H Omni. On the vLLM worker path, audio is accepted for the families that opt their audio anchor in for worker-side expansion — Qwen3-Omni, Qwen3-ASR, Qwen2.5-Omni, and Gemma 4 — and the clips are forwarded as media references to a worker running `--mm-processor inprocess` or `redis` (see [Where Media Is Processed](#where-media-is-processed)). Inkling, Muse Spark, and Nemotron-H Omni audio is served on TokenSpeed workers only. None of these families sets an audio-clip count of its own: `SMG_AUDIO_MAX_COUNT` and the engine's advertised limit bound the count.

Nemotron 3.5 Transcribe checkpoints (matched by the checkpoint name, or the `Nemotron3_5TranscribeForConditionalGeneration` architecture) take audio only, preprocessed on the router and sent as tensors to a vLLM gRPC worker with the engine's native support for the architecture — the worker runs `--mm-processor off` and takes the prepared tensors. Each clip is downmixed and resampled to 16 kHz and expands one `<|audio|>` placeholder run; mel extraction stays in the model's audio tower, and a request can carry several clips — up to the family's own limit of 10 (see [Media Counts](#media-counts)). `/v1/audio/transcriptions` serves such a checkpoint too, as a chat request with the uploaded file in an `input_audio` part, though not on a PD or EPD router.

Muse Spark serves audio on checkpoints that ship the audio tower; each clip is resampled to 24 kHz and zero-padded to a whole number of audio tokens (1,920 samples per token), and the clip's placeholder run in the prompt is that token count.

Nemotron-H Omni serves audio on checkpoints whose config carries the sound tower (`sound_config`). Each audio input is resampled to the sound tower's `sampling_rate` and split into clips of at most 30 seconds, and its placeholder run in the prompt is one token per encoder position — each clip's mel frames (one per 160 samples) after the encoder's 8x subsampling. Audio longer than 600 seconds is refused, matching vLLM's default audio-decode limit.

Gemma 4 serves audio on checkpoints that ship the audio tower; Qwen2.5-Omni serves it on every checkpoint. SMG has no audio preprocessor for either family, so their clips are never preprocessed on the router: they are forwarded as media references (an `input_audio` part as a base64 `data:` URL) to a worker running `--mm-processor inprocess` or `redis`, and the engine's own processor fetches and expands them (see [Where Media Is Processed](#where-media-is-processed)).

### Engine Support

| gRPC engine | Images | Video | Audio | What SMG sends |
|-------------|--------|-------|-------|----------------|
| vLLM | :material-check: | :material-check: | Media references; preprocessed tensors for Nemotron 3.5 Transcribe | Preprocessed tensors with per-item content hashes, or media references on the worker path |
| TokenSpeed | :material-check: | :material-check: | :material-check: | Preprocessed tensors, one set per item |
| SGLang | :material-check: | Media references only | :material-close: | Preprocessed pixel tensors, or media references on the worker path |
| TensorRT-LLM | :material-check: | :material-close: | :material-close: | The original image bytes |
| MLX | :material-close: | :material-close: | :material-close: | — |

vLLM and TokenSpeed take several modalities in one request, such as images and video together; on the worker path, an SGLang worker running [SMG's own pipeline](#smgs-pipeline-on-the-sglang-servicer) takes images and video together too. A modality the selected engine does not take is refused with 400 `multimodal_not_supported`.

---

## Video

### Decoding

SMG decodes video on the gateway. The default build decodes with the `ffmpeg` executable, which must be on the gateway's `PATH`. `ffprobe` is optional: SMG probes clip metadata with it when present, and a gateway with ffmpeg alone decodes every clip. Builds with the `opencv-video` feature decode with OpenCV first and fall back to ffmpeg. The SMG container image is built with `opencv-video` and ships ffmpeg; the PyPI wheels are built without `opencv-video`.

A gateway that cannot decode video at all — no working ffmpeg on `PATH` in a build without `opencv-video`, or `SMG_VIDEO_DECODE_BACKEND` naming a backend it cannot run — still starts and serves everything else, logging one startup warning that names the gap. A request carrying a video part the router would preprocess is refused with 400 `invalid_multimodal_request` before any of the request's media is fetched or decoded, and the error message names the same gap (for example `ffmpeg executable not found; install ffmpeg to decode video_url inputs`). Images and audio are unaffected, as are video references forwarded to a worker that processes media itself (see [Where Media Is Processed](#where-media-is-processed)). The decoder check runs once per process, so installing ffmpeg while the gateway runs takes effect at the next start.

| Setting | Default | Description |
|---------|---------|-------------|
| `SMG_VIDEO_DECODE_BACKEND` | `auto` | `auto`, `opencv` (needs `opencv-video`), or `ffmpeg` |
| `SMG_VIDEO_PROCESS_TIMEOUT_SECS` | `30` | Time limit for each `ffprobe` or `ffmpeg` run and each OpenCV decode |
| `SMG_VIDEO_MAX_DECODED_BYTES` | 1 GiB | Cap on a clip's decoded RGB frames |

Concurrent decodes share one CPU budget: each ffmpeg or OpenCV decode gets fewer threads as more run at once.

### Frame Sampling

| | Default | Per-request override |
|---|---------|----------------------|
| Frame rate | The model's reference rate: 1 fps for MiniMax-M3 (on SMG's own pipeline, the engine's start can state the rate instead — see below), the video processor config's `fps` for Muse Spark (default 2), 2 fps for other models. Gemma 4 and Nemotron-H Omni sample by frame count, not rate; a rate stated for the whole request lowers their frame budget (see below). | `video_url.fps`, from 0.2 to 5.0 |
| Frame count | Clip duration times the frame rate, kept within 4 to 768 frames. Muse Spark instead follows the checkpoint's video processor config, GLM-5.3-Flash its family's own loader rule, and Gemma 4 and Nemotron-H Omni follow vLLM's default loader rule of at most 32 frames (see below). | — |
| Frame placement | Spread evenly from the first frame to the last. MiniMax-M3 takes one frame per interval from the start and always keeps the last frame, as its reference does. GLM-5.3-Flash picks frames with its family's loader walk, and Gemma 4 and Nemotron-H Omni keep every frame of a clip within their frame budget (see below). | — |
| Frame size | Set by the model's processor | `video_url.max_long_side_pixel`: a multiple of 28 from 150 to 3584, applied to the decoded frames |

`fps` and `max_long_side_pixel` are MiniMax-M3 extensions to the OpenAI content part, and SMG applies them for any model. Under `--mm-processing auto`, a part with either hint keeps the request on the router. Under `worker`, the hints ride the forwarded references when every media-processing worker of the model applies them itself (a vLLM worker running SMG's own pipeline, advertising `mm_item_hints` — never an SGLang worker); otherwise the request is preprocessed on the router when SMG can apply the hints itself, and refused with 400 `multimodal_hint_unsupported_in_worker_mode` when it cannot (see [Where Media Is Processed](#where-media-is-processed)).

A request can also state its clips' sampling as a whole, in `media_io_kwargs.video`: a `fps` from 0.2 to 5.0 acts as the sampling rate where a part states none (Gemma 4 and Nemotron-H Omni read any positive rate, as a frame-budget cut — see below), and a `num_frames` from 1 up to the frame budget in force lowers that budget for Gemma 4 and Nemotron-H Omni clips; neither value raises a budget or refuses the request when out of range.

`image_url.max_long_side_pixel` caps an image's long side. On MiniMax-M3, any positive value is accepted, and an image without the hint gets the default cap of 2016. SMG plans the output size from the source dimensions the way the model's own processor does, keeping the aspect ratio: an image whose area is below 168 × 168 pixels or whose short side is below 168 is enlarged until it meets both floors, both sides are rounded up to the next multiple of 28 to fit the patch grid, and an image whose long side then exceeds the cap is shrunk so that side lands on the largest multiple of 28 within the cap (no side goes below one 28-pixel cell). An image this plan cannot hold — the planned size would exceed 12,845,056 pixels, or the long side is more than 200 times the short side, in the source or in the plan — is planned by a plainer rule instead: an image whose long side exceeds the cap is shrunk to the cap; otherwise an image whose short side is below 112 is enlarged until that side reaches 112, even if its long side then exceeds the cap; both sides are then rounded to the nearest multiple of 28, which can leave the final long side slightly above the cap. An image whose planned size exceeds 12,845,056 pixels is refused with `media_too_large` before it is decoded.

On MiniMax-M3, OpenAI's `detail` field picks the long-side cap instead of the default: `low` caps an image at 672 and `high` at 3584 (the hintless default stays 2016), and a video frame at 504 or 1288 (672 without it); a part's own `max_long_side_pixel` still comes first, and `auto` or `default` counts as unset. The request can state them for all its media at once with `mm_processor_kwargs.detail` and `mm_processor_kwargs.max_long_side_pixel` (left unread when the request also carries `images_kwargs` or `videos_kwargs`). A clip's sampled frames are also held to a merged-pixel budget of 301,056,000 — scaled width times height times the clip's temporal groups (sampled frames in pairs) — and refused over it. Other families read no `detail`: it changes nothing on the router path and is dropped from forwarded references (see [Where Media Is Processed](#where-media-is-processed)).

On other model families, `image_url.max_long_side_pixel` must be a positive multiple of 28 and only shrinks an image whose long side exceeds it. Video frames follow the rule in the table above for every model.

```json
{"type": "video_url", "video_url": {"url": "https://example.com/clip.mp4", "fps": 1.0}}
```

Models whose reference processor lays video out in timestamped blocks get the same layout from SMG: Qwen3-VL, GLM-5.3-Flash, Gemma 4, and MiniMax-M3 prompts carry one timestamped block per frame or per temporal group of sampled frames — for GLM-5.3-Flash, each block covers a temporal group of two sampled frames. For MiniMax-M3, SMG also applies the pixel budget per frame and stamps each temporal group with the time of its first sampled frame, as its reference does. A Qwen3-VL clip whose container states a frame count but no frame rate is read at 24 frames a second, the rate the family's reference processor assumes, both for which frames are picked and for the times stamped in the prompt.

MiniMax-M3 clips are walked at 1 fps unless a rate is stated. On a worker running [SMG's own pipeline](#smgs-pipeline-on-the-rust-servicer), the engine's own start can state it: the walk takes a `--media-io-kwargs` `video.fps` from 0.2 to 5.0 as its rate, so a clip is sampled at the rate the engine's own loader would sample it; a rate the request itself states still comes first. vLLM's own default, `video.fps=-1`, states no rate. Any other value — outside that range, or not a number at all — states none either: the worker logs one warning at startup naming `video.fps` and the 0.2-to-5.0 range, and the walk keeps the 1 fps default. A clip whose container states no frame rate gives the walk no clock, whatever rate is stated: its frames are spread evenly within the 4-to-768-frame window instead, and its prompt blocks carry no timestamps, which need the clip's clock.

GLM-5.3-Flash clips follow the family's own loader rule rather than the 4-to-768-frame window: the clip's duration times the sampling rate, truncated to a whole number of frames, up to 2,048. The frames are placed the way the model's reference loader walks a clip — one frame each time the clip's clock reaches the next sampling instant, with the instants spaced at twice the rate, then re-spread evenly when the walk's count misses the target — and each distinct frame is kept once, in temporal groups of two (an odd count repeats the last frame, as the model's processor does). A part's own `fps` hint still overrides the 2 fps rate; a rate the checkpoint's video processor config states does not move it. A clip shorter than one sampling interval (`1 / rate` seconds: half a second at the default rate) gives the rule no frame to pick, so it is refused with 400 `invalid_multimodal_request` before any frames are decoded.

Gemma 4 clips follow vLLM's default loader rule rather than the 4-to-768-frame window: a clip of at most 32 frames keeps every frame, and a longer clip keeps 32 frames spread evenly from the first to the last. A part's own `fps` hint is accepted but does not change which frames are kept. A sampling rate stated for the request's clips as a whole (the request's `media_io_kwargs.video.fps` field) does change them, as it would on the engine's own loader: it lowers a clip's frame budget to the clip's duration times the rate, truncated to whole frames — never above the budget in force, and one frame at least — and that rate is read at any positive value, not held to a part hint's 0.2-to-5.0 range. A clip whose container states no frame rate is read the way that loader reads it, as zero seconds long: under a stated rate it keeps its first frame alone, and the missing rate is never a refusal. Each sampled frame's placeholder group in the prompt is stamped with the frame's time as `MM:SS` — the frame's source index over the clip's frame rate, or its ordinal at 24 fps when the decoder reports no rate.

On a worker running [SMG's own pipeline](#smgs-pipeline-on-the-rust-servicer), a Gemma 4 clip's budget is the engine's own in place of the 32 — vLLM's `--media-io-kwargs` `video.num_frames` when the engine sets it (a non-positive count keeps every frame), else that loader's default — so a clip costs the same tokens as on the engine's own server; `SMG_VLLM_MM_MAX_VIDEO_FRAMES` can only lower that budget.

Nemotron-H Omni clips are sampled under the same vLLM default loader rule as Gemma 4 — a clip of at most 32 frames keeps every frame, a longer clip keeps 32 spread evenly from the first to the last, and a stated sampling rate acts as it does for Gemma 4: a part's own `fps` hint does not change the picks, while a rate stated for the request's clips as a whole lowers the frame budget. The prompt lays the sampled frames out in temporal groups of two (a final odd frame forms a group of its own): each group opens with a text line stamping its frames, such as `Frame 1 sampled at 0.00 seconds and frame 2 sampled at 0.49 seconds:`, followed by the group's image-token run. A frame's stamped time is its source index times the clip's frame interval (1,000 divided by the clip's own frame rate, truncated to whole milliseconds), printed in seconds to two decimals. A clip whose decoder reports no frame rate cannot be stamped, so it is refused.

Muse Spark clips follow the checkpoint's video processor config rather than the 4-to-768-frame window: frames are sampled evenly across the clip at the config's `fps` (default 2), in whole temporal groups of `temporal_patch_size` frames (default 2), up to the config's `num_frames` (default 96; the released checkpoints raise it). A part's own `fps` hint still overrides the sampling rate. The prompt carries one token block per temporal group, stamped with the time of the group's first sampled frame in the config's `frame_timestamp_format` (default `Time: {timestamp:.1f}s`; `Time: {timestamp:.2f}s` on the released checkpoints).

On a worker running [SMG's own pipeline](#smgs-pipeline-on-the-rust-servicer), the engine's own video-loader settings must not make the pipeline sample a clip differently from the engine's own server, so a setting the model's sampler cannot follow refuses the worker's start, with an error naming the settings and the way out: drop them, or process media with `--mm-processor inprocess` or `redis`. The settings in question are `VLLM_VIDEO_LOADER_BACKEND` and the `video.video_backend`, `video.fps`, `video.max_frames`, `video.min_frames`, and `video.temporal_patch_size` entries of `--media-io-kwargs`. A worker that can never be handed a clip — the model does not take video, or the engine's `--limit-mm-per-prompt` leaves no room for one — reads none of these settings and starts as before.

Which settings refuse a start depends on whose loader the family's sampler follows. Gemma 4 samples the way vLLM's default loader does: another loader backend, or a positive `video.fps` (a value that is not a number counts as positive), refuses its start, while a non-positive rate and the per-class keys (`video.max_frames`, `video.min_frames`, `video.temporal_patch_size`), which that loader never reads, pass. The families whose engine loader is registered for their processor class — Qwen3-VL, GLM-5.3-Flash, Qwen3-Omni, and the Qwen2-VL line — are refused under every `--media-io-kwargs` entry above, an explicit `video.video_backend=opencv` included (it swaps their loader for the default one). `VLLM_VIDEO_LOADER_BACKEND` passes for these families: it swaps only the default loader, which is not the one their sampling follows, so a fleet-wide loader setting does not keep them from starting.

MiniMax-M3's interval walk is the walk of such a per-class loader too, but one that reads only the rate among these settings: no entry refuses its start, and a stated `video.fps` is taken as the walk's rate, as above. The models sampled by the default even spread never followed an engine loader, so no reported setting refuses their start. Muse Spark and Nemotron-H Omni media are served on TokenSpeed workers only (see [Supported Models](#supported-models)), so no vLLM worker runs this pipeline for them and these settings never apply to their clips.

Several clips in one request are preprocessed in parallel, and on vLLM a request can carry images and video together.

---

## Limits and Safety

### Media Counts

A few model families keep built-in per-request limits; most declare their media without a count of their own (see [Supported Models](#supported-models)). Either way, SMG never sends more items than the per-request limit the model's workers advertise for their engine: vLLM's `--limit-mm-per-prompt` or SGLang's `--limit-mm-data-per-request`, carried in the `mm_item_limits` worker label as `<modality>=<count>` pairs (for example `audio=1,image=8,video=2`).

SMG consults every registered worker of the model, healthy or not: the smallest limit advertised for a modality applies, and the check runs before any media is fetched, so a request never depends on which worker is picked.

These deployment settings replace a family's own count:

| Setting | Scope | Description |
|---------|-------|-------------|
| `--mm-per-request-image-limit` | Images, every model | Replaces each model's image limit (at least 1), for example to match the engine's `--limit-mm-per-prompt`. Takes precedence over `SMG_IMAGE_MAX_COUNT`. |
| `SMG_IMAGE_MAX_COUNT`, `SMG_VIDEO_MAX_COUNT`, `SMG_AUDIO_MAX_COUNT` | One modality, every model | Environment overrides that raise or lower the limit; unset, zero, or non-numeric values are ignored. |

Neither setting enables a modality the model does not support, and neither raises the limit above what the workers advertise: when you raise a limit, raise the engine's own limit to match. On the worker path, the worker also enforces its own item limits.

### Sizes and Timeouts

| Limit | Default | Setting |
|-------|---------|---------|
| Encoded image | 256 MiB | `SMG_IMAGE_MAX_INPUT_BYTES` |
| Encoded video | 256 MiB | `SMG_VIDEO_MAX_INPUT_BYTES` |
| Encoded audio | 256 MiB | `SMG_AUDIO_MAX_INPUT_BYTES` |
| Decoded image | 512 MiB | Fixed; the libjpeg-turbo path checks it before allocating |
| MiniMax-M3 planned image pixels | 12,845,056 | Fixed; the output size planned from the source dimensions is checked before the image is decoded (see [Frame Sampling](#frame-sampling)) |
| MiniMax-M3 merged video pixels per clip | 301,056,000 | Fixed; scaled width × height × temporal groups (see [Frame Sampling](#frame-sampling)) |
| Decoded video frames | 1 GiB | `SMG_VIDEO_MAX_DECODED_BYTES` |
| Inkling image patches per request | 32,768 | `in_patch_limit` in the preprocessor config |
| Feature tokens per media item | The engine's encoder budget | Not an SMG setting; the smallest `mm_encoder_budget` a model's workers advertise (see [Per-Item Encoder Budget](#per-item-encoder-budget)) |
| Media fetch | 10 seconds per image or audio URL, 30 per video URL, for each fetch attempt | `--mm-fetch-timeout-ms`, `--mm-video-fetch-timeout-ms` (`SMG_MM_FETCH_TIMEOUT_MS`, `SMG_MM_VIDEO_FETCH_TIMEOUT_MS`) |
| Media fetch retries | `0` (a single attempt) | `--mm-fetch-max-retries` (`SMG_MM_FETCH_MAX_RETRIES`) |

A fetch that fails transiently — the attempt's budget ran out, the transfer broke or hit a transient transport error, or the origin answered 408, 429, 500, 502, 503, or 504 — fails the request once the configured retries are spent; `--mm-fetch-max-retries` defaults to `0`, so the first failure is final. Failures a retry cannot fix are never retried: a URL that cannot be parsed or resolved, a refused connection or failed TLS handshake, a redirect or host-policy refusal, an origin answer with any other failing status, or media over a size cap.

Each retry starts over from the request's URL, is admitted under the same host policy, and gets the full fetch budget of its own, so a fetch can take up to the number of attempts times the budget, plus the waits between attempts: those grow exponentially, with jitter, from `--mm-fetch-initial-backoff-ms` (default `50`; `SMG_MM_FETCH_INITIAL_BACKOFF_MS`) and are capped at `--mm-fetch-max-backoff-ms` (default `5000`, which must be at least the initial backoff; `SMG_MM_FETCH_MAX_BACKOFF_MS`). These settings govern the gateway's own fetches; a worker running SMG's pipeline reads its own (see [Worker-Side Processing on vLLM](#worker-side-processing-on-vllm) and [SMG's Pipeline on the SGLang Servicer](#smgs-pipeline-on-the-sglang-servicer)).

!!! note "Where the gateway fetches media from"
    When SMG preprocesses media, it fetches the `http://` and `https://` URLs a request names under a host policy. A URL that names or resolves to a loopback, link-local, private or otherwise non-public address is refused before anything is connected, so a gateway fetching on a client's behalf cannot be made to reach what only it can reach; `--mm-allow-private-media-hosts` (`SMG_MM_ALLOW_PRIVATE_MEDIA_HOSTS`) admits such origins for a deployment whose media lives inside. `--mm-allowed-media-domains` restricts fetches to the named hosts, every redirect hop included; without it, any host the address policy passes is fetched, so for untrusted clients name the hosts or restrict the gateway's outbound network access. On the worker path, vLLM's `--allowed-media-domains` applies with the `inprocess` and `redis` processors; a worker running `--mm-processor smg` also fetches from any host, so restrict its outbound access the same way.

### Per-Item Encoder Budget

A multimodal engine sizes its encoder cache for the largest single item its own processor can produce and never schedules an item above that budget: a request carrying one would sit in the engine with no output until the client gives up. vLLM gRPC workers advertise the budget in the `mm_encoder_budget` label — the "budget of N tokens" of the engine's encoder-cache start-up line — counted in feature tokens, the per-item count that preprocessing produces (step 5 under [Request Flow](#request-flow)).

When SMG preprocesses the media, it holds every item to the smallest budget the model's registered workers advertise, healthy or not, and refuses an item above it with 400 `multimodal_item_too_large`. The message names the item, its feature-token count — for a video, also the frames it was sampled to — and the budget in the same units:

```text
video item 2 of 2 is 192001 feature tokens (900 sampled frames), above the
192000-token encoder budget the engine can place for one item; sample fewer
frames (a lower fps) or send a shorter clip
```

An image is held to the budget twice: on the count its header's dimensions alone give, before any of the request's images is decoded or any tensor built, and again on the count its preprocessing produced. A video or audio item is checked on the produced count only. To bring an item under the budget, send a smaller image, sample fewer frames (a lower per-request `fps`, see [Frame Sampling](#frame-sampling)), or send a shorter clip; the budget itself is the engine's own, not an SMG setting.

When none of a model's workers advertises a budget — a text-only engine, an engine whose budget cannot be derived, or an engine other than vLLM over gRPC — SMG does not check items, and an oversized one is left to the engine. On the worker path, a worker running `--mm-processor smg` holds forwarded items to its own engine's budget before they reach the engine and refuses them with a 400 naming the same numbers; with `inprocess` and `redis`, vLLM's own front end enforces its budget.

### In-Flight Media Budget

`--multimodal-max-inflight-bytes` caps the bytes of preprocessed media SMG holds for engines at once. A request that fits waits up to 2 seconds for room and then gets 429 `multimodal_inflight_budget`. A request larger than the whole budget gets 413 `multimodal_payload_too_large` right away. A waiting request still holds its media, and the waiting queue is capped at one budget (a request that would overfill it gets 429 right away), so size memory for about twice the value. Unset leaves the budget unbounded; the budget is counted in whole KiB, so a value under 1024 (zero included) is refused rather than read as unset.

### Errors

Multimodal errors use the standard error body (`{"error": {"type": ..., "code": ..., "message": ...}}`), and the code is also sent in the `X-SMG-Error-Code` header.

| Status | Code | Cause |
|--------|------|-------|
| 400 | `unsupported_content_part` | A content part type the gRPC path does not know; a media part in an assistant message; a media part in a system, developer, or root message the chat template renders as text alone; or, on SGLang EPD's prepared-input path, a media part anywhere but a user or tool message (see [Request Flow](#request-flow)) |
| 400 | `invalid_multimodal_request` | The model does not take the modality, the request has too many items, the request carries a video part the gateway would decode but cannot (see [Decoding](#decoding)), or the model has no multimodal processor under `--mm-processing router` (the other modes may send its media to a worker that processes media itself — see [Request Flow](#request-flow)); an over-limit refusal names the limit and what set it (for example `the request carries 11 image items, above this model's limit of 10 (--mm-per-request-image-limit)`). Also media the request got wrong as it sent it: a URL that cannot be parsed or names a scheme or host the policy refuses, a malformed `data:` URL, a payload that is not the media it claims to be, a clip too short for the model's video sampling (see [Frame Sampling](#frame-sampling)), or an invalid `fps` or `max_long_side_pixel` |
| 400 | `multimodal_prompt_contract_mismatch` | The rendered prompt does not hold exactly one anchor per media item: a chat template that drops media, or a literal anchor token in user text |
| 400 | `media_fetch_failed` | The request's own media failed to fetch: a host that cannot be resolved, a host that refuses the connection, an origin 4xx, or a redirect to a refused host or over the redirect limit |
| 400 | `media_too_large` | The media is over a size cap: its encoded bytes, its decoded bytes, a MiniMax-M3 image's planned size over the pixel budget, or the image decoder's own limits (see [Sizes and Timeouts](#sizes-and-timeouts)) |
| 400 | `multimodal_item_too_large` | One media item needs more feature tokens than the engine can place for a single item; the message names the item's feature-token count and the budget (see [Per-Item Encoder Budget](#per-item-encoder-budget)) |
| 400 | `multimodal_processing_failed` | Preprocessing failed, or a processing failure the media codes do not cover |
| 400 | `multimodal_not_supported` | The selected engine does not take the modality; media references cannot reach the worker (ZMQ, TokenSpeed EPD encode workers, or audio to a worker running the gateway's own `smg` pipeline); or the model has no processor and the chat template the request renders through takes one string per message, so nothing would anchor the media in the prompt — refused before any render or fetch (see [Request Flow](#request-flow)) |
| 400 | `multimodal_worker_processing_unsupported_model` | `--mm-processing worker`, the engine's own processor cannot expand the model's anchor, and not every media-processing worker of the model runs SMG's own pipeline (`mm_processor=smg`), which expands it |
| 400 | `multimodal_hint_unsupported_in_worker_mode` | `--mm-processing worker`, and a part carries an `fps`, `max_long_side_pixel`, or applicable `detail` hint that neither side can apply: not every media-processing worker of the model applies hints itself (`mm_item_hints` / `mm_item_detail`), and SMG cannot preprocess the request (it has no processor for the model's family, or an item's modality is one only a worker can process); also a forwarded hinted request whose worker selection has no hint-applying worker |
| 400 | `media_ref_too_large` | Worker path: an inline `data:` payload is above the byte cap |
| 400 | `media_ref_scheme_not_accepted` | Worker path: the selected worker does not fetch that URL scheme |
| 413 | `multimodal_payload_too_large` | The request's media exceed the whole in-flight budget |
| 429 | `multimodal_inflight_budget` | The in-flight budget stayed full for 2 seconds, or the queue waiting for it was full |
| 500 | `multimodal_processing_failed` | The gateway's own failure: an audio decoder it cannot run (for example `SMG_AUDIO_DECODE_BACKEND=ffmpeg` with no ffmpeg on the gateway), a scratch file or decoder process that failed on the gateway's side, or a decode or preprocessing task that died |
| 502 | `media_fetch_failed` | The media's host failed for now: the fetch timed out, the origin answered 5xx, or the transfer broke |
| 503 | `no_media_ref_capable_worker` | `--mm-processing worker`, and no worker of the model advertises a media processor |

While `no_media_ref_capable_worker` holds for a model with a worker that reports a vision encoder, the ready body of [`/readiness`](../reliability/health-checks.md#gateway-probe-endpoints) names the model under `models_without_media_processing`; the status stays ready, and the model leaves the list once a worker of it that processes media references registers.

The status under `media_fetch_failed` tells whose fault the failure is: a 400 is the request's own mistake to fix; a 502 is the media host's trouble for now, so the client can retry later. Where SMG's own pipeline fetches, a fetch that fails transiently spends any retries `--mm-fetch-max-retries` grants (none by default; see [Sizes and Timeouts](#sizes-and-timeouts)) before either status is returned; the last attempt's failure decides the split, so an origin that kept answering 408 or 429 still ends as the 400. SMG never retries the request itself — a retried request would fetch from the same host again — and a worker that reports a media failure stays healthy and in rotation: the failure never counts against its circuit breaker. The split applies wherever SMG's own pipeline fetches — on the router, or on a worker running `--mm-processor smg` (vLLM) or `SMG_SGLANG_MM_PROCESSOR=smg` (SGLang) — and, on the Rust servicer, to a `--mm-processor inprocess` fetch that fails for the reference's own reason. The Python servicer's `inprocess` and the `redis` sidecar answer as described under [Worker-Side Processing on vLLM](#worker-side-processing-on-vllm).

When a worker reports a failed fetch under this split, the message the client reads is the gateway's own sentence for whose fault it is: the 400 says to check the reference and what it leads to; the 502 says the host did not answer in time or failed, and a retry may succeed. The worker's own words stay on the gateway's log line. Every other media failure a worker reports, such as `invalid_multimodal_request` or `media_too_large`, keeps the worker's words, which describe the request's payload.

Prefill-decode deployments add three codes, listed under [Prefill-Decode Disaggregation](#prefill-decode-disaggregation).

---

## Performance

- **Fetch once.** Parts of one request whose payload is identical byte for byte — the same URL, inline `data:` URL, bytes, or file path — with the same settings share one fetch and decode, so an image repeated as several identical data URLs is fetched and decoded once. Duplicates are matched by comparing payloads (looked up by their kind and length, falling back to digests once several distinct payloads share one length) rather than hashing every payload up front.
- **Data URL fast path.** `data:image/...` URLs go straight to the base64 decoder without a full URL parse, which matters for large inline images.
- **Parallel preprocessing.** Modality batches are preprocessed concurrently. Within a batch, processors built on the Qwen-VL pipeline (Qwen2-VL through Qwen3-VL, Qwen3-Omni, MiniMax-M3) split the images across cores, and video clips run in parallel. A batch's still-encoded images are also decoded in parallel on the preprocessing pool before preprocessing starts — a repeated image only once — instead of one photo after another.
- **Pixel cache.** `--mm-pixel-cache-mb` gives SMG a host-memory LRU cache of preprocessed images, keyed by the image's content hash and a fingerprint of the model and its preprocessing config. It serves single-image requests and, for the Qwen2-VL, Qwen2.5-VL, and Qwen3-VL family processors, requests with fewer than 32 images, where each image is cached on its own and a repeated image is preprocessed once. The cache is off by default.
- **JPEG decoding.** Where SMG's own pipeline decodes — on the gateway, and on a worker running [`--mm-processor smg`](#smgs-pipeline-on-the-rust-servicer) — JPEGs are decoded with libjpeg-turbo using Pillow's defaults when the process can load `libturbojpeg`, so the pixels match those of an engine that decodes with Pillow, as vLLM does. A process without the library warns once at startup and decodes with a pure-Rust fallback that can differ by a few levels per pixel; on the gateway, the [`smg_mm_turbojpeg_available`](../../reference/metrics.md#smg_mm_turbojpeg_available) gauge also reads `0`. To refuse to serve JPEGs with the fallback, set the TurboJPEG policy to `require`: a process that cannot load the library then refuses to start. The gateway's policy is [`--mm-turbojpeg`](../../reference/configuration.md#media-processing-and-limits) (env `SMG_MM_TURBOJPEG`); a worker running the `smg` processor has its own `--mm-turbojpeg` / `SMG_VLLM_MM_TURBOJPEG`. The policy governs only SMG's pipeline: workers running `inprocess` or `redis` decode with vLLM's own processor.
- **16-bit decoding.** Where SMG's own pipeline decodes, an image stored at 16 bits a sample (a 16-bit PNG, for example) is brought down to the 8 bits a sample the engines take, exactly as the engine's own loader converts it. Grayscale stored without an alpha channel has each sample clipped to 255, not scaled; every other 16-bit layout — truecolor with or without alpha, and grayscale stored with an alpha channel — keeps the high byte of each sample. The clip means a 16-bit grayscale photograph, nearly all of whose samples sit above 255, reaches the model almost entirely white, on the gateway and the worker alike: those are the pixels the engine's own loader produces for the same file, not a decode fault, and no setting changes them.
- **Transparency.** Where SMG's own pipeline decodes, an image with transparency — an alpha channel, a PNG `tRNS` color key, or a GIF's transparent index — is decoded under the destination engine's own rule: what that engine's image loader does with an alpha channel before its processor runs. For vLLM workers, transparent pixels are composited over opaque white; a color key is expanded into an alpha channel and composited the same way, and in a 16-bit PNG the key is matched by its low bytes against the samples brought down to 8 bits (see **16-bit decoding** above). For SGLang workers, the alpha channel is dropped: every pixel keeps its stored color (a fully transparent pixel usually reads as black), and a color key or transparent index is ignored. TokenSpeed workers take the gateway's tensors, so their images stay as decoded, alpha included, for the model's processor to handle; an engine these rules do not name gets the image as decoded too. Kimi-K3, Inkling2, and Muse Spark images keep the decoded alpha whatever the engine: their reference processors are handed the image as decoded and handle alpha themselves — Kimi-K3 and Inkling2 composite transparent pixels over their models' own backgrounds in the processor, and Muse Spark drops the channel there. On the router path, the rule is resolved before any image is decoded, from every worker the request can be routed to: when they all run one engine, that engine's rule applies; a model whose routable workers mix engines, or has none, keeps its images as decoded. A worker running SMG's own pipeline ([vLLM](#smgs-pipeline-on-the-rust-servicer) or [SGLang](#smgs-pipeline-on-the-sglang-servicer)) applies its own engine's rule. The rule is part of each image's content hash, so the pixel cache and the engines' own caches keyed on those hashes never serve one rule's pixels for another's.

---

## Tensor Transport

`--multimodal-tensor-transport` chooses how preprocessed tensors reach the worker:

| Mode | Behavior |
|------|----------|
| `inline` (default) | Tensor bytes travel in the gRPC message. |
| `shm` | Tensors of at least `--multimodal-shm-min-bytes` (default 64 KiB) go through `/dev/shm` whenever SMG can write it. You assert that the worker shares it. |
| `auto` | Like `shm`, but only when the worker is verified to share SMG's `/dev/shm`: its `shm_namespace_id` label (`<boot_id>:<st_dev of /dev/shm>`) must equal SMG's own. |
| `rdma` | Pixel tensors for TokenSpeed workers travel over the NIXL RDMA pixel lane. Other tensors, and other engines, stay inline. |

A failed shared-memory write falls back to inline and is counted in `smg_mm_shm_write_failures_total`. The two flags fall back to `SMG_MM_TENSOR_TRANSPORT` and `SMG_MM_SHM_MIN_BYTES` (legacy names `SMG_TOKENSPEED_MM_TENSOR_TRANSPORT` and `SMG_TOKENSPEED_MM_SHM_MIN_BYTES`). The transport is chosen gateway-wide. The worker spec has `multimodal_tensor_transport` and `multimodal_shm_min_bytes` fields, and SMG consults them for the worker that runs the vision encoder (the encode worker in EPD; see the [Admin API](../../reference/api/admin.md#worker-spec)). The RDMA lane is also on or off for the whole gateway.

| Engine | `inline` | `shm` and `auto` | `rdma` |
|--------|----------|------------------|--------|
| vLLM (gRPC) | :material-check: | :material-check: | Falls back to inline |
| TokenSpeed (gRPC, including EPD encode workers) | :material-check: | :material-check: | :material-check: (with an `mm-rdma` build) |
| SGLang, TensorRT-LLM (gRPC) | :material-check: | Inline only | Inline only |
| vLLM, TokenSpeed, SGLang (direct ZMQ) | :material-check: | Inline only | Inline only |

### RDMA Pixel Lane

The RDMA lane stages each pixel tensor in a pre-registered host-memory arena and hands the TokenSpeed worker a small descriptor; the worker pulls the pixels with a one-sided RDMA read.

- Build the `smg` binary with the `mm-rdma` Cargo feature (NIXL). A default build compiles an inert exporter, so every tensor stays inline.
- Turn the lane on with `--multimodal-tensor-transport rdma` (or the legacy `--mm-pixel-rdma`), and set `--rdma-listen-ip` to the gateway's RDMA address. Without a listen IP, the lane stays off.
- The arena defaults to 64 slots of 32 MiB (2 GiB). `SMG_RDMA_POOL_SLOTS` and `SMG_RDMA_SLOT_BYTES` resize it (a slot must hold one image's pixels), and `SMG_RDMA_LISTEN_PORT` (default `18515`) sets the listener port.
- A slot the worker never releases is reclaimed after a TTL derived from the worker's longest hold: `SMG_RDMA_LANDING_WAIT_S` (default 120) plus `SMG_RDMA_READ_TIMEOUT_S` (default 60) plus 30 seconds. `--rdma-slot-ttl-s` overrides it only with a value longer than that hold.
- A tensor that cannot be staged falls back to shared memory or inline.

### Encoder Input Width

vLLM workers receive the pixel tensor as float32 unless `SMG_VLLM_ENCODER_INPUT_DTYPE` asks for `bfloat16` or `float16`, or the worker carries a `multimodal_encoder_dtype` label; the vLLM servicer accepts half-precision media. TokenSpeed workers receive the width they advertise, or bfloat16 when they advertise none; `SMG_TOKENSPEED_ENCODER_INPUT_DTYPE` and the per-modality `SMG_TOKENSPEED_IMAGE_ENCODER_INPUT_DTYPE`, `SMG_TOKENSPEED_VIDEO_ENCODER_INPUT_DTYPE`, and `SMG_TOKENSPEED_AUDIO_ENCODER_INPUT_DTYPE` override it. SGLang workers receive router-preprocessed tensors in the dtype they advertise, or float32 when they advertise none: the SGLang servicer advertises the engine's own model dtype (the `multimodal_encoder_dtype` label over gRPC; over direct ZMQ, the handshake's dtype when the worker's engines all report the same one), so a half-precision model's tensors arrive as `bfloat16` or `float16`. On the worker path its own pipeline writes the dtype `SMG_SGLANG_MM_DTYPE` resolves (see [SMG's Pipeline on the SGLang Servicer](#smgs-pipeline-on-the-sglang-servicer)).

---

## Other Paths

### Direct ZMQ Backends

vLLM, TokenSpeed, and SGLang workers reached over the direct ZMQ backend take router-preprocessed media, sent inline. Media references, shared memory, and RDMA are not available on this wire. See [ZMQ Workers](../../getting-started/zmq-workers.md).

On TokenSpeed, media whose `image_grid_thw` or `video_grid_thw` tensors feed M-RoPE positions are served only for the Qwen3.5 lineage (Qwen3.5, Qwen3.5-MoE, Qwen4-Exp): SMG computes the lineage's M-RoPE position table itself, as the engine's input processor would, provided the engine's handshake declares the checkpoint's `spatial_merge_size`, `image_token_id`, and `video_token_id`. When a lineage engine's handshake omits any of them, every multimodal request is refused with a 400. Media of other M-RoPE families (such as Qwen3-VL or Qwen3-Omni) are refused with a 400; serve those models over gRPC. Muse Spark's grid tensors only describe the vision patch layout, so its images and video pass.

On SGLang, images are served with the same router-preprocessed payload a gRPC SGLang worker gets; video and audio are refused with 400 `multimodal_not_supported`. SGLang video is served over gRPC only, on workers that process media references themselves (see [Engine Support](#engine-support)).

### Prefill-Decode Disaggregation

With prefill-decode disaggregation, media are normally processed once, for the prefill leg:

- **Router path.** The prefill worker gets the pixels. On vLLM and TokenSpeed, the decode worker gets each item's identity (content hashes, placeholder ranges, and M-RoPE grid tensors) but not the pixels; on SGLang it gets no media data. The exception is vLLM with `n > 1`: there is no KV handoff, so the decode leg keeps the full payload and encodes the media itself. On vLLM, the decode worker keys its cached KV blocks by the content hashes (through the cache salt when no grid tensors travel), so two different images behind the same text cannot share cached KV blocks.
- **Worker path (vLLM).** The prefill worker processes the references and returns the processed identity with its result. SMG builds the decode leg from it, so the decode worker does not fetch or process the media again. With `n > 1` there is no KV handoff, so the decode leg keeps the references and processes them itself.
- **Worker path (SGLang).** Both legs carry the references, and each side normally processes them itself. When the pair advertises the same media-reuse fingerprint, the prefill leg returns the processed identity ahead of its tokens and SMG hands it to the decode leg, which skips its own processing (see [SMG's Pipeline on the SGLang Servicer](#smgs-pipeline-on-the-sglang-servicer)).
- **Language-model-only decode workers.** vLLM decode workers started with `--language-model-only` report `supports_vision=false` and get the prefill-expanded prompt plus the content hashes, with no media payload. Three combinations cannot be served and are refused with a non-retryable 400: models that need M-RoPE grids (`pd_decode_language_model_only_mrope`), media references (`pd_decode_language_model_only_media_refs`), and `n > 1` (`pd_decode_language_model_only_n_samples`).

See [PD Disaggregation](../routing/pd-disaggregation.md) for how the legs are paired and dispatched.

### EPD (Encode-Prefill-Decode)

`--epd-disaggregation` (gRPC SGLang, vLLM, or TokenSpeed workers) adds encode workers that run the media encoding ahead of prefill, listed with `--encode <url> [bootstrap_port]` and picked by `--encode-policy` (default `consistent_hashing`).

On TokenSpeed, SMG still fetches and preprocesses the media, then sends each item's pixels to an encode worker. The encode worker runs the vision tower and ships the embeddings to the prefill worker over Mooncake, so the prefill request carries no pixels. Pixels reach encode workers inline, through shared memory, or over the RDMA lane.

On vLLM, the encode worker processes the media itself and hands the encoder cache to the prefill worker through the engines' encoder-cache (EC) connector: forwarded media references go to the encode worker (see [Where Media Is Processed](#where-media-is-processed)), which answers with the expanded prompt and the transfer handles before prefill runs; under `--mm-processing router`, the encode worker takes the preprocessed pixels instead. Multimodal requests require `n=1`. See [EPD (Encode-Prefill-Decode)](../routing/pd-disaggregation.md#epd-encode-prefill-decode) for the worker requirements and error codes.

On SGLang — selected explicitly with `--backend sglang` beside `--epd-disaggregation` — SMG hands each media item to its encode worker, which processes the media itself and passes the prepared input on to the prefill worker. See [Prepared Input (SGLang)](../routing/pd-disaggregation.md#prepared-input-sglang) for how items are assigned to encode workers and what startup refuses.

---

## Observability

`--log-mm-timing` (env fallback `SMG_LOG_MM_TIMING`, deprecated) logs `smg_mm_timing` lines at `INFO`: a per-request breakdown (`media_fetch_decode_ms`, `preprocess_ms`, `token_expand_ms`, `total_ms`) plus video decode and tensor transport events.

| Metric | Labels | Description |
|--------|--------|-------------|
| `smg_mm_processing_total` | `model`, `mode`, `reason` | Multimodal requests by where their media was processed (`router` or `worker`) and why |
| `smg_mm_tensors_total` | `runtime`, `path` | Tensors sent to vLLM and TokenSpeed workers, by transport path (`inline`, `shm`, `remote`) |
| `smg_mm_tensor_bytes_total` | `runtime`, `path` | Bytes of those tensors |
| `smg_mm_shm_write_failures_total` | `runtime` | Shared-memory writes that failed and fell back to inline |
| `smg_admission_queue_rejected_total` | `reason` | Includes `multimodal_inflight` (429) and `multimodal_too_large` (413) refusals |

`GET /workers` shows the labels behind these decisions: `mm_processor`, `mm_processor_source`, `mm_media_ref_schemes`, `mm_item_hints`, `mm_item_detail`, `mm_item_limits`, `mm_encoder_budget`, `supports_vision`, and `shm_namespace_id`. See the [Metrics Reference](../../reference/metrics.md) for every metric.

---

## Configuration Summary

| Flag | Default | Description |
|------|---------|-------------|
| `--mm-processing` | `auto` | Where media for vLLM and SGLang gRPC workers is processed: `auto`, `router`, or `worker` |
| `--mm-per-request-image-limit` | Model limit | Image limit applied to every model |
| `--multimodal-max-inflight-bytes` | Unbounded | Cap on preprocessed media held in flight (429 when busy, 413 when too large) |
| `--mm-pixel-cache-mb` | `0` (off) | Pixel cache budget in MiB |
| `--multimodal-tensor-transport` | `inline` | `inline`, `shm`, `auto`, or `rdma` |
| `--multimodal-shm-min-bytes` | `65536` | Smallest tensor sent through shared memory |
| `--mm-pixel-rdma` | Off | Legacy switch for the RDMA lane |
| `--rdma-listen-ip` | Unset | RDMA listener IP; the lane needs it |
| `--rdma-slot-ttl-s` | Derived | RDMA slot TTL override |
| `--log-mm-timing` | Off | Per-request multimodal timing logs |

`--mm-processing`, `--mm-pixel-cache-mb`, `--mm-pixel-rdma`, `--rdma-listen-ip`, `--rdma-slot-ttl-s`, and `--log-mm-timing` replace `SMG_*` variables that still work as deprecated fallbacks until the next minor release. With `smg serve`, prefix router flags with `--router-`, for example `--router-mm-processing router`. See [Multimodal Configuration](../../reference/configuration.md#multimodal-configuration) for the full list.

---

## Example

Start a vLLM gRPC worker with a vision model and point SMG at it:

```bash
python -m vllm.entrypoints.grpc_server \
  --model Qwen/Qwen3-VL-8B-Instruct \
  --host 0.0.0.0 \
  --port 50051

smg launch \
  --worker-urls grpc://localhost:50051 \
  --model-path Qwen/Qwen3-VL-8B-Instruct \
  --port 30000
```

Send an image with a chat completion:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "Qwen/Qwen3-VL-8B-Instruct",
    "messages": [{
      "role": "user",
      "content": [
        {"type": "image_url", "image_url": {"url": "https://qianwen-res.oss-cn-beijing.aliyuncs.com/Qwen-VL/assets/demo.jpeg"}},
        {"type": "text", "text": "Describe this image in one sentence."}
      ]
    }],
    "max_tokens": 64
  }'
```

`usage.prompt_tokens` includes the expanded image placeholder run. To send a local file, pass it as a base64 data URL such as `data:image/jpeg;base64,...`.

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-pipe: gRPC Pipeline

See the stages a gRPC request goes through, from chat templates to tool parsing.

[gRPC Pipeline →](grpc-pipeline.md)

</div>

<div class="card" markdown>

### :material-call-split: PD Disaggregation

Split prefill and decode across worker pools.

[PD Disaggregation →](../routing/pd-disaggregation.md)

</div>

<div class="card" markdown>

### :material-cog: Configuration Reference

Every multimodal flag, environment variable, and default.

[Multimodal Configuration →](../../reference/configuration.md#multimodal-configuration)

</div>

</div>

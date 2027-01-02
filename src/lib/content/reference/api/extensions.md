---
title: Extension API
---

# Extension API Reference

This page documents non-OpenAI extension endpoints exposed by SMG, aligned to route registration in `model_gateway/src/server.rs`.

---

## Auth Model

SMG endpoint auth is route-group based:

| Route group | Auth behavior |
|---|---|
| Public routes | No auth: `/health`, `/liveness`, `/readiness`, `/health_generate`, `/engine_metrics`, `/loads`, `/v1/models`, `/v1/models/{model}`, `/get_model_info`, and `/get_server_info` |
| Protected routes | `Authorization: Bearer <key>` with the shared `--api-key` or a per-tenant `--tenant-api-key` key; open when neither is set (`/v1/tokenize`, `/generate`, `/v1/chat/completions`, and the other inference routes) |
| Control-plane routes | With [control-plane auth](../../getting-started/control-plane-auth.md) configured (`--control-plane-api-keys`, or `--jwt-issuer` with `--jwt-audience`), a control-plane API key or JWT: the admin role for every method, the user role for `GET` and `HEAD` only, except the admin-only reads `GET /config` and `GET /rate-limits/tenants`. Otherwise only the shared `--api-key` is accepted: per-tenant keys are rejected, a gateway with tenant keys but no `--api-key` answers every control-plane request with `401`, and a gateway with no keys at all leaves these routes open |

With control-plane auth configured, a missing or invalid credential gets `401` and a valid credential whose role does not allow the method gets `403`. The shared `--api-key` is not accepted on control-plane routes in that mode. The [effective-configuration view](admin.md#effective-configuration) (`GET /config`), the [key reload](admin.md#key-reload) (`POST /secrets/reload`), and the [tenant rate-limit policy routes](admin.md#tenant-rate-limit-policy) (`GET` and `PUT /rate-limits/tenants`) exist only in that mode: a gateway without control-plane auth does not mount them, so the paths answer `404` instead of falling back to the shared key.

If JWT validation fails to initialize at startup (for example, when OIDC discovery fails), the control-plane rules stay in force: keys from `--control-plane-api-keys` keep working, and JWTs and every other token get `401` until the gateway is restarted with a working JWT setup.

---

## Public Extension Endpoints

These endpoints are registered without any auth middleware:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Same as `/liveness` |
| `GET` | `/liveness` | Process liveness probe |
| `GET` | `/readiness` | Traffic readiness probe; see [Gateway Probe Endpoints](../../concepts/reliability/health-checks.md#gateway-probe-endpoints) |
| `GET` | `/health_generate` | Generation health check, forwarded to one HTTP worker or prefill/decode pair (see below); gRPC and ZMQ deployments answer `501` |
| `GET` | `/engine_metrics` | The HTTP workers' own Prometheus metrics in one exposition; gRPC and ZMQ workers are named in comment lines, not scraped; see [Engine Metrics Passthrough](../metrics.md#engine-metrics-passthrough) |
| `GET` | `/loads` | Fleet engine load from the gateway's cached load snapshot (optional `?model=` filter); see [Get Loads](admin.md#get-loads) |
| `GET` | `/v1/models` | List models; see [List Models](openai.md#list-models) |
| `GET` | `/v1/models/{model}` | One model's card; `{model}` takes the rest of the path, so IDs with slashes work raw or percent-encoded; see [Retrieve Model](openai.md#retrieve-model) |
| `GET` | `/get_model_info` | Model metadata, forwarded to a healthy HTTP worker whenever the fleet has one; a fleet with none answers `501` or `503` (see below) |
| `GET` | `/get_server_info` | Server metadata, forwarded the same way as `/get_model_info` |

`/health_generate` makes the model generate tokens, so a [PD-disaggregated](../../concepts/routing/pd-disaggregation.md) HTTP deployment probes one prefill/decode pair selected by the routing policy rather than every worker. When both sides pass, the answer is `200` with a plain-text body naming the pair; each side that fails is listed in a `503` with code `health_generate_failed`, alongside the HTTP status it answered or, for a side that could not be reached, the transport's reason. A regular HTTP deployment forwards the probe to one healthy worker and returns that worker's own answer.

The route is public and a registered worker URL may carry a credential, so an answer that names a worker gives its masked address: anything in the URL's `user:password@` part is masked whole (`http://user:secret@gpu1:8000` becomes `http://***@gpu1:8000`), a query or fragment is cut, and an address with none of these parts appears exactly as registered. The transport's reason omits the request URL, so the answer carries no registered credential. The same rule masks worker addresses in log lines; see [Worker Address Masking](../../getting-started/logging.md#worker-address-masking).

`/get_model_info` and `/get_server_info` are fleet-wide reads: the gateway forwards the GET to a healthy HTTP worker — a regular HTTP worker, or a disaggregated HTTP deployment's prefill worker — and returns that worker's answer. Whenever the fleet has such a worker, every call answers from one, even when gRPC or ZMQ workers serve the same gateway, and an HTTP deployment whose workers are all unhealthy is passed over for one that can answer. See [Get Model Info](admin.md#get-model-info) and [Get Server Info](admin.md#get-server-info) for the forwarded request and the response fields.

A fleet with no healthy HTTP worker answers an error instead: a gRPC or ZMQ deployment answers `501`, an HTTP deployment whose workers are all unhealthy answers `503`, and a fleet with both kinds answers one or the other, varying from call to call.

---

## Protected Utility Endpoints

These run behind protected-route auth middleware:

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/tokenize` | Convert text to token IDs |
| `POST` | `/v1/detokenize` | Convert token IDs to text |
| `POST` | `/generate` | Native generate endpoint |
| `POST` | `/rerank` | Native rerank endpoint; `model` required |
| `POST` | `/v1/rerank` | OpenAI-compatible rerank endpoint; routes by its optional `model` as `/v1/embeddings` does |
| `POST` | `/v1/messages` | Messages endpoint |
| `POST` | `/v1/messages/count_tokens` | Count the input tokens of a Messages request; see [Count Tokens](messages.md#count-tokens) |
| `POST` | `/v1/classify` | Classification endpoint |
| `POST` | `/v1/decisions` | OpenAI Decisions API; regular HTTP workers and regular SGLang gRPC workers serve it, other backends answer `501`. See [Decisions](openai.md#decisions) |
| `POST` | `/v1/embeddings` | OpenAI-compatible embeddings endpoint |
| `POST` | `/v1/interactions` | Gemini Interactions API; only the Gemini provider backend serves it, other backends answer `501` |
| `POST` | `/v1/systemone` | Native System One API; only regular HTTP workers serve it, deployments without a regular HTTP worker for the model answer `501` |

`/generate` is the native (SGLang-style) generation endpoint. SMG validates the body before any worker is involved, as it does for `/v1/chat/completions`: a rule violation answers `400` in the [error envelope](openai.md#error-format), with `error.code` naming the failure and `error.param` the offending field when one is known. A body that is not valid JSON is refused the same way with code `invalid_json`, one that parses but does not fit the request's shape with the envelope's schema codes (`invalid_type`, `integer_below_min_value`, ...), and a missing `Content-Type: application/json` header or any other parse failure with `json_parse_error`. A request the HTTP router [streams to the worker unparsed](../../concepts/performance/request-streaming.md) skips these checks and is validated by the worker instead.

- The prompt is required: a body with none of `text`, `input_ids`, and `input_embeds` is refused as `missing_required_parameter`.
- An empty `text` is refused as `prompt_empty` with `param` `text` when the body carries no `input_ids` and no media item in `image_data`, `video_data`, or `audio_data` (a media value holding only nulls and empty lists carries no item). With `input_ids` present the empty `text` is accepted (the engine reads the IDs, not the text); with a media item it is accepted as a media-only prompt. `input_embeds` does not lift the refusal, because the engine drops embeddings when `text` is present.
- An empty `input_ids` — an empty array, an empty batch, or a batch holding an empty sequence — is refused as `empty_array` with `param` `input_ids`, as an empty `messages` is refused on the chat route.
- A negative token ID anywhere in `input_ids`, single or batched, is refused as `integer_below_min_value` with `param` `input_ids` and a message naming the offending ID. The refusal comes from the gateway before routing, so HTTP-worker and gRPC-worker deployments answer it identically.
- `sampling_params` fields are checked against their bounds: `temperature` and `max_new_tokens` at least 0, `top_p` greater than 0 and at most 1, `top_k` either `-1` (disabled) or at least 1, `frequency_penalty` and `presence_penalty` between -2 and 2, `repetition_penalty` between 0 and 2, `min_p` between 0 and 1, and `n` between 1 and 128 (the same bounds the chat route puts on `n`). `error.code` names the bound crossed — `decimal_below_min_value` for a negative `temperature`, `decimal_above_max_value` for a `top_p` above 1, `integer_below_min_value` for an `n` of 0, `integer_above_max_value` for an `n` above 128 — except for an out-of-range `top_k`, which answers `invalid_value`; `param` names the field, for example `sampling_params.temperature`.
- Two cross-field rules in `sampling_params` answer `invalid_value`: `min_new_tokens` must not exceed `max_new_tokens` (`param` is `sampling_params.min_new_tokens`), and only one of `regex`, `ebnf`, and `json_schema` may be set (`param` names the second one set).

Past these checks, which prompt forms are served depends on the worker type. A batch of `input_ids` and an `input_embeds` prompt are served by HTTP workers only: the gateway forwards the body to the worker's own `POST /generate` (see below) and the engine applies its own handling. A gRPC or ZMQ deployment sends the engine one prompt of text or token IDs per request, and refuses both forms before any worker is called, with `400` and code `resolve_input_failed`: a batch of `input_ids` is answered `Batch input_ids are not supported over gRPC generate yet`, and a body whose only prompt is `input_embeds` is answered ``Either `text` or `input_ids` must be provided``. An `input_embeds` sent beside `text` or `input_ids` is not refused on that path; it is simply never sent to the engine — the request is served from the `input_ids` when present, else from the `text`.

Set `return_prompt_token_ids: true` in a `/generate` body to get the full prompt token IDs back in each non-streaming answer's `prompt_token_ids` field. The flag defaults to `false` (a `null` value reads as the flag left out), and an answer carries the field only when requested. Who fills the field depends on the worker type.

SMG builds `/generate` answers for gRPC and ZMQ workers itself, so on those deployments it fills `prompt_token_ids` with the token IDs it sent to the engine: the encoded IDs of a `text` prompt, or the request's `input_ids` as given. Each answer to a request carries the same whole list — with `sampling_params.n` above 1 every choice repeats it, and a `logprob_start_len` that starts the prompt logprobs partway into the prompt does not shorten it. On these deployments the flag requires `stream: false`: a streaming request that sets it is refused before tokenization or any worker call, with `400` and code `return_prompt_token_ids_not_supported_with_stream`.

HTTP workers — regular ones and a disaggregated HTTP deployment's prefill/decode pair — serve the request at their own `POST /generate`. The gateway forwards the flag to the worker with the rest of the body, on a streaming request too, and returns the worker's response as is: through an HTTP router the answer carries `prompt_token_ids` only when the worker returns the field.

Set `return_logprob: true` in a `/generate` body to get per-token log probabilities back with each answer (the flag is off by default). Two companion fields refine what is scored: `logprob_start_len` requests prompt logprobs too, naming the prompt position scoring starts at (`0` scores the whole prompt), and `top_logprobs_num` asks the engine to rank candidates at each scored position. As with `return_prompt_token_ids`, who fills the response fields depends on the worker type.

On gRPC and ZMQ deployments, where SMG builds the answers, the scores land in each answer's `meta_info`: `output_token_logprobs` holds one row per generated token, and `input_token_logprobs` one row per scored prompt token when the engine reports prompt scores. A row is a two-entry `[logprob, token_id]` array, and the first `input_token_logprobs` row's logprob is `null` — the engine reports no score for the first token of the scored range. With `sampling_params.n` above 1 each choice's answer carries its own rows. A non-streamed answer leaves a field out when its scores were not requested or the engine sent none. No field of a gateway-built answer carries the ranked candidates `top_logprobs_num` requests: the two lists hold each token's own score only. Which ZMQ engines serve prompt logprobs is listed in [Supported over ZMQ](../../getting-started/zmq-workers.md#supported-over-zmq).

A streamed request on these deployments gets the scores back the same way, in the events' `meta_info`, and `output_token_logprobs` is cumulative like the events' `text`: every event — the incremental ones and the final one naming a `finish_reason` — carries all the rows scored so far, and the newest list supersedes the earlier ones. Take the rows from the last event received rather than concatenating the events' lists.

Which of a gateway-built stream's events carry the fields depends on the deployment. `input_token_logprobs` appears on a stream only from a [PD-disaggregated](../../concepts/routing/pd-disaggregation.md) deployment, whose prefill worker scores the prompt; a PD stream's events always carry both fields, `null` where there are no rows, even when logprobs were not requested. A regular deployment's streamed events never carry `input_token_logprobs` — prompt logprob rows from a regular deployment need `stream: false` — and omit `output_token_logprobs` until the engine has scored something.

On HTTP workers the logprob fields travel as `return_prompt_token_ids` does: the gateway forwards `return_logprob` and its companions to the worker's own `POST /generate` with the rest of the body, and the answer's logprob fields are as the worker wrote them — names, shapes, and top-candidate fields included. One exception: a disaggregated HTTP deployment answers through its decode worker, and with `return_logprob` set the gateway merges the prefill worker's `input_token_logprobs` rows into that answer, so the prompt scores are not lost to the split.

The body-taking utility routes answer refusals the same way: `/v1/tokenize`, `/v1/detokenize`, `/rerank`, `/v1/rerank`, `/v1/embeddings`, and `/v1/classify` refuse a body that does not parse, does not fit the route's shape, or breaks a rule below, with `400` in the same [error envelope](openai.md#error-format) — never a plain-text error — and `error.code` naming the failure and `error.param` the offending field when one is known. `/v1/tokenize` and `/v1/detokenize` have no body rules beyond their required fields; see [their error table](../../getting-started/tokenization-and-parsing.md#errors).

`/rerank` and `/v1/rerank` score a request's `documents` against its `query` and answer the ranked results. Regular HTTP workers serve the request at their own `POST /v1/rerank`, and a disaggregated HTTP deployment serves it through its prefill/decode pair (see [PD disaggregation](../../concepts/routing/pd-disaggregation.md)); other backends answer `501` with code `rerank_not_implemented`.

The native `/rerank` body requires `model` (which selects the worker), a non-blank `query`, and a non-empty `documents` array of strings, and takes an optional `top_k` (at least 1; all documents when absent), `return_documents` (default `true`), `rid` (a request ID, string or array), and `user`; a body that fails these checks answers `400` in the envelope. An empty or blank `query` and an empty `documents` list answer `invalid_value` with the field in `error.param`; a `top_k` of `0` answers `integer_below_min_value`.

`/v1/rerank` takes the OpenAI-compatible shape: the same fields and the same refusals of a blank `query` and an empty `documents` list, with `model` optional and the limit spelled `top_n` (the native `top_k` spelling is read too; absent and `0` both mean all documents).

`/v1/rerank` routes by `model` exactly as `/v1/embeddings` does. A body that names a model goes to a worker serving it, and answers `404` with code `model_not_found` when none does; a body that names no model is routed as the unknown-model wildcard, to any worker. The wildcard is not written to the body forwarded to the worker, so a single-model rerank server applies its own model instead of refusing a name it does not serve.

When a regular HTTP worker or a disaggregated HTTP deployment's prefill/decode pair answers a success status, the gateway builds the response itself rather than passing the worker's through: `object` (`"rerank"`), `model` (the request's model, the canonical one when the request addressed a `--model-alias` name, and `unknown` when a `/v1/rerank` body named none), `id` (the request's `rid` when given, else the worker's `id`, else `null`), `created`, `usage` (the usage the worker reported, else `null`), and `results`, each result carrying `score`, `index` (the document's position in the request), the `document` text when requested and the worker echoed one, and the worker's `meta_info` when it sent one.

The gateway sorts the results by score, highest first, whatever order the worker used (a stable sort: equal scores keep the worker's order), then truncates to `top_k`/`top_n` and drops documents when `return_documents` is `false`, whatever the worker made of those fields — so a worker that answers unsorted does not lose its best documents to the cut.

The worker's answer is read in any HTTP rerank contract's shape: a bare JSON array of results, or a Cohere-style `{"results": [...]}` object, with the score spelled `score` or `relevance_score` and the document spelled `document` or `text`, given as a string or as a `{"text": ...}` object. The object form's `usage` (when spelled with `prompt_tokens` and `total_tokens`; an absent `completion_tokens` reads as `0`) and `id` (a string or an array of strings) are carried into the gateway's response; a usage or id in another spelling or shape is left out, and the results are still read. The object's `model` is not read; the gateway names the model that ran. A bare-array answer carries no usage or id of its own, so its `usage` is `null` and its `id` is the request's `rid` when given, else `null`.

A success-status worker body in none of these shapes answers `502` with code `call_upstream_decode_error`, one larger than `--max-payload-size` answers `502` with code `upstream_response_too_large`, and one cut short in transit answers `502` with code `read_response_body_failed`; a worker error status passes through unchanged.

`/v1/embeddings` and `/v1/classify` check the shape of their `input` before any worker is involved. `input` is a string, an array of strings, an array of token IDs (non-negative integers), or an array of token-ID arrays; `/v1/embeddings` also takes an array of objects (the serving engine's structured members; see below). Nothing may be empty — not the string, the array, a string member, or a token-ID array inside a batch — and the array's first member sets its kind: a member of another kind is refused.

A violation answers `400` in the envelope with `input` in `error.param`: `empty_input` for an empty string, `empty_array` for an empty array, `integer_below_min_value` for a negative token ID, and `invalid_type` for everything else — a number, an object, `null`, a fractional token ID, or a mixed array. The message names the offending member by index (`Invalid 'input[1]': ...`). These `input` rules read shape only: the batch's length, the `encoding_format` value, and the objects' fields are the serving engine's to bound.

On a gRPC deployment a token-ID `input` is also checked against the model before any worker is called, as a [completion's token-ID `prompt`](openai.md#completions) is: every ID must be a token of the model — in its tokenizer's vocabulary, added tokens included, or within the embedding table its workers report. A request holding any other ID is refused with `400` and code `invalid_input_token`, and the message names the position and value (`input[2] = ...`, or `input[1][1] = ...` in a batch). On HTTP workers the IDs are forwarded as sent and the engine applies its own handling.

On `/v1/embeddings`, the optional `dimensions` must be at least 1; `0` or a negative value is refused as `integer_below_min_value` with `param` `dimensions`.

On both routes, a request the HTTP router [streams to the worker unparsed](../../concepts/performance/request-streaming.md) skips these checks and is validated by the worker instead.

Fields SMG does not model on these two routes — the engines' `truncate_prompt_tokens`, `add_special_tokens`, `normalize`, `extra_body`, and the like — are forwarded unchanged to regular HTTP workers with the rest of the body, as on the chat and completions routes (see [Extension Fields](openai.md#extension-fields)). Regular SGLang and vLLM gRPC workers serve these routes through their embed RPC, whose wire carries only the input's text or token IDs, so an unmodeled field never reaches a gRPC worker. A non-empty `cache_salt` or `extra_key` is not dropped silently, though: a gRPC deployment refuses the request before routing, with `400` and code `cache_partition_not_supported` (see [Cache Partitions](../../concepts/routing/cache-aware.md#cache-partitions)).

The array-of-objects `input` — each member an object naming something the engine embeds, such as `{"text": ...}` or `{"image": ...}` — is an embeddings-only shape that passes validation without any field of the objects being read. Whether it is served depends on the worker type: regular HTTP workers get the members forwarded to them, so serving them is the worker's to decide. Regular SGLang and vLLM gRPC workers serve embeddings over a tokenized wire with no form for structured members, so the gateway answers the shape with `400` and code `invalid_input` instead of calling the worker. On `/v1/classify` the shape is refused as `invalid_type`, like any other unsupported `input`.

`/v1/embeddings` takes the optional OpenAI `encoding_format` field, which selects how each vector in the response's `data` is encoded: `float` answers the float array, as does leaving the field out, and `base64` answers each vector as one string, the base64 of its little-endian f32 bytes, four bytes per value in order.

Who applies the field depends on the worker type. Regular SGLang and vLLM gRPC workers serve embeddings through their embed RPC, whose wire always carries floats, so the gateway encodes the answer itself: `base64` gets the base64 strings, and `float`, an absent field, or any other value gets the float arrays. Regular HTTP workers serve the request at their own `POST /v1/embeddings`; the gateway forwards `encoding_format` to the worker with the rest of the body and returns the worker's response as is, so the two formats — and any engine-specific value — are the worker's to honor. Other backends do not serve embeddings and answer `501`: disaggregated (PD and EPD) deployments (see [Supported APIs](../../concepts/routing/pd-disaggregation.md#supported-apis)), [ZMQ workers](../../getting-started/zmq-workers.md#limits), [external providers](../../getting-started/external-providers.md), and TensorRT-LLM, MLX, and TokenSpeed gRPC workers.

`/v1/interactions` requests go to the [Gemini provider](../../getting-started/external-providers.md): the gateway parses the body and rebuilds it as the provider request, and the request's content parts keep the public API's fields as written. An audio part carries its `channels` and `sample_rate` beside `data`, `uri`, and `mime_type`, and a video part its `processing` and `name` beside `data`, `uri`, `mime_type`, and `resolution`. A text part's `annotations` keep each annotation's `start_index`, `end_index`, and `source`, plus its `type` (`url_citation`, `file_citation`, `place_citation`, `speech_metadata`, or `word_info`) and that kind's fields — a URL citation's `url` and `title`, a file citation's `file_name` and `page_number`, and so on.

`/v1/systemone` relays a non-streaming System One request to a regular HTTP worker's own `/v1/systemone`. Request fields SMG does not know are forwarded unchanged, and the worker's response — status, headers, and body, backend errors included — is returned as is.

Before relaying, SMG checks that `model` names a served model (unknown models answer `404`), that `state` is text or structured JSON, and that `questions` maps at least one name to a question, with at least one criterion on each `score` question; a body that fails these checks answers `400`.

These pages cover the other inference endpoints, which use the same auth:

- [OpenAI-Compatible API](openai.md): `/v1/chat/completions`, `/v1/completions`, `/v1/decisions`, `/v1/audio/transcriptions`, and the `/v1/realtime` routes
- [Responses API](responses.md): `/v1/responses` and `/v1/conversations`
- [Anthropic Messages API](messages.md): `/v1/messages` and `/v1/messages/count_tokens`

---

## Control-Plane Endpoints

These endpoints are for gateway operations and administration. They use the control-plane auth described in [Auth Model](#auth-model).

By default they answer on the data listener (`--port`), alongside the serving routes. With `--admin-port` set, the endpoints in every section below and the [RL control-plane routes](#rl-control-plane-endpoints) answer on a dedicated admin listener instead, and the data listener answers `404` for them. The probe routes `/health`, `/liveness`, and `/readiness` answer on both listeners, so the admin listener can be checked on its own. The public `/loads` stays on the data listener, while its deprecated control-plane alias `/get_loads` moves with the rest.

The split changes where the routes answer, not who may call them: the auth above applies on the admin listener unchanged. See the [Listeners reference](../configuration.md#listeners) and [Admin Listener](../../getting-started/control-plane-auth.md#admin-listener).

### Worker Management

| Method | Path |
|---|---|
| `GET`, `POST` | `/workers` |
| `GET`, `PUT`, `PATCH`, `DELETE` | `/workers/{worker_id}` |

### Tokenizer Management

| Method | Path |
|---|---|
| `GET`, `POST` | `/v1/tokenizers` |
| `GET`, `DELETE` | `/v1/tokenizers/{tokenizer_id}` |
| `GET` | `/v1/tokenizers/{tokenizer_id}/status` |

### Parser Utilities

| Method | Path |
|---|---|
| `POST` | `/parse/function_call` |
| `POST` | `/parse/reasoning` |

### Routing Decisions

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/policy/explain/{request_id}` | The newest routing decision [Grand Central](../../concepts/routing/load-balancing.md#grand-central) kept of the request the id names |

Decisions are kept only when the policy document in force sets `explain.sample`; an id that finds no record is answered `404` with the reason, in the control plane's `{"error", "code"}` envelope. See [Routing Decisions](admin.md#routing-decisions) for the decision's shape, the id a decision is kept under, and the three `404` codes.

### WASM Management

| Method | Path |
|---|---|
| `GET`, `POST` | `/wasm` |
| `DELETE` | `/wasm/{module_uuid}` |

The WASM routes need `--enable-wasm`; without it they answer `503`. Their refusals use the control plane's `{"error", "code"}` envelope; see [WASM Module Management](admin.md#wasm-module-management) for the statuses and codes.

### Profiling

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/start_profile` | Start the engine profiler on every worker, or only on the worker whose URL equals `url` in the optional JSON body |
| `POST` | `/stop_profile` | Stop the profiler, with the same optional `url` |

`/start_profile` also accepts the engine's profiler options (`output_dir`, `start_step`, `num_steps`, `activities`, `with_stack`, `record_shapes`, `profile_by_stage`). SMG sends them as the JSON body of an HTTP worker's own `/start_profile`, or through the `StartProfile` RPC to SGLang, TokenSpeed, and vLLM gRPC workers. A TokenSpeed [EPD](../../concepts/routing/pd-disaggregation.md#epd-encode-prefill-decode) encode worker refuses `StartProfile` and `StopProfile`, and is reported under `failed` (`UNIMPLEMENTED`). TensorRT-LLM gRPC, MLX gRPC, and ZMQ workers do not support profiling and are reported as failed. Both routes answer `200` when every targeted worker succeeds, `206` with `successful` and `failed` lists when any fails, and `404` when no worker matches.

A registered worker URL may carry a credential, so the `successful` and `failed` lists name each worker by its masked address: anything in the URL's `user:password@` part is masked whole (`http://user:secret@gpu1:8000` is listed as `http://***@gpu1:8000`), a query or fragment is cut, and an address with none of these parts appears exactly as registered. A data-parallel worker's `@<rank>` suffix stays at the end of the masked address. A `failed` entry's `error` text names the worker the same way, so the `206` body carries no registered credential. The same rule masks worker addresses in log lines; see [Worker Address Masking](../../getting-started/logging.md#worker-address-masking).

The body's `url` filter still matches the worker's URL unmasked: it selects the one worker whose registered URL is exactly the value sent (whitespace around the value is tolerated). To target a worker, send its URL as registered, not a masked address copied from these lists.

The `404` for an unmatched `url` masks the target too: its message names the target with the `user:password@` part masked whole and a query or fragment cut, so a credential sent in the filter is never echoed back. A target that cannot be read as an address appears as `<unparsable address>`.

An unmatched target that ends in `@<digits>` and carries no path, query, or fragment is ambiguous: the digits could be a data-parallel rank or a numeric host behind a credential. Such a target keeps its `@<rank>` suffix only when everything before the final `@` is the credential-free base address of a registered data-parallel worker. Otherwise, when the part before the final `@` reads as an address on its own, the target is masked down to its scheme alone (`http://***`). When that part cannot be an address, the digits can only be the host, which is kept after the masked credential: `http://user:pass@2130706433` is named `http://***@2130706433`.

A vLLM gRPC worker starts and stops the engine's own torch profiler on every rank; the trace directory and the profiler options are fixed by the engine's launch configuration and cannot be set per request. A `/start_profile` that sets any of the options above therefore lists vLLM workers under `failed`; to profile them, send a start that sets none of these options (a body with only `url` is fine).

### Diagnostics

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/inflight` | The requests this gateway process is serving right now: its instance id and their sequence numbers |
| `POST` | `/heap_profile` | A jemalloc heap profile of this gateway process, written under `--jemalloc-prof-dir` (a `jemalloc-profiling` build; `501` otherwise) |
| `GET` | `/config` | The effective configuration with every secret redacted: the build identity, the secret sources, and the configuration with its keys named by fingerprint |

All three are control-plane routes, and `GET /config` is stricter: it is mounted only with control-plane auth configured (`404` otherwise) and read by the admin role alone. See [Diagnostics](admin.md#diagnostics) for the response shapes, the preconditions a heap profile needs, and the configuration view's redaction rules.

### Key Reload

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/secrets/reload` | Read the start's key files again and put the rotated keys in force, without a restart |

Mounted only with control-plane auth configured (`404` otherwise). Answers `200` with the files read and whether each key set changed, `409` when no key came from a file at start, and `422` when a file cannot be used — every key in force then stands. See [Key Reload](admin.md#key-reload) for the report shape and [Key Rotation](../../concepts/security/authentication.md#key-rotation) for the rotation workflow and the `--secrets-auto-reload` flag.

### Tenant Rate-Limit Policy

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/rate-limits/tenants` | The tenant rate-limit document in force, with its revision and ETag |
| `PUT` | `/rate-limits/tenants` | Replace the document against the ETag read (`If-Match`); `?dry_run=true` reports the changes and applies nothing |

Both methods are mounted only with control-plane auth configured (`404` otherwise), and the read is kept to the admin role like `GET /config`. Without `--tenant-rate-limit-enabled` they answer `409`. See [Tenant Rate-Limit Policy](admin.md#tenant-rate-limit-policy) for the document shape, the headers, and every status code.

### Cache and Load Utilities

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/flush_cache` | Flush the KV prefix cache on every worker that supports it |
| `GET` | `/loads` | Fleet engine load from the gateway's cached load snapshot (optional `?model=` filter) |
| `GET` | `/get_loads` | Deprecated alias of `/loads` |

`/loads` is registered with the public routes and needs no auth; `/flush_cache` and the deprecated `/get_loads` alias are control-plane routes. See [Cache Management](admin.md#cache-management) for request and response details.

---

## HA / Mesh Management Endpoints

SMG has no HTTP endpoints for mesh management; a request to any `/ha/*` path gets `404`. Mesh routers talk to each other over gRPC on `--mesh-port`. To inspect a mesh, use the mesh metrics, the router logs, and each router's `GET /workers`; see [High Availability](../../concepts/architecture/high-availability.md#monitoring).

---

## RL Control Plane Endpoints

Mounted only when SMG starts with `--enable-rl`; without it, every `/v1/rl/*` path returns `404`. These routes use the same auth as the other control-plane routes (see [Auth Model](#auth-model)).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/v1/rl/workers` | List workers with engine, parallelism, health, weight version, and capabilities |
| `GET` | `/v1/rl/workers/{id}` | One worker (`404 worker_not_found` for an unknown ID) |
| `GET`, `POST` | `/v1/rl/workers/{id}/engine/{path}` | Forward one engine-native request to one worker's control endpoint; the response status mirrors the engine's |
| `GET`, `POST` | `/v1/rl/engine/{path}?selector=...` | Send the same request to every worker matching a label selector; `200` when every target succeeds, `207` with per-worker `failed[]` otherwise |

See [RL Control Plane](../../getting-started/rl-control-plane.md) for request and response shapes, selectors, errors, timeouts, metrics, and the `smg.rl` Python client.

---

## Quick Examples

Tokenize:

```bash
curl -X POST http://localhost:30000/v1/tokenize \
  -H "Content-Type: application/json" \
  -d '{"model":"meta-llama/Llama-3.1-8B-Instruct","prompt":"hello"}'
```

List workers. `ADMIN_TOKEN` is an admin control-plane API key or JWT when control-plane auth is configured, and the shared `--api-key` otherwise. With `--admin-port` set, this request and the tokenizer listing below go to the admin listener's port instead of the data port used here:

```bash
curl http://localhost:30000/workers \
  -H "Authorization: Bearer ${ADMIN_TOKEN}"
```

List tokenizers:

```bash
curl http://localhost:30000/v1/tokenizers \
  -H "Authorization: Bearer ${ADMIN_TOKEN}"
```

---

## Related Pages

- [Admin API Reference](admin.md)
- [Configuration Reference](../configuration.md#control-plane-authentication)
- [Getting Started: Control Plane Auth](../../getting-started/control-plane-auth.md)
- [Getting Started: Control Plane Operations](../../getting-started/control-plane-operations.md)

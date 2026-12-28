---
title: OpenAI-Compatible API
---

# OpenAI-Compatible API Reference

SMG provides a fully OpenAI-compatible API, allowing you to use existing OpenAI client libraries with your self-hosted inference workers.

---

## Base URL

```
http://localhost:30000/v1
```

---

## Authentication

SMG supports optional API key authentication:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Authorization: Bearer your-api-key" \
  -H "Content-Type: application/json" \
  -d '...'
```

Enable authentication with `--api-key`:

```bash
smg launch --worker-urls http://worker:8000 --api-key "your-api-key"
```

For real multi-tenant separation (e.g. per-tenant rate limiting), configure one key per
tenant instead with `--tenant-api-key tenant_id:key` (repeatable). Each key resolves to
its own tenant identity; `--api-key` remains available as a single shared fallback key
whose callers all share one identity.

```bash
smg launch --worker-urls http://worker:8000 \
  --tenant-api-key team-red:red-secret \
  --tenant-api-key team-blue:blue-secret
```

Callers authenticate the same way as with `--api-key` — a `Bearer` token in the
`Authorization` header — just using their own tenant's key instead of the shared one:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Authorization: Bearer red-secret" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [{"role": "user", "content": "Hello"}]
  }'
```

This request is attributed to `team-red`, distinct from a request authenticated with
`blue-secret`. A missing key, or one that doesn't match any configured `--api-key` or
`--tenant-api-key` value, is rejected with `401 Unauthorized`: the response carries a
`WWW-Authenticate: Bearer` challenge and the standard [error envelope](#error-format)
with `error.code` `invalid_api_key`, its message saying whether the key was missing or
did not match. Tenant
keys authenticate serving endpoints only — `/v1/chat/completions`, `/v1/completions`,
`/v1/embeddings`, etc. They do not grant access to admin/management routes (`/workers`,
`/flush_cache`, and similar). When control-plane authentication is enabled, those
routes require a control-plane credential with the `admin` role. Otherwise, they
accept the shared `--api-key` if configured. With neither control-plane auth nor any API keys configured,
those routes are open; with only `--tenant-api-key` configured, every admin request
is rejected with `401`.

The model routes — `GET /v1/models` and `GET /v1/models/{model}` — are public and answer
without a key (see [List Models](#list-models) and [Retrieve Model](#retrieve-model));
only the list's [`include_external=true` opt-in](#external-inventory) requires a
gateway key.

---

## Endpoints

### Chat Completions

Create a chat completion.

```
POST /v1/chat/completions
```

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | Yes | Model identifier. A name configured with `--model-alias` is accepted and resolved to its canonical model |
| `messages` | array | Yes | Array of message objects; must not be empty |
| `max_completion_tokens` | integer | No | Upper bound on generated completion tokens (at least 1) |
| `max_tokens` | integer | No | Deprecated — use `max_completion_tokens`. Still accepted: it is the cap when `max_completion_tokens` is unset, and a proxied body reaches the worker with the field as the client wrote it (not rewritten). On models named as OpenAI's own, setting both fields is refused with `400` `invalid_parameter_combination` (see [Validation Rules](#validation-rules)) |
| `temperature` | number | No | Sampling temperature (0-2) |
| `top_p` | number | No | Nucleus sampling parameter, greater than 0 and at most 1 |
| `n` | integer | No | Number of completions to generate (1-128) |
| `stream` | boolean | No | Enable streaming responses |
| `stream_options` | object | No | Streaming options; only allowed with `stream: true`. See [Stream Usage](#stream-usage) |
| `stop` | string/array | No | Up to 4 non-empty stop sequences |
| `presence_penalty` | number | No | Presence penalty (-2 to 2) |
| `frequency_penalty` | number | No | Frequency penalty (-2 to 2) |
| `logprobs` | boolean | No | Return log probabilities of the output tokens |
| `top_logprobs` | integer | No | Most likely tokens to return per position (0-20); requires `logprobs: true` |
| `logit_bias` | object | No | Map of token ID to bias |
| `tools` | array | No | Function tools the model may call; each must declare a non-empty `function.name`. An empty name is refused with `400` `empty_string` and `param` naming its place (for example `tools[1].function.name`), even when `tool_choice` is `none` |
| `tool_choice` | string/object | No | `none`, `auto`, `required`, `{"type": "function", "function": {"name": "..."}}`, or `{"type": "allowed_tools", "mode": "auto", "tools": [...]}` (`mode` is `auto` or `required`). Every value except `none` and `auto` requires tools, and a named function must exist in them — except on DeepSeek V4 models, which drop a `required` or named-function choice sent without tools (see [Defaults and Rewrites](#defaults-and-rewrites)) |
| `parallel_tool_calls` | boolean | No | Allow parallel function calls |
| `response_format` | object | No | `text`, `json_object`, `json_schema`, or `structural_tag`. See [Structured Output](#structured-output) |
| `reasoning_effort` | string/number | No | Reasoning effort; a number is converted to its decimal string. See [Thinking and Reasoning Effort](#thinking-and-reasoning-effort) |
| `thinking` | object | No | Typed thinking control (`type`, `effort`, `keep`, `clear_thinking`). See [Thinking and Reasoning Effort](#thinking-and-reasoning-effort) |
| `user` | string | No | End-user identifier |

#### Extension Fields

SMG also accepts these SGLang-style extensions on Chat Completions:

| Field | Type | Description |
|-------|------|-------------|
| `top_k` | integer | Top-k sampling; `-1` disables it, otherwise at least 1 |
| `min_p` | number | Min-p sampling threshold (0-1) |
| `min_tokens` | integer | Minimum tokens to generate; must not exceed `max_completion_tokens` |
| `repetition_penalty` | number | Repetition penalty (0-2) |
| `regex`, `ebnf` | string | Constrain the output. Only one of the two may be set, and neither combines with a JSON or `structural_tag` `response_format` |
| `stop_token_ids` | array | Token IDs that stop generation |
| `ignore_eos`, `no_stop_trim` | boolean | Keep generating past EOS; keep the stop sequence in the output (both default `false`; a `null` reads as the default) |
| `skip_special_tokens` | boolean | Drop special tokens when detokenizing (default `true`; a `null` reads as the default) |
| `continue_final_message` | boolean | Continue the trailing assistant message instead of starting a new one |
| `separate_reasoning`, `stream_reasoning` | boolean | Return reasoning in `reasoning_content` and stream it (both default `true`) |
| `chat_template_kwargs` | object | Extra chat-template variables. On gRPC workers an explicit entry wins over the `tool_choice` and `response_format` values SMG passes to the template, but not over the effort: a `reasoning_effort` entry applies only when the request sets no effort of its own (see [Thinking and Reasoning Effort](#thinking-and-reasoning-effort)) |
| `lora_path` | string | LoRA adapter to apply |
| `sampling_seed` | integer | Seed for deterministic sampling |
| `return_hidden_states` | boolean | Return the model's hidden states (default `false`; a `null` reads as the default) |
| `return_prompt_text` | boolean | Return the prompt as rendered for the model in a top-level `prompt_text` field on the response (default `false`; a `null` reads as the default). See [Prompt Text](#prompt-text) |
| `rid` | string | Request ID for backend log correlation. Self-hosted workers receive it. An [external worker](../../getting-started/external-providers.md) attributed to OpenAI, Anthropic, Gemini, or xAI has it removed from the forwarded body because those APIs refuse it as an unknown field; a worker with a custom or unrecognized provider receives it as sent. Attribution follows the `provider` named on the model card or the worker's spec, else the model name (`gpt*`, `o1*`, `o3*`, `claude*`, `gemini*`, `grok*`) |

Fields SMG does not model are kept and forwarded unchanged to HTTP workers, and so are
unknown `stream_options` keys such as SGLang's `step_usage_chunks`. The SGLang-native
`/generate` endpoint likewise keeps its nested `sampling_params.custom_params` object.
Typed sampling numbers are forwarded without float widening: `"top_p": 0.95` reaches
HTTP workers, PD legs, and external providers as `0.95`, not `0.949999988079071`.

#### Message Object

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `role` | string | Yes | `system`, `developer`, `user`, `assistant`, `tool`, `function`, or `root` (MiniMax only; see [Provider Profiles](#provider-profiles)) |
| `content` | string/array | Yes | Text, or an array of [content parts](#content-parts). Optional on `system` and `assistant` messages; must not be empty on `user` messages; a plain string or `null` on `function` messages (see below) |
| `name` | string | No | Participant name |
| `tool_calls` | array | No | Tool calls made by an `assistant` message |
| `tool_call_id` | string | For `tool` | ID of the tool call this `tool` message answers |
| `reasoning_content` | string | No | Reasoning from an earlier `assistant` turn; `reasoning` is accepted as an alias |
| `tools` | array | No | Kimi only: tools declared on a `system` or `developer` message |

On a `function` message (the deprecated predecessor of `tool`), `content` is required but
nullable, and a `null` is kept rather than dropped: a body forwarded to an HTTP worker or
external provider still carries `"content": null`, and on gRPC workers the chat template
receives it as empty content in the template's own format (an empty string, or an empty
array of parts).

#### Content Parts

| `type` | Payload | Notes |
|--------|---------|-------|
| `text` | `text` | |
| `image_url` | `image_url.url`, optional `detail`, optional `max_long_side_pixel` | The `max_long_side_pixel` cap applies to media SMG preprocesses, whatever the model (see [Frame Sampling](../../concepts/architecture/multimodal.md#frame-sampling)) |
| `video_url` | `video_url.url`, optional `detail`, optional `fps`, optional `max_long_side_pixel` | `fps` and `max_long_side_pixel` apply to media SMG preprocesses, whatever the model |
| `input_audio` | `input_audio.data` (base64), `input_audio.format` | |
| `audio_url` | `audio_url.url` | |
| Anything else | Forwarded as sent | HTTP workers only |

A content part whose `type` SMG does not model, or a known type with a malformed payload,
is forwarded unchanged to HTTP workers. gRPC workers reject it with `400`
`unsupported_content_part`. Which workers accept which media is covered in
[Multimodal](../../concepts/architecture/multimodal.md).

#### Thinking and Reasoning Effort

Two fields control reasoning. `reasoning_effort` is OpenAI's effort level. `thinking` is
a typed object shared by the Kimi, MiniMax, z.ai, and DeepSeek dialects:

| Field | Values | Meaning |
|-------|--------|---------|
| `type` | `enabled`, `disabled`, `adaptive` | Thinking toggle. `adaptive` states no preference; DeepSeek V4 reads it as `enabled`, and Kimi K3 and z.ai reject it. Any other value is rejected |
| `effort` | string | Effort level; takes precedence over `reasoning_effort` |
| `keep` | string | Kimi `keep` mode; accepted and ignored by SMG's renderers |
| `clear_thinking` | boolean | z.ai: whether earlier turns' reasoning is dropped from the prompt |

The effective effort is `thinking.effort` when present, otherwise `reasoning_effort`.
Leaving `thinking` out changes nothing: the chat template's own default applies (Kimi K3,
for example, thinks by default), subject to `reasoning_effort`. The exception is the
DeepSeek V4 profile, which turns thinking on unless the request turns it off (see
[Defaults and Rewrites](#defaults-and-rewrites)). A `thinking` object without `type`
expresses no toggle, but its `effort` still counts.

On gRPC workers SMG renders the chat template itself. The template receives the effective
effort as its `reasoning_effort` variable, and SMG decides whether the model starts in
reasoning mode from the first of these that applies:

1. an explicit thinking toggle in `chat_template_kwargs`;
2. for templates with their own effort levels, the effort the template renders (the request's effective effort, else a `chat_template_kwargs.reasoning_effort` entry): a native level turns thinking on, and `none` and `minimal` turn it off. Two exceptions: the DeepSeek-V4 renderer keeps thinking on for every value but `none`, and Kimi-K3 lets only `none` decide at this step, leaving every other value — `minimal` and native levels included — to the steps below;
3. `thinking.type` (`enabled` on, `disabled` off);
4. the effective effort, where `none` and `minimal` turn thinking off — except on MiniMax models, where only `none` does (MiniMax reads `minimal` as its lowest named level, `low`, with thinking on).

If none applies, the template default stands. The template and the reasoning parser use
the same decision. On gpt-oss (Harmony) models SMG reads `reasoning_effort` and clamps it to
the three levels Harmony knows: `none` and `minimal` become `low`, `xhigh` and `max`
become `high`, and an unknown value becomes `medium`. HTTP workers receive both fields as
sent unless a [provider profile](#provider-profiles) rewrites them, and provider profiles
restrict the accepted values per model family.

#### Structured Output

`response_format` accepts:

- `{"type": "text"}`
- `{"type": "json_object"}`
- `{"type": "json_schema", "json_schema": {"name": "...", "schema": {...}, "strict": true}}`
- `{"type": "structural_tag", ...}` — the tagged sections of the output it names are each held to a JSON schema, with free text allowed around them

For `json_schema`, `name` must not be empty and `schema` must be a JSON object (`{}` is
allowed). A string, array, boolean, number, or `null` schema is rejected with `400`
`json_schema_schema_not_object` before the request reaches any worker, on every backend,
unless the HTTP router streams the request to the worker unparsed (see
[Request Streaming](../../concepts/performance/request-streaming.md)).

On models named as OpenAI's own (see [Validation Rules](#validation-rules)), SMG also
enforces the public API's content rules: a `json_schema` with `strict: true` — and a
function tool declared `strict: true` — must set `additionalProperties: false` on every
object of its schema (`400` `invalid_json_schema` / `invalid_function_parameters`), and
`json_object` requires the word "json" somewhere in the messages (`400`
`json_object_requires_json_in_messages`). Self-hosted models are not held to these
rules: their schemas pass through to the engine, whose grammar compiler decides what it
can constrain.

For `structural_tag`, the rest of the object describes the tag in whichever spelling the
engine's grammar compiler takes — a `format` object:

```json
{
  "type": "structural_tag",
  "format": {
    "type": "triggered_tags",
    "triggers": ["<w>"],
    "tags": [
      {"begin": "<w>", "content": {"type": "json_schema", "json_schema": {"type": "object"}}, "end": "</w>"}
    ]
  }
}
```

or the older `structures` array with `triggers`:

```json
{
  "type": "structural_tag",
  "structures": [
    {"begin": "<w>", "schema": {"type": "object"}, "end": "</w>"}
  ],
  "triggers": ["<w>"]
}
```

Apart from the keyword check below, SMG does not interpret the tag: the object is carried
to the worker as the client wrote it — `type`, then every other key in the order written,
unknown keys included. On gRPC and ZMQ workers the tag is the request's constraint and
the engine's grammar backend enforces it (see
[Combining with Structured Output](../../concepts/architecture/grpc-pipeline.md#combining-with-structured-output));
HTTP workers receive the field as sent.

When the engine's grammar backend resolves to xgrammar, the
[Rust servicers](../../getting-started/grpc-workers.md) check the JSON schemas inside
the tag for keywords xgrammar drops; a schema that uses one is refused before it reaches
the engine, with the keyword and its place in the tag named. The
[ZMQ direct backend](../../getting-started/zmq-workers.md) cannot read the engine's
grammar backend and runs this check only on its vLLM wire. On its SGLang and TokenSpeed
wires the tag's schemas are not checked, even when that engine runs xgrammar: a schema
that uses a dropped keyword reaches the engine and compiles with the keyword dropped,
enforcing less than the schema asks.

Like the JSON formats, a `structural_tag` format does not combine with the `regex` or
`ebnf` extensions (`400` `regex_conflicts_with_json` / `ebnf_conflicts_with_json`).

#### Example Request

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [
      {"role": "system", "content": "You are a helpful assistant."},
      {"role": "user", "content": "What is the capital of France?"}
    ],
    "max_tokens": 100,
    "temperature": 0.7
  }'
```

#### Response

```json
{
  "id": "chatcmpl-abc123",
  "object": "chat.completion",
  "created": 1705312345,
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
    "prompt_tokens": 25,
    "completion_tokens": 8,
    "total_tokens": 33
  }
}
```

#### Prompt Text

With `return_prompt_text: true`, the response carries the prompt the chat template
rendered for this request — with the special tokens and the generation prefix the
template wrote — in a top-level `prompt_text` field next to `choices` and `usage`. On a
stream it appears exactly once, on the first chunk that opens a choice; a stream with
several choices does not repeat it.

On gRPC and ZMQ workers, where SMG renders the chat template itself, the prompt is
returned only for a request that sends no media. When the request's media reaches the
workers in any form — with the prompt, as
[media references](../../concepts/architecture/multimodal.md#where-media-is-processed), or
through [EPD](../../concepts/routing/pd-disaggregation.md#epd-encode-prefill-decode)
encode workers — the answer carries no `prompt_text`; the key is absent, not `null`. The
rule follows what is sent to the workers, not what the request contains: when a text-only
model's template turns an image into a text note in the prompt, no media is sent, so that
answer carries the rendered prompt, note included.

On HTTP workers SMG does not fill the field: `return_prompt_text` is forwarded to the
worker, and the response is relayed as the worker wrote it, so whether that answer
carries `prompt_text` is up to the worker.

`prompt_text` is the rendered text, not the token IDs the model received, and re-encoding
the string does not necessarily reproduce those IDs: where a message's text is encoded
into the prompt as plain text, text that spells a special token becomes that special
token when the whole string is tokenized again.

#### Usage

| Field | Description |
|-------|-------------|
| `prompt_tokens`, `completion_tokens`, `total_tokens` | Token counts. With `n` > 1 the shared prompt is counted once and the choices' completions are summed |
| `prompt_tokens_details.cached_tokens` | Prompt tokens served from the worker's prefix cache |
| `completion_tokens_details.reasoning_tokens` | Reasoning tokens, when the count is non-zero. On gRPC workers SGLang reports them, and SMG counts them itself for gpt-oss (Harmony) models |
| `completion_tokens_details.accepted_prediction_tokens` | Speculative decoding: draft tokens the target model accepted |
| `completion_tokens_details.rejected_prediction_tokens` | Speculative decoding: draft tokens rejected (drafted minus accepted). Omitted when the drafted count is unknown — see below |

On gRPC workers SMG builds `usage` from the engine's counters; HTTP workers return the
engine's own usage object. SMG reads the speculative counters from SGLang, TokenSpeed,
vLLM (started with `--per-request-spec-decode-metrics`), and TensorRT-LLM (once its
servicer fills the fields); MLX reports none.

An engine does not always report a usable drafted count next to the tokens it accepted,
so the two speculative fields follow different rules. `accepted_prediction_tokens`
carries the accepted count whenever the engine reports speculative activity.
`rejected_prediction_tokens` is drafted minus accepted, reported only when every choice
supplied a positive drafted count at least as large as its accepted count. If any choice
pairs measured speculation with a zero drafted count, reports fewer drafted than
accepted tokens, or never delivers its final counters, the rejection count is unknown
and the key is omitted rather than reported as `0`.

Without any speculative decoding a chat completion reports both fields as `0`; the
legacy Completions endpoint includes them only with speculative activity.

A request's streamed and non-streamed answers carry the same usage object. The running
snapshots requested with [`continuous_usage_stats`](#stream-usage) follow the same
rules: a choice whose final counters are still outstanding has an unknown drafted count.

#### Streaming Response

With `"stream": true`, responses are sent as Server-Sent Events:

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [{"role": "user", "content": "Hello"}],
    "stream": true,
    "stream_options": {"include_usage": true}
  }'
```

Response (abbreviated):

```
data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1705312345,"model":"meta-llama/Llama-3.1-8B-Instruct","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}

data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1705312345,"model":"meta-llama/Llama-3.1-8B-Instruct","choices":[{"index":0,"delta":{"content":"Hello!"},"finish_reason":null}]}

data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1705312345,"model":"meta-llama/Llama-3.1-8B-Instruct","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: {"id":"chatcmpl-abc123","object":"chat.completion.chunk","created":1705312345,"model":"meta-llama/Llama-3.1-8B-Instruct","choices":[],"usage":{"prompt_tokens":9,"completion_tokens":2,"total_tokens":11}}

data: [DONE]
```

An error before the first chunk is an ordinary JSON error response with its own status;
when a worker rejects a streaming request, SMG keeps the worker's content type
(`application/json`, not `text/event-stream`) so SSE clients still see the error body.

If the stream fails after it has started — whether SMG builds the stream itself
(gRPC and ZMQ workers) or relays it from an HTTP worker — SMG ends it with
`data: {"error": {"message": "...", "type": "..."}}` followed by `data: [DONE]`, so the
transfer closes cleanly and the client reads why the stream stopped. An error event an
HTTP worker writes into its own stream is relayed as it arrives.

In the error event SMG writes, the `type` is `stream_error` when the worker fails the
stream: its connection breaks, its server cuts the stream, it answers a server error
or a timeout after the first chunk, or the engine itself reports that the request
failed. In a stream SMG builds itself, any other status the engine answers mid-stream
keeps the `type` it would carry in an error body (see [Error Format](#error-format)):
for example `invalid_request_error` when the engine rejects the request after its first
chunk, or `rate_limit_error` for capacity pushback. `internal_error` means the failure
was in SMG's own processing.

When the gateway's own request timeout is what cuts the stream —
[`--request-timeout-secs`](../configuration.md#request-handling-configuration) or the
worker's `timeout_secs` on an HTTP worker, `--grpc-request-timeout-secs` on a gRPC
worker — the `stream_error` event also carries `"code": "call_upstream_timeout"`, the
same code the request's [504](#error-codes) carries when the timeout expires before the
response starts. When the worker itself cuts the stream (its connection breaks, or its
server closes the stream mid-answer), the error event carries no `code`, so clients can
distinguish the request's time budget running out from a worker failure. On a ZMQ
worker, `--request-timeout-secs` (or the worker's `timeout_secs`) bounds the stream the
same way, but the error event that ends it carries no `code`.

A quiet open SSE response can contain `: ping` comments between events. SMG
sends them after 15 seconds of silence by default, including while waiting for
the first token. SSE clients should ignore comment lines. Configure or disable
them with [`--sse-keepalive-secs`](../configuration.md#streaming-keepalives).

#### Stream Usage

| `stream_options` field | Default | Effect |
|------------------------|---------|--------|
| `include_usage` | `false` (Kimi, MiniMax: `true`) | Send the whole request's usage in a final chunk with an empty `choices` array |
| `continuous_usage_stats` | `false` | gRPC workers, except for gpt-oss (Harmony) models: with `include_usage: true`, every chunk also carries a running `usage` snapshot (the prompt plus the tokens generated so far) |

On HTTP workers `stream_options`, including keys SMG does not model, is forwarded to the
engine, which produces the usage chunks.

The Kimi and MiniMax profiles turn `include_usage` on for streaming requests that leave
it unset, on every backend; an explicit `false` is kept.

The DeepSeek V4 profile uses DeepSeek's stream format on gRPC workers instead: aggregate
usage rides on the final finish chunk whether or not `include_usage` is set, and no
usage-only chunk follows. With `include_usage: true`, earlier chunks carry
`"usage": null`. `continuous_usage_stats` does not apply, and if the backend stream ends
before every choice completes, the finish chunk carries no aggregate usage.

---

### Completions

Create a text completion (legacy API).

```
POST /v1/completions
```

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | Yes | Model identifier |
| `prompt` | string/array | Yes | A string, an array of strings, an array of token IDs, or an array of token-ID arrays; an array must be non-empty, and a batch holds at most 2,048 prompts (one flat token-ID array is a single prompt, whatever its length) |
| `max_tokens` | integer | No | Maximum tokens to generate |
| `temperature` | number | No | Sampling temperature (0-2) |
| `top_p` | number | No | Nucleus sampling parameter, greater than 0 and at most 1 |
| `n` | integer | No | Completions per prompt (1-128) |
| `best_of` | integer | No | Candidates to generate server-side (0-20); must be at least `n` (equal is the plain request), and a `best_of` greater than `n` cannot be combined with `stream` |
| `logprobs` | integer | No | Log probabilities of the most likely tokens (0-20, the bound of chat's `top_logprobs`; the public API's own limit of 5 is not imposed) |
| `stream` | boolean | No | Enable streaming |
| `stream_options` | object | No | `include_usage`; only allowed with `stream: true` |
| `stop` | string/array | No | Up to 4 non-empty stop sequences |
| `echo` | boolean | No | Echo prompt in response (default `false`; a `null` reads as the default) |
| `suffix` | string | No | Text that comes after the completion |
| `presence_penalty`, `frequency_penalty` | number | No | Penalties (-2 to 2) |
| `seed` | integer | No | Seed for best-effort deterministic sampling |
| `user` | string | No | End-user identifier |

Completions takes the same [extension fields](#extension-fields) as Chat Completions except
the chat-only ones (`continue_final_message`, `separate_reasoning`, `stream_reasoning`,
`chat_template_kwargs`, `return_prompt_text`), plus a `json_schema` string constraint.
On gRPC workers each prompt in an array is its own engine request.

A prompt can arrive already tokenized: an array of token IDs (unsigned 32-bit integers,
such as those [`/v1/tokenize`](extensions.md#protected-utility-endpoints) returns), or an
array of token-ID arrays for a batch. The first element of an array fixes its shape — a string
makes it an array of text prompts, an integer an array of token IDs, an array a batch of
token-ID prompts. A mixed array, a negative, fractional, or out-of-range ID, an empty
`prompt` array, an empty ID list in a batch, and a batch of more than 2,048 prompts
(`400` `array_above_max_length`) are all rejected.

On gRPC workers token IDs bypass the gateway's tokenizer and reach the engine exactly as
sent. `usage.prompt_tokens` counts the IDs, and with `echo: true` each choice opens with
the decoded text of its prompt's IDs (special tokens included; an ID the tokenizer has no
text for adds none). On that path every ID must be a token of the model — in its
tokenizer's vocabulary, added tokens included, or within the embedding table its workers
report — otherwise the request is rejected with `invalid_prompt_token` before any worker
is called (see [Error Codes](#error-codes)). On HTTP workers the prompt is forwarded as
sent and the engine applies its own handling.

#### Example Request

```bash
curl http://localhost:30000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "prompt": "The quick brown fox",
    "max_tokens": 50
  }'
```

#### Response

```json
{
  "id": "cmpl-abc123",
  "object": "text_completion",
  "created": 1705312345,
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "choices": [
    {
      "text": " jumps over the lazy dog.",
      "index": 0,
      "logprobs": null,
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 4,
    "completion_tokens": 7,
    "total_tokens": 11
  }
}
```

On gRPC and ZMQ workers SMG builds the response itself, and every choice — in a
buffered response and in each chunk of a stream — carries a `logprobs` key, as the
public API sends it. When log probabilities were not requested the key is `null` on
every choice. When they were, a stream chunk with none to carry, such as the chunk
bearing the `finish_reason`, still shows `null`. On HTTP workers the response body,
buffered or streamed, is relayed as the engine wrote it.

---

### Decisions

Ask predicate (yes/no), choice, and score questions about shared evidence. The model
scores each question's possible answers instead of generating text, and every answer
carries a probability distribution.

```
POST /v1/decisions
```

Requests are always treated as non-streaming: there is no `stream` field, and SMG returns
a single JSON body.

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | Yes | Model identifier. A name configured with `--model-alias` is accepted and resolved to its canonical model |
| `input` | string/array | Yes | The evidence every question is answered against: a plain string (at most 10,485,760 characters), or an array of `user` messages (see [Decision Input](#decision-input)) |
| `questions` | array | Yes | Questions to answer, at most 2,048 per request; answers come back in the same order (see [Decision Questions](#decision-questions)) |
| `safety_identifier` | string | No | Opaque end-user identifier, at most 128 characters |

Fields SMG does not model — on the request and on its messages, parts, questions, choices,
and levels — are kept as backend extensions: they are forwarded unchanged to non-SGLang
HTTP workers and rejected with `400` on SGLang workers (see [Decision Workers](#decision-workers)).

#### Decision Input

As an array, each `input` message has:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `role` | string | Yes | Must be `user` |
| `type` | string | No | `message`, when present |
| `content` | string/array | Yes | Text (at most 10,485,760 characters), or an array of `input_text` and `input_image` parts |

| Part `type` | Payload | Limits |
|-------------|---------|--------|
| `input_text` | `text` | At most 10,485,760 characters per part |
| `input_image` | `image_url`, optional `detail` (`low`, `high`, `auto`, `original`) | Must be an inline base64 image data URL (`data:image/png;base64,...`); external URLs and file IDs are rejected. At most 128 images per request |

`model`, `instructions`, `name`, `description`, and `label` values each take at most
1,048,576 characters. Each question is scored as a prompt of its own, so a request takes
at most 2,048 questions. A limit violation is rejected with `400` before routing.

#### Decision Questions

Every question has a `type`, required `instructions`, and an optional `name`. Names need
not be unique: each answer repeats its question's `name` (`null` when unset), and answers
keep question order.

| `type` | Extra fields | The model estimates |
|--------|--------------|---------------------|
| `predicate` | — | The probability that the statement in `instructions` is true |
| `choice` | `choices`: array of `{"value": ...}` with an optional `description`; `value` is a string or boolean, and `true` is distinct from `"true"` | A probability for each choice |
| `score` | `levels`: array of `{"label": "..."}` with an optional `description`, ordered from lowest to highest | A probability for each level |

#### Example Request

```bash
curl http://localhost:30000/v1/decisions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "Qwen/Qwen3-4B-Instruct-2507",
    "input": "The delivery arrived a day late, but the package was intact and support was friendly.",
    "questions": [
      {"type": "predicate", "instructions": "Did the delivery arrive on time?"},
      {"type": "choice", "name": "sentiment", "instructions": "What is the overall sentiment?",
       "choices": [{"value": "positive"}, {"value": "negative"}]},
      {"type": "score", "instructions": "Rate the customer experience.",
       "levels": [{"label": "poor"}, {"label": "fair"}, {"label": "good"}]}
    ]
  }'
```

#### Response

```json
{
  "model": "Qwen/Qwen3-4B-Instruct-2507",
  "answers": [
    {"type": "predicate", "name": null, "probability": 0.11},
    {"type": "choice", "name": "sentiment", "choice": "positive", "confidence": 0.74,
     "probabilities": [
       {"value": "positive", "probability": 0.87},
       {"value": "negative", "probability": 0.13}
     ]},
    {"type": "score", "name": null, "score": 1.62, "confidence": 0.55,
     "probabilities": [
       {"value": 0, "label": "poor", "probability": 0.08},
       {"value": 1, "label": "fair", "probability": 0.22},
       {"value": 2, "label": "good", "probability": 0.70}
     ]}
  ],
  "usage": {
    "input_tokens": 182,
    "output_tokens": 0,
    "total_tokens": 182,
    "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
    "output_tokens_details": {"reasoning_tokens": 0}
  }
}
```

Each answer carries its question's `type` and `name` plus:

| `type` | Fields |
|--------|--------|
| `predicate` | `probability` (0–1) that the statement is true |
| `choice` | `choice` — the `value` of the most probable choice; `confidence` (0–1); `probabilities` — one `{value, probability}` entry per choice, in request order |
| `score` | `score` — the probability-weighted average of the level indices, not a winning level (level `i` in request order has `value: i`, so 3 levels give a score between 0 and 2); `confidence` (0–1); `probabilities` — one `{value, label, probability}` entry per level |
| `refusal` | No further fields: the worker declined to answer the question. SMG's own SGLang scoring always produces one of the three types above |

`usage` reflects scoring work: on SGLang workers (both the HTTP translation and gRPC
scoring) the answer labels are scored without generating tokens, so `output_tokens` and
`output_tokens_details.reasoning_tokens` are `0` and `total_tokens` equals `input_tokens`.

On gRPC workers each question is scored as its own prompt over the shared input —
`input_tokens` sums those prompts — and `input_tokens_details.cached_tokens` reports the
engine's prefix-cache hits. The SGLang HTTP translation returns `0` for both cache
counters, meaning unreported rather than measured. Non-SGLang HTTP workers return their
own usage object.

#### Decision Workers

What serves the request depends on the worker:

| Worker | Behavior |
|--------|----------|
| HTTP (SGLang runtime) | SMG translates the request to SGLang's native System One API (`POST /v1/systemone`, as served by SGLang 0.5.21) and maps the reply back to the Decisions shape |
| HTTP (other runtimes) | The request is forwarded to the worker's own `/v1/decisions`, unknown fields included; the worker's response — errors included — is returned as is |
| gRPC (regular mode, SGLang runtime) | SMG renders one prompt per question with the model's chat template and scores the answer labels through the engine, without generation |
| PD, EPD, ZMQ, and external providers | Not implemented (`501` `decisions_not_supported`) |

In a mixed fleet, SMG dispatches Decisions only to regular HTTP workers and regular SGLang
gRPC workers serving the model.

The SGLang paths (HTTP translation and gRPC scoring) reject these requests with `400`
`unsupported_decisions_request` before dispatch:

- `input_image` parts — SGLang Decisions takes text evidence only
- unknown fields anywhere on the request — SGLang Decisions cannot honor them
- empty or whitespace-only text evidence or `instructions`
- no questions, a `choice` question outside 1–255 choices, or a `score` question outside 1–10 levels

gRPC scoring also depends on the model: the internal answer labels SMG scores (`yes`/`no`,
option letters, level digits — your own choice values and level labels are unrestricted)
must each be one distinct token after the chat prompt, and the model's chat template must
produce plain text without leaving a reasoning block open. A model that cannot satisfy
this answers `400`.

#### Decision Errors

| Status | `code` | Returned when |
|--------|--------|---------------|
| 400 | The failure's code (see [Error Format](#error-format)) | The body is not valid JSON (`invalid_json`), does not match the schema (`invalid_value` for a non-`user` role or an unknown question `type`, `invalid_type` for a numeric choice `value`, ...), or fails a limit (`invalid_value` for a length limit, `array_above_max_length` for more than 2,048 questions, `too_many_images`, `invalid_image_url`); `param` names the offending field when one is known |
| 400 | `unsupported_decisions_request` | An SGLang worker was selected and the request needs something SGLang Decisions does not support (see [Decision Workers](#decision-workers)) |
| 404 | `model_not_found` | No worker serves the model |
| 501 | `decisions_not_supported` | No regular HTTP worker and no regular SGLang gRPC worker serves the model |
| 502 | `invalid_decisions_response` | An SGLang worker (HTTP translation or gRPC scoring) reported success, but the result could not be mapped to a valid Decisions response |

Backend errors on the SGLang HTTP translation keep their status and OpenAI error body.

For tenant rate limiting on Decisions, see
[Tenant Rate Limiting](../tenant-rate-limiting.md).

---

### List Models

List available models.

```
GET /v1/models
```

#### Example Request

```bash
curl http://localhost:30000/v1/models
```

#### Response

```json
{
  "object": "list",
  "data": [
    {
      "id": "meta-llama/Llama-3.1-8B-Instruct",
      "object": "model",
      "created": 0,
      "owned_by": "self_hosted"
    }
  ]
}
```

The list covers the models served by self-hosted workers, each once under its canonical
ID, followed by one entry per alias (`--model-alias` names and model-card `aliases`
entries), so every name a client may send is one it can discover. An alias is listed under
the model the registry resolves it to and nowhere else: an alias two workers' cards declare
appears once, and a name that is also a registered model's ID is never listed as an alias.
`created` is always `0`, and a self-hosted entry's `owned_by` is `self_hosted`.

When no self-hosted worker serves any model, the endpoint returns `503` in the gateway's
JSON [error envelope](#error-format) with the code `no_models_available`.

The endpoint needs no key. If the caller does send a bearer token (or an `x-api-key`
header) that is not one of the gateway's own keys, SMG treats it as the caller's own
provider key: it calls `/v1/models` on the registered external providers of the caller's
API family with that token and returns the first non-empty list, falling back to the
self-hosted list. A request carrying `anthropic-version` reaches the Anthropic providers
alone; every other request reaches the OpenAI-compatible ones — OpenAI, xAI, custom
providers, and external workers that name no provider — so a key presented in one
family's API never reaches another family's provider, and a Gemini provider is asked by
neither. A gateway key (`--api-key` or `--tenant-api-key`) is never forwarded to a
provider.

On that provider list, `owned_by` is the provider name for the recognized provider hosts
(`openai`, `anthropic`, `xai`, `gemini`) and `self_hosted` for a provider at any other
host.

A request carrying an `anthropic-version` header gets its inventory in the Anthropic
Messages shape instead: a single page with `has_more` (always `false`), `first_id`, and
`last_id`, whose `data` entries carry `type`, `id`, `display_name` (the model ID when no
display name is known), and `created_at` (`1970-01-01T00:00:00Z`, the counterpart of
`created: 0`). Errors then come in the Messages envelope (top-level `type: "error"` and a
`request_id`). The same header selects the shape on [Retrieve Model](#retrieve-model).

#### External Inventory

`include_external=true` on the query adds the models of the registered
[external workers](../../getting-started/external-providers.md) to the list, without
asking any provider:

```bash
curl "http://localhost:30000/v1/models?include_external=true" \
  -H "Authorization: Bearer <gateway key>"
```

The opt-in requires a gateway key (`--api-key` or `--tenant-api-key`), sent as
`Authorization: Bearer` or `x-api-key`. Any other request — one carrying a caller's own
provider key, or no credential at all — gets `403` with the code
`external_inventory_requires_gateway_key`; the opt-in never triggers the BYOK fan-out
above.

The external entries are each worker's model cards as registration wrote them — the
models [discovered while registering the worker](../../getting-started/external-providers.md#at-registration)
— never a model list later refreshed with a caller's key. External model aliases are not
listed, and [Retrieve Model](#retrieve-model) is outside the opt-in. The combined list is
in ID order, and a self-hosted card or alias wins an ID collision with an external card.

On an external entry, `owned_by` is the provider the model card names. A card that names
no provider is listed under its worker's — the `provider` the worker's spec declares,
else the provider recognized from its URL host — and shows `self_hosted` when the worker
has neither.

The opt-in also works in the Anthropic Messages shape, which lists the same combined
inventory; Messages entries carry no owner field.

`include_external` takes `true` or `false` (absent means `false`), at most once. Any
other value, or the parameter given twice, answers `400` `invalid_query_parameter`.

A gateway with no registered worker at all still answers `503` `no_models_available`.
With at least one worker registered, the opt-in list answers `200` even when there is no
model card to list (`"data": []`) — unlike the default list, which answers `503` whenever
the self-hosted inventory is empty.

---

### Retrieve Model

Fetch one model's card.

```
GET /v1/models/{model}
```

Like [List Models](#list-models), this is a public route and answers without a key.

`{model}` takes the whole rest of the path, so an ID with a slash in it works raw or
percent-encoded: `/v1/models/meta-llama/Llama-3.1-8B-Instruct` and
`/v1/models/meta-llama%2FLlama-3.1-8B-Instruct` name the same model. An alias — a name
configured with `--model-alias`, or an `aliases` entry on a worker's model card (see the
[Worker Spec](admin.md#worker-spec)) — resolves to its canonical model, and the response
carries the canonical ID. The route answers from the self-hosted inventory only; it never
asks an external provider.

#### Example Request

```bash
curl http://localhost:30000/v1/models/meta-llama/Llama-3.1-8B-Instruct
```

#### Response

```json
{
  "id": "meta-llama/Llama-3.1-8B-Instruct",
  "object": "model",
  "created": 0,
  "owned_by": "self_hosted"
}
```

With an `anthropic-version` header, the response is the Anthropic model object (`type`,
`id`, `display_name`, `created_at`) instead.

An unknown ID gets the same `404` `model_not_found` as every other route, in the OpenAI
[error envelope](#error-format) — or, under `anthropic-version`, in the Messages envelope
(top-level `type: "error"`, `error.type` `not_found_error`, and a `request_id`), the same
refusal `/v1/messages` gives that model.

---

### Audio Transcriptions

Transcribe an audio file (batch).

```
POST /v1/audio/transcriptions
```

The request is `multipart/form-data`:

| Field | Required | Description |
|-------|----------|-------------|
| `file` | Yes | The audio file; must not be empty |
| `model` | Yes | Model identifier |
| `language` | No | Language of the audio |
| `prompt` | No | Text to guide the transcript |
| `response_format` | No | Output format (default `json`) |
| `temperature` | No | Sampling temperature (0.0-1.0) |
| `timestamp_granularities[]` | No | `word` or `segment`; repeat the field for both |
| `stream` | No | `true`/`false` (or `1`/`0`) |

A malformed form, a missing or empty `file`, a missing `model`, an out-of-range
`temperature`, or an unparseable `stream` gets a plain-text `400` before routing. Other
form fields are ignored.

```bash
curl http://localhost:30000/v1/audio/transcriptions \
  -F file=@audio.wav \
  -F model=Qwen/Qwen3-ASR-1.7B
```

What serves the request depends on the worker:

| Worker | Behavior |
|--------|----------|
| HTTP | The form is forwarded to the worker's `/v1/audio/transcriptions`; the worker's model and options apply |
| gRPC (regular mode) | SMG runs transcription as its own pipeline endpoint: it turns the audio into a chat turn, renders it with the model's chat template, and returns the transcript. Supported families: Qwen3-ASR and Nemotron-3.5-Transcribe |
| PD, EPD, and external providers | Not implemented (`501`) |

On gRPC, a model's family comes from its ID, or a serving worker's model ID or
model-identity label, ignoring case: `qwen3-asr` or `qwen3_asr` means Qwen3-ASR, and
`nemotron-3.5-transcribe` or `nemotron3_5_transcribe` means Nemotron-3.5-Transcribe. Audio
input over gRPC is accepted by TokenSpeed workers, by vLLM workers that process media
themselves, and — for Nemotron-3.5-Transcribe, whose audio SMG preprocesses into tensors
itself — by plain vLLM workers too (see
[Engine Support](../../concepts/architecture/multimodal.md#engine-support));
other gRPC runtimes answer `400` `multimodal_not_supported`. The gRPC endpoint is
whole-file only:

| Request | gRPC result |
|---------|-------------|
| A model outside the supported families | `400` `audio_transcription_model_not_supported` |
| `stream: true` | `400` `streaming_transcription_not_supported` |
| Any `timestamp_granularities` | `400` `transcription_timestamps_not_supported` |
| `response_format` of `srt`, `vtt`, or `verbose_json` | `400` `unsupported_transcription_response_format` |
| On Qwen3-ASR, a `language` outside the model's list (ISO code or English name, such as `en` or `English`) | `400` `unsupported_transcription_language` |
| On Qwen3-ASR, a `prompt` over 4096 bytes | `400` `asr_prompt_too_long` |

`response_format: json` returns `{"text": "..."}` and `text` returns the plain transcript.
Sampling is greedy unless `temperature` is set. On Qwen3-ASR, a given `language` pins the
transcript language. Nemotron-3.5-Transcribe reads neither optional field: the caller's
`prompt` is dropped and `language` is ignored — the model transcribes verbatim in the
language as spoken.

---

### Realtime API

SMG proxies the OpenAI Realtime API to a realtime-capable worker. Both the OpenAI router
(to an upstream provider) and the HTTP router (to a **local** worker labeled
[`realtime: "true"`](../../getting-started/multiple-workers.md#realtime-capable-workers))
support it. The worker must speak the OpenAI Realtime protocol — for local workers, for
example vLLM serving an ASR model with the realtime task. SMG relays frames as the worker
sent them; error frames are the one exception (see [Upstream Errors](#upstream-errors)).

| Endpoint | Transport | Purpose |
|----------|-----------|---------|
| `GET /v1/realtime` | WebSocket | Bidirectional realtime session (e.g. live streaming transcription) |
| `POST /v1/realtime/calls` | WebRTC (SDP) | Browser/WebRTC realtime session |
| `POST /v1/realtime/sessions` | HTTP | Create a realtime session |
| `POST /v1/realtime/client_secrets` | HTTP | Mint an ephemeral client secret |
| `POST /v1/realtime/transcription_sessions` | HTTP | Create a realtime transcription session |

`GET /v1/realtime` requires the `model` query parameter and answers `400` without it.
`POST /v1/realtime/calls` takes the model from the `model` query parameter for an
`application/sdp` body, or from the session JSON in a `multipart/form-data` body.

#### Upstream Errors

A refusal loses the account identifiers in a JSON error's `error.message` before it
reaches the caller: phrases naming an organization (`organization org-…`) or a project
(`project proj_…`) are removed, as on every provider relay (see
[Provider Error Responses](../../getting-started/external-providers.md#provider-error-responses)).
Both routers do this, so error frames from local realtime workers are sanitized too.

- A non-success answer to a realtime REST call or to the `/v1/realtime/calls` SDP
  exchange is returned under the upstream's status and content type with its body
  sanitized this way.
- On a WebSocket session, `error` events and
  `conversation.item.input_audio_transcription.failed` events are the only frames SMG
  rewrites, with the same rule; every other frame is relayed as it came, never
  re-serialized.
- On a WebRTC session, the events relayed over the data channel are held to the same
  rule: `error` and `conversation.item.input_audio_transcription.failed` events are
  rewritten, and every other frame, binary frames included, is relayed as it came.

#### WebSocket example

```python
# pip install websockets
import asyncio, websockets

async def main():
    url = "ws://localhost:30000/v1/realtime?model=Qwen/Qwen3-ASR-1.7B"
    headers = {"Authorization": "Bearer your-api-key"}
    async with websockets.connect(url, additional_headers=headers) as ws:
        # Send realtime events (session.update, input_audio_buffer.append, ...)
        # and receive transcription/response events from the worker.
        ...

asyncio.run(main())
```

---

## Provider Profiles

Some model families come with a vendor contract that differs from the OpenAI baseline.
SMG picks a provider profile from the request's `model` and applies that profile's
defaults and validation to Chat Completions requests before routing, on every backend.

### Profile Selection

A profile matches when any `/`-separated segment of the model ID starts with one of its
markers, ignoring case, so `moonshotai/Kimi-K2-Instruct` and `/models/kimi-k3` both select
Kimi.

| Profile | Selected by |
|---------|-------------|
| Kimi | `kimi*`, `moonshot*`; the K3 rules apply to `kimi-k3*` and `kimi_k3*` |
| MiniMax | `minimax*`, `abab*` |
| z.ai (GLM) | `glm*`, `zai*`, `z-ai*`; the GLM-5.3 rules apply to `glm-5.3*`, `glm5.3*`, `glm_5.3*`, `glm-5-3*`, `glm5-3*` (a marker's last digit must not be followed by another: `glm-5.30` is not GLM-5.3) |
| DeepSeek V4 | A segment equal to `deepseek-flash`, `deepseek-v4-flash`, `deepseek-v4-pro`, `deepseek-v4.1-flash`, `deepseek-v4.1-flash-1017`, or `deepseek-v4.1-flash-1214` |
| OpenAI baseline | Everything else, including older DeepSeek models and `THUDM/chatglm3-6b` |

Aliases follow their model. A name that resolves to a served model — a `--model-alias`
name or a model-card alias — takes the profile of the model it reaches, so an opaque
alias of a GLM-5.3 or Kimi K3 model is held to that series' rules. In the other
direction, a self-hosted model served under a vendor-named alias (Kimi, MiniMax, z.ai,
DeepSeek) takes that vendor's contract under every one of its names; when two aliases of
one model name different vendors, the first configured wins and the conflict is logged.
An OpenAI-looking alias (`gpt-4o` for a local model) binds nothing: the request is judged
as the self-hosted model it reaches, not under OpenAI's own rules. Message-level
extension fields that belong to another profile (such as Kimi's message `tools` sent to a
non-Kimi model) are dropped before dispatch, with one warning logged per request.

Profile defaults and validation apply to `/v1/chat/completions` requests that pass
through SMG's request validation. `/v1/responses` does not take them — of the profile
behaviors, only the GLM-5.3 effort mapping reaches the prompts the gRPC pipeline renders
from Responses requests — and a request the HTTP router streams to the worker unparsed
skips them (see
[Request Streaming](../../concepts/performance/request-streaming.md)).

### Validation Rules

A violation is rejected with `400` in the validation envelope (see
[Error Format](#error-format)): `error.type` is `invalid_request_error`, `error.code` is
the rule code from the last column, and `error.message` carries the rule's message.
Most profile rules judge the request as a whole, so `error.param` is null; the rules that
judge one field (GLM-5.3-Flash's sampling rows and Kimi K3's strict-tool row below) name
it in `param`:

```json
{
  "error": {
    "message": "__all__: invalid thinking.type: only enabled or disabled is allowed for this model",
    "type": "invalid_request_error",
    "param": null,
    "code": "thinking_type_not_supported"
  }
}
```

| Profile | Rejected | Rule code |
|---------|----------|-----------|
| All except MiniMax | A `root` message | `invalid_role` |
| Kimi | `tools` on a `user` or `assistant` message | `tools_role_restricted` |
| Kimi | `tools` on a `system` or `developer` message that is not a list of tools | `tools_malformed` |
| Kimi | A non-empty message `tools` list together with non-empty content on that message | `tools_content_conflict` |
| Kimi | A message tool whose `type` is not `function` | `tool_type_unsupported` |
| Kimi | A message tool name not matching `[A-Za-z_][A-Za-z0-9_]*`, or longer than 256 characters | `tool_name_invalid` |
| Kimi | A message tool name already declared in `tools` or on another message | `tool_name_duplicate` |
| Kimi K3 | `temperature` other than 0, 0.6, or 1; `top_p` other than 0.95; a non-zero `presence_penalty` or `frequency_penalty`; `n` other than 1 | `temperature_not_allowed`, `top_p_not_allowed`, `presence_penalty_not_allowed`, `frequency_penalty_not_allowed`, `n_not_allowed` |
| Kimi K3, z.ai | `thinking.type: adaptive` | `thinking_type_not_supported` |
| Kimi K3 | `thinking.effort` other than `low`, `high`, or `max`; K3.1 (`kimi-k3.1*`, `kimi_k3.1*`, the marker not followed by a letter or digit: `kimi-k3.15` is not K3.1) also takes `medium` | `thinking_effort_invalid` |
| Kimi K3 | A tool declared with `strict: true` whose `parameters` schema no finite value can satisfy (every value needs another copy of itself); `param` names the schema's place | `invalid_function_parameters` |
| MiniMax | A tool-call ID used twice in the history | `tool_call_id_duplicate` |
| MiniMax | A `tool` message whose `tool_call_id` answers no pending call | `tool_call_id_mismatch` |
| MiniMax | Historical tool-call `arguments` that are non-empty but not a JSON object | `tool_call_arguments_invalid_json` |
| MiniMax | A tool call with no `tool` message answering it | `tool_call_unanswered` |
| z.ai | `thinking.effort` or `reasoning_effort` outside `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` (GLM-5.3 also rejects `none`: the series cannot switch thinking off) | `reasoning_effort_not_allowed` |
| z.ai GLM-5.3 | `thinking.type: disabled` | `thinking_disabled_not_supported` |
| z.ai | A tool whose `type` is not `function` | `tool_type_not_supported` |
| z.ai | A `file_url` content part (SMG does not fetch files for the model) | `content_part_not_supported` |
| z.ai GLM-5.3-Flash | A `do_sample` that is neither a boolean nor `null` | `invalid_flash_boolean` |
| z.ai GLM-5.3-Flash | `temperature` outside 0–1 | `temperature_out_of_range` |
| DeepSeek V4 | `reasoning_effort` or `thinking.effort` outside `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` — the names alone: a numeric effort is refused | `reasoning_effort_not_allowed` |
| DeepSeek V4 | `chat_template_kwargs.thinking` or `enable_thinking` that is neither a boolean nor `null` | `invalid_thinking_override` |
| DeepSeek V4 | `chat_template_kwargs.thinking` and `enable_thinking` that disagree | `conflicting_thinking_overrides` |
| OpenAI | `max_tokens` and `max_completion_tokens` set together, whatever the two values | `invalid_parameter_combination` |
| OpenAI | `response_format` of `json_object` without the word "json" (any case) in any message's text | `json_object_requires_json_in_messages` |
| OpenAI | A `json_schema` response format with `strict: true` whose schema holds an object without `additionalProperties: false`; the message names the object's place | `invalid_json_schema` |
| OpenAI | A tool declared with `strict: true` whose `parameters` schema holds an object without `additionalProperties: false`; the message names the tool and the object's place | `invalid_function_parameters` |
| OpenAI, DeepSeek V4 | A `tool` message with no assistant `tool_calls` message before it, or cut off from the calls by another role's message or by an assistant message without calls | `tool_message_without_tool_calls` |
| OpenAI, DeepSeek V4 | A `tool` message whose `tool_call_id` the `tool_calls` right before it did not issue, or a second `tool` message for a call already answered | `tool_call_id_not_found` |
| OpenAI, DeepSeek V4 | An assistant message whose `tool_calls` are not each answered by a `tool` message before the next non-`tool` message or the end of `messages`; the error lists the unanswered IDs | `tool_calls_without_tool_messages` |

z.ai and DeepSeek V4 check both effort spellings, even the one that `thinking.effort`
shadows.

The OpenAI rows mirror OpenAI's public API, which refuses an unpaired tool history,
the two token caps set together, an unprompted `json_object`, and a strict schema with
an open object. In these rows, OpenAI means models named as OpenAI's own, not everything the
OpenAI baseline catches: a `/`-separated segment of the model ID starts with `gpt-`,
`chatgpt-`, `codex-`, `computer-use-preview`, `text-embedding-`, or `omni-moderation`;
is `o1`, `o3`, or `o4` alone or followed by a dash (the reasoning series); or is exactly
`openai`. An ID with any segment starting with `gpt-oss` (the open-weight models) is
never OpenAI's own, whatever its other segments. The DeepSeek V4 rows cover the models
listed under [Profile Selection](#profile-selection).

The answers to one turn's calls may come as consecutive `tool` messages in any order,
one per call. For models under neither contract, SMG passes the history through and the
engine decides what shape it accepts (MiniMax has its own pairing rows above). On
gRPC workers, the Responses endpoint holds tool results to the same two contracts in
its own input format (see [Input Formats](responses.md#input-formats)).

### Defaults and Rewrites

| Profile | Behavior |
|---------|----------|
| Kimi | Streaming requests get `stream_options.include_usage: true` unless set. Tools declared on `system` and `developer` messages join the request's `tools` for `tool_choice`, the tool-choice constraint, and tool-call parsing; a `system` message that only declares tools may omit `content` |
| Kimi K3 | Omitted fields get the contract values: `temperature` 1.0, `top_p` 0.95, `presence_penalty` 0, `frequency_penalty` 0, `n` 1 |
| MiniMax | Streaming requests get `stream_options.include_usage: true` unless set. `root` messages are hoisted above all other messages and merged into one leading message that keeps the `root` role: texts are joined by a blank line in their original order, a parts list keeps its parts, and the merged message carries the first one's `name`. On gRPC workers, responses are scanned for tool calls even when the request declares no tools |
| z.ai | `thinking.clear_thinking` becomes the `clear_thinking` chat-template variable unless `chat_template_kwargs` sets it. `tool_stream` is accepted and dropped (SMG streams tool-call deltas anyway). GLM-5.x, GLM-4.7, and GLM-4.6 get `temperature` 1.0 and `top_p` 0.95 when omitted |
| z.ai GLM-5.3 | Effort `minimal` → `low`, `medium` → `high`, and `xhigh` → `max` in both `reasoning_effort` and `thinking.effort`, matching z.ai's own API; workers and external providers see only the level |
| z.ai GLM-5.3-Flash | `do_sample: false` turns sampling greedy: `temperature` 0, `top_p` 1, `top_k` 1. A `top_p` of 0 is encoded as top-1 (`top_p` 1, `top_k` 1), which the gRPC backends would otherwise read as unset |
| DeepSeek V4 | Effort `minimal` → `low`, `medium` and `xhigh` → `high`, and `ultra` → `max` in both effort fields, matching DeepSeek's own API; workers and external providers see only the level. A `tool_choice` of `required` or a named function on a request that declares no tools is dropped, as DeepSeek's API reads it: the prompt renders without the choice, instead of the `tool_choice_requires_tools` refusal every other model gives (an `allowed_tools` choice still requires tools). `thinking.type: adaptive` → `enabled`, as DeepSeek's own API reads it: thinking turns on, winning over an effort of `none`, and workers and external providers see `enabled`. Otherwise thinking is on unless turned off (`thinking.type: disabled`, effort `none`, or a template override). The decision is written to `chat_template_kwargs.thinking` when that is unset. Streams use DeepSeek's usage format (see [Stream Usage](#stream-usage)) |

---

## Error Responses

### Error Format

Errors that SMG generates use this envelope and repeat `code` in the `X-SMG-Error-Code`
response header:

```json
{
  "error": {
    "type": "invalid_request_error",
    "code": "context_length_exceeded",
    "message": "This model's maximum context length is 2048 tokens. However, your request has 2310 input tokens. Please reduce the length of the input.",
    "param": null
  }
}
```

`type` is the public API's vocabulary, which clients switch on: `invalid_request_error` for a 4xx
(the detail is in `code`; a 403 is `permission_error` and a 429 `rate_limit_error`) and `server_error`
for a 5xx. Request parsing and validation failures use the same envelope and carry the
header too. Their `code` names the failure, and `param` names the offending
field when one is known (for example `messages[0].content`); it is null for a syntax error
or a rule over the whole request:

| Failure | `code` |
|---------|--------|
| The body is not valid JSON, or its objects and arrays nest more than 127 levels | `invalid_json` |
| The body does not match the request schema | `missing_required_parameter`, `unknown_parameter`, `invalid_type` (a value of the wrong shape, including a non-object body), `invalid_value` (a value outside an enumeration), or `integer_below_min_value` (a negative integer where the field cannot be negative) |
| A field crosses a documented bound | The kind of value and the bound crossed: `integer_above_max_value`, `decimal_below_min_value`, `string_above_max_length`, `empty_array`, `empty_string`, ... |
| A cross-field or [provider-profile](#provider-profiles) rule fails | The rule's own code: `stream_options_requires_stream`, `tool_choice_requires_tools`, `mutually_exclusive_parameters`, ... |
| The `Content-Type: application/json` header is missing, the body is not the valid gzip stream its `Content-Encoding` names (see [Compressed Request Bodies](#compressed-request-bodies)), or the body fails to parse for any other reason | `json_parse_error` |

A `401` from API-key authentication uses this envelope too — `code` `invalid_api_key`,
with a `WWW-Authenticate: Bearer` challenge — but, unlike the failures above, carries no
`X-SMG-Error-Code` header. Errors from HTTP workers are
relayed with the worker's status and body. An external provider's error is relayed under
its status too, minus the account identifiers in its message (see
[Provider Error Responses](../../getting-started/external-providers.md#provider-error-responses)).
SMG never forwards a worker's `X-SMG-Error-Code` header, so that header always means SMG
itself produced the error.

### Error Codes

| Status | `code` | Returned when |
|--------|--------|---------------|
| 400 | `invalid_json` | The body is not valid JSON, or its objects and arrays nest more than 127 levels, counting the request object itself. A deeper body is refused before any field is validated, with a syntax-error message reporting that the recursion limit was exceeded |
| 400 | `missing_required_parameter`, `unknown_parameter`, `invalid_type`, `invalid_value`, `integer_below_min_value` | The body does not match the request schema; `param` names the field when one is known |
| 400 | `integer_above_max_value`, `decimal_below_min_value`, `string_above_max_length`, `empty_array`, `empty_string` (for example a tool declared with an empty name), ... | A field is outside its documented bounds; the code names the kind of value and the bound crossed, `param` the field |
| 400 | The rule's code | A cross-field rule (`stream_options_requires_stream` for `stream_options` without `stream`, `top_logprobs_requires_logprobs`, `tool_choice_function_not_found` for a `tool_choice` naming a missing tool, `json_schema_schema_not_object` for a non-object `json_schema`, ...) or a [provider-profile](#provider-profiles) rule failed |
| 400 | `json_parse_error` | The `Content-Type: application/json` header is missing, the body is not the valid gzip stream its `Content-Encoding: gzip` header names (see [Compressed Request Bodies](#compressed-request-bodies)), or the body failed to parse for a reason outside the set above |
| 400 | `invalid_query_parameter` | `GET /v1/models`: `include_external` given more than once, or with a value other than `true` or `false` (see [External Inventory](#external-inventory)) |
| 400 | `request_body_aborted` | HTTP router: a [streamed request body's](../../concepts/performance/request-streaming.md#stalled-and-aborted-uploads) upload failed (disconnect or reset) before it was fully forwarded to the worker |
| 400 | `context_length_exceeded` | gRPC: the longest prompt is longer than the context window the selected worker advertises (the tighter leg governs in PD, and each prompt of a batched completion counts on its own), or `max_completion_tokens` (or `max_tokens`) is larger than that window — in PD, the decode worker's. Worker selection skips workers whose advertised window the request does not fit, so the refusal can also say the request fits no worker of the model. Workers that advertise no window are not checked |
| 400 | `invalid_prompt_token` | gRPC: a completion's token-ID prompt holds an ID that is not a token of the model. The message names the position and value (`prompt[2] = ...`, or `prompt[1][1] = ...` in a batch); an invalid ID that only the decode catches is reported as a failed decode instead. Refused before any worker is called |
| 400 | `unsupported_content_part` | gRPC: a content part SMG cannot render |
| 400 | `audio_output_not_supported`, `unsupported_output_modality` | gRPC: `return_audio: true` or a non-`text` entry in `modalities`; gRPC workers produce text only |
| 400 | `multimodal_not_supported` | gRPC: the selected engine does not accept one of the request's input modalities |
| Engine-mapped | `start_generation_failed`, `prefill_worker_failed_to_start`, `decode_worker_failed_to_start` | gRPC: the engine did not start generation. The status follows the engine's gRPC status, for example invalid argument → `400` (not retried and not counted against the circuit breaker), resource exhausted → `429`, unavailable → `503`, deadline exceeded → `504`, internal → `500` |
| 401 | `invalid_api_key` | Missing or unknown API key. The response carries a `WWW-Authenticate: Bearer` challenge, and no `X-SMG-Error-Code` header |
| 403 | `external_inventory_requires_gateway_key` | `GET /v1/models?include_external=true` without a gateway key (see [External Inventory](#external-inventory)) |
| 404 | `model_not_found` | No worker serves the model |
| 408 | `request_body_stalled` | No request body bytes arrived from the client for `--stream-body-stall-timeout-secs`. Every body read is guarded, whether the body is buffered, streamed to the worker, or an upload (see [Stalled and Aborted Uploads](../../concepts/performance/request-streaming.md#stalled-and-aborted-uploads)) |
| 408 | `request_body_timeout` | The request body was still incomplete `--request-timeout-secs` after the request passed admission; `/v1/audio/transcriptions` uploads are exempt, read under the stall clock alone |
| 413 | `request_body_too_large` | The request body exceeds `--max-payload-size`, however it arrives: a declared `Content-Length` over the limit (refused before routing), a buffered or chunked body that crosses it while being read, a gzip-compressed body whose decoded bytes cross it as they are decoded, or a streamed body that grows past it mid-upload |
| 415 | `json_parse_error` | The JSON body is under a `Content-Encoding` the gateway does not decode — any coding but `gzip` alone. Refused before the body is read, with `Accept-Encoding: identity` on the response and the refused coding named in the message (see [Compressed Request Bodies](#compressed-request-bodies)) |
| 429 | `admission_queue_full`, `scheduler_queue_full`, `tenant_rate_limit_exceeded` | Admission control or rate limiting; see [Rate Limiting](#rate-limiting) |
| 500 | `internal_error` and stage-specific codes | A failure inside SMG; the code names the failing step |
| 502 | `upstream_response_too_large` | A worker's non-streaming response exceeded `--max-payload-size` |
| 503 | `no_available_workers` | Workers serve the model, but every one is unhealthy or has an open circuit breaker, or the routing policy selects none of them (HTTP and gRPC paths) |
| 503 | `no_models_available` | `GET /v1/models`: no self-hosted worker serves any model; under `include_external=true`, no worker registered at all (see [List Models](#list-models)) |
| 503 | `worker_overload_protection_shed`, `admission_queue_timeout`, `selection_queue_timeout`, `scheduler_queue_timeout`, `scheduler_preempted` | Overload and admission sheds; see [Rate Limiting](#rate-limiting) |
| 504 | `call_upstream_timeout` | The gateway's request timeout expired: `--request-timeout-secs` (or the worker's own `timeout_secs`) on an HTTP worker, `--grpc-request-timeout-secs` on a gRPC worker. That 504 is [never retried](../../concepts/reliability/retries.md#never-retried): the timeout bounds how long the request may take, so SMG does not replay it on another worker. In regular HTTP mode the same status and code also answer a connect timeout, or a worker connection the OS gives up on — the worker's failure, which SMG does retry, so the client sees that 504 only after retries run out. When the request timeout cuts a stream that has already started, the same code arrives in the [error event that ends the stream](#streaming-response) |

On gRPC workers, an engine finish reason of `error` (outside the OpenAI set) becomes an
error response or stream error; clients never receive `"finish_reason": "error"`.

---

## Client Libraries

### Python (OpenAI SDK)

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:30000/v1",
    api_key="your-api-key"  # or "not-needed" if auth disabled
)

response = client.chat.completions.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    messages=[
        {"role": "user", "content": "Hello!"}
    ]
)

print(response.choices[0].message.content)
```

### JavaScript/TypeScript

```typescript
import OpenAI from 'openai';

const client = new OpenAI({
  baseURL: 'http://localhost:30000/v1',
  apiKey: 'your-api-key'
});

const response = await client.chat.completions.create({
  model: 'meta-llama/Llama-3.1-8B-Instruct',
  messages: [
    { role: 'user', content: 'Hello!' }
  ]
});

console.log(response.choices[0].message.content);
```

### cURL

```bash
curl http://localhost:30000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your-api-key" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

---

## Request Headers

Header names are case-insensitive. SMG reads the following request headers:

| Header | Purpose | Documented in |
|--------|---------|---------------|
| `Content-Type` | `application/json`, or `multipart/form-data` for `/v1/audio/transcriptions` | — |
| `Content-Encoding` | `gzip` (or `x-gzip`) on a JSON body sent compressed; any other coding is refused with `415` | [Compressed Request Bodies](#compressed-request-bodies) |
| `Authorization` | `Bearer <key>`; required when `--api-key` or `--tenant-api-key` is set | [Authentication](../../concepts/security/authentication.md) |
| `x-api-key`, `x-goog-api-key` | The caller's own key for Anthropic (`x-api-key`) and Gemini (`x-goog-api-key`) provider workers. `/v1/responses` and `/v1/interactions` prefer it over `Authorization`, and `/v1/messages` forwards `x-api-key` as sent; `/v1/chat/completions` uses only `Authorization` | [External Providers](../../getting-started/external-providers.md) |
| `X-Request-ID` | Request ID for log correlation. SMG checks `x-request-id`, `x-correlation-id`, `x-trace-id`, and `request-id` in that order, and generates an ID when none is present. `--request-id-headers` replaces the list | [Logging](../../getting-started/logging.md) |
| `traceparent`, `tracestate` | W3C trace context. With `--enable-trace`, SMG continues the caller's trace and propagates it to workers | [Monitoring](../../getting-started/monitoring.md) |
| `X-SMG-Routing-Key` | Routing key for sticky sessions and the key-based policies (`manual`, `consistent_hashing`, `prefix_hash`). It is the default name in `--routing-key-headers` | [Sticky Sessions and Routing Keys](../../concepts/routing/sticky-sessions.md) |
| `X-SMG-Routing-Tokens` | Routing hint carrying the prompt's leading token IDs | [Routing Hint Headers](#routing-hint-headers) |
| `X-SMG-Target-Worker` | 0-based index of the worker to use among the model's available workers. Honored only by `consistent_hashing`; an index with no available worker fails with `503` | [Load Balancing](../../concepts/routing/load-balancing.md) |
| `X-SMG-Priority` | Priority class: `system`, `interactive`, `default`, or `bulk`. Read only when the priority scheduler is enabled | [Priority Scheduler](../priority-scheduler.md) |
| `X-SMG-Tenant-ID` | Tenant identity asserted by a trusted upstream, resolved as tenant key `header:<value>`. Read only with `--trust-tenant-header`, and only when API-key auth has not already identified the caller. `--tenant-header-name` renames it | [Tenant Rate Limiting](../tenant-rate-limiting.md) |
| `X-SMG-MCP` | `enabled` makes SMG run the MCP tool loop itself for `/v1/messages` requests with MCP toolsets sent to an Anthropic provider, instead of forwarding them as-is | [Messages API](messages.md) |
| Names set with `--storage-context-headers` | Copied into the storage hook request context | [Configuration Reference](../configuration.md) |

When SMG proxies a request to an HTTP worker, it forwards only these client headers: `Authorization`, `anthropic-version`, `anthropic-beta`, `X-Request-ID`, `X-Correlation-ID`, headers starting with `X-Request-ID-`, `traceparent`, `tracestate`, `X-SMG-Routing-Key`, and `x-override-priority` (SGLang's request priority, read by an engine started with `SGLANG_ENABLE_REQUEST_HEADER_OVERRIDES=true` and not by SMG).

### Compressed Request Bodies

A JSON request body can be sent gzip-compressed under `Content-Encoding: gzip`; `x-gzip`
names the same coding, and `identity` is no coding at all — alone it is a plain body, and
beside `gzip` it changes nothing. The body is decoded as it is read and then parsed and
validated like a plain body:

- The decoded bytes count against `--max-payload-size`: a compressed upload that decodes
  past the limit gets the same `413` `request_body_too_large` as a plain body over it
  (the compressed bytes on the wire are held to the limit too).
- A body of zero bytes is read as an empty body and gets the answer an empty plain body
  gets (`400` `invalid_json`), not a gzip error.
- A non-empty body that is not a valid gzip stream — plain text sent under the header, a
  stream cut short, a corrupted checksum, stray bytes after the stream's end — is a `400`
  `json_parse_error` whose message names the decoder's reason:
  `` Content-Encoding `gzip`: the body is not a valid gzip stream (...) ``. Two guards
  refuse pathological streams the same way: a body of more than 64 gzip members, and one
  that at any point of the read has decoded to more than 200 times the bytes received so
  far plus 1 MiB. Ordinary JSON compresses far inside that ratio.

A body under any other `Content-Encoding` — `br` or `deflate`, `gzip` beside another
coding, or `gzip` named more than once, in whichever field of a repeated header or
position of a comma-separated list the coding stands — is refused with `415` before the
body is read. The refusal uses the [error envelope](#error-format) with `error.code`
`json_parse_error` and carries `Accept-Encoding: identity` as a response header. Its
message names the first coding that is neither `identity` nor `gzip`, echoing at most
64 characters of it (a longer value is cut and marked with `...`); when `gzip` alone is
named more than once, the message says instead that a body under more than one
`Content-Encoding` is not decoded.

The [management routes](admin.md) that read a JSON body decode and refuse the same way,
with the same statuses and messages, in the control plane's own
[`{"error", "code"}` envelope](admin.md#worker-errors).

Decoding happens where the body is parsed: on the routes whose bodies the HTTP router
can [stream to the worker](../../concepts/performance/request-streaming.md#how-the-router-decides),
a body under `gzip` alone always takes the buffered path, where it is decoded and
validated, while a body under any other coding follows the normal decision — one that
buffers is the `415`, and one that streams reaches the worker as it came, undecoded.

### Routing Hint Headers

A client, or a proxy in front of SMG that has already tokenized the prompt, can pass the routing signal in a header so SMG does not need the request body to choose a worker. Hints affect only worker placement. A malformed or over-limit hint is ignored and the request routes as if the header were absent; it never causes an error.

| Header | Value | Limits | Effect |
|--------|-------|--------|--------|
| `X-SMG-Routing-Tokens` | The prompt's leading token IDs as comma-separated decimal integers from `0` to `4294967295`, with no spaces, signs, or empty items | At most 512 IDs and 4096 bytes | Replaces the token IDs and text SMG would take from the body when choosing a worker. `cache_aware` matches the hinted prefix against its token tree (its placement index with `--cache-index hash`) and records it there; `prefix_hash` hashes it. Read on the HTTP paths — regular and PD mode — but not for gRPC workers, and never forwarded to workers |
| `X-SMG-Routing-Key` | An opaque key | Non-empty UTF-8, at most 128 bytes | Without `--routing-key-override`, `consistent_hashing` and `prefix_hash` hash the key instead of their other inputs, and `manual` pins it. With the override, every policy except `consistent_hashing` pins the key |

```bash
# X-SMG-Routing-Tokens carries the prompt's first token IDs
curl http://localhost:30000/v1/completions \
  -H "Content-Type: application/json" \
  -H "X-SMG-Routing-Tokens: 128000,791,4062,14198,39935" \
  -d @request.json
```

With a valid `X-SMG-Routing-Tokens` hint, the text-routing policies (`cache_aware`, `bucket`, `prefix_hash`) no longer need the body to place the request, so a large body can stream to the worker instead of being buffered; see [Request Streaming](../../concepts/performance/request-streaming.md). When `--routing-key-override` is enabled, SMG always buffers the body to read its `rid`, and hints do not change that.

### Response Headers

| Header | When SMG sets it | Documented in |
|--------|------------------|---------------|
| `x-request-id` | On API responses: the request ID SMG used, whether received or generated | [Logging](../../getting-started/logging.md) |
| `request-id` | On responses in the Messages API's shape — those from `/v1/messages` routes, and from any endpoint called with an `anthropic-version` header — the same ID as `x-request-id`, in the header the Anthropic SDKs read the request ID from. A `request-id` the response already carries, such as a relayed upstream's ID or a thread turn's echoed `rid`, is kept | [Messages API](messages.md#response-headers) |
| `x-smg-routed-worker-id` | Only when the gateway runs with `--debug-headers` (off by default; without it the header is removed from every response). On inference responses from HTTP, gRPC, and ZMQ workers: the registered URL of the worker that served the request, with an `@<rank>` suffix for data-parallel workers. For a prefill/decode pair it names the decode worker. From gRPC and ZMQ workers, only successful responses carry it, and Responses API responses do not | [Sticky Sessions and Routing Keys](../../concepts/routing/sticky-sessions.md#routed-worker-header) |
| `X-SMG-Error-Code` | On errors the gateway generates in its standard error envelope, with the same value as `error.code`; the API-key `401` does not carry it. SMG drops this header from worker responses, so it always marks a gateway decision | — |
| `X-SMG-Preempted` | `true` on the `503` returned to a request preempted by the priority scheduler (`scheduler_preempted`) or by a higher-priority band of the policy document in force (`policy_preempted`) | [Priority Scheduler](../priority-scheduler.md) |
| `Retry-After` | On `429` and `503` responses that ask the client to back off: concurrency limits, worker overload, the priority scheduler, tenant rate limits, [policy-document refusals](#rate-limiting) that name a wait, and the `503` answered when no worker is available (`Retry-After: 1`) | [Rate Limiting](../../concepts/reliability/rate-limiting.md) |

---

## Rate Limiting

SMG does not send `X-RateLimit-*` headers. A request shed by admission control, rate
limiting, or overload protection gets `429` or `503` with the standard
[error envelope](#error-format), the `X-SMG-Error-Code` header, and usually a
`Retry-After` header in seconds:

| `code` | Status | `Retry-After` | Cause |
|--------|--------|---------------|-------|
| `admission_queue_full` | 429 | `2` | `--max-concurrent-requests` is reached and the admission queue is full or disabled |
| `admission_queue_timeout` | 503 | `2` | The request waited in the admission queue longer than `--queue-timeout-secs` |
| `selection_queue_timeout` | 503 | `2` | gRPC workers: the request was still ahead of worker selection — a prefill admission wait included — `--queue-timeout-secs` after the gateway accepted it; never retried by the gateway |
| `scheduler_queue_full` | 429 | `2` | Priority scheduler: the request's class queue is full |
| `scheduler_queue_timeout` | 503 | `2` | Priority scheduler: the request waited longer than its class's queue timeout |
| `scheduler_preempted` | 503 | `1` | Priority scheduler: preempted by higher-priority traffic before its first token; also sets `X-SMG-Preempted: true` |
| `tenant_rate_limit_exceeded` | 429 | Seconds until the tenant's budget can admit the request; omitted when it never can | Tenant rate limiting |
| `worker_overload_protection_shed` | 503 | `--load-monitor-interval` (default `10`) | Every eligible worker is over its overload threshold (or the selected one crossed it just before dispatch), or a PD decode worker could not admit the request within `--pd-admission-wait-secs` |

A policy document in force — a supplied `--policy-spec`, or one a Grand Central
controller pushes — refuses with its own codes. `policy_rate_limit_exceeded` (one of the
document's rate limits refused the request), `policy_hold_full` (the hold the request
would wait in is full), and `policy_hold_timeout` (the request waited its longest for a
turn and got none) answer `429` unless the document's refusal block sets another status
and headers, with `Retry-After` when the document names a wait. `policy_preempted`
answers `503` with `X-SMG-Preempted: true`: a higher-priority request took this one's
place before its first byte.

Wait at least `Retry-After` seconds before retrying. For configuration, see
[Rate Limiting](../../concepts/reliability/rate-limiting.md),
[Tenant Rate Limiting](../tenant-rate-limiting.md),
[Priority Scheduling](../../concepts/reliability/priority-scheduling.md), and
[Overload Protection](../../concepts/reliability/overload-protection.md).

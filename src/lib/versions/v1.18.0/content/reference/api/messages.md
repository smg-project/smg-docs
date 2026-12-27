---
title: Anthropic Messages API
---

# Anthropic Messages API

SMG serves the Anthropic Messages API at `/v1/messages` and counts input tokens at `/v1/messages/count_tokens`. What happens to a request depends on the backend: with gRPC workers SMG implements the API itself, with HTTP workers it forwards the request to an engine that implements the Messages API, and with the Anthropic backend it forwards the request to the Anthropic API.

---

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/v1/messages` | Create a message. Set `"stream": true` to receive Server-Sent Events. |
| `POST` | `/v1/messages/count_tokens` | Count the input tokens of a Messages request without generating. |

Both endpoints go through the same authentication and admission control as the other inference endpoints.

---

## Supported Backends

| Backend | Configure with | `/v1/messages` | `/v1/messages/count_tokens` |
|---------|----------------|----------------|-----------------------------|
| [gRPC workers](../../getting-started/grpc-workers.md) | `grpc://` worker URLs | SMG renders, tokenizes, and parses ([details](#grpc-and-zmq-workers)) | Counted by SMG itself ([details](#backend-support)) |
| [ZMQ workers](../../getting-started/zmq-workers.md) | `ipc://` or `tcp://` worker URLs | Same as gRPC workers | Same as gRPC workers |
| HTTP workers | `http://` or `https://` worker URLs | Forwarded to the worker | Forwarded to one worker |
| [HTTP PD](../../getting-started/pd-disaggregation.md) | `--pd-disaggregation` with HTTP workers | Prefill/decode dual dispatch | Forwarded to one prefill worker |
| Anthropic API | `--backend anthropic` | Forwarded to the Anthropic API, with an optional SMG-run [MCP tool loop](#mcp-tools) | `501 Not Implemented` |

HTTP workers must implement the Messages API themselves; SMG forwards the request without translating it.

In IGW mode (`--enable-igw`), SMG picks the backend per request from the workers that serve the requested `model`. A model served by an external Anthropic worker goes to the Anthropic API backend (see [External Providers](../../getting-started/external-providers.md)). The other external providers answer `/v1/messages` with `501`.

---

## Authentication

SMG's own authentication is separate from the credentials it passes to backends:

| Hop | Headers | Behavior |
|-----|---------|----------|
| Client to SMG | `Authorization: Bearer <key>` | Checked when `--api-key` or `--tenant-api-key` is set. `x-api-key` does not authenticate to SMG. A missing or unknown bearer token gets `401 Unauthorized`. |
| SMG to HTTP workers | `Authorization` | The client's header is forwarded with the other [allowlisted headers](#forwarded-headers); `x-api-key` is not. A matched gateway key is removed at authentication, and the worker's own configured key, when it has one, is sent instead. See [Authentication](../../concepts/security/authentication.md) for worker API keys. |
| SMG to the Anthropic API | `x-api-key`, `Authorization` | The client's own key headers are forwarded as sent. When the client sends neither, SMG sends the worker's stored key as `x-api-key`, with `anthropic-version: 2023-06-01` added when the client sent no version header. |

Anthropic SDKs send their key in `x-api-key`, which the Anthropic API backend passes upstream. When gateway authentication is on, clients must also send the gateway key as `Authorization: Bearer <key>`. The gateway key never reaches Anthropic: it is removed from `Authorization` at authentication, and from `x-api-key` too when sent there, while the client's own Anthropic key in `x-api-key` passes through.

!!! note "Browser clients"
    Cross-origin browser calls need [`--cors-allowed-origins`](../configuration.md#request-handling-configuration). Without the flag, SMG sends no `access-control-allow-*` headers, so the browser refuses the cross-origin call; clients other than browsers are unaffected. A `*` value allows any origin, method, and request header, and lets the browser read every response header.

    With explicit origins, a cross-origin request may carry the `Content-Type`, `Authorization`, `If-Match`, `anthropic-version`, `anthropic-beta`, `traceparent`, and `tracestate` headers; `x-api-key` is not on that list. The response headers the browser may then read are `x-request-id`, `request-id`, `traceparent`, `tracestate`, `ETag`, `x-smg-config-revision`, `X-SMG-Error-Code`, and `Retry-After`.

---

## Create a Message

```text
POST /v1/messages
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | Yes | Model ID. Must not be empty. |
| `messages` | array | Yes | At least one message, each with a `role` (`user`, `assistant`, or `system`) and `content` (a string or an array of content blocks). |
| `max_tokens` | integer | Yes | Maximum number of tokens to generate. `0` is accepted; the response depends on the backend — see [`max_tokens` of 0](#max_tokens-of-0). |
| `system` | string or array | No | System prompt, as a string or an array of `text` blocks. |
| `stream` | boolean | No | Stream the response as Server-Sent Events. |
| `temperature` | number | No | Sampling temperature, 0 to 1. |
| `top_p` | number | No | Nucleus sampling, greater than 0 and at most 1. |
| `top_k` | integer | No | Sample only from the top K tokens, 1 to 2147483647. Unlike Chat Completions and Responses, where `top_k` is signed and `-1` disables it, this field is unsigned and has no disable value: a negative value is refused with `400`. |
| `stop_sequences` | array of strings | No | Sequences that stop generation. |
| `tools` | array | No | Tool definitions; see [Tool Use](#tool-use). |
| `tool_choice` | object | No | `{"type": "auto"}`, `{"type": "any"}`, `{"type": "tool", "name": "..."}`, or `{"type": "none"}`. Every value except `none` requires `tools`, and `tool` must name one of them. |
| `thinking` | object | No | `{"type": "enabled", "budget_tokens": N}`, `{"type": "adaptive"}`, `{"type": "disabled"}`, or `{"type": "between_tools"}` (no thinking up front; the model may think between its tool calls). `enabled` needs a `budget_tokens` of at least 1024; a smaller budget is refused with `400` (`thinking_budget_too_small`). `enabled` and `adaptive` also take `display` (`summarized`, `omitted`, or `updates`). `between_tools` takes `type` alone: a request that adds any other field, `display` or `budget_tokens` included, is refused with `400` (`thinking_between_tools_takes_no_other_field`), and the error message names each extra field. |
| `output_config` | object | No | Output configuration. `format` asks for structured output, a JSON answer held to a schema; see [Structured Output](#structured-output). `effort`, a string or a number taken as its text, is the reasoning effort the prompt is rendered with on gRPC and ZMQ workers. Other keys are kept and forwarded like unmodeled fields. |
| `output_format` | object | No | The structured output format under its earlier top-level name, with the same shape as `output_config.format`; see [Structured Output](#structured-output). When both are sent, `output_config.format` wins. |
| `metadata` | object | No | Request metadata (`user_id`). |
| `service_tier` | string | No | `auto` or `standard_only`. |
| `container` | string or object | No | Container for code execution (beta): the ID of a container to reuse (a plain string), or a configuration object with an optional `id`. `null` is read as the field omitted; a value of any other type is refused with `400` naming the expected forms. |
| `mcp_servers` | array | No | MCP servers for the request (beta). Required when `tools` has an `mcp_toolset` entry; see [MCP Tools](#mcp-tools). |
| `thread` | object | No | Open or continue a message thread (beta): `{"type": "create"}` stores the request and its answer under the answer's `id`, and `{"type": "continue", "previous_message_id": "msg_..."}` sends only the messages since that answer. Needs the message-threads beta (`message-threads-2026-08-12`) in the `anthropic-beta` header; without it, a parsed body carrying `thread` is refused with `400` (`thread_beta_required`). See [Message Threads](#message-threads). |
| `rid` | string | No | Extension: request ID passed to gRPC, ZMQ, and HTTP workers for log correlation. The Anthropic API backend never receives it — SMG removes the field before forwarding, as the API refuses a field it does not know. On a [message thread](#message-threads) turn, SMG replaces it with an ID it mints; see [Request IDs on Thread Turns](#request-ids-on-thread-turns). |

SMG validates the body before routing and answers `400` when a required field is missing or a rule above is broken. The one exception is a body that the HTTP router streams through unparsed; see [HTTP and PD Workers](#http-and-pd-workers). Fields SMG does not model, such as `context_management`, are kept and forwarded to HTTP workers and the Anthropic API.

Content blocks in `messages` may be `text`, `image`, `document`, `tool_use`, `tool_result`, `thinking`, `redacted_thinking`, `server_tool_use`, `search_result`, `web_search_tool_result`, `tool_search_tool_result`, `tool_reference`, `mcp_tool_use`, `mcp_tool_result`, `web_fetch_tool_result`, `code_execution_tool_result`, `bash_code_execution_tool_result`, `text_editor_code_execution_tool_result`, or `container_upload`. `mcp_tool_use` and `mcp_tool_result` replay the tool exchange of an earlier [MCP](#mcp-tools) answer; see [Replaying MCP Blocks](#replaying-mcp-blocks) for what each backend does with them. A `system`-role message inside `messages` is accepted, because some clients send one mid-conversation.

`web_fetch_tool_result`, `code_execution_tool_result`, `bash_code_execution_tool_result`, and `text_editor_code_execution_tool_result` replay the results of server tools the Anthropic API ran — web fetch, code execution, bash, and the text editor — for example when an earlier answer is appended as an assistant message. Each carries the `tool_use_id` of its call and a `content` kept exactly as the answer wrote it, plus an optional `cache_control` and, when the answer reported one, the call's `caller`. A `container_upload` block hands a file to the code execution container, named by its `file_id`, with an optional `cache_control`.

All five block types pass validation on `/v1/messages` and `/v1/messages/count_tokens` alike, and HTTP workers and the Anthropic API receive them exactly as sent, like the rest of the request. gRPC and ZMQ workers run no server tools, so a request that carries any of the five is refused there with `400` naming the block and its position; see [gRPC and ZMQ Workers](#grpc-and-zmq-workers).

A block whose `type` is not on this list, or any block SMG cannot read, is refused with `400`; so is a `content` that is neither a string nor an array of blocks. The error message names the failure by its position and its own reason:

- an unknown `type`: ``messages[1].content[0].type: unknown variant `made_up_block`, ...``, with the accepted types listed
- a missing required field: `` messages[0].content[0]: missing field `tool_use_id` ``
- a `content` of the wrong JSON type: ``messages[0].content: invalid type: null, expected a string or an array of content blocks``

Blocks in a `system` prompt and in a `tool_result`'s `content` are refused the same way. The message is where the refusal names the position and the field at fault; see [Errors](#errors) for the envelope it arrives in.

An `image` block's `source` is one of three types: `base64` (base64 data with its `media_type`), `url` (a URL or `data:` URL), or `file`, which names a file uploaded through Anthropic's Files API by its `file_id`. A `document` block's `source` is one of five: `base64`, `text`, `url`, `content` (a string or an array of content blocks), or `file`. A source of any other `type` is refused with `400` like any other unreadable block, with the accepted types listed.

Every source on these lists passes validation, whatever the backend. HTTP workers and the Anthropic API receive a `file` source exactly as sent, like the rest of the request; resolving the `file_id` is theirs — the Anthropic API reads the file from its Files API. For gRPC and ZMQ workers, SMG renders the prompt on the gateway: a `file`-source image is refused with `400` naming the block, and a document outside a `tool_result` renders only from a `text` or `content` source — a `base64`, `url`, or `file` document source is refused the same way; see [gRPC and ZMQ Workers](#grpc-and-zmq-workers).

A `search_result` block — a search result the request injects — carries a `source`, a `title`, a `content` array, and optionally `cache_control` and a `citations` configuration such as `{"enabled": true}`. Its `content` holds only `text` blocks, each with its `type`, its `text`, and optionally `cache_control` and a `citations` list.

An item of a search result's `content` sent without its `type` is read as a `text` block, and SMG writes `"type": "text"` on every item when it serializes the request for an HTTP worker or the Anthropic API. An item whose `type` is anything other than `text` is refused with `400`, named by its position like any other unreadable block. The same shape and rules apply to a `search_result` block inside a `tool_result`'s `content`.

### Example Request

=== "Self-hosted model"

    ```bash
    curl http://localhost:30000/v1/messages \
      -H "Content-Type: application/json" \
      -H "anthropic-version: 2023-06-01" \
      -d '{
        "model": "meta-llama/Llama-3.1-8B-Instruct",
        "max_tokens": 1024,
        "system": "You are a concise assistant.",
        "messages": [
          {"role": "user", "content": "What is the meaning of life?"}
        ]
      }'
    ```

=== "Anthropic API backend"

    ```bash
    curl http://localhost:30000/v1/messages \
      -H "Content-Type: application/json" \
      -H "x-api-key: $ANTHROPIC_API_KEY" \
      -H "anthropic-version: 2023-06-01" \
      -d '{
        "model": "claude-sonnet-4-20250514",
        "max_tokens": 1024,
        "messages": [
          {"role": "user", "content": "What is the meaning of life?"}
        ]
      }'
    ```

### Response

```json
{
  "id": "msg_abc123",
  "type": "message",
  "role": "assistant",
  "content": [
    {"type": "text", "text": "There is no single answer..."}
  ],
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "stop_reason": "end_turn",
  "stop_sequence": null,
  "usage": {
    "input_tokens": 27,
    "output_tokens": 112,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0
  }
}
```

With gRPC workers SMG builds this response ([details](#grpc-and-zmq-workers)). With HTTP workers and the Anthropic API it comes from the backend.

### `max_tokens` of 0

A `max_tokens` of `0` passes validation. On gRPC and ZMQ workers, SMG answers the request itself without generating: an empty message with `stop_reason` of `max_tokens`, whose `usage` reports the prompt's token count, counted exactly as [`/v1/messages/count_tokens`](#count-tokens) counts it. No worker takes part, and no tenant rate-limit budget is reserved, though the request still counts in the gateway's request metrics.

```json
{
  "id": "msg_abc123",
  "type": "message",
  "role": "assistant",
  "content": [],
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "stop_reason": "max_tokens",
  "stop_sequence": null,
  "usage": {
    "input_tokens": 27,
    "output_tokens": 0,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0
  }
}
```

With `"stream": true`, the answer is a three-event stream: `message_start` with the empty message — its `usage` already carries the prompt's token count — then `message_delta` with the stop reason and the usage counts, and `message_stop`.

A request whose prompt cannot be counted is refused as `/v1/messages/count_tokens` refuses it — an unknown model gets `404`, a request that does not render gets `400`, and the other refusals under [Backend Support](#backend-support) apply unchanged. When the model's workers advertise a context window, a prompt with more tokens than the smallest advertised window is refused with `400` `context_length_exceeded`, as a generating request would be.

On HTTP and PD workers, SMG refuses `max_tokens: 0` with `400` (code `max_tokens_zero_not_relayed`) before any worker sees the request: the relay forwards a Messages request as sent and renders no prompt, so it cannot build the empty message. As with the other request rules, a body the HTTP router streams through unparsed reaches the worker unvalidated.

The Anthropic API backend forwards the request like any other and relays the upstream response.

In IGW mode, a `max_tokens: 0` request for a model served over both gRPC and HTTP always goes to a gRPC router, so it gets the empty message; a model only HTTP workers serve gets the relay's `400`.

### Tool Use

Define each tool with a JSON Schema `input_schema`:

```json
{
  "tools": [
    {
      "name": "get_weather",
      "description": "Get the current weather for a city",
      "input_schema": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"]
      }
    }
  ],
  "tool_choice": {"type": "auto"}
}
```

A tool call comes back as a `tool_use` block, with `stop_reason` set to `tool_use`:

```json
{
  "content": [
    {
      "type": "tool_use",
      "id": "toolu_0b7e5f1c9a2d4e6f8a1b3c5d",
      "name": "get_weather",
      "input": {"city": "Paris"}
    }
  ],
  "stop_reason": "tool_use"
}
```

Return the result in the next `user` message as a `tool_result` block whose `tool_use_id` is the `id` of the call.

When the conversation is sent back, every `tool_use` block's `input` must be a JSON object — the arguments the tool was called with. An object of any shape passes, `{}` included; a block whose `input` is any other JSON value (a string, an array, a number, a boolean, or `null`) is refused with `400` (`tool_use_input_not_an_object`) before routing, and the error message names the block and what it carries:

```text
messages.1.content.0.tool_use.input: Input should be a valid dictionary (the tool_use block toolu_0b7e5f1c9a2d4e6f8a1b3c5d for get_weather carries a string)
```

An answer SMG builds never carries such a block: on gRPC and ZMQ workers, a returned `tool_use` block's `input` is always an object, even when the model's arguments were not one — see [gRPC and ZMQ Workers](#grpc-and-zmq-workers).

### Structured Output

Ask for a JSON answer with `output_config.format`, which names a JSON schema the model's text answer must fit:

```json
{
  "output_config": {
    "format": {
      "type": "json_schema",
      "schema": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"]
      }
    }
  }
}
```

`json_schema` is the only `type`: a format with another `type` or without `schema` is refused with `400`, as is a `schema` that is not a JSON object (`output_format_schema_not_an_object`). The same format is also accepted under its earlier top-level name, `output_format`; when both fields are sent, `output_config.format` wins.

On gRPC and ZMQ workers, SMG enforces the schema with [constrained decoding](../../concepts/architecture/grpc-pipeline.md#constrained-decoding-xgrammar): the engine is held to the schema as it generates, so the returned `text` block is JSON that fits it. The engine needs a grammar backend (TokenSpeed and TensorRT-LLM must have one switched on — see [Enforcement](../../concepts/architecture/grpc-pipeline.md#enforcement)). Three exceptions:

- A `tool_choice` that forces a tool call — `any` when at least one custom tool is declared, or `tool` naming one of the custom tools — takes precedence: the turn ends in a tool call, not a text answer, so the format constrains nothing.
- On a model the `hf` [Symphony table](../../concepts/architecture/grpc-pipeline.md#constraints-under-symphony) reads, a format the table has no tag for is refused with `400` (`invalid_parser_configuration`), unless the worker takes the whole-turn grammar described there.
- MLX workers do not support constrained decoding and refuse a request that asks for a format with `400` (`invalid_request_parameters`).

HTTP workers and the Anthropic API receive `output_config` and `output_format` as sent; enforcing the format is left to them.

---

## Streaming

Set `"stream": true` to receive the response as Server-Sent Events. Each event has an `event:` line naming its type and a `data:` line with the JSON payload. The stream ends with `message_stop`; there is no `data: [DONE]` line.

| Event | Payload |
|-------|---------|
| `message_start` | The message, with empty `content` |
| `content_block_start` | A new content block at `index`: `thinking`, `text`, or `tool_use` |
| `content_block_delta` | A `text_delta`, `thinking_delta`, or `input_json_delta` (a fragment of the tool input JSON) for the block at `index` |
| `content_block_stop` | The block at `index` is complete |
| `message_delta` | `stop_reason`, `stop_sequence`, and the final `usage` |
| `message_stop` | End of the message |
| `ping` | Keep-alive. SMG sends one, on every backend, after [`--sse-keepalive-secs`](../configuration.md#streaming-keepalives) of stream silence (default 15, `0` disables); pings an HTTP worker or the Anthropic API sends are relayed too |
| `error` | A failure after the stream started; see [Errors](#errors) |

HTTP workers and the Anthropic API produce their own events, which SMG relays; the Anthropic API can send block and delta types beyond this table. A gRPC worker's stream for a short text answer looks like this:

```text
event: message_start
data: {"type":"message_start","message":{"id":"msg_abc123","type":"message","role":"assistant","content":[],"model":"meta-llama/Llama-3.1-8B-Instruct","stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":0,"output_tokens":0,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}

event: content_block_start
data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"There is no single answer"}}

event: content_block_stop
data: {"type":"content_block_stop","index":0}

event: message_delta
data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":112,"input_tokens":27,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}

event: message_stop
data: {"type":"message_stop"}
```

---

## Message Threads

Message threads (beta) let a client send only each turn's new messages: SMG keeps the conversation's earlier turns in its own memory and rebuilds the whole conversation on every continue. SMG resolves the thread before it selects a backend, so threads behave the same on every backend, and a backend — the Anthropic API included — always receives a plain request carrying the whole conversation, without the `thread` field.

Every thread turn, create and continue alike, must name the message-threads beta in its `anthropic-beta` header, alone or in a comma-separated list with other betas:

```text
anthropic-beta: message-threads-2026-08-12
```

The header tells SMG to read the body before routing: the HTTP router buffers a request that names the beta, at any body size and under any retry setting, so SMG can rebuild the turn from the body and store its answer. A request whose parsed body carries a `thread` field without the header is refused with `400` (`thread_beta_required`) before any backend runs; see [Thread Errors](#thread-errors).

A request with `thread: {"type": "create"}` opens a thread. It is a complete request — the whole conversation so far, with its `system`, `tools`, and every other field — and SMG stores it with its answer under the answer's `id`:

```bash
curl http://localhost:30000/v1/messages \
  -H "Content-Type: application/json" \
  -H "anthropic-version: 2023-06-01" \
  -H "anthropic-beta: message-threads-2026-08-12" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "max_tokens": 1024,
    "system": "You are a concise assistant.",
    "messages": [
      {"role": "user", "content": "What is the meaning of life?"}
    ],
    "thread": {"type": "create"}
  }'
```

A request with `thread: {"type": "continue", "previous_message_id": "msg_..."}` names the `id` of a stored answer and carries only the messages since that answer. SMG rebuilds the conversation — the create turn's `system` and `tools`, every stored turn's messages and answer, then the new messages — checks the fixed fields against the create turn's, and routes the result as a plain request:

```bash
curl http://localhost:30000/v1/messages \
  -H "Content-Type: application/json" \
  -H "anthropic-version: 2023-06-01" \
  -H "anthropic-beta: message-threads-2026-08-12" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "max_tokens": 1024,
    "messages": [
      {"role": "user", "content": "And in one sentence?"}
    ],
    "thread": {"type": "continue", "previous_message_id": "msg_abc123"}
  }'
```

Always take `previous_message_id` from the `id` of the answer just received: when a backend's answer arrives under an `id` that already names a stored turn, SMG reissues the answer under a fresh id, in the store and in what the client reads — the body of a non-streaming answer, the `message_start` event of a streamed one. An id may be continued more than once — each continue forks the thread from that answer — and a second continue of the same id is never refused: SMG does not answer the Anthropic API's `thread_already_continued` error.

### What a Continue Request Sends

| Fields | Rule |
|--------|------|
| `system`, `tools` | Must be omitted: the thread keeps the create request's. A continue carrying either is refused with `400` (`thread_continue_carries_create_fields`). |
| `model`, `tool_choice`, `thinking`, `mcp_servers`, `container`, `output_config`, `output_format`, and every field SMG does not model (such as `context_management`) | Fixed: each must repeat exactly what the create request sent. Changing a value, adding a field the create request did not send, or dropping one it did is refused with `400` (`thread_fingerprint_mismatch`), and the error message names the changed fields. |
| `messages` | The messages since the answer being continued — at least one. In a tool loop, a `tool_result` block that opens the continue request answers the stored answer's `tool_use` call; tool pairing is checked on the rebuilt conversation. |
| `max_tokens`, `temperature`, `top_p`, `top_k`, `stop_sequences`, `metadata`, `stream`, `service_tier`, `rid` | Free: may change on every turn. |

### Storage and Lifetime

Turns live in the gateway process's own memory; threads do not use the [history backend](../../concepts/data/chat-history.md) (`--history-backend`) that stores Responses. A restart loses every thread, and in a deployment with several gateway instances, a continue finds its thread only on the instance that served the earlier turns.

The store keeps at most `--history-memory-max-responses` turns (default 10,000) across all threads and tenants, each for `--history-memory-retention-secs` (default 86400, one day) after it was written. These are the [memory history backend's bounds](../../concepts/data/chat-history.md#memory-backend), and they govern the thread store under every `--history-backend`. Both bounds are checked on every write, the oldest turns evicted first; a retention of `0` keeps a turn until the count bound drops it. A thread whose create turn is gone can no longer be continued.

The Anthropic API deletes a thread no more than an hour after its last use, the reference for choosing a deployment's bounds: a retention of `3600` keeps threads within that hour.

A turn is stored when its answer is a `200` message, streamed or not. A non-streaming answer is read back whole and stored under its `id`. A streamed answer is stored from its own events: SMG reads them on their way to the client, folds the content blocks and the final `message_delta` into the complete message, and writes the turn when `message_stop` arrives. The stream the client receives is unchanged, except that a reissued answer's `message_start` event is rewritten to carry the fresh `id`. The turn can be continued once its stream completes: a continue sent while the answer still streams is answered `404` (`thread_not_found`).

An error response, an `error` event in the stream, and a stream that ends, fails, or is dropped before its `message_stop` leave the turn unstored. So does an answer SMG cannot read: a non-streaming body that is not a JSON message, stream events it cannot parse, or a streamed tool call whose input deltas do not add up to a JSON document. An answer too large for SMG to keep is also unstored, whether read back whole or assembled from its stream; for a streamed answer the bound is on content blocks as well as bytes. None of this changes what the client receives, with one exception: a non-streaming answer SMG cannot read back whole — over the size bound, or its body failing mid-read — is not relayed, and the request is answered `500` (`thread_answer_unreadable`) instead. An unstored turn's answer cannot be continued: the next continue is answered `404`, and the client replays the conversation in a new create request (see [Thread Errors](#thread-errors)).

An answer with a content block of a kind SMG does not model is still stored, with the block exactly as the backend wrote it. A continue replays each stored answer as an assistant message, so it needs every stored block in a form a request can carry — one of the [content block types](#request-body) a request accepts. A continue over an answer holding a block a request has no form for is refused with the same `404`.

Turns are scoped to the tenant that created them, under the same rule as stored Responses (see [Tenant Scope](../../concepts/data/chat-history.md#tenant-scope)): another tenant's `previous_message_id` is answered exactly as an unknown one, and a turn stored by a caller with no tenant identity can be continued by every caller.

### Thread Errors

A thread turn that SMG cannot serve is refused before any backend runs:

| Status | Code | Cause |
|--------|------|-------|
| `400` | `thread_beta_required` | The body has a `thread` field but the request does not name the message-threads beta in its `anthropic-beta` header; create and continue turns alike. See [the header requirement](#message-threads). |
| `404` | `thread_not_found` | Nothing can be continued from `previous_message_id`: an unknown id, an evicted or expired turn, another tenant's thread, a turn that was never stored (an error response, a stream cut before its `message_stop`) or not stored yet (an answer still streaming), a stored answer with a content block a request has no form for, or new messages the rebuilt conversation does not accept, such as a `tool_result` that matches no stored `tool_use`. |
| `400` | `thread_fingerprint_mismatch` | The continue request changed a fixed field; the error message names the fields. |

All three carry their code in the `X-SMG-Error-Code` header; `thread_not_found` and `thread_fingerprint_mismatch` carry it in the body's `error.details.error_code` too:

```json
{
  "type": "error",
  "error": {
    "type": "not_found_error",
    "message": "thread: no thread can be continued from `msg_abc123`; send the whole conversation in a new create request",
    "details": {"error_code": "thread_not_found"}
  },
  "request_id": "..."
}
```

Threads are best effort, and `thread_not_found` is the normal way one ends. Retrying the continue as sent changes nothing: replay the whole conversation — every turn's messages and answers — in a new create request, as the Anthropic SDKs' thread helper does on its own.

### Request IDs on Thread Turns

On a thread turn, the `rid` in the body never becomes the message's `id`: SMG replaces it with a fresh `msg_` id before routing, so a repeated client `rid` cannot make two turns share an id. The client's `rid` still comes back as the answer's `request-id` header — the header the Anthropic SDKs read the request ID from — when it is 1 to 128 visible-ASCII characters and the response does not already carry that header. A turn without a usable `rid` is answered like any other Messages response: `x-request-id` carries the gateway's ID, and so does `request-id` unless the response already carries that header (see [Response Headers](#response-headers)).

!!! note "Streamed-through bodies"
    Like the other [request-body rules](#request-body), threads need a parsed body, and the beta header guarantees one: the HTTP router buffers every `/v1/messages` request that names the message-threads beta, with or without a `thread` field, so a request carrying the header is never [streamed through unparsed](../../concepts/performance/request-streaming.md). Without the header there is no thread turn: a parsed body with a `thread` field is refused with `400` (`thread_beta_required`), and a body the HTTP router streams through unparsed is forwarded to the worker with its `thread` field intact, with nothing stored or rebuilt.

---

## Count Tokens

```text
POST /v1/messages/count_tokens
```

Returns the number of input tokens a Messages request would use, without generating. Who counts depends on the backend: on gRPC and ZMQ workers, SMG counts the tokens itself from the model's tokenizer; on HTTP workers, it forwards the request to a worker that implements the endpoint and relays the worker's response. See [Backend Support](#backend-support).

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | Yes | Model ID; selects the worker (HTTP) or the tokenizer (gRPC/ZMQ). |
| `messages` | array | Yes | Conversation, in the same format as `/v1/messages`. |
| `system` | string or array | No | System prompt. |
| `tools` | array | No | Tool definitions. |
| `tool_choice` | object | No | Tool selection. |
| `thinking` | object | No | Thinking configuration. |
| `output_config` | object | No | `effort` shapes the rendered prompt as it does on `/v1/messages`; a `format` is accepted but takes no part in the count. |

There is no `max_tokens`. Any other field, such as `context_management` or `mcp_servers`, is forwarded unchanged to HTTP workers; on gRPC and ZMQ backends such fields are accepted but take no part in the count, which uses only the fields above.

The one exception is `thread`, refused with `400` (`thread_not_counted`) whatever its value: a count reads a whole conversation, so to count a [message thread](#message-threads)'s next turn, send the full conversation — `system`, `tools`, and all messages — without the `thread` field.

### Example

```bash
curl http://localhost:30000/v1/messages/count_tokens \
  -H "Content-Type: application/json" \
  -H "anthropic-version: 2023-06-01" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "system": "You are a concise assistant.",
    "messages": [
      {"role": "user", "content": "What is the meaning of life?"}
    ]
  }'
```

```json
{
  "input_tokens": 27
}
```

### Backend Support

| Deployment | Behavior |
|------------|----------|
| HTTP workers | Routed like any other request (routing policy, retries, circuit breaker, load tracking) to one worker's `/v1/messages/count_tokens`. `404` (`model_not_found`) when no worker serves the model. |
| HTTP PD | Sent to one prefill worker. No decode worker is involved and no bootstrap fields are added. `503` (`no_prefill_servers`) when no prefill worker is available. |
| gRPC or ZMQ workers | Answered by SMG itself from the model's tokenizer; no worker takes part, so regular, PD (`--pd-disaggregation`), and EPD (`--epd-disaggregation`) deployments all serve it. See below. |
| Anthropic API backend | `501 Not Implemented` |
| IGW mode | A model with an external worker goes to that provider's backend (`501`). Otherwise any of the model's self-hosted pools answers — gRPC, ZMQ, HTTP, and PD alike, a disaggregated pool qualifying by its prefill workers alone. A model no pool serves, including an unknown model, gets `404` (`model_not_found`). |

On gRPC and ZMQ backends, SMG renders the request through the model's chat template exactly as `/v1/messages` renders it — the same tool filtering by `tool_choice` and the same media placeholders — and returns the rendered prompt's token count. Media is not fetched: an image counts as the placeholder the template writes for it, and a document counts as its text; a `file`-source image or a document source with no text is refused, as `/v1/messages` refuses it.

That path refuses a request the way `/v1/messages` would. An unknown model gets `404` (`model_not_found`), even when a removed worker's tokenizer is still registered.

A served model whose tokenizer the gateway is still loading gets `503` (`tokenizer_not_ready`) with a `Retry-After: 1` header. A served model whose tokenizer will not load on its own — no path to load it from, the load failed, or the tokenizer was removed — gets `503` (`tokenizer_load_failed`) with no `Retry-After` and a message naming the reason. Retrying changes nothing until a tokenizer registers for the model, either by a worker re-registering with a usable path or by `POST /v1/tokenizers`. Under `--disable-tokenizer-autoload`, a served model with no tokenizer and no such load failure gets `500` (`tokenizer_not_found`).

A request that does not render gets `400` (`process_messages_failed`), and a rendered prompt that fails to encode gets `500` (`tokenization_failed`).

---

## Request Headers

Headers specific to the Messages API:

| Header | Effect |
|--------|--------|
| `X-SMG-MCP` | `enabled` makes SMG run the MCP tool loop itself for a request whose `tools` include an `mcp_toolset` entry, on the Anthropic API backend. See [MCP Tools](#mcp-tools) and [MCP](../../concepts/extensibility/mcp.md). Other backends ignore it, and SMG does not forward it. |
| `anthropic-version` | Checked on `/v1/messages` and `/v1/messages/count_tokens` before routing: the value must be a real calendar date of 2023 or later, written `YYYY-MM-DD`. Anything else, including an impossible date such as `2023-02-30`, is refused with `400` (`invalid_anthropic_version`). A request without the header is served, and a valid value does not change how SMG handles the request. Forwarded to HTTP and PD workers and to the Anthropic API. |
| `anthropic-beta` | Read on `/v1/messages` for two rules. The header may repeat, and each value may list several entries, comma separated. An entry names a beta only by its full dated name, `name-YYYY-MM-DD`; any date of that shape counts, calendar-valid or not. An entry without the dated suffix names no beta, and a longer name that merely begins with a beta's name is a different beta. Naming the interleaved-thinking beta (`interleaved-thinking-2025-05-14`) lets `thinking.budget_tokens` be at or above `max_tokens`; without it, such a budget is refused with `400` (`thinking_budget_exceeds_max_tokens`). A body with a `thread` field needs the message-threads beta (`message-threads-2026-08-12`); without it, a parsed body carrying `thread` is refused with `400` (`thread_beta_required`). Naming the message-threads beta also makes the HTTP router buffer the body; see [Message Threads](#message-threads). Forwarded to HTTP and PD workers and to the Anthropic API. |
| `x-api-key` | Not used to authenticate to SMG. Forwarded only to the Anthropic API; a gateway key sent there is removed at authentication. See [Authentication](#authentication). |

The `anthropic-version` check runs on every `/v1/messages` request: when the HTTP router streams the body through unparsed (see [HTTP and PD Workers](#http-and-pd-workers)), the router makes the same check, with the same `400`, before selecting a worker. The `anthropic-beta` rules need the parsed body as well as the header, so they are skipped on that streamed-through path, like the [request-body rules](#request-body). A request that names the message-threads beta never takes that path: the router reads the header by the same full-dated-name rule and buffers the body, so a thread turn is always checked. A `/v1/messages/count_tokens` body is always buffered, so no check is skipped there.

### Forwarded Headers

For HTTP and PD workers, SMG forwards only these request headers (it sets `Content-Type` itself):

| Header | Purpose |
|--------|---------|
| `Authorization` | Credentials for the worker; see [Authentication](#authentication) |
| `anthropic-version`, `anthropic-beta` | API version and beta features for engines that serve `/v1/messages` |
| `x-request-id`, `x-correlation-id`, and any header starting with `x-request-id-` | Request correlation |
| `traceparent`, `tracestate` | W3C trace context |
| `x-smg-routing-key` | SMG routing hint |
| `x-override-priority` | SGLang's request priority, read by an engine started with `SGLANG_ENABLE_REQUEST_HEADER_OVERRIDES=true` and not by SMG |

Every other request header, including `x-api-key`, is dropped. The Anthropic API backend forwards a different set — `Authorization`, `x-api-key`, `anthropic-version`, and `anthropic-beta` — and nothing else. When the request carries neither `Authorization` nor `x-api-key` (a gateway key is removed at authentication), SMG adds the worker's stored key as `x-api-key`, with `anthropic-version: 2023-06-01` when that header is absent. gRPC and ZMQ workers receive a tokenized request, not HTTP headers.

---

## Response Headers

Every response carries the request ID SMG used, whether received or generated, in the `x-request-id` header (see [Request ID Propagation](../../getting-started/logging.md#request-id-propagation)). A response to a request in the Messages API's shape — one on `/v1/messages` or any path under it (`/v1/messages/count_tokens` included), or on any endpoint called with the `anthropic-version` header the Anthropic SDKs send on every call — carries the same ID in the `request-id` header as well: the header those SDKs read, as `_request_id` on a success and as an error's `request_id`. Successes, errors, and SSE streams alike carry both headers. With `--cors-allowed-origins` set, browser clients can read the ID under both names.

A `request-id` already on the response is kept, so the two headers can differ: an HTTP worker's relayed response can carry the worker's own ID, a stream the Anthropic API backend relays keeps the provider's (see [Provider Response Headers](../../getting-started/external-providers.md#provider-response-headers)), and a thread turn echoes the client's `rid` (see [Request IDs on Thread Turns](#request-ids-on-thread-turns)). `x-request-id` always names the ID the gateway chose.

---

## gRPC and ZMQ Workers

With gRPC workers (SGLang, vLLM, TensorRT-LLM, TokenSpeed, or MLX), and ZMQ workers that use the same pipeline, SMG implements the Messages API itself. It renders the conversation with the model's chat template, tokenizes it, sends token IDs to the engine, and builds the Anthropic response from the generated tokens. The pipeline serves regular, PD (`--pd-disaggregation`), and EPD (`--epd-disaggregation`) deployments. SMG needs the model's tokenizer (`--model-path`); see [gRPC Workers](../../getting-started/grpc-workers.md).

| Request field | Handling |
|---------------|----------|
| `system`, `messages` | Rendered with the chat template. Text, `image`, and `document` blocks in user turns, `tool_use` and `thinking` blocks in assistant turns, and `tool_result` blocks are converted: a user message's blocks render in the order the request sends them, and an assistant turn with tool calls is shaped to what the model's chat template takes, as on Chat Completions; see below. A `system`-role message inside `messages` keeps its position. An `image` or `document` block in an assistant turn or a `system`-role message is refused with `400` naming the block and its position — image and document blocks are supported in user messages only. A replayed `mcp_tool_use` or `mcp_tool_result` block is refused with `400`; see [Replaying MCP Blocks](#replaying-mcp-blocks). A replayed server-tool result (`web_fetch_tool_result`, `code_execution_tool_result`, `bash_code_execution_tool_result`, or `text_editor_code_execution_tool_result`) or a `container_upload` block is refused with `400` naming the block and its position, while `server_tool_use`, `web_search_tool_result`, and `tool_search_tool_result` blocks are dropped from the rendered prompt; see below. A `file`-source `image`, or a `document` outside a `tool_result` whose source is not `text` or `content`, is refused with `400` naming the block; see below. Images go through SMG's [multimodal pipeline](../../concepts/architecture/multimodal.md). |
| `max_tokens`, `temperature`, `top_p`, `top_k` | Sent to the engine as sampling parameters. A `max_tokens` of `0` never reaches the engine; see [`max_tokens` of 0](#max_tokens-of-0). |
| `stop_sequences` | Sent as stop strings to vLLM, TensorRT-LLM, and TokenSpeed gRPC workers. For SGLang gRPC workers and ZMQ workers, SMG matches them itself and sends only single-token stops to the engine, as stop token IDs. |
| `tools` | Custom tools (those with an `input_schema`) are passed to the chat template and the tool parser; with a `tool_choice` of `tool`, only that tool is passed to the chat template. Other tool types, such as `mcp_toolset`, bash, text editor, web search, and tool search, are dropped. |
| `tool_choice` | Mapped to Chat Completions semantics: `auto` to `auto`, `any` to `required`, `tool` to that function, `none` to `none`. SMG enforces `any` and `tool` with constrained decoding. |
| `thinking` | `enabled` and `adaptive` turn on the chat template's thinking mode and run the model's reasoning parser. `disabled` and `between_tools` turn thinking mode off. Without `thinking`, the template default applies. A `display` of `omitted` withholds the reasoning text: the thinking blocks and their `signature` stay in place, with empty text; in a stream, the thinking block opens and closes without `thinking_delta` events. With `summarized`, `updates`, or no `display`, the reasoning text is returned as the model wrote it; SMG does not summarize. `budget_tokens` is not sent to the engine. |
| `output_config.format`, `output_format` | The answer's JSON schema is sent to the engine as a constraint and enforced with [constrained decoding](../../concepts/architecture/grpc-pipeline.md#constrained-decoding-xgrammar), unless `tool_choice` forces a tool call; see [Structured Output](#structured-output). |
| `output_config.effort` | Rendered into the prompt as the chat template's `reasoning_effort`; not itself sent to the engine. |
| `metadata`, `service_tier`, `container`, `mcp_servers`, `output_config`'s other keys, extra fields such as `context_management` | Not sent to the engine. |

A user message renders in the order of its blocks: a run of `text`, `image`, and `document` blocks becomes one user turn, followed by one tool message per `tool_result` block — the chat template takes tool results as messages of their own, not as user content. A `text`, `image`, or `document` block that comes after a `tool_result` starts the next run, so it renders after that result, exactly as the request orders it. Images inside a `tool_result` (for example, a screenshot returned by a browser or shell tool) join the run's user turn in block order, so the model sees them; the result's own tool message carries its text.

An assistant turn with `tool_use` blocks is shaped to what the model's chat template takes, by the same rules Chat Completions rendering uses — the rules of the [Symphony table that reads the model](../../concepts/architecture/grpc-pipeline.md#which-table-reads-a-model). Where the table names a key for the thinking text of a turn with calls, an assistant turn that carries tool calls and a `thinking` block but no text content passes its thinking text to the template under that key. Where the table says the template writes only the first tool call of a message, a turn with several calls is passed as one message per call, in call order: the first message keeps the turn's thinking text and content, and each later one carries only its call. Each tool message directly after the turn then follows the message of the call it names; a tool message that names no call of the turn follows them all. Where no table reads the model, or the table does not state a rule, that rule's default applies: the thinking text is passed under the `reasoning_content` key, which every template receives, and the turn keeps all its calls in one message.

A `file` source names a file uploaded through Anthropic's Files API, which this pipeline cannot read. An image with a `file` source is refused wherever the image stands — in a user message's content or inside a `tool_result`. A document renders into the prompt as its text, so only a `text` or `content` source renders: a document in a user message's content with a `base64`, `url`, or `file` source is refused. The refusal is `400` (`process_messages_failed`), before any worker takes part, and the error names the block and the sources to send instead:

```text
messages.0.content.1: image source type 'file' is not supported; send the image as a base64 or url source
messages.0.content.0: document source type 'file' is not supported; send the document as a text or content source
```

A document inside a `tool_result` is not refused: a tool result contributes its text and its images to the rendered prompt, never its documents, so an unreadable document source there is never read.

A replayed server-tool result (`web_fetch_tool_result`, `code_execution_tool_result`, `bash_code_execution_tool_result`, or `text_editor_code_execution_tool_result`) or a `container_upload` block is refused wherever it stands — in a user, an assistant, or a `system`-role message. This pipeline runs no server tools, so the rendered prompt cannot carry the block. The refusal is `400` (`process_messages_failed`), before any worker takes part, and the error names the block and its position:

```text
messages.1.content.1: block type 'bash_code_execution_tool_result' is not supported on an engine route, which runs no server tools; send the turn to a provider route or drop the block
```

Send such a conversation to a backend that takes the blocks — the Anthropic API or an HTTP worker — or drop the blocks from the request.

The other server-tool blocks — `server_tool_use`, `web_search_tool_result`, and `tool_search_tool_result` — are not refused: they are dropped from the rendered prompt.

MLX workers answer `400` to a request with images, with `stop_sequences`, with a structured output format (`output_config.format` or `output_format`), or with a `tool_choice` of `any` or `tool`.

How the response is built:

- **Tool calls and reasoning** are extracted by SMG's tool and reasoning parsers, which SMG picks for the model or you set with `--tool-call-parser` and `--reasoning-parser`. A `thinking` block comes first, then text, then `tool_use` blocks. Thinking blocks carry an empty `signature`.
- **`tool_use` ids** use Anthropic's `toolu_` prefix: a parser id of the form `call_<suffix>` is returned as `toolu_<suffix>`, the same in streaming and non-streaming responses. Model-specific id formats are returned unchanged.
- **`tool_use` inputs** are always objects, so an answer can be replayed in a later request's history (see [Tool Use](#tool-use)). In a non-streaming response, a call whose arguments are any JSON value other than an object — a bare or double-encoded string, an array, a number, a boolean, `null` — comes back as a `tool_use` block whose `input` is `{}`, and a warning in the gateway log names the call. Arguments that are well-formed JSON but that no `input` value can hold — an out-of-range number, a lone surrogate in a `\u` escape, nesting too deep — fail a non-streaming response instead: a `500` (`symphony_tool_use_input_refused`) names the call and the reason. In a stream, the `tool_use` block's `content_block_start` carries `input: {}` and the arguments arrive as `input_json_delta` fragments, as the model wrote them. Arguments that do not open an object send no fragments, so the assembled block keeps the empty object, with the same warning naming the call.
- **`stop_reason`** is `tool_use` when the output has tool calls, `stop_sequence` when one of `stop_sequences` ended generation (the matched string is in `stop_sequence`), and `end_turn` otherwise. When the engine stopped generation at a token limit, the reason is `max_tokens` only when the whole `max_tokens` budget was generated and the prompt plus output did not fill the worker's advertised context window; an output cut short of `max_tokens`, or one that filled the window, gets `model_context_window_exceeded` instead.
- **`usage`** carries integer cache counters, never `null`. `cache_creation_input_tokens` is always `0`; `cache_read_input_tokens` reports the prompt tokens the engine served from its prefix cache, and `input_tokens` excludes that hit, so the prompt is the two counts together. In a stream, `message_start` carries zero counters, and the final `message_delta` carries `output_tokens` and, once the engine has reported the prompt, `input_tokens`.
- **Context window**: when the selected worker advertises its context length, SMG rejects a prompt with more tokens than the window with `400` `context_length_exceeded` before dispatch. In PD mode the smaller of the prefill and decode windows applies. Whether the prompt plus `max_tokens` must fit is left to the engine.
- **Tenant rate limiting**, when enabled, covers this endpoint; see [Tenant Rate Limiting](../tenant-rate-limiting.md).

---

## HTTP and PD Workers

With HTTP workers, SMG forwards `/v1/messages` to the selected worker. It normally buffers the request, validates it, and re-serializes it: fields SMG does not model are kept, a [`--model-alias`](../configuration.md) name is replaced by the canonical model ID, and numbers keep the values the client sent. When the HTTP router instead streams the body through (see [Request Streaming](../../concepts/performance/request-streaming.md)), it forwards the raw body and leaves the body's validation to the worker; the [`anthropic-version` check](#request-headers) still runs before a worker is selected. Either way, only the [allowlisted headers](#forwarded-headers) are forwarded. The worker's successes and SSE streams are relayed unchanged; an error response keeps the worker's status, with its body recast into the [Messages error envelope](#errors).

With `--pd-disaggregation` and HTTP workers, `/v1/messages` uses the same prefill/decode dual dispatch as chat completions: SMG selects a prefill and decode pair and dispatches the request to both. See [PD Disaggregation](../../concepts/routing/pd-disaggregation.md).

On both deployments, a parsed body with `max_tokens: 0` is refused with `400` before a worker is selected; see [`max_tokens` of 0](#max_tokens-of-0).

---

## Anthropic API Backend

Point SMG at the Anthropic API:

```bash
smg launch --backend anthropic --worker-urls https://api.anthropic.com
```

Clients then call SMG as in the [Anthropic API example](#example-request).

- SMG sends each request to `<worker URL>/v1/messages`, so the worker URL is the API origin without `/v1`. The request carries the client's `x-api-key`, `Authorization`, `anthropic-version`, and `anthropic-beta` headers; when it arrives with neither key header, SMG adds the worker's stored key as `x-api-key` (see [Authentication](#authentication)).
- Streaming responses are relayed as they arrive. A successful non-streaming response is also relayed as Anthropic wrote it, under the upstream's status and content type: SMG records the response's `usage` token counts in its [metrics](../metrics.md) and otherwise leaves the body untouched, so content blocks and fields it does not model reach the client as sent. When SMG runs the [MCP tool loop](#mcp-tools) itself, it instead parses each answer into its own Messages schema to find the tool calls and builds the final response.
- The relayed body must be a JSON object; an answer that is not one returns `502` (`parse_error`). When the request timeout expires while the body is being read, the response is `504` (`timeout`); any other failure reading the body returns `502` (`request_failed`).
- An upstream error is returned with its status, its error type, message, and details kept in the [Messages error envelope](#errors), minus the organization and project identifiers in the message (see [Provider Error Responses](../../getting-started/external-providers.md#provider-error-responses)). An error Anthropic answers as an SSE stream is buffered into the same envelope, not relayed as a stream: its raw event text, read up to 1 MiB, becomes the envelope's message without the identifier scrubbing — past that bound the message is the status's reason phrase — and its stream headers, `retry-after` and rate-limit headers included, stay on the answer (see [Provider Response Headers](../../getting-started/external-providers.md#provider-response-headers)).
- `/v1/messages/count_tokens` returns `501`.

---

## MCP Tools

SMG can run MCP tools for Messages requests on the Anthropic API backend. gRPC workers drop `mcp_toolset` tools, and HTTP workers receive them in the request body.

SMG runs the tool loop itself when the request has the `X-SMG-MCP: enabled` header and `tools` contains at least one `mcp_toolset` entry. Without the header, `mcp_servers` and the `mcp_toolset` entries are forwarded to Anthropic, together with the client's `anthropic-beta` header, and Anthropic's MCP connector runs the tools.

```bash
curl http://localhost:30000/v1/messages \
  -H "Content-Type: application/json" \
  -H "x-api-key: $ANTHROPIC_API_KEY" \
  -H "anthropic-version: 2023-06-01" \
  -H "X-SMG-MCP: enabled" \
  -d '{
    "model": "claude-sonnet-4-20250514",
    "max_tokens": 1024,
    "messages": [
      {"role": "user", "content": "Search the web for SMG and summarize the top result."}
    ],
    "mcp_servers": [
      {"type": "url", "name": "search", "url": "https://mcp.example.com/mcp"}
    ],
    "tools": [
      {"type": "mcp_toolset", "mcp_server_name": "search"}
    ]
  }'
```

| Field | Description |
|-------|-------------|
| `mcp_servers[].name` | Server name that `mcp_toolset` entries refer to. |
| `mcp_servers[].url` | `http://` or `https://` URL. SMG connects over Streamable HTTP. A URL containing `/sse` selects the legacy SSE transport, which SMG can no longer connect to. |
| `mcp_servers[].authorization_token` | Sent to the MCP server as `Authorization: Bearer <token>`. |
| `mcp_toolset.mcp_server_name` | The server whose tools the model may call. |
| `mcp_toolset.default_config.enabled` | Whether the server's tools are enabled (default `true`). |
| `mcp_toolset.configs` | Per-tool settings keyed by tool name. When present, only the tools listed here are exposed, each if its `enabled` is `true` (or unset, falling back to `default_config.enabled`). |
| `defer_loading` in `default_config` or `configs` | Copied onto the tools SMG passes to the model. |

What SMG does:

1. Connects to the servers in `mcp_servers`. If none connects, it returns `502` with code `mcp_connection_failed`.
2. Replaces `mcp_servers` and the `mcp_toolset` entries with the enabled MCP tools as regular tools, and sets `tool_choice` to `auto` if the request had none.
3. Runs each tool the model calls, sends the results back to the model, and repeats until the model stops calling tools. Two limits bound the loop. A request executes at most 10 tool calls, counted across all rounds: a call past that allowance is not run — the model gets the error `Not executed - the tool call limit of this request was reached` as that call's result, the loop carries on, and the request still completes with `200` and the model's final answer. Separately, the loop runs for at most 10 rounds. A non-streaming request calls the model once more after the 10th round: if that answer still calls tools, the request fails with `502` (`mcp_max_iterations`); otherwise it completes normally. A stream ends with an `error` event right after the 10th round, without calling the model again.
4. Returns each call as an `mcp_tool_use` block (id prefixed `mcptoolu_`) followed by its `mcp_tool_result` block, then the model's final content. A call past the 10-call allowance appears the same way; its `mcp_tool_result` has `is_error: true` and the not-executed error as its text. Every `mcp_tool_result` carries `is_error` — `false` for a call that succeeded, `true` for one that failed, never `null`:

```json
{
  "content": [
    {
      "type": "mcp_tool_use",
      "id": "mcptoolu_01AbCdEf",
      "name": "web_search",
      "server_name": "search",
      "input": {"query": "SMG"}
    },
    {
      "type": "mcp_tool_result",
      "tool_use_id": "mcptoolu_01AbCdEf",
      "content": [{"type": "text", "text": "..."}],
      "is_error": false
    },
    {"type": "text", "text": "The top result describes..."}
  ],
  "stop_reason": "end_turn"
}
```

In a stream, SMG forwards the upstream events, emits the model's tool calls as `mcp_tool_use` blocks and each result as an `mcp_tool_result` block carrying the same `is_error` boolean, and ends with a single `message_delta` and `message_stop`. Calls past the 10-call allowance stream back the same way, as not-executed error results, and the stream still ends normally with the model's final message.

Between rounds, SMG sends the model's whole answer back — not only its tool calls — as the assistant turn of the next round's request. Before any of the answer's tool calls run, each content block is converted to one of the [content block types](#request-body) a request accepts. A block of a kind SMG does not model in an answer, such as a `search_result` or a `web_fetch_tool_result`, goes into that turn too when a request has a form for it, minus any fields the form does not carry. The final response still returns the block as the upstream sent it.

Two kinds of answer stop the loop instead, before any of their tool calls run. An answer that calls tools but also holds a block a request has no form for stops the loop with a message naming the block's `type`: `The answer holds a '<type>' block, which the MCP loop cannot carry into its next round; tool calls will not be executed`. An answer whose `tool_use` blocks arrive under a `stop_reason` other than `tool_use` stops it with `Model returned N tool_use block(s) but stop_reason is ...; tool calls will not be executed`. Either way, a non-streaming request fails with `502` (`mcp_tool_loop_error`), and a stream ends with an `error` event carrying the message.

Tool calls use policy-only approval: SMG never pauses the request to ask the client. Each call is decided by the `policy` section of the MCP configuration file; without one, the default policy allows every tool. See [MCP](../../concepts/extensibility/mcp.md) for server and policy configuration.

### Replaying MCP Blocks

A later request may send an earlier answer's `mcp_tool_use` and `mcp_tool_result` blocks back in `messages`, for example by appending the whole answer as an assistant message. A [message thread](#message-threads) likewise continues over a stored answer that carries them.

When SMG runs the tool loop itself, before calling the upstream it rewrites each replayed exchange into the plain pair the model saw the first time: an `mcp_tool_use` becomes a `tool_use` block that stays in the assistant message, and its `mcp_tool_result` becomes a `tool_result` block that opens a user message right after it, both keeping the ids the answer carries. A block of another kind after the results, such as the answer's final text, starts the next assistant message. Consecutive call-and-result pairs — how a non-streaming answer records parallel calls — stay together as one assistant message of calls followed by one user message of results. A request without `mcp_tool_use` or `mcp_tool_result` blocks is left as it came, including one whose history already uses plain `tool_use` and `tool_result` blocks.

When SMG does not run the loop, nothing is rewritten. The Anthropic API and HTTP workers receive the blocks unchanged in the forwarded body. gRPC and ZMQ workers run no MCP loop and cannot carry the exchange in the rendered prompt, so a request with either block is refused with `400` (`process_messages_failed`) before any worker takes part; the error message names the first such block and its position in `messages`. Send such a conversation to a backend that takes the blocks — the Anthropic API or an HTTP worker — or drop the exchange from the history.

---

## Errors

Every 4xx and 5xx answer on `/v1/messages` and the paths under it (`/v1/messages/count_tokens` included) leaves SMG in the Messages API's error envelope, whatever produced the error — the body's validation, the gateway's own routing or pipeline, or a relayed backend error. For example, an over-long prompt on a gRPC worker:

```json
{
  "type": "error",
  "error": {
    "type": "invalid_request_error",
    "message": "This model's maximum context length is 32768 tokens. However, your request has 40210 input tokens. Please reduce the length of the input."
  },
  "request_id": "msg_..."
}
```

`error.type` follows the status: `invalid_request_error` for a `400` and any other 4xx without its own type, `authentication_error` for `401`, `permission_error` for `403`, `not_found_error` for `404`, `request_too_large` for `413`, `rate_limit_error` for `429`, `overloaded_error` for `503` and `529`, `timeout_error` for `504`, and `api_error` for any other 5xx. `request_id` repeats the response's `x-request-id` header (see [Response Headers](#response-headers)).

An upstream error body already in this shape — from an HTTP worker that serves `/v1/messages`, or the Anthropic API — keeps its own `error.type`, `message`, and `details` under the upstream's status. Any other upstream error body contributes its error message; a plain-text body is taken as the message whole, and an empty body gets the status's reason phrase.

`error.message` carries the failure's detail. A body SMG cannot read, or one that breaks a [request rule](#request-body), is refused with `400` and a message naming the failure by the failing field's path and its own reason — a missing or unknown field, a value of the wrong type or outside its range, a content block at fault by its position. The envelope's body names these refusals by their message alone, without a code field.

Every refusal and failure SMG produces itself — the body's validation, the header rules, routing, the gRPC pipeline, message threads, the MCP tool loop — also carries the failure's code in the `X-SMG-Error-Code` header: the codes this page names in parentheses, such as `tool_use_input_not_an_object`, `invalid_anthropic_version`, `context_length_exceeded`, and `mcp_connection_failed`, are that header's values; only the gateway's own `401` carries no code. A body SMG cannot read gets a generic code:

| Failure | `X-SMG-Error-Code` |
|---------|--------------------|
| The body is not valid JSON, or its objects and arrays nest more than 127 levels | `invalid_json` |
| A required field is not there | `missing_required_parameter` |
| A field the API does not know | `unknown_parameter` |
| A value of the wrong shape | `invalid_type` |
| A value outside an enumeration, an unknown block `type` included | `invalid_value` |
| A negative integer where the field cannot be negative | `integer_below_min_value` |
| The `Content-Type: application/json` header is missing, or the body fails to parse for any other reason | `json_parse_error` |

The [thread errors](#thread-errors) `thread_not_found` and `thread_fingerprint_mismatch` repeat their code in the body's `error.details.error_code`; every other code appears in the header alone.

A failed gateway authentication is `401` with `authentication_error` and a `WWW-Authenticate` header, and no `X-SMG-Error-Code`; see [Authentication](#authentication).

Two parsing bounds apply before any field is validated: the body must be JSON sent with `Content-Type: application/json`, and its objects and arrays may nest at most 127 levels, counting the request object itself — a deeper body is refused with a syntax-error message reporting that the recursion limit was exceeded.

A `/v1/messages/count_tokens` body that does not parse or fails validation is refused with the same `400` envelope as a `/v1/messages` body.

Errors that SMG detects before the stream starts are returned as ordinary HTTP error responses, not as a stream, even when `stream` is `true`. After the stream has started, the gRPC path and SMG's MCP tool loop report a failure as an Anthropic `error` event and end the stream. The MCP tool loop starts its stream before it first calls the model, so even an upstream error on that first call arrives this way:

```text
event: error
data: {"type":"error","error":{"type":"api_error","message":"..."}}
```

HTTP workers and the Anthropic API stream their own error events, which SMG relays when the stream opened as a success. An error status a backend answers with an event-stream body does not reach the caller as a stream: like every other error answer on these paths, it is buffered into the envelope above (see [Anthropic API Backend](#anthropic-api-backend)).

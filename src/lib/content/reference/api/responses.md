---
title: Responses API
---

# Responses API Reference

The Responses API provides an OpenAI-compatible interface for agentic workflows with built-in support for multi-turn conversations, tool execution, and MCP (Model Context Protocol) integration.

---

## Overview

### Purpose vs Chat Completions API

The Responses API differs from the Chat Completions API in several key ways:

| Feature | Chat Completions | Responses API |
|---------|------------------|---------------|
| Conversation State | Stateless | Server-managed state |
| Tool Execution | Client-side | Server-side with MCP support |
| Multi-turn | Manual | Automatic with `previous_response_id` |
| Persistence | None | Built-in response/conversation storage |
| Agentic Workflows | Manual orchestration | Built-in tool loop execution |

### Agentic Workflow Concepts

The Responses API enables agentic workflows where the model can:

1. **Reason** about tasks using optional reasoning parameters
2. **Plan** tool usage with automatic tool selection
3. **Execute** tools via MCP servers or function calling
4. **Iterate** through multiple tool calls in a single request
5. **Persist** conversation history for multi-session workflows

### Backend Support

How SMG serves `/v1/responses` depends on the worker behind the model:

| Worker | Behavior |
|--------|----------|
| gRPC workers | SMG runs every model, gpt-oss (Harmony) included, through its chat pipeline, executes MCP tools, and stores responses and conversations |
| gRPC EPD (encode-prefill-decode) | Not served (`501`) |
| HTTP workers, including PD | Forwarded to the worker's own `/v1/responses`; storage, chaining, and tools are the worker's |
| External OpenAI-compatible providers | Forwarded upstream; SMG executes MCP tools and stores responses |

Unless noted otherwise, the behavior on this page is that of gRPC workers. Stored
responses and conversations live in SMG's history backend (`--history-backend`, default
`memory`); see [Chat History](../../concepts/data/chat-history.md).

Stored responses, conversations, and conversation items are scoped to the tenant that
created them — another tenant's response or conversation ID is answered exactly as an
unknown one, and a conversation item is served only to a caller its own tenant allows;
see [Tenant Scope](../../concepts/data/chat-history.md#tenant-scope).

The routes on this page are HTTP. With `--enable-responses-websocket`, the gateway also
accepts authenticated WebSocket upgrades on `GET /v1/responses` for unstored streaming
sessions whose multi-turn history lives on the connection itself; see
[WebSocket Transport](#websocket-transport).

---

## Base URL

```
http://localhost:30000/v1
```

---

## Create Response

Create a new response with optional tool execution and conversation management.

```
POST /v1/responses
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | Yes | Model identifier |
| `input` | string or array | Yes | Input text or array of input items. Must not be empty; see [Input Formats](#input-formats) |
| `instructions` | string | No | System instructions for the model |
| `max_output_tokens` | integer | No | Maximum tokens to generate (at least 1, as `max_tokens` on the other APIs; the public API's own floor of 16 is not imposed) |
| `max_tool_calls` | integer | No | Maximum tool calls SMG executes for this response (at least 1); see [Tool Call Limits](#tool-call-limits) |
| `temperature` | number | No | Sampling temperature (0-2), default: 1.0 |
| `top_p` | number | No | Nucleus sampling parameter, greater than 0 and at most 1 |
| `stream` | boolean | No | Enable streaming responses |
| `stream_options` | object | No | Streaming options, such as `include_obfuscation` |
| `store` | boolean | No | Store response for later retrieval, default: true |
| `background` | boolean | No | Return a `queued` response object at once and run the request in the background; see [Background Mode](#background-mode) |
| `tools` | array | No | Available tools: `function`, `namespace`, `mcp`, `tool_search`, `programmatic_tool_calling`, and built-in tool types; see [Tool Configuration](#tool-configuration) |
| `tool_choice` | string/object | No | `auto`, `none`, `required`, a function (`{"type": "function", "name": "...", "namespace": "..."}`), `allowed_tools`, an MCP server (`{"type": "mcp", "server_label": "..."}`), or a built-in tool type. Anything except `none` or `auto` requires declared tools — the `tools` array, tools declared inline in an `additional_tools` input item, or tools discovered in a `tool_search_output` input item (see [Input Formats](#input-formats)); with `auto` and no declared tools the model answers in text, as if `tool_choice` were omitted |
| `parallel_tool_calls` | boolean | No | Allow parallel tool execution, default: true when `tools` is set or an input item declares or discovers tools |
| `previous_response_id` | string | No | Continue from a stored response. The chain of stored responses ending at it replays ahead of the request's input, bounded at the newest 100 responses (see [Using Previous Response ID](#using-previous-response-id)) |
| `conversation` | string or object | No | Conversation ID (`conv_...`) or `{"id": "conv_..."}`; mutually exclusive with `previous_response_id`. The conversation's stored items replay ahead of the request's input, bounded at the newest 100 items (see [Conversation Management](#conversation-management)) |
| `reasoning` | object | No | Reasoning configuration |
| `text` | object | No | Text format for structured outputs |
| `include` | array | No | Extra output, such as `reasoning.encrypted_content` or `message.output_text.logprobs`; see [Reasoning Configuration](#reasoning-configuration) and [Output Text Logprobs](#output-text-logprobs) |
| `top_logprobs` | integer | No | Most likely tokens per position (0-20); takes effect only when `include` asks for logprobs (see [Output Text Logprobs](#output-text-logprobs)) |
| `metadata` | object | No | Custom metadata, echoed in the response; at most 16 pairs, keys up to 64 characters, string values up to 512 characters |
| `user` | string | No | End-user identifier |

An unknown top-level parameter is rejected with `400` `unknown_parameter`, with `param`
naming it: every parameter SMG accepts is declared. Besides the fields above and the
[SGLang extensions](#sglang-extensions), the declared set covers the public API's
`service_tier`, `truncation`, `prompt`, `prompt_cache_key`, `prompt_cache_retention`,
`safety_identifier`, and `context_management`, plus SMG's own `request_id` and
`priority`. `client_metadata`, an object of tracing identifiers sent by clients such as
Codex, is also accepted but not forwarded: SMG leaves it out of the request bodies it
sends to workers and providers.

### Input Formats

**Simple text input:**

```json
{
  "input": "What is the capital of France?"
}
```

**Structured input items:**

```json
{
  "input": [
    {
      "type": "message",
      "role": "user",
      "content": [{"type": "input_text", "text": "Hello!"}]
    }
  ]
}
```

A message's `role` must be `assistant`, `system`, `developer`, or `user`; any other role
is rejected with `400` before the request reaches a worker.

**Message content parts.** A message's `content` is a string or an array of parts. On
gRPC workers, `input_text`, `output_text`, and `refusal` parts carry text, and an
`input_image` with an `image_url` (an HTTP(S) URL or a `data:` URL) becomes an image in the
prompt — whether the model behind the worker accepts images is covered in
[Multimodal](../../concepts/architecture/multimodal.md). The image keeps a `detail` of
`low`, `high`, or `auto`; the chat pipeline has no `original` tier, so an image sent with
`detail` set to `original` is carried as if `detail` were unset. Any other part is
refused with `400` `unsupported_content_part`, naming the part, before anything reaches a
worker; it is never silently dropped from the prompt. That covers `input_file` (the chat
pipeline carries no file part), an `input_image` without an `image_url` (SMG keeps no
file store to resolve a `file_id` from), and any `input_image` in a `developer` message
(a developer turn folds into the system text, which carries text only).

Replayed history is held to a different rule. A message in a stored response loaded
through `previous_response_id`, or one a response wrote into a conversation, is replayed
without the parts the serving pipeline never carried — an `input_file` always, an
`input_image` without an `image_url`, and any `input_image` in a `developer` message.
The stored turn was answered without those parts, so the continuation is served rather
than refused over a history the client cannot edit. A conversation item the client added
itself — through [Create Conversation Items](#create-conversation-items) or the `items`
of [Create Conversation](#create-conversation) — keeps every part: the next response
over the conversation refuses an unsupported part there just as it would one in its own
input.

**Replaying a function call and its result:**

```json
{
  "input": [
    {"type": "message", "role": "user", "content": "What's the weather in Paris?"},
    {
      "type": "function_call",
      "call_id": "call_abc123",
      "name": "get_weather",
      "arguments": "{\"location\": \"Paris\"}"
    },
    {
      "type": "function_call_output",
      "call_id": "call_abc123",
      "output": [{"type": "input_text", "text": "18°C and sunny"}]
    }
  ]
}
```

A `function_call_output.output` is a string or an array of content parts, and an empty
result is allowed. When every part of an array result is an `input_text` or
`output_text`, gRPC workers concatenate the texts in order into a single result string.
A result with any other part keeps its parts instead, under the message rules above:
the texts stay in order; an `input_image` with an `image_url` becomes an image in the
prompt, with the same URL forms and `detail` handling as in a message; and an
`input_file`, or an `input_image` without an `image_url`, is refused with `400`
`unsupported_content_part`. The one exception to those message rules is `refusal`: it
carries text in a message, but in a function output it is refused with the same `400`
`unsupported_content_part` (a refusal is the model's to make, not a tool's). HTTP
workers receive the array unchanged.

Beyond `call_id` and `output`, a `function_call_output` may carry `name` and
`namespace`, naming the tool that produced it, and a `function_call` may carry its
result in an `output` of its own. Both items take an optional `caller` object recording
who issued the call: `{"type": "direct"}` for a call the model made itself, or
`{"type": "program", "caller_id": "..."}` for one issued from the code of a Programmatic
Tool Calling program (see [Tool Configuration](#tool-configuration)).

These fields survive storage. Whether the items are stored with a response or as
conversation items, a `function_call` keeps its `call_id`, `caller`, `name`,
`namespace`, `arguments`, and `output`, and a `function_call_output` keeps its
`call_id`, `caller`, `name`, `namespace`, and `output`.
[List Conversation Items](#list-conversation-items) and
[Get Conversation Item](#get-conversation-item) serve the fields back, and the items a
continuation through `previous_response_id` or `conversation` replays still carry them.

**Tool results without a new message:**

```json
{
  "previous_response_id": "resp_abc123",
  "input": [
    {
      "type": "function_call_output",
      "call_id": "call_abc123",
      "output": "18°C and sunny"
    }
  ]
}
```

A continuation needs no message items: in the standard agentic loop the client answers a
response's `function_call` by sending back only the matching `function_call_output`, with
the earlier turns held by `previous_response_id` or `conversation`. A `store: false`
request that replays the history, as in the previous example, likewise needs no new user
message after the tool result.

On gRPC workers, tool results are paired to the calls they answer under two vendor
contracts. OpenAI's covers model IDs that name OpenAI's own hosted models — the ID
markers listed under [Text Format (Structured Outputs)](#text-format-structured-outputs) —
so `gpt-4o`, `chatgpt-4o-latest`, `o3-mini`, and `openai/gpt-4.1` all select it. `gpt-oss`
IDs name the open-weight models and select no contract. DeepSeek's covers IDs with a
`/`-separated segment equal to `deepseek-flash`, `deepseek-v4-flash`, `deepseek-v4-pro`,
`deepseek-v4.1-flash`, `deepseek-v4.1-flash-1017`, or `deepseek-v4.1-flash-1214`.

A name configured with `--model-alias` is judged as the served model it resolves to:
`gpt-4o` configured as the alias of a self-hosted model is not held to the pairing rule,
while an opaque alias of a model whose own ID carries an OpenAI or DeepSeek marker is. A
served model whose own ID selects no contract is also held to DeepSeek's when one of its
aliases carries a DeepSeek segment.

Under those contracts each result that carries a non-empty `call_id` must answer a call
of the assistant turn right before it — the `function_call` items directly preceding
the result, whether replayed from `previous_response_id` or `conversation`, or sent in
the request's own items — and a call takes at most one result. A result that answers no
such call is rejected with `400` `convert_request_failed`
(`No tool call found for function call output with call_id '...'`): one sent ahead of
its call or with no call before it at all, one separated from its call by another
role's message, one naming a `call_id` that turn never issued, or a second result for
a call already answered.

A stored result whose call did not survive the reload, as when a long chain is cut at
the replay bound of the newest 100 responses (see
[Using Previous Response ID](#using-previous-response-id)), is dropped from the replay
rather than refused: a refusal always names a result the client itself supplied, never
a cut the store made.

Models outside those contracts are not held to the pairing rule: an unmatched result is
kept in the prompt rather than refused. A result without a `call_id` is not held to it
either: it is rewritten into a user message before the prompt is built (see the next
example).

**Tool results without a `call_id`:**

```json
{
  "input": [
    {"type": "message", "role": "user", "content": "Open the page."},
    {
      "type": "function_call_output",
      "name": "open_page",
      "namespace": "agent",
      "output": "{\"page_id\": null}"
    }
  ]
}
```

`call_id` is optional on a `function_call_output`. A result sent without one is
accepted — the shape Codex sends for a tool call it ran on its own — and its `name` and
`namespace` identify the tool. External providers receive the item unchanged.

gRPC and HTTP workers receive a `user` message in its place that keeps the tool identity
and the whole output. The message's text opens with a header line naming the tool,
followed by the output text: `[tool_output agent.open_page]` here,
`[tool_output open_page]` or `[tool_output agent]` when only the `name` or only the
`namespace` is set, and bare `[tool_output]` with neither. An array output keeps all its
parts, with the header carried in a text part at the front; the parts are then held to
the message rules above, not the result rules, so on a gRPC worker a `refusal` part
carries its text here instead of being refused. A result whose `call_id` is an empty
string is rewritten the same way.

Storage keeps the item as it was sent, so a continuation replays the original
`function_call_output`, rewritten again for the worker that serves it.

**Tool search and programmatic tool calling items:**

The input also takes the items that tool search and Programmatic Tool Calling
produce: `tool_search_call`, `tool_search_output` (the tool definitions the search
returned, under `tools`), `web_search_call`, `program` (the code of a Programmatic Tool
Calling turn), and `program_output`. The tools of a `tool_search_output` count as
declared tools: a `tool_choice` may name a function discovered there. A `function_call`
issued by a program, and its `function_call_output`, record the program in their
`caller` fields (see the function call replay above).

External providers receive all five item kinds unchanged, and SMG's stored history
replays them: items of these types in a stored response or conversation reach the
provider again on later turns.

gRPC and HTTP workers receive a rewritten request instead. The tools of a
`tool_search_output` are validated under the rules of declared tools and lifted into
the request's top-level `tools`, and the `tool_search_call` and `web_search_call`
records are dropped: from the prompt on gRPC workers, from the forwarded body on HTTP
workers. A discovered entry that does not parse as a tool is refused with `400`
`invalid_tool`, and one that breaks a tool rule with that rule's own code; either
message names `input[i].tools[j]`.

A `program` or `program_output` item is forwarded to HTTP workers unchanged; on gRPC
workers one in the request's own input is refused with `400` `convert_request_failed`,
and one replayed from stored history is left out of the prompt rather than refused.

**Codex inline tools and agent messages:**

The input also takes two item kinds Codex clients send: `additional_tools`, which
declares tools inline at a point in `input` instead of in the top-level `tools` field,
and `agent_message`, a message between agents of a multi-agent run, carrying `author`,
`recipient`, and a `content` array of `input_text` and `encrypted_content` parts.

```json
{
  "input": [
    {
      "type": "additional_tools",
      "role": "developer",
      "tools": [
        {
          "type": "namespace",
          "name": "functions",
          "description": "",
          "tools": [
            {"type": "function", "name": "exec_command", "parameters": {"type": "object"}},
            {"type": "custom", "name": "apply_patch"}
          ]
        },
        {
          "type": "namespace",
          "name": "collaboration",
          "description": "Multi-agent tools",
          "tools": [
            {"type": "function", "name": "send_message", "parameters": {"type": "object"}}
          ]
        }
      ]
    },
    {
      "type": "agent_message",
      "author": "/root",
      "recipient": "/root/worker",
      "content": [{"type": "input_text", "text": "Apply the patch and report back."}]
    }
  ]
}
```

An `additional_tools` item takes every tool type the `tools` field does, and its tools
count as declared tools: a `tool_choice` may name a function declared there, including a
member of an inline `functions` namespace by its bare name. The declarations are held to
the rules of [Tool Configuration](#tool-configuration); a violation is refused with that
rule's own code, the message naming `input[i].tools[j]`. The item's optional `role` is
held to the same rule as a message's.

An `agent_message` with empty `content` is refused with `400` `message_content_empty`,
and a content part other than `input_text` or `encrypted_content` is refused with `400`,
the message naming the part, such as `content[0].type`.

External providers receive both item kinds unchanged — an `agent_message`'s
`encrypted_content` parts and its `internal_chat_message_metadata_passthrough` metadata
included — and SMG's stored history replays them: items of these types in a stored
response or conversation reach the provider again on later turns.

gRPC and HTTP workers receive a rewritten request instead:

- Each `additional_tools` item is dropped from the input and its tools are lifted into
  the request's top-level `tools`. When the same function or custom tool name is declared
  more than once, the latest declaration wins; same-named namespaces merge, their
  same-named members replaced the same way. The `functions` namespace — Codex's default
  wrapper for plain function and custom tools — is unwrapped: its members become
  top-level tools, and a `tool_choice` or a call item in the input targeting the
  `functions` namespace is rewritten to the bare name, whether the target was sent by
  the client or replayed from stored history. When the request's own `tools` already
  declare a `functions` namespace, inline `functions` members are merged into it
  instead, and a bare `tool_choice` name that matches a member but no top-level tool
  gains the namespace. Any other namespace (`collaboration`, `clock`, ...) is kept as a
  namespace tool.
- A plaintext `agent_message` becomes a `user` message in its place, keeping its `id`
  when it has one. The message carries a single `input_text` part: `Sender:` and
  `Recipient:` lines naming the item's `author` and `recipient`, then the text of the
  item's parts. The payload is not elevated to a system or developer instruction, and
  the item's `internal_chat_message_metadata_passthrough` is not carried over. An
  `agent_message` carrying an `encrypted_content` part is refused with `400`
  `unsupported_content_part` rather than forwarded without the part.

On these workers a request whose input holds only `additional_tools` items is refused
with `400` `input_items_empty`: once the declarations are lifted, nothing is left to
answer. On gRPC workers replayed history counts as input for this check, so a
continuation over stored turns is served even when its own input holds only
declarations; on HTTP workers the check sees the request's own input alone.

Both item kinds replay on gRPC workers too: a continuation through
`previous_response_id` or `conversation` recovers tools declared inline on an earlier
turn — even when the new request sends an empty `tools` array — and replays stored
agent messages as the user messages described above.

### Tool Configuration

Every tool the model calls by name — a function, a custom tool, a namespace, and each of
its members — must declare a non-empty `name`. An empty name is refused with
`400` `empty_string` and `param` `tools`, the message naming the tool's place:
`Invalid 'tools[1].name': empty string. Expected a string with minimum length 1, but got
an empty string instead.` The index counts every declared tool, built-in types included;
a namespace member's place is inside its namespace (`tools[1].tools[0].name`). Tools
declared inline in an `additional_tools` input item are checked the same way, with
`param` `input` and the place `input[i].tools[j].name`.

**Function tools:**

```json
{
  "tools": [
    {
      "type": "function",
      "name": "get_weather",
      "description": "Get weather for a location",
      "parameters": {
        "type": "object",
        "properties": {
          "location": {"type": "string"}
        },
        "required": ["location"]
      }
    }
  ]
}
```

A function tool's `parameters` may be omitted or set to `null`: both declare a function
that takes no arguments, and SMG reads the empty schema `{}` for it wherever a schema is
needed. A schema you do give must be a JSON object; any other JSON type is rejected
with `400` (`invalid_type`, naming `tools[i].parameters`). With `strict: true`, OpenAI's
own hosted model IDs are additionally held to the public API's schema rules; see
[Text Format](#text-format-structured-outputs).

When SMG writes a function tool back out — in the `tools` echoed on a response object,
or in a request body forwarded to an HTTP worker or external provider — the tool always
carries `parameters`: `null` for a tool declared without a schema, otherwise the schema
as you gave it, so an explicit `{}` stays `{}`.

**Namespaced tools:**

```json
{
  "tools": [
    {
      "type": "namespace",
      "name": "github",
      "description": "GitHub repository tools",
      "tools": [
        {
          "type": "function",
          "name": "create_issue",
          "description": "Open an issue",
          "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"]
          }
        }
      ]
    }
  ],
  "tool_choice": {"type": "function", "name": "create_issue", "namespace": "github"}
}
```

A namespace groups `function` and `custom` tools; namespaces do not nest. A function
`tool_choice` with `namespace` must name a function in that namespace. On gRPC workers SMG
presents each member to the model as `<namespace>.<name>` and maps the calls back, so a
generated `function_call` item carries the member `name` and a separate `namespace` field
in responses, streaming events, and replays. A top-level function whose own name contains
a dot keeps that literal name.

**MCP tools:**

```json
{
  "tools": [
    {
      "type": "mcp",
      "server_url": "http://localhost:8080/mcp",
      "server_label": "my-mcp-server",
      "server_description": "My MCP server for data access",
      "require_approval": "never",
      "allowed_tools": ["query_database", "search_files"]
    }
  ]
}
```

`server_label` is required: it must start with a letter, contain only letters, digits,
`-`, and `_`, and be unique within the request (ignoring case). `server_url` and
`connector_id` cannot both be set. `allowed_tools` takes a list of tool names or a
`{"read_only": ..., "tool_names": [...]}` filter. If a declared MCP server cannot be
reached, the request fails with `424` `connect_mcp_server_failed`.

**Built-in tools:** `web_search_preview`, `code_interpreter`, `file_search`, and
`image_generation` run through MCP servers configured to back those built-in types; see
[MCP](../../concepts/extensibility/mcp.md). The non-preview `web_search` tool is accepted
with all of its fields, including `external_web_access` (an explicit `false` is kept), and
forwarded to HTTP workers and external providers. The `local_shell` tool is not supported:
a request that declares it is rejected with `400` (`tool_not_supported`).

**Tool search and programmatic tool calling:** The `tool_search` tool (deferred tool
loading) and the `programmatic_tool_calling` tool are accepted and forwarded to HTTP
workers and external providers; running the search and the programs is theirs. A
`tool_choice` can name `programmatic_tool_calling` like any built-in type. On gRPC
workers both declarations are accepted but neither runs: SMG performs no tool search,
runs no programs, and does not offer either declaration to the model. The items these
features produce are taken as input and replayed from stored history; see
[Input Formats](#input-formats).

**Allowed callers:** `function`, `custom`, `mcp`, `code_interpreter`, `shell`, and
`apply_patch` tools take an optional `allowed_callers` array naming who may invoke the
tool: `"direct"` (the model calls the tool itself) and `"programmatic"` (the tool is
called from the code of a Programmatic Tool Calling program). A tool without
`allowed_callers` allows direct calls; a function or custom tool inside a namespace
carries its own list.

A tool SMG executes itself is called directly on the model's behalf, so it must allow the
`direct` caller: if an `mcp` tool, or a `code_interpreter` tool that a configured MCP
server backs, omits `"direct"` from its `allowed_callers`, the request is refused with
`400` `tool_not_supported` (`gateway-managed tools must allow the 'direct' caller`). The
other MCP-backed built-ins take no `allowed_callers`.

On gRPC workers the rule covers every tool, including namespace members and tools lifted
from the input's `additional_tools` and `tool_search_output` items: that backend runs no
programmatic tool calls and offers a tool to the model only for direct calls, so any tool
whose `allowed_callers` omit `"direct"` is refused with `400` `tool_not_supported`. Tools
SMG does not execute itself reach HTTP workers and external providers with their
`allowed_callers` unchanged, and those backends apply their own rules.

### Reasoning Configuration

```json
{
  "reasoning": {
    "effort": "medium",
    "summary": "auto"
  }
}
```

Effort tiers, lowest to highest: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`,
`max`. A `reasoning` object without `effort` defaults to `medium`. Any other value is
rejected with `400` `invalid_value`. `summary` accepts `auto`, `concise`, or `detailed`.

On gRPC workers the tier reaches the chat pipeline as the `reasoning_effort` string,
where `none` and `minimal` turn thinking off on most models (for the DeepSeek-V4 and
MiniMax exceptions, see
[Thinking and Reasoning Effort](openai.md#thinking-and-reasoning-effort)).

Two model families change the tier on its way to the prompt. gpt-oss (Harmony) models
know only `low`, `medium`, and `high`, so SMG clamps the outer tiers: `none` and
`minimal` become `low`, and `xhigh` and `max` become `high`. GLM-5.3 and GLM-5.4 models
(z.ai; `glm_loop` is a GLM-5.4 name) map `minimal` to `low`, `medium` to `high`, and
`xhigh` to `max`, as on Chat Completions (see
[Provider Profiles](openai.md#provider-profiles)); neither series can switch thinking
off, so both refuse `none` with `400` `reasoning_effort_not_allowed`.

With `include: ["reasoning.encrypted_content"]`, reasoning items also carry an
`encrypted_content` blob that a `store: false` client can send back on its next turn. SMG
fills it with the reasoning text in version-tagged base64: opaque, not encrypted.

### Text Format (Structured Outputs)

```json
{
  "text": {
    "format": {
      "type": "json_schema",
      "name": "user_info",
      "schema": {
        "type": "object",
        "properties": {
          "name": {"type": "string"},
          "age": {"type": "integer"}
        }
      },
      "strict": true
    }
  }
}
```

`format.type` is `text`, `json_object`, or `json_schema`. For `json_schema`, `name` must
not be empty and `schema` must be a JSON object; a violation is rejected with `400`
(`json_schema_name_empty` or `json_schema_schema_not_object`) before the request reaches
a worker.

For model IDs that name one of OpenAI's own hosted models — `gpt-*` (not the open-weight
`gpt-oss` family), `chatgpt-*`, `codex-*`, the `o1`/`o3`/`o4` reasoning series,
`computer-use-preview`, or any ID behind an `openai/` route segment, such as
`openai/gpt-4.1` — SMG also enforces the public API's content rules: a `json_schema`
format or a function tool with `strict: true` must set `additionalProperties: false` on
every object node of its schema, and a `json_object` format requires the word "json"
somewhere in `instructions` or the input text. Self-hosted models are not held to these
rules: the example above, whose strict schema does not pin `additionalProperties`, is
accepted for them and passed through to the engine, whose grammar compiler decides what
it can constrain.

### Output Text Logprobs

On gRPC workers, a non-streamed request whose `include` carries
`message.output_text.logprobs` returns token logprobs with the answer:

```json
{
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "input": "What is the capital of France?",
  "include": ["message.output_text.logprobs"],
  "top_logprobs": 2
}
```

Each `output_text` part of the response's message items then carries a `logprobs`
array with one entry per generated token of the part's text, in order. An entry holds
`token`, `logprob`, and `bytes` (the token's UTF-8 bytes), plus `top_logprobs`:
the most likely tokens at that position, highest logprob first, each with the same
three fields. The request's `top_logprobs` (0-20) caps how many candidates each
position lists; when it is omitted or `0`, the entries carry empty `top_logprobs` lists.

```json
{
  "type": "output_text",
  "text": "Paris",
  "annotations": [],
  "logprobs": [
    {
      "token": "Paris",
      "logprob": -0.01,
      "bytes": [80, 97, 114, 105, 115],
      "top_logprobs": [
        {"token": "Paris", "logprob": -0.01, "bytes": [80, 97, 114, 105, 115]},
        {"token": "The", "logprob": -4.6, "bytes": [84, 104, 101]}
      ]
    }
  ]
}
```

Only `include` asks for the scores: as in the public API, `top_logprobs` without the
`include` entry is accepted but attaches no logprobs.

Streamed events do not carry logprobs — on a `stream: true` request the `include`
entry is accepted but has no effect, and the message items of the terminal event
carry none.

The logprobs cover a message's output text alone; reasoning items and tool calls never
carry them.

A stored response keeps its `logprobs` arrays, so [Get Response](#get-response) serves
them back.

When the engine does not report scores that the gateway can align with the part's
text — one entry per token, spelling the text exactly — the part is returned without
a `logprobs` field instead of the request failing.

### Tool Call Limits

`max_tool_calls` caps the tool calls SMG executes itself for one response: MCP tools and
MCP-backed built-in tools. Function tools are returned to the client and do not count.
SMG also enforces an internal cap of 10 executions per response, so a larger
`max_tool_calls` behaves as 10.

When the model asks for a batch of calls that exceeds the remaining allowance, SMG
executes the calls that fit and keeps their results:

- If your `max_tool_calls` is the limit, the response ends normally with the executed
  calls; calls past the cap are dropped.
- If the internal cap is the limit (no `max_tool_calls`, or a value above 10), the
  response ends `failed` with `error.code` `max_tool_calls_exceeded`.

A batch that fits, even exactly, gets another model turn, so the model can answer after its
last permitted call. When a turn mixes MCP and function calls, SMG executes the MCP calls
within the allowance and then returns the response with the function calls for the client
to run. A turn that ends with a `length` or error finish never dispatches tools, even if a
complete call was parsed before the stop. Streaming and non-streaming responses follow the
same rules.

gpt-oss (Harmony) models check the limit before a batch runs and do not execute a batch
that would exceed it; the response then ends `failed` with `max_tool_calls_exceeded`, and
a stream ends with a `response.failed` terminal event carrying the same error.

### Background Mode

With `"background": true`, SMG answers before the response is generated: it stores a
response object with `"status": "queued"` under a new response ID and returns it at once,
and the request runs in the background behind that ID. The queued object echoes the
request's parameters, carries `"background": true`, and has no output or usage yet. Poll
[`GET /v1/responses/{response_id}`](#get-response) to follow the stored object through
`queued` → `in_progress` → `completed`, `incomplete`, `failed`, or `cancelled`, or stop
the run with [`POST /v1/responses/{response_id}/cancel`](#cancel-response).

```bash
curl http://localhost:30000/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "input": "Write a detailed research report on AI trends",
    "background": true
  }'
```

- **Streaming.** With `"stream": true` the client keeps the stream: `response.created`
  reports the response `queued`, a `response.queued` event follows, and the usual events
  stream as generation proceeds. The work runs behind the stored ID either way, so a
  client that disconnects early does not stop generation: the response still finishes and
  is stored. A cancelled background stream ends without a terminal event.
- **Limits.** `--max-background-responses` (default 1024) caps how many background
  responses the gateway runs at once. A request beyond the cap is rejected with `429`
  `background_responses_limit_reached`; retry later or send the request without
  `background`. Setting the flag to `0` turns background mode off: requests with
  `background: true` then run in the foreground like any other request.
- **`store: false`.** An unstored background response still runs in the background and
  can be polled while it runs; after it reaches a terminal status its result stays
  retrievable for roughly ten minutes and is then deleted. Nothing of it is written to
  conversation history.
- **History backend.** The stored response object is the run's state, kept in SMG's
  history backend. With `--history-backend none` the `queued` object is still returned,
  but no record exists behind it: the response cannot be polled or cancelled.

### Example Request

```bash
curl http://localhost:30000/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "input": "Search for the latest news about AI",
    "instructions": "Be concise and factual",
    "max_output_tokens": 500,
    "temperature": 0.7,
    "tools": [
      {
        "type": "mcp",
        "server_url": "http://localhost:8080/mcp",
        "server_label": "search"
      }
    ],
    "tool_choice": "auto"
  }'
```

### Response

Abbreviated:

```json
{
  "id": "resp_abc123",
  "object": "response",
  "created_at": 1705312345,
  "status": "completed",
  "instructions": "Be concise and factual",
  "max_output_tokens": 500,
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "output": [
    {
      "type": "mcp_list_tools",
      "id": "mcpl_abc123",
      "server_label": "search",
      "tools": [
        {
          "name": "web_search",
          "description": "Search the web",
          "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}}
        }
      ]
    },
    {
      "type": "mcp_call",
      "id": "mcp_abc123",
      "status": "completed",
      "arguments": "{\"query\": \"latest AI news\"}",
      "name": "web_search",
      "output": "{\"results\": [...]}",
      "server_label": "search"
    },
    {
      "type": "message",
      "id": "msg_abc123",
      "role": "assistant",
      "content": [
        {
          "type": "output_text",
          "text": "Based on my search, here are the latest AI developments...",
          "annotations": []
        }
      ],
      "status": "completed"
    }
  ],
  "parallel_tool_calls": true,
  "store": true,
  "temperature": 0.7,
  "tools": [
    {
      "type": "mcp",
      "server_url": "http://localhost:8080/mcp",
      "server_label": "search"
    }
  ],
  "usage": {
    "input_tokens": 50,
    "output_tokens": 150,
    "total_tokens": 200,
    "input_tokens_details": {"cached_tokens": 0}
  },
  "metadata": {}
}
```

### Output Item Statuses

| Item | `status` |
|------|----------|
| `message` | `completed`; `in_progress` when generation failed partway (the partial text is kept) |
| `function_call` | `completed` once fully generated; `incomplete` when its JSON `arguments` were cut off (by `max_output_tokens` or anything else that ended the turn mid-call); `in_progress` when generation failed |
| `reasoning` | `completed` |
| `mcp_call` | `completed`, or `failed` with a structured `error` (see [Tool Errors](#tool-errors)) |
| Built-in calls (`web_search_call`, `code_interpreter_call`, `file_search_call`, `image_generation_call`) | `completed`, also on failure; the failure details are in the item content |

The response's own `status`:

| `status` | Meaning |
|----------|---------|
| `completed` | Finished normally, including a stop at your `max_tool_calls` |
| `incomplete` | `max_output_tokens` was reached (`incomplete_details.reason` is `max_output_tokens`), or the turn ended leaving a tool call's `arguments` cut off (`incomplete_details` is `null`) |
| `failed` | Generation failed or the internal tool-call cap was hit; `error` carries `code` and `message` |
| `queued` | [Background](#background-mode) response waiting for its run to start |
| `in_progress` | Background response still generating |
| `cancelled` | Background response stopped by [Cancel Response](#cancel-response) |

For a failed generation, `error` keeps the upstream error's `code` (or `type`) and
`message` when the pipeline reported them; otherwise it is `server_error` with
`Upstream generation failed`. `stream_error` marks a failure to read the stream, and
`max_tool_calls_exceeded` the internal cap.

The response statuses above apply to gpt-oss (Harmony) models too, with one difference:
reaching the tool-call limit — your `max_tool_calls` included — fails their response,
streamed or not (see [Tool Call Limits](#tool-call-limits)).

### Usage

Usage uses the Responses field names: `input_tokens`, `output_tokens`, `total_tokens`,
plus `input_tokens_details.cached_tokens` and `output_tokens_details.reasoning_tokens`
when the worker reports them; the usage in a streamed terminal event can leave out either
details object. With MCP tools, usage is summed over every model turn of the tool loop
(input, output, total, cached, and reasoning tokens) in both streaming and non-streaming
mode; a turn that reports no usage leaves the earlier totals intact. gpt-oss (Harmony)
models report only the last turn's usage.

### Streaming Response

With `"stream": true`, responses are sent as Server-Sent Events:

```bash
curl http://localhost:30000/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "meta-llama/Llama-3.1-8B-Instruct",
    "input": "Hello!",
    "stream": true
  }'
```

**Event sequence:**

```
event: response.created
data: {"type":"response.created","sequence_number":0,"response":{"id":"resp_abc123","object":"response","created_at":1705312345,"status":"in_progress","model":"meta-llama/Llama-3.1-8B-Instruct","output":[]}}

event: response.in_progress
data: {"type":"response.in_progress","sequence_number":1,"response":{"id":"resp_abc123","object":"response","status":"in_progress"}}

event: response.output_item.added
data: {"type":"response.output_item.added","sequence_number":2,"output_index":0,"item":{"id":"msg_abc123","type":"message","role":"assistant","content":[]}}

event: response.content_part.added
data: {"type":"response.content_part.added","sequence_number":3,"output_index":0,"item_id":"msg_abc123","content_index":0,"part":{"type":"output_text","text":""}}

event: response.output_text.delta
data: {"type":"response.output_text.delta","sequence_number":4,"output_index":0,"item_id":"msg_abc123","content_index":0,"delta":"Hello! How can I help you?"}

event: response.output_text.done
data: {"type":"response.output_text.done","sequence_number":5,"output_index":0,"item_id":"msg_abc123","content_index":0,"text":"Hello! How can I help you?"}

event: response.content_part.done
data: {"type":"response.content_part.done","sequence_number":6,"output_index":0,"item_id":"msg_abc123","content_index":0,"part":{"type":"output_text","text":"Hello! How can I help you?"}}

event: response.output_item.done
data: {"type":"response.output_item.done","sequence_number":7,"output_index":0,"item":{"id":"msg_abc123","type":"message","role":"assistant","content":[{"type":"output_text","text":"Hello! How can I help you?"}],"status":"completed"}}

event: response.completed
data: {"type":"response.completed","sequence_number":8,"response":{"id":"resp_abc123","object":"response","created_at":1705312345,"status":"completed","model":"meta-llama/Llama-3.1-8B-Instruct","output":[...],"usage":{"input_tokens":10,"output_tokens":8,"total_tokens":18},...}}
```

The stream closes after the terminal event. Streams from HTTP workers are relayed as the
worker sends them. Unlike Chat Completions, a Responses stream normally has no
`data: [DONE]` sentinel.

The exception is a request to an external OpenAI-compatible provider that carries tools
SMG executes itself (MCP tools or MCP-backed built-ins): its stream ends with exactly one
`data: [DONE]`, sent by SMG after the terminal event. A sentinel the provider sends is
never relayed, so the first `data: [DONE]` a client sees always marks the end of the
stream, never the end of an intermediate model turn of the tool loop.

**Paired item events.** Every item opens with `response.output_item.added` and closes with
`response.output_item.done`, with its content events in between:

| Item | Events between `added` and `done` |
|------|-----------------------------------|
| `reasoning` | `response.content_part.added` (a `reasoning_text` part), `response.reasoning_text.delta`, `response.reasoning_text.done`, `response.content_part.done` |
| `message` | `response.content_part.added`, `response.output_text.delta`, `response.output_text.done`, `response.content_part.done` |
| `function_call` | `response.function_call_arguments.delta`, `response.function_call_arguments.done` |
| `custom_tool_call` | `response.custom_tool_call_input.delta`, `response.custom_tool_call_input.done` |
| `mcp_list_tools` | `response.mcp_list_tools.in_progress`, `response.mcp_list_tools.completed` |
| `mcp_call` | `response.mcp_call.in_progress`, `response.mcp_call_arguments.delta`, `response.mcp_call_arguments.done`, then `response.mcp_call.completed` or `response.mcp_call.failed` |
| Built-in calls | `response.<type>.in_progress`, the searching/interpreting/generating event, `response.<type>.completed` |

Reasoning streams first, as its own item. A streamed `function_call` item opens with
`"status": "in_progress"` and closes with its final status.

**Terminal events.** Exactly one of these ends the stream, unless an internal SMG error
cuts it short with an error frame or a cancel ends a [background](#background-mode)
stream with no terminal event:

| Event | `response.status` |
|-------|-------------------|
| `response.completed` | `completed` |
| `response.incomplete` | `incomplete`; `incomplete_details` is `{"reason": "max_output_tokens"}` when `max_output_tokens` ended the turn, and absent when a cut tool call left it incomplete |
| `response.failed` | `failed`, with `error: {"code": "...", "message": "..."}` |

Before the terminal event, SMG closes every item that is still open, exactly once, even
when generation fails. Partial output stays in the terminal response with its unfinished
status. gpt-oss (Harmony) streams end with the same terminal events,
`response.incomplete` included; the tool-call limit ends them with `response.failed`
(see [Tool Call Limits](#tool-call-limits)), and a pipeline failure ends them with an
`error` event instead of a terminal event. For every model, a response whose record
could not be written because the history store is down or past its per-call bound ends
with `response.failed` carrying the code `storage_unavailable` (see
[Common Errors](#common-errors)).

**MCP-specific streaming events:**

```
event: response.output_item.added
data: {"type":"response.output_item.added","sequence_number":2,"output_index":0,"item":{"id":"mcpl_abc123","type":"mcp_list_tools","server_label":"search","status":"in_progress","tools":[]}}

event: response.mcp_list_tools.in_progress
data: {"type":"response.mcp_list_tools.in_progress","sequence_number":3,"output_index":0}

event: response.mcp_list_tools.completed
data: {"type":"response.mcp_list_tools.completed","sequence_number":4,"output_index":0,"tools":[...]}

event: response.output_item.done
data: {"type":"response.output_item.done","sequence_number":5,"output_index":0,"item":{"id":"mcpl_abc123","type":"mcp_list_tools","server_label":"search","status":"completed","tools":[...]}}

event: response.output_item.added
data: {"type":"response.output_item.added","sequence_number":6,"output_index":1,"item":{"id":"mcp_abc123","type":"mcp_call","name":"web_search","status":"in_progress","arguments":"","server_label":"search"}}

event: response.mcp_call.in_progress
data: {"type":"response.mcp_call.in_progress","sequence_number":7,"output_index":1,"item_id":"mcp_abc123"}

event: response.mcp_call_arguments.delta
data: {"type":"response.mcp_call_arguments.delta","sequence_number":8,"output_index":1,"item_id":"mcp_abc123","delta":"{\"query\": \"latest AI news\"}"}

event: response.mcp_call_arguments.done
data: {"type":"response.mcp_call_arguments.done","sequence_number":9,"output_index":1,"item_id":"mcp_abc123","arguments":"{\"query\": \"latest AI news\"}"}

event: response.mcp_call.completed
data: {"type":"response.mcp_call.completed","sequence_number":10,"output_index":1,"item_id":"mcp_abc123"}

event: response.output_item.done
data: {"type":"response.output_item.done","sequence_number":11,"output_index":1,"item":{"type":"mcp_call","id":"mcp_abc123","status":"completed","arguments":"{\"query\": \"latest AI news\"}","name":"web_search","output":"...","server_label":"search"}}
```

SMG sends the arguments of an MCP call as a single `response.mcp_call_arguments.delta`.
The model's own deltas for MCP-bound calls are not shown as `function_call` events; a
server-executed call appears only through its `mcp_call` (or built-in) events, while
function tools in the same turn keep their own item events. A failed call emits
`response.mcp_call.failed` with an `error` message string (an SMG extension) instead of
`response.mcp_call.completed`.

### Tool Errors

A failed MCP call does not fail the response. SMG passes the failure back to the model as
the tool result and records an `mcp_call` item with `status: "failed"` and a structured
`error`, following the current OpenAI schema:

```json
{
  "type": "mcp_call",
  "id": "mcp_abc123",
  "status": "failed",
  "arguments": "{\"query\": \"latest AI news\"}",
  "error": {"type": "mcp_tool_execution_error", "content": "upstream broke"},
  "name": "web_search",
  "output": "",
  "server_label": "search"
}
```

`error.type` is `mcp_protocol_error` (with `code` and `message`), `mcp_tool_execution_error`
(with `content`), or `http_error` (with `code` and `message`). SMG itself produces
`mcp_tool_execution_error`. An older stored item whose `error` is a plain string is read
as `mcp_tool_execution_error`, so replaying it sends the object form.

---

## WebSocket Transport

With `--enable-responses-websocket` set on the gateway, an authenticated client can
upgrade `GET /v1/responses` to a WebSocket and send `response.create` requests over the
connection. The transport is off by default.

```
GET /v1/responses
```

With `smg serve`, pass the flag with the `--router-` prefix
(`--router-enable-responses-websocket`); when embedding the gateway from Python, set
`RouterArgs(enable_responses_websocket=True)`; on the Helm chart, add
`--enable-responses-websocket` to `router.extraArgs`.

Each request sent over the socket runs the same Responses pipeline as a
`POST /v1/responses` — the same validation, request hooks, routing, and generation path.
What the transport changes is state: sessions are unstored (`store: false`), nothing is
written to the history backend, and `previous_response_id` reads a
[history kept on the connection itself](#socket-local-history).

### Authentication

- An upgrade needs a gateway API key, sent as `Authorization: Bearer <key>`. A missing
  or unrecognized key is refused with the standard `401` (`invalid_api_key`). On a
  gateway with no API keys configured, every upgrade is refused with `401`
  `websocket_auth_required`: the transport never runs open.
- An upgrade that carries an `Origin` header is allowed only when that exact origin is
  listed in `--cors-allowed-origins`. A `*` wildcard entry never permits a browser
  upgrade, a `null` origin is never allowed, and a request with more than one `Origin`
  header is refused. The refusal is `403` `websocket_origin_forbidden`.
- Browsers cannot attach the `Authorization` header to a WebSocket upgrade. To serve
  browser clients, put a trusted proxy in front that authenticates the browser and adds
  the gateway bearer header, and use TLS at the gateway or at the proxy.

The connection stays bound to the key and tenant that opened it. Before every turn the
bearer is checked against the current key map again: a key that has been removed since
the upgrade gets the standard `401` envelope (`invalid_api_key`), and a key that now
resolves to a different tenant gets `403` `websocket_tenant_changed`. Either way the
refusal is sent as an [error event](#socket-errors-and-close-codes) and the connection
closes with code `1008`. Reconnect with a valid key and resend the full input: history
does not carry over.

### Connection and Size Limits

| Limit | Value | When exceeded |
|-------|-------|---------------|
| Sockets per listener | 32 | Upgrade refused with `429` `websocket_connections_exhausted` and `Retry-After: 1` |
| Sockets per authenticated tenant | 4 | The same `429` |
| Frame and message size | The smaller of 4 MiB and `--max-payload-size` | The connection ends |
| Expanded request (replayed history plus the request's own input) | The same bound | `request_body_too_large` error event (`status` 413); the connection stays open |

### Sending Requests

Send each request as one JSON text frame of type `response.create`, carrying the fields
of [Create Response](#create-response):

```json
{
  "type": "response.create",
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "input": "What is the capital of France?"
}
```

- A connection handles one `response.create` at a time. While a response is in
  progress, any other frame — a second `response.create`, other text, or binary — is
  refused with a `response_in_progress` error event; pings are still answered.
- Every response streams: the gateway sets `stream: true` itself, whatever the request
  says, and sends the events of [Streaming Response](#streaming-response) as individual
  JSON text messages, without SSE framing.
- `store` must be `false` or omitted; either way the request runs with `store: false`.
  `store: true` is refused with `unsupported_parameter`.
- `background: true`, a non-null `conversation`, and `stream_id` (multiplexed stream
  routing) are each refused with `unsupported_parameter`.
- A text frame that is not valid JSON is answered with an `invalid_json` error event; a
  binary frame sent between requests ends the connection.

A refusal of the request itself leaves the connection open for the next
`response.create`.

### Socket-Local History

On this transport, `previous_response_id` names a response generated earlier on the
same connection, not a response in the history backend. Only `completed` and
`incomplete` responses enter the history — a failed one does not. A `response.create`
without `previous_response_id` that completes replaces the whole history.

The connection keeps up to four responses, within 16 MiB per connection and 128 MiB per
gateway process; each kept response is charged at three times the compact JSON size of
its transcript and response ID. When space is needed, the entry least recently kept or
continued from is evicted first, and a response too large for the remaining budget is
not kept.

A continuation expands the named response's transcript — the chain's input and output
items — ahead of the request's own input and runs it through the pipeline as one
request, exactly as if the client had sent the full transcript itself: request hooks
see the whole expanded input, and the expanded request is held to the size bound above.

An ID that is not cached on the connection — evicted, never kept, or generated before a
reconnect — is refused with a `previous_response_not_found` error event, whose message
says to resend the complete input without `previous_response_id`. Closing the
connection drops its history.

### Dry Runs (`generate: false`)

A `response.create` may carry `generate: false`, a field only this transport accepts:
the gateway validates the request and its context and answers with a typed completed
response without dispatching any inference — a `response.created` event followed by
`response.completed`, with zero usage. The dry run's transcript enters the connection's
history, so a later turn can continue from its response ID. `generate: true` and an
omitted `generate` run the request normally; any other value is refused with
`invalid_type`.

For a model absent from the gateway's registry, a dry run first refreshes the model
inventory of its OpenAI-compatible workers. A model still unknown after the refresh is
refused with `model_not_found`; when the inventory read is incomplete, the dry run is
refused with a `503` `model_inventory_unavailable` error event — retry the request.

### Timers

These are configured intervals, not exact guarantees:

- The gateway sends a WebSocket ping every 15 seconds, including while a worker is
  quiet. Set any proxy idle timeout above that interval.
- A connection can wait up to 15 minutes for its next `response.create`. Control frames
  (pings and pongs) keep the transport alive but do not extend that wait; an idle
  connection closes with code `1000` (`Idle connection expired`).
- Every connection expires one hour after it opened: the session receives a
  `websocket_connection_limit_reached` error event and the connection closes. Reconnect
  and resend the full input.
- During gateway shutdown, a connection waiting for its next turn is closed with code
  `1012`, and a response already streaming can finish within the gateway's shutdown
  grace period (`--shutdown-grace-period-secs`). An upgrade during shutdown is refused
  with `503` `gateway_draining`.

### Socket Errors and Close Codes

After the upgrade, errors are sent as events on the socket rather than HTTP responses,
with the HTTP status the refusal would have carried in `status`:

```json
{
  "type": "error",
  "status": 400,
  "error": {
    "type": "invalid_request_error",
    "code": "unsupported_parameter",
    "message": "This experimental transport supports only store:false",
    "param": "store"
  }
}
```

| Close code | Meaning |
|------------|---------|
| `1000` | Normal end: the idle wait or the one-hour connection lifetime expired |
| `1008` | The connection's authorization changed: its key was removed (`invalid_api_key`) or reassigned to another tenant (`websocket_tenant_changed`) |
| `1012` | The gateway is shutting down; reconnect after the restart |

### Example

```python
# pip install websockets
import asyncio, json, websockets

async def main():
    url = "ws://localhost:30000/v1/responses"
    headers = {"Authorization": "Bearer your-api-key"}
    async with websockets.connect(url, additional_headers=headers) as ws:
        await ws.send(json.dumps({
            "type": "response.create",
            "model": "meta-llama/Llama-3.1-8B-Instruct",
            "input": "What is the capital of France?",
        }))
        response_id = None
        async for message in ws:
            event = json.loads(message)
            if event["type"] == "response.output_text.delta":
                print(event["delta"], end="", flush=True)
            elif event["type"] in ("response.completed", "response.incomplete"):
                response_id = event["response"]["id"]
                break
            elif event["type"] in ("response.failed", "error"):
                raise RuntimeError(event)

        # Continue from the connection's own history
        await ws.send(json.dumps({
            "type": "response.create",
            "model": "meta-llama/Llama-3.1-8B-Instruct",
            "input": "And its population?",
            "previous_response_id": response_id,
        }))
        async for message in ws:
            event = json.loads(message)
            if event["type"] == "response.output_text.delta":
                print(event["delta"], end="", flush=True)
            elif event["type"] in ("response.completed", "response.incomplete",
                                   "response.failed", "error"):
                break

asyncio.run(main())
```

---

## Get Response

Retrieve a previously stored response by ID.

```
GET /v1/responses/{response_id}
```

### Path Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `response_id` | string | The response ID (e.g., `resp_abc123`) |

### Query Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `include` | array | Optional; repeatable, also accepted as `include[]`. Must name includable fields — the same set [Get Conversation Item](#get-conversation-item) accepts |
| `stream` | boolean | Optional; only `false` is accepted — this route returns the stored response as one JSON object |

An `include` value outside the set is rejected with `400` (`invalid_value`, `param`
naming the entry, such as `include[0]`); a valid one is accepted but does not change
the returned object — the stored response already carries everything SMG kept of it.
Any other `stream` value is rejected with `400` (`invalid_query_parameter`): SMG keeps
no event stream of a stored response to join. Other query parameters are ignored.
The query is checked before the lookup, so an invalid value is answered `400` even
when the response ID is unknown.

### Example Request

```bash
curl http://localhost:30000/v1/responses/resp_abc123def456
```

### Response

Returns the stored response object as shown in the Create Response section. SMG reads it
from its own history backend, which the gRPC and external-provider paths fill when `store`
is `true`; responses produced by HTTP workers are stored by the worker and are not
retrievable through SMG. An unknown ID — or another tenant's response — returns `404`
with code `not_found`.

A [background](#background-mode) response reads back as `queued` or `in_progress` while
it runs and as its terminal object once it ends; its input items are stored with the
queued record, so [List Response Input Items](#list-response-input-items) answers from
the first poll. A `store: false` background response stays retrievable for roughly ten
minutes after it ends.

---

## Cancel Response

```
POST /v1/responses/{response_id}/cancel
```

Cancels a [background](#background-mode) response. Behavior depends on the connection
mode:

- **gRPC workers**: A `queued` or `in_progress` background response is stopped and
  returned with `"status": "cancelled"`. This also works across gateways that share a
  history backend: the record is closed as `cancelled`, and the gateway running the
  response notices within a few seconds and drops the work. Cancelling an already
  `cancelled` response returns its object again. A `completed` or `incomplete` response
  returns `400` `response_already_completed`, a `failed` one `400`
  `response_already_failed`, a response not created with `background: true` `400`
  `cancellation_not_supported`, and an unknown ID — or another tenant's response — `404`
  `response_not_found`.
- **HTTP workers**: The request is sent concurrently to the HTTP regular workers and
  the decode workers of HTTP [PD](../../concepts/routing/pd-disaggregation.md) pairs —
  the workers a background response can live on. Prefill workers and workers connected
  over gRPC or ZMQ are not asked. A request arriving through a Kubernetes Gateway API
  `InferencePool` backend asks only that pool's workers. SMG returns the first
  successful answer, otherwise the last error; whether cancellation succeeds depends
  on backend support. A `2xx` answer ends the fan-out even when its body cannot be
  read; the read failure is returned in its place: `502` `read_response_body_failed`
  for a body cut short in transit, `502` `upstream_response_too_large` for one over
  `--max-payload-size`, or `504` `call_upstream_timeout` when the request timeout
  (`--request-timeout-secs` or the worker's `timeout_secs`) runs out mid-body.

### Path Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `response_id` | string | The response ID to cancel |

### Example Request

```bash
curl -X POST http://localhost:30000/v1/responses/resp_abc123def456/cancel
```

### Response

**gRPC workers**: Returns the cancelled response object (abbreviated):

```json
{
  "id": "resp_abc123def456",
  "object": "response",
  "created_at": 1705312345,
  "completed_at": 1705312349,
  "status": "cancelled",
  "background": true,
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "output": []
}
```

Cancelling a response that was not created with `background: true` returns:

```json
{
  "error": {
    "type": "invalid_request_error",
    "code": "cancellation_not_supported",
    "message": "Only responses created with 'background': true can be cancelled.",
    "param": null
  }
}
```

**HTTP workers**: Returns the response object from the backend.

---

## Delete Response

Delete a stored response.

```
DELETE /v1/responses/{response_id}
```

### Path Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `response_id` | string | The response ID to delete |

### Example Request

```bash
curl -X DELETE http://localhost:30000/v1/responses/resp_abc123def456
```

### Response

```json
{
  "id": "resp_abc123def456",
  "object": "response.deleted",
  "deleted": true
}
```

An unknown ID — or another tenant's response — returns `404` with code `not_found`.

Deleting a [background](#background-mode) response that is still `queued` or
`in_progress` also stops its run: the work is dropped and no result is stored.

---

## List Response Input Items

List the input items that were sent with a response.

```
GET /v1/responses/{response_id}/input_items
```

### Path Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `response_id` | string | The response ID |

### Query Parameters

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `limit` | integer | 20 | Items per page, 1 to 100 |
| `order` | string | `desc` | `desc` lists the last-sent item first; `asc` lists items in the order the request sent them |
| `after` | string | - | An item ID; the page starts at the item after it in the chosen order |

A `limit` that is not an integer from 1 to 100, or an `order` other than `asc`/`desc`,
is rejected with `400` (`invalid_query_parameter`), the message naming the parameter.
`include` is validated exactly as on [Get Response](#get-response): a bad value is
rejected with `400` (`invalid_value`), and a valid value does not change the list. Other query
parameters are ignored. The query is checked before the lookup, so an invalid value
is answered `400` even when the response ID is unknown.

### Example Request

```bash
curl "http://localhost:30000/v1/responses/resp_abc123def456/input_items?limit=50&order=asc"
```

### Response

```json
{
  "object": "list",
  "data": [
    {
      "id": "msg_abc123",
      "type": "message",
      "role": "user",
      "content": [{"type": "input_text", "text": "Hello!"}]
    }
  ],
  "first_id": "msg_abc123",
  "last_id": "msg_abc123",
  "has_more": false
}
```

`has_more` is `true` when stored items follow the page. To walk the whole list, pass
each page's `last_id` as the next request's `after` until `has_more` is `false`. An
`after` ID the list does not hold starts the page at the first item in the chosen order;
an `after` naming the last item in that order returns an empty page with `has_more: false`
and `first_id`/`last_id` null.

An item stored without an ID — or with an empty one — is listed under a `msg_` ID
derived from the response ID and the item's position. The derived ID is the same on
every read, so a page's `last_id` works as the next request's `after` even when it
names an item stored without one.

An unknown ID — or another tenant's response — returns `404` with code `not_found`.

---

## Conversation Management

Conversations provide persistent storage for multi-turn interactions, enabling chat history to be maintained across multiple requests.

When a request names a `conversation`, the conversation's stored items are replayed into
the model's prompt ahead of the request's own input, in the order they were stored. The
replay is bounded: only the newest 100 stored items are sent. Older items stay stored and
listable but do not reach the model; to keep context from older turns in play, repeat it
in the request's `input`.

A conversation holding exactly 100 items replays whole; a longer one is cut, and the cut
can land inside a turn. The replayed window then begins at its first turn boundary: the
first `user`, `developer`, or `system` message (an `agent_message` counts as one) or,
when the window holds no such message, the first tool call whose output is also in the
window, together with the reasoning items immediately before that call. The tail of the
turn the cut split is not replayed, and neither is a tool output whose call fell before
the window, so a cut never leaves the prompt opening with a tool result whose call is
missing. An `additional_tools` item that fell before the turn boundary is still
replayed, ahead of the boundary, so inline tool declarations survive the cut (see
[Input Formats](#input-formats)).

Within the window, a message a response wrote is replayed without the content parts the
serving pipeline never carried, while an item the client added itself keeps every part;
see [Input Formats](#input-formats).

Each stored item replays under its own
[tenant scope](../../concepts/data/chat-history.md#tenant-scope): an item of another
tenant is not replayed. It still counts toward the 100-item window — an older item does
not take its place. A tool call and its output replay together or not at all: when the
caller may not see one of the two, the other is left out with it. A call with several
stored outputs is left out only when the caller may see none of them, and a call that
no stored output answers stays, since the request's own `input` may bring its output.

The conversation endpoints report errors in the gateway envelope
(`{"error": {"message", "type", "param", "code"}}`, see [Error Format](#error-format)).
An unknown conversation or item answers `404` with code `not_found`. The one exception
is [Delete Conversation Item](#delete-conversation-item), which answers `200`, not
`404`, for an item that is not in the conversation.

A request body that is not a JSON object — on
[Create Conversation](#create-conversation), [Update Conversation](#update-conversation),
or [Create Conversation Items](#create-conversation-items) — is refused with `400`
`invalid_type` before any field is read.

A field that breaks a validation rule answers `400` under that rule's own `code`, with
`param` naming the field: see the `metadata` bounds under
[Create Conversation](#create-conversation) and
[Update Conversation](#update-conversation), and a message item's `role`, `status`, and
`content` rules under [Create Conversation Items](#create-conversation-items).

Three more `400` rejections carry their own `code`: under
[Create Conversation Items](#create-conversation-items), `item_already_in_conversation`
for an item the conversation already holds (`param` is `items`) and
`string_above_max_length` for an item `id` over 64 bytes (`param` is `items[].id`; the
`items` of [Create Conversation](#create-conversation) are refused the same way); under
[Get Conversation Item](#get-conversation-item), `invalid_value` for a bad
`include` value (`param` names the offending entry, such as `include[0]`).

A request refused without a rule of its own — such as a missing or invalid `items`
field, a batch over 20 items, an unsupported item type, or a message without a `role` —
answers `400` with the generic code `invalid_request`.

A repeated key in the body of [Create Conversation](#create-conversation),
[Update Conversation](#update-conversation), or
[Create Conversation Items](#create-conversation-items) — among the body's own keys or
at any depth below them — is refused the same way a repeated key in a Responses `input`
item is: `400` with code `json_parse_error`, the message naming the duplicate key (see
[Error Format](#error-format)). `param` is the path of the object carrying the repeat
(`items[0]`, `items[0].content[0]`); it is `null` when one of the body's own keys repeats.
The keys inside the body's top-level `metadata` object are not held to this rule: a key
repeated there keeps its last value.

A conversation is scoped to the tenant that created it: on every route below, and as
the `conversation` of a new response, another tenant's conversation ID answers `404`,
the same as an unknown ID (see
[Tenant Scope](../../concepts/data/chat-history.md#tenant-scope)).

Each of the conversation's items is also scoped to its own tenant:
[List Conversation Items](#list-conversation-items) and
[Get Conversation Item](#get-conversation-item) serve an item only to a caller its
tenant allows, and the replay above leaves other tenants' items out of the prompt.
[Delete Conversation Item](#delete-conversation-item) alone is governed by the
conversation: it removes a linked item whatever tenant the item records.

### Create Conversation

```
POST /v1/conversations
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `items` | array | No | Initial items to store in the new conversation (max 20), under the rules of [Create Conversation Items](#create-conversation-items) |
| `metadata` | object | No | Custom metadata: at most 16 pairs, keys up to 64 characters, every value a string of at most 512 characters |

`items`, when present, is stored into the new conversation the same way
[Create Conversation Items](#create-conversation-items) stores a batch: the same 20-item
and 64-byte-ID bounds, supported item types, `message` field rules, refusals, and
`warnings` apply, and the stored items read back exactly as they would from a
conversation created empty and given the same items. A `null` `items` field is treated
as absent. The one refusal that cannot occur here is `item_already_in_conversation`:
the new conversation holds nothing yet.

The whole batch is validated — including resolving every `item_reference` against the
item store — before the conversation is created, so a refused request creates no
conversation and stores no items. When the writes themselves fail after that point — a
storage fault, an item `id` another tenant's write claimed since validation, or a
referenced item the batch's own writes evicted from a full
[in-memory backend](../../concepts/data/chat-history.md#memory-backend) — the
just-created conversation is deleted and the error returned; items the batch had
already written stay stored, but in no conversation.

`metadata` is held to the same bounds, and refused with the same errors, as a Responses
request's `metadata`. Each refusal answers `400` with `param` set to `metadata`: a
17th pair with code `object_above_max_properties`, a key or string value over its
length bound with `string_above_max_length`, and a value that is not a string with
`invalid_type`, the message naming the key and the type sent (for a key `k`:
`Invalid type for 'metadata.k': expected a string, but got an object instead.`). A
`metadata` field that is itself not an object is refused with `invalid_type` under
the same `param`.

### Example Request

```bash
curl http://localhost:30000/v1/conversations \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "Hello"}]
      }
    ],
    "metadata": {
      "project": "customer-support",
      "user_id": "user_123"
    }
  }'
```

### Response

Returns the conversation object — not an item list — whether or not the request carried
`items`; the stored items are read back through
[List Conversation Items](#list-conversation-items). When the batch stores item types SMG
does not implement yet, the response adds the same `warnings` entry as
[Create Conversation Items](#create-conversation-items).

```json
{
  "id": "conv_abc123def456",
  "object": "conversation",
  "created_at": 1705312345,
  "metadata": {
    "project": "customer-support",
    "user_id": "user_123"
  }
}
```

---

### Get Conversation

```
GET /v1/conversations/{conversation_id}
```

### Example Request

```bash
curl http://localhost:30000/v1/conversations/conv_abc123def456
```

### Response

```json
{
  "id": "conv_abc123def456",
  "object": "conversation",
  "created_at": 1705312345,
  "metadata": {
    "project": "customer-support"
  }
}
```

---

### Update Conversation

Update conversation metadata. Uses merge semantics — set a key to `null` to delete it.

```
POST /v1/conversations/{conversation_id}
```

### Request Body

| Field | Type | Description |
|-------|------|-------------|
| `metadata` | object | Metadata to merge (null values delete keys) |

The patch's pairs are held to the key and value rules of
[Create Conversation](#create-conversation) (keys up to 64 characters, every value a
string of at most 512 characters), and a pair outside them is refused under the same
codes. A pair with a `null` value removes its key and is held to neither rule. The
rules are read on the patch's own pairs only, so a stored pair outside them does not
block a patch that leaves it alone.

The 16-pair bound (`object_above_max_properties`) is read on the merged object: a
patch may replace the values of a full object but not grow it past 16 pairs. A
`metadata` field that is itself not an object is refused with `invalid_type`, as on
create. A refused patch leaves the stored metadata unchanged.

### Example Request

```bash
curl http://localhost:30000/v1/conversations/conv_abc123def456 \
  -H "Content-Type: application/json" \
  -d '{
    "metadata": {
      "status": "resolved",
      "project": null
    }
  }'
```

### Response

Returns the updated conversation object.

---

### Delete Conversation

```
DELETE /v1/conversations/{conversation_id}
```

### Example Request

```bash
curl -X DELETE http://localhost:30000/v1/conversations/conv_abc123def456
```

### Response

```json
{
  "id": "conv_abc123def456",
  "object": "conversation.deleted",
  "deleted": true
}
```

---

### List Conversation Items

```
GET /v1/conversations/{conversation_id}/items
```

### Query Parameters

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `limit` | integer | 100 | Items per page, at most 100 |
| `order` | string | `desc` | Sort order: `asc` or `desc` |
| `after` | string | - | Cursor for pagination |

A `limit` above 100 is accepted but capped: the page holds at most 100 items, and its
`has_more` and `last_id` continue pagination as from any full page. A `limit` of `0`
returns an empty page whose `has_more` reports whether a stored item follows it.

### Example Request

```bash
curl "http://localhost:30000/v1/conversations/conv_abc123/items?limit=20&order=asc"
```

### Response

```json
{
  "object": "list",
  "data": [
    {
      "id": "msg_abc123",
      "type": "message",
      "role": "user",
      "content": [{"type": "input_text", "text": "Hello"}],
      "status": "completed",
      "created_at": 1705312345
    },
    {
      "id": "msg_def456",
      "type": "message",
      "role": "assistant",
      "content": [{"type": "output_text", "text": "Hi there!"}],
      "status": "completed",
      "created_at": 1705312346
    }
  ],
  "has_more": false,
  "first_id": "msg_abc123",
  "last_id": "msg_def456"
}
```

Apart from retention expiry on the Redis backend (below), `has_more` is `true` only
when a stored item follows the page. The page that holds the list's last items returns
`has_more: false` even when it holds exactly `limit` items, so pagination ends without
an extra request for an empty page. To walk the whole list, pass each page's
`last_id` as the next request's `after` until `has_more` is `false`.

The list serves only the items the caller may see (see
[Tenant Scope](../../concepts/data/chat-history.md#tenant-scope)): a linked item of
another tenant is skipped as if it were not linked, and the page is filled from the
items that remain, so `first_id`, `last_id`, and `has_more` describe the returned
`data`.

On the Redis backend, an item expired by retention (`--redis-retention-days`) is
likewise never listed and does not count toward the page's `limit`: the read continues
past expired entries to fill the page from the items still retained.

The one exception is a run of 32 or more consecutive expired items, which can end the
read as if the list were complete. An `order=asc` list of a conversation whose oldest
items have expired can therefore return a short or empty page with `has_more: false`
even though newer items remain.

The default `desc` order never skips retained items, since retention expires the
oldest items first. A full `desc` page can still answer `has_more: true` when every
item after it has expired; the next request then returns an empty page with
`has_more: false`.

Once the conversation record itself has expired, the route answers `404` as for an
unknown conversation. See
[Retention and Item Listing](../../concepts/data/chat-history.md#retention-and-item-listing).

---

### Create Conversation Items

Add items to a conversation. Maximum 20 items per request.

```
POST /v1/conversations/{conversation_id}/items
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `items` | array | Yes | Array of items to add (max 20) |

### Supported Item Types

These item types are fully supported:

- `message` - A conversation message (requires `role`; see the field rules below); an item without `type` is a message
- `reasoning` - Model reasoning content
- `mcp_list_tools` - MCP tool listing
- `mcp_call` - MCP tool invocation
- `item_reference` - Reference to an existing item by `id`; an unknown ID — or another tenant's item — returns `404`

These types are stored, but the response adds a `warnings` entry because SMG does not
implement them yet: `function_call`, `function_call_output`, `file_search_call`,
`computer_call`, `computer_call_output`, `web_search_call`, `image_generation_call`,
`code_interpreter_call`, `local_shell_call`, `local_shell_call_output`,
`mcp_approval_request`, `mcp_approval_response`, `custom_tool_call`, and
`custom_tool_call_output`. Any other type is rejected with `400`.

A `message` item's `role`, `status`, and `content` are validated before any item in the
request is stored:

- `role` is required. A missing or `null` role is rejected with `400` `invalid_request`
  (`Message items require 'role' field`); a role of another type (a number, an object)
  is rejected with `invalid_type` on `items[].role`. A string other than `assistant`,
  `system`, `developer`, or `user` — the set a Responses input message's `role` is held
  to — is rejected with `invalid_value` on `items[].role`.
- `status`, when present and not `null`, must be `in_progress`, `completed`, or
  `incomplete`; any other value — even one that is not a string — is rejected with
  `invalid_value` on `items[].status`. An omitted or `null` status is stored as
  `completed`.
- `content`, when present, must be a string or an array of the content parts a Responses
  input message takes (`input_text`, `output_text`, `input_image`, `input_file`,
  `refusal`); any other type is rejected with `invalid_type` on `items[].content`. Each
  part of an array is validated individually: a part with an unknown `type` is rejected
  with `invalid_value`, one missing a required field with `missing_required_parameter`,
  and one of the wrong shape with `invalid_type`, `param` naming the offending part or
  field (`items[].content[0]`, `items[].content[0].type`).

These checks apply to `message` items only; items of other types are not held to them.
They run only on items the request itself stores: an item whose explicit `id` names an
already-stored record reuses that record as-is (see below), without its body being
re-validated.

An item whose `id` is already in the conversation is rejected with:

```json
{
  "error": {
    "message": "Item already in conversation",
    "type": "invalid_request_error",
    "param": "items",
    "code": "item_already_in_conversation"
  }
}
```

An item submitted with an explicit `id` that already names a stored item the caller may
see — its own, or one stored without a tenant — reuses that stored item as-is. An ID that
belongs to another tenant's item is rejected with `400` (`Item id '...' cannot be used`),
neither serving nor overwriting it (see
[Tenant Scope](../../concepts/data/chat-history.md#tenant-scope)).

A supplied item `id` — an item's own or an `item_reference`'s — may be at most 64 bytes;
a longer one is rejected with `400` (`string_above_max_length` on `items[].id`) before
any item of the request is stored.

### Example Request

```bash
curl http://localhost:30000/v1/conversations/conv_abc123/items \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "What is 2+2?"}]
      },
      {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "2+2 equals 4."}]
      }
    ]
  }'
```

### Response

```json
{
  "object": "list",
  "data": [
    {
      "id": "msg_abc123",
      "type": "message",
      "role": "user",
      "content": [{"type": "input_text", "text": "What is 2+2?"}],
      "status": "completed"
    },
    {
      "id": "msg_def456",
      "type": "message",
      "role": "assistant",
      "content": [{"type": "output_text", "text": "2+2 equals 4."}],
      "status": "completed"
    }
  ],
  "first_id": "msg_abc123",
  "last_id": "msg_def456",
  "has_more": false
}
```

---

### Get Conversation Item

```
GET /v1/conversations/{conversation_id}/items/{item_id}
```

An optional `include` query parameter (repeatable, also accepted as `include[]`) must name
includable fields: `code_interpreter_call.outputs`, `computer_call_output.output.image_url`,
`file_search_call.results`, `message.input_image.image_url`, `message.output_text.logprobs`,
`reasoning.encrypted_content`, `web_search_call.action.sources`, or `web_search_call.results`.
Any other value is rejected with `400` (`invalid_value`); a valid one is accepted but does
not change the returned item.

### Example Request

```bash
curl http://localhost:30000/v1/conversations/conv_abc123/items/msg_abc123
```

### Response

Returns the item object. An item that exists but is not in this conversation returns
`404`, and a linked item of another tenant returns the same `404`, so a get tells a
caller nothing about another tenant's items (see
[Tenant Scope](../../concepts/data/chat-history.md#tenant-scope)).

---

### Delete Conversation Item

Remove an item from a conversation. This performs a soft delete — the item may still exist if referenced by other conversations.

```
DELETE /v1/conversations/{conversation_id}/items/{item_id}
```

### Example Request

```bash
curl -X DELETE http://localhost:30000/v1/conversations/conv_abc123/items/msg_abc123
```

### Response

Returns the conversation object. An item that is not in the conversation, including an
unknown item ID, is ignored: the request answers `200`, not `404`. An unknown
conversation still answers `404`.

Removal is governed by the conversation alone: it removes a linked item whatever tenant
the item records, including one the caller could not list or get (see
[Tenant Scope](../../concepts/data/chat-history.md#tenant-scope)).

---

## Examples

### Simple Agentic Workflow

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:30000/v1",
    api_key="your-api-key"
)

# Create a response with MCP tools
response = client.responses.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    input="Search for the weather in San Francisco and summarize it",
    tools=[
        {
            "type": "mcp",
            "server_url": "http://localhost:8080/mcp",
            "server_label": "weather-service"
        }
    ],
    tool_choice="auto"
)

# The response includes tool calls and final answer
for output in response.output:
    if output.type == "mcp_call":
        print(f"Tool called: {output.name} ({output.status})")
        print(f"Result: {output.output}")
    elif output.type == "message":
        for content in output.content:
            if content.type == "output_text":
                print(f"Answer: {content.text}")
```

### Multi-turn Conversation with Tools

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:30000/v1",
    api_key="your-api-key"
)

# Create a conversation
conversation = client.conversations.create(
    metadata={"session": "support-123"}
)

# First turn
response1 = client.responses.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    input="I need help with my order #12345",
    conversation=conversation.id,
    tools=[
        {
            "type": "mcp",
            "server_url": "http://localhost:8080/mcp",
            "server_label": "order-service"
        }
    ]
)
print(f"First response: {response1.id}")

# Second turn - continues the conversation
response2 = client.responses.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    input="Can you also check if there are any discounts available?",
    conversation=conversation.id,
    tools=[
        {
            "type": "mcp",
            "server_url": "http://localhost:8080/mcp",
            "server_label": "order-service"
        }
    ]
)
print(f"Second response: {response2.id}")

# List conversation history (tool items have no role)
items = client.conversations.items.list(conversation.id)
for item in items.data:
    print(item.type, getattr(item, "role", None))
```

### Streaming Response Handling

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:30000/v1",
    api_key="your-api-key"
)

# Stream a response
with client.responses.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    input="Explain quantum computing",
    stream=True
) as stream:
    for event in stream:
        if event.type == "response.output_text.delta":
            print(event.delta, end="", flush=True)
        elif event.type == "response.mcp_call.in_progress":
            print(f"\n[Calling tool: {event.item_id}]")
        elif event.type == "response.completed":
            print(f"\n\nTokens used: {event.response.usage.total_tokens}")
        elif event.type in ("response.incomplete", "response.failed"):
            print(f"\n\nStopped: {event.response.status}")
```

### Using Previous Response ID

A request naming a `previous_response_id` replays the chain of stored responses ending
at it, oldest first — each response as its input items followed by its output items —
ahead of the request's own input. The replay is bounded: at most the newest 100 stored
responses of the chain are sent. Older responses stay stored and retrievable but do not
reach the model; to keep context from older turns in play, repeat it in the request's
`input`.

On the [WebSocket transport](#websocket-transport), `previous_response_id` instead
reads the connection's own history.

```python
# Alternative to conversations - chain responses directly
response1 = client.responses.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    input="What are the main programming paradigms?",
    store=True
)

# Continue from previous response
response2 = client.responses.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    input="Can you elaborate on functional programming?",
    previous_response_id=response1.id,
    store=True
)
```

A chained turn does not have to add a message: after a response ends in `function_call`
items, the next request's `input` can be only their `function_call_output` items (see
[Input Formats](#input-formats)).

---

## Error Responses

### Error Format

Errors that SMG generates use the gateway envelope, with the public API's error type as `type`
(`invalid_request_error` for a 4xx, the detail in `code`; `permission_error` for a 403;
`rate_limit_error` for a 429; `server_error` for a 5xx) and the code repeated in the
`X-SMG-Error-Code` header:

```json
{
  "error": {
    "type": "invalid_request_error",
    "code": "conversation_not_found",
    "message": "Conversation 'conv_abc123' not found. Please create the conversation first using the conversations API.",
    "param": null
  }
}
```

Request parsing and validation failures use the same envelope without the header. Their
`code` names the failure: `invalid_json` for a syntax error, a schema code such as
`unknown_parameter` or `invalid_type` for a body that does not match the request type, a
bound code such as `integer_above_max_value` for a field outside its range, or the
violated rule's own code such as `invalid_conversation_id`. `param` names the offending
field when one is known. See [Error Responses](openai.md#error-responses) for the full
vocabulary.

A repeated key inside an `input` item is refused rather than resolved to the last
value: `400` with code `json_parse_error`. The rule holds among the item's own keys and
at any depth below them, in typed objects and free-form maps (such as a
`local_shell_call`'s `env`) alike.
`param` is the path of the object carrying the repeat (`input[0]` when one of the
item's own keys repeats, `input[0].content[0]` when a content part's does), and the
message names the duplicate key after that path, ending with the line and column of the
repeat in the body:

```json
{
  "error": {
    "type": "invalid_request_error",
    "code": "json_parse_error",
    "message": "Invalid JSON data: Failed to deserialize the JSON body into the target type: input[0].content[0]: duplicate field `text` at line 1 column 86",
    "param": "input[0].content[0]"
  }
}
```

The keys inside the request's top-level `metadata` object are not held to this rule: a
key repeated there keeps its last value. The same refusal covers the conversation
endpoints' request bodies; see [Conversation Management](#conversation-management).

### Common Errors

| HTTP Status | `code` | Description |
|-------------|--------|-------------|
| 400 | The failure's code (see [Error Format](#error-format)) | Malformed request or validation failure: `invalid_json`, a schema or bound code (`unknown_parameter`, `invalid_type`, `integer_above_max_value`, ...), the violated rule's code (`invalid_conversation_id`, `mutually_exclusive_parameters`, ...), or `json_parse_error` when the body fails to parse for a reason outside those codes, such as a key repeated inside an `input` item or a conversation body |
| 400 | `unsupported_content_part` | gRPC: an unsupported content part (`input_file`, `input_image` without `image_url`, `input_image` in a `developer` message, or `refusal` in a `function_call_output` with a non-empty `call_id`); gRPC and HTTP workers: an `agent_message` carrying an `encrypted_content` part; see [Input Formats](#input-formats) |
| 400 | `convert_request_failed` | gRPC: an input item kind the chat pipeline does not carry, such as a `computer_call`; or, on a model under the OpenAI or DeepSeek vendor contract, a `function_call_output` whose non-empty `call_id` answers no call of the assistant turn right before it; see [Input Formats](#input-formats) |
| 400 | `response_already_completed`, `response_already_failed`, `cancellation_not_supported` | Cancel refused; see [Cancel Response](#cancel-response) |
| 400 | `invalid_query_parameter` | A query value the stored-response read routes do not accept, the message naming the parameter: `stream` on [Get Response](#get-response), `limit` or `order` on [List Response Input Items](#list-response-input-items) |
| 400 | `invalid_value` | A bad `include` query value on [Get Response](#get-response), [List Response Input Items](#list-response-input-items), or [Get Conversation Item](#get-conversation-item); `param` names the offending entry, such as `include[0]` |
| 401 | — | Invalid or missing API key (empty body) |
| 404 | `model_not_found` | No worker serves the model |
| 404 | `conversation_not_found` | The `conversation` does not exist, or belongs to another tenant |
| 404 | `previous_response_not_found` | `previous_response_id` is not in SMG's storage, or is another tenant's response |
| 404 | `not_found` | Unknown or another tenant's ID: a response on get, delete, or input items, or a conversation or item on the conversation routes |
| 404 | `response_not_found` | Unknown or another tenant's response ID on cancel |
| 424 | `connect_mcp_server_failed` | A declared MCP server could not be reached |
| 429 | `admission_queue_full`, `scheduler_queue_full` | Admission control; see [Rate Limiting](openai.md#rate-limiting) |
| 429 | `background_responses_limit_reached` | The gateway already runs `--max-background-responses` background responses; see [Background Mode](#background-mode) |
| 500 | `load_previous_response_chain_failed`, `check_conversation_failed`, `storage_error` | A failure the history store itself answered: a refused statement, a record that cannot be decoded, an invalid chain. Retrying does not help |
| 503 | `storage_unavailable` | The history store is down or did not answer within its per-call bound (`--postgres-op-timeout-secs` / `--redis-op-timeout-secs` / `--oracle-op-timeout-secs`, default 5 seconds); retry once the store answers again. See [Store Failures While Serving](../../concepts/data/chat-history.md#store-failures-while-serving) |
| 503 | `no_available_workers` | No healthy workers available |

### Validation Errors

```json
{
  "error": {
    "message": "conversation: Invalid 'conversation': 'invalid-id'. Expected an ID that begins with 'conv_'.",
    "type": "invalid_request_error",
    "param": "conversation",
    "code": "invalid_conversation_id"
  }
}
```

```json
{
  "error": {
    "message": "__all__: Mutually exclusive parameters. Ensure you are only providing one of: 'previous_response_id' or 'conversation'.",
    "type": "invalid_request_error",
    "param": null,
    "code": "mutually_exclusive_parameters"
  }
}
```

---

## SGLang Extensions

The Responses API includes additional sampling parameters specific to SGLang:

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `top_k` | integer | -1 | Top-k sampling (-1 = disabled) |
| `min_p` | number | 0.0 | Min-p sampling threshold |
| `repetition_penalty` | number | 1.0 | Repetition penalty (1.0 = disabled) |
| `frequency_penalty` | number | - | OpenAI-compatible frequency penalty |
| `presence_penalty` | number | - | OpenAI-compatible presence penalty |
| `stop` | string/array | - | Stop sequences |

Where they take effect:

- **HTTP workers** receive them with the request.
- **gpt-oss (Harmony) models on gRPC**: all six fields are passed to the engine on every
  model turn of the tool loop. Where the serving engine cannot match strings, SMG matches
  `stop` sequences itself, so a `stop` takes effect on every backend except MLX, where a
  request with string `stop` sequences gets a `400` (see
  [gRPC Workers](../../getting-started/grpc-workers.md)).
- **Other models on gRPC**: all six fields are passed to the engine on every model turn
  of the tool loop; which of them affect sampling is up to the serving engine. `top_k`,
  `min_p`, and `repetition_penalty` sent at their default values (`-1`, `0.0`, and `1.0`
  respectively) count as unset, the same as omitting them: the model's own sampling
  defaults apply. A matched `stop` sequence ends generation and is trimmed from the
  output, as on Chat Completions.

On gpt-oss (Harmony) models on gRPC, the first `stop` match ends the model turn:
everything generated past the match, tool calls included, is dropped, and the matched
sequence is trimmed from the output.
A `stop` can match inside the model's reasoning, ending the turn before any message, so
the response may carry a `reasoning` item and no `message`. A turn ended by `stop`
completes normally: `"status": "completed"` with no `incomplete_details`.

Example:

```json
{
  "model": "meta-llama/Llama-3.1-8B-Instruct",
  "input": "Write a story",
  "top_k": 50,
  "min_p": 0.05,
  "repetition_penalty": 1.1
}
```

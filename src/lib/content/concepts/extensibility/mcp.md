---
title: Model Context Protocol (MCP)
---

# Model Context Protocol (MCP)

The Model Context Protocol (MCP) gives models access to external tools such as search, databases, and internal APIs through a standard interface. SMG acts as the MCP client: it connects to MCP servers, offers their tools to the model as function tools, runs the calls the model makes, and feeds the results back until the model answers. The model never connects to an MCP server and never sees its credentials.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-tools: Gateway-Side Tool Loop

SMG runs each MCP call and feeds the results back, so the client gets the final answer plus a record of every call.

</div>

<div class="card" markdown>

### :material-shield-check: Credential Isolation

Server tokens and headers stay in the config file or the request. The model only sees tool names, descriptions, schemas, and results.

</div>

<div class="card" markdown>

### :material-timer-sand: Bounded Execution

Every call has a deadline, an interrupted call is re-run only when its tool is marked read-only or idempotent, and each request has a tool-call budget.

</div>

<div class="card" markdown>

### :material-server-network: Static and Dynamic Servers

Connect servers from a config file at startup, or per request by URL over a pooled connection.

</div>

</div>

---

## Where MCP Runs

SMG runs the MCP tool loop on these paths:

| API | Backend | How a request opts in |
|-----|---------|------------------------|
| Responses (`POST /v1/responses`) | gRPC or ZMQ workers (not with `--epd-disaggregation`), including gpt-oss (Harmony) models | An `mcp` tool, or a built-in tool that is routed to MCP |
| Responses (`POST /v1/responses`) | OpenAI-compatible provider (`--backend openai`, or an external worker in IGW mode, which SMG routes by model name) | Same as above |
| Messages (`POST /v1/messages`) | Anthropic provider (`--backend anthropic`, or an external worker in IGW mode whose discovered models are named `claude-*`) | The `X-SMG-MCP: enabled` header plus `mcp_servers` and `mcp_toolset` tools (see [MCP in the Messages API](#mcp-in-the-messages-api)) |

No other path runs MCP tools. Chat Completions has no MCP loop, SMG forwards `/v1/responses` requests to HTTP workers with their `mcp` tools left in place, and on gRPC workers the Messages API ignores `mcp_toolset` tools.

---

## How It Works

1. **Resolve servers.** An `mcp` tool with only a `server_label` refers to a static server from the config file. An `mcp` tool with a `server_url` opens (or reuses) a pooled connection to a dynamic server. A built-in tool such as `web_search_preview` adds the static server configured for it.
2. **Expose tools.** SMG adds each server's tools to the model request as function tools, after `allowed_tools` filtering, aliases, and name de-duplication. The order is stable across identical requests as long as the servers' listings stay the same: servers appear in the order the request names their `mcp` tools, followed by any servers added for [built-in tools](#built-in-tools-and-response-formats); within each server, tools appear in the order the server listed them. A server's `mcp_list_tools` item lists its tools in that same order. Two `mcp` tools that name the same `server_url` bind one server under two labels; see [One Server Under Two Labels](#one-server-under-two-labels).
3. **Generate.** The model runs, and SMG parses its tool calls.
4. **Execute.** Calls to MCP tools pass the [approval](#approval) check and run on their server under the [per-call timeout](#per-call-timeout). On gRPC workers and the OpenAI-compatible provider, calls to the client's own function tools go back to the client (see [Client Function Tools](#client-function-tools)).
5. **Loop.** SMG appends the calls and their results to the conversation and calls the model again, until the model answers without tool calls, until it asks for one of the client's own function tools (on gRPC workers and the OpenAI-compatible provider), or until a [limit](#tool-loop-limits) stops the loop. A turn that asks for several tools runs them all before the model is called again; on a streamed request to an OpenAI-compatible provider, SMG runs each call as the upstream closes it and reads the rest of the turn from the same upstream stream (see [Streamed Turns on the OpenAI-compatible Provider](#streamed-turns-on-the-openai-compatible-provider)).
6. **Respond.** In the Responses API, `mcp_list_tools` and `mcp_call` items (or hosted-tool items such as `web_search_call`) come before the model's answer in `output`. In the Messages API, the model's calls appear as `mcp_tool_use` and `mcp_tool_result` blocks.

On gRPC workers, a follow-up Responses request can send a previous response's MCP items back in `input`. A stored `mcp_call` replays to the model as the assistant's tool call and, if it ran, its result or error; stored `mcp_list_tools` and `mcp_approval_request` items are accepted and skipped. An `mcp_approval_response` item is the only MCP item `input` rejects: the request fails with `Unsupported input item type`.

---

## Servers and Transports

### Transports

| `protocol` | Servers | Connection |
|------------|---------|------------|
| `stdio` | Static only | SMG starts `command` with `args` as a child process and speaks MCP over its stdin and stdout. The process inherits SMG's environment plus `envs`, and its stderr goes to SMG's stderr. |
| `streamable` | Static and dynamic | Streamable HTTP to `url`. `token` is sent as `Authorization: Bearer <token>`, `headers` are added to every request, and the TCP connect timeout is 10 seconds. Redirects are followed only inside the origin of `url` (see [Redirects](#redirects)), and responses must arrive uncompressed (see [Content Codings](#content-codings)). |
| `sse` | None | The legacy HTTP+SSE transport is not supported. A server configured with it fails to connect with `the SSE client transport was removed in rmcp 1.7; use 'protocol: streamable' instead`. |

!!! warning "Dynamic URLs that contain `/sse`"
    SMG treats a request's `server_url` (or a Messages API server `url`) that contains `/sse` as a legacy SSE endpoint, so the connection fails. Point requests at the server's Streamable HTTP endpoint. Only `http://` and `https://` URLs are accepted; SMG skips any other scheme.

#### Redirects

A streamable connection, static or dynamic, follows an HTTP redirect only inside the origin of the server entry's URL: the same scheme, host, and port, where an omitted port counts as the scheme's default, so `http://host` and `http://host:80` are one origin. At most 10 hops are followed; a longer chain fails with `too many redirects`.

A redirect to any other origin fails the connection with `a redirect outside the origin of the server entry is not followed`, and the entry's `token` and `headers` are never sent to the redirect's target.

#### Content Codings

Every request to a streamable server, static or dynamic, is sent with `Accept-Encoding: identity`: SMG asks for responses in the clear because it cannot decode compressed ones. A server that honors the header answers uncompressed, and the connection works as usual.

A server — or a proxy or CDN in front of it — that compresses responses regardless of what the request accepts breaks every exchange with that server: a gzip (or otherwise coded) body cannot be parsed as a protocol message, so connecting, tool listings, and calls all fail. Configure the server and any intermediary to honor `Accept-Encoding`, or to send MCP responses uncompressed.

The header is a default: an `Accept-Encoding` entry in a server's `headers` (or a dynamic request's `headers`) replaces it. Overriding it does not make compressed responses readable — SMG still cannot decode them — so leave `Accept-Encoding` out of `headers`.

### Static Servers

Static servers are declared under `servers` in the [configuration file](#configuration-reference).

- **Registration.** SMG registers each server in the background after the gateway starts, with up to 100 connection attempts. The log shows `Successfully connected and registered MCP server: <name>` once a server is ready. The gateway keeps serving while registration runs, and also when it fails; see `required` in the [server fields](#servers-fields).
- **Referencing.** A Responses request uses a static server by setting `server_label` to the server's `name` and leaving out `server_url`. Built-in tool routing only uses static servers.
- **Binding.** A label binds its server only once that server has connected; a later disconnect does not unbind it (see **Reconnection** below). A label under which no server has connected — a wrong name, a server still registering, or one whose registration failed — binds nothing: SMG drops that tool and logs `Ignoring MCP tool '<label>': no server_url and no connected MCP server of that name`. The logged label prints as sent only when it has the shape of a `server_label`, and as `unnamed` otherwise (see [Call Timeouts and Failures](#call-timeouts-and-failures)). The request runs with the servers that did bind; a request that names an `mcp` tool and binds no server at all fails with `424` and code `connect_mcp_server_failed` (see [Troubleshooting](#troubleshooting)).
- **Tool discovery.** SMG lists the server's tools when it connects and lists them again when the server sends a `tools/list_changed` (or resource or prompt list-changed) notification. There is no periodic refresh. Every listing is fetched page by page and runs under page, byte, and time bounds; see [Listing Bounds](#listing-bounds).
- **Listing logs.** Tool-listing log lines — `Discovered <n> tools from '<name>'` and the `Failed to list tools from '<name>'` warning — print the server's `name` when it is 1–64 characters of ASCII letters, digits, `.`, `-`, and `_`, so a dotted name like `docs.internal` appears as is; a name of any other shape, such as a URL or a token, appears as `unnamed`.
- **Refresh.** A successful refresh swaps the server's tools in place: SMG adds the new listing first and only then removes the tools the server no longer lists, along with the aliases that target them. A request never sees a gap: every tool that appears in both the old and the new listing stays available throughout the swap. An alias whose tool is still listed stays through the swap and serves the tool's refreshed definition. A tool is never callable without the `arg_mapping` its `tools` configuration sets: the mapping goes in with the tool, and an aliased tool's mapping stays on its alias. A refresh also clears a listing failure recorded at connect or reconnect (the `error` on the server's `mcp_list_tools` items), and clears it only after the tools are in, so a request that sees no listing error sees the tools. Prompts and resources are each replaced only when their own listing succeeds. A refresh that fails to list the tools changes nothing: SMG keeps the tools it already had for the server, logs a warning (`Failed to list tools from '<name>'`), and tries again on the server's next notification. A listing that runs past a [listing bound](#listing-bounds) fails the same way; one that does not end in time is abandoned at the time bound, so the refreshes queued behind it still run.
- **Alias retargeting.** An alias serves only the target a request listed it with. Registering the alias again with the same target — as its own server's connect, reconnect, or refresh does — keeps a running request's calls working. When the alias is registered with a different target — for example, by a connect, reconnect, or refresh of another server whose `tools` configuration sets the same `alias` — a running request's calls to it are refused rather than run on the new target: each fails with `Tool '<name>' is not in this session's exposed tool map`, carrying the `server_label` the request listed the alias under. A later request that lists the alias calls its new target.
- **Restarts.** When a Streamable HTTP server restarts and reports the old session as expired (HTTP 404), the client opens a new session on the next call.
- **Reconnection.** A dropped connection is rebuilt on use: when a call fails because the connection to the server dropped — including a stdio server whose process has exited — SMG starts reconnecting the server, with up to 5 attempts and exponential backoff (waits of 0.5, 1, 2, then 4 seconds between attempts). The reconnection runs on a background task of its own: the call that set it off waits for the server only as long as [its own deadline](#per-call-timeout) allows and fails if the server is not back in time, while the reconnection carries on for later calls. Each attempt also has a time limit — the per-call timeout, and never less than 120 seconds — so an attempt that never answers counts as a failed one and the next begins. The connection is rebuilt with the settings the server was registered with, and its tools are listed again on the new connection; for a stdio server, reconnecting starts a new `command` process. The server's tools stay available through the reconnect: the listing it already had remains in place until the new connection's listing replaces it (see **Refresh** above). A refresh whose listing came over the dropped connection never overwrites what the reconnect installs. Unlike a refresh, a reconnect whose new connection fails to list the tools does not keep the old ones: as at a first connect, the server is left with no tools and the failure is recorded (the `error` on its `mcp_list_tools` items) until a later listing succeeds. The interrupted call is re-issued on the new connection only when its tool is marked read-only or idempotent, and fails otherwise (see [Interrupted Calls](#interrupted-calls)). Calls that dropped during the same outage share one round of attempts: if the round fails, they all fail — each no later than its own deadline — and the next call starts a fresh round. A disconnect never removes a static server: once it is reachable again, the next call reconnects on its own; no gateway restart is needed.
- **Server logs.** A log message that a static server sends is written to SMG's log without its text. One `MCP server log message` line goes out at the level matching the server's — error for the server's `error` level, warning for `warning`, info for `notice` and `info` — naming the server and the message's size in bytes; a message at `critical`, `alert`, or `emergency` writes the error line with the server's own level added. The text can quote a tool call's arguments or output, so it appears only at debug: an `MCP server log text` line names the server and carries the logger, the server's level, the same byte count, and the first 8 KiB of the text. A message the server sends at its `debug` level gets no leveled line — only the text line, and nothing at all when debug logging is off. A server's cancellation and resource-update notifications are logged the same way: an info-level line names just the server, and a debug line carries the details — the cancelled request's id and reason, or the updated resource's URI — each also cut to the first 8 KiB.

### Dynamic Servers

A dynamic server comes from the request: `server_url` on a Responses `mcp` tool, or `url` in a Messages API `mcp_servers` entry.

- **Transport.** Only Streamable HTTP. Stdio is not available for dynamic servers.
- **Listing.** SMG lists the server's tools when the connection opens, page by page under the page, byte, and time [listing bounds](#listing-bounds). A listing that fails — bounded out or otherwise — does not unbind the server: the connection is left with no tools, and the failure is the `error` on the server's `mcp_list_tools` item. The failure is not permanent: a later request that reuses the connection lists again, and a successful listing clears it.
- **Listing logs.** The listing's log lines — `Discovered <n> tools from '<name>'` and the `Failed to list tools from '<name>'` warning — name the server by the request's name for it, printed as sent only when it has the shape of a `server_label` and as `unnamed` otherwise (see [Call Timeouts and Failures](#call-timeouts-and-failures)).
- **Pooling.** SMG keeps connections in a pool keyed by the URL plus a hash of the credentials (`authorization` and `headers`). A later request with the same URL and credentials reuses the connection and its tool list from the last successful listing, as long as the connection is still open. If its transport has closed — for example, the server closed it — the next such request removes the dead connection from the pool and connects anew.
- **Per-connection tool listings.** Each pooled connection keeps the tool listing it made with its own credentials, and a request's view of the server is the listing its own connection made: the tools the model sees are the ones that connection listed, and the request's calls run those entries on that same connection. A request never reads a listing that a connection to the same URL made with another caller's credentials.
- **Capacity.** The pool holds up to 100 connections. When it is full, opening a new connection evicts the least recently used one; reusing a pooled connection refreshes its place in the pool. Idle connections are not closed.
- **Eviction and tools.** A connection that leaves the pool takes its tool listing with it. A connection evicted while its tool listing is still running stores no tools when the listing ends: even a successful listing's tools are discarded instead of entering the gateway's records, and the request's reads and calls fail just as they do after an eviction that followed the listing. A request that reads its listing after its own connection was evicted gets an `mcp_list_tools` item that carries `Server not found: <name>` as its `error`, and none of the server's tools. A request that already read its listing keeps it, but its calls fail as long as the pool holds no connection under its URL and credentials (see [Call Timeouts and Failures](#call-timeouts-and-failures)): with `Server not found: <name>` while another caller's connection to the same URL stays pooled, or with `Tool '<tool>' not found on server '<name>'` once the URL's last connection has left the pool, taking the URL's tools out of the gateway's records. Another pooled connection to the same URL — for example, one opened under different credentials — is not affected: it keeps the listing it made, for its own callers. Removing a closed connection (see **Pooling** above) likewise takes its listing with it, and the connection opened in its place starts with a listing of its own.
- **Credential isolation.** Two different credentials for the same URL create two pooled connections, each with its own tool listing, and calls to that URL then fail closed. See [Ambiguous Pooled Connections](#ambiguous-pooled-connections).
- **Failures.** SMG skips a server it cannot connect to and logs a warning, `Failed to connect MCP server <origin>: <cause>`. The warning names the server only by its URL's origin — the scheme and host, plus the port when it is not the scheme's default — so the URL's user info, path, query, and fragment (anywhere a caller may have put a credential) stay out of the log. The cause comes from the failure's type, never from quoting the server's answer: an HTTP status such as `HTTP 401` or `HTTP 404`; `the TLS handshake failed` or `its certificate was refused`; `the host was not found`; `timed out`; the reason a [redirect](#redirects) was refused, such as `too many redirects`; `no answer: <kind>` for another socket error, such as a refused connection; `JSON-RPC error <code>` for an error answer; or `an unexpected answer`, `the request failed`, or `no MCP handshake` when nothing more specific is known. A URL that SMG treats as a legacy SSE endpoint fails with the [SSE transport error](#transports) as the cause; that error names the server by the request's name for it, printed as sent only when it has the shape of a `server_label` and as `unnamed` otherwise (see [Call Timeouts and Failures](#call-timeouts-and-failures)).
- **Rejected URLs.** A `server_url` that does not start with `http://` or `https://` is skipped before any connection attempt, with `Ignoring an MCP server_url that does not start with http:// or https://` — a warning that carries no part of the URL. One that does not parse is skipped with a warning that states the parse reason, never the URL, such as `Ignoring malformed MCP server_url: invalid port number`.
- **Failed requests.** On every Responses [path that runs MCP](#where-mcp-runs) — gRPC and ZMQ workers, and the OpenAI-compatible provider — a request that names an `mcp` tool and binds no server at all fails with `424` and code `connect_mcp_server_failed` before anything is sent to the model, whether the request streams or not. Built-in tools without MCP routing are not refused; they pass through to the model. A Messages request fails with `502` and code `mcp_connection_failed` when none of its `mcp_servers` could be connected.

### One Server Under Two Labels

Two or more of a request's `mcp` entries can name the same `server_url` under different labels. Each entry binds the server under its own label with its own `allowed_tools`, and entries with the same `authorization` and `headers` share one pooled connection and read [its tool listing](#dynamic-servers). A static server cannot be bound twice, because it is referenced by its name alone.

- **One `mcp_list_tools` item per label.** The response lists the server once per label. Each item carries only the tools that label's `allowed_tools` admits; an entry without `allowed_tools` lists every tool the server exposes.
- **The model sees the union.** Each tool the server exposes goes to the model once — not once per label — when at least one of the entries admits it, and an entry without `allowed_tools` admits them all.
- **Calls carry the first admitting label.** The `server_label` on a tool's `mcp_call` items is the first label in the request whose entry admits the tool.
- **Any admitting label's approval gates the call.** A call needs approval if any entry that admits the tool requires approval for it, even when the call carries another entry's label. See [Approval](#approval).

Keep the credentials identical on the entries: two different credentials for the same URL create two pooled connections, and calls to the URL then fail closed (see [Ambiguous Pooled Connections](#ambiguous-pooled-connections)).

### Tool Names

The model sees each tool under the server's tool name, or under the `alias` you configure for it. When two servers in the same request expose the same tool name, SMG renames both to `mcp_<server_label>_<tool>`. Letters are lowercased, any character other than a letter, digit, or `_` becomes `_`, and a numeric suffix is added if the name is still taken. For example, two servers labeled `server-a` and `server-b` that both expose `run_query` become `mcp_server_a_run_query` and `mcp_server_b_run_query`. Two labels that name the same server are not two servers: the server's tools keep their names and are exposed once (see [One Server Under Two Labels](#one-server-under-two-labels)). The `name` on each `mcp_call` item is the name the model used.

### Listing Bounds

SMG fetches every listing — a static server's tools, prompts, and resources, and a dynamic server's tools — page by page, passing each page's cursor back to the server until the server stops naming a next page. Three bounds keep one server's listing from growing, or running, without limit:

- **Pages.** One listing walks at most 1,000 pages. A server that still names a next page after 1,000 pages fails the listing with `the listing runs past the pages one listing walks`.
- **Bytes.** Once a listing names a second page, its serialized items, counted from the first page on, must together fit within the bytes one transport message holds; going past that fails the listing with `the listing holds more bytes than one message`. A listing of a single page is taken as the server sent it, whatever its size.
- **Time.** Every listing — of a static server at connect, [reconnect](#static-servers), or [refresh](#static-servers), and of a dynamic server over [its pooled connection](#dynamic-servers) — runs under the same time limit: the [per-call timeout](#per-call-timeout), and never less than 120 seconds. A tool listing that has not ended by then fails with `the tool listing did not end in time`; a prompts or resources listing is abandoned the same way, after a warning that names it, such as `Listing prompts from '<name>' did not end in time`.

A bounded-out listing fails like any other failed listing. At a connect or reconnect, the server — for a dynamic server, [its connection](#dynamic-servers) — is left with no tools and the failure is recorded as the `error` on the server's `mcp_list_tools` items until a later listing succeeds; a prompts or resources listing that fails there leaves the server with none. At a refresh, a failed tool listing changes nothing, and prompts and resources are each kept when their own listing fails (see **Refresh** under [Static Servers](#static-servers)).

---

## Tool Loop Limits

On gRPC workers, the Responses tool loop for regular (non-Harmony) models behaves the same in streaming and non-streaming mode:

- **Budget.** A request can execute at most `max_tool_calls` MCP calls, and never more than 10, the internal safety cap. Without `max_tool_calls`, the budget is 10.
- **Partial batches.** When one model turn asks for more MCP calls than the budget has left, SMG executes the calls that fit in order, keeps their results, and ends the response. Calls beyond the budget are dropped.
- **User cap or safety cap.** Reaching your own `max_tool_calls` (10 or lower) is a normal finish, and the response completes with the results so far. Reaching the internal cap (no `max_tool_calls`, or a value above 10) fails the response with `error.code` `max_tool_calls_exceeded` (a `response.failed` event when streaming).
- **Final answer.** When a turn's calls fit the remaining budget exactly, SMG still calls the model again, so the model can answer after its last permitted call.
- **Interrupted generation.** If a model turn ends with finish reason `length`, `failed`, or `error`, SMG executes none of that turn's calls, even complete ones. Results from earlier turns stay in the response. `length` gives `status: "incomplete"`, and `failed` or `error` give `status: "failed"` with the upstream error, or a `server_error` fallback.
- **Mixed batches.** When a turn calls both MCP tools and the client's own function tools, SMG executes the permitted MCP calls first, then returns the response with the client's `function_call` items for the client to run.
- **No leaked calls.** Calls that SMG executes or drops never appear as `function_call` items, and in streaming mode their argument deltas are not sent as function-call events. They only show up as `mcp_call` or hosted-tool items.
- **Usage.** `usage` adds up input, output, total, cached, and reasoning tokens across every model turn in the loop.

### Other Paths

The other paths also budget MCP calls, but enforce the limit differently:

| Path | Limit | When the limit is reached |
|------|-------|---------------------------|
| gRPC workers, gpt-oss (Harmony) models | `max_tool_calls` MCP calls (at most 10), and at most 10 model turns | The batch that would exceed the budget is not executed. The response ends with `status: "failed"` and `error.code` `max_tool_calls_exceeded`; a stream ends with a `response.failed` event carrying the same error. More than 10 turns end the request with an error. |
| OpenAI-compatible provider | `max_tool_calls` MCP calls (at most 10) | The response completes with `incomplete_details.reason` `max_tool_calls`. Each call that did not run appears in its own output format with `status: "failed"`: an `mcp_call` whose `error` says `Not executed - response stopped due to limit`, or, for a tool with a hosted [response format](#built-in-tools-and-response-formats), its hosted item such as `web_search_call`. In a stream, each not-run `mcp_call` closes under `response.mcp_call.failed` followed by its `response.output_item.done`; a not-run hosted item closes with its `response.output_item.done` alone. The stop ends the model turn where it stands: a call for SMG to run whose arguments are still streaming — or one still waiting for its closing item — closes as not executed with the same limit error, and a half-open message, reasoning item, or hosted tool call closes the way a [cut turn](#streamed-turns-on-the-openai-compatible-provider) closes it. The stream still ends normally with `response.completed` carrying the same response record. |
| Messages API (Anthropic provider) | At most 10 executed MCP calls per request, counted across all rounds, and at most 10 rounds of tool calls | A call past the 10-call allowance is not run: the model gets the error `Not executed - the tool call limit of this request was reached` as that call's result, the loop carries on, and the request still completes with `200` and the model's final answer. The not-run call appears in the response as an `mcp_tool_use` block followed by an `mcp_tool_result` block with `is_error: true` and that error text. A non-streaming request calls the model once more after the 10th round and fails with `502` and code `mcp_max_iterations` if that answer still calls tools; a stream ends with an `error` event right after the 10th round, without calling the model again. |

---

## Client Function Tools

A request can declare its own `function` tools beside its `mcp` tools. On gRPC workers and the OpenAI-compatible provider, SMG never runs them itself: a call to one goes back to the client as a `function_call` item for the client to run. A `function` tool whose name the request's servers also [expose to the model](#tool-names) — after `allowed_tools` filtering and aliases — is not the client's: calls to that name run through MCP. On gRPC workers, when a turn mixes the two, SMG executes the permitted MCP calls first and returns the response with the client's `function_call` items (see **Mixed batches** under [Tool Loop Limits](#tool-loop-limits)).

On the OpenAI-compatible provider, the loop ends with the model turn that calls a client function: SMG runs the turn's MCP calls, keeps the client's `function_call` items as the model wrote them, and does not ask the model again, so the client can run the calls and answer them in a follow-up request. Client calls do not count against the [tool-call budget](#other-paths). On a streamed request, each client call streams as its own `function_call` events; see [Streamed Turns on the OpenAI-compatible Provider](#streamed-turns-on-the-openai-compatible-provider).

In the Messages API, SMG runs every tool call in the loop through MCP, so a call to one of the client's own tools comes back to the model as a failed tool call; do not mix client tools with `mcp_toolset` tools there.

---

## Streamed Turns on the OpenAI-compatible Provider

On a streamed request to an OpenAI-compatible provider, one model turn is one upstream round trip, however many tools it calls. SMG runs each call with its whole arguments at its own closing event — its `response.function_call_arguments.done`, or the `response.output_item.done` that closes its item — and then reads the rest of the turn from the same upstream stream; it does not go back to the model between calls, only after the turn ends.

A `response.function_call_arguments.done` that carries no arguments, when none were streamed before it either, does not run the call. SMG does not forward that empty event; the call waits for the `response.output_item.done` that closes its item and runs there, with the arguments that item supplies. When the turn's stream ends before that closing event arrives — normally with `response.completed`, with another terminal event or none, or with a break — the call runs at the turn's end with no arguments.

A call to one of the [client's own function tools](#client-function-tools) is not run and is not held back: its events — the `response.output_item.added` that announces it, its argument deltas, its `response.function_call_arguments.done`, and the `response.output_item.done` that closes it — pass to the client as the upstream wrote them. The turn that holds such a call is the loop's last: the upstream is not asked again, the stream still ends normally with `response.completed`, and the final response lists the calls the loop ran as `mcp_call` or hosted-tool items and the client's `function_call` items as the upstream wrote them.

When the upstream itself ends such a turn with `response.incomplete` or `response.failed` behind a call the loop ran, the final response keeps the `incomplete_details` and `error` the upstream gave it. The upstream's `status` is kept on the stored record alone: the response inside the stream's `response.completed` event still reads `status: "completed"`. A cut turn that left the client's call still open is the one case where the loop does not end there: the call closes as incomplete and the request carries on (see below).

An upstream may interleave two calls, opening the second and streaming part of its arguments before it closes the first. The first call's closing event does not run the second with the arguments read so far: the second stays pending, its arguments keep streaming, and its own closing event runs it whole.

While a call runs, SMG reads ahead up to 8 MiB of the turn's stream; at that bound the rest of the turn waits unread until the call finishes, and SMG logs a warning (once per request).

Once one of the turn's calls has run, the turn's stream ending early cuts the turn, not the request — whether the stream breaks, ends with `response.incomplete`, `response.failed`, or an `error` event instead of `response.completed`, or ends with no terminal event at all. SMG does not forward such a terminal event; the loop writes the request's own. SMG closes what the cut left open:

- A call for SMG to run that the turn announced but never closed is closed as not executed, with `status: "failed"` and the error `Not executed - the upstream stream ended before this call was complete`. An `mcp_call` closes under a `response.mcp_call.failed` event followed by its `response.output_item.done`; a call with a hosted [response format](#built-in-tools-and-response-formats) closes with its `response.output_item.done` alone.
- A call to one of the [client's own function tools](#client-function-tools) that the cut left open closes as a `function_call` item with `status: "incomplete"` and the arguments streamed so far. It stays the client's — it is not a failed call of the loop — and stands in the final response.
- A half-open message or reasoning item closes with the content streamed so far and `status: "incomplete"`; a half-open hosted tool call closes with `status: "failed"`.

The request then carries on: SMG calls the model again with the calls that ran and their results. A cut behind a client's own `function_call` that the upstream had already closed ends the loop instead, as above.

A turn that ends normally with `response.completed` can leave a call for SMG to run open too, when the upstream announced it and never closed it. Once one of the turn's calls has run, such a call closes as not executed the way a cut turn closes it, with the same `status: "failed"` and the same error, keeping the arguments streamed so far; the final response lists it at its place. A call left waiting by an empty `response.function_call_arguments.done` does not close this way: it runs at the turn's end with no arguments, whether or not another of the turn's calls has run. Unlike a cut turn, a normal end closes only calls for SMG to run: a message, reasoning item, hosted tool call, or client `function_call` the upstream left open is not closed.

A stream that breaks before any of the turn's calls has run still ends the request: the client's stream ends with an `error` event. A call left waiting for its closing item is the exception: it runs at the break with no arguments, and the break then cuts the turn as above, not the request.

Reaching the [tool-call limit](#other-paths) mid-turn ends the turn the same way: the calls past the limit close as not executed with `Not executed - response stopped due to limit`, a call for SMG to run whose arguments are still streaming — or one still waiting for its closing item — closes among them with that same limit error, and the messages, reasoning items, and hosted tool calls the stream still held open close the way a cut turn closes them. A client's own `function_call` does not count against the limit; one the stop left open closes with `status: "incomplete"` and the arguments streamed so far. Whichever way the turn ends, the final response lists its items in the order the stream numbered them: each item keeps the output index the client read for it.

---

## Call Timeouts and Failures

The error text for a failed call names the server the way the request named it, never by its URL: a static server by its configured `name`, a dynamic server by the request's `server_label` or, in the Messages API, by the `mcp_servers` entry's `name`. A dynamic server's name appears as given only when it has the shape of a `server_label` — at most 64 characters, starting with an ASCII letter, and holding only ASCII letters, digits, `-`, and `_` — and appears as `unnamed` otherwise. A Responses `server_label` is validated to that shape in all but the length, so only a label longer than 64 characters prints as `unnamed`; a Messages `name` is free text, so a name of any other shape — even one whose only stray character is a dot, like `mF_9.B5f-4.1JqM` — prints as `unnamed`.

The same naming applies when a request's pooled connection is no longer in the pool, for example [evicted](#dynamic-servers) by a newer connection. The request's calls to that server fail with `Server not found: <name>` or, once the URL's last connection left the pool, with `Tool '<tool>' not found on server '<name>'`; a listing read after the eviction carries `Server not found: <name>` as the `error` of the server's `mcp_list_tools` item. See **Eviction and tools** under [Dynamic Servers](#dynamic-servers).

### Per-Call Timeout

Every MCP tool call has a 120-second deadline. A call that runs longer fails with an unknown outcome and is never retried, because the server may already have acted on it:

```text
Tool call timed out after 120s on server 'docs' while executing 'search_docs'; the outcome is unknown and the call was not retried
```

The deadline covers the whole call: the first attempt, any wait for the server to [reconnect](#static-servers) after a disconnect, and any re-issue that follows all share one deadline instead of each starting a fresh one. The value comes from `pool.call_timeout`, but the gateway does not apply the `pool` section of the configuration file, so the timeout is always 120 seconds (see [Accepted but Not Applied](#accepted-but-not-applied)).

### Interrupted Calls

If the connection to an MCP server drops while a call is in flight, SMG cannot tell whether the server ran it, so it re-issues the call only when the tool is declared safe to run twice: when the server listed it with the `readOnlyHint` or `idempotentHint` annotation set to `true`. A tool listed without annotations, or with neither hint set to `true`, is not eligible.

An eligible call waits for SMG to [reconnect the static server](#static-servers) and then runs once more on the new connection; the wait and the re-run share whatever is left of the call's deadline. A call whose server is not back in time fails with the timed-out error shown under [Per-Call Timeout](#per-call-timeout), whether it started the reconnection or queued behind one that another call started. The reconnection keeps running in the background, so a later call can find the server already reconnected. A reconnection that fails before the deadline fails the call with the connection error.

A call to any other tool fails with:

```text
Tool call outcome unknown: server 'orders' disconnected while executing 'place_order'; the call was not retried because the tool is not marked idempotent or read-only
```

Such a call still sets off the [reconnection of a dropped static server](#static-servers), restarting a stdio server's process, and returns the error above once the reconnection ends or its own deadline fires, whichever comes first. The deadline ends only the call's wait: the reconnection carries on in the background, so later calls run on the new connection. A dynamic (pooled) server's dropped connection is not rebuilt, and its interrupted calls are never re-issued, whatever the tool's annotations. A later request with the same `server_url` and credentials connects anew, dropping the closed connection from the pool (see [Dynamic Servers](#dynamic-servers)).

### Ambiguous Pooled Connections

Dynamic connections are pooled by URL and credentials, and each request lists the tools [its own connection](#dynamic-servers) listed. Calls are stricter: while the same `server_url` is pooled under two different credentials (different `authorization` or `headers` values), SMG refuses to run any call to that URL — including one whose own connection is still pooled — rather than risk using another caller's authenticated session. The refusal names the server [the way the request named it](#call-timeouts-and-failures), not the shared URL:

```text
Server access denied: ambiguous MCP connection for 'docs': multiple credentials or tenants are pooled for this URL
```

Calls to that URL keep failing while more than one of those connections stays in the pool. Send a single credential to each `server_url`.

### What the Model and Client See

A failed call does not fail the request. SMG sends the error back to the model as the tool result (for example `{"error": "Tool call failed: ..."}`), and the model usually explains the failure in its answer. On gRPC workers, the client sees the call as an `mcp_call` item with `status: "failed"`, an empty `output`, and a structured `error`:

```json
{
  "type": "mcp_call",
  "id": "mcp_abc123",
  "status": "failed",
  "name": "search_docs",
  "server_label": "docs",
  "arguments": "{\"query\":\"rate limits\"}",
  "output": "",
  "error": {
    "type": "mcp_tool_execution_error",
    "content": "Tool call failed: Tool call timed out after 120s on server 'docs' while executing 'search_docs'; the outcome is unknown and the call was not retried"
  }
}
```

- `error` follows OpenAI's `mcp_call.error` schema: `mcp_protocol_error` and `http_error` (each with `code` and `message`), or `mcp_tool_execution_error` (with `content`). SMG emits `mcp_tool_execution_error`.
- A legacy item whose `error` is a plain string, such as one stored by an older SMG, still parses, with its `error` converted to `mcp_tool_execution_error`.
- In streaming mode, a failed `mcp_call` closes under a `response.mcp_call.failed` event instead of `response.mcp_call.completed`, followed by its `response.output_item.done` with the failed item. This happens on gRPC workers for regular (non-Harmony) models, and on the OpenAI-compatible provider for every failed `mcp_call`, including a call that did not run because the [tool-call limit](#other-paths) stopped the loop or because [its turn's stream ended](#streamed-turns-on-the-openai-compatible-provider) before the call was complete. On gRPC workers the event carries an `error` field with the plain message, an SMG extension; the provider's event has no `error` field — the failure details are on the item.
- Hosted-tool items such as `web_search_call` end as `completed` whenever the call ran, even when it failed; the failure details are in their content. The exception is a call that did not run on the OpenAI-compatible provider because the [tool-call limit](#other-paths) stopped the loop before it or [its turn's stream ended](#streamed-turns-on-the-openai-compatible-provider) before the call was complete: its hosted item has `status: "failed"`.
- On the OpenAI-compatible provider, non-streaming responses currently report a failed call as a `completed` `mcp_call` with the error text in `output`.

---

## Approval

Every MCP call passes through SMG's approval check before it runs. By default the check is policy-only: SMG decides whether the call runs without asking the client, and the default policy allows every tool.

`require_approval` on an `mcp` tool marks calls as needing approval:

| `require_approval` | Calls that need approval |
|--------------------|--------------------------|
| `"always"` | Every call to the server's tools or, when `allowed_tools` lists names, to those tools. |
| Object form with an `always` filter | Calls to the tools the filter's `tool_names` lists. A filter without `tool_names` covers every tool the entry exposes; so does one that sets `read_only`, even alongside `tool_names`, because SMG cannot evaluate `read_only` yet. The `never` filter exempts nothing: a tool named under both filters still needs approval. |
| `"never"`, an object form without an `always` filter, or no `require_approval` at all | None. |

`require_approval` is read from each `mcp` entry on its own. When [one server is bound under two labels](#one-server-under-two-labels), a call needs approval if any entry that admits the tool requires approval for it, even when the call carries another entry's label. An entry that requires no approval does not exempt a tool another entry covers: the stricter entry wins.

What happens to a call that needs approval depends on the path:

- **Non-streaming request to an OpenAI-compatible provider.** SMG stops the loop at the first such call and returns the response with an `mcp_approval_request` output item instead of running the call, so a response carries at most one `mcp_approval_request` item.
- **Streaming request to an OpenAI-compatible provider, and any request (streaming or not) on gRPC or ZMQ workers with a regular (non-Harmony) model.** The call is held: the tool does not run, no `mcp_approval_request` is produced, and the call appears as an `mcp_call` with `status: "failed"` and the error `Tool requires approval (not supported in this context)`. The model gets that error as the tool result, the loop carries on, and the response completes normally — a stream still ends with `response.completed`. To receive the `mcp_approval_request` item, send the request non-streamed to an OpenAI-compatible provider.
- **gpt-oss (Harmony) models and the Messages API.** `require_approval` is not applied; every call is decided by policy.

SMG does not act on an `mcp_approval_response` input item, so a paused call cannot be approved through SMG.

---

## Built-in Tools and Response Formats

A static server can stand in for an OpenAI hosted tool. Set `builtin_type` and `builtin_tool_name` together on the server. When a Responses request includes the matching hosted tool, for example `{"type": "web_search_preview"}`, SMG adds that server to the request and returns the configured tool's results in the hosted format. If no server is configured for a requested hosted tool, SMG passes the tool through without MCP.

| `builtin_type` | Request tool | Default output item |
|----------------|--------------|---------------------|
| `web_search_preview` | `{"type": "web_search_preview"}` | `web_search_call` |
| `code_interpreter` | `{"type": "code_interpreter"}` | `code_interpreter_call` |
| `file_search` | `{"type": "file_search"}` | `file_search_call` |
| `image_generation` | `{"type": "image_generation"}` | `image_generation_call` |

Configure each `builtin_type` on one server only. For tools with a hosted format, SMG also:

- Merges the options declared on the request's hosted tool (for example `size` and `quality` on `image_generation`) into the call arguments. The request's values win over the model's.
- Adds the request's `user` field as a `user` argument, unless the model already supplied a non-null value.

`response_format` on a tool sets its output item explicitly:

| `response_format` | Output item |
|-------------------|-------------|
| `passthrough` (default) | `mcp_call` with the raw tool output |
| `web_search_call` | `web_search_call` |
| `code_interpreter_call` | `code_interpreter_call` |
| `file_search_call` | `file_search_call` |
| `image_generation_call` | `image_generation_call` |

An explicit `response_format` overrides the default that `builtin_type` gives the `builtin_tool_name` tool. The `mcp_list_tools` item for a server with `builtin_type` set is never shown to clients.

---

## MCP in the Messages API

On an Anthropic provider, the Messages API runs its own MCP tool loop when a request has the `X-SMG-MCP: enabled` header and at least one `mcp_toolset` tool. Without the header, SMG forwards `mcp_servers` and `mcp_toolset` to the provider unchanged.

The loop differs from the Responses loop in a few ways:

- **Servers.** They come from the request's `mcp_servers` list and connect as [dynamic servers](#dynamic-servers) over Streamable HTTP. `mcp_toolset` entries choose which of their tools the model sees.
- **Approval.** Every call runs in policy-only [approval](#approval) mode.
- **Execution.** SMG runs the calls of each round one after another. A request executes at most 10 calls across all rounds, and the loop runs for at most 10 rounds; see [Other Paths](#other-paths) for what happens at each limit.
- **Output.** Each of the model's `tool_use` blocks is returned as an `mcp_tool_use` block followed by an `mcp_tool_result` block. A call past the 10-call allowance appears the same way, with the not-executed error as its result.

A follow-up request can send an earlier answer's `mcp_tool_use` and `mcp_tool_result` blocks back in `messages`, and a [message thread](../../reference/api/messages.md#message-threads) continues over a stored answer that carries them. When the loop runs, SMG rewrites each replayed exchange into the plain `tool_use` and `tool_result` pair the model saw the first time: the call stays in the assistant message; its result opens a user message right after. Without the loop, the blocks go to the Anthropic API or an HTTP worker as sent; gRPC and ZMQ workers run no MCP loop and answer `400` to a request that carries them. See [Replaying MCP Blocks](../../reference/api/messages.md#replaying-mcp-blocks).

See the [Messages API reference](../../reference/api/messages.md) for the request fields, tool filtering, a full example, and the response format.

---

## Configuration Reference

### CLI Option

```bash
smg launch --worker-urls grpc://localhost:50051 --mcp-config-path /etc/smg/mcp.yaml
```

`--mcp-config-path` points at a YAML file. SMG reads and parses it at startup and refuses to start if the file can't be read or parsed. Unknown keys are ignored, but an invalid value, such as an unknown `protocol`, is a parse error.

### Configuration File

!!! warning "Only `servers` is applied"
    In v1.11.0 the gateway reads only the `servers` list from this file. The `pool`, `proxy`, `inventory`, `warmup`, and `policy` sections are accepted, so a file that sets them still loads, but they are not applied: the gateway's MCP client always runs with its built-in defaults, which are a 120-second call timeout, a 100-connection pool for dynamic servers, no global proxy, and an allow-all approval policy. Set proxies on each server instead.

```yaml
servers:                             # required; use [] for no static servers
  # Remote server over Streamable HTTP
  - name: brave
    protocol: streamable
    url: "https://mcp.example.com/mcp"
    token: "<token>"                 # sent as "Authorization: Bearer <token>"
    headers:
      X-Tenant-ID: "tenant-a"
    required: true
    proxy:                           # optional, this server only
      https: "http://proxy.internal:8080"
      no_proxy: "localhost,127.0.0.1"
    builtin_type: web_search_preview # optional hosted-tool routing
    builtin_tool_name: brave_web_search
    tools:
      brave_web_search:
        alias: web_search            # the model sees "web_search"
        response_format: web_search_call
        arg_mapping:
          renames:
            q: query                 # the model's "q" is sent as "query"
          defaults:
            count: 10                # added when the model leaves it out
          overrides:
            safesearch: strict       # always replaces the model's value

  # Local server over stdio (static servers only)
  - name: filesystem
    protocol: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/workspace"]
    envs:
      NODE_ENV: production

  # Tools stay callable, but hidden from client-visible output
  - name: memory
    protocol: streamable
    url: "http://127.0.0.1:28080/mcp"
    internal: true
```

### `servers[]` Fields

| Field | Protocols | Default | Description |
|-------|-----------|---------|-------------|
| `name` | All | Required | Server name. Responses requests reference it as `server_label`, so it must start with a letter and contain only letters, digits, `-`, and `_` to be usable there. Names must be unique; a duplicate is skipped. |
| `protocol` | All | Required | `stdio` or `streamable`. `sse` parses but fails to connect. |
| `command` | `stdio` | Required | Executable to start. |
| `args` | `stdio` | `[]` | Arguments for `command`. |
| `envs` | `stdio` | `{}` | Environment variables added to the process's inherited environment. |
| `url` | `streamable` | Required | Streamable HTTP endpoint. |
| `token` | `streamable` | None | Bearer token, sent as `Authorization: Bearer <token>`. |
| `headers` | `streamable` | `{}` | Extra HTTP headers sent with every request. |
| `proxy` | `streamable` | None | Proxy for this server: `http`, `https`, `no_proxy`, and optional `username` and `password`. See [HTTP Proxies](#http-proxies). |
| `required` | All | `false` | SMG keeps serving either way. A required server that still fails after its connection attempts is logged as an error (`Required MCP server '<name>' failed to register`) and its registration job is marked failed. An optional one is logged as a warning. |
| `tools` | All | None | Per-tool settings, keyed by the server's tool name. See the next table. |
| `builtin_type` | All | None | Hosted tool this server handles: `web_search_preview`, `code_interpreter`, `file_search`, or `image_generation`. Set together with `builtin_tool_name`. |
| `builtin_tool_name` | All | None | The server's tool to call for `builtin_type`. |
| `internal` | All | `false` | Hide this server's tool list and calls from client-visible output. See [Internal MCP Servers](../../reference/mcp-internal-servers.md). |

### `tools` Fields

| Field | Description |
|-------|-------------|
| `alias` | Name the model sees instead of the server's tool name. |
| `response_format` | Output item for the tool's results. See [Built-in Tools and Response Formats](#built-in-tools-and-response-formats). |
| `arg_mapping.renames` | Map of argument name from the model to argument name sent to the server. |
| `arg_mapping.defaults` | Values added when the model leaves an argument out. |
| `arg_mapping.overrides` | Values that always replace the model's value. |

SMG applies renames first, then defaults, then overrides. A `tools` entry for a tool the server doesn't list is skipped with a warning; it is checked again whenever a [tool-list refresh](#static-servers) succeeds, so it applies once the server lists the tool.

On every executed call, after any `arg_mapping` is applied, SMG converts a top-level string argument to the number it spells where the tool's input schema declares the property as `number` or `integer`. A string that spells an integer within 64 bits in plain decimal digits — an optional sign followed by digits — is sent as that exact integer: `"9007199254740993"` and `"18446744073709551615"` reach the server to the last digit, not as rounded floats. Any other string that parses as a finite number is sent as a float, so `"4.5"` becomes `4.5`, `"1e3"` becomes `1000.0`, and an integer beyond 64 bits becomes a float too, rounding where needed. A string that spells no finite number is sent unchanged: `"NaN"`, `"inf"`, `"1e999"`, hex like `"0x2A"`, text with surrounding whitespace like `" 42"`, and the empty string all stay strings. A property the schema declares as `string` is never converted, and values that are not strings are never changed.

### Accepted but Not Applied

The gateway accepts these keys but does not apply them. The defaults shown are the values in effect.

| Key | Default | Meaning |
|-----|---------|---------|
| `pool.call_timeout` | `120` | Seconds allowed for one tool call. `0` disables the bound. |
| `pool.max_connections` | `100` | Capacity of the dynamic-server connection pool. |
| `pool.idle_timeout` | `300` | Seconds. Not implemented; idle connections stay open. |
| `proxy` | None | Global proxy (`http`, `https`, `no_proxy`, `username`, `password`). Use per-server `proxy` instead. |
| `inventory.enable_refresh`, `inventory.tool_ttl`, `inventory.refresh_interval`, `inventory.refresh_on_error` | `true`, `300`, `60`, `true` | Tool-cache settings. Not implemented; tools are refreshed only by server notifications. |
| `warmup` | `[]` | List of `url`, `label`, and `token` entries to pre-connect. |
| `policy.default` | `allow` | `allow`, `deny`, or `{deny_with_reason: "..."}`. |
| `policy.servers.<name>.trust_level` | `standard` | `trusted`, `standard`, `untrusted`, or `sandboxed`. |
| `policy.servers.<name>.default` | `allow` | Same values as `policy.default`. |
| `policy.tools."<server>:<tool>"` | None | Same values as `policy.default`. |

A `pool` section that asks for a 60-second call timeout looks like this. The gateway accepts it but still uses 120 seconds:

```yaml
servers: []
pool:
  call_timeout: 60   # seconds per tool call; 0 disables the bound
```

### Keeping Credentials Out of Config Files

SMG parses `mcp.yaml` as plain YAML and does not expand environment variables in it, including in server `token` values. To keep credentials out of the checked-in config, substitute placeholders before the gateway loads the file: render the YAML through `envsubst` from a shell wrapper, use a templating tool (Helm, Kustomize, Jinja), or mount the final config from a secret.

### HTTP Proxies

Set `proxy` on each server that needs one. `http` and `https` are proxy URLs, `no_proxy` is a comma-separated list of hosts to reach directly, and `username` with `password` adds basic authentication. A server without its own `proxy` block uses the standard `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, and `NO_PROXY` environment variables (upper- or lowercase). SMG currently ignores the top-level `proxy` section and the `MCP_HTTP_PROXY`, `MCP_HTTPS_PROXY`, and `MCP_NO_PROXY` variables. Proxy settings in `mcp.yaml` apply to MCP traffic only.

---

## Internal Servers

Set `internal: true` on a static server when its tools support the model behind the scenes and should not show up in responses. The model can still call them, but SMG removes the server's `mcp_list_tools` item and its `mcp_call` items from non-streaming Responses output.

How streams are filtered depends on the backend. On an OpenAI-compatible provider, a live stream never announces an internal server's `mcp_list_tools` item, and the final `response.completed` event and the stored record leave the server's items out as well; the server's `mcp_call` events still stream live. On gRPC or ZMQ workers, streaming events are not filtered. See [Internal MCP Servers](../../reference/mcp-internal-servers.md) for the exact rules.

---

## Security

- **The model never sees credentials.** It receives tool names, descriptions, input schemas, and results. Server URLs, tokens, and headers stay in SMG.
- **Clients see tool metadata.** `mcp_list_tools` output items list each server's tool names, descriptions, and input schemas. Mark a static server [internal](#internal-servers) to keep them out of responses; only streams on gRPC or ZMQ workers and their stored records still carry them.
- **Static credentials live in the config file.** See [Keeping Credentials Out of Config Files](#keeping-credentials-out-of-config-files).
- **Dynamic credentials come from the request** (`authorization` and `headers`, or `authorization_token` in the Messages API). They are used only for connections pooled under those exact credentials, and a request reads only the tool listing [its own connection](#dynamic-servers) made — never one listed with another caller's credentials.
- **No exported audit trail.** SMG keeps its approval decisions in an in-memory buffer (the latest 10,000), but does not currently expose that buffer through an API or the logs. Use the [metrics](#metrics) and your MCP servers' own logs to audit tool activity.

---

## Metrics

| Metric | Type | Labels | Recorded |
|--------|------|--------|----------|
| `smg_mcp_tool_calls_total` | Counter | `model`, `tool_name`, `result` (`success` or `error`) | For each MCP call SMG runs |
| `smg_mcp_tool_duration_seconds` | Histogram | `model`, `tool_name` | For each MCP call SMG runs |
| `smg_mcp_tool_iterations_total` | Counter | `model` | For each tool-loop iteration |
| `smg_mcp_servers_active` | Gauge | None | Static servers plus pooled dynamic URLs, updated when a static server finishes registering |

`tool_name` is the name the model used. The `model` and `tool_name` labels each keep up to 1,024 distinct values, after which new values are reported as `other`. See the [Metrics Reference](../../reference/metrics.md) for all gateway metrics.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Log shows `the SSE client transport was removed in rmcp 1.7` | The server uses `protocol: sse` | Switch to `protocol: streamable` and the server's Streamable HTTP endpoint. |
| Startup fails with `Failed to parse MCP config from <path>` | YAML syntax error, an invalid value, or a missing `servers` key | Fix the file. Use `servers: []` if you have no static servers. |
| `424` with code `connect_mcp_server_failed` | A Responses request named an `mcp` tool and no MCP server could be bound | Check `server_url` (`http://` or `https://`, without `/sse`) and `authorization`; the log's `Failed to connect MCP server` warning states each failed connection's cause, naming the server by its URL's origin (see **Failures** under [Dynamic Servers](#dynamic-servers)). For a tool without `server_url`, make sure `server_label` matches the `name` of a static server that has connected. |
| `502` with code `mcp_connection_failed` | No server in a Messages request's `mcp_servers` could be connected | Check each `url` and `authorization_token`. The log's `Failed to connect MCP server` warning states each failure's cause. |
| Connecting to a streamable server fails with `a redirect outside the origin of the server entry is not followed` | The server answered the connect with a redirect to a different scheme, host, or port (see [Redirects](#redirects)). The entry's `token` and `headers` were not sent to the redirect's target, and the error does not name that target. | Find where the server redirects — check its logs, or query the URL directly — and point the entry's `url` or `server_url` there. A redirect inside the origin, such as the same path with a trailing slash, is followed. |
| An `mcp_list_tools` item's `error` says `the listing runs past the pages one listing walks` or `the listing holds more bytes than one message` | The server still named a next page after the 1,000 pages one listing walks, or named a second page and outgrew the bytes one transport message holds (see [Listing Bounds](#listing-bounds)) | Have the server list fewer or smaller items — trim tool descriptions and schemas — or fit the listing into one page. |
| An `mcp_list_tools` item's `error` says `the tool listing did not end in time` | The server did not finish answering its tool listing within the per-call timeout, never less than 120 seconds (see [Listing Bounds](#listing-bounds)) | Make the server answer `tools/list` promptly. A static server's listing is tried again on its next list-changed notification or reconnect; a dynamic server's by the next request that reuses its connection. |
| `mcp_call` fails with `Tool call timed out after 120s` | The call did not finish within the per-call timeout: the server took too long, or its connection dropped and the server was not [reconnected](#interrupted-calls) before the deadline | Make the tool faster or split the work; after a disconnect, get the server back up. The timeout can't currently be changed. |
| `mcp_call` fails with `Tool call outcome unknown` | The connection dropped during a call to a tool not marked read-only or idempotent, so SMG did not re-issue it (see [Interrupted Calls](#interrupted-calls)) | Check the server. Retry only if the tool is safe to run twice; for SMG to re-issue such calls, have the server list the tool with `readOnlyHint` or `idempotentHint` set to `true`. |
| `mcp_call` fails with `Server access denied: ambiguous MCP connection for '<name>'` | The same `server_url` was used with different credentials; the quoted name is the request's name for the server (see [Ambiguous Pooled Connections](#ambiguous-pooled-connections)) | Send a single credential to each URL. |
| A call fails with `Tool '<name>' is not in this session's exposed tool map` | The request never listed that name — in the Messages API, for example, a call to one of the [client's own tools](#client-function-tools) — or the name is an alias that was registered again with a different target while the request ran (see **Alias retargeting** under [Static Servers](#static-servers)) | Have the model call the tools the request lists; in the Messages API, don't mix the client's own tools with `mcp_toolset` tools. For an alias, configure each `alias` name on one server's tool only; a request that lists the alias after the change calls its new target. |
| `mcp_call` fails with `Tool requires approval (not supported in this context)` | `require_approval` marked the call, on a path that cannot return an approval request (see [Approval](#approval)) | To get the `mcp_approval_request` item, send the request non-streamed to an OpenAI-compatible provider. Otherwise remove `require_approval` so the call runs under policy. |
| Calls to a static server keep failing after a disconnect | The server has not come back (for stdio, the relaunched `command` keeps failing): calls set off background reconnection rounds, 5 attempts per round, and until an attempt succeeds, each call fails no later than its own deadline | Fix what keeps the server from coming up. The server stays registered and the next call reconnects on its own; no SMG restart is needed. |
| Request fails with `Unsupported input item type` | On gRPC workers, the request `input` contains an `mcp_approval_response` item (see [How It Works](#how-it-works)) | Remove `mcp_approval_response` items from `input`. Stored `mcp_call`, `mcp_list_tools`, and `mcp_approval_request` items can stay. |
| A `pool`, `policy`, or top-level `proxy` setting has no effect | Only `servers` is applied | See [Accepted but Not Applied](#accepted-but-not-applied). |

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-rocket-launch: Get Started

Configure a server and call it through `/v1/responses`.

[MCP in Responses API →](../../getting-started/mcp.md)

</div>

<div class="card" markdown>

### :material-puzzle: WASM Plugins

Extend SMG with custom middleware logic.

[WASM Plugins →](wasm-plugins.md)

</div>

<div class="card" markdown>

### :material-sitemap: Architecture

Where MCP fits in the SMG pipeline.

[Architecture Overview →](../architecture/overview.md)

</div>

</div>

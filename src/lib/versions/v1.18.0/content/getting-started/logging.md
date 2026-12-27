---
title: Configure Logging
---

# Configure Logging

Configure structured logging with multiple output formats and integrate with log aggregation systems.

<div class="prerequisites" markdown>

#### Before you begin

- SMG [installed](index.md#install)
- Completed the [Getting Started](index.md) guide
- Log aggregation system (optional): Elasticsearch, Loki, or similar

</div>

---

## Configuration Options

SMG supports flexible logging configuration via CLI flags or environment variables. The gateway writes its logs to stdout, and also to files when `--log-dir` is set. Timestamps are in UTC.

### CLI Flags

| Flag | Default | Description |
|------|---------|-------------|
| `--log-level` | `info` | Log level for SMG's own crates: `debug`, `info`, `warn`, `error` |
| `--log-json` | `false` | Output logs as JSON |
| `--log-dir` | None | Directory for daily log files (enables file logging); created at start-up when missing — an existing path must be a writable directory (see [File Logging](#file-logging)) |
| `--log-mm-timing` | `false` | Log per-request multimodal timing at INFO (see [Multimodal Timing Logs](#multimodal-timing-logs)) |

### Environment Variable

Without `RUST_LOG`, SMG builds its log filter from `--log-level`: SMG's own crates log at that level and every dependency (hyper, tonic, and so on) at `warn`, with one exception — the audio container probe's `symphonia_core::formats::probe` target is turned off outright. The probe would otherwise log an ERROR line for audio it cannot read, and the cause reaches the log anyway: a request whose audio the gateway cannot decode is refused as an invalid request, with a WARN line carrying the decode error.

Setting `RUST_LOG` replaces that filter entirely, and `--log-level` is then ignored; a `RUST_LOG` value that fails to parse is itself ignored, and `--log-level` applies. The replacement discards the probe exception with the rest of the filter, so append `symphonia_core::formats::probe=off` to your value to keep the probe silent. A target that matches no `RUST_LOG` directive is not logged at all, so start the value with a base level:

```bash
# Everything at debug, dependencies included
RUST_LOG=debug smg launch --worker-urls http://worker:8000

# Dependencies at warn, SMG at info, routing policies at debug
RUST_LOG=warn,smg=info,smg::policies=debug smg launch --worker-urls http://worker:8000
```

A directive matches every target that starts with it, so `smg` covers the gateway's `smg::...` targets and crates such as `smg_mesh`, `smg_rl`, and `smg_grpc_client` (the gRPC worker client). When several directives match, the longest wins: `smg_grpc_client=debug` overrides `smg=info` for that crate. Other SMG crates, such as `engine_zmq_adapter`, `engine_zmq_client`, `llm_tokenizer`, and `llm_multimodal`, log under their own names and follow the base level unless you name them.

To debug a [ZMQ direct worker's](zmq-workers.md) engine connection, add `engine_zmq_client=debug,engine_zmq_adapter=debug` after a base such as `warn,smg=info`.

---

## Log Levels

| Level | Description | Use Case |
|-------|-------------|----------|
| `error` | Error conditions only | Production (minimal) |
| `warn` | Warnings and errors | Production (recommended) |
| `info` | Informational messages, including a line for each request and response | Production (verbose) |
| `debug` | Debug information, including routing decisions | Development, troubleshooting |

`trace` is not accepted by `--log-level`; set it through `RUST_LOG`.

The log level does not gate [OpenTelemetry tracing](monitoring.md#opentelemetry-tracing): with `--enable-trace`, the trace layer has its own filter, so the request spans are exported at every log level — `warn` and `error` included — and under any `RUST_LOG`. The log output still follows the log filter, so at `warn` and `error` the INFO-level request span does not appear in the logs, and log lines carry no span fields such as `request_id`.

### Set Log Level

```bash
# Via flag
smg launch --worker-urls http://worker:8000 --log-level debug

# Via environment
RUST_LOG=info smg launch --worker-urls http://worker:8000
```

---

## Output Formats

### Plain Text (Default)

Human-readable lines: UTC timestamp, level, the enclosing request span with its fields, target, source location, and message. On stdout the lines carry ANSI color codes when stdout is a terminal, not when it is redirected into a file or a pipe (`NO_COLOR` set to a non-empty value turns color off on a terminal too; `FORCE_COLOR` or `CLICOLOR_FORCE` set to a non-empty value other than `0` turns it on into a pipe); files written with `--log-dir` never do.

```
2026-09-24 10:30:45  INFO http_request{method=POST path=/v1/chat/completions version=HTTP/1.1 module="smg" request_id="chatcmpl-4qD9pXvR2mT7sLk0aZ3nB8wE" status_code=200 latency=1523}: smg::response: model_gateway/src/middleware/logging.rs:465: finished processing request
```

Each event stays one line: the text format escapes a line feed and a carriage return as `\n` and `\r` in every value — the message, an error, a field value such as a model name or an echoed header — so the output can be parsed line by line. The characters a terminal could read as the start of an escape sequence are escaped too, so a logged value cannot start one when you tail the log on a terminal.

In the message, an error, and an unquoted field value (`method=POST` above), ESC, BEL, BS, FF, and DEL become `\xNN` escapes (`\x1b` for ESC), and the C1 controls (U+0080–U+009F) become `\u{NN}` escapes. A string field value is written between quotes (`module="smg"` above) with the same characters escaped as in a Rust string literal (`\u{1b}` for ESC). The escaping is not redaction: control characters are rewritten as escapes, but nothing is removed from a value's text.

### JSON Format

Machine-readable format for log aggregation, one JSON object per line:

```bash
smg launch --worker-urls http://worker:8000 --log-json
```

Output (pretty-printed here):

```json
{
  "timestamp": "2026-09-24 10:30:45",
  "level": "INFO",
  "message": "finished processing request",
  "target": "smg::response",
  "filename": "model_gateway/src/middleware/logging.rs",
  "line_number": 465,
  "span": {
    "latency": 1523,
    "method": "POST",
    "module": "smg",
    "path": "/v1/chat/completions",
    "request_id": "chatcmpl-4qD9pXvR2mT7sLk0aZ3nB8wE",
    "status_code": 200,
    "version": "HTTP/1.1",
    "name": "http_request"
  },
  "spans": [
    {
      "latency": 1523,
      "method": "POST",
      "module": "smg",
      "path": "/v1/chat/completions",
      "request_id": "chatcmpl-4qD9pXvR2mT7sLk0aZ3nB8wE",
      "status_code": 200,
      "version": "HTTP/1.1",
      "name": "http_request"
    }
  ]
}
```

The event's own fields (`message` and any structured fields) sit at the top level. Fields of the enclosing spans are under `span` (the innermost span) and `spans` (all of them, outermost first), so the request ID is at `span.request_id`. `latency` is in microseconds.

---

## Request and Response Logs

Every request on the main listener — and on the [admin listener](control-plane-auth.md#admin-listener) when `--admin-port` is set — is logged inside an `http_request` span, whether or not its path matches a route. The span carries `method`, `path`, `version`, `request_id` and, when tracing is on, `trace_id`, plus `status_code` and `latency` (microseconds) once the response is ready. That is the whole access record: no headers, no bodies, no prompts, and the path without its query string (a credential a client puts in a query parameter does not reach the log). `--access-log-fields` adds named optional fields to the record; see [Optional Access-Log Fields](#optional-access-log-fields) for what each one records, and the [Configuration Reference](../reference/configuration.md#logging-configuration) for the flag. When a Symphony table reads the response's output and the reading is not clean, the span also records [`symphony.*` fields](#symphony-outcome-fields).

When the client authenticates with [inbound mTLS](tls.md#require-client-certificates-inbound-mtls), the `http_request` span also records the verified certificate's identity as `client_cert_subject` (the subject distinguished name) and `client_cert_spiffe_uri` (the first `spiffe://` URI subject alternative name, when the certificate carries one); see [Client Identity](tls.md#client-identity).

| Target | Level | Message | When |
|--------|-------|---------|------|
| `smg::request` | INFO | `started processing request` | A request arrives |
| `smg::response` | INFO | `finished processing request` | Any response below 400 |
| `smg::response` | INFO | `finished streaming the response` | A streamed response's body ended; written only when `response_bytes` is among `--access-log-fields`, and records the bytes streamed, known only at the stream's end |
| `smg::response` | WARN | `request failed with client error` | A 4xx response |
| `smg::response` | WARN | `request refused by policy` | A 5xx the gateway itself answered: a preemption's 503 (`policy_preempted`, `scheduler_preempted`), a rate-limit or hold refusal (`policy_rate_limit_exceeded`, `policy_hold_full`, `policy_hold_timeout`) that a policy answers with a 5xx instead of its default 429, or an [overload-protection shed](../concepts/reliability/overload-protection.md) (`worker_overload_protection_shed`) whose line the routing layer did not already write; the line carries the refusal's code as `error_code` |
| `smg::response` | ERROR | `request failed with server error` | Any other 5xx response; a worker's own 5xx logs here even when it carries one of the codes above or the `X-SMG-Preempted` header |
| `smg::response` | ERROR | `response stream failed after the head was sent` | The response body failed after streaming began |
| `smg::response` | INFO | `client closed the connection before the response` | The client disconnected before the gateway answered; logged with `status_code` 499 |
| `smg::response` | INFO | `client closed the connection before the response stream ended` | The client disconnected while the response body was still streaming |
| `smg::response` | DEBUG | `request refused; reported by the refusing router` | A refusal the routing layer already logged with its own WARN line |

The logging layer writes one ERROR line per 5xx response, unless the 5xx is the gateway's own policy refusal or preemption: that is a deliberate decision, not a server failure, so its one line is the `request refused by policy` WARN above. A request to an unknown path is answered `404` with error code `unknown_url` and logged like any other client error.

A client that disconnects first — an SDK timeout, a user who navigated away, a proxy cutting an idle stream — is a normal outcome, not a gateway failure, so its one line is INFO. A disconnect before the response takes the place of the response line and records `status_code` 499 and the latency so far; a disconnect mid-stream follows the response line already written when the response head went out. The same lines cover the rare request the server itself dropped unanswered, such as on a handler panic or a connection cut by a forced shutdown. All of these count in `smg_http_responses_total` as a `499` with `error_code="client_closed_request"`; see the [Metrics Reference](../reference/metrics.md#layer-1-http-metrics).

A refusal the gateway answers on its own — for example a 503 `no_available_workers` or a 404 `model_not_found` — is logged by the routing layer as one WARN line with the request ID, the model, and the state of its worker pools, rate-limited while the condition lasts. The response line for such a refusal drops to DEBUG, so a client retrying against a model whose workers are all down does not fill the log with extra error lines per attempt.

### Optional Access-Log Fields

`--access-log-fields` selects optional fields of the access record by name. A selected field is recorded on the request's `http_request` span, so it appears on the request's log lines like any other span field; an unselected field is never written, so without the flag the record keeps exactly the fields described above — nothing that parses the log needs to change.

| Field | Records |
|-------|---------|
| `client_addr` | The address the request came in from, as `ip:port` — the TCP peer. When a proxy or load balancer sits in front of the gateway, this is that proxy's address, not the end client's. |
| `forwarded_for` | The request's `X-Forwarded-For` header as it arrived, unverified; when the header arrives on several lines, they are joined with `, `, keeping every hop in order. The gateway keeps no list of trusted proxies, so this value is never folded into `client_addr` — which hop to believe is the log reader's decision. |
| `user_agent` | The request's `User-Agent` header. |
| `tenant` | The caller's tenant as the serving path resolved it: `auth:<tenant>` from an API key, `header:<tenant>` from a trusted tenant header, `ip:<address>` from the client IP, or `anonymous` — the same canonical tenant keys [tenant rate limiting](../reference/tenant-rate-limiting.md) uses. |
| `key_id` | The API key the request authenticated with, named by its fingerprint: the first 16 hex digits of the key's SHA-256, the same value [`GET /config`](../reference/api/admin.md#effective-configuration) shows. The key itself never reaches the log. |
| `request_bytes` | The request-body bytes the gateway read. |
| `response_bytes` | The response body's length in bytes. A response that declares its length carries it on its response line; a streamed response's bytes are counted as they go out and recorded on the `finished streaming the response` line at the stream's end (the stream's response line carries no count — the length is not known yet). |
| `worker` | The worker that served the request, by its [masked](#worker-address-masking) registered URL. For a prefill/decode pair it names the decode worker, and for gRPC and ZMQ workers it is recorded only on success. The `x-smg-routed-worker-id` [response header](../reference/api/openai.md#response-headers) carries the same value but is sent only when the gateway runs with `--debug-headers`; the log field is recorded either way. |

`user_agent` and `forwarded_for` each carry at most the first 256 bytes of the header's value, cut at a character boundary. `client_addr`, `forwarded_for`, and `user_agent` are known when the request arrives, so they appear on the `started processing request` line as well; the other fields appear from the response line on (a streamed response's `response_bytes` only at the stream's end). A field with nothing to record — no `X-Forwarded-For` header sent, no API key on the request, no worker for the response — is left off the line rather than written empty.

With `response_bytes` selected, a response body that ends early records the bytes that actually went out under a separate key, `response_bytes_sent`, on the line reporting the early end: `client closed the connection before the response stream ended` or `response stream failed after the head was sent`. `response_bytes` always means the body's full length — a response that declared a length keeps it beside the sent count, and a stream cut short, whose full length was never known, records no `response_bytes` at all.

### Worker Address Masking

A worker's registered address may carry a credential — a password in the URL's `user:password@` part or a token in its query string. The startup banner's worker node lines, the [routing decision lines](#routing-decision-logs), the worker registration, replacement, and health lines, and the access record's optional `worker` field all name a worker by its masked address.

Anything in the `user:password@` position is masked whole, a bare username included, because a token is often sent as the username: `http://user:secret@host:8000` and `http://token@host:8000` are both written `http://***@host:8000`. A query or fragment is cut, and an address with none of these parts is written unmasked.

When the reachability probe at registration cannot reach a worker, or an HTTP router's dispatch or relay of a request to a worker fails, the failure text names the worker by the same masked address and carries the transport's reason without the request URL, so these error texts carry no registered credential.

### Symphony Outcome Fields

When a [Symphony table](../concepts/architecture/grpc-pipeline.md#symphony-parsing) reads a response's output and the reading is not clean, the `http_request` span records the reading as `symphony.*` fields. A reading of a gRPC response that panics in the gateway is recorded the same way, as a `panicked` reading, whichever parser was reading — the tool and reasoning parsers included, not only a Symphony table:

| Field | Value |
|-------|-------|
| `symphony.table` | The table that read the output; `none` for a `panicked` reading where no table had read it |
| `symphony.outcome` | `malformed` (the table refused part of the output or kept a stray marker as text), `empty` (whitespace and framing alone), `unknown_tool` (a call named a function the request did not declare), `failed` (the output could not be read and the request answered with an error), or `panicked` (the reading itself failed in the gateway). Never `clean`: a clean output records nothing |
| `symphony.choice` | The choice whose reading is recorded; absent for a `failed` or `panicked` reading |
| `symphony.reason` | The first malformed run's reason, such as `unterminated_region` (`unknown_tool` for an `unknown_tool` outcome); absent where the outcome names none (`empty`, `failed`, `panicked`) |
| `symphony.bytes` | The output's bytes read; absent for a `panicked` reading |
| `symphony.malformed_bytes` | The bytes in the runs the table refused; absent when there were none |
| `symphony.finish` | The engine's finish (`stop`, `length`, `tool_calls`, `abort`, `other`); when the request forbade calls with `tool_choice: none`, a `tool_calls` finish is recorded as the `stop` the client gets; absent where the output never reached one (`failed` and `panicked` readings) |

The fields are recorded when the output ends, once per request: the first reading that was not clean stands, and a later choice's reading of the same request does not replace it, so the span never mixes two readings' fields. A `panicked` reading is the one exception — caught at the request's boundary, its outcome and table overwrite an earlier reading's, while the earlier reading's other fields stay as recorded. Every line logged under the span from that point carries the fields, and with [tracing](monitoring.md#opentelemetry-tracing) on they are exported as attributes of the request span, so a request can be found by its outcome, table, or reason even when the reader's own WARN line about the output was rate-limited away. Nothing is added to the response itself: the client receives the same bytes whatever was recorded.

A whole response's output is read before its response line is written, so its `finished processing request` line carries the fields. A streamed response's line goes out with the response head, before the body drives the reading, so it never carries them; the `finished streaming the response` end line (written when `response_bytes` is among `--access-log-fields`) goes out at the stream's end and does carry them.

### Health Probe Logs

Requests to `/health`, `/readiness`, and `/liveness` log both lines at DEBUG, whatever the status; the response line reads `finished probe request`. A `503` from `/readiness` while workers are still loading is an expected state, so polling probes do not fill the log with ERROR lines. Probes served on the dedicated `--health-check-port` listener bypass the logging layer entirely.

### Other Structured Logs

| Target | Level | Message | When |
|--------|-------|---------|------|
| `smg::policies::*` | DEBUG | Routing decisions | See [Routing Decision Logs](#routing-decision-logs) |
| `smg::audit` | INFO | `control_plane_audit`, `control_plane_mutation` | Control-plane requests, when control-plane authentication is configured: every request gets an admission line (`control_plane_audit`), and each admitted request other than a `GET` or `HEAD` also gets an outcome line (`control_plane_mutation`) with the handler's status; see [Audit Log Format](../concepts/security/authentication.md#audit-log-format) for the fields. The Rust binary logs them by default (turn off with `--disable-audit-logging`); the pip `smg launch` logs them only with `--control-plane-audit-enabled` |
| `smg_rl` | INFO | `rl.proxy`, `rl.fanout` | RL control plane calls, with `--enable-rl` |

---

## Routing Decision Logs

At DEBUG, the cache-aware, sticky-session, and prefix-hash policies log one structured line per selection decision, naming the branch taken and the worker chosen, so you can see why a request landed on a given worker; the `worker` field is the worker's [masked address](#worker-address-masking). `least_load` and `power_of_two` log a [plain selection line](#plain-selection-line) instead, and `random`, `round_robin`, and `consistent_hashing` log no selection line at all.

The lines are off at the default `info` level. Turn them on for the policy targets only:

```bash
RUST_LOG=warn,smg=info,smg::policies=debug smg launch --worker-urls http://worker:8000 --policy cache_aware
```

| Message | Target | Fields |
|---------|--------|--------|
| `Cache-aware selection` | `smg::policies::cache_aware` | `index` (`tree` or `hash`), `branch`, `worker`, `model_id`; tree decisions add `matched_ratio`, `threshold`, `matched_units`, `input_units` (the lengths of the matched prefix and the request, in UTF-8 bytes for the string tree and tokens for the token tree) and `credited_units` (`matched_units` when `branch` is `tree_match`, otherwise `0`); hash decisions add `level` |
| `Sticky routing decision` | `smg::policies::registry` | `source` (`rid` or `header`), `key`, `branch`, `worker`, `model_id` |
| `Prefix-hash selection` | `smg::policies::prefix_hash` | `branch`, `level`, `worker`, `model_id` |
| `<policy> selected <worker> (score <score>, in_flight <count>)` | `smg::policies::least_load` | None — `least_load` and `power_of_two` put their values in the message text; see [Plain Selection Line](#plain-selection-line) |

Branch values:

- **Cache-aware, tree index**: `tree_match`, `spill`, `expected_wait_fallback`, `first_healthy_fallback` — the values `smg_cache_aware_policy_branch_total` records for tree decisions.
- **Cache-aware, hash index**: `hash_hit`, `hash_spill`, `short_request` (shorter than the smallest `--cache-boundaries` value), `expected_wait_fallback`, `kv_pressure_expected_wait`.
- **Cache-aware under KV-cache imbalance, outside hash mode**: `kv_pressure_expected_wait`; this line has no `index` field. In hash mode the same branch appears as an ordinary hash-index line.
- **Sticky sessions** (`--routing-key-override`): `occupied_hit`, `occupied_miss`, `vacant`, `cap_respill`, `no_healthy_workers`. `key` is the internal map key, which combines the model, the PD leg, and the routing key.
- **Prefix hash**: `ring_hit`, `load_balance_walk`, `fallback_least_load`, `no_routing_key`, `no_healthy_workers`.

When cache-aware routing uses KV events, each decision logs one `Event-driven routing` line with `branch` (`event_hit` — the chosen worker holds overlapping blocks; `event_spill` — some worker held an overlap but the chosen one holds none; `event_miss` — no worker held any), `worker`, `overlap_blocks`, `request_blocks`, `policy`, and `model_id`. A warm-up pick logs `Cache miss routed to a warming worker` or `Cache hit diverted to a thin worker` instead.

See the [Metrics Reference](../reference/metrics.md#routing-policy-metrics) for the matching decision counters.

### Plain Selection Line

`least_load` and `power_of_two` log one plain DEBUG line per selection, with the values in the message text rather than in structured fields:

```
least_load selected http://***@worker:8000 (score 12.3400, in_flight 3)
```

The message names the selecting policy, the chosen worker's [masked address](#worker-address-masking), the worker's score, and its in-flight request count. The score is the [expected-wait score](../concepts/routing/load-balancing.md#expected-wait-score), except under `power_of_two`'s [`resident_tokens` metric](../concepts/routing/load-balancing.md#comparison-metric), where it is that metric's resident-token score.

When only one worker is eligible, either policy takes it directly and logs no line.

Both policies write the line under the `smg::policies::least_load` target, so a `RUST_LOG` directive naming `smg::policies::power_of_two` enables neither policy's line; the `smg::policies` directive above covers both.

Cache-aware logs the line too: once its routing branch has fixed the candidate set, it picks the final worker by the same expected-wait score, so every cache-aware selection also logs a `cache_aware selected …` line. The plain line appears beside the decision's `Cache-aware selection` line, or beside the event-driven or warm-up line of a KV-event decision (see the cache-aware policy's [Debug Logs](../concepts/routing/cache-aware.md#debug-logs)). The cache-aware copy also goes to the `smg::policies::least_load` target, so a directive enabling `smg::policies::cache_aware` alone shows the structured lines but not this one.

---

## Multimodal Timing Logs

`--log-mm-timing` logs per-request multimodal timing at INFO. Each line's message starts with `smg_mm_timing`, followed by the stage:

| Message | Contents |
|---------|----------|
| `smg_mm_timing process_multimodal_plan` | Media counts (`image_count`, `audio_count`, `video_count`, `video_frame_count`), per-phase times (`media_fetch_decode_ms`, `config_lookup_ms`, `preprocess_ms`, `token_expand_ms`, `total_ms`), and token counts before and after placeholder expansion (`original_tokens`, `expanded_tokens`) |
| `smg_mm_timing mm_tensor_payload_inline`, `smg_mm_timing mm_shm_write` | Tensor transport: inline sends and shared-memory writes |
| `smg_mm_timing assemble_tokenspeed`, `smg_mm_timing assemble_tokenspeed_item`, `smg_mm_timing tokenspeed_shm_write_direct` | TokenSpeed request assembly |
| `smg_mm_timing video_decode_backend`, `smg_mm_timing video_tempfile_write` | Video decoding (target `llm_multimodal::media`) |

```bash
smg launch --worker-urls grpc://worker:50051 --model-path Qwen/Qwen2.5-VL-7B-Instruct --log-mm-timing
```

The older `SMG_LOG_MM_TIMING` environment variable (`1`, `true`, `yes`, or `on`) still turns the logs on when the flag is absent, but it is deprecated: SMG logs a warning, and support ends in the next minor release.

The timing lines do not record where each request's media is processed; the `smg_mm_processing_total` metric counts that, labeled with the model, the processing location (`router` or `worker`), and the reason. See the [Metrics Reference](../reference/metrics.md#multimodal-metrics) for the reason values and [Multimodal](../concepts/architecture/multimodal.md) for the processing pipeline.

---

## File Logging

Enable persistent log files with automatic daily rotation.

### Enable File Logging

```bash
smg launch \
  --worker-urls http://worker:8000 \
  --log-dir /var/log/smg \
  --log-level info
```

### Features

- **Same content as stdout**: plain text or JSON (with `--log-json`), without ANSI colors
- **Daily rotation**: a new file starts at midnight UTC
- **File naming**: `smg.YYYY-MM-DD`, with no extension
- **No deletion**: old files are kept; see [Log Rotation](#log-rotation)
- **Non-blocking I/O**: dedicated writer threads write the files and stdout; a writer that falls more than 128,000 lines behind drops new lines for its sink rather than slowing requests
- **Batched writes**: the writer threads write in batches, not one write per line. The first line after a quiet moment opens a 5 ms window, and the lines queued within it leave in one write, whole and in order; a batch that reaches 64 KiB is written immediately, window or not. Only the writer thread waits for the window; when you tail stdout or a log file, the batching delays a line's appearance by at most 5 ms
- **Shutdown flush**: a clean shutdown flushes the queued lines and the batch still being gathered; a process that dies without one loses at most one 5 ms window of lines, on top of what sat in its writer queue
- **Dropped-line reporting**: drops are counted per sink in the `smg_log_dropped_lines` metric; while drops continue, SMG logs a WARN line every 30 seconds (`log lines dropped: the writer queue was full`, with the total and the count since the last report); see the [Metrics Reference](../reference/metrics.md#log-writer-metrics)
- **Directory creation**: SMG creates the directory if it does not exist

### Log Directory Requirements

An existing `--log-dir` must be a directory SMG can write. A missing one is created at start-up, so it must sit under a directory SMG can write; a relative path resolves against the working directory.

Any other path — an existing file, a directory SMG cannot write, a path under a file or under an unwritable directory — is refused at startup with a configuration error naming `log_dir`, the path, and the reason, before the gateway binds its port.

### Example Directory Structure

```
/var/log/smg/
├── smg.2026-09-22
├── smg.2026-09-23
└── smg.2026-09-24
```

---

## Docker Logging

### Basic Configuration

```yaml title="docker-compose.yml"
services:
  smg:
    image: lightseekorg/smg:latest
    command: >
      --worker-urls http://worker:8000
      --log-json
    logging:
      driver: json-file
      options:
        max-size: "100m"
        max-file: "3"
```

### Production Configuration

```yaml title="docker-compose.yml"
services:
  smg:
    image: lightseekorg/smg:latest
    command: >
      --worker-urls http://worker:8000
      --log-level info
      --log-json
      --log-dir /var/log/smg
    volumes:
      - smg-logs:/var/log/smg
    logging:
      driver: json-file
      options:
        max-size: "50m"
        max-file: "5"

volumes:
  smg-logs:
```

The image runs as the non-root user `smg` (UID 65532), so `--log-dir` must be writable by that user. `/var/log/smg` does not exist in the image, so Docker creates the new named volume owned by root; change its owner to UID 65532 before the first start, or SMG refuses to start with a configuration error naming `log_dir` as not writable (see [Log Directory Requirements](#log-directory-requirements)).

---

## Kubernetes Logging

### Basic Pod Logging

```bash
# Follow logs
kubectl logs -n inference -l app=smg -f

# Previous container logs
kubectl logs -n inference -l app=smg --previous

# All containers in pod
kubectl logs -n inference <pod-name> --all-containers
```

### Deployment Configuration

```yaml title="smg-deployment.yaml"
apiVersion: apps/v1
kind: Deployment
metadata:
  name: smg
spec:
  template:
    spec:
      containers:
        - name: smg
          args:
            - --worker-urls=http://worker:8000
            - --log-level=info
            - --log-json
```

To turn on debug output for one area only, set `RUST_LOG` on the container (for example `warn,smg=info,smg::policies=debug`); it replaces the `--log-level` filter.

---

## Log Aggregation

### Grafana Loki

```yaml title="promtail-config.yaml"
server:
  http_listen_port: 9080

clients:
  - url: http://loki:3100/loki/api/v1/push

scrape_configs:
  - job_name: smg
    kubernetes_sd_configs:
      - role: pod
    relabel_configs:
      - source_labels: [__meta_kubernetes_pod_label_app]
        regex: smg
        action: keep
      - source_labels: [__meta_kubernetes_pod_label_app]
        target_label: app
      - source_labels: [__meta_kubernetes_namespace]
        target_label: namespace
      - source_labels: [__meta_kubernetes_pod_name]
        target_label: pod
    pipeline_stages:
      - json:
          expressions:
            level: level
            target: target
            request_id: span.request_id
      - labels:
          level:
          target:
```

### Elasticsearch + Fluentd

```yaml title="fluentd-config.yaml"
<source>
  @type tail
  path /var/log/containers/smg*.log
  pos_file /var/log/fluentd-smg.pos
  tag smg.*
  <parse>
    @type json
  </parse>
</source>

<filter smg.**>
  @type parser
  key_name log
  <parse>
    @type json
    time_key timestamp
    time_format %Y-%m-%d %H:%M:%S
    utc true
  </parse>
</filter>

<match smg.**>
  @type elasticsearch
  host elasticsearch
  port 9200
  index_name smg-logs
  include_timestamp true
</match>
```

SMG's `timestamp` has second precision and no time-zone suffix; it is always UTC. The filter above parses it as the event time, and `include_timestamp` stores that time as `@timestamp`.

---

## Log Queries

### Loki/LogQL

LogQL's `json` parser flattens nested fields with `_`, so the request ID is `span_request_id`.

```logql
# All SMG logs
{app="smg"}

# Error logs only
{app="smg"} | json | level="ERROR"

# Specific request
{app="smg"} | json | span_request_id="chatcmpl-4qD9pXvR2mT7sLk0aZ3nB8wE"

# Server errors returned to clients
{app="smg"} | json | target="smg::response" | level="ERROR"

# Cache-aware decisions that spilled away from the prefix holder (needs smg::policies=debug)
{app="smg"} | json | message="Cache-aware selection" | branch="spill"

# Multimodal timing (needs --log-mm-timing)
{app="smg"} |= "smg_mm_timing"
```

### Elasticsearch/Kibana

```json
{
  "query": {
    "bool": {
      "must": [
        { "match": { "target": "smg::response" } },
        { "match": { "level": "ERROR" } }
      ],
      "filter": [
        { "range": { "@timestamp": { "gte": "now-1h" } } }
      ]
    }
  }
}
```

---

## OpenTelemetry Integration

When OpenTelemetry is enabled, the gateway's request events are logged at a higher level:

| OTEL Enabled | Event Level | Behavior |
|--------------|-------------|----------|
| Yes | INFO | Exported to OTLP collector |
| No | DEBUG | Not exported (local only) |

These are the HTTP routers' `Sending request`, `Sending concurrent requests`, and `Received concurrent requests` events, which are attached to the request's trace. Other log lines are not sent to the collector; only the request spans and these events are exported. See [OpenTelemetry Tracing](monitoring.md#opentelemetry-tracing).

```bash
# Enable OTEL with logging
smg launch \
  --worker-urls http://worker:8000 \
  --enable-trace \
  --otlp-traces-endpoint localhost:4317 \
  --log-level info
```

---

## Request Correlation

### Request ID Propagation

Every request gets an ID, even one whose path matches no route. SMG takes it from the first of these request headers that is present: `x-request-id`, `x-correlation-id`, `x-trace-id`, `request-id` (replace the list with `--request-id-headers`). Otherwise it generates one with an OpenAI-style prefix (`chatcmpl-`, `cmpl-`, `gnt-`, `resp-`, `msg_`, or `req-`) followed by 24 random letters and digits. The ID is returned in the `x-request-id` response header and recorded as `request_id` on the request's `http_request` span, so it appears on the lines logged while the request is handled, as long as SMG logs at `info` or more verbose.

A response to a request in the [Messages API's shape](../reference/api/messages.md#response-headers) — one on a `/v1/messages` route, or on any endpoint called with the `anthropic-version` header the Anthropic SDKs send on every call — carries the same ID in the `request-id` response header as well: the header those SDKs read as `_request_id` on a success and as an error's `request_id`. A `request-id` the response already carries, such as a relayed upstream's ID or a [thread turn's echoed `rid`](../reference/api/messages.md#request-ids-on-thread-turns), is kept; `x-request-id` always carries the gateway's ID.

An inbound ID is honored only when it is 1 to 128 visible-ASCII characters. Any other value — longer, empty, or containing a space, control character, or byte outside ASCII — is dropped and replaced with a generated ID. The dropped value itself is never echoed or logged — the DEBUG line noting the drop gives the header's name and the value's length, not the value — so a client cannot grow the response header or the log records beyond that bound. When the header is sent more than once, only its first value is considered.

SMG rewrites the matched request header to carry the chosen ID as its only value, so a worker that reads or forwards the header sees the same ID the gateway logs and echoes; a dropped or repeated value travels no further than the gateway.

```bash
# Send request with custom ID
curl -H "X-Request-ID: my-trace-123" \
  -H "Content-Type: application/json" \
  http://localhost:30000/v1/chat/completions \
  -d '{"model": "llama", "messages": [{"role": "user", "content": "Hi"}]}'
```

Backend (engine) request ids derive from the same id, so gateway and worker
logs correlate: gRPC requests are dispatched as `{request-id}-{uuid}` (the
suffix keeps retries and tool-loop iterations unique), and the response body
`id` matches. A protocol-level `rid` field (chat, completions, messages,
generate, embeddings, classify) overrides this and is used verbatim outside
PD mode.

### Trace a Request

```bash
# Find all logs for a request
kubectl logs -n inference -l app=smg | grep "my-trace-123"

# In Loki
{app="smg"} | json | span_request_id="my-trace-123"
```

---

## Log Rotation

### File Retention

SMG starts a new file at midnight UTC but never deletes old ones. Prune them on a schedule, for example from cron:

```bash
# Delete SMG log files older than 7 days
find /var/log/smg -name 'smg.*' -mtime +7 -delete
```

### Docker

```yaml
logging:
  driver: json-file
  options:
    max-size: "100m"
    max-file: "5"
```

---

## Verification

```bash
# Check log output
smg launch --worker-urls http://worker:8000 --log-level debug | head -20

# Verify JSON format (the startup banner before the logs is plain text, so skip non-JSON lines)
smg launch --worker-urls http://worker:8000 --log-json | jq -R 'fromjson?'

# Test log level filtering: no INFO lines should appear (stop with Ctrl-C)
smg launch --worker-urls http://worker:8000 --log-level warn | grep INFO

# Check file logging
smg launch --worker-urls http://worker:8000 --log-dir /tmp/smg-logs &
ls -la /tmp/smg-logs/
```

---

## Troubleshooting

??? question "No logs appearing"

    1. Check log level is not too restrictive:
    ```bash
    smg launch --log-level debug ...
    ```

    2. The gateway logs to stdout, not stderr (the Python launchers may print their own messages to stderr):
    ```bash
    smg launch --worker-urls http://worker:8000 | head
    ```

    3. Check RUST_LOG isn't overriding:
    ```bash
    unset RUST_LOG
    smg launch --log-level info ...
    ```

    4. An unusable `--log-dir` does not silently disable logging: SMG refuses to start with a configuration error naming `log_dir`, so a gateway that is running still logs to stdout; see [Log Directory Requirements](#log-directory-requirements).

??? question "Logs not in JSON format"

    1. Ensure `--log-json` flag is set:
    ```bash
    smg launch --log-json --worker-urls http://worker:8000
    ```

    2. Lines printed before logging is set up are plain text: the startup banner goes to stdout ahead of the JSON logs, and startup errors, such as a refused `--log-dir`, go to stderr

??? question "File logs not appearing"

    1. Check directory exists and is writable:
    ```bash
    mkdir -p /var/log/smg
    chmod 755 /var/log/smg
    ```

    2. Verify `--log-dir` flag is set correctly

    3. Files are named `smg.YYYY-MM-DD` with no `.log` extension, so a `*.log` glob does not match them

??? question "Log aggregator not receiving logs"

    1. Verify JSON format is enabled
    2. Check network connectivity to aggregator
    3. Verify log format matches parser expectations: span fields such as `request_id` are nested under `span`, and `timestamp` uses `%Y-%m-%d %H:%M:%S` in UTC

---

## What's Next?

- [Monitoring](monitoring.md) — Metrics, tracing, and alerting
- [Configuration Reference](../reference/configuration.md) — Full CLI options

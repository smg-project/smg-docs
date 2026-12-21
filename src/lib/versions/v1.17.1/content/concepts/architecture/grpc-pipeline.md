---
title: gRPC Pipeline
---

# gRPC Pipeline

When workers connect over gRPC, SMG runs the whole OpenAI-compatible serving pipeline itself. It renders the chat template, tokenizes, builds constrained-decoding grammars, detokenizes, extracts reasoning, parses tool calls, and runs MCP tool loops. Workers only run inference on token IDs. Workers on the [ZMQ direct backend](../../getting-started/zmq-workers.md) go through the same pipeline.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-comment-processing: Chat Templates

Jinja2 chat templates for most models, plus native prompt encoders for DeepSeek-V3.2, V4 and V4.1, Kimi-K3 and K3.1, GLM-5.3 and Inkling2 checkpoints.

</div>

<div class="card" markdown>

### :material-memory: Tokenization Caching

Optional L0 (exact match) and L1 (prefix) caches skip re-encoding prompt content the gateway has already seen.

</div>

<div class="card" markdown>

### :material-brain: Reasoning Extraction

The model's Symphony table moves chain-of-thought into `reasoning_content` for DeepSeek, Qwen, Kimi, GLM, MiniMax, Nemotron, and more.

</div>

<div class="card" markdown>

### :material-function: Tool Call Parsing

50 Symphony tables turn each model family's native call format into OpenAI `tool_calls`. MCP tools run in the gateway.

</div>

<div class="card" markdown>

### :material-lock-check: Constrained Decoding

XGrammar structural tags and JSON schemas make forced tool calls and structured outputs match the declared schemas.

</div>

</div>

---

## Pipeline Architecture

<div class="architecture-diagram" markdown>

![gRPC Pipeline Architecture](../../assets/images/grpc-pipeline.svg)

</div>

<div class="grid" markdown>

<div class="card" markdown>

### :material-lightning-bolt: gRPC Mode

**Gateway = Full Server**

SMG handles tokenization, chat templates, tool parsing, MCP loops, and detokenization. Workers run raw inference.

</div>

<div class="card" markdown>

### :material-swap-horizontal: HTTP Mode

**Gateway = Smart Proxy**

SMG handles routing, load balancing, and failover. Workers run full OpenAI-compatible servers.

</div>

</div>

### Responsibility Comparison

| Capability | gRPC Mode (Gateway) | HTTP Mode (Worker) |
|------------|--------------------|--------------------|
| Chat template | Gateway | Worker |
| Tokenization | Gateway (cached) | Worker |
| Constrained decoding (XGrammar) | Gateway builds, worker enforces | Worker |
| Cache-aware routing key | Token IDs from the gateway's tokenizer | Request text, or token IDs when the request is pre-tokenized |
| Reasoning extraction | Gateway | Worker |
| Tool call parsing | Gateway | Worker |
| MCP execution (Responses API) | Gateway | Not handled by the gateway |

The same pipeline serves Chat Completions, the Messages API and the Responses API, gpt-oss models included: a gpt-oss prompt renders through the model's own chat template like any other model's, and its output reads with the `gpt_oss` [Symphony table](#which-table-reads-a-model), which the model's card marks ahead of every parser override, flag and alias.

---

## Parser Selection

The gateway reads every Chat Completions, Messages API and Responses API response with a [Symphony table](#symphony-parsing): one description of the model's output format that yields the reasoning, content and tool calls together. Which table reads a model resolves from these sources, in order (the full rules are under [Which Table Reads a Model](#which-table-reads-a-model)):

1. **The model's own cards**: a model whose cards mark a table — the gpt-oss family — reads with it ahead of every name.
2. **Per-model override**: the `tool_parser` / `reasoning_parser` of the model's card on its workers.
3. **`--tool-call-parser`** (or `hf` in either flag), for every model without an override.
4. **Symphony's registry**: a checkpoint the registry knows reads with its family's table.
5. **`--reasoning-parser`** set alone, for the models the registry does not know.
6. **`--model-alias`**: an alias that is a listed checkpoint's name, when nothing else names a reader and the registry does not know the served name.
7. **The `plain` table**: everything the model writes stays `content` — no reasoning or call extraction.

A parser name — in a flag, a worker label or a model card — is a [table's name](#table-names) or `hf`, the [response template's table](#the-hf-name-the-response-templates-table). Names are read trimmed of surrounding whitespace and without regard to ASCII case; dots and underscores are part of the name (`deepseek_v4.1`, not `deepseek-v41`). One name selects the table for both channels — the thought and the calls — so one is enough; when a source sets both, the tool-call name decides.

The gateway checks the names when it starts: any other value stops startup with `unknown tool-call parser '<name>'` or `unknown reasoning parser '<name>'` — parser names from other launchers, such as `deepseek_r1` or `qwen_xml`, name no table. The pip `smg launch` rejects such a name earlier, as an invalid choice. `hf` binds the two names together: when one flag or override names `hf`, the other must name `hf` or nothing, and the refusal says the `hf`-named parser reads with the model's response template.

### Per-Model Overrides

The process-wide flags suit a gateway that serves one model family. To serve several families from one gateway, give each model its own table when you register its workers. Either form works:

- **Labels**: `tool_parser` and `reasoning_parser` keys in the worker's `labels`.
- **Model card**: `tool_parser` and `reasoning_parser` fields on an explicit entry in the worker's `models` list. An explicit card keeps its own values; labels only fill the fields it leaves empty.

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -d '{
    "url": "grpc://coder-worker:50051",
    "models": [
      {"id": "my-coder", "tool_parser": "qwen3_tagged"}
    ]
  }'
```

Registration fails if an override names an unknown parser (`worker <url> declares a parser override for model '<id>' the gateway cannot read with: unknown tool-call parser '<name>'`). Workers of the same model should agree. If they don't, for example during a rolling upgrade, SMG logs a warning at registration and uses the lexicographically smallest name. Kubernetes service discovery sets no parser labels, so discovered workers read with the registry's tables, the flags and the aliases. See the [Admin API](../../reference/api/admin.md) for the worker endpoints.

!!! tip "Served names the registry doesn't know"
    The registry matches exact repository names. A model served under an in-house name such as `my-coder`, or a renamed or quantized checkpoint such as `Qwen3-8B-FP8`, matches nothing and falls back to the `plain` table unless a flag, an override or a [`--model-alias`](#which-table-reads-a-model) names its table.

---

## Chat Templates and Native Renderers

In gRPC mode the gateway builds the prompt text itself. Most models use a Jinja2 chat template. An explicit template wins: a model card's `chat_template` path first, then `--chat-template`. Otherwise SMG searches the model directory in this order: a `chat_template.jinja` file, then the `chat_template` field of `tokenizer_config.json`, then the legacy `chat_template.json` file (read only when `tokenizer_config.json` carries no template), and finally any other `.jinja` file.

The `chat_template` field of `tokenizer_config.json` may also hold a list of named templates, read the way HuggingFace Transformers reads it: the `default` entry renders a plain request, and the `tool_use` entry renders a request that declares tools. A template file replaces the config's templates, named ones included.

A checkpoint may also ship a processor `chat_template.json` beside the tokenizer's template. Requests without tools then render through the processor's template, and requests with tools keep the tokenizer's — provided the processor file compiles, differs from the tokenizer's default template, and agrees with it on how a request's thinking is prepared and read, and on how a history tool call's `arguments` are written. When the tokenizer's config names only a `tool_use` template, the processor's template is the default that renders requests without tools, under the same agreement; when the config names no template at all, the processor's template is the model's one template. A processor file that disagrees or does not compile is left unused with a logged warning, and every request renders through the tokenizer's templates. A template given by a model card or `--chat-template` stands alone: the processor file is ignored, unless the given path is the model directory's own `chat_template.jinja`, which counts as the checkpoint's template.

Each template takes message content in one of two formats, read from the template itself: a list of typed content parts (the OpenAI shape), or one string per message. SMG shapes a request's messages into the format of the template that renders it — on a checkpoint whose templates differ, a request that declares tools follows the tools template's format, and every other request the default (or the processor's) one.

That per-request format also decides whether media is accepted when SMG has no multimodal processor for the model (its media can only go to a worker that processes media itself): a content-parts template writes the engine's own media placeholders into the prompt, while a string-format template would render a prompt with no anchor for media that still travels with the request. Such a request is refused with 400 `multimodal_not_supported` before the template renders or any media is fetched — on Chat Completions, the Messages API (`/v1/messages/count_tokens` included) and the Responses API alike (see the [Multimodal Pipeline](multimodal.md#request-flow)).

Templates render with minijinja 2.24, so two Python Jinja2 behaviors work: conditional expressions inside keyword arguments (`namespace(name=x if x else '')`) compile, and booleans and none render as `True`, `False` and `None`.

A checkpoint that ships the Mistral family's `tekken.json` vocabulary file renders its Jinja templates the way the family's reference library builds a prompt: a control token the template writes — `[INST]`, `</s>` and the rest, the `bos_token` and `eos_token` variables it reads included — encodes as its token, while the same spelling typed into a request (message content, tool definitions, documents or `chat_template_kwargs`) stays plain text.

The rule follows the file, whether the gateway loads the `tekken.json` itself or a `tokenizer.json` beside it, and a template given by a model card or `--chat-template` renders under the same rule. It applies only to prompts the gateway renders: a flat encode — [`/v1/tokenize`](../../getting-started/tokenization-and-parsing.md#tokenize) or the Python library's `encode` — still reads a control spelling as its token.

### Python Chat Rendering

A checkpoint with no Jinja template anywhere in the lookup above, and none of the native renderers below, may still ship its own Python encoder: a tokenizer whose `apply_chat_template` is custom code. When the gateway runs with `--trust-remote-code` and loaded the tokenizer from a startup path (`--tokenizer-path` or `--model-path`), SMG renders such a checkpoint's chat prompts by running the checkpoint's own tokenizer code in a `python3` subprocess. Python chat rendering is available through `/v1/chat/completions` only; every other path that renders a chat prompt refuses the request. Without a usable renderer — no template, no `--trust-remote-code`, a tokenizer registered at runtime, or no working `python3` — a chat request fails with an error beginning `The model has no chat template or usable Python chat renderer`.

### Native Renderers

Some checkpoints ship a Python prompt encoder instead of a Jinja template. For these, SMG uses a native Rust port of that encoder, tested against the reference output. The tokenizer picks the renderer from the `config.json` next to the tokenizer files. The DeepSeek, Kimi-K3, Kimi-K3.1 and Inkling2 renderers replace the Jinja template entirely, so `--chat-template` has no effect on those checkpoints. The GLM-5.3 renderer is different: it is a native port of the family's official template, used only while that template is the active one.

| Renderer | Selected when `config.json` has | Thinking key (renderer default) | Native `reasoning_effort` values | Notes |
|----------|----------------------------------|--------------|----------------------------------|-------|
| DeepSeek-V3.2 | architecture `DeepseekV32ForCausalLM` | `thinking` or its `enable_thinking` alias (default off) | None | Renders a `developer` message as a user turn with its content under a `# The user's message is:` heading |
| DeepSeek-V4 | architecture `DeepseekV4ForCausalLM` | `thinking` or its `enable_thinking` alias (default on) | `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` — `minimal` reads as `low`, `medium` and `xhigh` as `high`, `ultra` as `max` | Thinking stays on for every `reasoning_effort` except `"none"` |
| DeepSeek-V4.1 | architecture `DeepseekV41ForCausalLM` or `model_type: deepseek_v41` | `thinking` or its `enable_thinking` alias (default on) | `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` — read as DeepSeek's API reads them (below) | Thinking stays on for every `reasoning_effort` except `"none"`; continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Inkling2 | architecture `Inkling2ForConditionalGeneration` or `Inkling2LoopForConditionalGeneration`, or `model_type: inkling2` or `inkling2_loop` | None — no thinking switch; the effort line always renders | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or a number from 0 to 0.99 (default 0.9) | Selected even when the checkpoint ships a chat template; encodes the prompt piece by piece, so control-token text inside a message stays text; continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Kimi-K3 | architecture `KimiK3ForConditionalGeneration` or `model_type: kimi_k3` | `thinking` or its `enable_thinking` alias (default on) | `low`, `high`, `max` (default `max`; rendered only while thinking is on) | Encodes the prompt piece by piece, so control-token text inside a message stays text; reads tool-call `arguments` as written |
| Kimi-K3.1 | architecture `KimiK31ForConditionalGeneration` or `model_type: kimi_k31` | `thinking` or its `enable_thinking` alias (default on) | `low`, `medium`, `high`, `max` (default `max`; rendered only while thinking is on) | Kimi-K3's encoder with `medium` added to the effort values; all other Kimi-K3 behavior applies |
| Kimi-K2.5 | architecture `KimiK25ForConditionalGeneration` or `model_type: kimi_k25` | From the Jinja template | None | Keeps the Jinja template, but renders tool declarations as TypeScript with a port of the checkpoint's `tool_declaration_ts.py` |
| GLM-5.3 / GLM-5.3-Flash | `model_type: glm_moe_dsa` with architecture `GlmMoeDsaForCausalLM` (GLM-5.3), or `model_type: glm5_next` with `Glm5NextForConditionalGeneration` (GLM-5.3-Flash) — and the active chat template is the family's official one | From the Jinja template | None | A native port of the official template: renders exactly what the template renders; any other template, a replacement included, renders through minijinja instead |

DeepSeek-V4 and V4.1 render a `developer` message as a plain user turn, and Kimi-K3, K3.1 and Inkling2 render it as a system message. While thinking is on, the three DeepSeek renderers drop a developer message that comes before the last user turn, in the same pass that drops the conversation's earlier reasoning. A trailing developer message is itself the last user turn and stays, and a request that declares tools switches the drop off. These rules apply to Chat Completions requests; the [Responses API](../../reference/api/responses.md) folds a `developer` input item into the system prompt before any renderer runs.

A request's `tools` never attach to a developer message. The DeepSeek-V3.2 and V4 renderers put them on the leading system message, inserting an empty one when the conversation opens with another role; DeepSeek-V4.1 puts them on the first system message wherever it sits, inserting an empty leading one only when the conversation has none.

SMG renders every DeepSeek-V4 checkpoint with the same effort table the serving engine's own copy of the encoder carries, whatever the checkpoint's own `encoding/encoding_dsv4.py` says — the engine never reads that file, and neither does SMG. While thinking is on, `low` (or `minimal`) writes no effort prefix, `high` (or `medium` or `xhigh`) writes the "Absolute maximum" prompt, and `max` (or `ultra`) a stronger "Beyond maximum" one; a thinking request that sets no `reasoning_effort` renders `high`'s prompt. Any other value fails the request with an error naming the accepted ones.

DeepSeek-V4.1 revisions are identified from the checkpoint's own `encoding/encoding.py`, and the effort names render a numeric budget line (`Reasoning Effort: {budget} (range 1-100, …)`). Under the refreshed encoder's table — also the fallback without the file (a tokenizer directory streamed from a worker carries no `encoding/`) — `low` renders budget 50, `high` 75 and `max` 100; under the first published encoder, `low` renders 25, `high` 50 and `max` 100. Under either table `minimal` renders `low`'s budget, `medium` and `xhigh` render `high`'s and `ultra` renders `max`'s, as DeepSeek's API reads them, and a thinking request that sets no effort renders `high`'s. A number — the integer budget the checkpoint's own encoder accepts — is refused, as DeepSeek's API refuses it.

A request goes through SMG's DeepSeek request profile when a `/`-separated part of its model name is `deepseek-v4-flash`, `deepseek-v4-pro`, `deepseek-v4.1-flash`, `deepseek-v4.1-flash-1017`, `deepseek-v4.1-flash-1214` or `deepseek-flash` (in any case), as in `deepseek-ai/DeepSeek-V4-Flash`. The profile resolves the thinking toggle once — on unless the request turns it off — and writes the answer to `chat_template_kwargs.thinking` when that key is unset (see [Defaults and Rewrites](../../reference/api/openai.md#defaults-and-rewrites)).

Kimi-K3 and K3.1 append a response-channel stub after the assistant header. The engine receives the stub, but the `prompt_tokens` that clients see leave it out, matching Moonshot's billing.

Kimi-K3.1 takes `medium` through a `chat_template_kwargs.thinking_effort` entry or the `reasoning_effort` field, not through `thinking.effort`, which stays `low`, `high` or `max` on every Kimi-K3-named model (see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). While thinking is on, a `thinking_effort` entry is validated against the checkpoint's own effort list — on Kimi-K3, `medium` fails the request with an error naming the supported values — but a `reasoning_effort` naming an effort the checkpoint lacks gets the default `max` directive instead.

The Inkling2 renderer encodes the prompt by typed segments — each structural token as its checkpoint ID, each text payload as ordinary text. Loading fails unless the checkpoint's tokenizer carries the renderer's control tokens, as special tokens at their fixed IDs.

The Inkling2 renderer has no thinking switch: the effort always renders, as a `Thinking effort level:` system turn placed after the conversation's leading system and developer messages. A named `reasoning_effort` renders its number (`none` 0, `minimal` 0.1, `low` 0.2, `medium` 0.7, `high` 0.9, `xhigh` and `max` 0.99), a numeric value — a number or numeric string from 0 to 0.99 — renders rounded to two decimals, and a request that sets no effort renders 0.9. An unrecognized name or a number outside that range fails the request. In `chat_template_kwargs`, the renderer takes only `reasoning_effort`, `continue_final_message`, `tool_choice` and `response_format`; any other entry fails the request.

A JSON response format (`json_object` or `json_schema`) on an Inkling2 model requires the reasoning kept separate and no partial assistant text: a request that sets `separate_reasoning: false`, or that continues a final assistant message with non-empty text, is refused before the prompt renders. Continuing an empty final assistant message is allowed.

### Thinking and Reasoning Effort

Reasoning controls reach the template as template variables. The request fields are documented in the [OpenAI-Compatible API](../../reference/api/openai.md).

- **Template kwargs**: `reasoning_effort` (or `thinking.effort`, which takes precedence), `tool_choice` and `response_format` are passed to the template as kwargs of the same name. An entry in `chat_template_kwargs` overrides `tool_choice` and `response_format`, but not the effort: a `reasoning_effort` entry applies only when the request sets no effort of its own.
- **Thinking on or off**: `thinking.type` (`enabled` or `disabled`) sets the preference (for how it ranks against a conflicting `reasoning_effort` or `chat_template_kwargs` entry, see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). Without it, a `reasoning_effort` of `"none"` or `"minimal"` means off, with two exceptions: the DeepSeek-V4 and V4.1 renderers keep thinking on for every value but `"none"` (they read `minimal` as `low`), and on MiniMax models `"none"` alone turns thinking off (MiniMax reads `"minimal"` as `low`, with the toggle left to the template's default). SMG writes the preference under the key the template actually reads: `enable_thinking` (Qwen3, GLM, Nemotron), `thinking` (DeepSeek, Kimi), or `thinking_mode` set to `"enabled"` or `"disabled"` (MiniMax-M3). A value you pass for that key in `chat_template_kwargs` wins. The native DeepSeek, Kimi-K3 and K3.1 renderers read an `enable_thinking` entry there as an alias for `thinking`, with the same force; when a request sets both keys, the `thinking` entry decides, except on DeepSeek-V4.1, which rejects a pair that disagrees.
- **Native effort names**: the DeepSeek-V4, V4.1, Kimi-K3, K3.1 and Inkling2 renderers turn the values in the table above into their own effort prompt text.
- **Parser arming**: the model's table follows the same decision. When thinking is on, it starts reading inside the thought, so the prompt and the reader agree.

When a request sets none of these controls, the template's own default stands. For a Jinja template, SMG reads that default from what the template renders, not from its source text. When a template with a thinking switch is loaded or replaced, SMG renders one bare user turn (generation prompt included) three times: with the switch absent, on and off. The three renders share one clock instant, so a template that writes the current time writes the same time in all three. The default is on when the switch-absent render equals the on render alone, and off when it equals the off render alone. A template that opens a `<think>` block only when its switch is defined and true therefore defaults off: an unset switch is not true.

When the renders do not settle the default — one of the three fails, or the switch-absent render equals neither of the others, or equals both (a switch that moves nothing on a bare turn) — SMG reads the default from the template's text instead.

The native renderers that replace the Jinja template have the fixed defaults listed in the table above. Kimi-K2.5 keeps the Jinja template, so the render-based detection applies to it.

---

## Reasoning Parsers

Models that emit thinking tokens before their answer need the chain-of-thought separated from the final answer. The model's [Symphony table](#which-table-reads-a-model) does this: it knows the family's thought markers and moves the text between them into `reasoning_content`. Most families write `<think>` … `</think>`; others have markers of their own — Kimi-K2's `◁think▷` pair, Cohere's `<|START_THINKING|>` / `<|END_THINKING|>`, MiniMax-M3's `<mm:think>` pair, Kimi-K3's XTML `think` channel, Inkling's typed TML blocks.

The table also knows where the thought starts. SMG replays the rendered prompt's tail through the table, so the reading begins in the state the prompt leaves the model in: a thinking request on a family with a thinking switch — Qwen3, GLM, Nemotron, DeepSeek-V4 and V4.1, Kimi-K3 — ends its prompt inside the thought, the table starts there, and the model's first tokens count as reasoning.

### Output Format

Reasoning separation is on by default (`separate_reasoning` defaults to `true`). The extracted text is returned in `reasoning_content`:

```json
{
  "choices": [{
    "message": {
      "role": "assistant",
      "content": "The answer is 42.",
      "reasoning_content": "Let me think step by step..."
    }
  }]
}
```

Set `"separate_reasoning": false` in a request to leave the reasoning text in `content`. When streaming, the table holds back text that might be the start of a marker, such as a trailing `</thi`. At the end of the stream it releases that text to the correct field instead of dropping it. This hold does not delay a chat request's logprobs: the entries still go out with their chunk, the reasoning tokens and the markers included (see [Token Logprobs](#token-logprobs)).

Streaming detokenization holds bytes back in a similar way while a multi-byte character is split across tokens: a token that ends mid-character emits nothing until the character's remaining bytes arrive. When generation itself ends mid-character — for example, when `max_tokens` runs out partway through a character's tokens — the end of the stream releases any complete text the decoder still holds and drops the incomplete trailing character rather than rendering it as a replacement character (`U+FFFD`). Stray invalid bytes that are not the start of a character still render as `U+FFFD`. Non-streaming responses decode the same way: a response cut off mid-character ends at the last complete character.

Decoding the same token IDs all at once — a flat decode, such as a [`/v1/detokenize`](../../getting-started/tokenization-and-parsing.md#detokenize) call — does not drop the incomplete trailing character: its bytes render as replacement characters, and with some tokenizers, characters next to them decode as replacement characters too. Detokenized text can therefore differ from the response text at the very end.

---

## Tool Call Parsers

The model's [Symphony table](#which-table-reads-a-model) turns the family's native call syntax — `<tool_call>` blocks, DSML invocations, XTML channels, Python-style call lists, bare JSON objects — into OpenAI `tool_calls`. [What the Table Reads](#what-the-table-reads) describes when calls are extracted at all; this section describes how an extracted call comes back.

### Parsing Behavior

- **Schema-typed arguments**: a table that reads argument values out of markup rather than from a JSON body types each value by what the request's tool declares — a value such as `75001` whose parameter declares a string stays a string.
- **Special tokens**: when a request carries tools and `tool_choice` isn't `none`, the gateway decodes with special tokens kept, so the table sees the markers it reads. Under a JSON-schema constraint the output has no markers, and the request's own `skip_special_tokens` applies.
- **Streaming**: arguments stream as deltas. Text the table holds as a possible tool call that never becomes one is released as `content` instead of being dropped.
- **Tool call IDs**: `call_` plus 24 hex characters, minted by the gateway. The Kimi families follow Moonshot's format instead: the `kimi_k2` table returns the id the model itself wrote in a call's header (`functions.NAME:N`), and for a model whose name contains `kimi`, a call read without such a header — the `kimi` table's calls, or a forced call under a JSON-schema constraint — gets `functions.NAME:N`, or `NAME_N` when the name also contains `k3`, with `N` counting tool calls across the whole conversation.
- **Logprobs**: parsing never removes a call's tokens from a chat response's logprobs — the call's framing and arguments keep their entries, streamed or not (see [Token Logprobs](#token-logprobs)).

### Tool Execution Flow

1. **Parse**: the model's table extracts calls from the model output. Text outside the calls stays in `content`.
2. **Return**: Chat Completions returns the calls in `tool_calls` with `finish_reason: "tool_calls"`, unless the engine stopped for `length` or an error. The Messages API returns `tool_use` blocks with `stop_reason: "tool_use"`.
3. **Execute (Responses API)**: on `/v1/responses`, the gateway runs calls to MCP tools itself, appends the results to the conversation, and resumes generation. The request's `max_tool_calls`, capped by the gateway, bounds the loop. See [MCP](../extensibility/mcp.md).

---

## Token Logprobs

The tables split the output's text, not its logprobs. On Chat Completions, a request that sets `logprobs: true` gets one entry per generated token, in generation order, as the engine reports them — whichever [Symphony table](#symphony-parsing) reads the output, and wherever each token's text lands. Reasoning text and its markers, tool-call syntax, and markers the table drops all keep their entries. Every entry sits in the choice's `logprobs.content` list, even when the token's text went to `reasoning_content` or `tool_calls`, and carries exactly the number of `top_logprobs` alternatives the request asked for — none when it asked for none.

When streaming, a chunk's entries arrive on its first delta, whether that delta is `content`, `reasoning_content` or a tool call's. A chunk whose tokens produce no delta — one holding only a reasoning opener the table consumed, or a tool call's closing syntax — sends its entries on an empty `delta` instead, so the stream carries every token's entry exactly once even when the text itself is held back or dropped. The two modes differ at a `stop` sequence the gateway matched: a stream's entries end at the match, while a non-streaming response lists every token the engine reported, including any past it.

These rules apply to Chat Completions. The [Responses API](../../reference/api/responses.md) returns logprobs only when a non-streamed request asks for them with `include: ["message.output_text.logprobs"]`, and they cover the final message's output text alone.

---

## Symphony Parsing

The gateway reads a model's output with a **Symphony table**: one description of the model's output format that yields the reasoning, content and tool calls together. Symphony reads Chat Completions, the Messages API and the Responses API on this pipeline; on `/v1/responses` it reads every model turn, the turns of an [MCP tool loop](../extensibility/mcp.md) included.

### Which Table Reads a Model

Ahead of every source stands the table a model's own cards mark. A worker's card for the model that lists the `GptOssForCausalLM` architecture or the `gpt_oss` model type (each as written), or whose ID contains `gpt-oss` in any case, marks the model for the `gpt_oss` table; a worker that lists no card for the requested model marks it when the worker's own model ID contains `gpt-oss`. The marked table reads the model whatever the overrides, the flags and the aliases name.

When a gRPC or ZMQ worker of such a model registers, a warning names the table, the model and each parser name that is set but not asked: the worker's own overrides at every registration, and at the one registration that first marks the model, the gateway's flags and the overrides of the workers registered before it. A name that selects the marked table itself (`gpt_oss`) draws no warning.

For every other model, four sources decide: the model's `tool_parser` / `reasoning_parser` [per-model overrides](#per-model-overrides), the `--tool-call-parser` / `--reasoning-parser` flags, the registry of checkpoints Symphony knows, and the model's [`--model-alias`](../../reference/configuration.md#model-aliases) names. An override decides whenever it names anything; when it names both, the `tool_parser` decides both channels. The flags split around the registry: `--tool-call-parser` — and `hf` in either flag — reads every model without an override, ahead of the registry, while `--reasoning-parser` set alone reads only the models the registry does not know, so the registry's table keeps reading a known family under a fleet-wide reasoning flag (a `--tool-call-parser` beside it puts the flags first). The aliases decide last: when nothing is named for the model and the registry does not know its served name, an alias that is a listed checkpoint's name gives the model that checkpoint's table (below). When every source selects nothing, the model reads with the `plain` table: everything the model writes is `content`, byte for byte — another family's markers stay text, and no reasoning or calls are extracted.

When the registry's table reads a model whose overrides select no reader while a lone `--reasoning-parser` names a different table, registration logs a warning saying so, once per model.

The registry matches the repository name — the text after the last path separator — exactly and without regard to case, under any organization or path: `Qwen/Qwen3-8B`, `qwen3-8b` and a local path ending in `Qwen3-8B` all read with the same table. A renamed or quantized checkpoint the registry does not know, such as `Qwen3-8B-FP8`, matches nothing: the flags read it, or the `plain` table when the flags name nothing; a `--model-alias` can also stand in (below).

A `--model-alias` can stand in for a served name the registry does not list, such as an in-house deployment name. When no parser name is set for the model at all — neither its overrides nor the flags name anything — and the registry does not list its served name, an alias that is a listed checkpoint's name gives the model that checkpoint's table. With `--model-alias Qwen3-8B=team-chat-v1`, a model served as `team-chat-v1` reads with the `qwen3` table. When several aliases of one model are names the registry lists, the first in sorted order gives its table.

The alias is matched as a served name is, by its repository name without regard to case, and only `--model-alias` names count — an `aliases` entry on a worker's model card is not consulted.

When the first worker of a model read this way registers, an `info` log names the table and the alias that gives it. When another listed alias of the model names a different table, a warning follows, naming each such alias with its table; the first in sorted order still decides. To pick the table yourself, name one in the model's [per-model overrides](#per-model-overrides), or in the flags for every model.

### Table Names

The 50 tables are named `qwen3`, `qwen3_tagged`, `qwen3_tagged_direct`, `qwen2.5`, `deepseek_v4`, `deepseek_v4.1`, `seed_oss`, `hy4`, `hy_v3`, `ling`, `iquest`, `olmo3`, `lfm2.5`, `lfm2.5_quoted`, `lfm2.5_single_quoted`, `xlam`, `json`, `minimax_m2`, `minimax_m3`, `steptml`, `mistral_v13`, `llama_nemotron`, `command`, `kimi_k3`, `inkling`, `inkling2`, `minicpm5`, `dots3`, `gemma4`, `function_gemma`, `glm`, `glm4`, `k2_horizon`, `longcat`, `muse_spark`, `sarashina`, `plain`, `deepseek_v3`, `deepseek_v3.1`, `deepseek_v3.2`, `llama4`, `mistral`, `kimi_k2`, `kimi`, `gpt_oss`, `ergo`, `ripple`, `zaya`, `step5` and `beam`. A table's name is valid wherever a parser name is: the flags, worker labels and model cards. No other name is.

A few tables have readings worth knowing:

- The `json` table reads the Llama 3.1/3.2 format: the call object bare or behind `<|python_tag|>`, parallel calls as consecutive objects (`;` or a blank line between them). The tag is read at the output's start only, so an output with prose before the tag stays content whole.
- The `command` table reads Cohere's format: the thought between `<|START_THINKING|>` and `<|END_THINKING|>`, the calls as one JSON list between `<|START_ACTION|>` and `<|END_ACTION|>` (a bare object there is one call), and the answer with its `<|START_RESPONSE|>` / `<|END_RESPONSE|>` markers dropped, along with the whitespace alone before them.
- The `kimi` table is the `kimi_k2` table with a second pair of thought markers: a thought the model opens with `◁think▷` ends only at `◁/think▷`, and everything between the two is the thought, a `</think>` or a call's markers included. A `<think>` … `</think>` thought and the Kimi K2 call block read as on `kimi_k2`. A call's id, though, is the gateway's, never the header's as the model wrote it (see [Tool call IDs](#parsing-behavior)). The registry maps no checkpoint to this table: it reads only the models an operator names it for.
- The `plain` table has no markers at all: everything the model writes is `content`. It is the fallback for models no source selects a table for, and can be named to switch reading off for a model.

### The `hf` Name: the Response Template's Table

The name `hf` (the same name vLLM uses, and the same for both flags) reads each model with the table that the `response_template` in its tokenizer's `tokenizer_config.json` compiles into — transformers' description of how the output splits into a thought, content and tool calls. The table is compiled once per model and tokenizer; registering a new tokenizer under the model compiles it again. A model whose template is missing or does not compile refuses every request that reads with `hf`: 400 with code `invalid_parser_configuration`.

### What the Table Reads

A request's options select a variant of the table rather than a different reader:

- With no tools declared, the table reads without its calls, so call syntax stays in `content` as text. An output is scanned for calls when the request declares tools — an empty `tools` list counts as a declaration, and a tool declared on a message does too — with two exceptions that scan without tools: MiniMax models, whose Chat Completions responses are scanned regardless (see [Provider Profiles](../../reference/api/openai.md#provider-profiles)), and the models the `gpt_oss` table reads.
- With `separate_reasoning: false`, the table reads without its thought, so reasoning stays in `content`. On the Messages API, thinking blocks are always separate, so only the calls vary.

`tool_choice: none` over declared tools selects no variant: the table keeps its calls. Chat Completions and Messages requests render their tools under `none` exactly as under `auto`: the prompt keeps the definitions, and the choice itself is passed to the template. A session that toggles the choice between turns therefore keeps its prompt prefix — and the model may write a call anyway. Models under SMG's DeepSeek request profile (see [Provider Profiles](../../reference/api/openai.md#provider-profiles)) are the exception: their prompt lists only the tools the choice lets the model call, as DeepSeek's own API renders it — no tools under `none`, the named tool alone under a named function — so a session that toggles the choice on these models does not keep its prefix. Only the prompt follows the profile: the constraint and the reader keep the request's own tools, so a call the model writes anyway is still read — and dropped, as below.

The table reads such a call whole, and the gateway drops every call the request's `tool_choice` forbids: under `none`, every call; under `required`, a call to a function the request never declared; under a named function or `allowed_tools`, a call outside the chosen set. None of a dropped call reaches the client as a call or as content; the text around it stays `content`; and a `tool_calls` finish becomes `stop`. Each dropped call increments the per-table counter `smg_symphony_calls_forbidden_total`. On MiniMax models the `none` drop also covers a chat request with no tools declared, since those responses are scanned for calls regardless. Under `auto`, a call to a function the request never declared is not dropped: it goes out as the model named it.

On `/v1/responses`, the prompt does not keep the definitions: that API withholds the request's own function tools under `none` (MCP tools stay offered; a DeepSeek-profile model's prompt lists no tool under `none` here too, the MCP tools included).

### Constraints Under Symphony

When a table reads a request, its structural tag stands in for the constraint of a forced or required `tool_choice`, and for a JSON answer format — a chat JSON `response_format` or a Messages `output_config.format` — so the engine's constrained output is in exactly the syntax the table parses. The engine receives the tag alone, never the tag and a competing constraint.

**A forced call.** The tag is built before a worker is selected. For a family whose rendered prompt ends inside the model's thought, the tag is shaped by where the model's token-generating engines start a grammar — the workers' `constrained_decoding_start` labels, which the servicers advertise from the engine's configuration:

- `after_reasoning` on every worker (an engine that defers the grammar behind its own reasoning parser): the tag holds the bare calls, forced right at the thought's end.
- `first_token` on every worker (an engine that applies the grammar from the first generated token — TokenSpeed always; SGLang without a reasoning parser; vLLM reports either value, from its structured-outputs config): the tag opens with a thought block — free text without the think and call markers, closed by the family's thought-end marker — and the calls follow.
- Mixed or missing labels: free text that writes none of the call markers and isn't required to end with any marker, then the calls — a shape that fits either kind of engine.

A table without a thought to wrap sends its tag as built. A table with no tag for the forced call sends the call's JSON schema instead — a named function's `parameters`, or for `required` an array of `{"name", "parameters"}` objects with the tools' `$defs` carried over — and still reads the response. The same schema stands in where the table's tag would open with free text ahead of the call, when the schema can be built and the tools' `$defs` agree; definitions that conflict across tools fail a `required` choice on a table with no tag, with 400 `invalid_tool_configuration`.

**A JSON answer.** The answer's schema (`json_object` is `{"type": "object"}`) is shaped for the worker selected for the request. An engine labeled `after_reasoning`, one with no label, and a table whose answer opens on free whitespace get the schema alone, as the engine's own JSON-schema constraint. An engine labeled `first_token` gets a tag that lets the model write and close its thought, then holds the answer to the schema; a prompt that already opened the table's answer block holds the rest of the answer to the schema from the first token. A request that continues the assistant's message leaves the schema to the engine's own JSON-schema constraint. Under PD disaggregation the decode worker's label counts, and a retry re-shapes the constraint for the worker it picks.

**The `hf` name.** `hf` refuses what its table cannot both constrain and read, with 400 `invalid_parser_configuration`: a forced call or a JSON answer format its table has no tag for, a `regex` or `ebnf` constraint, and `continue_final_message` combined with a tag, since a tag writes a turn from its start.

These `hf` rules have one exception: a worker whose [`constrained_decoding` policy](#grammar-on-auto-tool-choice) is `always` and whose `constrained_decoding_start` label is `first_token` — an engine that takes a grammar on every turn and starts it at the first generated token. gRPC engines can report both in server info, and under PD disaggregation the decode worker's settings count.

When such a worker serves an `hf`-read request whose table can spell a whole turn (its calls name the tool they call), one grammar holds the whole turn instead: the thought, then either calls to the tools the `tool_choice` allows, each held to its schema, or the answer, with the request's answer format — a JSON `response_format` or Messages `output_config.format`, a `regex`, or an `ebnf` — composed into the grammar rather than sent beside it. A prompt that continues the assistant's message can take this grammar too: it resumes where the prompt leaves the model, inside or past its thought, or inside an answer or a call the prompt opened.

The whole-turn grammar refuses what it cannot hold, with 400 `invalid_parser_configuration`: a declared tool or parameter name the calls cannot carry, a `strict: true` tool it would hold to its schema more loosely, an `ebnf` in Lark's syntax (write it as xgrammar's `root ::= ...`), and, under `auto`, a strict tool or `parallel_tool_calls: false` together with the request's own `regex` or `ebnf`.

On any other worker — the default `requested` policy, or a `constrained_decoding_start` of `after_reasoning` or missing — and wherever the whole turn's grammar cannot start, the rules above stand.

A chat `structural_tag` response format is not an answer format a table stands in for: no answer tag, [`auto` tag](#grammar-on-auto-tool-choice) or whole-turn grammar is shaped over the client's own tag; `hf` does not refuse it the way it refuses a `regex` or an `ebnf`; and the engine receives it as it arrived (see [Combining with Structured Output](#combining-with-structured-output)). A forced or required `tool_choice` still follows the rules above, so a table that constrains the call sends the table's tag in place of the client's.

### Grammar on `auto` Tool Choice

A worker whose `constrained_decoding` policy is `always` — set as a [worker label or spec field](../../reference/api/admin.md#worker-spec), or reported by the engine itself — tells the gateway its engine takes a grammar on every turn. When a table reads a chat or Messages request that allows calls under `auto` (or no `tool_choice`), the gateway then sends the table's tag for the request's callable tools: no call required, at most one when `parallel_tool_calls` is `false` (Messages: `disable_parallel_tool_use`). The default policy, `requested`, sends a grammar only when the request asks for one.

Nothing is sent, and nothing refused, when the request carries a constraint of its own (a JSON or `structural_tag` `response_format`, a Messages `output_config.format`, a `regex`, an `ebnf`), has no callable tools, forbids calls with `tool_choice: none`, continues the assistant's message, or the table has no tag for the calls. On an `hf`-read model, a worker whose engine starts its grammar at the first token gets the [whole-turn grammar](#constraints-under-symphony) in this tag's place, where that grammar starts.

Under PD disaggregation the decode worker's policy applies. The gateway decides the constraint on the worker selected for the request, and a retry re-shapes the tag for the worker it picks. When the policy chose the constraint — this tag, or the whole-turn grammar — a retry re-selects only workers that decide it the same way; a constraint the request itself asked for suits any worker.

---

## Constrained Decoding (XGrammar)

When a request forces a tool call or asks for structured output, SMG attaches a **constraint** to the gRPC request. The engine compiles it with its guided-decoding backend (XGrammar) and enforces it token by token, so the output matches the declared schemas before SMG's tables ever see it.

### Where It Runs in the Pipeline

In the regular gRPC pipeline, the tool constraint is built **after the prompt is rendered and tokenized**:

1. Narrow the tools the template renders: an `allowed_tools` choice renders its subset; every other `tool_choice` — `auto`, `none`, `required`, a named function — renders every declared tool. Under SMG's DeepSeek request profile, `none` renders no tools and a named function renders the named tool alone (see [What the Table Reads](#what-the-table-reads))
2. Render the prompt (chat template or native renderer)
3. Tokenize
4. Process multimodal inputs (see [Multimodal Pipeline](multimodal.md))
5. **Build the tool constraint**
6. Build the stop decoder, then worker selection and dispatch

### When a Constraint Is Sent

| Request | Constraint |
|---------|------------|
| No tools, or `tool_choice` is `auto` | None — the table extracts calls from free-form output — unless the worker's `constrained_decoding` policy is `always` (see [Grammar on `auto` Tool Choice](#grammar-on-auto-tool-choice)) |
| `tool_choice` is `none` over declared tools | None. No call comes back: the table drops any call the model writes (see [What the Table Reads](#what-the-table-reads)) |
| `tool_choice` is `required`, names a function, or is `allowed_tools` with `mode: "required"` | The table's **structural tag**; the call's **JSON schema** on a table with no tag for the call (see [Constraints Under Symphony](#constraints-under-symphony)) |

The JSON schema constrains plain JSON: a named function's `parameters`, or for `required` an array of `{"name", "parameters"}` objects with `$defs` merged across tools — definitions that conflict return 400 `invalid_tool_configuration` on a table with no tag.

### Combining with Structured Output

A request carries at most one constraint. A JSON `response_format` becomes a JSON schema (`json_object` is `{"type": "object"}`), a `structural_tag` response format is a constraint kind of its own (below), and `text` adds nothing. The `regex` and `ebnf` request extensions each add a constraint of their own. A `regex` or an `ebnf` set beside a response format that constrains the output — a JSON kind or a structural tag — is rejected with 400 `regex_conflicts_with_json` or `ebnf_conflicts_with_json`, and `regex` set beside `ebnf` with `multiple_constraints`. If a forced tool call applies as well, the gateway keeps the output-format constraint and drops the tool one for SGLang, TensorRT-LLM and TokenSpeed workers, and keeps only the tool constraint for vLLM workers.

A `structural_tag` [response format](../../reference/api/openai.md#structured-output) is a grammar of the request's own, written in whichever spelling the engine's grammar compiler takes — a `format` object, or the older `structures` array with `triggers`. Apart from the xgrammar keyword check below, nothing inside the tag is judged: on SGLang, vLLM, TensorRT-LLM and TokenSpeed workers it travels in the wire's own structural-tag field, carrying the client's object as it was sent — `type`, then every other key in the order it was written, unknown keys included.

No [Symphony table](#constraints-under-symphony) shapes a tag or grammar over the client's tag. When a forced tool call applies as well, a table that constrains the call sends its tag in place of the client's; a table with no tag for the call sends the forced call's JSON schema beside the client's format, and the per-engine precedence above decides.

Before the client's tag reaches an engine whose grammar backend resolves to xgrammar — the backend is named `xgrammar`, or nothing is configured and the engine's default applies — the [Rust servicers](../../getting-started/grpc-workers.md), which read that configuration off the engine they launched, check the JSON schemas inside the tag, on every engine wire alike: each element of type `json_schema` or `qwen_xml_parameter` (its schema sits under `json_schema`), and each structure's `schema` in the older spelling. A schema that uses a keyword xgrammar drops (`multipleOf`, `uniqueItems`, ...) is refused before the engine, since xgrammar would otherwise compile the schema with the keyword dropped and enforce less than the schema asks; the refusal names the keyword, its place in the tag, and the tags around it by their `begin`.

The [ZMQ direct backend](../../getting-started/zmq-workers.md) did not launch the engine and cannot read its grammar backend. It runs this check only on its vLLM wire, where it assumes the engine's default backend, xgrammar. On its SGLang and TokenSpeed wires nothing in the tag is judged ahead of the engine, even when that engine runs xgrammar: a schema that uses a dropped keyword reaches the engine and compiles with the keyword dropped, enforcing less than the schema asks.

A Messages request's [`output_config.format`](../../reference/api/messages.md#structured-output) (or `output_format`, its earlier top-level name) becomes a JSON schema the way a JSON `response_format` does — except when its `tool_choice` forces a tool call: the turn then ends in a call, not a text answer, and the format is not sent. A Messages request names no structural tag of its own.

### Enforcement

The constraint travels in the request's `SamplingParams.constraint` oneof. The oneof has `json_schema`, `regex`, `ebnf_grammar` (`grammar` on vLLM) and `structural_tag` fields, and vLLM also accepts `json_object` and `choice`. TensorRT-LLM receives the same constraint as `GuidedDecodingParams`. The engine needs a grammar backend to enforce it:

- **TokenSpeed**: start it with `--grammar-backend xgrammar`. Its default is none.
- **TensorRT-LLM**: set `guided_decoding_backend: xgrammar` in its `--extra_llm_api_options` file.
- **MLX**: doesn't support constraints. It rejects with 400 a chat request with a forced tool call or a `response_format`, and a Messages request with a forced tool call or an output format (`output_config.format` or `output_format`); it ignores the chat `regex` and `ebnf` extensions.

See [gRPC Workers](../../getting-started/grpc-workers.md) for the launch commands.

### Older XGrammar Releases

The structural tags [Symphony's tables](#constraints-under-symphony) build can carry the `optional`, `plus`, `star` and `token` nodes, which xgrammar compiles from release 0.1.33 on. On an older xgrammar, a tag that carries one is refused at compile time (`Format type not recognized`), and the request fails.

Each [gRPC servicer](../../getting-started/grpc-workers.md) reads the version of the xgrammar installed beside its engine: the Rust servicers once, at launch, and the Python servicers at each server-info call. When that version predates 0.1.33 and the engine's grammar backend resolves to xgrammar, the servicer advertises the `structural_tag_vocabulary: older` worker label.

For a worker that carries the label, the gateway spells Symphony's tags without `optional`, `plus` and `star`: the same language, written with the nodes every xgrammar release compiles, so the tag compiles instead of failing the request. One exception: a marker the table writes as a single `token` of the model's vocabulary stays as built, so a tag that carries one still fails on the older compiler.

Without the label — a current xgrammar, another grammar backend, or a worker that doesn't report it — every tag is sent as the table built it.

The selected worker's label decides each request (under PD disaggregation, the decode worker's). A forced call's tag is built before a worker is selected, so it takes the older spelling — which every compiler accepts — when any of the model's token-generating workers advertises the label.

The [ZMQ direct backend](../../getting-started/zmq-workers.md) does not report the label; when such a worker's engine runs an older xgrammar, set `structural_tag_vocabulary: older` among the labels of its [worker spec](../../reference/api/admin.md#worker-spec) yourself.

---

## Configuration

### Parser CLI Options

| Option | Default | Description |
|--------|---------|-------------|
| `--tool-call-parser` | None | A [Symphony table's name](#table-names) or `hf`, for every model without a per-model override — ahead of [Symphony's registry](#which-table-reads-a-model). When both flags are set, this one decides both channels |
| `--reasoning-parser` | None | A table's name or `hf`, for every model without a per-model override. Set alone, it reads only the models the registry does not know |
| `--chat-template` | None | Jinja chat template file. A model card's `chat_template` path wins over it; without either, SMG searches the model directory ([lookup order](#chat-templates-and-native-renderers)). The DeepSeek, Kimi-K3, K3.1 and Inkling2 native renderers ignore it |
| `--mcp-config-path` | None | Path to MCP server configuration file |

### MCP Integration

When MCP is configured, the gateway executes MCP tool calls on `/v1/responses`:

```bash
smg launch \
  --worker-urls grpc://worker:50051 \
  --model-path meta-llama/Llama-3.2-3B-Instruct \
  --mcp-config-path /path/to/mcp.json
```

No parser flag is needed: the registry reads a `Llama-3.2-3B-Instruct` checkpoint with the `json` table. See the [MCP Guide](../extensibility/mcp.md) for detailed configuration.

---

## Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

### :material-brain: Thinking Model

DeepSeek-R1 with reasoning extraction. The registry reads the checkpoint with the `deepseek_v3` table — no parser flag needed.

```bash
smg launch \
  --model-path deepseek-ai/DeepSeek-R1 \
  --worker-urls grpc://worker1:50051
```

</div>

<div class="card" markdown>

### :material-function: Tool Calling Model

A renamed checkpoint the registry doesn't know, with its family's table named per model.

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -d '{
    "url": "grpc://coder-worker:50051",
    "models": [{"id": "my-coder", "tool_parser": "qwen3_tagged"}]
  }'
```

</div>

<div class="card" markdown>

### :material-all-inclusive: Full Pipeline

Qwen3 with reasoning, tool calls, MCP, and tokenizer caching. The registry reads Qwen3 checkpoints with the `qwen3` table.

```bash
smg launch \
  --model-path Qwen/Qwen3-32B \
  --mcp-config-path /config/mcp.json \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-enable-l1 \
  --worker-urls grpc://worker:50051
```

</div>

</div>

---

## Monitoring

### Pipeline Metrics

This pipeline records the metrics below. The `smg_router_*` series carry `router_type="grpc"`; the MCP and Symphony series have no `router_type` label. On the Symphony series, `table` is the table's name, `response_template` for an `hf` read, or `other`:

| Metric | Description |
|--------|-------------|
| `smg_router_requests_total` | Requests routed, by `model`, `endpoint` and `streaming` |
| `smg_router_ttft_seconds` | Time to first token (streaming requests) |
| `smg_router_tpot_seconds` | Time per output token (streaming requests) |
| `smg_router_tokens_total` | Input and output tokens, by `token_type` |
| `smg_symphony_outputs_total` | Outputs read, by `table` and `outcome` (`clean`, `malformed`, `failed`, `empty`, `unknown_tool`, `panicked`) |
| `smg_symphony_malformed_total` | Malformed outputs, by `table` and `reason` |
| `smg_symphony_malformed_bytes` | Bytes the table could not read (histogram, by `table`) |
| `smg_symphony_calls_suppressed_total` | Parallel calls dropped under `parallel_tool_calls: false`, by `table` |
| `smg_symphony_calls_forbidden_total` | Calls dropped by the request's `tool_choice`, by `table` |
| `smg_symphony_refused_total` | Requests the reader refuses, by `table` and `reason` |
| `smg_mcp_tool_calls_total` | MCP tool invocations, by `model`, `tool_name` and `result` |
| `smg_mcp_tool_iterations_total` | Responses API tool-loop iterations |

See the [Metrics Reference](../../reference/metrics.md) for every metric and label.

### Debug Logging

`RUST_LOG`, when set, replaces the filter built from `--log-level`. Targets are crate and module paths. Keep a base level such as `warn,smg=info` so the rest of the gateway still logs:

```bash
# gRPC pipeline stages (preparation, worker selection, response processing)
RUST_LOG=warn,smg=info,smg::routers::grpc=debug smg launch ...

# Engine connections: the gRPC worker client and the ZMQ direct backend
RUST_LOG=warn,smg=info,smg_grpc_client=debug,engine_zmq_client=debug,engine_zmq_adapter=debug smg launch ...

# Tokenizers, chat templates and native renderers
RUST_LOG=warn,smg=info,llm_tokenizer=debug smg launch ...
```

These targets are all in SMG's own crates, so without `RUST_LOG` they follow `--log-level`: `--log-level debug` raises every SMG crate to `debug` at once, with dependencies staying at `warn`. See [Configure Logging](../../getting-started/logging.md#environment-variable) for the filter rules.

---

## Troubleshooting

| Symptom | Cause | Solution |
|---------|-------|----------|
| Reasoning stays in `content` | The model reads with a table that doesn't know its thought markers — a checkpoint the registry doesn't know falls back to the `plain` table — or the request set `separate_reasoning: false` | Name the family's table in `--reasoning-parser` or a per-model override (see [Which Table Reads a Model](#which-table-reads-a-model)) |
| Tool calls come back as text in `content` | The same fallback — the table reading the model doesn't know its call format — or the request declared no tools | Name the family's table in `--tool-call-parser` or a `tool_parser` override; declare the tools |
| Gateway exits at startup with `unknown tool-call parser` or `unknown reasoning parser`, or the pip `smg launch` reports `invalid choice` | The name is no table's name — parser names from other launchers, such as `deepseek_r1` or `qwen_xml`, name no table | Use a name from [Table Names](#table-names), or `hf` |
| Worker registration fails with `declares a parser override ... the gateway cannot read with` | A label or model card names a parser that is no table's name | Fix the override to a table's name or `hf` |
| Forced tool calls, `response_format`, or a Messages output format (`output_config.format`, `output_format`) not enforced | The engine runs without a grammar backend | Start TokenSpeed with `--grammar-backend xgrammar`; give TensorRT-LLM `guided_decoding_backend: xgrammar` |
| MCP tools time out | Slow tool execution | Check MCP server configuration |

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-server: gRPC Workers

Launch commands for vLLM, SGLang, TensorRT-LLM, TokenSpeed, and MLX workers.

[gRPC Workers →](../../getting-started/grpc-workers.md)

</div>

<div class="card" markdown>

### :material-image-multiple: Multimodal Pipeline

How images and video are fetched, preprocessed, and sent to workers.

[Multimodal Pipeline →](multimodal.md)

</div>

<div class="card" markdown>

### :material-memory: Tokenizer Caching

Learn about two-level tokenizer caching for performance.

[Tokenizer Caching →](../performance/tokenizer-caching.md)

</div>

<div class="card" markdown>

### :material-puzzle: MCP Integration

Configure Model Context Protocol servers for tool execution.

[MCP →](../extensibility/mcp.md)

</div>

<div class="card" markdown>

### :material-cached: Cache-Aware Routing

Maximize KV cache hits with prefix-based routing.

[Cache-Aware Routing →](../routing/cache-aware.md)

</div>

</div>

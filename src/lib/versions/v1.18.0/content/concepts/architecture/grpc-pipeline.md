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

Jinja2 chat templates for most models, plus native prompt encoders for DeepSeek-V3.2, V4 and V4.1, Kimi-K3 and K3.1, Mistral v15 and Inkling2 checkpoints.

</div>

<div class="card" markdown>

### :material-memory: Tokenization Caching

Optional L0 (exact match) and L1 (prefix) caches skip re-encoding prompt content the gateway has already seen.

</div>

<div class="card" markdown>

### :material-brain: Reasoning Extraction

One Symphony table per model family moves chain-of-thought into `reasoning_content` for DeepSeek, Qwen, Kimi, GLM, MiniMax, Nemotron, and more.

</div>

<div class="card" markdown>

### :material-function: Tool Call Parsing

The same table turns the model family's native call format into OpenAI `tool_calls`, with 50 registered tables. MCP tools run in the gateway.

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

The gateway reads every Chat Completions, Messages API and Responses API response with a [Symphony table](#symphony-parsing): one description of the model's output format that yields the reasoning, content and tool calls together. Which table reads a model resolves from these sources, in order:

1. **The model's own cards**: a card that marks a table — the gpt-oss family — reads ahead of every name.
2. **Per-model override**: the `tool_parser` / `reasoning_parser` of the model's card on its workers.
3. **Gateway flags**: `--tool-call-parser` / `--reasoning-parser`, for every model without an override.
4. **Symphony's registry** of known checkpoints, matched by repository name.
5. **[Model aliases](../../reference/configuration.md#model-aliases)** that are listed checkpoints' names.

[Which Table Reads a Model](#which-table-reads-a-model) gives the full rules — among them, a `--reasoning-parser` other than `hf`, set alone, ranks *below* the registry rather than above it. When every source selects nothing, the `plain` table reads the model: the whole output is `content`, with no reasoning and no calls.

A parser name is a [table's name](#table-names) or `hf`, matched without regard to case; names use underscores (`deepseek_v3`, not `deepseek-v3`). The gateway checks the flags when it starts: any other name stops startup with `unknown tool-call parser '<name>'` or `unknown reasoning parser '<name>'`, and the pip `smg launch` rejects it earlier, as an invalid choice. `hf` binds the two names: when one flag names it, the other must name `hf` or nothing, or startup stops with an error saying so. A worker's overrides are checked the same way when it registers.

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

Registration fails if an override names an unknown parser (`worker <url> declares a parser override for model '<id>' the gateway cannot read with: unknown tool-call parser '<name>'`). Workers of the same model should agree. If they don't, for example during a rolling upgrade, SMG logs a warning at registration and uses the lexicographically smallest name. Kubernetes service discovery sets no parser labels, so discovered workers rely on the flags. See the [Admin API](../../reference/api/admin.md) for the worker endpoints.

An override may name any table or `hf`, giving one model its own table without touching the rest. It cannot out-name a model whose card marks a table — the gpt-oss family — which its table reads ahead of every name (see [Which Table Reads a Model](#which-table-reads-a-model)).

---

## Chat Templates and Native Renderers

In gRPC mode the gateway builds the prompt text itself. Most models use a Jinja2 chat template. An explicit template wins: a model card's `chat_template` path first, then `--chat-template`. Otherwise SMG searches the model directory in this order: a `chat_template.jinja` file, then the `chat_template` field of `tokenizer_config.json`, then the legacy `chat_template.json` file (read only when `tokenizer_config.json` carries no template), and finally any other `.jinja` file.

The `chat_template` field of `tokenizer_config.json` may also hold a list of named templates, read the way HuggingFace Transformers reads it: the `default` entry renders a plain request, and the `tool_use` entry renders a request that declares tools. A template file replaces the config's templates, named ones included.

A checkpoint may also ship a processor `chat_template.json` beside the tokenizer's template. Requests without tools then render through the processor's template, and requests with tools keep the tokenizer's — provided the processor file compiles, differs from the tokenizer's default template, and agrees with it on how a request's thinking is prepared and read, and on how a history tool call's `arguments` are written. A processor file that disagrees or does not compile is left unused with a logged warning, and every request renders through the tokenizer's templates. A template given by a model card or `--chat-template` stands alone: the processor file is ignored, unless the given path is the model directory's own `chat_template.jinja`, which counts as the checkpoint's template.

A checkpoint the search leaves without a template — nothing found, and no [native renderer](#native-renderers) selected — can still render through its own Python code. Under `--trust-remote-code`, SMG loads the custom `apply_chat_template` the checkpoint's tokenizer code defines and renders through it, one prompt at a time, in a `python3` process the gateway starts (so `python3` with `transformers` must be installed beside it). The Python renderer serves Chat Completions and the model turns of the Responses API; a Messages API request (`/v1/messages/count_tokens` included) still fails, with an error naming `/v1/chat/completions`.

Only the tokenizer source selected at startup — `--tokenizer-path`, or `--model-path` when that is unset — may run checkpoint code: a model loaded from any other source fails its renders with an error naming that requirement, and a model whose tokenizer was streamed from a gRPC worker fails them too, since the stream carries no Python modules; the error says to make the checkpoint available to the gateway. A template the checkpoint ships but SMG cannot use never falls through to Python: the render fails naming the unusable template. Without `--trust-remote-code`, a model with no template fails every render — a template must be configured for the model; a request cannot supply one.

Each template takes message content in one of two formats, read from the template itself: a list of typed content parts (the OpenAI shape), or one string per message. SMG shapes a request's messages into the format of the template that renders it — on a checkpoint whose templates differ, a request that declares tools follows the tools template's format, and every other request the default (or the processor's) one.

That per-request format also decides whether media is accepted when SMG has no multimodal processor for the model (its media can only go to a worker that processes media itself): a content-parts template writes the engine's own media placeholders into the prompt, while a string-format template would render a prompt with no anchor for media that still travels with the request. Such a request is refused with 400 `multimodal_not_supported` before the template renders or any media is fetched — on Chat Completions, the Messages API (`/v1/messages/count_tokens` included) and the Responses API alike (see the [Multimodal Pipeline](multimodal.md#request-flow)).

Templates render with minijinja 2.24, so two Python Jinja2 behaviors work: conditional expressions inside keyword arguments (`namespace(name=x if x else '')`) compile, and booleans and none render as `True`, `False` and `None`.

A checkpoint that ships the Mistral family's `tekken.json` vocabulary file renders its Jinja templates the way the family's reference library builds a prompt: a control token the template writes — `[INST]`, `</s>` and the rest, the `bos_token` and `eos_token` variables it reads included — encodes as its token, while the same spelling typed into a request (message content, tool definitions, documents or `chat_template_kwargs`) stays plain text.

The rule follows the file, whether the gateway loads the `tekken.json` itself or a `tokenizer.json` beside it, and a template given by a model card or `--chat-template` renders under the same rule. It applies only to prompts the gateway renders: a flat encode — [`/v1/tokenize`](../../getting-started/tokenization-and-parsing.md#tokenize) or the Python library's `encode` — still reads a control spelling as its token.

### Native Renderers

Some checkpoints ship a Python prompt encoder instead of a Jinja template. For these, SMG uses a native Rust port of that encoder, tested against the reference output. The tokenizer picks the renderer from the `config.json` next to the tokenizer files — except the Mistral v15 renderer, which the `tekken.json` itself selects. The DeepSeek, Kimi-K3, Kimi-K3.1 and Inkling2 renderers replace the Jinja template entirely, so `--chat-template` has no effect on those checkpoints; the Mistral v15 renderer runs only when the checkpoint has no template at all, so a given template replaces it.

| Renderer | Selected when | Thinking key (renderer default) | Native `reasoning_effort` values | Notes |
|----------|----------------------------------|--------------|----------------------------------|-------|
| DeepSeek-V3.2 | `config.json` lists architecture `DeepseekV32ForCausalLM` | `thinking` or its `enable_thinking` alias (default off) | None | Renders a `developer` message as a user turn with its content under a `# The user's message is:` heading |
| DeepSeek-V4 | `config.json` lists architecture `DeepseekV4ForCausalLM` | `thinking` or its `enable_thinking` alias (default on) | `none` (thinking off), `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` | Thinking stays on for every `reasoning_effort` except `"none"` |
| DeepSeek-V4.1 | `config.json` lists architecture `DeepseekV41ForCausalLM` or `model_type: deepseek_v41` | `thinking` or its `enable_thinking` alias (default on) | `none` (thinking off), `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` — an integer budget is refused | Continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Inkling2 | `config.json` lists architecture `Inkling2ForConditionalGeneration` or `Inkling2LoopForConditionalGeneration`, or `model_type: inkling2` or `inkling2_loop` | None — no thinking switch; the effort line always renders | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or a number from 0 to 0.99 (default 0.9) | Selected even when the checkpoint ships a chat template; encodes the prompt piece by piece, so control-token text inside a message stays text; continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Kimi-K3 | `config.json` lists architecture `KimiK3ForConditionalGeneration` or `model_type: kimi_k3` | `thinking` or its `enable_thinking` alias (default on) | `low`, `high`, `max` (default `max`; rendered only while thinking is on) | Encodes the prompt piece by piece, so control-token text inside a message stays text; reads tool-call `arguments` as written |
| Kimi-K3.1 | `config.json` lists architecture `KimiK31ForConditionalGeneration` or `model_type: kimi_k31` | `thinking` or its `enable_thinking` alias (default on) | `low`, `medium`, `high`, `max` (default `max`; rendered only while thinking is on) | Kimi-K3's encoder with `medium` added to the effort values; all other Kimi-K3 behavior applies |
| Kimi-K2.5 | `config.json` lists architecture `KimiK25ForConditionalGeneration` or `model_type: kimi_k25` | From the Jinja template | None | Keeps the Jinja template, but renders tool declarations as TypeScript with a port of the checkpoint's `tool_declaration_ts.py` |
| Mistral v15 | the checkpoint's `tekken.json` declares version `v15` and no chat template is given or found — a v15 checkpoint that ships a template renders through the template | None — no thinking switch; the model opens its own `[THINK]` block | The values the checkpoint's `tekken.json` declares (`low`, `high`, `max`), with the checkpoint's own default; rendered into the prompt's `[MODEL_SETTINGS]` field | Encodes the prompt piece by piece, so control-token text inside a message stays text; renders a `developer` message as a system message; continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written; emits one `[IMG]` anchor per image part; a render fails if the vocabulary lacks one of the renderer's control tokens |

DeepSeek-V4 and V4.1 render a `developer` message as a plain user turn, and Kimi-K3, K3.1, Inkling2 and Mistral v15 render it as a system message. While thinking is on, the three DeepSeek renderers drop a developer message that comes before the last user turn, in the same pass that drops the conversation's earlier reasoning. A trailing developer message is itself the last user turn and stays, and a request whose prompt lists tools switches the drop off. Under [SMG's DeepSeek V4 profile](../../reference/api/openai.md#provider-profiles), `tool_choice: none` leaves the prompt without tools, so the drop stays on (see [What the Table Reads](#what-the-table-reads)). These rules apply to Chat Completions requests; the [Responses API](../../reference/api/responses.md) folds a `developer` input item into the system prompt before any renderer runs.

A request's `tools` never attach to a developer message. The DeepSeek-V3.2 and V4 renderers put them on the leading system message, inserting an empty one when the conversation opens with another role; DeepSeek-V4.1 puts them on the first system message wherever it sits, inserting an empty leading one only when the conversation has none.

SMG renders every DeepSeek-V4 checkpoint with the same effort table the serving engine's own copy of the encoder carries, whatever the checkpoint's own `encoding/encoding_dsv4.py` says — the engine never reads that file, and neither does SMG. The names are read as DeepSeek's API reads them: while thinking is on, `minimal` and `low` write no effort prefix, `medium`, `high` and `xhigh` write the "Absolute maximum" prompt, and `max` and `ultra` a stronger "Beyond maximum" one. A thinking request that sets no `reasoning_effort` renders `high`'s prompt, and a value outside the list is refused with an error naming the accepted values.

DeepSeek-V4.1 takes the same effort names, read the same way (`minimal` as `low`; `medium` and `xhigh` as `high`; `ultra` as `max`), and refuses an integer budget as DeepSeek's API refuses it. Which budgets the names render is identified from the checkpoint's own `encoding/encoding.py`. Under the refreshed encoder's table — also the fallback without the file (a tokenizer directory streamed from a worker carries no `encoding/`) — `low` renders budget 50, `medium`, `high` and `xhigh` render 75, and `max` and `ultra` render 100. Under the first published encoder, `low` renders 25, `medium`, `high` and `xhigh` render 50, and `max` and `ultra` render 100. A thinking request that sets no effort renders `high`'s budget.

A request goes through SMG's DeepSeek V4 profile when a `/`-separated part of its model name is `deepseek-v4-flash`, `deepseek-v4-pro`, `deepseek-v4.1-flash`, `deepseek-v4.1-flash-1017`, `deepseek-v4.1-flash-1214` or `deepseek-flash` (in any case), as in `deepseek-ai/DeepSeek-V4-Flash`. The profile resolves the thinking toggle once — on unless the request turns it off — and writes the answer to `chat_template_kwargs.thinking` when that key is unset (see [Defaults and Rewrites](../../reference/api/openai.md#defaults-and-rewrites)).

Kimi-K3 and K3.1 append a response-channel stub after the assistant header. The engine receives the stub, but the `prompt_tokens` that clients see leave it out, matching Moonshot's billing.

Kimi-K3.1 takes `medium` through a `chat_template_kwargs.thinking_effort` entry or the `reasoning_effort` field, not through `thinking.effort`, which stays `low`, `high` or `max` on every Kimi-K3-named model (see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). While thinking is on, a `thinking_effort` entry is validated against the checkpoint's own effort list — on Kimi-K3, `medium` fails the request with an error naming the supported values — but a `reasoning_effort` naming an effort the checkpoint lacks gets the default `max` directive instead.

The Inkling2 renderer encodes the prompt by typed segments — each structural token as its checkpoint ID, each text payload as ordinary text. Loading fails unless the checkpoint's tokenizer carries the renderer's control tokens, as special tokens at their fixed IDs.

The Inkling2 renderer has no thinking switch: the effort always renders, as a `Thinking effort level:` system turn placed after the conversation's leading system and developer messages. A named `reasoning_effort` renders its number (`none` 0, `minimal` 0.1, `low` 0.2, `medium` 0.7, `high` 0.9, `xhigh` and `max` 0.99), a numeric value — a number or numeric string from 0 to 0.99 — renders rounded to two decimals, and a request that sets no effort renders 0.9. An unrecognized name or a number outside that range fails the request. In `chat_template_kwargs`, the renderer takes only `reasoning_effort`, `continue_final_message`, `tool_choice` and `response_format`; any other entry fails the request.

A JSON response format (`json_object` or `json_schema`) on an Inkling2 model requires the reasoning kept separate and no partial assistant text: a request that sets `separate_reasoning: false`, or that continues a final assistant message with non-empty text, is refused before the prompt renders. Continuing an empty final assistant message is allowed.

### Thinking and Reasoning Effort

Reasoning controls reach the template as template variables. The request fields are documented in the [OpenAI-Compatible API](../../reference/api/openai.md).

- **Template kwargs**: `reasoning_effort` (or `thinking.effort`, which takes precedence), `tool_choice` and `response_format` are passed to the template as kwargs of the same name. An entry in `chat_template_kwargs` overrides `tool_choice` and `response_format`, but not the effort: a `reasoning_effort` entry applies only when the request sets no effort of its own.
- **Thinking on or off**: `thinking.type` (`enabled` or `disabled`) sets the preference (for how it ranks against a conflicting `reasoning_effort` or `chat_template_kwargs` entry, see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). Without it, a `reasoning_effort` of `"none"` or `"minimal"` means off, with two exceptions: the DeepSeek-V4 and V4.1 renderers keep thinking on for every value but `"none"`, and on MiniMax models only `"none"` means off — `"minimal"` leaves the template's default and renders as MiniMax's lowest named level, `low`. SMG writes the preference under the key the template actually reads: `enable_thinking` (Qwen3, GLM, Nemotron), `thinking` (DeepSeek, Kimi), or `thinking_mode` set to `"enabled"` or `"disabled"` (MiniMax-M3). A value you pass for that key in `chat_template_kwargs` wins. The native DeepSeek, Kimi-K3 and K3.1 renderers read an `enable_thinking` entry there as an alias for `thinking`, with the same force; when a request sets both keys, the `thinking` entry decides, except on DeepSeek-V4.1, which rejects a pair that disagrees.
- **Native effort names**: the DeepSeek-V4, V4.1, Kimi-K3, K3.1, Mistral v15 and Inkling2 renderers turn the values in the table above into their own effort prompt text.
- **Table arming**: the model's [Symphony table](#symphony-parsing) follows the same decision. When thinking is on, it starts reading inside the thought, so the prompt and the reading agree: the model's first tokens count as reasoning.

When a request sets none of these controls, the template's own default stands. For a Jinja template, SMG reads that default from what the template renders, not from its source text. When a template with a thinking switch is loaded or replaced, SMG renders one bare user turn (generation prompt included) three times: with the switch absent, on and off. The three renders share one clock instant, so a template that writes the current time writes the same time in all three. The default is on when the switch-absent render equals the on render alone, and off when it equals the off render alone. A template that opens a `<think>` block only when its switch is defined and true therefore defaults off: an unset switch is not true.

When the renders do not settle the default — one of the three fails, or the switch-absent render equals neither of the others, or equals both (a switch that moves nothing on a bare turn) — SMG reads the default from the template's text instead.

The native renderers that replace the Jinja template have the fixed defaults listed in the table above. Kimi-K2.5 keeps the Jinja template, so the render-based detection applies to it.

---

## Symphony Parsing

The gateway reads a model's output with a **Symphony table**: one description of the model's output format that yields the reasoning, content and tool calls together. Symphony reads Chat Completions, the Messages API and the Responses API on this pipeline; on `/v1/responses` it reads every model turn, the turns of an [MCP tool loop](../extensibility/mcp.md) included.

### Which Table Reads a Model

Ahead of every source stands the table a model's own cards mark. A worker's card for the model that lists the `GptOssForCausalLM` architecture or the `gpt_oss` model type (each as written), or whose ID contains `gpt-oss` in any case, marks the model for the `gpt_oss` table; a worker that lists no card for the requested model marks it when the worker's own model ID contains `gpt-oss`. The marked table reads the model whatever the overrides, the flags and the aliases name.

When a gRPC or ZMQ worker of such a model registers, a warning names the table, the model and each parser name that is set but not asked: the worker's own overrides at every registration, and at the one registration that first marks the model, the gateway's flags and the overrides of the workers registered before it. A name that selects the marked table itself (`gpt_oss`) draws no warning.

For every other model, four sources decide, in order: the model's `tool_parser` / `reasoning_parser` [per-model overrides](#per-model-overrides), the `--tool-call-parser` / `--reasoning-parser` flags, the registry of checkpoints Symphony knows, and the model's [`--model-alias`](../../reference/configuration.md#model-aliases) names. Within a source that sets both names, the tool-call name decides. An override or a flag names a table or `hf` ([the response template's table](#the-hf-name-the-response-templates-table)):

- The **overrides** decide whenever they name anything.
- The **flags** read every model without an override — with one exception: a `--reasoning-parser` other than `hf`, set alone, is a fleet default for unregistered checkpoints and defers to the registry, reading only the models the registry does not know. A set `--tool-call-parser`, or `--reasoning-parser hf`, reads ahead of the registry.
- The **registry's** table reads a checkpoint it knows.
- The **aliases** decide last: when nothing at all is named for the model and the registry does not list its served name, a `--model-alias` that is a listed checkpoint's name gives the model that checkpoint's table (below).

When every source selects nothing, the `plain` table reads the model: the whole output is `content` — no reasoning, no calls.

When the registry's table reads a model past a lone `--reasoning-parser` that names a different table, the model's first worker registration logs a warning saying so; a model whose overrides name anything follows them instead and draws no warning.

The registry matches the repository name — the text after the last path separator — exactly and without regard to case, under any organization or path: `Qwen/Qwen3-8B`, `qwen3-8b` and a local path ending in `Qwen3-8B` all read with the same table. A renamed or quantized checkpoint the registry does not know, such as `Qwen3-8B-FP8`, matches nothing: the flags read it, or `plain` when they name nothing — or an alias stands in (below).

A `--model-alias` can stand in for a served name the registry does not list, such as an in-house deployment name. When no parser name is set for the model at all — neither its overrides nor the flags name anything — and the registry does not list its served name, an alias that is a listed checkpoint's name gives the model that checkpoint's table. With `--model-alias Qwen3-8B=team-chat-v1`, a model served as `team-chat-v1` reads with the `qwen3` table. When several aliases of one model are names the registry lists, the first in sorted order gives its table.

The alias is matched as a served name is, by its repository name without regard to case, and only `--model-alias` names count — an `aliases` entry on a worker's model card is not consulted.

When the first worker of a model read this way registers, an `info` log names the table and the alias that gives it. When another listed alias of the model names a different table, a warning follows, naming each such alias with its table; the first in sorted order still decides. To pick the table yourself, name one in the model's [per-model overrides](#per-model-overrides), or in the flags.

### Table Names

The 50 tables are named `qwen3`, `qwen3_tagged`, `qwen3_tagged_direct`, `qwen2.5`, `deepseek_v4`, `deepseek_v4.1`, `seed_oss`, `hy4`, `hy_v3`, `ling`, `iquest`, `olmo3`, `lfm2.5`, `lfm2.5_quoted`, `lfm2.5_single_quoted`, `xlam`, `json`, `minimax_m2`, `minimax_m3`, `steptml`, `mistral_v13`, `llama_nemotron`, `command`, `kimi_k3`, `inkling`, `inkling2`, `minicpm5`, `dots3`, `gemma4`, `function_gemma`, `glm`, `glm4`, `k2_horizon`, `longcat`, `muse_spark`, `sarashina`, `plain`, `deepseek_v3`, `deepseek_v3.1`, `deepseek_v3.2`, `llama4`, `mistral`, `kimi_k2`, `kimi`, `gpt_oss`, `ergo`, `ripple`, `zaya`, `step5` and `beam`.

A table's name is valid wherever a parser name is — the flags, worker labels and model cards — and `hf` (below) stands beside them. Names match without regard to case. Any other name is unknown: the gateway stops at startup when a flag carries one, refuses the registration when a worker's override does (see [Per-Model Overrides](#per-model-overrides)), and the pip `smg launch` rejects it as an invalid choice.

The `kimi` table is the `kimi_k2` table with a second pair of thought markers: a thought the model opens with `◁think▷` ends only at `◁/think▷`, and everything between the two is the thought, a `</think>` or a call's markers included. A `<think>` … `</think>` thought and the Kimi K2 call block read as on `kimi_k2`. A call's id, though, is the gateway's, never the header's as the model wrote it: ids follow the [Tool call IDs](#parsing-behavior) rule, `functions.NAME:N` counted across the whole conversation for a model whose name contains `kimi`. The registry maps no checkpoint to this table: it reads only the models an operator names it for.

### The `hf` Name: the Response Template's Table

The name `hf` (the same name vLLM uses, and the same for both flags) reads each model with the table that the `response_template` in its tokenizer's `tokenizer_config.json` compiles into — transformers' description of how the output splits into a thought, content and tool calls. The table is compiled once per model and tokenizer; registering a new tokenizer under the model compiles it again. A model whose template is missing or does not compile refuses every request that reads with `hf`: 400 with code `invalid_parser_configuration`.

`hf` binds both names: when a flag or a model's override names it, the other name of that source must be `hf` or unset.

### What the Table Reads

A request's options select a variant of the table rather than a different reader:

- With no tools declared (an empty `tools` list counts as a declaration), the table reads without its calls, so call syntax stays in `content` as text. Chat Completions has two exceptions: MiniMax models, whose responses are scanned for calls even without tools (see [Provider Profiles](../../reference/api/openai.md#provider-profiles)), and models the `gpt_oss` table reads. For both, the table keeps its calls, and a call the model writes comes back as a call, not as text.
- With `separate_reasoning: false`, the table reads without its thought, so reasoning stays in `content`. On the Messages API, thinking blocks are always separate, so only the calls vary.

`tool_choice: none` over declared tools selects no variant: the table keeps its calls. Outside [SMG's DeepSeek V4 profile](../../reference/api/openai.md#provider-profiles), Chat Completions and Messages requests render their tools under `none` exactly as under `auto`: the prompt keeps the definitions, and the choice itself is passed to the template. A session that toggles the choice between turns therefore keeps its prompt prefix — and the model may write a call anyway.

For models under the DeepSeek V4 profile, SMG renders the prompt as DeepSeek's own API does: the prompt lists only the tools the choice lets the model call. Under `none` it lists no tool — the prompt is that of the same request without tools, and `/v1/messages/count_tokens` counts it that way — so a session that toggles the choice between turns changes its prompt prefix. A named function lists that tool alone, and an `allowed_tools` choice its subset; `auto` and `required` list every declared tool. Only the prompt follows the profile: the constraint and the table still read the request's own tools, so here too the model may write a call anyway.

The table reads such a call whole, and the gateway drops it: none of it reaches the client as a call or as content; the text around it stays `content` as under `auto`; and a `tool_calls` finish becomes `stop`. Each dropped call increments the per-table counter `smg_symphony_calls_forbidden_total`. On MiniMax models and models the `gpt_oss` table reads, the drop also covers a `tool_choice: none` chat request with no tools declared, since those responses are scanned for calls regardless.

On `/v1/responses`, the prompt does not keep the definitions: that API withholds the request's own function tools under `none` (MCP tools stay offered). Under the DeepSeek V4 profile the prompt lists no tool under `none` here either — not even the MCP tools.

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

### Parsing Behavior

- **Special tokens**: when the table reads calls, the gateway decodes with special tokens kept, so the table sees the model's own markers.
- **Streaming**: tool-call arguments stream as deltas. Text the table buffers as a possible marker or call that never becomes one is sent as `content` instead of being dropped. A malformed call region — one the table gives up on — stays in `content` too, and counts in `smg_symphony_malformed_total` by table and reason.
- **Tool call IDs**: `call_` plus 24 lowercase hex characters by default. For model names containing `kimi`, IDs follow the Kimi reference format instead: `functions.NAME:N`, or `NAME_N` when the name also contains `k3`. `N` counts tool calls across the whole conversation.
- **Logprobs**: reading never removes a call's tokens from a chat response's logprobs — the call's framing and arguments keep their entries, streamed or not (see [Token Logprobs](#token-logprobs)).

### Tool Execution Flow

1. **Parse**: the model's table yields the calls from the output. Text outside the calls stays in `content`.
2. **Return**: Chat Completions returns the calls in `tool_calls` with `finish_reason: "tool_calls"`, unless the engine stopped for `length` or an error. The Messages API returns `tool_use` blocks with `stop_reason: "tool_use"`.
3. **Execute (Responses API)**: on `/v1/responses`, the gateway runs calls to MCP tools itself, appends the results to the conversation, and resumes generation. The request's `max_tool_calls`, capped by the gateway, bounds the loop. See [MCP](../extensibility/mcp.md).

### Constraints Under Symphony

When a table reads a request, its structural tag stands in for the constraint of a forced or required `tool_choice`, and for a JSON answer format — a chat JSON `response_format` or a Messages `output_config.format` — so the engine's constrained output is in exactly the syntax the table parses. The engine receives the tag alone, never the tag and a competing constraint:

- A table with no tag for the forced call sends the call's **JSON schema** instead ([When a Constraint Is Sent](#when-a-constraint-is-sent) gives its shape). The table still reads the response, expecting the call as that schema's bare JSON.
- A table with no tag for the JSON answer, or a request that continues the assistant's message, leaves the answer's schema — `response_format`'s or the Messages format's — to the engine's JSON schema; the table still reads that response.
- `hf` refuses what its table cannot both constrain and read, with 400 `invalid_parser_configuration`: a forced call or a JSON answer format its table has no tag for, a `regex` or `ebnf` constraint, and `continue_final_message` combined with a tag, since a tag writes a turn from its start.

These `hf` rules have one exception: a worker whose [`constrained_decoding` policy](#grammar-on-auto-tool-choice) is `always` and whose `constrained_decoding_start` label is `first_token` — an engine that takes a grammar on every turn and starts it at the first generated token. gRPC engines can report both in server info, and under PD disaggregation the decode worker's settings count.

When such a worker serves an `hf`-read request whose table can spell a whole turn (its calls name the tool they call), one grammar holds the whole turn instead: the thought, then either calls to the tools the `tool_choice` allows, each held to its schema, or the answer, with the request's answer format — a JSON `response_format` or Messages `output_config.format`, a `regex`, or an `ebnf` — composed into the grammar rather than sent beside it. A prompt that continues the assistant's message can take this grammar too: it resumes where the prompt leaves the model, inside or past its thought, or inside an answer or a call the prompt opened.

The whole-turn grammar refuses what it cannot hold, with 400 `invalid_parser_configuration`: a declared tool or parameter name the calls cannot carry, a `strict: true` tool it would hold to its schema more loosely, an `ebnf` in Lark's syntax (write it as xgrammar's `root ::= ...`), and, under `auto`, a strict tool or `parallel_tool_calls: false` together with the request's own `regex` or `ebnf`.

On any other worker — the default `requested` policy, or a `constrained_decoding_start` of `after_reasoning` or missing — and wherever the whole turn's grammar cannot start, the rules above stand.

When thinking is on and the model's template ends the prompt inside the thinking block, a grammar applied from the model's first token would force the call into the thought. A table's forced-call tag is therefore shaped around the thought, in the shape the model's token-generating workers take together (under PD disaggregation, the decode workers). The worker's `constrained_decoding_start` label, which the gRPC servicers advertise from the engine's configuration, says where that engine starts a grammar on a thinking prompt (vLLM reports either value, from its structured-outputs config):

- `after_reasoning` (SGLang running a reasoning parser): the engine defers the grammar behind its own reasoning parser, so the tag holds the bare calls, forced right at the thought's end.
- `first_token` (TokenSpeed always; SGLang without a reasoning parser): the engine applies the grammar from the first generated token, so the tag opens with a thought block — free text without the think and call markers, closed by the family's thought-end marker (`</think>`, `</mm:think>`) — and the calls follow.
- No label, or a pool whose workers differ: the tag would open with free text — a shape that fits either kind of engine, but free text that owes nothing at its end does not hold the model to the call. The call's JSON schema is sent in its place where that schema can be built; where it cannot, the free-text tag is sent.

A chat `structural_tag` response format is not an answer format a table stands in for: no answer tag, [`auto` tag](#grammar-on-auto-tool-choice) or whole-turn grammar is shaped over the client's own tag; `hf` does not refuse it the way it refuses a `regex` or an `ebnf`; and the engine receives it as it arrived (see [Combining with Structured Output](#combining-with-structured-output)). A forced or required `tool_choice` still follows the rules above, so a table that constrains the call sends the table's tag in place of the client's.

### Grammar on `auto` Tool Choice

A worker whose `constrained_decoding` policy is `always` — set as a [worker label or spec field](../../reference/api/admin.md#worker-spec), or reported by the engine itself — tells the gateway its engine takes a grammar on every turn. When a table reads a chat or Messages request that allows calls under `auto` (or no `tool_choice`), the gateway then sends the table's tag for the request's callable tools: no call required, at most one when `parallel_tool_calls` is `false` (Messages: `disable_parallel_tool_use`). The default policy, `requested`, sends a grammar only when the request asks for one.

Nothing is sent, and nothing refused, when the request carries a constraint of its own (a JSON or `structural_tag` `response_format`, a Messages `output_config.format`, a `regex`, an `ebnf`), has no callable tools, forbids calls with `tool_choice: none`, continues the assistant's message, or the table has no tag for the calls. On an `hf`-read model, a worker whose engine starts its grammar at the first token gets the [whole-turn grammar](#constraints-under-symphony) in this tag's place, where that grammar starts.

Under PD disaggregation the decode worker's policy applies. The gateway decides the constraint on the worker selected for the request, and a retry re-shapes the tag for the worker it picks. When the policy chose the constraint — this tag, or the whole-turn grammar — a retry re-selects only workers that decide it the same way; a constraint the request itself asked for suits any worker.

---

## Token Logprobs

The table splits the output's text, not its logprobs. On Chat Completions, a request that sets `logprobs: true` gets one entry per generated token, in generation order, as the engine reports them — whichever [Symphony table](#symphony-parsing) reads the output, and wherever each token's text lands. Reasoning text and its markers, tool-call syntax, and markers the table drops all keep their entries. Every entry sits in the choice's `logprobs.content` list, even when the token's text went to `reasoning_content` or `tool_calls`, and carries exactly the number of `top_logprobs` alternatives the request asked for — none when it asked for none.

When streaming, a chunk's entries arrive on its first delta, whether that delta is `content`, `reasoning_content` or a tool call's. A chunk whose tokens produce no delta — one holding only a reasoning opener the table consumed, or a tool call's closing syntax — sends its entries on an empty `delta` instead, so the stream carries every token's entry exactly once even when the text itself is held back or dropped. The two modes differ at a `stop` sequence the gateway matched: a stream's entries end at the match, while a non-streaming response lists every token the engine reported, including any past it.

These rules apply to Chat Completions. The [Responses API](../../reference/api/responses.md) returns logprobs only when a non-streamed request asks for them with `include: ["message.output_text.logprobs"]`, and they cover the final message's output text alone.

---

## Constrained Decoding (XGrammar)

When a request forces a tool call or asks for structured output, SMG attaches a **constraint** to the gRPC request. The engine compiles it with its guided-decoding backend (XGrammar) and enforces it token by token, so the output matches the declared schemas before the table ever reads it.

### Where It Runs in the Pipeline

In the regular gRPC pipeline, the tool constraint is generated **after the prompt is rendered and tokenized**:

1. Narrow the tools the template renders: an `allowed_tools` choice renders its subset; every other `tool_choice` — `auto`, `none`, `required`, a named function — renders every declared tool. Under the DeepSeek V4 profile the prompt instead lists only the tools the choice lets the model call: no tool under `none`, the named tool alone under a named function (see [What the Table Reads](#what-the-table-reads))
2. Render the prompt (chat template or native renderer)
3. Tokenize
4. Process multimodal inputs (see [Multimodal Pipeline](multimodal.md))
5. Build the tool constraint
6. Build the stop decoder, then worker selection and dispatch

### When a Constraint Is Sent

| Request | Constraint |
|---------|------------|
| No tools, or `tool_choice` is `auto` | None by default: the table reads calls from free-form output. A worker whose `constrained_decoding` policy is `always` gets the table's tag (see [Grammar on `auto` Tool Choice](#grammar-on-auto-tool-choice)) |
| `tool_choice` is `none` over declared tools | None. No call comes back: the table drops any call the model writes (see [What the Table Reads](#what-the-table-reads)) |
| `tool_choice` is `required`, names a function, or is `allowed_tools` with `mode: "required"` | The table's **structural tag**, so the constrained output is in exactly the syntax the table parses; the call's **JSON schema** where the table has no tag for the call (see [Constraints Under Symphony](#constraints-under-symphony)) |

The JSON-schema constraint is plain JSON: a named function constrains its `parameters`; `required` constrains an array of `{"name", "parameters"}` objects, with `$defs` merged across tools — conflicting definitions return 400 `invalid_tool_configuration`.

### Combining with Structured Output

A request carries at most one constraint. A JSON `response_format` becomes a JSON schema (`json_object` is `{"type": "object"}`), a `structural_tag` response format is a constraint kind of its own (below), and `text` adds nothing. The `regex` and `ebnf` request extensions each add a constraint of their own. A `regex` or an `ebnf` set beside a response format that constrains the output — a JSON kind or a structural tag — is rejected with 400 `regex_conflicts_with_json` or `ebnf_conflicts_with_json`, and `regex` set beside `ebnf` with `multiple_constraints`. If a forced tool call applies as well and both constraints reach the wire, the gateway keeps the output-format constraint and drops the tool one for SGLang, TensorRT-LLM and TokenSpeed workers, and keeps only the tool constraint for vLLM workers.

A `structural_tag` [response format](../../reference/api/openai.md#structured-output) is a grammar of the request's own, written in whichever spelling the engine's grammar compiler takes — a `format` object, or the older `structures` array with `triggers`. Apart from the xgrammar keyword check below, nothing inside the tag is judged: on SGLang, vLLM, TensorRT-LLM and TokenSpeed workers it travels in the wire's own structural-tag field, carrying the client's object as it was sent — `type`, then every other key in the order it was written, unknown keys included.

No [Symphony table](#constraints-under-symphony) shapes a tag or grammar over the client's tag. When a forced tool call applies as well, a table that constrains the call sends its tag in place of the client's; where the call's constraint is the JSON-schema fallback, the per-engine precedence above decides.

Before the client's tag reaches an engine whose grammar backend resolves to xgrammar — the backend is named `xgrammar`, or nothing is configured and the engine's default applies — the [gRPC servicers](../../getting-started/grpc-workers.md), which read that configuration off the engine, check the JSON schemas inside the tag, on every engine wire alike: each element of type `json_schema` or `qwen_xml_parameter` (its schema sits under `json_schema`), and each structure's `schema` in the older spelling. A schema that uses a keyword xgrammar drops (`multipleOf`, `uniqueItems`, ...) is refused before the engine, since xgrammar would otherwise compile the schema with the keyword dropped and enforce less than the schema asks; the refusal names the keyword, its place in the tag, and the tags around it by their `begin`.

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

Each [gRPC servicer](../../getting-started/grpc-workers.md) reads the version of the xgrammar installed beside its engine — the Rust launchers once, at launch; the Python servicers at each server-info poll. When that version predates 0.1.33 and the engine's grammar backend runs xgrammar — the backend is named `xgrammar`, is vLLM's `auto`, or is one the servicer cannot resolve (the engines default to xgrammar where one runs) — the servicer advertises the `structural_tag_vocabulary: older` worker label.

For a worker that carries the label, the gateway spells Symphony's tags without `optional`, `plus` and `star`: the same language, written with the nodes every xgrammar release compiles, so the tag compiles instead of failing the request. One exception: a marker the table writes as a single `token` of the model's vocabulary stays as built, so a tag that carries one still fails on the older compiler.

Without the label — a current xgrammar, another grammar backend, or a worker that doesn't report it — every tag is sent as the table built it. Only the tags Symphony builds are respelled; a client's own [`structural_tag` response format](#combining-with-structured-output) is always sent as written.

The selected worker's label decides each request (under PD disaggregation, the decode worker's). A forced call's tag is built before a worker is selected, so it takes the older spelling — which every compiler accepts — when any of the model's token-generating workers advertises the label.

The [ZMQ direct backend](../../getting-started/zmq-workers.md) runs no servicer and does not report the label; when such a worker's engine runs an older xgrammar, set `structural_tag_vocabulary: older` among the labels of its [worker spec](../../reference/api/admin.md#worker-spec) yourself.

---

## Configuration

### Parser CLI Options

| Option | Default | Description |
|--------|---------|-------------|
| `--reasoning-parser` | None | A [Symphony table](#table-names) or `hf` for every model without a per-model override. Set alone (and not `hf`), it is a default for unregistered checkpoints: [Symphony's registry](#which-table-reads-a-model) reads the checkpoints it knows first |
| `--tool-call-parser` | None | A [Symphony table](#table-names) or `hf` for every model without a per-model override, read ahead of the registry. When both flags are set, this one decides |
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

See the [MCP Guide](../extensibility/mcp.md) for detailed configuration.

---

## Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

### :material-brain: Thinking Model

DeepSeek-R1 with reasoning extraction. The registry reads the checkpoint with the `deepseek_v3` table, so no parser flag is needed.

```bash
smg launch \
  --model-path deepseek-ai/DeepSeek-R1 \
  --worker-urls grpc://worker1:50051
```

</div>

<div class="card" markdown>

### :material-function: Tool Calling Model

Llama 3.2 with MCP tool execution. The registry reads the checkpoint with the `json` table.

```bash
smg launch \
  --model-path meta-llama/Llama-3.2-3B-Instruct \
  --mcp-config-path /config/mcp.json \
  --worker-urls grpc://worker:50051
```

</div>

<div class="card" markdown>

### :material-all-inclusive: Full Pipeline

Qwen3 with reasoning, tool calls, MCP, and tokenizer caching. The registry reads the checkpoint with the `qwen3` table.

```bash
smg launch \
  --model-path Qwen/Qwen3-32B \
  --mcp-config-path /config/mcp.json \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-enable-l1 \
  --worker-urls grpc://worker:50051
```

</div>

<div class="card" markdown>

### :material-rename-box: Renamed Checkpoint

A checkpoint served under a name the registry doesn't list reads with `plain` unless a table is named — in a flag, a [per-model override](#per-model-overrides), or a `--model-alias`.

```bash
smg launch \
  --model-path /models/team-chat-v1 \
  --tool-call-parser qwen3 \
  --worker-urls grpc://worker:50051
```

</div>

</div>

---

## Monitoring

### Pipeline Metrics

This pipeline records the metrics below. The `smg_router_*` series carry `router_type="grpc"`; the MCP and Symphony metrics have no `router_type` label:

| Metric | Description |
|--------|-------------|
| `smg_router_requests_total` | Requests routed, by `model`, `endpoint` and `streaming` |
| `smg_router_ttft_seconds` | Time to first token (streaming requests) |
| `smg_router_tpot_seconds` | Time per output token (streaming requests) |
| `smg_router_tokens_total` | Input and output tokens, by `token_type` |
| `smg_symphony_outputs_total` | Outputs a table read to their end, by `table` and `outcome` (`clean`, `malformed`, `failed`, `empty`, `unknown_tool`, `panicked`) |
| `smg_symphony_malformed_total` | Malformed runs in the outputs a table read, by `table` and `reason` |
| `smg_symphony_calls_forbidden_total` | Tool calls a table read and the gateway dropped under a `tool_choice` that forbids them, by `table` |
| `smg_mcp_tool_calls_total` | MCP tool invocations, by `model`, `tool_name` and `result` |
| `smg_mcp_tool_iterations_total` | Responses API tool-loop iterations |

See the [Metrics Reference](../../reference/metrics.md) for every metric and label.

### Debug Logging

`RUST_LOG`, when set, replaces the filter built from `--log-level`. Targets are crate and module paths. Keep a base level such as `warn,smg=info` so the rest of the gateway still logs:

```bash
# gRPC pipeline stages (preparation, worker selection, response processing)
RUST_LOG=warn,smg=info,smg::routers::grpc=debug smg launch ...

# Symphony tables
RUST_LOG=warn,smg=info,smg::symphony=debug smg launch ...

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
| Reasoning stays in `content` | The model reads with the `plain` table — the registry doesn't know the checkpoint's exact repository name and nothing names a table — or the request set `separate_reasoning: false` | Name a [table](#table-names) or `hf` in the model's `reasoning_parser` override or in `--reasoning-parser`; for a served name the registry doesn't list, a `--model-alias` that is a listed checkpoint's name also works (see [Which Table Reads a Model](#which-table-reads-a-model)) |
| Tool calls come back as text in `content` | The request declared no tools, so the table read without its calls — or the model reads with `plain` or with a table that doesn't fit its format | Declare the tools; name the right table in the model's `tool_parser` override or in `--tool-call-parser` |
| Gateway exits at startup with `unknown tool-call parser` or `unknown reasoning parser`, or the pip `smg launch` reports `invalid choice` | The name is no table's name and not `hf` | Use a name from [Table Names](#table-names) (names use underscores and match without regard to case) |
| Worker registration fails with `declares a parser override ... the gateway cannot read with` | A label or model card names a parser that is no table's name and not `hf` | Fix the override to a name from [Table Names](#table-names) |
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

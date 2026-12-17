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

Jinja2 chat templates for most models, plus native prompt encoders for DeepSeek-V3.2, V4 and V4.1, Kimi-K3 and K3.1, GLM-5.2 and 5.3, and Inkling2 checkpoints.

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

Every request resolves one reader for its model: a [Symphony table](#symphony-parsing) — one description of the model's output format that yields the reasoning, content and tool calls together — or, under the name `hf`, the table the model's own response template compiles into. SMG checks these sources in order:

1. **Per-model override**: the `tool_parser` / `reasoning_parser` of the model's card on its workers.
2. **Symphony's checkpoint registry**, which knows the published checkpoints of the major families by name — unless a `--tool-call-parser` flag (or `--reasoning-parser hf`) is set, which then reads ahead of it.
3. **Gateway flags**: `--tool-call-parser` / `--reasoning-parser`.
4. **[`--model-alias`](../../reference/configuration.md#model-aliases) names** the registry lists.
5. The **`plain` table**, which reads everything as content.

[Which Table Reads a Model](#which-table-reads-a-model) has the full rules. A valid name is a [table's own name](#table-names) or `hf`; within one source, when both names are set, the tool-call name selects the format for both channels. The gateway checks the flag values when it starts: an unknown name stops startup with `unknown tool-call parser '<name>'` or `unknown reasoning parser '<name>'`, and the pip `smg launch` rejects it earlier, as an invalid choice. Names must match a table's own name exactly, up to case (`deepseek_v4.1`, not `deepseek-v4.1`); another engine's parser names (`qwen_xml`, `deepseek_r1`, `glm47_moe`, ...) are not read.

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

An override may name any [table or `hf`](#symphony-parsing), giving one model its own reader without touching the rest. Registration fails if an override names an unknown parser (`worker <url> declares a parser override for model '<id>' the gateway cannot read with: unknown tool-call parser '<name>'`). Workers of the same model should agree. If they don't, for example during a rolling upgrade, SMG logs a warning at registration and uses the lexicographically smallest name. Kubernetes service discovery sets no parser labels, so discovered workers rely on the registry and the flags. An override cannot move a model whose card marks a table — the gpt-oss family — which its table reads ahead of every name (see [Which Table Reads a Model](#which-table-reads-a-model)). See the [Admin API](../../reference/api/admin.md) for the worker endpoints.

---

## Chat Templates and Native Renderers

In gRPC mode the gateway builds the prompt text itself. Most models use a Jinja2 chat template. An explicit template wins: a model card's `chat_template` path first, then `--chat-template`. Otherwise SMG searches the model directory in this order: a `chat_template.jinja` file, then the `chat_template` field of `tokenizer_config.json`, then the legacy `chat_template.json` file (read only when `tokenizer_config.json` carries no template), and finally any other `.jinja` file.

The `chat_template` field of `tokenizer_config.json` may also hold a list of named templates, read the way HuggingFace Transformers reads it: the `default` entry renders a plain request, and the `tool_use` entry renders a request that declares tools. A template file replaces the config's templates, named ones included.

A checkpoint may also ship a processor `chat_template.json` beside the tokenizer's template. Requests without tools then render through the processor's template, and requests with tools keep the tokenizer's — provided the processor file compiles, differs from the tokenizer's default template, and agrees with it on how a request's thinking is prepared and read, and on how a history tool call's `arguments` are written. A processor file that disagrees or does not compile is left unused with a logged warning, and every request renders through the tokenizer's templates. A configuration that names only a `tool_use` template takes the processor's template as its `default`, the pair then rendering as named templates do, under the same agreement rules. A template given by a model card or `--chat-template` stands alone: the processor file is ignored, unless the given path is the model directory's own `chat_template.jinja`, which counts as the checkpoint's template.

Each template takes message content in one of two formats, read from the template itself: a list of typed content parts (the OpenAI shape), or one string per message. SMG shapes a request's messages into the format of the template that renders it — on a checkpoint whose templates differ, a request that declares tools follows the tools template's format, and every other request the default (or the processor's) one.

That per-request format also decides whether media is accepted when SMG has no multimodal processor for the model (its media can only go to a worker that processes media itself): a content-parts template writes the engine's own media placeholders into the prompt, while a string-format template would render a prompt with no anchor for media that still travels with the request. Such a request is refused with 400 `multimodal_not_supported` before the template renders or any media is fetched — on Chat Completions, the Messages API (`/v1/messages/count_tokens` included) and the Responses API alike (see the [Multimodal Pipeline](multimodal.md#request-flow)).

Templates render with minijinja 2.24, so two Python Jinja2 behaviors work: conditional expressions inside keyword arguments (`namespace(name=x if x else '')`) compile, and booleans and none render as `True`, `False` and `None`.

A checkpoint that ships the Mistral family's `tekken.json` vocabulary file renders its Jinja templates the way the family's reference library builds a prompt: a control token the template writes — `[INST]`, `</s>` and the rest, the `bos_token` and `eos_token` variables it reads included — encodes as its token, while the same spelling typed into a request (message content, tool definitions, documents or `chat_template_kwargs`) stays plain text.

The rule follows the file, whether the gateway loads the `tekken.json` itself or a `tokenizer.json` beside it, and a template given by a model card or `--chat-template` renders under the same rule. It applies only to prompts the gateway renders: a flat encode — [`/v1/tokenize`](../../getting-started/tokenization-and-parsing.md#tokenize) or the Python library's `encode` — still reads a control spelling as its token.

### Native Renderers

Some checkpoints ship a Python prompt encoder instead of a Jinja template. For these, SMG uses a native Rust port of that encoder, tested against the reference output. The tokenizer picks the renderer from the `config.json` next to the tokenizer files. The DeepSeek, Kimi-K3, Kimi-K3.1 and Inkling2 renderers replace the Jinja template entirely, so `--chat-template` has no effect on those checkpoints. The GLM-5.3 renderer is the opposite: it stands in only while the checkpoint's active template is the family's own official one, so a replacement `--chat-template` switches those checkpoints back to Jinja rendering.

| Renderer | Selected when `config.json` has | Thinking key (renderer default) | Native `reasoning_effort` values | Notes |
|----------|----------------------------------|--------------|----------------------------------|-------|
| DeepSeek-V3.2 | architecture `DeepseekV32ForCausalLM` | `thinking` or its `enable_thinking` alias (default off) | None | Renders a `developer` message as a user turn with its content under a `# The user's message is:` heading |
| DeepSeek-V4 | architecture `DeepseekV4ForCausalLM` | `thinking` or its `enable_thinking` alias (default on) | `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` — read as DeepSeek's API reads them: `minimal` as `low`, `medium` and `xhigh` as `high`, `ultra` as `max` | Thinking stays on for every `reasoning_effort` except `"none"` |
| DeepSeek-V4.1 | architecture `DeepseekV41ForCausalLM` or `model_type: deepseek_v41` | `thinking` or its `enable_thinking` alias (default on) | The same seven names as V4. An integer budget is refused: `DeepSeek V4.1 reasoning_effort invalid: ...` | Continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| GLM-5.2, GLM-5.3 | `model_type: glm_moe_dsa` with architecture `GlmMoeDsaForCausalLM` (text), or `model_type: glm5_next` with `Glm5NextForConditionalGeneration` (GLM-5.3-Flash) — and the active template is the family's own official one | None — no thinking switch; the generation prompt always opens the thought | `low`, `high`; any other value, or none, renders `Max` | A port of the official template, used only while that template is active. A `clear_thinking` kwarg drops the reasoning of assistant turns at or before the last user message. A `chat_template_kwargs` entry named `messages`, `tools` or `add_generation_prompt` sends that request through the Jinja template |
| Inkling2 | architecture `Inkling2ForConditionalGeneration` or `Inkling2LoopForConditionalGeneration`, or `model_type: inkling2` or `inkling2_loop` | None — no thinking switch; the effort line always renders | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or a number from 0 to 0.99 (default 0.9) | Selected even when the checkpoint ships a chat template; encodes the prompt piece by piece, so control-token text inside a message stays text; continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Kimi-K3 | architecture `KimiK3ForConditionalGeneration` or `model_type: kimi_k3` | `thinking` or its `enable_thinking` alias (default on) | `low`, `high`, `max` (default `max`; rendered only while thinking is on) | Encodes the prompt piece by piece, so control-token text inside a message stays text; reads tool-call `arguments` as written |
| Kimi-K3.1 | architecture `KimiK31ForConditionalGeneration` or `model_type: kimi_k31` | `thinking` or its `enable_thinking` alias (default on) | `low`, `medium`, `high`, `max` (default `max`; rendered only while thinking is on) | Kimi-K3's encoder with `medium` added to the effort values; all other Kimi-K3 behavior applies |
| Kimi-K2.5 | architecture `KimiK25ForConditionalGeneration` or `model_type: kimi_k25` | From the Jinja template | None | Keeps the Jinja template, but renders tool declarations as TypeScript with a port of the checkpoint's `tool_declaration_ts.py` |

DeepSeek-V4 and V4.1 render a `developer` message as a plain user turn, and Kimi-K3, K3.1, Inkling2 and GLM-5.3 render it as a system message. While thinking is on, the three DeepSeek renderers drop a developer message that comes before the last user turn, in the same pass that drops the conversation's earlier reasoning. A trailing developer message is itself the last user turn and stays, and a request that declares tools switches the drop off. These rules apply to Chat Completions requests; the [Responses API](../../reference/api/responses.md) folds a `developer` input item into the system prompt before any renderer runs.

A request's `tools` never attach to a developer message. The DeepSeek-V3.2 and V4 renderers put them on the leading system message, inserting an empty one when the conversation opens with another role; DeepSeek-V4.1 puts them on the first system message wherever it sits, inserting an empty leading one only when the conversation has none.

SMG renders every DeepSeek-V4 checkpoint with the same effort table the serving engine's own copy of the encoder carries, whatever the checkpoint's own `encoding/encoding_dsv4.py` says — the engine never reads that file, and neither does SMG. While thinking is on, `low` (and `minimal`, read as `low`) writes no effort prefix, `high` writes the "Absolute maximum" prompt, and `max` a stronger "Beyond maximum" one; `medium` and `xhigh` render `high`'s prompt, `ultra` renders `max`'s, and a thinking request that sets no `reasoning_effort` renders `high`'s.

DeepSeek-V4.1 revisions are identified from the checkpoint's own `encoding/encoding.py`. Under the refreshed encoder's table — also the fallback without the file (a tokenizer directory streamed from a worker carries no `encoding/`) — `low` renders budget 50, `high` 75 and `max` 100. Under the first published encoder, `low` renders 25, `high` 50 and `max` 100. Under either table, `minimal` renders `low`'s budget, `medium` and `xhigh` render `high`'s, `ultra` renders `max`'s, and a thinking request that sets no effort renders `high`'s budget.

A request goes through SMG's DeepSeek request profile when a `/`-separated part of its model name is `deepseek-v4-flash`, `deepseek-v4-pro`, `deepseek-v4.1-flash`, `deepseek-v4.1-flash-1017`, `deepseek-v4.1-flash-1214` or `deepseek-flash` (in any case), as in `deepseek-ai/DeepSeek-V4-Flash`. The profile resolves the thinking toggle once — on unless the request turns it off — and writes the answer to `chat_template_kwargs.thinking` when that key is unset (see [Defaults and Rewrites](../../reference/api/openai.md#defaults-and-rewrites)).

Kimi-K3 and K3.1 append a response-channel stub after the assistant header. The engine receives the stub, but the `prompt_tokens` that clients see leave it out, matching Moonshot's billing.

Kimi-K3.1 takes `medium` through a `chat_template_kwargs.thinking_effort` entry or the `reasoning_effort` field, not through `thinking.effort`, which stays `low`, `high` or `max` on every Kimi-K3-named model (see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). While thinking is on, a `thinking_effort` entry is validated against the checkpoint's own effort list — on Kimi-K3, `medium` fails the request with an error naming the supported values — but a `reasoning_effort` naming an effort the checkpoint lacks gets the default `max` directive instead.

The Inkling2 renderer encodes the prompt by typed segments — each structural token as its checkpoint ID, each text payload as ordinary text. Loading fails unless the checkpoint's tokenizer carries the renderer's control tokens, as special tokens at their fixed IDs.

The Inkling2 renderer has no thinking switch: the effort always renders, as a `Thinking effort level:` system turn placed after the conversation's leading system and developer messages. A named `reasoning_effort` renders its number (`none` 0, `minimal` 0.1, `low` 0.2, `medium` 0.7, `high` 0.9, `xhigh` and `max` 0.99), a numeric value — a number or numeric string from 0 to 0.99 — renders rounded to two decimals, and a request that sets no effort renders 0.9. An unrecognized name or a number outside that range fails the request. In `chat_template_kwargs`, the renderer takes only `reasoning_effort`, `continue_final_message`, `tool_choice` and `response_format`; any other entry fails the request.

A JSON response format (`json_object` or `json_schema`) on an Inkling2 model requires the reasoning kept separate and no partial assistant text: a request that sets `separate_reasoning: false`, or that continues a final assistant message with non-empty text, is refused before the prompt renders. Continuing an empty final assistant message is allowed.

### Python Chat Rendering

A checkpoint that ships no Jinja template anywhere and has no native renderer can still render through its own Python code. When such a checkpoint's tokenizer defines a custom `apply_chat_template`, the gateway runs it in a `python3` subprocess — one process per checkpoint, one render at a time. This requires `--trust-remote-code` and the startup tokenizer source (`--model-path` or `--tokenizer-path`): a tokenizer directory streamed from a worker carries no Python modules. Without both, a chat request for such a checkpoint is refused with `Python chat rendering requires --trust-remote-code and the startup tokenizer source (set by --tokenizer-path or --model-path)`.

### Thinking and Reasoning Effort

Reasoning controls reach the template as template variables. The request fields are documented in the [OpenAI-Compatible API](../../reference/api/openai.md).

- **Template kwargs**: `reasoning_effort` (or `thinking.effort`, which takes precedence), `tool_choice` and `response_format` are passed to the template as kwargs of the same name. An entry in `chat_template_kwargs` overrides `tool_choice` and `response_format`, but not the effort: a `reasoning_effort` entry applies only when the request sets no effort of its own.
- **Thinking on or off**: `thinking.type` (`enabled` or `disabled`) sets the preference (for how it ranks against a conflicting `reasoning_effort` or `chat_template_kwargs` entry, see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). Without it, a `reasoning_effort` of `"none"` or `"minimal"` means off, with two exceptions: the DeepSeek-V4 and V4.1 renderers keep thinking on for every value but `"none"`, and on MiniMax models only `"none"` turns thinking off (MiniMax reads `"minimal"` as `low`, and an unknown level as the model's default thinking depth). SMG writes the preference under the key the template actually reads: `enable_thinking` (Qwen3, GLM, Nemotron), `thinking` (DeepSeek, Kimi), or `thinking_mode` set to `"enabled"` or `"disabled"` (MiniMax-M3). A value you pass for that key in `chat_template_kwargs` wins. The native DeepSeek, Kimi-K3 and K3.1 renderers read an `enable_thinking` entry there as an alias for `thinking`, with the same force; when a request sets both keys, the `thinking` entry decides, except on DeepSeek-V4.1, which rejects a pair that disagrees.
- **Native effort names**: the DeepSeek-V4, V4.1, Kimi-K3, K3.1, GLM-5.3 and Inkling2 renderers turn the values in the table above into their own effort prompt text.
- **Reader arming**: the model's [Symphony table](#symphony-parsing) follows the same decision. When thinking is on, its reader starts inside the thought, so the prompt and the reader agree and the model's first tokens count as reasoning.

When a request sets none of these controls, the template's own default stands. For a Jinja template, SMG reads that default from what the template renders, not from its source text. When a template with a thinking switch is loaded or replaced, SMG renders one bare user turn (generation prompt included) three times: with the switch absent, on and off. The three renders share one clock instant, so a template that writes the current time writes the same time in all three. The default is on when the switch-absent render equals the on render alone, and off when it equals the off render alone. A template that opens a `<think>` block only when its switch is defined and true therefore defaults off: an unset switch is not true.

When the renders do not settle the default — one of the three fails, or the switch-absent render equals neither of the others, or equals both (a switch that moves nothing on a bare turn) — SMG reads the default from the template's text instead.

The native renderers that replace the Jinja template have the fixed defaults listed in the table above. Kimi-K2.5 keeps the Jinja template, so the render-based detection applies to it.

---

## Symphony Parsing

The gateway reads each Chat Completions, Messages API and Responses API response with a **Symphony table**: one description of the model's output format that yields the reasoning, content and tool calls together. On `/v1/responses` the table reads every model turn, the turns of an [MCP tool loop](../extensibility/mcp.md) included.

### Which Table Reads a Model

Ahead of every source stands the table a model's own cards mark. A worker's card for the model that lists the `GptOssForCausalLM` architecture or the `gpt_oss` model type (each as written), or whose ID contains `gpt-oss` in any case, marks the model for the `gpt_oss` table; a worker that lists no card for the requested model marks it when the worker's own model ID contains `gpt-oss`. The marked table reads the model whatever the overrides, the flags and the aliases name.

When a gRPC or ZMQ worker of such a model registers, a warning names the table, the model and each parser name that is set but not asked: the worker's own overrides at every registration, and at the one registration that first marks the model, the gateway's flags and the overrides of the workers registered before it. A name that selects the marked table itself (`gpt_oss`) draws no warning.

For every other model, four sources decide, in order: the model's `tool_parser` / `reasoning_parser` [per-model overrides](#per-model-overrides), the registry of checkpoints Symphony knows, the `--tool-call-parser` / `--reasoning-parser` flags, and the model's [`--model-alias`](../../reference/configuration.md#model-aliases) names. Within one source, when both names are set, the tool-call name decides both channels. An override that names anything decides its model outright. The registry's table then reads a checkpoint it knows — ahead of the flags, with one exception: a `--tool-call-parser` flag, or `hf` in either flag, reads ahead of the registry, for every model without an override. A `--reasoning-parser` flag alone naming a table defers to the registry: it reads only the checkpoints the registry does not know, so a fleet-wide reasoning default never breaks a known family's call syntax. The aliases decide last: when no name is set for the model anywhere and the registry does not know its served name, a `--model-alias` that is a listed checkpoint's name gives the model that checkpoint's table (below). When every source selects nothing, the `plain` table reads the model: everything stays in `content` — no reasoning extraction and no tool-call parsing.

When the registry's table reads a checkpoint while a `--reasoning-parser` flag alone names a different table, registration logs a warning saying so, once per model.

The registry matches the repository name — the text after the last path separator — exactly and without regard to case, under any organization or path: `Qwen/Qwen3-8B`, `qwen3-8b` and a local path ending in `Qwen3-8B` all read with the same table. A renamed or quantized copy the registry does not list, such as `Qwen3-8B-FP8`, matches nothing: the flags read it, or the `plain` table when the flags name nothing; a `--model-alias` can stand in (below), as can a [per-model override](#per-model-overrides).

A `--model-alias` can stand in for a served name of the gateway's own, such as an in-house deployment name. When no parser name is set for the model at all (neither its overrides nor the flags name anything) and the registry does not list its served name, an alias that is a listed checkpoint's name gives the model that checkpoint's table. With `--model-alias Qwen3-8B=team-chat-v1`, a model served as `team-chat-v1` reads with the `qwen3` table. When several aliases of one model are names the registry lists, the first in sorted order gives its table.

The alias is matched as a served name is, by its repository name without regard to case, and only `--model-alias` names count — an `aliases` entry on a worker's model card is not consulted. When the first worker of a model read this way registers, an `info` log names the table and the alias that gives it. When another listed alias of the model names a different table, a warning follows, naming each such alias with its table; the first in sorted order still decides. To pick the table yourself, name one in the model's [per-model overrides](#per-model-overrides), or in the flags for every model.

### Table Names

The 50 tables are named `qwen3`, `qwen3_tagged`, `qwen3_tagged_direct`, `qwen2.5`, `deepseek_v3`, `deepseek_v3.1`, `deepseek_v3.2`, `deepseek_v4`, `deepseek_v4.1`, `seed_oss`, `hy4`, `hy_v3`, `ling`, `iquest`, `olmo3`, `lfm2.5`, `lfm2.5_quoted`, `lfm2.5_single_quoted`, `xlam`, `json`, `minimax_m2`, `minimax_m3`, `steptml`, `step5`, `mistral`, `mistral_v13`, `llama4`, `llama_nemotron`, `command`, `kimi`, `kimi_k2`, `kimi_k3`, `inkling`, `inkling2`, `minicpm5`, `dots3`, `gemma4`, `function_gemma`, `glm`, `glm4`, `k2_horizon`, `longcat`, `muse_spark`, `sarashina`, `ergo`, `ripple`, `zaya`, `beam`, `plain` and `gpt_oss`. A table's name is valid wherever a parser name is: the flags, worker labels and model cards. It must match exactly, up to case and surrounding whitespace — other spellings, and other engines' parser names, are unknown names.

The registry maps each major family's published checkpoints to its table:

| Family | Table |
|--------|-------|
| Qwen3 (hybrid-thinking line) | `qwen3` |
| Qwen3.5, Qwen3.6, Qwen3.8, Qwen3-Coder, Nemotron 3 and 3.5 | `qwen3_tagged` |
| MiMo | `qwen3_tagged_direct` |
| Qwen2.5, Granite | `qwen2.5` |
| DeepSeek-R1, DeepSeek-V3 | `deepseek_v3` |
| DeepSeek-V3.1 / V3.2 / V4 / V4.1 | `deepseek_v3.1` / `deepseek_v3.2` / `deepseek_v4` / `deepseek_v4.1` |
| GLM-4.5, GLM-4.6 | `glm4` |
| GLM-4.7, GLM-5.x | `glm` |
| Kimi-K2, Kimi-K2.5 | `kimi_k2` |
| Kimi-K3, Kimi-K3.1 | `kimi_k3` |
| MiniMax-M2 | `minimax_m2` |
| MiniMax-M3, MiniMax-M3.1-Flash | `minimax_m3` |
| Llama 3.1, 3.2 and 3.3 Instruct | `json` |
| Llama 4 | `llama4` |
| Mistral Large 4 | `mistral_v13` |
| Command | `command` |
| Inkling / Inkling-2 | `inkling` / `inkling2` |
| Step-3 / Step-5 | `steptml` / `step5` |
| Seed-OSS | `seed_oss` |
| K2-Horizon, Jais-3 | `k2_horizon` |
| ZAYA1 | `zaya` |
| Ergo | `ergo` |
| gpt-oss | `gpt_oss` (card-marked, ahead of every name) |

The registry's full list is longer — it maps the families' published checkpoint names, not patterns. The `kimi` table is the `kimi_k2` table with a second pair of thought markers (a thought opened with `◁think▷` ends only at `◁/think▷`); the registry maps no checkpoint to it, so it reads only the models an operator names it for.

### The `hf` Name: the Response Template's Table

The name `hf` (the same name vLLM uses, and the same for both flags) reads each model with the table that the `response_template` in its tokenizer's `tokenizer_config.json` compiles into — transformers' description of how the output splits into a thought, content and tool calls. The table is compiled once per model and tokenizer; registering a new tokenizer under the model compiles it again. A model whose template is missing or does not compile refuses every request that reads with `hf`: 400 with code `invalid_parser_configuration`.

`hf` binds the other name: in the flags, in a worker's labels or on a model card, the other parser name must be `hf` or unset, or the check fails with `<kind> parser '<name>' reads with the model's response template, so the other parser must name 'hf' or nothing, not '<other>'`.

### What the Table Reads

A request's options select a variant of the table rather than a different reader:

- With no tools declared — no `tools` field (an empty list counts as a declaration) and no tool declared on a message (Kimi's `system` and `developer` message tools) — the table reads without its calls, so call syntax stays in `content` as text. A history message that merely carries a tool call declares nothing. Two exceptions keep their calls without declared tools: MiniMax models, whose Chat Completions responses are scanned for calls regardless (see [Provider Profiles](../../reference/api/openai.md#provider-profiles)), and the `gpt_oss` table, whose format carries calls of its own.
- With `separate_reasoning: false`, the table reads without its thought, so reasoning stays in `content`. On the Messages API, thinking blocks are always separate, so only the calls vary.

`tool_choice: none` over declared tools selects no variant: the table keeps its calls. Chat Completions and Messages requests render their tools under `none` exactly as under `auto`: the prompt keeps the definitions, and the choice itself is passed to the template. A session that toggles the choice between turns therefore keeps its prompt prefix — and the model may write a call anyway.

The table reads such a call whole, and the gateway drops it: none of it reaches the client as a call or as content; the text around it stays `content` as under `auto`; and a `tool_calls` finish becomes `stop`. Each dropped call increments the per-table counter `smg_symphony_calls_forbidden_total`. On MiniMax models the drop also covers a `tool_choice: none` chat request with no tools declared, since those responses are scanned for calls regardless.

On `/v1/responses`, the prompt does not keep the definitions: that API withholds the request's own function tools under `none` (MCP tools stay offered).

**Decoding and special tokens**: a table whose markers are the model's special tokens decodes with them kept, always, so the reader sees its markers. Otherwise, under a JSON-schema constraint the output has no markers and the request's own `skip_special_tokens` applies; a request with callable tools (`tool_choice` not `none`) decodes with special tokens kept; and every other request keeps its own setting.

### Reading the Output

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

Set `"separate_reasoning": false` in a request to leave the reasoning text in `content`. When streaming, the reader holds back text that might be the start of a marker, such as a trailing `</thi`. At the end of the stream it releases that text to the correct field instead of dropping it. Tool-call arguments stream as deltas.

Streaming detokenization holds bytes back in a similar way while a multi-byte character is split across tokens: a token that ends mid-character emits nothing until the character's remaining bytes arrive. When generation itself ends mid-character — for example, when `max_tokens` runs out partway through a character's tokens — the end of the stream releases any complete text the decoder still holds and drops the incomplete trailing character rather than rendering it as a replacement character (`U+FFFD`). Stray invalid bytes that are not the start of a character still render as `U+FFFD`. Non-streaming responses decode the same way: a response cut off mid-character ends at the last complete character.

Decoding the same token IDs all at once — a flat decode, such as a [`/v1/detokenize`](../../getting-started/tokenization-and-parsing.md#detokenize) call — does not drop the incomplete trailing character: its bytes render as replacement characters, and with some tokenizers, characters next to them decode as replacement characters too. Detokenized text can therefore differ from the response text at the very end.

**Tool call IDs** are `call_` plus 24 lowercase hex characters by default. For model names containing `kimi`, IDs follow the Kimi reference format instead: `functions.NAME:N`, or `NAME_N` when the name also contains `k3`. `N` counts tool calls across the whole conversation.

### Tool Execution Flow

1. **Parse**: the model's table extracts calls from the model output. Text outside the calls stays in `content`.
2. **Return**: Chat Completions returns the calls in `tool_calls` with `finish_reason: "tool_calls"`, unless the engine stopped for `length` or an error. The Messages API returns `tool_use` blocks with `stop_reason: "tool_use"`.
3. **Execute (Responses API)**: on `/v1/responses`, the gateway runs calls to MCP tools itself, appends the results to the conversation, and resumes generation. The request's `max_tool_calls`, capped by the gateway, bounds the loop. See [MCP](../extensibility/mcp.md).

### Constraints Under Symphony

When a table reads a request, its structural tag stands in for the constraint of a forced or required `tool_choice`, and for a JSON answer format — a chat JSON `response_format` or a Messages `output_config.format` — so the engine's constrained output is in exactly the syntax the table parses. The engine receives the tag alone, never the tag and a competing constraint:

- A registry table with no tag for the forced call sends the call's **JSON schema** instead: a named function constrains its `parameters` as declared; `required` constrains an array of `{"name", "parameters"}` objects, with `$defs` merged across the tools (conflicting definitions return 400 `invalid_tool_configuration`). The table still reads the JSON output as the forced call.
- The same schema stands in where the table's tag would open with free text — the shape an open thought takes when the model's workers report no one [grammar start](#grammar-shaping) — since text that owes nothing at its end does not hold the model to the call. Where that schema cannot be built, or cannot keep a `$ref` target from the tools' parameters, the tag goes as built.
- A registry table with no tag for the JSON answer, or a request that continues the assistant's message, leaves the answer's schema — `response_format`'s or the Messages format's — to the engine's JSON schema; the table still reads that response.
- `hf` refuses what its table cannot both constrain and read, with 400 `invalid_parser_configuration`: a forced call or a JSON answer format its table has no tag for, a `regex` or `ebnf` constraint, and `continue_final_message` combined with a tag, since a tag writes a turn from its start.

These `hf` rules have one exception: a worker whose [`constrained_decoding` policy](#grammar-on-auto-tool-choice) is `always` and whose `constrained_decoding_start` label is `first_token` — an engine that takes a grammar on every turn and starts it at the first generated token. gRPC engines can report both in server info, and under PD disaggregation the decode worker's settings count.

When such a worker serves an `hf`-read request whose table can spell a whole turn (its calls name the tool they call), one grammar holds the whole turn instead: the thought, then either calls to the tools the `tool_choice` allows, each held to its schema, or the answer, with the request's answer format — a JSON `response_format` or Messages `output_config.format`, a `regex`, or an `ebnf` — composed into the grammar rather than sent beside it. A prompt that continues the assistant's message can take this grammar too: it resumes where the prompt leaves the model, inside or past its thought, or inside an answer or a call the prompt opened.

The whole-turn grammar refuses what it cannot hold, with 400 `invalid_parser_configuration`: a declared tool or parameter name the calls cannot carry, a `strict: true` tool it would hold to its schema more loosely, an `ebnf` in Lark's syntax (write it as xgrammar's `root ::= ...`), and, under `auto`, a strict tool or `parallel_tool_calls: false` together with the request's own `regex` or `ebnf`.

On any other worker — the default `requested` policy, or a `constrained_decoding_start` of `after_reasoning` or missing — and wherever the whole turn's grammar cannot start, the rules above stand.

A chat `structural_tag` response format is not an answer format a table stands in for: no answer tag, [`auto` tag](#grammar-on-auto-tool-choice) or whole-turn grammar is shaped over the client's own tag; `hf` does not refuse it the way it refuses a `regex` or an `ebnf`; and the engine receives it as it arrived (see [Combining with Structured Output](#combining-with-structured-output)). A forced or required `tool_choice` still follows the rules above, so a table that constrains the call sends the table's tag in place of the client's.

### Grammar Shaping

Thinking families' templates end the prompt inside the thought, so a grammar applied from the model's first token would force the call into the thought. A table's tag for a forced call is therefore shaped for where the engines start a grammar on a thinking prompt. The worker's `constrained_decoding_start` label, which the gRPC servicers advertise from the engine's configuration, says where that engine starts (vLLM reports either value, from its structured-outputs config):

- `after_reasoning` (SGLang running a reasoning parser): the engine defers the grammar behind its own reasoning parser, so the tag holds the bare calls, forced right at the thought's end.
- `first_token` (TokenSpeed always; SGLang without a reasoning parser; TensorRT-LLM under an `xgrammar` or `llguidance` guided-decoding backend): the engine applies the grammar from the first generated token, so the tag opens with the thought — free text closed by the family's thought-end marker — and the calls follow.
- No label: free text that owes nothing at its end, then the calls. This shape does not hold the model to the call, so a forced call sends its JSON schema in the tag's place where that schema can be built (see [Constraints Under Symphony](#constraints-under-symphony)).

Under PD disaggregation the decode worker's label counts, and a retry re-shapes a tag for the worker it picks.

### Grammar on `auto` Tool Choice

A worker whose `constrained_decoding` policy is `always` — set as a [worker label or spec field](../../reference/api/admin.md#worker-spec), or reported by the engine itself — tells the gateway its engine takes a grammar on every turn. When a table reads a chat or Messages request that allows calls under `auto` (or no `tool_choice`), the gateway then sends the table's tag for the request's callable tools: no call required, at most one when `parallel_tool_calls` is `false` (Messages: `disable_parallel_tool_use`). The default policy, `requested`, sends a grammar only when the request asks for one.

Nothing is sent, and nothing refused, when the request carries a constraint of its own (a JSON or `structural_tag` `response_format`, a Messages `output_config.format`, a `regex`, an `ebnf`), has no callable tools, forbids calls with `tool_choice: none`, continues the assistant's message, or the table has no tag for the calls. On an `hf`-read model, a worker whose engine starts its grammar at the first token gets the [whole-turn grammar](#constraints-under-symphony) in this tag's place, where that grammar starts.

Under PD disaggregation the decode worker's policy applies. The gateway decides the constraint on the worker selected for the request, and a retry re-shapes the tag for the worker it picks. When the policy chose the constraint — this tag, or the whole-turn grammar — a retry re-selects only workers that decide it the same way; a constraint the request itself asked for suits any worker.

---

## Constrained Decoding (XGrammar)

When a request forces a tool call or asks for structured output, SMG attaches a **constraint** to the gRPC request. The engine compiles it with its guided-decoding backend (XGrammar) and enforces it token by token, so the output matches the declared schemas before SMG's reader ever sees it.

### Where It Runs in the Pipeline

In the regular gRPC pipeline, the tool constraint is generated **after the prompt is rendered and tokenized**:

1. Narrow the tools the template renders: an `allowed_tools` choice renders its subset; every other `tool_choice` — `auto`, `none`, `required`, a named function — renders every declared tool
2. Render the prompt (chat template or native renderer)
3. Tokenize
4. Process multimodal inputs (see [Multimodal Pipeline](multimodal.md))
5. Build the tool constraint
6. Build the stop decoder, then worker selection and dispatch

### When a Constraint Is Sent

| Request | Constraint |
|---------|------------|
| No tools, or `tool_choice` is `auto` | None by default. A worker whose `constrained_decoding` policy is `always` gets the table's tag for the callable tools (see [Grammar on `auto` Tool Choice](#grammar-on-auto-tool-choice)) |
| `tool_choice` is `none` over declared tools | None. No call comes back: the table drops any call the model writes (see [What the Table Reads](#what-the-table-reads)) |
| `tool_choice` is `required`, names a function, or is `allowed_tools` with `mode: "required"` | The table's **structural tag**, in the model's own call syntax; the call's **JSON schema** where the table has no tag for the call or its tag cannot hold the model to it (see [Constraints Under Symphony](#constraints-under-symphony)) |
| A JSON `response_format` or Messages `output_config.format` | The table's answer tag where it has one; the format's **JSON schema** otherwise (see [Constraints Under Symphony](#constraints-under-symphony)) |

### Combining with Structured Output

A request carries at most one constraint. A JSON `response_format` becomes a JSON schema (`json_object` is `{"type": "object"}`), a `structural_tag` response format is a constraint kind of its own (below), and `text` adds nothing. The `regex` and `ebnf` request extensions each add a constraint of their own. A `regex` or an `ebnf` set beside a response format that constrains the output — a JSON kind or a structural tag — is rejected with 400 `regex_conflicts_with_json` or `ebnf_conflicts_with_json`, and `regex` set beside `ebnf` with `multiple_constraints`.

A `structural_tag` [response format](../../reference/api/openai.md#structured-output) is a grammar of the request's own, written in whichever spelling the engine's grammar compiler takes — a `format` object, or the older `structures` array with `triggers`. Apart from the xgrammar keyword check below, nothing inside the tag is judged: on SGLang, vLLM, TensorRT-LLM and TokenSpeed workers it travels in the wire's own structural-tag field, carrying the client's object as it was sent — `type`, then every other key in the order it was written, unknown keys included.

No [Symphony table](#constraints-under-symphony) shapes a tag or grammar over the client's tag. When a forced tool call applies as well, a table that constrains the call sends its tag in place of the client's. Where the forced call's constraint is its JSON schema instead, the engine's own precedence decides between it and the request's own format constraint: SGLang, TensorRT-LLM and TokenSpeed keep the output-format constraint and drop the tool one; vLLM keeps only the tool constraint.

Before the client's tag reaches an engine whose grammar backend resolves to xgrammar — the backend is named `xgrammar`, or nothing is configured and the engine's default applies — the [Rust servicers](../../getting-started/grpc-workers.md), which read that configuration off the engine they launched, check the JSON schemas inside the tag, on every engine wire alike: each element of type `json_schema` or `qwen_xml_parameter` (its schema sits under `json_schema`), and each structure's `schema` in the older spelling. A schema that uses a keyword xgrammar drops (`multipleOf`, `uniqueItems`, ...) is refused before the engine, since xgrammar would otherwise compile the schema with the keyword dropped and enforce less than the schema asks; the refusal names the keyword, its place in the tag, and the tags around it by their `begin`.

The [ZMQ direct backend](../../getting-started/zmq-workers.md) did not launch the engine and cannot read its grammar backend. It runs this check only on its vLLM wire, where it assumes the engine's default backend, xgrammar. On its SGLang and TokenSpeed wires nothing in the tag is judged ahead of the engine, even when that engine runs xgrammar: a schema that uses a dropped keyword reaches the engine and compiles with the keyword dropped, enforcing less than the schema asks.

A Messages request's [`output_config.format`](../../reference/api/messages.md#structured-output) (or `output_format`, its earlier top-level name) becomes a JSON schema the way a JSON `response_format` does — except when its `tool_choice` forces a tool call: the turn then ends in a call, not a text answer, and the format is not sent. A Messages request names no structural tag of its own.

### Enforcement

The constraint travels with the request's sampling parameters. The wire has `json_schema`, `regex`, `ebnf_grammar` (`grammar` on vLLM) and `structural_tag` fields, and vLLM also accepts `json_object` and `choice`. TensorRT-LLM receives the same constraint as `GuidedDecodingParams`. The engine needs a grammar backend to enforce it:

- **TokenSpeed**: start it with `--grammar-backend xgrammar`. Its default is none.
- **TensorRT-LLM**: set `guided_decoding_backend: xgrammar` in its `--extra_llm_api_options` file.
- **MLX**: doesn't support constraints. It rejects with 400 a chat request with a forced tool call or a `response_format`, and a Messages request with a forced tool call or an output format (`output_config.format` or `output_format`); it ignores the chat `regex` and `ebnf` extensions.

See [gRPC Workers](../../getting-started/grpc-workers.md) for the launch commands.

### Older XGrammar Releases

The structural tags [Symphony's tables](#constraints-under-symphony) build can carry the `optional`, `plus`, `star` and `token` nodes, which xgrammar compiles from release 0.1.33 on. On an older xgrammar, a tag that carries one is refused at compile time (`Format type not recognized`), and the request fails.

Each [Rust servicer](../../getting-started/grpc-workers.md) reads the version of the xgrammar installed beside its engine once, at launch. When that version predates 0.1.33 and the engine's grammar backend runs xgrammar — the backend is named `xgrammar`, is vLLM's `auto`, or is one the servicer cannot resolve (the engines default to xgrammar where one runs) — the servicer advertises the `structural_tag_vocabulary: older` worker label.

For a worker that carries the label, the gateway spells Symphony's tags without `optional`, `plus` and `star`: the same language, written with the nodes every xgrammar release compiles, so the tag compiles instead of failing the request. One exception: a marker the table writes as a single `token` of the model's vocabulary stays as built, so a tag that carries one still fails on the older compiler.

Without the label — a current xgrammar, another grammar backend, or a servicer that doesn't report it — every tag is sent as the table built it. Only the tables' tags are respelled; a `structural_tag` response format of the request's own is always sent as it arrived.

The selected worker's label decides each request (under PD disaggregation, the decode worker's). A forced call's tag is built before a worker is selected, so it takes the older spelling — which every compiler accepts — when any of the model's token-generating workers advertises the label.

The vLLM, SGLang and TokenSpeed [Python servicers](../../getting-started/grpc-workers.md) report the vocabulary under the same rule with their server info, so their workers carry the label too. The [ZMQ direct backend](../../getting-started/zmq-workers.md) does not report it; when a ZMQ direct worker's engine runs an older xgrammar, set `structural_tag_vocabulary: older` among the labels of its [worker spec](../../reference/api/admin.md#worker-spec) yourself.

---

## Configuration

### Parser CLI Options

| Option | Default | Description |
|--------|---------|-------------|
| `--tool-call-parser` | None | The [Symphony table](#table-names) (or `hf`) that reads every model without a per-model override — ahead of the checkpoint registry. Takes a table's own name |
| `--reasoning-parser` | None | Same names as `--tool-call-parser`. Set alone, it reads only the checkpoints [Symphony's registry](#which-table-reads-a-model) does not know; when both flags are set, `--tool-call-parser` selects the format for both channels |
| `--chat-template` | None | Jinja chat template file. A model card's `chat_template` path wins over it; without either, SMG searches the model directory ([lookup order](#chat-templates-and-native-renderers)). The DeepSeek, Kimi-K3, K3.1 and Inkling2 native renderers ignore it; a GLM-5.3 checkpoint falls back to Jinja rendering under it |
| `--mcp-config-path` | None | Path to MCP server configuration file |

### MCP Integration

When MCP is configured, the gateway executes MCP tool calls on `/v1/responses`:

```bash
smg launch \
  --worker-urls grpc://worker:50051 \
  --model-path meta-llama/Llama-3.2-3B-Instruct \
  --mcp-config-path /path/to/mcp.json
```

The registry reads Llama-3.2-3B-Instruct with the `json` table; no parser flags are needed. See the [MCP Guide](../extensibility/mcp.md) for detailed configuration.

---

## Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

### :material-brain: Thinking Model

DeepSeek-R1 with reasoning extraction: the registry reads it with the `deepseek_v3` table.

```bash
smg launch \
  --model-path deepseek-ai/DeepSeek-R1 \
  --worker-urls grpc://worker1:50051
```

</div>

<div class="card" markdown>

### :material-function: Renamed Checkpoint

A quantized or renamed copy the registry doesn't list needs its family's table by name.

```bash
smg launch \
  --model-path /models/Qwen3-32B-FP8 \
  --tool-call-parser qwen3 \
  --worker-urls grpc://worker:50051
```

</div>

<div class="card" markdown>

### :material-all-inclusive: Full Pipeline

Qwen3 with reasoning, tool calls, MCP, and tokenizer caching.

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

This pipeline records the metrics below. The `smg_router_*` series carry `router_type="grpc"`; the MCP and Symphony metrics have no `router_type` label:

| Metric | Description |
|--------|-------------|
| `smg_router_requests_total` | Requests routed, by `model`, `endpoint` and `streaming` |
| `smg_router_ttft_seconds` | Time to first token (streaming requests) |
| `smg_router_tpot_seconds` | Time per output token (streaming requests) |
| `smg_router_tokens_total` | Input and output tokens, by `token_type` |
| `smg_symphony_outputs_total` | Model turns read, by `table` and `outcome` (`clean`, `malformed`, `failed`, `empty`, `unknown_tool`, `panicked`); an `hf` read reports table `response_template` |
| `smg_symphony_malformed_total` | Malformed outputs, by `table` and `reason` |
| `smg_symphony_calls_forbidden_total` | Calls the request's `tool_choice` forbade, read whole and dropped, by `table`: every call under `none`, and a call outside the callable tools under a named function, an allowed list or `required` (a Responses tool loop's final turn allows the request's own tools alone, so a server tool's call written on it counts too) |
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
| Reasoning stays in `content` | The model reads with the `plain` table — a checkpoint the registry doesn't list, with no table named for it — or the request set `separate_reasoning: false` | Name the family's [table](#table-names) in `--tool-call-parser` or a per-model override; compare the served name with the registry's checkpoint names |
| Tool calls come back as text in `content` | The table reading the model doesn't match its output format — most often the `plain` fallback on a renamed or quantized checkpoint | Name the right table in a `tool_parser` override or `--tool-call-parser`; for a served name of your own, a `--model-alias` that is a listed checkpoint's name also works (see [Which Table Reads a Model](#which-table-reads-a-model)) |
| Gateway exits at startup with `unknown tool-call parser` or `unknown reasoning parser`, or the pip `smg launch` reports `invalid choice` | The name is no [table's own name](#table-names) and not `hf` — other engines' parser names (`qwen_xml`, `deepseek_r1`, ...) are not read | Use a table name from the list above (spelled exactly, underscores and dots included), or `hf` |
| Worker registration fails with `declares a parser override ... the gateway cannot read with` | A label or model card names something that is no table's name and not `hf` | Fix the override name |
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

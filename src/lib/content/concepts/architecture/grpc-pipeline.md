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

Jinja2 chat templates for most models, plus native renderers for DeepSeek-V3.2, V4 and V4.1, Kimi-K3 and K3.1, Inkling2, GLM-5.3-family and template-less Mistral v15 checkpoints.

</div>

<div class="card" markdown>

### :material-memory: Tokenization Caching

Optional L0 (exact match) and L1 (prefix) caches skip re-encoding prompt content the gateway has already seen.

</div>

<div class="card" markdown>

### :material-brain: Reasoning Extraction

19 registered reasoning parsers move chain-of-thought into `reasoning_content` for DeepSeek, Qwen, Kimi, GLM, MiniMax, Nemotron, and more.

</div>

<div class="card" markdown>

### :material-function: Tool Call Parsing

24 registered tool-call parsers turn each model family's native call format into OpenAI `tool_calls`. MCP tools run in the gateway.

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

The same pipeline serves Chat Completions, the Messages API and the Responses API, gpt-oss models included: a gpt-oss prompt renders through the model's own chat template like any other model's, and its output reads with the `gpt_oss` [Symphony table](#which-table-reads-a-model), which the model's card marks ahead of every parser override, flag and alias — under `--parser legacy` too, since no legacy parser reads the family's format.

---

## Parser Selection

Every request resolves one tool-call parser and one reasoning parser for its model. SMG checks these sources in order:

1. **Per-model override**: the `tool_parser` / `reasoning_parser` of the model's card on its workers.
2. **Gateway flag**: `--tool-call-parser` / `--reasoning-parser`, which applies to every model.
3. **Automatic detection** from the model name.

Under the default `--parser symphony`, the gateway reads Chat Completions, Messages API and Responses API responses with [Symphony tables](#symphony-parsing); the same names then pick the table per model, with Symphony's checkpoint registry between the per-model overrides and the flags, as that section describes. `--parser legacy` keeps these per-model parsers as the readers — except for a model whose card marks a table (the gpt-oss family), which its table reads under either choice.

The gateway checks the flag values when it starts, against the configured `--parser`. Under the default `--parser symphony`, an unknown name stops startup with `unknown tool-call parser '<name>'` or `unknown reasoning parser '<name>'`, ending `neither a legacy tool-call parser nor a Symphony table` or `neither a legacy reasoning parser nor a Symphony table` ([Table Names](#table-names) has the full rules). Under `--parser legacy`, a `--tool-call-parser` or `--reasoning-parser` value naming none of that flag's legacy parsers stops startup with `unknown tool-call parser '<name>'` or `unknown reasoning parser '<name>'`; when the rejected name is one `--parser symphony` reads with — a name a table answers to (a [table's own name](#table-names), `muse` or `llama4_pythonic` in either flag, or the other flag's legacy name where a table answers to it, such as `qwen_xml` in `--reasoning-parser`) or `hf` — the error says so, ending `which --parser symphony reads with`. The pip `smg launch` rejects a name outside the combined legacy and Symphony lists earlier, as an invalid choice. Names must match exactly (`deepseek_r1`, not `deepseek-r1`).

### Per-Model Overrides

The process-wide flags suit a gateway that serves one model family. To serve several families from one gateway, give each model its own parsers when you register its workers. Either form works:

- **Labels**: `tool_parser` and `reasoning_parser` keys in the worker's `labels`.
- **Model card**: `tool_parser` and `reasoning_parser` fields on an explicit entry in the worker's `models` list. An explicit card keeps its own values; labels only fill the fields it leaves empty.

```bash
curl -X POST http://localhost:30000/workers \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -d '{
    "url": "grpc://coder-worker:50051",
    "models": [
      {"id": "my-coder", "tool_parser": "qwen_xml", "reasoning_parser": "qwen3"}
    ]
  }'
```

Registration fails if an override names an unknown parser (`worker <url> declares a parser override for model '<id>' the gateway cannot read with: unknown tool-call parser '<name>'`). Workers of the same model should agree. If they don't, for example during a rolling upgrade, SMG logs a warning at registration and uses the lexicographically smallest name. Kubernetes service discovery sets no parser labels, so discovered workers rely on the flags. See the [Admin API](../../reference/api/admin.md) for the worker endpoints.

Under the default `--parser symphony`, an override may also name a [Symphony table or `hf`](#symphony-parsing), giving one model its own table without touching the rest; naming a legacy tool-call parser no table answers to sends just that model back to the legacy parsers. Neither works on a model whose card marks a table — the gpt-oss family — which its table reads ahead of every name (see [Which Table Reads a Model](#which-table-reads-a-model)).

### Automatic Detection

Without an override or a flag, SMG matches the request's `model` field against name patterns. It uses the canonical name, after [model aliases](../../reference/configuration.md) resolve. Matching is case-insensitive and finds the pattern anywhere in the name, so `Qwen/Qwen3.8-2.4T-A95B` matches `qwen3.8`. The two registries break ties differently:

- **Tool-call parsers**: the longest matching pattern wins, so `deepseek-v4.1` beats `deepseek-v4`. If nothing matches, SMG doesn't parse tool calls and returns the text as `content`.
- **Reasoning parsers**: the first match in the reference table's order wins, which is why the specific DeepSeek, Qwen-thinking, Kimi and MiniMax patterns come before the broad `qwen`, `kimi` and `minimax` ones. If nothing matches, reasoning stays in `content`.

The reference tables under [Reasoning Parsers](#reasoning-parsers) and [Tool Call Parsers](#tool-call-parsers) list every pattern.

!!! tip "Names the patterns don't cover"
    Detection only sees the name clients send. A model served as `my-model` carries no family name, and some official names miss a pattern: `zai-org/GLM-4.7` contains `glm-4.7`, not `glm47`, so it gets the `glm47_moe` tool parser but no reasoning parser. For these, set `--reasoning-parser glm45` (or the right parser for your model) or a per-model override.

---

## Chat Templates and Native Renderers

In gRPC mode the gateway builds the prompt text itself. Most models use a Jinja2 chat template. An explicit template wins: a model card's `chat_template` path first, then `--chat-template`. Otherwise SMG searches the model directory in this order: a `chat_template.jinja` file, then the `chat_template` field of `tokenizer_config.json`, then the legacy `chat_template.json` file (read only when `tokenizer_config.json` carries no template), and finally any other `.jinja` file.

The `chat_template` field of `tokenizer_config.json` may also hold a list of named templates, read the way HuggingFace Transformers reads it: the `default` entry renders a plain request, and the `tool_use` entry renders a request that declares tools. A template file replaces the config's templates, named ones included.

A checkpoint may also ship a processor `chat_template.json` beside the tokenizer's template. Requests without tools then render through the processor's template, and requests with tools keep the tokenizer's — provided the processor file compiles, differs from the tokenizer's default template, and agrees with it on how a request's thinking is prepared and read, and on how a history tool call's `arguments` are written. A processor file that disagrees or does not compile is left unused with a logged warning, and every request renders through the tokenizer's templates. A template given by a model card or `--chat-template` stands alone: the processor file is ignored, unless the given path is the model directory's own `chat_template.jinja`, which counts as the checkpoint's template.

Each template takes message content in one of two formats, read from the template itself: a list of typed content parts (the OpenAI shape), or one string per message. SMG shapes a request's messages into the format of the template that renders it — on a checkpoint whose templates differ, a request that declares tools follows the tools template's format, and every other request the default (or the processor's) one.

That per-request format also decides whether media is accepted when SMG has no multimodal processor for the model (its media can only go to a worker that processes media itself): a content-parts template writes the engine's own media placeholders into the prompt, while a string-format template would render a prompt with no anchor for media that still travels with the request. Such a request is refused with 400 `multimodal_not_supported` before the template renders or any media is fetched — on Chat Completions, the Messages API (`/v1/messages/count_tokens` included) and the Responses API alike (see the [Multimodal Pipeline](multimodal.md#request-flow)).

Templates render with minijinja 2.24, so two Python Jinja2 behaviors work: conditional expressions inside keyword arguments (`namespace(name=x if x else '')`) compile, and booleans and none render as `True`, `False` and `None`.

A checkpoint that ships the Mistral family's `tekken.json` vocabulary file renders its Jinja templates the way the family's reference library builds a prompt: a control token the template writes — `[INST]`, `</s>` and the rest, the `bos_token` and `eos_token` variables it reads included — encodes as its token, while the same spelling typed into a request (message content, tool definitions, documents or `chat_template_kwargs`) stays plain text.

The rule follows the file, whether the gateway loads the `tekken.json` itself or a `tokenizer.json` beside it, and a template given by a model card or `--chat-template` renders under the same rule. It applies only to prompts the gateway renders: a flat encode — [`/v1/tokenize`](../../getting-started/tokenization-and-parsing.md#tokenize) or the Python library's `encode` — still reads a control spelling as its token.

### Native Renderers

Some checkpoints ship a Python prompt encoder instead of a Jinja template. For these, SMG uses a native Rust port of that encoder, tested against the reference output. The tokenizer picks the renderer from the `config.json` next to the tokenizer files — except Mistral v15, which is selected from `tekken.json` itself. The DeepSeek, Kimi-K3, Kimi-K3.1 and Inkling2 renderers replace the Jinja template entirely, so `--chat-template` has no effect on those checkpoints.

The GLM-5.3 family works the other way around: those checkpoints ship Jinja templates, and SMG carries a native port of the family's official ones. The port stands in only while every active template is the checkpoint's official one — the template a plain request renders through and the one a request that declares tools does, a named `tool_use` or processor template included. A different template in either place, a `--chat-template` replacement included, sends every request through minijinja.

Mistral v15 goes further still: a checkpoint whose `tekken.json` declares `config.version` `"v15"` renders natively only when it has no chat template at all. Any template — shipped with the checkpoint, given by a model card or `--chat-template`, or set afterwards — takes precedence, and every request renders through minijinja under the tekken control-token rule above. NemoChonk ships no template and renders natively; Mistral Medium 3.5, Small 4 and Large 4 ship their own and render through them.

| Renderer | Selected when `config.json` has | Thinking key (renderer default) | Native `reasoning_effort` values | Notes |
|----------|----------------------------------|--------------|----------------------------------|-------|
| DeepSeek-V3.2 | architecture `DeepseekV32ForCausalLM` | `thinking` or its `enable_thinking` alias (default off) | None | Renders a `developer` message as a user turn with its content under a `# The user's message is:` heading |
| DeepSeek-V4 | architecture `DeepseekV4ForCausalLM` | `thinking` or its `enable_thinking` alias (default on) | `low`, `high`, `max` | Thinking stays on for every `reasoning_effort` except `"none"` |
| DeepSeek-V4.1 | architecture `DeepseekV41ForCausalLM` or `model_type: deepseek_v41` | `thinking` or its `enable_thinking` alias (default on) | `low`, `medium`, `high`, `xhigh`, `max`, or an integer budget from 1 to 100 | Continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Inkling2 | architecture `Inkling2ForConditionalGeneration` or `Inkling2LoopForConditionalGeneration`, or `model_type: inkling2` or `inkling2_loop` | None — no thinking switch; the effort line always renders | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or a number from 0 to 0.99 (default 0.9) | Selected even when the checkpoint ships a chat template; encodes the prompt piece by piece, so control-token text inside a message stays text; continues a trailing assistant message natively with `continue_final_message`; reads tool-call `arguments` as written |
| Kimi-K3 | architecture `KimiK3ForConditionalGeneration` or `model_type: kimi_k3` | `thinking` or its `enable_thinking` alias (default on) | `low`, `high`, `max` (default `max`; rendered only while thinking is on) | Encodes the prompt piece by piece, so control-token text inside a message stays text; reads tool-call `arguments` as written |
| Kimi-K3.1 | architecture `KimiK31ForConditionalGeneration` or `model_type: kimi_k31` | `thinking` or its `enable_thinking` alias (default on) | `low`, `medium`, `high`, `max` (default `max`; rendered only while thinking is on) | Kimi-K3's encoder with `medium` added to the effort values; all other Kimi-K3 behavior applies |
| Kimi-K2.5 | architecture `KimiK25ForConditionalGeneration` or `model_type: kimi_k25` | From the Jinja template | None | Keeps the Jinja template, but renders tool declarations as TypeScript with a port of the checkpoint's `tool_declaration_ts.py` |
| GLM-5.3 family | `model_type: glm_moe_dsa` with architecture `GlmMoeDsaForCausalLM` (the text-only GLM-5.2/5.3 releases), `model_type: glm5_next` with `Glm5NextForConditionalGeneration` (GLM-5.3-Flash), or `model_type: glm_loop` with `GlmLoopForConditionalGeneration` (GLM-5.4) | None — no thinking switch; the `Reasoning Effort:` line always renders | `low`, `high` (any other value, or none, renders `Max`) | A native port of the family's official templates (GLM-5.4 ships GLM-5.3-Flash's), selected only while every active template is the checkpoint's official one; otherwise every request renders through minijinja |
| Mistral v15 | Nothing — selected when `tekken.json` has `config.version: "v15"` and no chat template is shipped, given at load or set later | None — no thinking switch; the effort renders as a `[MODEL_SETTINGS]` field | `low`, `high`, `max` (NemoChonk's list) — each checkpoint's `tekken.json` declares its own values and default; a value outside the list fails the request, and a request that sets no effort renders the declared default | Writes `reasoning_effort` and a JSON response format's schema into a `[MODEL_SETTINGS]` block; control-token text inside a message stays text; continues a trailing assistant message natively with `continue_final_message`; takes tool-call `arguments` as written, parsing the JSON itself |

DeepSeek-V4 and V4.1 render a `developer` message as a plain user turn, and Kimi-K3, K3.1, Inkling2 and Mistral v15 render it as a system message. While thinking is on, the three DeepSeek renderers drop a developer message that comes before the last user turn, in the same pass that drops the conversation's earlier reasoning. A trailing developer message is itself the last user turn and stays, and a request whose prompt lists tools switches the drop off. Under [SMG's DeepSeek V4 profile](../../reference/api/openai.md#provider-profiles), `tool_choice: none` leaves the prompt without tools, so the drop stays on (see [What the Table Reads](#what-the-table-reads)). These rules apply to Chat Completions requests; the [Responses API](../../reference/api/responses.md) folds a `developer` input item into the system prompt before any renderer runs.

A request's `tools` never attach to a developer message. The DeepSeek-V3.2 and V4 renderers put them on the leading system message, inserting an empty one when the conversation opens with another role; DeepSeek-V4.1 puts them on the first system message wherever it sits, inserting an empty leading one only when the conversation has none.

SMG renders every DeepSeek-V4 checkpoint with the same effort table the serving engine's own copy of the encoder carries, whatever the checkpoint's own `encoding/encoding_dsv4.py` says — the engine never reads that file, and neither does SMG. While thinking is on, `low` writes no effort prefix, `high` writes the "Absolute maximum" prompt, and `max` a stronger "Beyond maximum" one; a thinking request that sets no `reasoning_effort` renders `high`'s prompt.

DeepSeek-V4.1 revisions are identified from the checkpoint's own `encoding/encoding.py`. Under the refreshed encoder's table — also the fallback without the file (a tokenizer directory streamed from a worker carries no `encoding/`) — `low`, `medium`, `high` and `max` render budgets 50, 62, 75 and 100, and `xhigh` renders `high`'s budget. Under the first published encoder, `low`, `high`, `xhigh` and `max` render 25, 50, 75 and 100, and `medium` renders `high`'s budget.

A request goes through SMG's DeepSeek V4 profile when a `/`-separated part of its model name is `deepseek-v4-flash`, `deepseek-v4-pro`, `deepseek-v4.1-flash`, `deepseek-v4.1-flash-1017` or `deepseek-flash` (in any case), as in `deepseek-ai/DeepSeek-V4-Flash`. The profile resolves the thinking toggle once — on unless the request turns it off — and writes the answer to `chat_template_kwargs.thinking` when that key is unset (see [Defaults and Rewrites](../../reference/api/openai.md#defaults-and-rewrites)).

Kimi-K3 and K3.1 append a response-channel stub after the assistant header. The engine receives the stub, but the `prompt_tokens` that clients see leave it out, matching Moonshot's billing.

Kimi-K3.1 takes `medium` through a `chat_template_kwargs.thinking_effort` entry or the `reasoning_effort` field, not through `thinking.effort`, which stays `low`, `high` or `max` on every Kimi-K3-named model (see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). While thinking is on, a `thinking_effort` entry is validated against the checkpoint's own effort list — on Kimi-K3, `medium` fails the request with an error naming the supported values — but a `reasoning_effort` naming an effort the checkpoint lacks gets the default `max` directive instead.

The Inkling2 renderer encodes the prompt by typed segments — each structural token as its checkpoint ID, each text payload as ordinary text. Loading fails unless the checkpoint's tokenizer carries the renderer's control tokens, as special tokens at their fixed IDs.

The Inkling2 renderer has no thinking switch: the effort always renders, as a `Thinking effort level:` system turn placed after the conversation's leading system and developer messages. A named `reasoning_effort` renders its number (`none` 0, `minimal` 0.1, `low` 0.2, `medium` 0.7, `high` 0.9, `xhigh` and `max` 0.99), a numeric value — a number or numeric string from 0 to 0.99 — renders rounded to two decimals, and a request that sets no effort renders 0.9. An unrecognized name or a number outside that range fails the request. In `chat_template_kwargs`, the renderer takes only `reasoning_effort`, `continue_final_message`, `tool_choice` and `response_format`; any other entry fails the request.

A JSON response format (`json_object` or `json_schema`) on an Inkling2 model requires the reasoning kept separate and no partial assistant text: a request that sets `separate_reasoning: false`, or that continues a final assistant message with non-empty text, is refused before the prompt renders. Continuing an empty final assistant message is allowed.

The GLM-5.3 renderer opens every prompt with a `Reasoning Effort:` system line: `low` and `high` render as `Low` and `High`, and any other value — or a request that sets no effort — renders `Max`. A true `clear_thinking` entry in `chat_template_kwargs` drops the reasoning of assistant turns before the last user message; under the z.ai provider profile, `thinking.clear_thinking` writes that entry when the key is unset (see [Defaults and Rewrites](../../reference/api/openai.md#defaults-and-rewrites)).

On a GLM-5.3-Flash or GLM-5.4 checkpoint whose every active template is the official one, a control spelling the template writes — `</think>`, `<|assistant|>`, `<tool_call>` and the rest — encodes as its token only where the template writes it: the same spelling typed into a request, whether in message content, a tool definition, a tool result or an assistant prefill, encodes as plain text. The rule holds when such a checkpoint renders through minijinja too: a `chat_template_kwargs` entry named `messages`, `tools` or `add_generation_prompt` sends the request through the official template under minijinja instead of the native port, and for the same inputs the two render the same prompt and the same token IDs.

On every checkpoint of the family, the renderer splits an assistant history message whose `content` carries `</think>` but no `reasoning_content` field, the way the official template does: what stands before the first `</think>` — after the last `<think>` preceding it, when there is one — renders as the turn's reasoning inside the template's own think tags, and what follows the last `</think>` renders as the answer, surrounding whitespace dropped. A message that carries `reasoning_content` keeps its `content` whole: a `</think>` inside it is not split out.

The Mistral v15 renderer writes the request's settings into one `[MODEL_SETTINGS]` JSON block just before the first user turn (after the `[AVAILABLE_TOOLS]` list when the request declares tools). `reasoning_effort` renders there, validated against the list the checkpoint's `tekken.json` declares — NemoChonk declares `low`, `high` and `max` — and a request that sets no effort renders the checkpoint's declared default; a value outside the list fails the request, on NemoChonk `none` and `minimal` included. A JSON response format renders there too: `json_schema` writes the request's schema, and `json_object` a schema that accepts any object or array; `text` and `structural_tag` write nothing, and a checkpoint whose `tekken.json` declares no JSON-schema support refuses a JSON response format.

The Mistral v15 renderer has no thinking switch: a generation prompt never ends inside a think block, and an assistant history message's reasoning — `reasoning_content`, `reasoning` or `thinking` content parts — renders between `[THINK]` and `[/THINK]`. A v15 checkpoint that renders natively fails to load unless its `tekken.json` carries a `model_settings_builder` block, and fails to render unless the file names every control token the renderer writes.

### Thinking and Reasoning Effort

Reasoning controls reach the template as template variables. The request fields are documented in the [OpenAI-Compatible API](../../reference/api/openai.md).

- **Template kwargs**: `reasoning_effort` (or `thinking.effort`, which takes precedence), `tool_choice` and `response_format` are passed to the template as kwargs of the same name. An entry in `chat_template_kwargs` overrides `tool_choice` and `response_format`, but not the effort: a `reasoning_effort` entry applies only when the request sets no effort of its own.
- **Thinking on or off**: `thinking.type` (`enabled` or `disabled`) sets the preference (for how it ranks against a conflicting `reasoning_effort` or `chat_template_kwargs` entry, see [Thinking and Reasoning Effort](../../reference/api/openai.md#thinking-and-reasoning-effort)). Without it, a `reasoning_effort` of `"none"` or `"minimal"` means off, with two exceptions: the DeepSeek-V4 renderer keeps thinking on for every value but `"none"`, and on MiniMax models no effort value turns thinking off (MiniMax reads `"none"` as the model's default thinking depth and `"minimal"` as `low`). SMG writes the preference under the key the template actually reads: `enable_thinking` (Qwen3, GLM, Nemotron), `thinking` (DeepSeek, Kimi), or `thinking_mode` set to `"enabled"` or `"disabled"` (MiniMax-M3). A value you pass for that key in `chat_template_kwargs` wins. The native DeepSeek, Kimi-K3 and K3.1 renderers read an `enable_thinking` entry there as an alias for `thinking`, with the same force; when a request sets both keys, the `thinking` entry decides, except on DeepSeek-V4.1, which rejects a pair that disagrees.
- **Native effort names**: the DeepSeek-V4, V4.1, Kimi-K3, K3.1, Inkling2, GLM-5.3 and Mistral v15 renderers turn the values in the table above into their own effort prompt text.
- **Parser arming**: the reasoning parser follows the same decision. When thinking is on, it starts in reasoning mode, so the prompt and the parser agree.

When a request sets none of these controls, the template's own default stands. For a Jinja template, SMG reads that default from what the template renders, not from its source text. When a template with a thinking switch is loaded or replaced, SMG renders one bare user turn (generation prompt included) three times: with the switch absent, on and off. The three renders share one clock instant, so a template that writes the current time writes the same time in all three. The default is on when the switch-absent render equals the on render alone, and off when it equals the off render alone. A template that opens a `<think>` block only when its switch is defined and true therefore defaults off: an unset switch is not true.

When the renders do not settle the default — one of the three fails, or the switch-absent render equals neither of the others, or equals both (a switch that moves nothing on a bare turn) — SMG reads the default from the template's text instead.

The native renderers that replace the Jinja template have the fixed defaults listed in the table above. Kimi-K2.5 keeps the Jinja template, so the render-based detection applies to it. The GLM-5.3 renderer stands in only for the family's official templates, which have no thinking switch at all. The Mistral v15 renderer runs only on a checkpoint with no template at all and has no thinking switch either; a v15 checkpoint with a template renders through it, and that template's own default stands.

---

## Reasoning Parsers

Reasoning parsers separate chain-of-thought from the final answer. Models that emit thinking tokens before their response need one.

### Configuration

| Option | `--reasoning-parser` |
|--------|---------------------|
| Default | [Per-model override](#per-model-overrides), otherwise auto-detected from the model name |

### Supported Parsers

| Model family | Parser |
|--------------|--------|
| DeepSeek-R1 | `deepseek_r1` |
| DeepSeek-V3.1 | `deepseek_v31` |
| DeepSeek-V4 | `deepseek_v4` |
| DeepSeek-V4.1 | `deepseek_v41` |
| Qwen3 and later hybrid-thinking Qwen models | `qwen3` |
| Qwen3 `-Thinking` checkpoints | `qwen3_thinking` |
| GLM-4.5, GLM-4.7, GLM-5.x | `glm45` |
| Kimi-K2 (Instruct) | `kimi` |
| Kimi-K2-Thinking | `kimi_thinking` |
| Kimi-K2.5 | `kimi_k25` |
| Kimi-K3 | `kimi_k3` |
| MiniMax-M2 | `minimax` |
| MiniMax-M3 | `minimax_m3` |
| Nemotron Nano, Nemotron Super, Nemotron-3 family | `nano_v3` |
| Command-R, Command-A | `cohere_cmd` |
| Step-3 | `step3` |
| Inkling | `inkling` |

### Complete Parser Reference

All 19 registered reasoning parsers, in auto-detection order (the first match wins):

| Parser | Auto-detected when the model name contains | Markers | Starts in reasoning |
|--------|--------------------------------------------|---------|---------------------|
| `deepseek_r1` | `deepseek-r1` | `<think>` / `</think>` | Yes |
| `deepseek_v41` | `deepseek-v4.1`, `deepseek_v41`, `deepseek-v41` | `<think>` / `</think>`; a `<｜DSML｜ calls>` tool block also ends reasoning | No |
| `deepseek_v4` | `deepseek-v4`, `deepseek_v4` | `<think>` / `</think>` | No |
| `deepseek_v31` | `deepseek-v3.1`, `deepseek-v3-1` | `<think>` / `</think>` | No |
| `qwen3_thinking` | `qwen3-thinking`, `qwen-thinking` | `<think>` / `</think>` | Yes |
| `qwen3` | `qwen3`, `qwen` | `<think>` / `</think>` | No |
| `glm45` | `glm45`, `glm47`, `glm-5` | `<think>` / `</think>` | No |
| `kimi_thinking` | `kimi-k2-thinking` | `<think>` / `</think>` | Yes |
| `kimi_k25` | `kimi-k2.5` | `<think>` / `</think>` | No |
| `kimi_k3` | `kimi-k3`, `kimi_k3` | XTML `think` channel (`<\|open\|>think<\|sep\|>` ... `<\|close\|>think<\|sep\|>`) | No |
| `kimi` | `kimi` | `◁think▷` / `◁/think▷` | No |
| `step3` | `step3` | `<think>` / `</think>` | Yes |
| `minimax_m3` | `minimax-m3`, `mm-m3` | `<mm:think>` / `</mm:think>`; stray `</mm:think>` markers before the answer are dropped | No |
| `minimax` | `minimax`, `minimax-m2`, `mm-m2` | `<think>` / `</think>` | Yes |
| `cohere_cmd` | `command-r`, `command-a`, `c4ai-command`, `cohere` | `<\|START_THINKING\|>` / `<\|END_THINKING\|>` | No |
| `nano_v3` | `nemotron-nano`, `nemotron-super`, `nano-v3`, `nemotron-3` | `<think>` / `</think>` | No |
| `inkling` | `inkling` | TML typed blocks such as `<\|content_thinking\|>`; decoded with special tokens kept | No |
| `base` | Not auto-detected | `<think>` / `</think>` | No |
| `passthrough` | Not auto-detected | None; all text stays in `content` | No |

"Starts in reasoning" is the parser's own default. The gateway also starts a parser in reasoning mode when a request has thinking on for a template or renderer with a thinking toggle, such as Qwen3, GLM, Nemotron, DeepSeek-V4 and V4.1, and Kimi-K3. The model's first tokens then count as reasoning.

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

Set `"separate_reasoning": false` in a request to leave the reasoning text in `content`. When streaming, a parser holds back text that might be the start of a marker, such as a trailing `</thi`. At the end of the stream it releases that text to the correct field instead of dropping it. This hold does not delay a chat request's logprobs: the entries still go out with their chunk, the reasoning tokens and the markers included (see [Token Logprobs](#token-logprobs)).

Streaming detokenization holds bytes back in a similar way while a multi-byte character is split across tokens: a token that ends mid-character emits nothing until the character's remaining bytes arrive. When generation itself ends mid-character — for example, when `max_tokens` runs out partway through a character's tokens — the end of the stream releases any complete text the decoder still holds and drops the incomplete trailing character rather than rendering it as a replacement character (`U+FFFD`). Stray invalid bytes that are not the start of a character still render as `U+FFFD`. Non-streaming responses decode the same way: a response cut off mid-character ends at the last complete character.

Decoding the same token IDs all at once — a flat decode, such as a [`/v1/detokenize`](../../getting-started/tokenization-and-parsing.md#detokenize) call — does not drop the incomplete trailing character: its bytes render as replacement characters, and with some tokenizers, characters next to them decode as replacement characters too. Detokenized text can therefore differ from the response text at the very end.

---

## Tool Call Parsers

Tool call parsers turn each model's native tool-call syntax into OpenAI `tool_calls`.

### Configuration

| Option | `--tool-call-parser` |
|--------|----------------|
| Default | [Per-model override](#per-model-overrides), otherwise auto-detected from the model name |

### Supported Parsers

| Model family | Parser |
|--------------|--------|
| GPT, Claude, Gemini, Gemma, and other Llama and GLM models that emit plain JSON | `json` |
| Llama 3.2 | `llama` |
| Llama 4 | `pythonic` |
| Mistral, Mixtral | `mistral` |
| Qwen2.5, Qwen3 | `qwen` |
| Qwen3-Coder, Qwen3.5, Qwen3.6, Qwen3.8 | `qwen_xml` |
| Nemotron-3 family (Nano, Super, Ultra, 3.5) | `qwen_xml` (alias `nemotron`) |
| DeepSeek-V3 | `deepseek` |
| DeepSeek-V3.1 | `deepseek31` |
| DeepSeek-V3.2, DeepSeek-V3.2-Exp | `deepseek32` |
| DeepSeek-V4 | `deepseek_v4` |
| DeepSeek-V4.1 | `deepseek_v41` |
| GLM-4.5, GLM-4.6 | `glm45_moe` |
| GLM-4.7, GLM-5.x | `glm47_moe` |
| Kimi-K2 | `kimik2` |
| Kimi-K3 | `kimi_k3` |
| MiniMax-M2 | `minimax_m2` |
| MiniMax-M3 | `minimax_m3` |
| Command-R, Command-A | `cohere` |
| Step-3 | `step3` |
| Sarashina | `sarashina` |
| Inkling | `inkling` |

### Complete Parser Reference

All 24 registered tool-call parsers. For auto-detection, the longest matching pattern wins. The last column shows the constraint sent for a forced `tool_choice` when the parser is set by `--tool-call-parser` or an override (see [Constrained Decoding](#constrained-decoding-xgrammar)).

| Parser | Auto-detected when the model name contains | Format | Forced-call constraint |
|--------|--------------------------------------------|--------|------------------------|
| `passthrough` | Not auto-detected | No parsing; text is returned unchanged | JSON schema |
| `json` | `gpt-4`, `gpt-3.5`, `claude-`, `gemini-`, `gemma-`, `palm-`, `llama-`, `meta-llama-`, `glm-` | `{"name": ..., "arguments": {...}}`, or an array of these (`parameters` is also accepted) | JSON schema |
| `mistral` | `mistral-`, `mixtral-` | `[TOOL_CALLS] [{"name": ..., "arguments": {...}}]` | Structural tag |
| `qwen` | `qwen` | `<tool_call>{"name": ..., "arguments": {...}}</tool_call>` | JSON schema |
| `qwen_xml` | `qwen3.5`, `qwen3.6`, `qwen3.8`, `qwen3-coder`, `nemotron-3` | `<tool_call><function=NAME><parameter=KEY>VALUE</parameter></function></tool_call>` | JSON schema |
| `qwen_coder` | Not auto-detected (alias of `qwen_xml`) | Same as `qwen_xml` | JSON schema |
| `nemotron` | Not auto-detected (alias of `qwen_xml`) | Same as `qwen_xml` | JSON schema |
| `pythonic` | `llama-4`, `meta-llama-4`, `deepseek-` | `[get_weather(city="SF"), ...]` with Python literals | JSON schema |
| `llama` | `llama-3.2`, `meta-llama-3.2` | `<\|python_tag\|>{"name": ..., "parameters": {...}}` (the tag is optional) | JSON schema |
| `deepseek` | `deepseek-v3` | `<｜tool▁call▁begin｜>function<｜tool▁sep｜>NAME` followed by a fenced JSON block | JSON schema |
| `deepseek31` | `deepseek-v3.1` | `<｜tool▁call▁begin｜>NAME<｜tool▁sep｜>{json}<｜tool▁call▁end｜>` | JSON schema |
| `deepseek32` | `deepseek-v3.2` (also matches DeepSeek-V3.2-Exp names) | DSML: `<｜DSML｜invoke name="...">` and `<｜DSML｜parameter name="..." string="true\|false">` inside a `<｜DSML｜function_calls>` block | JSON schema |
| `deepseek_v4` | `deepseek-v4` | DSML inside a `<｜DSML｜tool_calls>` block | JSON schema |
| `deepseek_v41` | `deepseek-v4.1`, `deepseek-v41`, `deepseek_v41` | Spaced DSML: `<｜DSML｜ calls>`, `<｜DSML｜ invoke ...>`, `<｜DSML｜ parameter ...>` | Structural tag |
| `glm45_moe` | `glm-4.5`, `glm-4.6` | `<tool_call>NAME`, then `<arg_key>K</arg_key>` / `<arg_value>V</arg_value>` pairs on separate lines | JSON schema |
| `glm47_moe` | `glm-4.7`, `glm-5` | `<tool_call>NAME<arg_key>K</arg_key><arg_value>V</arg_value></tool_call>` | Structural tag, reasoning-aware |
| `step3` | `step3`, `step-3` | `<｜tool_call_begin｜>function<｜tool_sep｜><steptml:invoke name="...">` with `<steptml:parameter>` elements | JSON schema |
| `kimik2` | `kimi-k2` | `<\|tool_call_begin\|>functions.NAME:IDX<\|tool_call_argument_begin\|>{json}<\|tool_call_end\|>` | Structural tag |
| `kimi_k3` | `kimi-k3`, `kimi_k3` | XTML `tools` channel: `<\|open\|>call tool="NAME" index="N"<\|sep\|>` with `argument` elements | Structural tag |
| `inkling` | `inkling` | TML: `<\|message_model\|>NAME<\|content_invoke_tool_json\|>{"name": ..., "args": {...}}<\|end_message\|>` | Structural tag |
| `minimax_m2` | `minimax` | `<minimax:tool_call><invoke name="..."><parameter name="...">V</parameter></invoke></minimax:tool_call>` | JSON schema |
| `minimax_m3` | `minimax-m3`, `mm-m3` | Every tag is prefixed with `]<]minimax[>[`; parameters nest as XML elements | Structural tag, reasoning-aware |
| `cohere` | `command-r`, `command-a`, `c4ai-command`, `cohere` | `<\|START_ACTION\|>{"tool_name": ..., "parameters": {...}}<\|END_ACTION\|>` | JSON schema |
| `sarashina` | `sarashina` | `[{'name': ..., 'arguments': {...}}]` as a Python literal, with an optional `<\|tool_calls\|>` prefix | JSON schema |

### Parsing Behavior

- **Schema-aware arguments**: the XML-style parsers (`qwen_xml` and its aliases, `glm45_moe`, `glm47_moe`, `minimax_m2`, `minimax_m3`) convert argument values to the types the tool's JSON schema declares. `minimax_m3` also resolves properties declared under `oneOf`, `anyOf` or `allOf`. It turns an empty container element into `[]` or `{}`, and recovers the missing closing tag of an empty nested container (smg-project/smg#2370, smg-project/smg#2422, smg-project/smg#2567).
- **Special tokens**: when a request carries tools and `tool_choice` isn't `none`, the gateway decodes with special tokens kept, so the parser sees its trigger tokens. Under a JSON-schema constraint the output has no trigger tokens, so the request's own `skip_special_tokens` applies.
- **Streaming**: arguments stream as deltas. If a parser buffers text as a possible tool call and it never becomes one, the text is sent as `content` instead of being dropped. The `json`, `llama`, `mistral`, `qwen` and `cohere` parsers do this (smg-project/smg#2271), as do the DeepSeek DSML parsers (smg-project/smg#2525) and `minimax_m3`, which releases a false tool-call start as soon as it can no longer match (smg-project/smg#2423). `qwen_xml` keeps each call's arguments separate, even when several calls arrive in one chunk or a value contains `}` (smg-project/smg#2490).
- **Tool call IDs**: `call_` plus 24 hex characters by default. For model names containing `kimi`, IDs follow the Kimi reference format instead: `functions.NAME:N`, or `NAME_N` when the name also contains `k3`. `N` counts tool calls across the whole conversation (smg-project/smg#2104).
- **Logprobs**: parsing never removes a call's tokens from a chat response's logprobs — the call's framing and arguments keep their entries, streamed or not (see [Token Logprobs](#token-logprobs)).

### Tool Execution Flow

1. **Parse**: the resolved parser extracts calls from the model output. Text outside the calls stays in `content`.
2. **Return**: Chat Completions returns the calls in `tool_calls` with `finish_reason: "tool_calls"`, unless the engine stopped for `length` or an error. The Messages API returns `tool_use` blocks with `stop_reason: "tool_use"`.
3. **Execute (Responses API)**: on `/v1/responses`, the gateway runs calls to MCP tools itself, appends the results to the conversation, and resumes generation. The request's `max_tool_calls`, capped by the gateway, bounds the loop. See [MCP](../extensibility/mcp.md).

---

## Token Logprobs

The parsers above split the output's text, not its logprobs. On Chat Completions, a request that sets `logprobs: true` gets one entry per generated token, in generation order, as the engine reports them — whichever parser or [Symphony table](#symphony-parsing) reads the output, and wherever each token's text lands. Reasoning text and its markers, tool-call syntax, and markers the parser drops all keep their entries. Every entry sits in the choice's `logprobs.content` list, even when the token's text went to `reasoning_content` or `tool_calls`, and carries exactly the number of `top_logprobs` alternatives the request asked for — none when it asked for none.

When streaming, a chunk's entries arrive on its first delta, whether that delta is `content`, `reasoning_content` or a tool call's. A chunk whose tokens produce no delta — one holding only a reasoning opener the parser consumed, or a tool call's closing syntax — sends its entries on an empty `delta` instead, so the stream carries every token's entry exactly once even when the text itself is held back or dropped. The two modes differ at a `stop` sequence the gateway matched: a stream's entries end at the match, while a non-streaming response lists every token the engine reported, including any past it.

These rules apply to Chat Completions. The [Responses API](../../reference/api/responses.md) returns logprobs only when a non-streamed request asks for them with `include: ["message.output_text.logprobs"]`, and they cover the final message's output text alone.

---

## Symphony Parsing

Under the default `--parser symphony`, the gateway reads a model's output with a **Symphony table**: one description of the model's output format that yields the reasoning, content and tool calls together, in place of the separate [reasoning](#reasoning-parsers) and [tool-call](#tool-call-parsers) parsers above. `--parser legacy` keeps those parsers for the whole gateway, except for a model whose card marks a table — the gpt-oss family (below) — which its table reads under either choice. Symphony applies to Chat Completions, the Messages API and the Responses API on this pipeline; every other endpoint keeps the legacy parsers. On `/v1/responses` it reads every model turn, the turns of an [MCP tool loop](../extensibility/mcp.md) included. The response shape does not change: the streaming deltas and message fields clients see are the same as under the legacy parsers.

### Which Table Reads a Model

Ahead of every source stands the table a model's own cards mark. A worker's card for the model that lists the `GptOssForCausalLM` architecture or the `gpt_oss` model type (each as written), or whose ID contains `gpt-oss` in any case, marks the model for the `gpt_oss` table; a worker that lists no card for the requested model marks it when the worker's own model ID contains `gpt-oss`. The marked table reads the model whatever the overrides, the flags and the aliases name — under `--parser legacy` and a `legacy` [request header](#per-request-switch-and-response-header) too, since no legacy parser reads the family's format.

When a gRPC or ZMQ worker of such a model registers under the default `--parser symphony`, a warning names the table, the model and each parser name that is set but not asked: the worker's own overrides at every registration, and at the one registration that first marks the model, the gateway's flags and the overrides of the workers registered before it. A name that selects the marked table itself (`gpt_oss`) draws no warning.

For every other model, four sources decide, in order: the model's `tool_parser` / `reasoning_parser` [per-model overrides](#per-model-overrides), the registry of checkpoints Symphony knows, the `--tool-call-parser` / `--reasoning-parser` flags, and the model's [`--model-alias`](../../reference/configuration.md#model-aliases) names. The overrides decide when they select anything (the selection rules below). When they select nothing, the registry's table reads a checkpoint it knows — ahead of the flags, so a fleet-wide flag never reads a family the registry has a table for. The flags decide only for models the registry does not know. The aliases decide last: when nothing at all is named for the model and auto-detection finds no parser by its served name, a `--model-alias` that is the name of a checkpoint the registry lists gives the model that checkpoint's table (below). When every source selects nothing, the legacy parsers read with their own auto-detection. Within a source, when both names are set, the tool-call name decides.

| Names a source sets | What they select |
|---------------------|------------------|
| A table's name, or another name a table answers to (see [Table Names](#table-names)) | That table, for every request for the model |
| `hf` | The table the model's `response_template` compiles into (below) |
| Any other legacy tool-call parser's name, `passthrough` included | The legacy parsers — the per-model escape hatch when a table misreads |
| No names | Nothing: the next source decides |

A name selects the legacy parsers only when it is a legacy tool-call name no table answers to, or `passthrough` as the reasoning name alone. A reasoning name alone that no table answers to, such as `deepseek_r1`, selects nothing, since every table reads the thought channel; a known checkpoint still reads with the registry's table.

A reasoning name a table answers to can still select nothing when it stands alone. `kimi`, the [`kimi` table](#table-names)'s own name, and `cohere_cmd`, a name the [`command` table](#table-names) answers to, both give way: the registry's table reads a checkpoint it knows, and what the next source's names select reads the others. Only where nothing else selects a reader does the name's table read the model, in place of the legacy parsers — both channels, so a call written in another family's syntax stays content.

Which giving-way name's table reads, where one does, follows the reasoning name in force: the override's before the flags'. Where the override sets one such name alone and the flags another, the override's table reads; where the override's only name is a reasoning name no table answers to, such as `deepseek_r1`, the legacy parsers read even when the flags' only name is `kimi` or `cohere_cmd`.

When the registry's table reads a model whose overrides select no reader while the flags select a different reader, registration logs a warning saying so, once per model.

The registry matches the repository name — the text after the last path separator — exactly and without regard to case, under any organization or path: `Qwen/Qwen3-8B`, `qwen3-8b` and a local path ending in `Qwen3-8B` all read with the same table. Unlike legacy auto-detection, which finds a pattern anywhere in the name, a renamed or quantized checkpoint the registry does not know, such as `Qwen3-8B-FP8`, matches nothing: the flags read it, or the legacy parsers when the flags name no table; for a served name auto-detection also finds no parser by, a `--model-alias` can stand in (below). The [`x-smg-parser` response header](#per-request-switch-and-response-header) tells you which parser read a given response.

A `--model-alias` can stand in for a served name that carries no family pattern at all, such as an in-house deployment name. When three things hold — no parser name is set for the model at all (neither its overrides nor the flags name anything, not even a reasoning name), the registry does not list its served name, and legacy auto-detection finds no parser for that name either — an alias that is a listed checkpoint's name gives the model that checkpoint's table. With `--model-alias Qwen3-8B=team-chat-v1`, a model served as `team-chat-v1` reads with the `qwen3` table. When several aliases of one model are names the registry lists, the first in sorted order gives its table.

The alias is matched as a served name is, by its repository name without regard to case, and only `--model-alias` names count — an `aliases` entry on a worker's model card is not consulted. The auto-detection condition is why `Qwen3-8B-FP8` above keeps the legacy parsers whatever its aliases name: detection still finds `qwen` in that name.

When the first worker of a model read this way registers, an `info` log names the table and the alias that gives it. When another listed alias of the model names a different table, a warning follows, naming each such alias with its table; the first in sorted order still decides. To pick the table yourself, name one in the model's [per-model overrides](#per-model-overrides), or in the flags for every model.

### Table Names

The 42 tables are named `qwen3`, `qwen3_tagged`, `qwen3_tagged_direct`, `qwen2.5`, `deepseek_v4`, `deepseek_v4.1`, `seed_oss`, `hy4`, `hy_v3`, `ling`, `iquest`, `olmo3`, `lfm2.5`, `xlam`, `json`, `minimax_m2`, `minimax_m3`, `steptml`, `mistral_v13`, `llama_nemotron`, `command`, `kimi_k3`, `inkling`, `inkling2`, `minicpm5`, `dots3`, `gemma4`, `function_gemma`, `glm`, `glm4`, `k2_horizon`, `longcat`, `muse_spark`, `plain`, `deepseek_v3`, `deepseek_v3.1`, `deepseek_v3.2`, `llama4`, `mistral`, `kimi_k2`, `kimi` and `gpt_oss`. A table's name is valid wherever a parser name is: the flags, worker labels and model cards.

A table also answers to the names of the legacy parsers that read its format, so a model whose override already sets one of these names reads with the table under the default `--parser symphony`, with no change to the override. Two names in the table below are no legacy parser's: `muse`, the name downstream launchers pass for Muse models, and `llama4_pythonic`, an engine's exact name for the Llama 4 table — the generic `pythonic` keeps the legacy parsers, since the DeepSeek R1 line still carries that name.

| Name | Reads with table |
|------|------------------|
| `qwen` | `qwen3` |
| `qwen_xml`, `qwen_coder`, `nemotron` | `qwen3_tagged` |
| `glm47_moe` | `glm` |
| `glm45_moe` | `glm4` |
| `hy_v4` | `hy4` |
| `deepseek31`, `deepseek_v31` | `deepseek_v3.1` |
| `deepseek` | `deepseek_v3` |
| `deepseek32` | `deepseek_v3.2` |
| `deepseek_v41` | `deepseek_v4.1` |
| `llama4_pythonic` | `llama4` |
| `minimax` | `minimax_m2` |
| `muse` | `muse_spark` |
| `cohere`, `cohere_cmd` | `command` |
| `kimik2`, `kimi_thinking`, `kimi_k25` | `kimi_k2` |
| `llama` | `json` |

`llama` reads with the `json` table because Llama 3.2's models write Llama 3.1's format: the call object bare or behind `<|python_tag|>`, parallel calls as consecutive objects (`;` or a blank line between them). One reading differs from the legacy `llama` parser's: that parser takes the tag anywhere in the text, while the table reads it at the output's start only, so an output with prose before the tag stays content whole.

`cohere` and `cohere_cmd` — the legacy Command tool-call and reasoning parsers' names — read with the `command` table: the thought between `<|START_THINKING|>` and `<|END_THINKING|>`, the calls as one JSON list between `<|START_ACTION|>` and `<|END_ACTION|>` (a bare object there is one call, which the legacy `cohere` parser also reads), and the answer with its `<|START_RESPONSE|>` / `<|END_RESPONSE|>` markers dropped.

As with every name a table answers to, either name selects the table for both channels, so a reasoning parser named beside `cohere` does not read the thought: a `<think>` block the model writes stays in `content`. `cohere_cmd` alone as the reasoning name is an exception, described under [Which Table Reads a Model](#which-table-reads-a-model): like `kimi`, it lets the registry and the next source decide first, and its table reads only where nothing else does.

Two of the `command` table's readings differ from the legacy parsers'. The legacy `cohere_cmd` parser leaves the text behind the thought as written, the answer's markers included; the table drops those markers and the whitespace alone before them, so an answer the model writes as `<|START_RESPONSE|>The answer is 42.<|END_RESPONSE|>` comes back as `The answer is 42.`. When streaming, the legacy `cohere` parser reads a call only from a bare object between the action markers, and the JSON list the template itself renders comes back as `content`; the table reads the list's calls.

Ten legacy parser names — `json`, `qwen3`, `deepseek_v4`, `gemma4`, `kimi`, `kimi_k3`, `inkling`, `minimax_m2`, `minimax_m3` and `mistral` — are a table's own name and read with that table. `kimi` alone as the reasoning name carries the exception described under [Which Table Reads a Model](#which-table-reads-a-model): it gives way, and its table reads only where nothing else selects a reader. A legacy name no table answers to, such as `pythonic`, `step3` or `sarashina`, keeps the legacy parsers for its model.

`step3` keeps the legacy parsers even though the registry reads a `stepfun-ai/step3` checkpoint with the `steptml` table, which answers to no legacy name. The table types a call's values by what the request's tool declares, where the legacy `step3` parser types a value by its look: a value such as `75001` whose parameter declares a string stays a string under the table.

The `kimi` table is the `kimi_k2` table with a second pair of thought markers, the legacy `kimi` reasoning parser's: a thought the model opens with `◁think▷` ends only at `◁/think▷`, and everything between the two is the thought, a `</think>` or a call's markers included. A `<think>` … `</think>` thought and the Kimi K2 call block read as on `kimi_k2`. A call's id, though, is the gateway's, never the header's as the model wrote it: ids follow the [Tool call IDs](#parsing-behavior) rule, `functions.NAME:N` counted across the whole conversation for a model whose name contains `kimi`. The registry maps no checkpoint to this table: it reads only the models an operator names it for.

Two of the table's readings differ from the legacy `kimi` parser's: text before `◁think▷` stays in `content` when the output is read whole, where that parser's non-streaming reading put it in the thought; and a `<think>` … `</think>` block is read as a thought, where that parser left it in `content` with its markers.

The gateway checks the names at startup and at worker registration, against the configured `--parser`. Under `symphony`, a flag's value passes when it is one of that flag's own legacy parsers, a name a table answers to, or `hf` — so a table's own name and every name in the table above pass in either flag. A legacy parser's name in the other kind's flag selects the table that answers to it: `--reasoning-parser qwen_xml` passes and selects `qwen3_tagged`, just as `--tool-call-parser qwen_xml` does. A legacy name no table answers to counts only for its own flag: `--reasoning-parser pythonic` fails, like any other unknown name, with `unknown reasoning parser 'pythonic': neither a legacy reasoning parser nor a Symphony table` — the refusal names the flag's own kind, though `pythonic` is a legacy tool-call parser's. Under `legacy`, when a flag's value is rejected and Symphony reads with it — a name a table answers to, or `hf` — the error names what would read it, as noted under [Parser Selection](#parser-selection): `unknown reasoning parser 'qwen_xml': the Symphony table 'qwen3_tagged', which --parser symphony reads with`; for `hf`, the model's response template stands where the table's name does.

A name that selects a table but is none of its flag's legacy parsers — `qwen3` in `--tool-call-parser`, `qwen_xml` in `--reasoning-parser`, `muse` or `muse_spark` in either flag — binds the other name: it must be unset or be a name the same table answers to, whether the table's own name or any other. `qwen3_tagged` therefore pairs with `qwen_xml`, `qwen_coder` or `nemotron` as well as with itself, and `muse_spark` with `muse`. Pairing such a name with one a different table answers to, or one no table answers to, is refused with an error naming the selected table and the offending name: since no table answers to `pythonic`, `--tool-call-parser pythonic --reasoning-parser qwen_xml` fails with `reasoning parser 'qwen_xml' selects the Symphony table 'qwen3_tagged' and is no legacy reasoning parser's name, so the other parser must name the same table or nothing, not 'pythonic'`. `hf` binds the same way: the other name must be `hf` or unset.

### The `hf` Name: the Response Template's Table

The name `hf` (the same name vLLM uses, and the same for both flags) reads each model with the table that the `response_template` in its tokenizer's `tokenizer_config.json` compiles into — transformers' description of how the output splits into a thought, content and tool calls. The table is compiled once per model and tokenizer; registering a new tokenizer under the model compiles it again. A model whose template is missing or does not compile refuses every request that reads with `hf`: 400 with code `invalid_parser_configuration`.

### Per-Request Switch and Response Header

A request's `X-SMG-Parser` header, `legacy` or `symphony`, overrides the `--parser` flag for that one request, in either direction. Any other value is refused: 400 with code `invalid_parser_header`.

The response's `x-smg-parser` header names the parser that actually read it. It reports `legacy` when Symphony was chosen but no table took the request — the model's names select the legacy parsers, the registry does not know the checkpoint and neither the flags nor a `--model-alias` gives a table, or a forced call fell back to a JSON-schema constraint (below) — so a client comparing the two modes can tell which one read each answer. Chat Completions, Messages API and Responses API responses carry the header.

A `/v1/responses` answer names the parser that read the chat turns it relays, whether the response is streamed, returned as one JSON object, or streamed from a `background: true` request. One answer is sent before any turn is read and so carries no header: the `queued` response object that a non-streaming [background request](../../reference/api/responses.md#background-mode) returns at once.

A model whose card marks a table — the gpt-oss family — is read by that table under either choice, so its responses report `symphony` even under `--parser legacy` or a `legacy` header: no legacy parser reads the family's format (see [Which Table Reads a Model](#which-table-reads-a-model)).

### What the Table Reads

A request's options select a variant of the table rather than a different reader, matching what the legacy path would run:

- With no tools declared (an empty `tools` list counts as a declaration), the table reads without its calls, so call syntax stays in `content` as text. Chat Completions has two exceptions: MiniMax models, whose responses are scanned for calls even without tools (see [Provider Profiles](../../reference/api/openai.md#provider-profiles)), and models the `gpt_oss` table reads. For both, the table keeps its calls, and a call the model writes comes back as a call, not as text.
- With `separate_reasoning: false`, the table reads without its thought, so reasoning stays in `content`. On the Messages API, thinking blocks are always separate, so only the calls vary.

`tool_choice: none` over declared tools selects no variant: the table keeps its calls. Outside [SMG's DeepSeek V4 profile](../../reference/api/openai.md#provider-profiles), Chat Completions and Messages requests render their tools under `none` exactly as under `auto`: the prompt keeps the definitions, and the choice itself is passed to the template. A session that toggles the choice between turns therefore keeps its prompt prefix — and the model may write a call anyway.

For models under the DeepSeek V4 profile, SMG renders the prompt as DeepSeek's own API does: the prompt lists only the tools the choice lets the model call. Under `none` it lists no tool — the prompt is that of the same request without tools, and `/v1/messages/count_tokens` counts it that way — so a session that toggles the choice between turns changes its prompt prefix. A named function lists that tool alone, and an `allowed_tools` choice its subset; `auto` and `required` list every declared tool. Only the prompt follows the profile: the constraint and the parsers still read the request's own tools, so here too the model may write a call anyway.

The table reads such a call whole, and the gateway drops it: none of it reaches the client as a call or as content; the text around it stays `content` as under `auto`; and a `tool_calls` finish becomes `stop`. Each dropped call increments the per-table counter `smg_symphony_calls_forbidden_total`. On MiniMax models and models the `gpt_oss` table reads, the drop also covers a `tool_choice: none` chat request with no tools declared, since those responses are scanned for calls regardless.

Under the legacy parsers, no tool parser runs for a request with `tool_choice: none`, so on that path call markup stays in `content` as text.

On `/v1/responses`, the prompt does not keep the definitions: that API withholds the request's own function tools under `none` (MCP tools stay offered). Under the DeepSeek V4 profile the prompt lists no tool under `none` here either — not even the MCP tools.

### Constraints Under Symphony

When a table reads a request, its structural tag stands in for the constraint of a forced or required `tool_choice`, and for a JSON answer format — a chat JSON `response_format` or a Messages `output_config.format` — so the engine's constrained output is in exactly the syntax the table parses. The engine receives the tag alone, never the tag and a competing constraint:

- A registry table with no tag for the forced call leaves the decision to the [legacy constraint rules](#when-a-constraint-is-sent). When those send a JSON schema, the output has no table markers, so the legacy parsers read that response and `x-smg-parser` reports `legacy`.
- A registry table with no tag for the JSON answer, or a request that continues the assistant's message, leaves the answer's schema — `response_format`'s or the Messages format's — to the engine's JSON schema, as the legacy path does; the table still reads that response.
- `hf` refuses what its table cannot both constrain and read, with 400 `invalid_parser_configuration`: a forced call or a JSON answer format its table has no tag for, a `regex` or `ebnf` constraint, and `continue_final_message` combined with a tag, since a tag writes a turn from its start.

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

When a request forces a tool call or asks for structured output, SMG attaches a **constraint** to the gRPC request. The engine compiles it with its guided-decoding backend (XGrammar) and enforces it token by token, so the output matches the declared schemas before SMG's parsers ever see it.

### Where It Runs in the Pipeline

In the regular gRPC pipeline, the tool constraint is generated **after the prompt is rendered and tokenized** (`model_gateway/src/routers/grpc/regular/stages/chat/preparation.rs`):

1. Narrow the tools the template renders: an `allowed_tools` choice renders its subset; every other `tool_choice` — `auto`, `none`, `required`, a named function — renders every declared tool. Under the DeepSeek V4 profile the prompt instead lists only the tools the choice lets the model call: no tool under `none`, the named tool alone under a named function (see [What the Table Reads](#what-the-table-reads))
2. Render the prompt (chat template or native renderer)
3. Tokenize
4. Process multimodal inputs (see [Multimodal Pipeline](multimodal.md))
5. **Build the tool constraint** (`generate_tool_constraint`)
6. Build the stop decoder, then worker selection and dispatch

### When a Constraint Is Sent

| Request | Constraint |
|---------|------------|
| No tools, or `tool_choice` is `auto` | None. The parser extracts calls from free-form output |
| `tool_choice` is `none` over declared tools | None. No call comes back: a table drops any call the model writes; the legacy parsers leave call markup in `content` as text (see [What the Table Reads](#what-the-table-reads)) |
| `tool_choice` is `required`, names a function, or is `allowed_tools` with `mode: "required"` | A **structural tag** when `--tool-call-parser` or an override sets a parser that has one; otherwise a **JSON schema** |

| Type | Parsers | What it constrains |
|------|---------|--------------------|
| `structural_tag` | `mistral`, `deepseek_v41`, `glm47_moe`, `kimik2`, `kimi_k3`, `inkling`, `minimax_m3` | The model's own format: trigger tokens, call framing, and argument JSON. The model-specific parser reads the result |
| `json_schema` | Fallback for every other case, auto-detected parsers included | Plain JSON. A named function constrains its `parameters`. `required` constrains an array of `{"name", "parameters"}` objects, with `$defs` merged across tools; conflicting definitions return 400 `invalid_tool_configuration` |

When a [Symphony table](#symphony-parsing) reads the request, its own structural tag takes the place of this choice (see [Constraints Under Symphony](#constraints-under-symphony)), and a worker whose `constrained_decoding` policy is `always` gets a tag for `auto` tool choice too (see [Grammar on `auto` Tool Choice](#grammar-on-auto-tool-choice)).

Some parsers add rules on top of their structural tag:

- **`glm47_moe`, `minimax_m3`**: when thinking is on, these families' templates end the prompt inside the thinking block, so a grammar applied from the model's first token would force the call into the thought, where the reasoning parser would absorb it. SMG instead wraps the tag so the model reasons first, in the shape the selected worker's engine needs. The worker's `constrained_decoding_start` label, which the gRPC servicers advertise from the engine's configuration, says where that engine starts a grammar on a thinking prompt (vLLM reports either value, from its structured-outputs config):

    - `after_reasoning` (SGLang running a reasoning parser): the engine defers the grammar behind its own reasoning parser, so the tag holds the bare calls, forced right at the thought's end.
    - `first_token` (TokenSpeed always; SGLang without a reasoning parser): the engine applies the grammar from the first generated token, so the tag opens with a thought block — free text without the think and call markers, closed by the family's thought-end marker (`</think>`, `</mm:think>`) — and the calls follow. The block needs no opener of its own: the prompt already ends inside the thought.
    - No label: free text that writes none of the call markers and isn't required to end with any marker, then the calls — a shape that fits either kind of engine.

    Where thinking is on but the template instead leaves the thought's opener to the model, as the hybrid-thinking Qwen3 and GLM-4.5 templates do, a [Symphony table](#constraints-under-symphony)'s first-token tag begins its thought block with that opener (`<think>`) — whether it constrains a forced call, a JSON answer or the [calls `auto` allows](#grammar-on-auto-tool-choice). On those templates the turn starts outside the thought, and only the written opener puts the block's text inside it, so the thought comes back as reasoning rather than as content.

    Under PD disaggregation the decode worker's label counts, and a retry re-shapes the tag for the worker it picks.
- **`kimi_k3`**: each argument grammar carries the tool schema's `$defs` / `definitions` block, so parameters that use `$ref` compile instead of failing the request.

### Combining with Structured Output

A request carries at most one constraint. A JSON `response_format` becomes a JSON schema (`json_object` is `{"type": "object"}`), a `structural_tag` response format is a constraint kind of its own (below), and `text` adds nothing. The `regex` and `ebnf` request extensions each add a constraint of their own. A `regex` or an `ebnf` set beside a response format that constrains the output — a JSON kind or a structural tag — is rejected with 400 `regex_conflicts_with_json` or `ebnf_conflicts_with_json`, and `regex` set beside `ebnf` with `multiple_constraints`. If a forced tool call applies as well, the gateway keeps the output-format constraint and drops the tool one for SGLang, TensorRT-LLM and TokenSpeed workers, and keeps only the tool constraint for vLLM workers.

A `structural_tag` [response format](../../reference/api/openai.md#structured-output) is a grammar of the request's own, written in whichever spelling the engine's grammar compiler takes — a `format` object, or the older `structures` array with `triggers`. Apart from the xgrammar keyword check below, nothing inside the tag is judged: on SGLang, vLLM, TensorRT-LLM and TokenSpeed workers it travels in the wire's own structural-tag field, carrying the client's object as it was sent — `type`, then every other key in the order it was written, unknown keys included.

No [Symphony table](#constraints-under-symphony) shapes a tag or grammar over the client's tag. When a forced tool call applies as well, a Symphony table that constrains the call sends its tag in place of the client's; under the legacy parsers the per-engine precedence above decides.

Before the client's tag reaches an engine whose grammar backend resolves to xgrammar — the backend is named `xgrammar`, or nothing is configured and the engine's default applies — the [Rust servicers](../../getting-started/grpc-workers.md), which read that configuration off the engine they launched, check the JSON schemas inside the tag, on every engine wire alike: each element of type `json_schema` or `qwen_xml_parameter` (its schema sits under `json_schema`), and each structure's `schema` in the older spelling. A schema that uses a keyword xgrammar drops (`multipleOf`, `uniqueItems`, ...) is refused before the engine, since xgrammar would otherwise compile the schema with the keyword dropped and enforce less than the schema asks; the refusal names the keyword, its place in the tag, and the tags around it by their `begin`.

The [ZMQ direct backend](../../getting-started/zmq-workers.md) did not launch the engine and cannot read its grammar backend. It runs this check only on its vLLM wire, where it assumes the engine's default backend, xgrammar. On its SGLang and TokenSpeed wires nothing in the tag is judged ahead of the engine, even when that engine runs xgrammar: a schema that uses a dropped keyword reaches the engine and compiles with the keyword dropped, enforcing less than the schema asks.

A Messages request's [`output_config.format`](../../reference/api/messages.md#structured-output) (or `output_format`, its earlier top-level name) becomes a JSON schema the way a JSON `response_format` does — except when its `tool_choice` forces a tool call: the turn then ends in a call, not a text answer, and the format is not sent. A Messages request names no structural tag of its own.

### Enforcement

The constraint travels in the request's `SamplingParams.constraint` oneof (`crates/grpc_client/proto/`). The oneof has `json_schema`, `regex`, `ebnf_grammar` (`grammar` on vLLM) and `structural_tag` fields, and vLLM also accepts `json_object` and `choice`. TensorRT-LLM receives the same constraint as `GuidedDecodingParams`. The engine needs a grammar backend to enforce it:

- **TokenSpeed**: start it with `--grammar-backend xgrammar`. Its default is none.
- **TensorRT-LLM**: set `guided_decoding_backend: xgrammar` in its `--extra_llm_api_options` file.
- **MLX**: doesn't support constraints. It rejects with 400 a chat request with a forced tool call or a `response_format`, and a Messages request with a forced tool call or an output format (`output_config.format` or `output_format`); it ignores the chat `regex` and `ebnf` extensions.

See [gRPC Workers](../../getting-started/grpc-workers.md) for the launch commands.

### Older XGrammar Releases

The structural tags [Symphony's tables](#constraints-under-symphony) build can carry the `optional`, `plus`, `star` and `token` nodes, which xgrammar compiles from release 0.1.33 on. On an older xgrammar, a tag that carries one is refused at compile time (`Format type not recognized`), and the request fails.

Each [Rust servicer](../../getting-started/grpc-workers.md) reads the version of the xgrammar installed beside its engine once, at launch. When that version predates 0.1.33 and the engine's grammar backend runs xgrammar — the backend is named `xgrammar`, is vLLM's `auto`, or is one the servicer cannot resolve (the engines default to xgrammar where one runs) — the servicer advertises the `structural_tag_vocabulary: older` worker label.

For a worker that carries the label, the gateway spells Symphony's tags without `optional`, `plus` and `star`: the same language, written with the nodes every xgrammar release compiles, so the tag compiles instead of failing the request. One exception: a marker the table writes as a single `token` of the model's vocabulary stays as built, so a tag that carries one still fails on the older compiler.

Without the label — a current xgrammar, another grammar backend, or a servicer that doesn't report it — every tag is sent as the table built it. Only Symphony's tags are respelled; the [legacy parsers' structural tags](#when-a-constraint-is-sent) are always sent as built.

The selected worker's label decides each request (under PD disaggregation, the decode worker's). A forced call's tag is built before a worker is selected, so it takes the older spelling — which every compiler accepts — when any of the model's token-generating workers advertises the label.

The Python servicers and the [ZMQ direct backend](../../getting-started/zmq-workers.md) do not report the label; when such a worker's engine runs an older xgrammar, set `structural_tag_vocabulary: older` among the labels of its [worker spec](../../reference/api/admin.md#worker-spec) yourself.

---

## Configuration

### Parser CLI Options

| Option | Default | Description |
|--------|---------|-------------|
| `--parser` | `symphony` | Which parser reads a Chat Completions, Messages or Responses API response: `symphony` ([Symphony tables](#symphony-parsing)) or `legacy` (the per-model parsers on this page). A request's `X-SMG-Parser` header overrides it for that request. A model whose card marks a table (the gpt-oss family) reads with its table under either choice |
| `--reasoning-parser` | Auto | Reasoning parser for every model without a per-model override. Under the default `--parser symphony`, may name a Symphony table or `hf`, and reads only the models [Symphony's registry](#which-table-reads-a-model) does not know |
| `--tool-call-parser` | Auto | Tool-call parser for every model without a per-model override. Also opts the parser into structural-tag constraints. Under the default `--parser symphony`, may name a Symphony table or `hf`, and reads only the models [Symphony's registry](#which-table-reads-a-model) does not know |
| `--chat-template` | None | Jinja chat template file. A model card's `chat_template` path wins over it; without either, SMG searches the model directory ([lookup order](#chat-templates-and-native-renderers)). The DeepSeek, Kimi-K3, K3.1 and Inkling2 native renderers ignore it; a GLM-5.3-family checkpoint reads it, and renders through minijinja unless the file holds the checkpoint's official template; a Mistral v15 tekken checkpoint renders through it instead of the native renderer |
| `--mcp-config-path` | None | Path to MCP server configuration file |

### MCP Integration

When MCP is configured, the gateway executes MCP tool calls on `/v1/responses`:

```bash
smg launch \
  --worker-urls grpc://worker:50051 \
  --model-path meta-llama/Llama-3.2-3B-Instruct \
  --tool-call-parser llama \
  --mcp-config-path /path/to/mcp.json
```

See the [MCP Guide](../extensibility/mcp.md) for detailed configuration.

---

## Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

### :material-brain: Thinking Model

DeepSeek-R1 with reasoning extraction.

```bash
smg launch \
  --model-path deepseek-ai/DeepSeek-R1 \
  --reasoning-parser deepseek_r1 \
  --worker-urls grpc://worker1:50051
```

</div>

<div class="card" markdown>

### :material-function: Tool Calling Model

Llama 3.2 with MCP tool execution.

```bash
smg launch \
  --model-path meta-llama/Llama-3.2-3B-Instruct \
  --tool-call-parser llama \
  --mcp-config-path /config/mcp.json \
  --worker-urls grpc://worker:50051
```

</div>

<div class="card" markdown>

### :material-all-inclusive: Full Pipeline

Qwen3 with reasoning, tool calls, MCP, and tokenizer caching.

```bash
smg launch \
  --model-path Qwen/Qwen3-32B \
  --reasoning-parser qwen3 \
  --tool-call-parser qwen \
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

This pipeline records the metrics below. The `smg_router_*` series carry `router_type="grpc"`; the MCP metrics have no `router_type` label:

| Metric | Description |
|--------|-------------|
| `smg_router_requests_total` | Requests routed, by `model`, `endpoint` and `streaming` |
| `smg_router_ttft_seconds` | Time to first token (streaming requests) |
| `smg_router_tpot_seconds` | Time per output token (streaming requests) |
| `smg_router_tokens_total` | Input and output tokens, by `token_type` |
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
| Reasoning stays in `content` | No reasoning parser matched the model name, or the request set `separate_reasoning: false` | Set `--reasoning-parser` or a per-model override; compare the name with the patterns above |
| Tool calls come back as text in `content` | No tool parser matched, or the parser doesn't fit the model's format | Set `--tool-call-parser` or a `tool_parser` override for that model |
| Gateway exits at startup with `unknown tool-call parser` or `unknown reasoning parser`, or the pip `smg launch` reports `invalid choice` | The name isn't one the configured `--parser` can read with; an error ending `which --parser symphony reads with` means Symphony reads with the name, but the gateway was started with `--parser legacy` | Use a name from the reference tables above (names use underscores), or drop `--parser legacy` so the default Symphony reads a table's name |
| The `x-smg-parser` response header says `legacy` under `--parser symphony` | No table took the request: the model's names keep the legacy parsers, the registry doesn't know the checkpoint's exact repository name and neither the flags nor a `--model-alias` gives a table, or a forced call fell back to a JSON-schema constraint | Name a table or `hf` in the model's `tool_parser` override, or in `--tool-call-parser` for a checkpoint the registry doesn't know; for a served name auto-detection finds nothing by, a `--model-alias` that is a listed checkpoint's name also works; see [Symphony Parsing](#symphony-parsing) |
| Worker registration fails with `declares a parser override ... the gateway cannot read with` | A label or model card names a parser the configured `--parser` can't read with — under `--parser legacy`, Symphony table names and `hf` among them | Fix the override name, or drop `--parser legacy` so the default Symphony reads a table's name |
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

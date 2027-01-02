---
title: Tokenizer Caching
---

# Tokenizer Caching

SMG implements a two-level tokenizer cache that reduces tokenization overhead for repeated content. It applies where the gateway tokenizes prompts itself: requests to gRPC and ZMQ workers, and `/v1/tokenize`. HTTP workers tokenize on the engine, so the cache doesn't affect their requests.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-lightning-bolt: L0 Cache (Exact Match)

Hash-based O(1) lookup for complete tokenization results. Hits only when an entire input repeats exactly, such as identical prompts in a batch or a resent request.

</div>

<div class="card" markdown>

### :material-layers: L1 Cache (Prefix Match)

Boundary-aligned prefix matching that tokenizes only the suffix on hit. Ideal for multi-turn conversations with growing context.

</div>

<div class="card" markdown>

### :material-memory: Bounded Memory

L0 is capped by an entry count and a byte budget (defaults: 10,000 entries, 256 MiB); L1 by an approximate byte budget. An L0 entry holds the whole input and its token IDs, so its size grows with prompt length.

</div>

<div class="card" markdown>

### :material-chart-line: Observable

Prometheus counters for lookups (hits and misses), evictions, and reused input bytes, per layer. There are no memory or cache-size metrics.

</div>

</div>

---

## Why Cache Tokenization?

The gateway tokenizes—converts text to token IDs—every request it sends to a gRPC or ZMQ worker. Each tokenization is fast, but the cost grows with prompt length and adds up at scale.

<div class="grid" markdown>

<div class="card" markdown>

### :material-robot: System Prompts

Same instructions sent with every request. L1 reuses the tokens up to the last special token the prompts share; L0 helps only when the whole prompt repeats.

</div>

<div class="card" markdown>

### :material-forum: Multi-Turn Conversations

Growing context with shared prefix. L1 cache tokenizes only new messages.

</div>

<div class="card" markdown>

### :material-file-document-multiple: RAG Applications

Queries that share leading context (instructions or documents placed first) reuse it through L1, up to the last special token before the prompts differ.

</div>

<div class="card" markdown>

### :material-tray-full: Batch Processing

Identical prompts repeated across a batch hit L0. Prompts that share a template but vary inside it can hit L1 only up to the last special token before the first difference.

</div>

</div>

Caching has costs of its own: every L1 lookup — hit or miss — scans the whole input on the thread handling the request, and hits as well as misses can store new entries. See [L1 Cache Sizing](#l1-cache-sizing) for when the prefix cache pays off and when it adds overhead.

---

## Cache Architecture

<div class="grid" markdown>

<div class="card" markdown>

### :material-lightning-bolt: L0 Cache (Exact Match)

**Gateway-side cache** storing complete tokenization results for exact string matches.

- Hash-based O(1) lookup, keyed on the whole input text
- Entry size grows with input length
- Bounded by an entry cap and a byte budget covering texts, token IDs, and per-entry overhead
- An input whose entry alone would take more than a quarter of the byte budget is not cached at all
- Approximate LRU eviction when either bound is reached (samples 8 entries and evicts the least recently used)

**Best for**: Identical requests, repeated batch inputs

</div>

<div class="card" markdown>

### :material-layers: L1 Cache (Prefix Match)

**Gateway-side cache** storing tokens at special token boundaries for prefix reuse.

- Tokenize only the suffix on hit
- Cross-request deduplication
- Memory-bounded (configurable)
- Automatic boundary detection

**Best for**: Multi-turn conversations, growing contexts, incremental content

</div>

</div>

Each tokenizer SMG loads (from `--model-path` or `--tokenizer-path`, or for a gRPC or ZMQ worker's model) gets its own L0 and L1 caches with the configured limits. Tokenizers added through `POST /v1/tokenizers` are not cached. Decoding is never cached.

---

## Special Token Boundaries (L1)

L1 splits inputs right after every special token the tokenizer declares: its BOS, EOS, UNK, SEP, PAD, CLS, and MASK tokens, and every added token marked special. An input without special tokens always misses L1. For example:

| Model Family | Boundary Tokens | Example |
|--------------|-----------------|---------|
| **ChatML** (Qwen, Yi) | `<\|im_start\|>`, `<\|im_end\|>` | Each message boundary |
| **Llama 3** | `<\|begin_of_text\|>`, `<\|eot_id\|>`, `<\|start_header_id\|>` | Text start, turn end |
| **GPT** | `<\|endoftext\|>` | Document end |

---

## Multi-Turn Conversation Example

Consider how caching helps a typical chat application:

<div class="grid" markdown>

<div class="card" markdown>

#### Turn 1 (Cold)

```
System: You are a helpful assistant.
User: What is Python?
```

**L0**: Miss → Full tokenization
**L1**: Miss → Store geometrically spaced checkpoints plus the deepest boundary

</div>

<div class="card" markdown>

#### Turn 2 (Warm)

```
System: You are a helpful assistant.
User: What is Python?
Assistant: Python is a programming language...
User: How do I install it?
```

**L0**: Miss (text changed)
**L1**: **Hit!** → Only tokenize the text after the longest cached boundary; store this turn's deepest boundary and, speculatively, the boundary right after the match

</div>

</div>

**Result**: Turn 2 tokenizes only the new messages, not the shared history. The hit also stores a new entry covering Turn 2's prompt up to its own deepest boundary, so Turn 3 matches right after Turn 2's last special token — even when Turn 2's match came from a prefix shared with other conversations, such as a common system prompt.

When more boundaries lie between the match and the deepest one, the hit also stores the boundary right after the match. This is how a shared prefix that spans several special tokens — for example, a long system prompt behind the template's leading token — is learned one boundary per request. The extra entry is speculative: eviction removes it ahead of matched entries unless another request matches it first.

---

## Configuration

### Model & Tokenizer Paths

#### `--model-path`

HuggingFace model ID or local path to load the tokenizer from.

| Option | `--model-path` |
|--------|----------------|
| Default | None |

**Usage**:

```bash
# HuggingFace model ID (downloads automatically)
smg --model-path meta-llama/Llama-3.1-8B-Instruct ...

# Local path to model directory
smg --model-path /models/llama-3.1-8b-instruct ...

# Local path to tokenizer.json file
smg --model-path /models/llama-3.1-8b-instruct/tokenizer.json ...
```

Only a name of one or two `/`-separated segments, such as
`meta-llama/Llama-3.1-8B-Instruct`, can be a HuggingFace model ID. A source
that can only be a path — an absolute path, one starting with `.` or `~`, or
one with more than two segments — is never looked up on the Hub. A name
that exists on the gateway host always loads locally, even when it could be
a HuggingFace model ID.

When the source is a path that is missing on the gateway host, what happens
depends on whether a gRPC worker can register. Where none can, SMG refuses
the configuration at startup, before binding any port, with an error naming
the field (`model_path` or `tokenizer_path`) and the path. Where one can —
gRPC connection mode, IGW mode (`--enable-igw`), a service discovery
provider, or a `grpc://` worker URL at startup — SMG starts and loads the
tokenizer from the first registering worker's own tokenizer files, so a model
path that exists only on the worker hosts is a supported layout.

With `--disable-tokenizer-autoload`, the paths are never read and are not
checked.

When pointing to a local directory, SMG loads the first tokenizer file it
finds, in this order:

1. `tekken.json` — a Mistral tekken vocabulary. It wins over a
   `tokenizer.json` the checkpoint ships beside it.
2. `tokenizer.json` — a HuggingFace tokenizer.
3. A `vocab.json` plus `merges.txt` pair, when `tokenizer_config.json` names a
   Qwen2 tokenizer class.
4. A tiktoken file (`tiktoken.model` or `*.tiktoken`).
5. A `vocab.json` plus `merges.txt` pair without that class.

A directory with none of these is refused with an error naming the accepted
files.

A snapshot downloaded from the HuggingFace Hub loads `tekken.json` first,
then `tokenizer.json`, then a tiktoken file, then a `vocab.json` plus
`merges.txt` pair.

A Hub snapshot fetches the tokenizer files the repository lists, plus the
`config.json` and `generation_config.json` at its root when the repository
ships them. The snapshot is bounded two ways: at most 50 tokenizer files, and
at most 500 MiB across the tokenizer files and the two config files together.
A repository that exceeds either bound is refused before any file is fetched,
with an error saying the model "lists more tokenizer files than one snapshot
fetches" or "announces more bytes than one snapshot fetches".

The byte bound counts the size the Hub announces for each file; a file
already in the local HuggingFace cache counts its size on disk instead,
and a config file the repository does not ship counts nothing. Any other
failure to read a file's size refuses the snapshot, with an error naming
the file.

When the repository's root lists a `tokenizer.json` or
`tokenizer_config.json`, tokenizer files below a subfolder that lists its
own copy of either — a training checkpoint folder, say — are skipped: no
load would read them, so they are neither counted against the bounds nor
fetched.

The tokenizer bundle a registering gRPC worker serves is a zip archive held
to the same two limits: at most 50 entries (directories included), and at
most 500 MiB together, measured uncompressed.

The bundle's 500 MiB bound counts the bytes that actually decompress, not
only the sizes the archive's headers declare. A bundle whose headers
declare more than the bound is refused before any entry is decompressed;
one whose headers understate its size is refused partway through reading,
as soon as the decompressed bytes pass the bound, rather than expanding
past it.

The transferred archive itself may be at most 200 MiB; a stream that grows
past that is refused mid-transfer.

A bundle containing a symlink entry is refused, as is one with an entry
whose path does not stay inside the extraction directory — an absolute
path, a `..` component, or any other name that cannot be a safe relative
path. A refused bundle fails the tokenizer load from that worker, with an
error naming the offending entry or the exceeded bound.

A path to a single `.json` file loads as a tekken vocabulary when its file
name contains `tekken`, and as a HuggingFace tokenizer otherwise.

Whenever a file loads as a HuggingFace tokenizer, SMG also reads the
`added_tokens_decoder` block of the `tokenizer_config.json` beside it, as
`transformers` and the serving engines do, and adds the special tokens the
configuration declares that the file lacks, each on its declared ID. A control
token only the configuration names — a checkpoint's audio or speech markers,
say — therefore encodes as one token, and its ID decodes back to its text. A
token both files declare is held once; when they disagree on its ID, the
file's ID wins, with a warning. A special token whose text the model's base
vocabulary holds as a plain piece, declared on that piece's own ID, becomes
an added token on that ID.

A special token the loader cannot place on its declared ID (an ID the
vocabulary holds for another piece, say), an entry that does not parse, and
an entry without text are each left out with a warning naming the entry, and
the checkpoint loads without them. A token declared `special: false` that the
file lacks is never added — its text keeps encoding as plain pieces — and
because IDs are assigned in order, new special tokens declared past it are
left out as well, each with a warning naming the `special: false` token.

On a `vocab.json` plus `merges.txt` load there is no `tokenizer.json`, so
`added_tokens_decoder` is the only source of added tokens and the loader is
strict: an entry that does not parse, or a token that cannot land on its
declared ID, fails the load. An entry without text is skipped with a
warning on this path too.

#### `--tokenizer-path`

Explicit path to a tokenizer file. Overrides `--model-path` for tokenizer loading.

| Option | `--tokenizer-path` |
|--------|-------------------|
| Default | None |

**When to use**:

- When the tokenizer is stored separately from the model
- When using a custom tokenizer with a standard model
- When the model directory structure is non-standard

```bash
# Load the tokenizer from its own file (--tokenizer-path wins over --model-path)
smg \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --tokenizer-path /custom/tokenizers/llama3-tokenizer.json \
  ...
```

---

### Chat Templates

Chat templates convert structured messages (system, user, assistant roles) into the prompt format expected by specific models. SMG uses Jinja2 templates, the same format used by HuggingFace Transformers.

#### `--chat-template`

Path to a Jinja2 chat template file.

| Option | `--chat-template` |
|--------|-------------------|
| Default | Auto-discovered from model |

**Template discovery priority**:

1. An explicit template: a model card's `chat_template` path first, then `--chat-template`
2. `chat_template.jinja` in model directory
3. `chat_template` field in `tokenizer_config.json` — a string, or a list of named templates (the `default` entry renders plain requests, the `tool_use` entry renders requests that declare tools)
4. Legacy `chat_template.json` in model directory (used only when `tokenizer_config.json` carries no template)
5. Any other `.jinja` file in model directory

A checkpoint may ship a processor `chat_template.json` beside the tokenizer's template; requests without tools can render through it. See [Chat Templates and Native Renderers](../architecture/grpc-pipeline.md#chat-templates-and-native-renderers).

#### Template Variables

Chat templates use Jinja2 syntax with access to:

| Variable | Description |
|----------|-------------|
| `messages` | Array of message objects with `role` and `content` |
| `add_generation_prompt` | Boolean to add assistant prompt prefix |
| `tools` | Array of tool definitions, each as the request carried it; `none` when the request carries none (details and exceptions below) |
| `documents` | Array of document context; `none` when the request carries none (see below) |
| `bos_token`, `eos_token`, `unk_token`, `pad_token` | The tokenizer's special tokens, when it defines them |
| `strftime_now` | Function writing the current date and time with a strftime format (see below) |
| `dict` | Function building a map from a mapping or from key/value pairs, as Python's `dict` does (see below) |
| `tojson` | Filter writing a value as JSON in Python's `json.dumps` spelling, with the Transformers keywords (see below) |
| `random` | Filter drawing one random element of a sequence, afresh on every render (see below) |

Keys in a request's `chat_template_kwargs` are passed to the template as extra variables.

`tools` and `documents` are always defined: a request that carries none renders with the variable set to `none`, as HuggingFace Transformers passes it, never left undefined. Without tools, `tools is none` is true, `tools` alone is falsy, and `tools is iterable` is false — the `iterable` test matches Python's, where `none` is not iterable — so a template takes its no-tools branch whether it tests `tools is none`, `tools is defined and tools`, or `tools is iterable and tools | length > 0`. `tools is defined` by itself does not detect missing tools: `none` is defined, so the test is true either way.

A request that declares an empty `tools` array renders with an empty list, not `none`: the list is defined, iterable and empty (`tools | length > 0` is false), so templates can tell a request with no tools from one with an empty tool set.

Each tool definition reaches the template as the request carried it: the fields of a `function` object beyond `name`, `description`, `parameters` and `strict` — vendor extensions such as a `response` schema describing the tool's result — are kept after those named fields, in the order the request wrote them. A template that writes the tool object whole, such as `{{ tools | tojson }}`, writes those fields into the prompt. Only the `function` object keeps such fields: a key the request writes at the tool's top level, beside `type` and `function`, is dropped and never reaches the template.

The Kimi family's tiktoken checkpoints that render through a chat template are the one exception to that order: their own tokenizer class (`tokenization_kimi.py`) sorts the keys of every map in the tools before the template reads them, and SMG renders them the same way — sorted at every depth, named fields and extra fields alike, whatever order the request wrote them in. Only the tool definitions are sorted; a tool call's arguments render as the request sent them.

A `function` whose `parameters` the request leaves out or sets to `null` reaches the template with `parameters: null` in the schema's place — the value the engine's own template reads for such a function. A schema given as `{}` stays `{}`.

A `function` whose `description` the request leaves out or sets to `null` reaches the template without the field — with one exception. The chat template of gpt-oss (Harmony) models joins every declared tool's description into one text and renders no tool that lacks one, so on those models a tool declared without a `description` reaches the template with the empty string as its `description`, in the field's usual place after `name`, and stays in the prompt. Tools that carry a description are untouched, and the fill applies to the Chat Completions and Messages API renders alike.

`strftime_now` matches the function HuggingFace Transformers provides to chat templates: `{{ strftime_now('%Y-%m-%d') }}` writes today's date in the server's local time, like Python's `datetime.now().strftime(format)`. Every call in one render writes the same instant. An invalid strftime format fails the render with an error naming `strftime_now`.

To make a prompt that writes the date reproducible, set `SOURCE_DATE_EPOCH` in SMG's environment to the desired instant as seconds since the Unix epoch (the reproducible-builds convention). SMG reads it once, at the first render, and every render then writes that instant instead of the clock. A value that is not a whole number of seconds is ignored, and the clock is used.

`dict` matches Python's built-in: `dict()` builds an empty map, `dict(mapping)` copies a mapping, and `dict(pairs)` builds a map from an iterable of key/value pairs — the form templates use to merge maps, as in `dict((a | items | list) + (b | items | list))`. Keyword arguments are written over the result, and a repeated key keeps its first position with its last value. An argument that is not a mapping or iterable, or an element that is not a two-item key/value pair, fails the render as it would in Python.

`tojson` matches the filter HuggingFace Transformers registers for chat templates, replacing minijinja's built-in: `{{ tools | tojson }}` writes a value — typically a request's tool declarations — as Python's `json.dumps` would, compact by default. It takes the Transformers keywords, all optional: `ensure_ascii` (default `false`; `true` escapes non-ASCII characters as `\uXXXX`), `indent`, `separators` (an item/key separator pair of strings; defaults to Python's `(', ', ': ')` for compact output and `(',', ': ')` once any indent is given) and `sort_keys` (default `false`; `true` sorts map keys). An unknown keyword argument fails the render.

`indent` reads as Python's `json.dumps` reads it: an integer indents that many spaces per nesting level; a bool counts as the integer it is in Python (`true` is one space); a string is the literal indent, such as `"\t"`; `none` is no indent at all, the same as leaving the keyword out. An empty indent — zero, a negative integer, or `""` — still breaks the lines while indenting nothing. An indent of any other kind, such as a float, fails the render.

`random` matches Jinja2's built-in filter: `{{ value | random }}` draws one element at random — one item of a list, one character of a string (a whole character, even outside ASCII), or one number of a `range()`. Every draw is fresh on every render, as Jinja2's is, so the rendered prompt of a template that uses it — to write a nonce after each role, for example — is not reproducible from one request to the next.

A non-string value a template writes into the prompt renders as Python's `str` spells it, so the bytes match what the same template produces under HuggingFace Transformers. `{{ }}` writes a float in Python's spelling (`1e-05`, `nan`), and a list or a dict as `[...]` or `{...}` with Python's quoting and escapes inside — a message whose content is a list of parts prints as `[{'type': 'text', 'text': 'Hi'}]`. The `string`, `trim`, `replace`, `upper`, `lower`, `capitalize` and `title` filters start from that same `str` before doing their work, as does `join` for each item it joins. Strings, integers and `True` / `False` / `None` spell alike either way, so they are unaffected.

Two constructs keep the template engine's own double-quoted spelling of a list or a dict instead (`[{"type": "text", "text": "Hi"}]` for that same message): concatenation with the `~` operator, and the values the `format` filter writes into its format string.

#### Template Examples

<div class="grid" markdown>

<div class="card" markdown>

**ChatML** (Qwen, Yi)

```jinja
{%- for message in messages %}
<|im_start|>{{ message.role }}
{{ message.content }}<|im_end|>
{% endfor %}
{%- if add_generation_prompt %}
<|im_start|>assistant
{% endif %}
```

</div>

<div class="card" markdown>

**Llama 3**

```jinja
<|begin_of_text|>{% for message in messages %}
<|start_header_id|>{{ message.role }}<|end_header_id|>

{{ message.content }}<|eot_id|>
{% endfor %}
{% if add_generation_prompt %}<|start_header_id|>assistant<|end_header_id|>

{% endif %}
```

</div>

</div>

---

### L0 Cache Configuration

The L0 cache stores complete tokenization results for exact string matches.

<div class="grid" markdown>

<div class="card" markdown>

#### `--tokenizer-cache-enable-l0`

Enable the L0 exact match cache.

| Option | `--tokenizer-cache-enable-l0` |
|--------|-------------------------------|
| Default | `false` |

</div>

<div class="card" markdown>

#### `--tokenizer-cache-l0-max-entries`

Maximum number of entries in the L0 cache. Must be greater than 0 when L0 is enabled.

| Option | `--tokenizer-cache-l0-max-entries` |
|--------|-----------------------------------|
| Default | `10000` |

</div>

<div class="card" markdown>

#### `--tokenizer-cache-l0-max-memory`

Byte budget of the L0 cache, covering its texts, token IDs, and a fixed per-entry overhead. Must be greater than 0 when L0 is enabled. An input whose entry alone would take more than a quarter of this budget is not cached at all.

| Option | `--tokenizer-cache-l0-max-memory` |
|--------|-----------------------------------|
| Default | `268435456` (256 MiB) |

</div>

</div>

### L1 Cache Configuration

The L1 cache stores tokenization results at special token boundaries.

<div class="grid" markdown>

<div class="card" markdown>

#### `--tokenizer-cache-enable-l1`

Enable the L1 prefix matching cache.

| Option | `--tokenizer-cache-enable-l1` |
|--------|-------------------------------|
| Default | `false` |

</div>

<div class="card" markdown>

#### `--tokenizer-cache-l1-max-memory`

Maximum memory for the L1 cache in bytes.

| Option | `--tokenizer-cache-l1-max-memory` |
|--------|----------------------------------|
| Default | `52428800` (50 MB) |

</div>

</div>

---

## Memory Planning

### L0 Cache Sizing

L0 is capped two ways: by entry count (`--tokenizer-cache-l0-max-entries`, default 10,000) and by a byte budget (`--tokenizer-cache-l0-max-memory`, default 256 MiB). Each entry is charged its input text's bytes plus 4 bytes per token plus a small fixed overhead, so long prompts consume the budget far faster than short ones. When a new entry would pass either bound, SMG evicts approximately least recently used entries (sampling 8 at a time) to make room. An input whose entry alone would take more than a quarter of the byte budget is not cached at all.

Size `--tokenizer-cache-l0-max-entries` from the number of distinct whole prompts that actually repeat in your traffic, and the byte budget from the memory you can spare for them. The budget counts the cache's contents, not process memory, so still watch process memory when you raise either limit.

### L1 Cache Sizing

L1 cache is bounded by total memory:

| Memory | Recommended For |
|--------|-----------------|
| 25 MB | Memory-constrained environments |
| 50 MB | Standard deployments (default) |
| 100 MB | Multi-turn conversation heavy |
| 200 MB | Long context applications |

On a miss, L1 stores entries for a selection of the input's special-token boundaries, not all of them: geometrically spaced checkpoints — each stored prefix at least doubling the token length of the one before — plus the input's deepest boundary. Each entry holds the token IDs of the whole prefix up to its boundary. On a hit, L1 stores the prefix up to the input's own deepest boundary when that boundary lies past the match, so steady hit traffic also grows the cache. When further boundaries lie between the match and the deepest, the hit also stores the prefix up to the boundary right after the match, as a speculative entry that eviction removes ahead of matched entries unless another request matches it first.

Because each entry keeps the token IDs of its whole prefix, every turn of a conversation stores that conversation's history again: a conversation's cache footprint grows in proportion to its length times its turns, so multi-turn traffic reaches the memory bound much sooner than the size of any single prompt suggests.

SMG charges each entry the prefix's length in bytes plus 4 bytes per token, so a miss charges at most a few times the input's own length no matter how many boundaries it has. When new entries would exceed the budget, SMG evicts approximately least recently used entries (sampling 32 at a time) to make room; an entry larger than the whole budget is not stored at all. The budget is an estimate of cache contents, not a cap on process memory.

**Lookup cost.** Every L1 lookup — hit or miss — scans the whole input for special-token boundaries and computes a cache key at each one, on the thread handling the request. That work grows with the length of the text, and the encoder's thread pool does not shorten it: the pool serves only the encoding itself.

**When it pays.** A hit earns the lookup back by skipping the encode of the prefix it matches. When the next turn of a conversation reaches the same process while the turn before is still cached, the hit skips re-encoding the earlier turns; a system prompt (with its tool schemas) that many requests share is stored by the first requests that carry it and matched by the rest.

**When it adds overhead.** A request whose cached prefix is short relative to its text — a new conversation behind a shared system prompt, a turn served by another replica, a turn whose prefix was evicted — pays the lookup and the stores on top of encoding most of its text, and can take longer than with the cache off. If such requests dominate, leave L1 disabled. To measure the trade-off, `cargo bench -p llm-tokenizer --bench prefix_cache` in the SMG source tree compares hit, miss, and over-budget scenarios against running with the cache off.

---

## Recommended Configurations

<div class="grid" markdown>

<div class="card" markdown>

### :material-flash: High-Throughput Chat

For workloads that resend identical prompts, such as batch jobs and client retries.

```bash
smg \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-l0-max-entries 50000
```

**Expected**: hits on exact repeats of a whole prompt

</div>

<div class="card" markdown>

### :material-forum: Multi-Turn Conversations

For chat applications with varying conversation lengths.

```bash
smg \
  --model-path Qwen/Qwen2.5-7B-Instruct \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-l0-max-entries 20000 \
  --tokenizer-cache-enable-l1 \
  --tokenizer-cache-l1-max-memory 104857600
```

**Expected**: L0 catches exact repeats, L1 accelerates prefix sharing

</div>

<div class="card" markdown>

### :material-memory: Memory-Constrained

For deployments with limited memory.

```bash
smg \
  --model-path meta-llama/Llama-3.1-8B-Instruct \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-l0-max-entries 5000 \
  --tokenizer-cache-l0-max-memory 67108864
```

**Expected**: a 64 MiB byte budget and a lower entry cap bound L0 memory; hits only on exact repeats

</div>

<div class="card" markdown>

### :material-close-circle: No Caching

For stateless deployments or when memory is critical.

```bash
smg \
  --model-path meta-llama/Llama-3.1-8B-Instruct
# Caching is disabled by default
```

**Use when**: Diverse, unique requests dominate

</div>

</div>

---

## Complete Example

Production configuration with tokenizer and caching:

```bash
smg \
  --worker-urls grpc://worker1:50051 grpc://worker2:50051 \
  --policy cache_aware \
  --model-path meta-llama/Llama-3.1-70B-Instruct \
  --chat-template /templates/llama3.jinja \
  --tokenizer-cache-enable-l0 \
  --tokenizer-cache-l0-max-entries 25000 \
  --tokenizer-cache-enable-l1 \
  --tokenizer-cache-l1-max-memory 104857600 \
  --host 0.0.0.0 \
  --port 8080
```

---

## Monitoring & Observability

The gateway exports cache activity on its Prometheus `/metrics` endpoint:

| Metric | Labels | Meaning |
|--------|--------|---------|
| `smg_tokenizer_cache_lookups_total` | `layer` (`l0`, `l1`), `result` (`hit`, `miss`) | One outcome per lookup |
| `smg_tokenizer_cache_evictions_total` | `layer` | Entries removed to make room (clears and replacements excluded) |
| `smg_tokenizer_cache_reused_bytes_total` | `layer` | Input bytes served by hits: whole inputs for L0, matched prefixes for L1 |

The counters are totals across all tokenizers in the process, with no model
label, and a disabled layer reports zeros. An L0 hit never reaches L1, and L1
counts inputs without special-token boundaries as misses, so compute each
layer's hit ratio against its own lookups:

```promql
sum by (layer) (rate(smg_tokenizer_cache_lookups_total{result="hit"}[5m]))
/
sum by (layer) (rate(smg_tokenizer_cache_lookups_total[5m]))
```

See the [Metrics Reference](../../reference/metrics.md#tokenizer-cache-metrics)
for details.

### Sizing Signals to Watch

Use these signals when tuning `--tokenizer-cache-l0-max-entries`,
`--tokenizer-cache-l0-max-memory`, and `--tokenizer-cache-l1-max-memory`:

- A low L0 hit ratio with a steady L0 eviction rate
  (`rate(smg_tokenizer_cache_evictions_total{layer="l0"}[5m])`) means L0 is at
  its entry cap or its byte budget; raise whichever limit it is hitting if the
  workload repeats inputs at all.
- L1 evictions mean the prefix cache is at its memory bound. Multi-turn chat
  traffic with growing context benefits from a larger L1 budget; see
  [L1 Cache Sizing](#l1-cache-sizing).
- `smg_tokenizer_cache_reused_bytes_total` separates many small prefix hits
  from reuse of large prompts: a high hit ratio with little reused volume
  saves little tokenization work.
- Each L0 entry is charged its text bytes plus 4 bytes per token, so long
  prompts can reach the byte budget well before the entry cap. If L0 evictions
  persist after raising `--tokenizer-cache-l0-max-entries`, raise
  `--tokenizer-cache-l0-max-memory` too, and watch
  `smg_allocator_allocated_bytes` as you do.

---

## Integration with Other Caching Layers

Tokenizer caching is part of SMG's **three-level caching strategy**:

| Layer | What's Cached | Benefit |
|-------|--------------|---------|
| **Tokenizer L0/L1** | Token IDs | Skip tokenization |
| **Router radix tree** | Prefix → worker mapping | Consistent routing decisions |
| **Worker KV cache** | Attention states | Skip prefill computation |

!!! info "Synergy with Cache-Aware Routing"
    With gRPC or ZMQ workers, the `cache_aware` policy routes on the token IDs the gateway produced for the request, so a tokenizer cache hit also shortens the work before routing. HTTP requests route on text (or on an `x-smg-routing-tokens` hint) and don't use the tokenizer cache.

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-routes: Cache-Aware Routing

Maximize KV cache hits with prefix-based worker affinity.

[Cache-Aware Routing →](../routing/cache-aware.md)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Complete list of cache-related metrics.

[Metrics Reference →](../../reference/metrics.md)

</div>

<div class="card" markdown>

### :material-scale-balance: Load Balancing

Compare all available routing policies.

[Load Balancing →](../routing/load-balancing.md)

</div>

</div>

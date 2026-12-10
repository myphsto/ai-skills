# LM Studio internals: what the config files actually mean

Reference for `lm-studio-tuning`. Read this when a setting is not behaving the
way the field name suggests, or when a value you wrote is being ignored.

## Contents

- [Where things live](#where-things-live)
- [Config file shape](#config-file-shape)
- [Key namespace](#key-namespace)
- [Silently ignored keys](#silently-ignored-keys)
- [Context: what the number really controls](#context-what-the-number-really-controls)
- [KV cache quantization](#kv-cache-quantization)
- [Offload and mmap](#offload-and-mmap)
- [Overflow beyond VRAM](#overflow-beyond-vram)
- [Speculative decoding / MTP](#speculative-decoding--mtp)
- [Reasoning control is model-specific](#reasoning-control-is-model-specific)
- [Reading the server log](#reading-the-server-log)

## Where things live

| What | Path |
|---|---|
| Per-model load defaults | `~/.lmstudio/.internal/user-concrete-model-default-config/<publisher>/<model>.json` |
| GGUF metadata cache | `~/.lmstudio/.internal/gguf-metadata-cache.json` |
| Server logs | `~/.lmstudio/server-logs/<YYYY-MM>/<date>.<n>.log` |
| CLI | `~/.lmstudio/bin/lms` (`lms.exe` on Windows) |

The home directory is `~/.lmstudio` on **every** platform — macOS and native
Linux included. Only WSL2 splits it: the install lives on the Windows side at
`/mnt/c/Users/<windows-user>/.lmstudio`, and the WSL username need not match the
Windows one, so derive that path by enumeration, never from `$HOME`.

Set `LM_STUDIO_HOME` to override discovery on any machine. Every script in
`scripts/` honours it, and `lms-doctor.py` prints every candidate it considered.

## Config file shape

```json
{
  "preset": "",
  "operation": { "fields": [ ... ] },
  "load":      { "fields": [ { "key": "...", "value": ... } ] }
}
```

`load.fields` are applied on every load, including JIT loads triggered by an API
request with no explicit flags. `operation.fields` are prediction-time settings
(temperature, sampling, reasoning parsing, max predicted tokens).

Two value forms appear:

```json
{ "key": "llm.load.contextLength", "value": 262144 }
{ "key": "llm.load.llama.kCacheQuantizationType",
  "value": { "checked": true, "value": "q8_0" } }
```

The `{checked, value}` wrapper is a UI control state. **`checked: false` means
the setting is present but off.** A quantization type sitting in the file with
`checked: false` does nothing — this is the single most common false positive
when auditing these files.

## Key namespace

Real, verified keys:

| Key | Effect |
|---|---|
| `llm.load.contextLength` | context window for every load |
| `llm.load.numParallelSessions` | `--parallel` for every load, JIT included (version-gated) |
| `llm.load.llama.tryMmap` | `false` keeps weights off the mmap path |
| `llm.load.llama.flashAttention` | enables FA |
| `llm.load.llama.evalBatchSize` | prefill batch size |
| `llm.load.llama.kCacheQuantizationType` | `{checked, value}` K-cache quant |
| `llm.load.llama.vCacheQuantizationType` | `{checked, value}` V-cache quant |
| `llm.load.llama.acceleration.offloadRatio` | `1` = full GPU |
| `llm.load.offloadKVCacheToGpu` | `false` = KV cache in system RAM (`--no-kv-offload`) |
| `llm.load.numCpuExpertLayersRatio` | fraction of MoE expert layers on CPU (`--n-cpu-moe`); version-gated |
| `llm.load.llama.keepModelInMemory` | `mlock` (RAM residency); not a VRAM control |
| `llm.load.promptTemplate` | `{type:"jinja", jinjaPromptTemplate:{template, stopStrings}}` |
| `llm.load.speculativeDecoding.draftMtp` | MTP self-speculation |
| `llm.load.speculativeDecoding.draftMaxTokens` | MTP n-max |
| `llm.load.speculativeDecoding.draftModel` | separate draft model |
| `llm.load.speculativeDecoding.draftMinTokens` | MTP minimum |
| `llm.load.speculativeDecoding.draftMinContinueProbability` | MTP accept threshold |
| `llm.prediction.temperature` | operation-side |
| `llm.prediction.maxPredictedTokens` | operation-side |
| `llm.prediction.repeatPenalty` | operation-side |
| `llm.prediction.reasoning.parsing` | `{enabled, startString, endString}` |
| `ext.virtualModel.customField.<...>.<name>` | model-card custom field, e.g. `enableThinking`, `reasoningEffort`, `preserveThinking` |

## Silently ignored keys

LM Studio does not reject unknown load keys — it drops them. Observed:

- `llm.load.llama.speculativeDraftMtp` (guessed) — ignored. The real namespace
  is `llm.load.speculativeDecoding.*`.
- Any `llm.load.llama.*` key that is not in the table above.

If a setting appears to do nothing, first confirm the key exists in a config file
LM Studio itself wrote. Diff against a model you did not edit:

```bash
diff <(jq -S . untouched/model.json) <(jq -S . edited/model.json)
```

## Context: what the number really controls

`llm.load.contextLength` is **per request**, not per slot. `--parallel N` does
not divide it. The server log shows the truth:

```
load_model: initializing, n_slots = 4, n_ctx_slot = 262144, kv_unified = 'true'
```

A parallel-4 load still reports `n_ctx_slot = 262144`. Slots share one KV buffer
(`kv_unified = 'true'`). The old "4 parallel × ctx/4" model is wrong.

Parallelism still costs throughput in practice — one A/B measured 184 tok/s at
`--parallel 1` versus 128 tok/s on a JIT (parallel-4) load — but the cause is
unconfirmed and may be the JIT load not applying q8_0 KV. Keep `parallel 1`
for benchmarking so the numbers are comparable.

`llm.load.numParallelSessions` sets `--parallel` for **every** load, including
JIT loads triggered by an API request. Verified on LM Studio 0.4.30 /
llama.cpp 2.86.1: a value of `1` produced `--parallel 1` on a JIT load at 1M
context. The key is version-gated — older engines ignore it and use the
internal default (`parallel 4` on current builds). It is not written to the
per-model JSON unless someone sets it, so absence does not mean "unsupported".

The server log gives `n_ctx_slot`; the `llama-server` argv is not logged. When a
client-only difference looks like a load-path problem, read the argv from the
process (`Get-CimInstance Win32_Process` on WSL2, `ps -o args=` on native Linux)
and compare `--parallel`.

LMS rounds the configured context up to a multiple it likes: a config of 45000
loads as `n_ctx_slot = 45056`.

## KV cache quantization

`q8_0` on both K and V is a good default: near-lossless recall at half the f16
footprint. Quantized KV requires flash attention to be enabled; if FA is off the
quant field may be inert.

KV bytes/token ≈ `2 × Σ_layers(kv_heads × head_dim) × bytes_per_element`. This is
only a sanity check on the sweep — do not use it to pick a ceiling. `numKeyValueHeads`
is sometimes a **per-layer array** (models with alternating local/global
attention), so a single scalar undercounts badly; read the metadata cache before
believing any hand-computed number.

## Offload and mmap

`offloadRatio` absent means LM Studio estimates how many layers fit. That
estimate is not always 1.0, and it changes when the model or the LMS version
changes. Setting it to `1` pins full-GPU offload.

`tryMmap: false` prevents the weight file being mmap'd; without it a large model
can appear "loaded" while pages are still faulting in from disk, which shows up
as terrible prefill on the first request after load.

Both together are the difference between "mostly on GPU" and "actually all on
GPU". Check the result by measuring, not by reading the config: free VRAM at the
tuned context, and prefill on a long prompt after the load settles.

Audit `tryMmap` rather than assuming it: `true` or absent lets the weight file
stay mmap'd, and the first request then pays page-fault cost while the model
looks loaded. `lms-config-report.py --notes` flags it.

## Overflow beyond VRAM

A model can serve a context larger than the card by keeping part of its state in
system RAM. This is an exception, not the default: it trades a large amount of
prefill and decode speed for context, so use it only when the user explicitly
wants that trade.

| Key | CLI | Effect |
|---|---|---|
| `llm.load.offloadKVCacheToGpu: false` | `--no-kv-offload` | KV cache in system RAM; weights stay on GPU |
| `llm.load.offloadKVCacheToGpu: true` | (default) | KV cache on GPU; pin it if you want the choice explicit |
| `llm.load.numCpuExpertLayersRatio: 0.05` | `--n-cpu-moe <N>` | that fraction of expert layers on CPU; MoE only |
| `llm.load.llama.keepModelInMemory` | `--mlock` | locks the model in RAM; unrelated to VRAM placement |

How much context this buys depends on the model's plus system-RAM headroom, so
measure it: load at the target context and watch VRAM *and* system RAM, then run
a needle at the full context. A successful load is not proof that long-context
recall works at that depth.

With `--no-kv-offload` the engine may report `--flash-attn auto` rather than `on`.
Quantized KV still works — do not read "auto" as disabled.

## Speculative decoding / MTP

MTP (multi-token prediction) self-speculation needs a GGUF with a bundled MTP
head. Check before promising it:

```bash
jq '.json.map | from_entries | to_entries[] | select(.key|test("model")) | .value.metadata | {nextnPredictLayers, supportsMtp}' \
  ~/.lmstudio/.internal/gguf-metadata-cache.json
```

`nextnPredictLayers: null` / `supportsMtp: false` means no head;
`lms load --speculative-draft-mtp` then fails with "requires a GGUF model with a
bundled supported MTP head."

n-max is not monotonic: adjacent values can differ by double digits, and the best
value is not predictable from the model size or architecture. Sweep `1 2 3` per
model, at the context you intend to use.

MTP draft KV scales with context, so a larger draft budget costs VRAM at long
context. Tune context and n-max together and re-check the ceiling with MTP on —
the draft cache is part of the budget.

## Reasoning control is model-specific

There is no portable "turn thinking down" knob. Mechanisms seen in chat
templates include a binary flag, a graded effort variable, and the
OpenAI-standard field; a given model may implement one, several, or none.

At the `/v1` layer the accepted set is **uniform and server-validated** — a 400
error names it. What varies per model is not acceptance but *effect*: templates
may collapse graded values or map them onto a binary flag. The native Responses
endpoint (`/api/v1/chat`) and the chat-shaped `/api/v0/chat/completions`
validate different vocabularies for the same knob, so probe the endpoint you
actually use, not the model name. Do not hardcode an enum from a doc or an older
build; read the 400, or send the value and check the response.

Consequences worth testing rather than assuming:

- Graded values can collapse: two adjacent levels may produce byte-identical
  output at temperature 0. Acceptance ≠ effect.
- **`reasoning_effort: none` can silently disable tool calling.** It can return
  `finish=stop` with no `tool_calls` and an apology while `low` and above return
  proper calls. Never use a "no thinking" variant for an agentic session without
  testing tool calls first.

The template is the ground truth for what a model will actually do. Read it:

```bash
jq -r '.json.map | from_entries | to_entries[]
       | select(.key|test("MODEL-NAME";"i"))
       | .value.metadata.chatTemplate' ~/.lmstudio/.internal/gguf-metadata-cache.json
```

## Reading the server log

`~/.lmstudio/server-logs/<date>.<n>.log` is more trustworthy than any client-side
timer:

```
slot print_timing: prompt eval time = 53772.22 ms / 223837 tokens (4162.69 t/s)
slot print_timing:        eval time = 47223.70 ms /   3101 tokens (  65.65 t/s)
```

Use these for prefill and decode on always-thinking models. Client-side TTFT-based
measurement reports nonsense there, because the reasoning tokens are generated
before the first content token arrives.

The log shows `n_ctx_slot` and timings but **not** the `llama-server` argv. For
flags (`--parallel`, `--no-kv-offload`, `--flash-attn`), read the process:
`Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'"` on WSL2,
`ps -o args=` on native Linux.

For a structured check, `GET /api/v1/models` reports per-instance
`context_length`, `parallel`, `flash_attention`, and `offload_kv_cache_to_gpu`
for a loaded model; `/api/v0/models` carries the static view. It does not expose
the KV quantization type, so confirm q8_0 indirectly: the marginal cost per token
between two context steps should be about half of f16, and a `q8_0`-labelled
config that costs f16-sized KV did not take effect.

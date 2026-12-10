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

Measured marginal cost, q8_0 KV, flash attention on:

| Model | bytes/token | notes |
|---|---:|---|
| MoE 35B-A3B (40–41 layers) | ~21 KiB | 131072 ≈ 2.7 GiB |
| Gemma-4-31B (60 layers, mixed KV heads) | ~293 KiB | 131072 ≈ 36.6 GiB — GPU-resident KV caps it near 16K |

Rough rule: KV bytes/token ≈ `2 × Σ_layers(kv_heads × head_dim) × bytes_per_element`.
`numKeyValueHeads` is sometimes a **per-layer array** (Gemma-4 alternates 16 and
4), so a single `kv_heads` value undercounts badly. Read the metadata cache
before trusting a context number.

## Offload and mmap

`offloadRatio` absent means LM Studio estimates how many layers fit. That
estimate is not always 1.0, and it changes when the model or the LMS version
changes. Setting it to `1` pins full-GPU offload.

`tryMmap: false` prevents the weight file being mmap'd; without it a large model
can appear "loaded" while pages are still faulting in from disk, which shows up
as terrible prefill on the first request after load.

Both together are the difference between "mostly on GPU" and "actually all on
GPU". A model whose config only had `tryMmap: false` was measured at 2.6 GB
spare and 4,163 tok/s prefill on a 223K prompt after `offloadRatio: 1` was
added.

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
| `llm.load.numCpuExpertLayersRatio: 0.05` | `--n-cpu-moe 2` (41 layers) | that fraction of expert layers on CPU; MoE only |
| `llm.load.llama.keepModelInMemory` | `--mlock` | locks the model in RAM; unrelated to VRAM placement |

Measured on a 24 GB card, q8_0 KV, 131072 context: Gemma-4-31B with KV in RAM
held 1.7 GB VRAM free at ~195 s prefill; Qwen3.5-35B-A3B 1.3 GB / ~79 s; Qwen4
with KV in RAM plus 2 expert layers 1.8 GB / ~70 s. All three answered a 131K
needle at 50% depth.

With `--no-kv-offload` the engine reports `--flash-attn auto` rather than `on`.
Quantized KV still works — do not read "auto" as disabled. Watch system RAM
during the load, not only VRAM: the overflow lands there.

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

n-max is not monotonic. On a 35B-A3B MoE, n-max 2 beat both n-max 1 and n-max 3
by 12–25%. The gain grows with context:

| prompt tokens | no MTP | MTP n-max 2 | gain |
|---:|---:|---:|---:|
| 122K | 113.1 | 145.7 | 1.29× |
| 200K | 84.3 | 118.7 | 1.41× |
| 300K | 66.7 | 106.8 | 1.60× |

MTP draft KV scales with context, so it costs more VRAM at long context (~2.1 GB
at 327680 versus ~1.1 GB at 131072).

## Reasoning control is model-specific

There is no portable "turn thinking down" knob. Three different mechanisms
appeared across models on one machine:

| Mechanism | Example | How to control |
|---|---|---|
| Binary template variable | gemma-4 `enableThinking` | `setJinjaVariable`, no budget |
| Graded effort in the template | qwen3.8-27b `reasoningEffort` | template raises on unknown values |
| OpenAI-standard field | `/v1` `reasoning_effort` | server maps it, sometimes lossily |

At the `/v1` layer the accepted set is **uniform and server-validated** — the
400 error names it: `none, minimal, low, medium, high, xhigh`; `off`/`on` are
rejected. Verified by probe across seven models on two installs (LM Studio
0.4.30+). What varies per model is not
acceptance but *effect*: templates may collapse graded values or map them onto
a binary flag.

The native Responses endpoint (`/api/v1/chat`) validates a **different** enum:
`reasoning` is a string field accepting `off | low | medium | high | xhigh | on`
(`off` → zero reasoning tokens; `none`/`minimal` rejected there). The
chat-shaped `/api/v0/chat/completions` validates the `/v1` enum. Same conceptual
knob, two vocabularies — probe the endpoint you actually use, not the model name.

Consequences worth testing rather than assuming:

- Graded values can collapse. On qwen4-35b-a3b `medium` and `high` produced
  byte-identical output at temperature 0; on gemma-4-31b all four graded levels
  were identical. Acceptance ≠ effect.
- **`reasoning_effort: none` can silently disable tool calling.** On two models,
  effort `none` returned `finish=stop` with no `tool_calls` and an apology, while
  `low` and above returned proper calls. Never use a "no thinking" variant for an
  agentic session without testing tool calls first.

The template is the ground truth for what a model will actually do. Read it:

```bash
jq -r '.json.map | from_entries | to_entries[]
       | select(.key|test("gemma-4-31";"i"))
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

---
name: lm-studio-tuning
description: "Use when tuning local inference on a single-GPU box: picking a context window that fits in VRAM, keeping LM Studio's per-model defaults and a client config (OpenCode, etc.) from disagreeing, or diagnosing a model that is slow, verbose, forgetting context, or not calling tools. Use after a model or LM Studio version bump, when a model that used to work now truncates, or when a config edit appears to do nothing."
license: MIT
compatibility: "Linux, macOS, or WSL2 with LM Studio installed; Python 3.11+ stdlib only; NVIDIA/AMD GPU tooling optional"
metadata:
  author: jcaven
  version: "1.3.0"
---

# LM Studio

Use when tuning local inference on a single-GPU box: picking a context window
that fits in VRAM, keeping LM Studio's per-model defaults and a client config
(OpenCode, etc.) from disagreeing, or diagnosing a model that is slow, verbose,
forgetting context, or not calling tools. Use after a model or LM Studio version
bump, when a model that used to work now truncates, or when a config edit appears
to do nothing.

## Before touching anything

Confirm the tooling can see the install on *this* machine:

```bash
scripts/lms-doctor.py
```

It reports the LM Studio home it resolved, how many model configs are visible,
whether the `lms` CLI belongs to that home, what GPU telemetry exists, and the
**topology**: environment (native vs WSL2 + distro), the Windows-host candidate
(WSL2 NAT gateway), and a live probe of which endpoint actually serves LM
Studio. The probe tries localhost and the gateway; WSL2 mirrored networking
serves on localhost, while classic NAT uses the gateway IP. Trust the probe;
don't go looking for the server.
Exit 1 means nothing was found — set `LM_STUDIO_HOME=/path/to/.lmstudio`.

Discovery is the same on every platform: LM Studio keeps state in `~/.lmstudio`
everywhere. The only wrinkle is WSL2, where the install lives on the Windows side
and the WSL username need not match the Windows one, so the Windows path is
found by enumeration rather than derived from `$HOME`. Native Linux and macOS
take the plain `$HOME/.lmstudio` branch and never look at `/mnt`.

Then run the audit and read it:

```bash
scripts/lms-config-report.py --notes
```

It reports which models inherit an implicit context, which are pinned below their
own native max, which KV-quant entries are present but **unchecked** (present
but off — the most common false positive when auditing these files), and whether
`tryMmap` is pinned `false` (a `true`/absent value is a common cause of slow
first-request tok/s).

Never assume a field is active because it exists in the JSON. Confirm with a load.

## The workflow

### 0. Sweeps are expensive — budget for them

Every sweep step loads the model from scratch. On a large model that is minutes
of 100% GPU per step (weights re-read, KV cache re-allocated), and a sweep is
several steps. Rules that keep the machine usable:

- **Never sweep the model serving the current session.** If the agent you are
  talking to is the sweep target, every unload/load stalls or degrades the
  conversation. Have the user switch to a different model first, or sweep a
  different model.
- **One GPU, one resident model.** On a single-GPU box models cannot coexist:
  loading a second one evicts the first. Testing a different model therefore
  means swapping it in (unload/load), which changes which model serves the
  session mid-conversation — that is expected, not a bug. Never propose running
  two models side by side to "compare" on one card.
- **Ask before running a multi-step sweep.** Show the user the exact command and
  the number of loads it implies; let them decide when to run it.
- **Keep command timeouts short.** A sweep should not get a 40-minute timeout.
  If it cannot finish in a couple of minutes, narrow the range (`--steps`) and
  run it in pieces.
- Sweeps restore the config on exit by default; `--keep` retains the last swept
  value. Loads use a 60s idle TTL, so the GPU frees itself shortly after.

Every command below takes `MODEL`, a model key from `lms ls` on *this* machine.
The skill never assumes a particular model is installed.

### 1. Find the context ceiling

```bash
scripts/sweep-context.py --model MODEL --from 131072 --to 393216
```

Ascending order, one context at a time, aborting when free VRAM drops below
`--floor-mib` (default 1536). Stop at the largest value with comfortable headroom
— a config that loads with 300 MiB free will fail on the first long request, not
at load time.

Each step is guarded three ways: a pre-flight floor check, a mid-load watchdog
that kills the waiting client when free VRAM drops (the server-side load keeps
running — the targeted unload is what frees it), and `--max-steps` as a hard cap.

Marginal KV cost per token is roughly linear once weights are resident, so the
last successful step is usually within one step of the ceiling. But a sweep whose
top step still has gigabytes free has found a *range* limit, not a ceiling —
extend `--to` until a step fails or trips the floor before calling it done.

A brand-new model has no config file yet, and the sweep stops with `no config at
…`. Create the minimal file, then let the sweep write the context:

```json
{"preset": "", "operation": {"fields": []}, "load": {"fields": []}}
```

The config is restored to its original value on exit (including failure and
Ctrl-C); pass `--keep` to retain the swept value. See
[references/lms-internals.md](references/lms-internals.md#config-file-shape).

### 1b. Tune MTP alongside context

Speculative decoding is not a free speedup: the draft head's KV cache scales with
the context window, so n-max tuning moves the ceiling you can afford. Sweep them
together, context inner:

```bash
scripts/mtp-sweep.py --model MODEL --n-max 1 2 3
```

It reads MTP capability from the GGUF metadata cache first (`--check-only` to
inspect) and refuses to pretend a headless model supports speculation. Same
restore-on-exit and short-TTL rules apply.

### 2. Pin what was implicit

A model with no `llm.load.contextLength` inherits LM Studio's internal default,
which is exactly the value that changes after an update. Write the number
explicitly even when it equals the default:

```bash
scripts/sweep-context.py --model MODEL --steps 131072
```

Pin `llm.load.llama.tryMmap: false` in the same pass. It keeps the weight file
off the mmap path, so the first request does not pay page-fault cost after the
model reports "loaded".

### 3. Sync the client config

```bash
scripts/sync-limits.py --check     # report mismatches and models absent from the client
scripts/sync-limits.py --apply     # write, with a .pre-sync backup
```

A model tuned in LM Studio but never added to the client is reported as an
"absent from the client" note, not a mismatch, so it does not change the sync
verdict. To write it into the client, run `--apply --add-missing` (a
`.pre-sync` backup is kept).

LM Studio is the source of truth. A client that believes it has more context than
the server serves truncates silently, and the failure looks like the model
forgetting things rather than like a config error.

### 4. Verify with a real prompt, not a toy one

```bash
scripts/make-prompt.py --tokens 131072 --depth 0.55 --out /tmp/prompt-131k.txt
scripts/bench.py --model MODEL --prompt-file /tmp/prompt-131k.txt
```

Test needle recall at more than one depth — recall failure is depth-dependent, so
"found it at 50%" is a weaker claim than "found it at 2%, 50%, and 90%."

`make-prompt.py` sizes prose by a chars/token ratio (default 3.9), and that ratio
is tokenizer-specific — a filler that tokenizes at 5.0 chars/token turns
`--tokens 131072` into a ~93K-token test. Read `prompt_tokens` back from
`bench.py` and re-run with `--chars-per-token` until the prompt is at the context
you mean to test; otherwise you under-test and call it a pass.

`bench.py` defaults to `http://127.0.0.1:1234`, which is correct when the agent
runs on the same machine as LM Studio. From WSL2 or another host, confirm the
server address with the user rather than assuming — set `LM_STUDIO_BASE` or pass
`--base`. For a secured server, pass `--api-key` or set `LM_STUDIO_KEY`.

### 5. Only if the ceiling is low: overflow to system RAM (exception)

The default result is maximum context at full-GPU offload — the fastest
configuration. Do not trade speed for context unless the user asks for it. After
a normal pass, if a model's measured ceiling is well below its native max and
that matters, offer this as a separate exception:

- `llm.load.offloadKVCacheToGpu: false` moves the whole KV cache to system RAM.
  Weights stay on GPU; prefill and decode get much slower.
- MoE models can instead move a fraction of expert layers:
  `llm.load.numCpuExpertLayersRatio: 0.05` (maps to `--n-cpu-moe`).

`llm.load.llama.keepModelInMemory` does not control VRAM; it sets `mlock` (RAM
residency). See
[references/lms-internals.md](references/lms-internals.md#overflow-beyond-vram),
and verify the result with a needle at the full context — a successful load is
not proof that long-context recall works.

## Traps that cost time

**The ceiling is server truth, not file truth.** GGUF headers give you
`n_layer`/`n_head`/`n_embd`, but LMS rounds context up, reserves KV, and may
quantize it. Header math can miss in either direction, so never let it cap a
sweep or set a ceiling. The sweep measures what the server will actually honor;
that is the only ground truth. Want a model's *nominal* context to pick a sweep
starting point? Curl the model card (HF API) — that is fine. Parsing the GGUF
binary is not: it answers a question nobody can act on.

**`--parallel N` does not divide the context.** Slots share one KV buffer; a
parallel-4 load still reports `n_ctx_slot = 262144`. See
[references/lms-internals.md](references/lms-internals.md#context-what-the-number-really-controls).

**JIT loads default to `--parallel 4`, not 1.** Pin
`llm.load.numParallelSessions` in the per-model JSON if you need a specific
value; it applies to JIT loads too (verified on 0.4.30). The key is
version-gated, so older engines fall back to the internal default. If a model
behaves differently under a client than under `lms load --parallel 1`, first
confirm the resolved argv — the server log does not contain it.

**Client-side decode timing is wrong for always-thinking models.** Reasoning
tokens are generated before the first content token, so a TTFT-based decoderate
measures the answer, not the model. Use the server's own `print_timing` lines.
`bench.py` flags this case with `decode_tps_reliable: false` whenever the model
generated any reasoning before the first content token (`reasoning_chars > 0`)
— even a handful of reasoning chars is enough to inflate the client-side
number, so the server's own `print_timing` log is the trustworthy source.

**A small `--max-tokens` makes an always-thinking model look like it failed
recall.** If the whole budget goes to reasoning, the model returns no content
and a needle check reads as a miss. `bench.py` reports that as `needle_ok:
null` (indeterminate), not `false`, and says to raise `--max-tokens`. Before
trusting any `needle_ok`, confirm `finish_reason` is `stop`, not `length`, and
that `reasoning_chars` is small.

**The question must not state the answer.** A needle prompt whose question says
"the passphrase is X" lets the model answer from the question, not from the
haystack — a perfect recall that proves nothing about long context. Keep the
question answer-agnostic ("What is the vault passphrase?") so the answer can
only come from the haystack. `make-prompt.py` rejects a question that contains
the needle's distinctive token, and a prompt where that token appears more than
once.

**Thinking-off can disable tool calling.** On some models `reasoning_effort:
none` returns `finish=stop` with no `tool_calls` and an apology, while any graded
effort calls tools correctly. Test tool calls before using a "fast" variant in an
agent.

**A thinking template on a non-thinking model answers with nothing.** Some
families are non-thinking only: the official template has no thinking block,
and `enable_thinking`-style kwargs do not exist. A chat template that opens an
assistant thinking block before the answer (a *thinking* variant of another
family's template pasted into `llm.load.promptTemplate`)
makes such a model emit a single EOS token and return empty content with
`finish_reason: stop`, on *every* prompt, short or long. The weights are fine:
raw `/v1/completions` still generates text, only the chat path is dead. Diagnose
by removing `llm.load.promptTemplate` from the per-model JSON (back it up first),
unloading/reloading, and retesting a two-line prompt against the built-in
template. Note `chat_template_kwargs` is not a fix: some LM Studio builds drop
it silently — if `prompt_tokens` is identical with and without it, the kwarg
never reached the template.

**Unknown config keys are dropped, not rejected.** If a setting does nothing,
diff your edited file against one you did not edit and copy the exact key name.

**JIT loads use different settings than preloaded ones.** An API request that
triggers a load may apply defaults you did not intend. Preload with
`lms load <model> --gpu max --parallel 1` before benchmarking.

**Probe matrices are eviction churn on a live card.** Fanning completion probes
across N models makes N JIT loads, each evicting the previous one — on a single
GPU that is a freeze, not a benchmark. The `/v1` accepted-value enum is
server-validated and uniform (the 400 error names it), so one model per endpoint
shape teaches you the enum. Per-model variation lives in template *effect*
(collapse), which one model can demonstrate. Matrix work belongs on a machine
you do not need, never on the session card.

## Reference

[references/lms-internals.md](references/lms-internals.md) — config file shape,
the real key namespace, silently-ignored keys, KV quantization arithmetic,
offload/mmap, MTP/speculative decoding, why reasoning control differs per model,
and how to read the server log.

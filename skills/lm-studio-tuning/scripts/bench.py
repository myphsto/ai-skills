#!/usr/bin/env python3
"""Stream a chat completion and report prefill/decode throughput honestly.

Measures TTFT from the first *content* token, decode tok/s over the remainder,
and whether a needle survived. Works against any OpenAI-compatible server.

The decode figure is only trustworthy when the model is NOT thinking. Reasoning
tokens are generated before any content token appears, so for an always-thinking
model this script's `decode_tps` measures the answer, not the model — it will
report something absurdly high. Prefer the server's own timing log (LM Studio
writes `print_timing` lines to its server log) for those models. This script
prints a warning when it detects that case.

`needle_ok` is a boolean when the model produced content, or null when the
whole `--max-tokens` budget was consumed by reasoning (empty content): that
result is indeterminate, not a recall failure — raise `--max-tokens` and retry.

Examples:
  bench.py --model MODEL --prompt-file prompt-131k.txt
  bench.py --base http://host:1234 --model foo --prompt-file p.txt --max-tokens 512
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

NEEDLE = "MAGENTA-ORCHID-4417"


def stream(base: str, payload: dict, timeout: int,
           api_key: str | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    endpoint = base.rstrip("/") + "/v1/chat/completions"
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"only http(s) endpoints are supported, got: {parsed.scheme or 'no-scheme'}")
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode(),
        headers=headers,
    )
    t0 = time.perf_counter()
    ttft = None
    chunks = 0
    text, reasoning = [], []
    usage = {}
    finish_reason = None
    opener = urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices") or []:
                if ch.get("finish_reason"):
                    finish_reason = ch["finish_reason"]
                delta = ch.get("delta") or {}
                if delta.get("reasoning_content"):
                    reasoning.append(delta["reasoning_content"])
                piece = delta.get("content")
                if piece:
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    chunks += 1
                    text.append(piece)
    total = time.perf_counter() - t0
    return {"total": total, "ttft": ttft, "chunks": chunks,
            "text": "".join(text), "reasoning_chars": len("".join(reasoning)),
            "usage": usage, "finish_reason": finish_reason}


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--base", default=(os.environ.get("LM_STUDIO_BASE")
                    or "http://127.0.0.1:1234"),
                    help="server base URL (default $LM_STUDIO_BASE or "
                         "http://127.0.0.1:1234)")
    ap.add_argument("--api-key", default=os.environ.get("LM_STUDIO_KEY"),
                    help="bearer token for a secured server (default "
                         "$LM_STUDIO_KEY); omit for an unsecured one")
    ap.add_argument("--model", required=True)
    ap.add_argument("--prompt-file", required=True)
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--timeout", type=int, default=300,
                    help="per-request timeout in seconds (default 300; raise "
                         "for very long prompts)")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--label", default="")
    ap.add_argument("--needle", default=NEEDLE,
                    help="token to look for in the answer (default: "
                         + NEEDLE + ")")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    a = ap.parse_args()

    prompt = open(a.prompt_file).read()
    base = {"model": a.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": a.temperature,
            "max_tokens": a.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True}}

    # Thinking suppression is spelled differently across servers; try the common
    # forms and keep whichever the endpoint accepts.
    variants = [dict(base, reasoning_effort="none"),
                dict(base, chat_template_kwargs={"enable_thinking": False}),
                dict(base)]

    res = None
    for i, payload in enumerate(variants):
        try:
            res = stream(a.base, payload, a.timeout, a.api_key)
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            if e.code in (401, 403):
                print(f"error: {e.code} from {a.base} — pass --api-key or set "
                      f"LM_STUDIO_KEY for a secured server", file=sys.stderr)
                return 2
            print(f"[warn] thinking-suppression variant {i} rejected "
                  f"({e.code}): {body}", file=sys.stderr)
            if i == len(variants) - 1:
                raise
        except urllib.error.URLError as e:
            print(f"error: cannot reach {a.base}: {e}", file=sys.stderr)
            return 2

    total, ttft = res["total"], res["ttft"]
    usage, answer, chunks = res["usage"], res["text"], res["chunks"]
    gen = usage.get("completion_tokens", chunks)
    prefill = usage.get("prompt_tokens", 0)
    decode_tps = ((gen - 1) / (total - ttft)
                  if ttft and total > ttft and gen > 1 else 0.0)

    reasoning_chars = res["reasoning_chars"]
    # Tri-state needle result: null means indeterminate — the model never
    # produced content because the whole --max-tokens budget went to reasoning.
    # That is not a recall failure; raise --max-tokens and retry.
    if not answer and reasoning_chars > 0:
        needle_ok = None
    else:
        needle_ok = a.needle in answer
    # Any reasoning before the first content token inflates the TTFT-based
    # decode rate (reasoning tokens count in the numerator but their generation
    # time sits before ttft and so is excluded from the denominator). The figure
    # is only trustworthy when the model produced no reasoning at all.
    decode_reliable = reasoning_chars == 0

    out = {"label": a.label, "model": a.model,
           "prompt_tokens": prefill, "gen_tokens": gen,
           "ttft_s": round(ttft or 0, 3), "total_s": round(total, 3),
           "prefill_tps": round(prefill / ttft, 1) if ttft else 0.0,
           "decode_tps": round(decode_tps, 1),
           "decode_tps_reliable": decode_reliable,
           "reasoning_chars": reasoning_chars,
           "finish_reason": res["finish_reason"],
           "needle_ok": needle_ok,
           "answer": answer.strip()[:200]}

    if a.json:
        print(json.dumps(out, indent=2))
        return 0

    print(json.dumps(out, indent=2))
    if needle_ok is None:
        print(f"\nNOTE: {reasoning_chars} reasoning chars consumed the whole "
              f"--max-tokens budget before any content token, so needle_ok is "
              f"null (indeterminate), not a recall failure — raise "
              f"--max-tokens and retry.",
              file=sys.stderr)
    if reasoning_chars > 500:
        print(f"\nWARNING: {reasoning_chars} reasoning chars were generated "
              f"before the first content token.\n         decode_tps above measures "
              f"the answer, not the model. Use the server's own timing log.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

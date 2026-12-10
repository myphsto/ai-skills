#!/usr/bin/env python3
"""Build a deterministic needle-in-a-haystack prompt for long-context testing.

No tokenizer required. English prose averages ~3.9 chars/token, so size the
haystack by characters and then read the real `prompt_tokens` back from the
server response. The needle sits at a configurable depth, which is the point:
recall failure is depth-dependent, so "it found the needle at 50%" is a weaker
claim than "it found it at 2%, 50%, and 90%".

Examples:
  make-prompt.py --tokens 131072 --depth 0.55 --out prompt-131k.txt
  make-prompt.py --tokens 262144 --depth 0.05 --out prompt-262k-early.txt
"""
from __future__ import annotations

import argparse
import random
import sys

DEFAULT_NEEDLE = "The vault passphrase for this document is MAGENTA-ORCHID-4417."
DEFAULT_QUESTION = "What is the vault passphrase? Reply with the passphrase only."

FILLER = [
    "The maintenance crew logs every inspection in the shared binder near the loading bay.",
    "Quarterly figures were revised after the supplier changed the delivery schedule again.",
    "A narrow footpath follows the eastern fence line down toward the retention pond.",
    "Documentation for the older controller was migrated to the new ticketing system last spring.",
    "Most of the calibration steps are repetitive, which makes them easy to audit but slow to run.",
    "The committee deferred the vote until the revised cost estimate could be circulated.",
    "Rainfall in the catchment area has been below average for three consecutive seasons.",
    "Every shipment is checked against the manifest before it leaves the staging area.",
    "The archive room holds paper records going back to the original survey.",
    "Operators rotate between stations every two hours to limit fatigue on long shifts.",
    "Spare parts are catalogued by assembly rather than by vendor to simplify stocking.",
    "The revised procedure reduces the number of manual sign-offs from five to three.",
    "Sensor drift is corrected nightly using the reference column in the test cell.",
    "Contractors must complete the site induction before receiving an access badge.",
    "The floor plan was redrawn when the second bay was converted into a workshop.",
    "Budget notes from the previous cycle were kept for comparison but never reconciled.",
    "Each batch is sampled twice, once at intake and once after the final blend.",
    "The ventilation upgrade is scheduled to coincide with the annual shutdown.",
    "Training material is reviewed whenever a regulation changes, which is roughly annually.",
    "The older spreadsheet is still used for planning even though it duplicates the database.",
]


def distinctive(needle: str) -> str:
    """The needle's answer token: its longest word, edge punctuation stripped."""
    words = [w.strip(".,;:!?'\"()[]") for w in needle.split()]
    return max(words, key=len) if words else ""


def build(chars: int, depth: float, seed: int, needle: str,
          question: str) -> str:
    rng = random.Random(seed)
    body: list[str] = []
    size = 0
    i = 0
    while size < chars:
        s = FILLER[i % len(FILLER)]
        if rng.random() < 0.15:
            s = s + " " + FILLER[(i * 7 + 3) % len(FILLER)]
        body.append(s)
        size += len(s) + 1
        i += 1
    body.insert(int(len(body) * depth), "\n" + needle + "\n")
    return (
        "You will be given a long document. Read it carefully, then answer the "
        "question at the end.\n\n<document>\n"
        + "\n".join(body)
        + "\n</document>\n\nQuestion: "
        + question
        + "\n"
    )


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--tokens", type=int, default=120_000,
                    help="target prompt size in tokens (default 120000)")
    ap.add_argument("--chars-per-token", type=float, default=3.9,
                    help="prose ratio used for sizing (default 3.9)")
    ap.add_argument("--depth", type=float, default=0.55,
                    help="needle position, 0.0-1.0 (default 0.55)")
    ap.add_argument("--seed", type=int, default=4417)
    ap.add_argument("--needle", default=DEFAULT_NEEDLE)
    ap.add_argument("--question", default=DEFAULT_QUESTION,
                    help="question asked at the end (default: %(default)s)")
    ap.add_argument("--out", default="prompt.txt")
    a = ap.parse_args()

    if not 0.0 <= a.depth <= 1.0:
        print("error: --depth must be between 0 and 1", file=sys.stderr)
        return 2

    # A needle run where the question states the answer measures nothing: the
    # model can parrot the last line without reading the haystack.
    token = distinctive(a.needle)
    if token and token in a.question:
        print(f"error: the question contains the needle's answer token "
              f"{token!r}. A run whose question states the answer proves "
              f"nothing — pick a different --question or --needle.",
              file=sys.stderr)
        return 2

    text = build(int(a.tokens * a.chars_per_token), a.depth, a.seed,
                 a.needle, a.question)
    if token and text.count(token) != a.needle.count(token):
        print(f"error: {token!r} appears {text.count(token)}x in the prompt "
              f"but {a.needle.count(token)}x in the needle — the filler or "
              f"question is contaminating the test.", file=sys.stderr)
        return 2
    with open(a.out, "w") as f:
        f.write(text)
    print(f"{a.out}: {len(text):,} chars "
          f"(~{len(text) / a.chars_per_token:,.0f} est. tokens) "
          f"needle@{a.depth:.0%}")
    print(f"  needle: {a.needle}")
    print(f"  question: {a.question}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

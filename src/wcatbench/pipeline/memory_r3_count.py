"""memory-r3 counts on top of round 2's (harness audit 2026-12-04):

- HAR-8: a relay refusal ("this benchmark allows only reading memory") costs 0 calls, as the shim's own stop does;
- HAR-12: the big-output form counts tokens of what the model received (Hermes' kept output, o200k), not characters
  printed or the saved remainder it never read;
- HAR-5: the session total is named "right within <= k calls"; "evidence seen at k" is the first counted call whose
  output holds a value form of the key from its evidence records, or a line of an evidence record.

Round 2's own count (memory_r2_calls.count_session) stays in `calls`; these go into `r3`.
"""

from __future__ import annotations

import json
import math
from functools import cache
from pathlib import Path
from typing import Any

import tiktoken

from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import setup_gates as setup_
from wcatbench.pipeline.memory_r2_calls import HERMES_ORIENTATION, MemoryView
from wcatbench.pipeline.memory_r3 import tool_outputs
from wcatbench.pipeline.memory_r3_calls import adjusted
from wcatbench.pipeline.memory_r3_stores import record_found, words
from wcatbench.pipeline.setup_gates import REFUSAL

# About 12,000 English characters, the round-2 page; written before any v3 session.
BIG_TOKENS = 3000


@cache
def encoding() -> tiktoken.Encoding:
    # Loaded on first use, from tiktoken's cache folder: a missing cache would fetch it, so not at import time.
    return tiktoken.get_encoding("o200k_base")


def received(content: str) -> str:
    """What the model saw: Hermes' `output` field of a terminal reply, else the whole tool message."""
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        return content
    if isinstance(value, dict) and "output" in value:
        return str(value.get("output") or "")
    return content


def refused(content: str) -> bool:
    return REFUSAL in content


def evidence_seen(texts: list[str], counted: list[int], forms: list[setup_.Form], evidence: list[str]) -> int | None:
    """The running count of counted calls at the first call whose output shows the evidence, or None."""
    running = 0
    for text, cost in zip(texts, counted, strict=True):
        running += cost
        if not cost:
            continue
        plain = setup_.normalise(text)
        if any(f.spots(plain) for f in forms) or any(record_found(e, words(text)) for e in evidence):
            return running
    return None


def session_counts(
    state_db: Path,
    per_call: list[dict[str, Any]],
    forms: list[str],
    evidence: list[str],
    view: MemoryView | None = None,
    free: int = 4,
) -> dict[str, Any]:
    """`per_call` is round 2's list (same order as the transcript's tool replies); `forms` the key's value forms
    the evidence holds; `evidence` the evidence records' texts (empty for an unanswerable key). A skill page and a
    read of the row's own guide files add no pages (Memory Bank audit DEBT-1)."""
    if view is not None:
        per_call = adjusted(per_call, view)
    outputs = [received(t) for t in tool_outputs(state_db)]
    outputs += [""] * (len(per_call) - len(outputs))
    tokens = [len(encoding().encode(t)) for t in outputs[: len(per_call)]]
    refusals = [refused(t) for t in outputs[: len(per_call)]]
    memory = [0 if r else int(c.get("memory") or 0) for c, r in zip(per_call, refusals, strict=True)]
    orientation = sum(int(c.get("orientation") or 0) for c in per_call)
    extra = max(0, orientation - free)
    counted = memory_sum = sum(memory)
    counted += extra
    big = extra
    for cost, call, n in zip(memory, per_call, tokens, strict=True):
        pages = math.ceil(n / BIG_TOKENS) if n > BIG_TOKENS else 0
        if cost:
            big += max(cost, pages)
        elif pages and call.get("tool") not in HERMES_ORIENTATION and not call.get("guide"):
            big += pages
    per_call_cost = [m + (1 if c.get("orientation") else 0) for m, c in zip(memory, per_call, strict=True)]
    seen = evidence_seen(outputs[: len(per_call)], per_call_cost, [setup_.Form.of(f) for f in forms], evidence)
    return {
        "memory": memory_sum,
        "orientation": orientation,
        "counted": counted,
        "counted_big_tokens": big,
        "refusals": sum(refusals),
        "tokens_received": sum(tokens),
        "tokens_per_call": tokens,
        "evidence_seen_at": seen,
        "big_tokens": BIG_TOKENS,
    }


def counter(bank: Any) -> Any:
    """For R3Round(counter=…): the key's forms and evidence texts from the question set."""

    def count(row: Any, qid: str, state_db: Path, result: dict[str, Any]) -> dict[str, Any]:
        slot = bank.slot(qid)
        answerable = slot.get("type") != "unanswerable"
        forms = [str(f) for f in slot.get("value_forms") or []] if answerable else []
        evidence = (
            [str(bank.records[r]["text"]) for r in slot.get("evidence") or [] if r in bank.records]
            if answerable
            else []
        )
        return session_counts(state_db, result.get("per_call") or [], forms, evidence, r3.VIEWS[row.kind])

    return count

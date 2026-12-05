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
import re
import urllib.parse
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


STRICT_RUN = 6
STRICT_FORM = 4


def record_marks(record: dict[str, Any]) -> list[str]:
    """What names one evidence record in a tool output: its id, file name, mail thread or message id, and its time to
    the minute in the two ways a CLI prints it."""
    meta = record.get("metadata") or {}
    native = meta.get("native") or {}
    names = [
        record.get("id"),
        meta.get("filename"),
        native.get("thrid"),
        native.get("message_id"),
        native.get("gmail_id"),
    ]
    marks = [str(n).casefold() for n in names if n and len(str(n)) >= 8]
    stamp = str(record.get("timestamp") or "")
    if len(stamp) >= 16:
        marks += [f"{stamp[:10]}t{stamp[11:16]}", f"{stamp[:10]} {stamp[11:16]}"]
    return marks


def runs_of(text: str, n: int = STRICT_RUN) -> set[str]:
    found = words(text).split()
    return {" ".join(found[i : i + n]) for i in range(len(found) - n + 1)}


def evidence_seen_strict(
    texts: list[str], counted: list[int], forms: list[str], records: list[dict[str, Any]]
) -> int | None:
    """The stricter "seen" (lead, 2026-12-05): a short value form matched unrelated text ("20" in 20:23, "6" in
    "Row 6"). A call counts only when its output names an evidence record (id, file name, thread or message id,
    timestamp to the minute), holds a run of 6 words of one, or holds a value form of 4+ characters standing alone."""
    patterns = [
        re.compile(rf"(?<!\w){re.escape(setup_.normalise(f))}(?!\w)")
        for f in forms
        if len(setup_.normalise(f)) >= STRICT_FORM
    ]
    marks = [m for r in records for m in record_marks(r)]
    record_runs = set().union(*(runs_of(str(r.get("text") or "")) for r in records)) if records else set()
    running = 0
    for text, cost in zip(texts, counted, strict=True):
        running += cost
        if not cost:
            continue
        low = urllib.parse.unquote(text).casefold()
        if (
            any(m in low for m in marks)
            or any(p.search(setup_.normalise(text)) for p in patterns)
            or (record_runs and not record_runs.isdisjoint(runs_of(text)))
        ):
            return running
    return None


def session_counts(
    state_db: Path,
    per_call: list[dict[str, Any]],
    forms: list[str],
    evidence: list[str],
    view: MemoryView | None = None,
    free: int = 4,
    records: list[dict[str, Any]] | None = None,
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
        "evidence_seen_strict_at": evidence_seen_strict(outputs[: len(per_call)], per_call_cost, forms, records or []),
        "big_tokens": BIG_TOKENS,
    }


def counter(bank: Any) -> Any:
    """For R3Round(counter=…): the key's forms and evidence texts from the question set."""

    def count(row: Any, qid: str, state_db: Path, result: dict[str, Any]) -> dict[str, Any]:
        slot = bank.slot(qid)
        answerable = slot.get("type") != "unanswerable"
        forms = [str(f) for f in slot.get("value_forms") or []] if answerable else []
        records = [bank.records[r] for r in slot.get("evidence") or [] if r in bank.records] if answerable else []
        evidence = [str(r["text"]) for r in records]
        return session_counts(
            state_db, result.get("per_call") or [], forms, evidence, r3.VIEWS[row.kind], records=records
        )

    return count

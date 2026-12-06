"""V1 counts per kind and account against the plan, and 1x inside 10x; V2 size in o200k tokens (DESIGN §8)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import tiktoken

from .common import config, load, result, write

SAME = ("text", "timestamp", "author", "thread", "reply_to", "kind", "sub", "account")


def v1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["V1"]
    have = Counter((r["kind"], r.get("account")) for r in data.corpus)
    plan = Counter()
    for unit in data.planned_units:
        plan[(unit["kind"], unit.get("account"))] += len(unit.get("slots") or [])
    problems = []
    for cell in sorted(set(plan) | set(have), key=str):
        want, got = plan.get(cell, 0), have.get(cell, 0)
        if abs(got - want) > rules["tolerance"] * max(want, 1):
            problems.append(f"{cell[0]}/{cell[1]}: {got} records, plan {want}")
    nested: dict[str, Any] = {"skipped": "needs both sizes"}
    if data.size == "10x" and (data.root / "corpus" / "1x" / "corpus.jsonl").exists():
        small = data.other_size("1x")
        diff = 0
        for record in small.corpus:
            big = data.records.get(record["id"])
            native = (record.get("metadata") or {}).get("native")
            if (
                big is None
                or any(big.get(k) != record.get(k) for k in SAME)
                or ((big.get("metadata") or {}).get("native") != native)
            ):
                diff += 1
                if diff <= 20:
                    problems.append(f"1x record {record['id']} missing or changed at 10x")
        nested = {"1x_records": len(small.corpus), "changed_or_missing": diff}
    kinds = Counter(r["kind"] for r in data.corpus)
    design = rules["design_counts"].get(data.size, {})
    against_design = {k: {"corpus": kinds.get(k, 0), "design": v} for k, v in design.items()}
    out = result(
        "V1",
        not problems and bool(data.corpus),
        {"tolerance": rules["tolerance"], "nesting": "every 1x record identical at 10x"},
        {
            "by_kind_account": {f"{k}/{a}": n for (k, a), n in sorted(have.items(), key=str)},
            "nested": nested,
            "against_design_table (reported)": against_design,
        },
        len(data.corpus),
        problems if data.corpus else ["empty corpus", *problems],
    )
    return write(data, out)


def v2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["V2"]
    encoding = tiktoken.get_encoding(rules["encoding"])
    total = sum(len(encoding.encode(r.get("text") or "", disallowed_special=())) for r in data.corpus)
    by_kind: Counter[str] = Counter()
    for record in data.corpus:
        by_kind[record["kind"]] += len(encoding.encode(record.get("text") or "", disallowed_special=()))
    need = rules["min_tokens"].get(data.size, 0)
    ok = total >= need
    report = "pilot: 5 % of 1x, the size floor is for the full set" if data.pilot else None
    problems = [] if ok else [f"{total:,} tokens, need {need:,}"]
    return write(
        data, result("V2", ok, need, {"tokens": total, "by_kind": dict(by_kind)}, len(data.corpus), problems, report)
    )

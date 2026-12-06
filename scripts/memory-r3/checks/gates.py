"""B1 (the BM25 gate on the written question sets) and Q1 (ledger supply) as checks (DESIGN §6.4, §4.4, §8)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions import gate, supply
from wcatbench.datasets.memory_r3.questions import sets as qsets

from .answers import question_keys
from .common import config, load, result, set_keys, write


def b1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["B1"]
    # A key built from the plan before its question is written (a held-out set after a corpus rewrite) has no text,
    # and an empty query would rank nothing and pass the gate.
    keys = [k for k in question_keys(data) if k.get("text")]
    if not keys:
        return write(data, result("B1", False, rules, None, 0, [], skipped="no written question set yet (G9)"))
    value, problems = {}, []
    by_rule: Counter[str] = Counter()
    missing = 0
    for part in qsets.names():
        mine = [k for k in set_keys(data, part) if not k.get("variant_of") and k.get("text")]
        if not mine:
            continue
        # A keys.json left from another corpus names records this corpus lacks; the gate drops them, so rank 1 would
        # fall and the set could pass on stale keys.
        lost = sum(
            1
            for k in set_keys(data, part)
            for e in [*(k.get("evidence") or []), *(k.get("traps") or [])]
            if e not in data.records
        )
        if lost:
            missing += lost
            by_rule["evidence ids in the corpus"] += 1
            problems.append(
                f"{part}: {lost} key evidence or trap ids are not in the corpus (keys from another corpus?)"
            )
        verdict = gate.evaluate(data, mine, rules)["set"]
        value[part] = {k: v for k, v in verdict.items() if k != "problems"}
        problems += [f"{part}: {p}" for p in verdict["problems"]]
        by_rule.update(verdict["failed_rules"])
    # §6.4: the set must pass at 1x and is reported at 10x.
    report = "10x: reported, the gate decides at 1x" if data.size == "10x" else None
    out = result("B1", not problems, rules, value, len(keys), problems, report)
    return write(data, out | {"problem_counts_by_rule": dict(by_rule), "missing evidence ids": missing})


def q1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    out = supply.run(size_dir, sealed_dir)
    return write(data, out | {"problem_count": len(out["problems"])})

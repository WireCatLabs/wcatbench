"""B1 (the BM25 gate on the written question sets) and Q1 (ledger supply) as checks (DESIGN §6.4, §4.4, §8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions import gate, supply

from .answers import question_keys
from .common import config, load, result, write


def b1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["B1"]
    keys = question_keys(data)
    if not keys:
        return write(data, result("B1", False, rules, None, 0, [], skipped="no question set yet (G9)"))
    value, problems = {}, []
    for part in ("dev", "heldout"):
        mine = [k for k in keys if (k["id"] in _ids(data, part)) and not k.get("variant_of")]
        if not mine:
            continue
        verdict = gate.evaluate(data, mine, rules)["set"]
        value[part] = {k: v for k, v in verdict.items() if k != "problems"}
        problems += [f"{part}: {p}" for p in verdict["problems"]]
    # §6.4: the set must pass at 1x and is reported at 10x.
    report = "10x: reported, the gate decides at 1x" if data.size == "10x" else None
    return write(data, result("B1", not problems, rules, value, len(keys), problems, report))


def _ids(data: Any, part: str) -> set[str]:
    path = data.root / "questions" / "dev" / "keys.json" if part == "dev" else data.sealed / "heldout" / "keys.json"
    return {k["id"] for k in json.loads(path.read_text())} if path.exists() else set()


def q1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    out = supply.run(size_dir, sealed_dir)
    return write(data, out | {"problem_count": len(out["problems"])})

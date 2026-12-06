"""Q1, the ledger supply check (DESIGN §4.4): enough key-eligible facts with a statement in each kind, shape and
document chain, before any question is written. It reads the ledger and the unit specs only, so the generator runs it
at G3 (before the write) and the checks run it again on the written data.

    from wcatbench.datasets.memory_r3.questions.supply import supply_table, run
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions.data import VALUE_ROLES, Round, supply_row

CONFIG = Path(__file__).resolve().parents[5] / "configs" / "rounds" / "memory-r3-checks.json"


def config() -> dict[str, Any]:
    return dict(json.loads(CONFIG.read_text())["Q1"])


def supply_table(
    ledger: list[dict[str, Any]], specs: list[dict[str, Any]], size: str = "1x", rules: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Counts per §4.4 row against its minimum. A fact counts once per row it has a value statement in, at the
    size; background and non-eligible facts never count."""
    rules = rules or config()
    units = {u["unit"]: u for u in specs if size in (u.get("sizes") or [size])}
    rows: Counter[str] = Counter()
    shapes: Counter[str] = Counter()
    chains: dict[str, set[str]] = defaultdict(set)
    multi = eligible = 0
    for fact in ledger:
        if not fact.get("key_eligible") or fact.get("partition") == "background":
            continue
        statements = [
            s for s in fact.get("statements") or [] if s.get("unit") in units and s.get("role", "states") in VALUE_ROLES
        ]
        if not statements:
            continue
        eligible += 1
        shapes[str(fact.get("shape"))] += 1
        multi += len({(s["unit"], s.get("slot")) for s in fact.get("statements") or []}) >= 2
        found: set[str] = set()
        for statement in statements:
            unit = units[statement["unit"]]
            found.update(supply_row(unit))
            if fact.get("shape") == "version" and unit.get("kind") == "document":
                # A version chain is one document unit whose slots are the versions (memory_r3/specs.py).
                chains[str(unit["unit"])].add(fact["fact"])
        rows.update(found)
    problems = [
        f"{row}: {rows.get(row, 0)} key-eligible facts, need {need}"
        for row, need in rules["rows"].items()
        if rows.get(row, 0) < need
    ]
    problems += [
        f"shape {shape}: {shapes.get(shape, 0)}, need {need}"
        for shape, need in rules["shapes"].items()
        if shapes.get(shape, 0) < need
    ]
    if shapes.get("version") and len(chains) < rules["min_version_chains"]:
        problems.append(f"version facts sit in {len(chains)} chains, need {rules['min_version_chains']}")
    crowded = {c: len(f) for c, f in chains.items() if len(f) > rules["max_keys_per_chain"]}
    problems += [f"chain {c}: {n} version facts, at most {rules['max_keys_per_chain']}" for c, n in crowded.items()]
    return {
        "id": "Q1",
        "pass": not problems,
        "threshold": {
            "rows": rules["rows"],
            "shapes": rules["shapes"],
            "min_version_chains": rules["min_version_chains"],
        },
        "value": {
            "rows": dict(rows),
            "shapes": dict(shapes),
            "version_chains": len(chains),
            "multi_record_share": round(multi / eligible, 3) if eligible else 0.0,
        },
        "n": eligible,
        "problems": problems,
    }


def run(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = Round.load(size_dir, sealed_dir)
    if "ledger" in data.missing or "specs" in data.missing:
        return {"id": "Q1", "pass": False, "threshold": None, "value": None, "n": 0, "problems": ["no ledger or specs"]}  # nosec B105
    specs = data.planned_units if data.pilot else data.specs
    out = supply_table(data.ledger, specs, data.size)
    if data.pilot:
        # The pilot holds 5 % of the specs: the §4.4 minimums are for the whole 1x, so the pilot only reports.
        out |= {"report_only": "pilot: §4.4 minimums apply to the full 1x", "pass": True}  # nosec B105
    return out

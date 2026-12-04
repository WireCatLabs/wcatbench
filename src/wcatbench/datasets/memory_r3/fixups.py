"""Fixes applied to a sealed plan whose LLM-written records exist already (full 1x, round 17, G8): rerunning G3 would
move fact ids and values under the written text, so these change only script-written units, closed-world facts and
values no written record holds.

- script_mix: evenmix (automated mail and payments, GV-1 and R4) on the sealed units, then closed-world facts again.
- cap_counts: A4, background counts over 100,000 or outside their own range, redrawn where no 1x record holds them.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3 import SEED, evenmix, write_sealed
from wcatbench.datasets.memory_r3 import world as world_mod
from wcatbench.datasets.memory_r3.ledger import Ledger

COUNT_MAX = 100_000


def load(sealed: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    specs = [json.loads(line) for line in (sealed / "specs.jsonl").read_text().splitlines()]
    facts = [json.loads(line) for line in (sealed / "ledger.jsonl").read_text().splitlines()]
    return specs, facts


def save(sealed: Path, specs: list[dict[str, Any]], facts: list[dict[str, Any]]) -> None:
    write_sealed(sealed / "specs.jsonl", "".join(json.dumps(u, ensure_ascii=False) + "\n" for u in specs))
    write_sealed(sealed / "ledger.jsonl", "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in facts))


def script_mix(data: Path, seed: int = SEED) -> dict[str, Any]:
    sealed = data / "sealed"
    specs, facts = load(sealed)
    open_facts = [f for f in facts if f["shape"] != "closed_world"]
    if any(f["shape"] != "closed_world" for f in facts[len(open_facts) :]):
        raise SystemExit("closed-world facts are not the last ones: their ids would move")
    led = Ledger(world_mod.load(data / "world"), specs, seed)
    led.facts = open_facts
    before = {u["unit"]: json.dumps(u, sort_keys=True) for u in specs if not script_kind(u)}
    mix = evenmix.run(led)
    closed = led.closed_world()
    moved = [u["unit"] for u in specs if not script_kind(u) and json.dumps(u, sort_keys=True) != before[u["unit"]]]
    if moved:
        raise SystemExit(f"evenmix changed LLM-written units: {moved[:5]}")
    from wcatbench.datasets.memory_r3.specs import author_ids

    author_ids([u for u in specs if script_kind(u)], led.world, seed)
    save(sealed, specs, led.facts)
    write_sealed(sealed / "closed-world.json", json.dumps(closed, indent=2))
    return {"mix": mix, "closed_world": sum(1 for f in led.facts if f["shape"] == "closed_world")}


# A1 on d4cfe590, sorted by the lead 2026-12-05: records that state a key's value but were never tagged with it.
A1_TAGS = (
    ("3ac3c44c2a", "f0439"),
    ("a0d70a1022", "f0439"),
    ("cfbff18146", "f0613"),
    ("2d937426bd", "f0885"),
    ("422d784f57", "f0892"),
    ("f1a56ee13b", "f0892"),
    ("79f55d47be", "f0892"),
    ("be97093bbb", "f0892"),
    ("3e1cdbe737", "f1053"),
    ("5d93b9c2fc", "f0985"),
    ("b2e808a483", "f1012"),
    ("32151de301", "f0811"),
)
# A1 on d4cfe590: the evidence record lacks the value and no record of the unit holds it; no question may ask them.
NOT_KEY = (
    "f0266", "f0450", "f0500", "f0608", "f0666", "f0703", "f0842", "f0934",
    "f0995", "f0996", "f0997", "f1040", "f1044", "f1045", "f1109",
)  # fmt: skip


def a1_tags(data: Path) -> int:
    lines = [json.dumps({"record": r, "fact": f, "role": "states", "found": "a1"}) + "\n" for r, f in A1_TAGS]
    write_sealed(data / "sealed" / "extra-tags.jsonl", "".join(lines))
    return len(lines)


def not_key(data: Path, facts_out: tuple[str, ...] = NOT_KEY) -> list[str]:
    sealed = data / "sealed"
    specs, facts = load(sealed)
    changed = []
    for fact in facts:
        if fact["fact"] in facts_out and fact.get("key_eligible"):
            fact["key_eligible"] = False
            changed.append(fact["fact"])
    save(sealed, specs, facts)
    return changed


def script_kind(unit: dict[str, Any]) -> bool:
    return unit["kind"] in ("payment", "call") or (unit["kind"] == "mail" and unit.get("mail_type") == "auto")


def cap_counts(data: Path, batches: Path, seed: int = SEED) -> dict[str, Any]:
    """A count no written record holds is redrawn in its capped range. A written one (a reference or log number, as
    "logged 118720") gets a 5-digit number in the ledger and in its G6 batch text alike. A background amount outside
    its own range (G3 rounding) gets its range widened: the text says the amount, not the range."""
    sealed = data / "sealed"
    specs, facts = load(sealed)
    draw = random.Random(f"{seed}:a4")  # noqa: S311  # nosec B311
    files = {p: p.read_text() for p in sorted(batches.glob("g6-*.json"))}
    fixed, rewritten, widened = [], [], []
    for fact in facts:
        value = fact["value"]
        if fact["shape"] != "background" or value["type"] not in ("count", "money") or not value.get("range"):
            continue
        low, high = value["range"]
        if value["type"] == "money":
            if not low <= value["v"] <= high:
                value["range"] = [min(low, value["v"]), max(high, value["v"])]
                widened.append(fact["fact"])
            continue
        if low <= value["v"] <= min(high, COUNT_MAX):
            continue
        units = {st["unit"] for st in fact["statements"]}
        token = re.compile(rf"(?<!\d)(?<!\d,)(?:{value['v']}|{value['v']:,})(?!\d|,\d)")
        holders = [p for p, text in files.items() if token.search(text) and any(f'"{u}"' in text for u in units)]
        if holders:
            value["v"], value["range"] = draw.randint(10_000, 99_999), [10_000, 99_999]
            for path in holders:
                files[path] = token.sub(str(value["v"]), files[path])
                path.write_text(files[path])
            rewritten.append(fact["fact"])
            continue
        high = min(high, COUNT_MAX)
        low, high = (8, 400) if low > high else (low, high)
        value["range"] = [low, high]
        value["v"] = draw.randint(int(low), int(high))
        fixed.append(fact["fact"])
    save(sealed, specs, facts)
    return {"redrawn": fixed, "text_replaced": rewritten, "range_widened": widened}

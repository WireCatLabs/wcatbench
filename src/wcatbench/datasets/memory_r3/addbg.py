"""Added background units for the written 1x corpus (G8, 2026-12-04): GV-3 found transcripts 75 % evidence and
topics only evidence held (WhatsApp cancellations, document fees, Slack invoices, the Brindle mail storyline,
customer-survey transcripts, Slack corrections). Planned 10x-only units of the same chats are promoted to 1x and their
background facts take the missing topic, so only new records are written: no 1x unit, no key fact and no key value
changes. Units are marked `added` so G6 writes only them (write.selected)."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.pregate import group_of

ADDED = "g8-r17"
# (group, topic lines with {x}, things, value type, money range) per evidence-only topic of the G8 diagnosis.
TOPICS: dict[str, tuple[str, str, tuple[str, ...], str, tuple[int, int]]] = {
    "cancel": (
        "message.whatsapp",
        "the {x} is cancelled",
        ("Thursday swim lesson", "book club this month", "school disco", "Saturday run meet-up", "piano lesson"),
        "text",
        (0, 0),
    ),
    "fee": (
        "document",
        "the {x} fee",
        ("room hire", "late booking", "membership", "admin", "course", "venue"),
        "money",
        (40, 6000),
    ),
    "invoice": (
        "message.slack",
        "the {x} invoice",
        ("catering", "printing", "venue", "software licence", "courier", "design agency"),
        "money",
        (90, 9000),
    ),
    "brindle": (
        "mail.human",
        "Brindle Analytics {x}",
        ("quarterly check-in", "new account manager", "dashboard training", "usage report", "office move"),
        "date",
        (0, 0),
    ),
    "survey": (
        "transcript",
        "the customer survey {x}",
        ("response count", "reminder emails", "free-text answers", "question order", "pilot group"),
        "count",
        (8, 400),
    ),
}


def rank(uid: str) -> str:
    return hashlib.sha256(f"{ADDED}:{uid}".encode()).hexdigest()


def plan(data: Path, needs: dict[str, int], seed: int = 17) -> dict[str, Any]:
    """`needs`: units to add per group ("transcript": 35) and per topic ("cancel": 9, "slack_corrections": 10)."""
    sealed = data / "sealed"
    specs = [json.loads(line) for line in (sealed / "specs.jsonl").read_text().splitlines()]
    facts = [json.loads(line) for line in (sealed / "ledger.jsonl").read_text().splitlines()]
    by_id = {f["fact"]: f for f in facts}
    draw = random.Random(f"{seed}:{ADDED}")  # noqa: S311  # nosec B311
    pool: dict[str, list[dict[str, Any]]] = {}
    for spec in sorted(specs, key=lambda s: rank(s["unit"])):
        if spec.get("sizes") == ["10x"] and not spec.get("added"):
            pool.setdefault(group_of(spec), []).append(spec)
    added: list[str] = []

    def take(group: str) -> dict[str, Any] | None:
        for spec in pool.get(group, []):
            bg = [e for s in spec["slots"] for e in s["facts"] if e["role"] == "background" and e["fact"] in by_id]
            if not spec.get("added") and bg:
                spec["added"], spec["sizes"] = ADDED, ["1x", "10x"]
                added.append(spec["unit"])
                return spec
        return None

    shortfall: dict[str, int] = {}
    for topic, (group, line, things, vtype, (low, high)) in TOPICS.items():
        for n in range(needs.get(topic, 0)):
            spec = take(group)
            if spec is None:
                shortfall[topic] = needs[topic] - n
                break
            entry = next(e for s in spec["slots"] for e in s["facts"] if e["role"] == "background")
            fact = by_id[entry["fact"]]
            about = line.format(x=draw.choice(things))
            fact["about"] = about
            if vtype == "text":
                fact["value"] = {"type": "text", "v": about}
            elif vtype == "money":
                fact["value"] = {"type": "money", "v": float(round(draw.uniform(low, high))), "currency": "GBP",
                                 "range": [low, high]}  # fmt: skip
            elif vtype == "count":
                fact["value"] = {"type": "count", "v": draw.randint(low, high), "range": [low, high]}
            for st in fact["statements"]:
                st["wording_hint"] = about
    for n in range(needs.get("slack_corrections", 0)):
        spec = take("message.slack")
        if spec is None:
            shortfall["slack_corrections"] = needs["slack_corrections"] - n
            break
        entry = next(e for s in spec["slots"] for e in s["facts"] if e["role"] == "background")
        if by_id[entry["fact"]]["value"]["type"] != "text":
            entry["say"] = "corrects"
    for group, count in needs.items():
        if group in TOPICS or group == "slack_corrections":
            continue
        for n in range(count):
            if take(group) is None:
                shortfall[group] = count - n
                break
    (sealed / "specs.jsonl").write_text("".join(json.dumps(s) + "\n" for s in specs))
    (sealed / "ledger.jsonl").write_text("".join(json.dumps(f) + "\n" for f in facts))
    by_group: dict[str, int] = {}
    for spec in specs:
        if spec.get("added") == ADDED:
            by_group[group_of(spec)] = by_group.get(group_of(spec), 0) + 1
    return {"added": len(added), "by_group": by_group, "shortfall": shortfall}

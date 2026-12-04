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


# Wave 2 (G8 GV-1 diagnosis, checks/1x/G8-diagnosis-gv1.md): the genre and the matters evidence of a kind had and
# background lacked. Units get a matter (arc) as background_only units do in G3, its keys as `forbid`, background lines
# from that matter, and the genre line.
GENRES = {
    "document": "a decision or proposal paper on this matter: the options, what is confirmed, what to retain, a final "
    "recommendation",
    "task": "a plan task for this matter, 70-90 words: what, why, the steps while it runs",
    "note": "the owner's own working notes on this matter (money, dates, who does what), not chores",
    "calendar": "the title names the day or date and the step, like 'Sat 7th: final fitting' or 'Mon - cover call'",
    "message.slack": "a short thread; the owner states the facts plainly ('the room is 12 people', 'X is Y')",
    "message.whatsapp": "a short thread; the owner states the facts plainly ('the swim slot is Thursday', 'X is Y')",
}
OWNER_SHARE = 0.45


def load_arcs(data: Path) -> dict[str, dict[str, Any]]:
    arcs: dict[str, dict[str, Any]] = {}
    for path in sorted((data / "world" / "arcs").glob("*.json")):
        raw = json.loads(path.read_text())
        for arc in raw if isinstance(raw, list) else raw.get("arcs", []):
            arcs[arc["id"]] = arc
    return arcs


def wave2(data: Path, needs: dict[str, int], seed: int = 17) -> dict[str, Any]:
    """Promote 10x-only units of each group to 1x as background-only units on a matter, in the genre of evidence."""
    sealed = data / "sealed"
    specs = [json.loads(line) for line in (sealed / "specs.jsonl").read_text().splitlines()]
    facts = [json.loads(line) for line in (sealed / "ledger.jsonl").read_text().splitlines()]
    by_id = {f["fact"]: f for f in facts}
    arcs = load_arcs(data)
    draw = random.Random(f"{seed}:{ADDED}:wave2")  # noqa: S311  # nosec B311
    keys: dict[str, set[str]] = {}
    key_texts: dict[str, set[str]] = {}
    for f in facts:
        if f["shape"] in ("background", "closed_world") or not f.get("arc"):
            continue
        keys.setdefault(f["arc"], set()).add(f"{f['subject']}.{f['attribute']}")
        if isinstance(f["value"].get("v"), str) and len(f["value"]["v"]) > 3:
            key_texts.setdefault(f["arc"], set()).add(f["value"]["v"].lower())
    by_container: dict[str, list[str]] = {}
    for arc in arcs.values():
        for cid in arc.get("containers") or []:
            by_container.setdefault(cid, []).append(arc["id"])
    taken: dict[str, int] = {}
    shortfall: dict[str, int] = {}
    for spec in sorted(specs, key=lambda s: rank(s["unit"])):
        group = group_of(spec)
        if spec.get("sizes") != ["10x"] or spec.get("added") or taken.get(group, 0) >= needs.get(group, 0):
            continue
        bg = [e for s in spec["slots"] for e in s["facts"] if e["role"] == "background" and e["fact"] in by_id]
        options = (
            by_container.get(spec["container"])
            or spec.get("near_arcs")
            or [a["id"] for a in arcs.values() if a.get("domain") == spec.get("domain")]
        )
        if not bg or not options:
            continue
        arc_id = draw.choice(sorted(options))
        lines = [
            t
            for t in arcs[arc_id].get("background") or []
            if not any(v in t.lower() for v in key_texts.get(arc_id, set()))
        ]
        spec |= {"added": f"{ADDED}-w2", "sizes": ["1x", "10x"], "arc": arc_id, "background_only": True}
        spec["genre"] = GENRES[group]
        spec["forbid"] = sorted(keys.get(arc_id, set()))
        for slot in spec["slots"]:
            for entry in slot["facts"]:
                if entry["role"] != "background" or entry["fact"] not in by_id:
                    continue
                fact = by_id[entry["fact"]]
                if lines:
                    fact["about"] = draw.choice(lines)
                    if fact["value"]["type"] == "text":
                        fact["value"]["v"] = fact["about"]
                fact["arc"] = arc_id
                if group.startswith("message.") and draw.random() < OWNER_SHARE:
                    slot["author"] = "owner"
                    for st in fact["statements"]:
                        st["speaker"] = "owner"
        if group == "task":
            for slot in spec["slots"]:
                slot["len"] = max(int(slot.get("len", 0)), 480)
            spec["length"] = {"tokens": int(sum(s.get("len", 0) for s in spec["slots"]) / 4)}
        taken[group] = taken.get(group, 0) + 1
    for group, count in needs.items():
        if taken.get(group, 0) < count:
            shortfall[group] = count - taken.get(group, 0)
    (sealed / "specs.jsonl").write_text("".join(json.dumps(s) + "\n" for s in specs))
    (sealed / "ledger.jsonl").write_text("".join(json.dumps(f) + "\n" for f in facts))
    return {"added": sum(taken.values()), "by_group": taken, "shortfall": shortfall}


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

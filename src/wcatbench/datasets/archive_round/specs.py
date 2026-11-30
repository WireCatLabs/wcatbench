"""Expand the plan into thread specs: one spec per chat-day, mail thread, event, call, meeting, document, note, task
or payment. Evidence and traps sit inside ordinary specs of their chat or thread, so they share the shape of noise.

A spec says who takes part, when, about what, how many records and how long, and for a planted record the fact it
must state. The script draws the date, the time, the size and the people; the topic comes from the plan. Noise is
over-provisioned by about 4 % so the export can trim to the exact count per kind without dropping a planted record.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import COUNTS, MAIL_HUMAN_SHARE, MESSENGER, world

RECENT = date(2025, 11, 16)
SPARE = 1.04
MENTION_SHARE = 0.35

# Median characters per record (design 4.2; the owner's medians where measured, else the design's assumptions).
LENGTH = {
    "tg_group": 45,
    "tg_dialog": 35,
    "whatsapp": 35,
    "max": 40,
    "tg_channel": 700,
    "human": 600,
    "auto": 1300,
    "calendar": 150,
    "transcript": 2200,
    "video": 6000,
    "document": 6000,
    "note": 2000,
    "task": 500,
    "payment": 80,
    "call": 0,
}

# Records per spec: (low, high, typical).
SIZE = {
    "tg_group": (2, 30, 10),
    "tg_dialog": (2, 16, 6),
    "whatsapp": (2, 8, 4),
    "max": (2, 8, 4),
    "tg_channel": (1, 1, 1),
    "human": (1, 5, 2),
}


class Draw:
    def __init__(self, seed: int) -> None:
        self.recent = 0.9
        self.rng = random.Random(seed)  # noqa: S311  # nosec B311  # data generation, not security

    def day(self, work: bool = True) -> date:
        while True:
            if self.rng.random() < self.recent:
                start, end = RECENT, world.END
            else:
                start, end = world.START, RECENT - timedelta(days=1)
            value = start + timedelta(days=self.rng.randrange((end - start).days + 1))
            weekend = value.weekday() >= 5
            if not work or not weekend or self.rng.random() < 0.12:
                return value

    def time(self, work: bool = True) -> str:
        hour = self.rng.choice(
            [9, 10, 10, 11, 11, 12, 13, 14, 14, 15, 15, 16, 16, 17, 18, 19]
            if work
            else [8, 9, 12, 18, 19, 20, 20, 21, 21, 22]
        )
        return f"{hour:02d}:{self.rng.randrange(60):02d}"

    def size(self, sub: str) -> int:
        low, high, typical = SIZE[sub]
        if low == high:
            return low
        value = round(self.rng.expovariate(1 / typical)) + low
        return max(low, min(high, value))


def people_index(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["key"]: p for p in plan["people"]} | {"owner": plan["owner"]}


def chat_sub(chat: dict[str, Any]) -> str:
    if chat["app"] == "whatsapp":
        return "whatsapp"
    if chat["app"] == "max":
        return "max"
    return {"group": "tg_group", "channel": "tg_channel", "dialog": "tg_dialog"}[chat["type"]]


def spec(kind: str, sub: str, when: date, start: str, **rest: Any) -> dict[str, Any]:
    return {"kind": kind, "sub": sub, "date": when.isoformat(), "start": start, "plants": [], **rest}


def planted(keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every evidence and trap record of the key bank, with a plant id the writer echoes back."""
    rows = []
    for key in keys:
        for role in ("evidence", "traps"):
            for n, record in enumerate(key.get(role) or []):
                rows.append(
                    record
                    | {
                        "key": key["id"],
                        "role": "evidence" if role == "evidence" else "trap",
                        "plant": f"{key['id']}-{role[0]}{n + 1}",
                    }
                )
    return rows


def build_specs(plan: dict[str, Any], keys: list[dict[str, Any]], size: str, seed: int) -> list[dict[str, Any]]:
    draw = Draw(seed)
    rng = draw.rng
    people = people_index(plan)
    chats = {c["key"]: c for c in plan["chats"]}
    projects = {p["key"]: p for p in plan["projects"]}
    out: list[dict[str, Any]] = []
    by_place: dict[tuple[str, str], dict[str, Any]] = {}
    aggregated = {k["entity"] for k in keys if k["type"] == "aggregation"}

    for row in planted(keys):
        kind, when = row["kind"], date.fromisoformat(row["date"][:10])
        plant = {k: row[k] for k in ("plant", "role", "states", "author", "time")} | {"amount": row.get("amount")}
        if kind == "message":
            chat = chats[row["where"]]
            place = (chat["key"], when.isoformat())
            if place not in by_place:
                sub = chat_sub(chat)
                by_place[place] = spec(
                    "message",
                    sub,
                    when,
                    row.get("time") or draw.time(),
                    where=chat["key"],
                    people=chat["members"],
                    n=draw.size(sub),
                    topic=rng.choice(chat["topics"]),
                    mention=chat.get("project"),
                )
                out.append(by_place[place])
            target = by_place[place]
            # A planted fact may take 2-3 short messages, said inside ordinary chatter.
            target["n"] = max(target["n"], 3 * len(target["plants"]) + 2 if target["sub"] != "tg_channel" else 1)
            target["plants"].append(plant)
            if row.get("time") and row["time"] < target["start"]:
                target["start"] = row["time"]
            continue
        people_here = sorted({*row.get("people", []), row["author"]} & set(people)) or ["owner"]
        if kind == "mail":
            sub = "auto" if row["author"] not in people else "human"
            out.append(
                spec(
                    "mail",
                    sub,
                    when,
                    row.get("time") or draw.time(),
                    where=row["where"],
                    people=people_here,
                    n=1 if sub == "auto" else max(1, draw.size("human")),
                    topic=row["where"],
                    sender=row["author"],
                    plants=[plant],
                )
            )
        else:
            out.append(
                spec(
                    kind,
                    kind,
                    when,
                    row.get("time") or draw.time(),
                    where=row["where"],
                    people=people_here,
                    n=1,
                    topic=row["where"],
                    plants=[plant],
                )
            )

    counts = COUNTS[size]
    # Planted threads follow the plan's dates, about 30 % of them old; noise makes up the difference so the whole
    # archive has 90 % of its records in the last 12 months (design 4.2).
    planted_total = sum(item["n"] for item in out)
    planted_recent = sum(item["n"] for item in out if date.fromisoformat(item["date"]) >= RECENT)
    noise_total = sum(counts.values()) * SPARE - planted_total
    draw.recent = min(0.99, max(0.5, (0.9 * sum(counts.values()) * SPARE - planted_recent) / noise_total))
    have: dict[str, int] = defaultdict(int)
    for item in out:
        have[item["sub"] if item["kind"] == "message" else item["kind"]] += item["n"]
    mail_have = {
        "human": sum(i["n"] for i in out if i["kind"] == "mail" and i["sub"] == "human"),
        "auto": sum(i["n"] for i in out if i["kind"] == "mail" and i["sub"] == "auto"),
    }

    def mention(project: str | None) -> str | None:
        if project:
            return project
        return rng.choice(list(projects)) if rng.random() < MENTION_SHARE else None

    for sub, want in MESSENGER.items():
        pool = [c for c in chats.values() if chat_sub(c) == sub]
        if not pool:
            continue
        total = have[sub]
        while total < want * SPARE:
            chat = rng.choice(pool)
            work = str(chat.get("kind", "")).startswith("work") or (
                "kind" not in chat and chat["app"] == "telegram" and chat.get("project") is not None
            )
            n = draw.size(sub)
            when = draw.day(work)
            out.append(
                spec(
                    "message",
                    sub,
                    when,
                    draw.time(work),
                    where=chat["key"],
                    people=chat["members"],
                    n=n,
                    topic=rng.choice(chat["topics"]),
                    mention=chat.get("project") if work else None,
                )
            )
            total += n

    work_people = [k for k, p in people.items() if p.get("group") in ("core", "work")]
    side_people = [k for k, p in people.items() if p.get("group") == "side"]
    human_want = round(counts["mail"] * MAIL_HUMAN_SHARE)
    total = mail_have["human"]
    while total < human_want * SPARE:
        side = rng.random() < 0.2
        other = rng.sample(side_people if side else work_people, k=rng.choice([1, 1, 1, 2, 3]))
        n = draw.size("human")
        project = None if side else mention(None)
        topic = (
            rng.choice(plan["side_topics"])
            if side
            else rng.choice(projects[project]["aliases"] + [projects[project]["summary"]])
            if project
            else "работа"
        )
        out.append(
            spec(
                "mail",
                "human",
                draw.day(not side),
                draw.time(),
                where="",
                people=["owner", *other],
                n=n,
                topic=topic,
                sender=rng.choice(["owner", other[0]]),
                mention=project,
            )
        )
        total += n
    total = mail_have["auto"]
    while total < (counts["mail"] - human_want) * SPARE:
        sender = rng.choice(plan["mail_auto"])
        out.append(
            spec(
                "mail",
                "auto",
                draw.day(False),
                draw.time(),
                where=sender["key"],
                people=["owner"],
                n=1,
                topic=rng.choice(sender["topics"]),
                sender=sender["key"],
            )
        )
        total += 1

    for kind in ("calendar", "call", "transcript", "video", "document", "note", "task", "payment"):
        total = have[kind]
        while total < counts[kind] * SPARE:
            work = rng.random() < (0.5 if kind in ("payment", "note") else 0.85)
            pool = work_people if work else side_people
            other = rng.sample(pool, k=1 if kind in ("call", "transcript", "payment") else rng.choice([1, 2, 3, 4]))
            if kind == "payment":
                other = [p for p in other if p not in aggregated] or [
                    rng.choice([p for p in pool if p not in aggregated])
                ]
            project = mention(None) if work else None
            topic = (
                (rng.choice(projects[project]["aliases"]) + ": " + projects[project]["summary"])
                if project
                else (
                    rng.choice(plan["side_topics"])
                    if not work
                    else rng.choice(rng.choice(list(chats.values()))["topics"])
                )
            )
            out.append(
                spec(
                    kind,
                    kind,
                    draw.day(work),
                    draw.time(work),
                    where="",
                    people=["owner", *other],
                    n=1,
                    topic=topic,
                    mention=project,
                )
            )
            total += 1
    rng.shuffle(out)
    for n, item in enumerate(out):
        item["id"] = f"t{n + 1:05d}"
        item["length"] = LENGTH[item["sub"]]
    return out


def build(world_dir: Path, out: Path, size: str, seed: int) -> list[dict[str, Any]]:
    plan, _story, keys = world.load(world_dir)
    specs = build_specs(plan, keys, size, seed)
    out.mkdir(parents=True, exist_ok=True)
    (out / "specs.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in specs))
    counts: dict[str, int] = defaultdict(int)
    for item in specs:
        counts[item["kind"]] += item["n"]
    print(json.dumps({"specs": len(specs), "records": dict(counts)}, ensure_ascii=False))  # noqa: T201
    return specs

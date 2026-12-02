"""Expand the world into thread specs: one spec per chat-day, mail thread, event, call, meeting, document, note, task
or payment (design 14, Amendment A1).

Every spec is drawn the same way: who takes part, when, about what, how many records and how long. No spec knows
whether it will hold a key: the event ledger is laid over the specs afterwards, and keys are picked after the write.
Days and hours come from the owner's style profile (aggregates only), per chat type. Noise is over-provisioned by
about 4 % so the export can trim to the exact count per kind.
"""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import COUNTS, MAIL_HUMAN_SHARE, messenger, world

RECENT = date(2025, 11, 16)
SPARE = 1.04
MENTION_SHARE = 0.75
# The owner's style profile: shares, quartiles, hours and weekdays of his real chats and mail, numbers only. It is read
# where it lies and never copied into the repository or the data.
PROFILE = Path("/home/leemour/.cache/wcat-bench2/private/style-profile.json")

LARGE_GROUP = {
    "key": "lg_padel_moscow",
    "title": "Падел Москва: найти игру",
    "app": "telegram",
    "type": "group",
    "kind": "large_group",
    "project": None,
    "bot": "Бот «Корт-Бронь»",
    "topics": [
        "ищем четвёртого на вечер",
        "свободные корты на выходные",
        "какую ракетку взять новичку",
        "турниры и лиги",
        "тренеры и групповые занятия",
        "травмы, локоть и колени",
        "продам ракетку",
        "правила: сетка, стекло, подача",
        "цены на корты зимой",
        "кто едет на турнир",
        "мячи: какие живут дольше",
        "парковка у клубов",
        "открытие нового клуба",
        "шутки и мемы про падел",
        "поиск партнёра по уровню",
    ],
}

# Median characters per record (design 4.2; the owner's profile medians for chats).
LENGTH = {
    "tg_group": 60,
    "tg_dialog": 55,
    "whatsapp": 60,
    "max": 60,
    "tg_large": 130,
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

# Written records per spec: (low, high, typical). The export adds media, link-only and forwarded entries on top.
SIZE = {
    "tg_group": (2, 24, 6),
    "tg_dialog": (2, 12, 5),
    "whatsapp": (2, 8, 4),
    "max": (2, 8, 4),
    "tg_large": (4, 30, 10),
    "tg_channel": (1, 1, 1),
    "human": (1, 5, 2),
}

# Share of messages over 350 characters (the profile's p90 is about 380 in 1-1 and small groups, 966 in large ones).
LONG_SHARE = {"tg_dialog": 0.10, "tg_group": 0.11, "whatsapp": 0.08, "max": 0.08, "tg_large": 0.25}
# Share of the large group in the Telegram group messages: the profile's large type dominates the owner's Telegram.
LARGE_SHARE = 0.25

# Which profile row drives the days and hours of each spec family.
PROFILE_ROW = {
    "tg_dialog": "1-1 scope unset",
    "tg_group": "group scope unset",
    "whatsapp": "group scope unset",
    "max": "group scope unset",
    "tg_large": "large group or channel",
    "tg_channel": "large group or channel",
    "human": "mail human",
    "auto": "mail automated",
}


def load_profile(path: Path | None = None) -> dict[str, Any]:
    path = path or PROFILE
    return json.loads(path.read_text()) if path.exists() else {"types": {}}


def chat_style(profile: dict[str, Any], row: str) -> dict[str, Any]:
    return dict(profile.get("types", {}).get(row) or {})


def monday_first(sun_first: list[float]) -> list[float]:
    """The profile lists weekdays from Sunday; Python's weekday() counts from Monday."""
    return [sun_first[(i + 1) % 7] for i in range(7)]


class Draw:
    """Dates and clock times. Chats and mail take the owner's hour and weekday shares per type (read as the local day
    rhythm: the profile is in CET, the fictional world in Moscow time). Other kinds keep work hours."""

    def __init__(self, seed: int, profile: dict[str, Any] | None = None) -> None:
        self.recent = 0.9
        self.seed = seed
        self.rng = random.Random(seed)  # noqa: S311  # nosec B311  # data generation, not security
        self.profile = profile or {"types": {}}

    def weights(self, sub: str) -> tuple[list[float] | None, list[float] | None]:
        row = chat_style(self.profile, PROFILE_ROW.get(sub, ""))
        hours = row.get("hours") if isinstance(row.get("hours"), list) else None
        days = row.get("weekdays_sun_first") if isinstance(row.get("weekdays_sun_first"), list) else None
        return hours, monday_first(days) if days else None

    def day(self, work: bool = True, sub: str = "") -> date:
        _, days = self.weights(sub)
        top = max(days) if days else 1.0
        while True:
            if self.rng.random() < self.recent:
                start, end = RECENT, world.END
            else:
                start, end = world.START, RECENT - timedelta(days=1)
            value = start + timedelta(days=self.rng.randrange((end - start).days + 1))
            if days:
                if self.rng.random() < days[value.weekday()] / top:
                    return value
                continue
            if not work or value.weekday() < 5 or self.rng.random() < 0.35:
                return value

    def time(self, work: bool = True, sub: str = "") -> str:
        hours, _ = self.weights(sub)
        if hours:
            hour = self.rng.choices(range(24), weights=hours)[0]
        else:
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

    def long(self, sub: str, n: int) -> int:
        share = LONG_SHARE.get(sub, 0.0)
        return sum(self.rng.random() < share for _ in range(n))


def people_index(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["key"]: p for p in plan["people"]} | {"owner": plan["owner"]}


def extend(plan: dict[str, Any]) -> dict[str, Any]:
    """The world of the A1 write: the 2026-11-30 plan plus one large group with many authors and a service bot."""
    if any(c["key"] == LARGE_GROUP["key"] for c in plan["chats"]):
        return plan
    padel = {"padel_group", "padel_league"}
    members = [p["key"] for p in plan["people"] if p.get("group") == "side" or padel & set(p.get("projects") or [])]
    work = [p["key"] for p in plan["people"] if p.get("group") == "work" and p["key"] not in members]
    members += random.Random(7).sample(work, k=min(10, len(work)))  # noqa: S311  # nosec B311
    return plan | {"chats": [*plan["chats"], LARGE_GROUP | {"members": ["owner", *members]}]}


def chat_sub(chat: dict[str, Any]) -> str:
    if chat["app"] == "whatsapp":
        return "whatsapp"
    if chat["app"] == "max":
        return "max"
    if chat.get("kind") == "large_group":
        return "tg_large"
    return {"group": "tg_group", "channel": "tg_channel", "dialog": "tg_dialog"}[chat["type"]]


def bucket_of(sub: str) -> str:
    """The large group counts as a Telegram group in the design's kind table."""
    return "tg_group" if sub == "tg_large" else sub


def spec(kind: str, sub: str, when: date, start: str, **rest: Any) -> dict[str, Any]:
    return {"kind": kind, "sub": sub, "date": when.isoformat(), "start": start, "events": [], **rest}


def no_numbers(text: str) -> str:
    """Background text without its numbered clauses, for every spec alike: a summary's figures would be copied into
    many threads."""
    parts = re.split(r"(?<=[.;,])\s+", text)
    return " ".join(p for p in parts if not re.search(r"\d", p)).strip(" ,;") or text.split(",")[0]


# Writer output per written record, against the bucket count: the export adds media-only, link-only and forwarded
# entries (about these shares of a chat-day) on top of what the writer writes.
ADDED = {"tg_dialog": 0.17, "tg_group": 0.25, "whatsapp": 0.25, "max": 0.25, "tg_large": 0.33, "tg_channel": 0.0}


def build_specs(
    plan: dict[str, Any], size: str, seed: int, profile: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    draw = Draw(seed, profile)
    rng = draw.rng
    people = people_index(plan)
    chats = {c["key"]: c for c in plan["chats"]}
    projects = {p["key"]: p for p in plan["projects"]}
    counts = COUNTS[size]
    out: list[dict[str, Any]] = []

    def mention(work: bool) -> str | None:
        return rng.choice(list(projects)) if work and rng.random() < MENTION_SHARE else None

    for bucket, want in messenger(size).items():
        subs = ["tg_group", "tg_large"] if bucket == "tg_group" else [bucket]
        for sub in subs:
            pool = [c for c in chats.values() if chat_sub(c) == sub]
            if not pool:
                continue
            share = (LARGE_SHARE if sub == "tg_large" else 1 - LARGE_SHARE) if bucket == "tg_group" else 1.0
            if bucket == "tg_group" and not any(chat_sub(c) == "tg_large" for c in chats.values()):
                share = 1.0
            total = 0.0
            while total < want * share * SPARE:
                chat = rng.choice(pool)
                work = str(chat.get("kind", "")).startswith("work")
                n = draw.size(sub)
                out.append(
                    spec(
                        "message",
                        sub,
                        draw.day(work, sub),
                        draw.time(work, sub),
                        where=chat["key"],
                        people=chat["members"],
                        n=n,
                        long=draw.long(sub, n),
                        topic=rng.choice(chat["topics"]),
                        project=chat.get("project"),
                    )
                )
                total += n / (1 - ADDED[sub])

    work_people = [k for k, p in people.items() if p.get("group") in ("core", "work")]
    side_people = [k for k, p in people.items() if p.get("group") == "side"]
    human_want = round(counts["mail"] * MAIL_HUMAN_SHARE)
    total = 0
    while total < human_want * SPARE:
        side = rng.random() < 0.2
        project = mention(not side)
        pool = (
            side_people if side else [k for k in projects[project]["people"] if k in people] if project else work_people
        )
        other = rng.sample(pool or work_people, k=min(len(pool or work_people), rng.choice([1, 1, 1, 2, 3])))
        n = draw.size("human")
        topic = (
            rng.choice(plan["side_topics"])
            if side
            else rng.choice(projects[project]["aliases"] + [no_numbers(projects[project]["summary"])])
            if project
            else "работа"
        )
        out.append(
            spec(
                "mail",
                "human",
                draw.day(not side, "human"),
                draw.time(not side, "human"),
                where="",
                people=["owner", *other],
                n=n,
                topic=topic,
                sender=rng.choice(["owner", other[0]]),
                project=project,
            )
        )
        total += n
    total = 0
    while total < (counts["mail"] - human_want) * SPARE:
        sender = rng.choice(plan["mail_auto"])
        out.append(
            spec(
                "mail",
                "auto",
                draw.day(False, "auto"),
                draw.time(False, "auto"),
                where=sender["key"],
                people=["owner"],
                n=1,
                topic=rng.choice(sender["topics"]),
                sender=sender["key"],
                project=None,
            )
        )
        total += 1

    for kind in ("calendar", "call", "transcript", "video", "document", "note", "task", "payment"):
        total = 0
        while total < counts[kind] * SPARE:
            work = rng.random() < (0.5 if kind in ("payment", "note") else 0.85)
            project = mention(work)
            pool = (
                [k for k in projects[project]["people"] if k in people]
                if project
                else work_people
                if work
                else side_people
            )
            pool = pool or work_people
            k = 1 if kind in ("call", "transcript", "payment") else rng.choice([1, 2, 3, 4])
            other = rng.sample(pool, k=min(k, len(pool)))
            topic = (
                (rng.choice(projects[project]["aliases"]) + ": " + no_numbers(projects[project]["summary"]))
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
                    project=project,
                )
            )
            total += 1
    rng.shuffle(out)
    for n, item in enumerate(out):
        item["id"] = f"t{n + 1:05d}"
        item["length"] = LENGTH[item["sub"]]
    return out


def build(world_dir: Path, out: Path, size: str, seed: int) -> list[dict[str, Any]]:
    plan = extend(json.loads((world_dir / "world.json").read_text()))
    (world_dir / "world-a1.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    specs = build_specs(plan, size, seed, load_profile())
    out.mkdir(parents=True, exist_ok=True)
    (out / "specs.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in specs))
    counts: dict[str, int] = defaultdict(int)
    for item in specs:
        counts[item["sub"]] += item["n"]
    print(json.dumps({"specs": len(specs), "written records": dict(counts)}, ensure_ascii=False))  # noqa: T201
    return specs

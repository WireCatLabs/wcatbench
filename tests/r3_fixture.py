"""A small hand-made memory-r3 round in the contract's layout (CONTRACT.md), for the checks and question tests.

Seeded and synthetic: reserved domains, Ofcom drama numbers, invented names. Two sentinels mark text a question writer
must never see: one in every record's text, one in every statement's wording_hint.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

RECORD_SENTINEL = "SENTINELRECORDTEXT"
HINT_SENTINEL = "SENTINELWORDINGHINT"
LONDON = ZoneInfo("Europe/London")
FIRST = ["Kate", "Jon", "John", "Priya", "Sam", "Tom", "Ella", "Ravi", "Megan", "Owen", "Lucy", "Dan"]
LAST = ["Morgan", "Price", "Pryce", "Shah", "Hollis", "Brennan", "Clarke", "Varma", "Tate", "Lloyd", "Fenwick", "Doyle"]
KINDS = [
    ("message", "slack-work", "slack:work", "channel"),
    ("message", "whatsapp", "import:whatsapp", "group"),
    ("message", "whatsapp", "import:whatsapp", "dm"),
    ("message", "telegram", "telegram:main", "large_group"),
    ("mail", "work", "mail:work", None),
    ("mail", "personal", "mail:personal", None),
    ("calendar", "work", "import:calendar-work", None),
    ("calendar", "family", "import:calendar-family", None),
    ("document", "drive", "import:drive", None),
    ("note", "", "import:notes", None),
    ("task", "", "import:tracker", None),
    ("call", "", "import:phone", None),
    ("payment", "card", "import:bank-card", None),
    ("payment", "bank-current", "import:bank-current", None),
    ("transcript", "zoom", "import:zoom", None),
]
FILLER = [
    "can you check the rota for next week",
    "running a bit late, sorry",
    "did anyone see the update on the shared drive",
    "thanks, that works for me",
    "I'll look at it after lunch",
    "the printer on the third floor is jammed again",
    "school pickup is at half three tomorrow",
    "are we still on for the club meeting",
    "um so I think we just, you know, wait for the numbers",
    "please find the notes attached",
]


def _ts(rng: random.Random) -> datetime:
    start = datetime(2024, 12, 2, 8, 0, tzinfo=LONDON)
    day = start + timedelta(days=rng.randrange(0, 720))
    return day.replace(hour=rng.choice([9, 10, 11, 13, 14, 15, 16, 17]), minute=rng.choice([0, 15, 30, 45]))


def world() -> dict[str, Any]:
    people = [{"id": f"p_{i:02d}", "name": f"{f} {l}", "aliases": [f]} for i, (f, l) in enumerate(zip(FIRST, LAST, strict=True))]
    people[0]["aliases"] = ["Katie", "Kate"]
    return {
        "owner": {"id": "p_owner", "name": "Helen Carter", "role": "head of customer operations", "city": "Leeds"},
        "people": people,
        "orgs": [
            {"id": "o_club", "name": "Riverside Running Club", "aliases": ["the running club"], "lookalike_of": "o_row"},
            {"id": "o_row", "name": "Riverside Rowing Club", "aliases": ["the rowing club"], "lookalike_of": "o_club"},
        ],
        "subjects": [
            {"id": "s_kitchen", "name": "kitchen quote", "aliases": ["kitchen"], "arc": "a_01"},
            {"id": "s_boiler", "name": "boiler repair", "aliases": ["boiler"], "arc": "a_02"},
            {"id": "s_offsite", "name": "team offsite", "aliases": ["offsite"], "arc": "a_03"},
            {"id": "s_dinner", "name": "club dinner", "aliases": ["dinner"], "arc": "a_04"},
            {"id": "s_swim", "name": "swim lessons", "aliases": ["swimming"], "arc": "a_05"},
            {"id": "s_budget", "name": "budget sheet", "aliases": ["budget"], "arc": "a_06"},
        ],
        "arcs": [{"id": f"a_{i:02d}", "subjects": []} for i in range(1, 7)],
        "value_ranges": {"s_kitchen.cost": [1000, 20000], "s_boiler.cost": [80, 900]},
        "two_meaning": [{"word": "launch", "arcs": ["a_03"]}],
    }


FACTS = [
    # (fact, arc, subject, attribute, value, shape, status, supersedes)
    ("f_01", "a_01", "s_kitchen", "cost", {"type": "money", "v": 4800}, "correction", "superseded", None),
    ("f_02", "a_01", "s_kitchen", "cost", {"type": "money", "v": 4200}, "correction", "current", "f_01"),
    ("f_03", "a_02", "s_boiler", "cost", {"type": "money", "v": 340}, "direct", "current", None),
    ("f_04", "a_02", "s_boiler", "date", {"type": "date", "v": "2026-03-14"}, "Q&A across turns", "current", None),
    ("f_05", "a_03", "s_offsite", "date", {"type": "date", "v": "2025-06-10"}, "contradiction", "disputed", None),
    ("f_06", "a_03", "s_offsite", "date", {"type": "date", "v": "2025-06-11"}, "contradiction", "disputed", None),
    ("f_07", "a_04", "s_dinner", "attendees", {"type": "person", "v": ["p_03", "p_04"]}, "list / aggregation", "current", None),
    ("f_08", "a_05", "s_swim", "time", {"type": "time", "v": "17:15"}, "recurring / routine", "current", None),
    ("f_09", "a_06", "s_budget", "total", {"type": "money", "v": 16500}, "document version", "current", "f_10"),
    ("f_10", "a_06", "s_budget", "total", {"type": "money", "v": 18000}, "document version", "superseded", None),
    ("f_11", "a_04", "o_row", "venue", {"type": "place", "v": "Boathouse Grill"}, "direct", "current", None),
    ("f_12", "a_02", "s_boiler", "engineer", {"type": "person", "v": "p_05"}, "cross-source chain", "current", None),
]
STATEMENT_TEXT = {
    "f_01": "the kitchen quote came in at £4,800",
    "f_02": "sorry, kitchen is £4,200 after the discount",
    "f_03": "boiler fixed, £340 all in",
    "f_04": "boiler engineer can come on 14 March",
    "f_05": "offsite is on 10 June",
    "f_06": "offsite moved? I have 11 June",
    "f_07": "dinner: Priya Shah and Sam Hollis confirmed",
    "f_08": "swimming now at 5:15pm on Wednesdays",
    "f_09": "budget FINAL total £16,500",
    "f_10": "budget v2 total £18,000",
    "f_11": "rowing club booked Boathouse Grill",
    "f_12": "boiler: Tom Brennan is the engineer",
}


def make_round(root: Path, size: str = "1x", seed: int = 3) -> dict[str, Path]:
    rng = random.Random(seed)
    (root / "world").mkdir(parents=True)
    (root / "world" / "world.json").write_text(json.dumps(world()))
    units: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    tags: list[dict[str, Any]] = []
    facts = {f[0]: f for f in FACTS}
    statements: dict[str, list[dict[str, Any]]] = {f[0]: [] for f in FACTS}
    n = 0
    for u in range(90):
        kind, sub, account, chat_type = KINDS[u % len(KINDS)]
        unit_id = f"u-{kind}-{u}"
        start = _ts(rng)
        slots = []
        for s in range(rng.randint(2, 5)):
            n += 1
            rid = f"{rng.getrandbits(40):010x}"
            when = start + timedelta(minutes=7 * s)
            author = FIRST[rng.randrange(len(FIRST))] + " " + LAST[rng.randrange(len(LAST))]
            body = f"{rng.choice(FILLER)} {RECORD_SENTINEL}"
            meta: dict[str, Any] = {"chat_type": chat_type, "native": {"id": f"{rng.getrandbits(64):016x}"}}
            if kind == "mail":
                meta |= {"subject": "Re: plans", "mail_type": "auto" if s % 3 == 0 else "human", "cc": ["x@mail.example"] if s % 2 else []}
            if kind == "document":
                meta |= {"format": rng.choice(["docx", "pdf", "xlsx", "md"]), "filename": f"Notes {u}.docx"}
            if kind == "payment":
                meta |= {"amount": round(rng.uniform(3, 90), 2), "direction": "out", "counterparty": f"Shop {u % 7}", "payment_type": "card"}
            if kind == "call":
                meta |= {"direction": "in", "duration_s": rng.randint(20, 120)}
            records.append({
                "id": rid, "unit": unit_id, "slot": f"s{s}", "kind": kind, "sub": sub, "account": account,
                "timestamp": when.isoformat(), "text": body, "author": author, "author_id": author.lower().replace(" ", "."),
                "source": f"{kind} {sub} {u % 4}", "thread": f"{unit_id}", "reply_to": None,
                "size": "1x", "writer": "codex", "metadata": meta,
            })  # fmt: skip
            slots.append({"slot": f"s{s}", "time": when.isoformat(), "author": author, "reply_to_slot": None, "thread": unit_id, "native": {}, "facts": []})
        units.append({"unit": unit_id, "kind": kind, "sub": sub, "account": account, "container": f"c{u % 4}", "chat_type": chat_type, "mail_type": "human", "date": start.date().isoformat(), "sizes": ["1x", "10x"], "pilot": u < 10, "arc": None, "slots": slots})
    # Plant each fact's statement into a record of a fitting unit, one per fact (two for the cross-source chain).
    plant_units = {"f_09": "document", "f_10": "document", "f_08": "calendar", "f_12": "payment", "f_07": "message"}
    for fid, phrase in STATEMENT_TEXT.items():
        want = plant_units.get(fid, "message")
        pool = [r for r in records if r["kind"] == want and not any(t["record"] == r["id"] for t in tags)]
        record = pool[rng.randrange(len(pool))]
        record["text"] = f"{phrase} {RECORD_SENTINEL}"
        tags.append({"record": record["id"], "fact": fid, "role": "states"})
        statements[fid].append({"unit": record["unit"], "slot": record["slot"], "role": "states", "speaker": "p_00", "wording_hint": f"{phrase} {HINT_SENTINEL}"})
        if fid == "f_12":
            other = next(r for r in records if r["kind"] == "mail" and not any(t["record"] == r["id"] for t in tags))
            other["text"] = f"invoice from Tom Brennan for the boiler {RECORD_SENTINEL}"
            tags.append({"record": other["id"], "fact": fid, "role": "states"})
            statements[fid].append({"unit": other["unit"], "slot": other["slot"], "role": "states", "speaker": "p_05", "wording_hint": HINT_SENTINEL})
    ledger = []
    for fid, (_, arc, subject, attribute, value, shape, status, supersedes) in facts.items():
        ledger.append({
            "fact": fid, "arc": arc, "subject": subject, "attribute": attribute, "value": value,
            "valid_from": "2025-01-01", "valid_to": None, "status": status, "supersedes": supersedes,
            "superseded_by": next((f for f, v in facts.items() if v[7] == fid), None), "shape": shape,
            "statements": statements[fid], "key_eligible": True, "partition": "", "closed_world": False,
        })  # fmt: skip
    ledger.append({"fact": "f_bg", "arc": "a_01", "subject": "s_kitchen", "attribute": "colour", "value": {"type": "text", "v": "sage green"}, "status": "current", "shape": "direct", "statements": [], "key_eligible": False, "partition": "background"})
    sealed = root / "sealed"
    sealed.mkdir(mode=0o700)
    (sealed / "specs.jsonl").write_text("".join(json.dumps(u) + "\n" for u in units))
    (sealed / "ledger.jsonl").write_text("".join(json.dumps(f) + "\n" for f in ledger))
    (sealed / "tags.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tags))
    (sealed / "closed-world.json").write_text(json.dumps({"f_07": {"answers": {"1x": 2, "10x": 2}, "eligible": True}}))
    corpus = root / "corpus" / size
    corpus.mkdir(parents=True)
    (corpus / "corpus.jsonl").write_text("".join(json.dumps(r) + "\n" for r in sorted(records, key=lambda r: r["timestamp"])))
    return {"root": root, "size_dir": corpus, "sealed": sealed}

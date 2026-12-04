"""A small hand-made memory-r3 round in the contract's layout (CONTRACT.md) and in the shapes r3-gen writes
(memory_r3/world.py `merge`, ledger.py), for the checks and question tests.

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
# No first + last pair here is in the famous-people list (PII-1 must pass on the clean fixture).
LAST = ["Morgan", "Pratt", "Walker", "Shah", "Holt", "Bennett", "Harding", "Patel", "Rowe", "Lloyd", "Foster", "Doyle"]
KINDS = [
    ("message", "slack-work", "slack-work", "group"),
    ("message", "whatsapp", "whatsapp", "group"),
    ("message", "whatsapp", "whatsapp", "dm"),
    ("message", "telegram", "telegram", "large_group"),
    ("mail", "work", "work", None),
    ("mail", "personal", "personal", None),
    ("calendar", "work", "calendar-work", None),
    ("calendar", "family", "calendar-family", None),
    ("document", "drive", "drive", None),
    ("note", "obsidian", "notes", None),
    ("task", "tracker", "tracker", None),
    ("call", "phone", "phone", None),
    ("payment", "card", "card", None),
    ("payment", "bank-current", "bank-current", None),
    ("transcript", "zoom", "zoom", None),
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
TAILS = ["ok", "cheers", "will do", "noted", "see you then", "no rush", "fine by me", "ta", "great", "sounds good"]
WORK_ARCS = {"a_02", "a_03", "a_06"}


def _ts(rng: random.Random) -> datetime:
    start = datetime(2024, 12, 2, 8, 0, tzinfo=LONDON)
    day = start + timedelta(days=rng.randrange(0, 720))
    return day.replace(hour=rng.choice([9, 10, 11, 13, 14, 15, 16, 17]), minute=rng.choice([0, 15, 30, 45]))


def world() -> dict[str, Any]:
    people = [
        {"id": f"p_{i:02d}", "name": f"{f} {s}", "aliases": [f]}
        for i, (f, s) in enumerate(zip(FIRST, LAST, strict=True))
    ]
    people[0]["aliases"] = ["Katie", "Kate"]
    people.insert(0, {"id": "owner", "name": "Helen Carter", "aliases": ["Helen"]})
    arcs = [
        ("a_01", "prj-kitchen", ["s_kitchen"]),
        ("a_02", "prj-boiler", ["s_boiler"]),
        ("a_03", "prj-offsite", ["s_offsite"]),
        ("a_04", "prj-club", ["s_dinner"]),
        ("a_05", "prj-swim", ["s_swim"]),
        ("a_06", "prj-budget", ["s_budget"]),
        ("a_07", "prj-row", ["s_row"]),
    ]
    subjects = [
        ("s_kitchen", "kitchen quote", "kitchen"),
        ("s_boiler", "boiler repair", "boiler"),
        ("s_offsite", "team offsite", "offsite"),
        ("s_dinner", "club dinner", "dinner"),
        ("s_swim", "swim lessons", "swimming"),
        ("s_budget", "budget sheet", "budget"),
        ("s_row", "rowing club dinner", "rowing dinner"),
    ]
    return {
        "version": "v3-world-1",
        "owner": "owner",
        "persona": "Helen Carter, 41, head of customer operations in Leeds, two children, runs with a club.",
        "people": people,
        "orgs": [{"id": "o_employer", "key": "o_employer", "name": "Kestrel Works", "kind": "employer"}],
        "projects": [
            {"id": "prj-club", "name": "Riverside Running Club dinner", "domain": "private", "lookalike_of": "prj-row"},
            {"id": "prj-row", "name": "Riverside Rowing Club dinner", "domain": "private", "lookalike_of": "prj-club"},
            {"id": "prj-offsite", "name": "Team offsite", "domain": "work", "lookalike_of": None},
        ],
        "arcs": [
            {"id": a, "key": a, "matter": m, "subjects": s, "domain": "work" if a in WORK_ARCS else "private"}
            for a, m, s in arcs
        ],
        "subjects": [
            {"id": i, "key": i, "name": n, "aliases": [al], "arc": next(a for a, _, s in arcs if i in s)}
            for i, n, al in subjects
        ],
        "value_ranges": {"s_kitchen.cost": [1000, 20000], "s_boiler.cost": [80, 900], "s_budget.total": [5000, 30000]},
        "two_meaning_words": [
            {
                "word": "launch",
                "work": {"project": "prj-offsite", "meaning": "a product launch"},
                "private": {"project": "prj-row", "meaning": "a boat launch"},
            },
        ],
    }


FACTS = [
    # Columns: fact id, arc, subject, attribute, value, shape, status, and the fact it supersedes.
    (
        "f_01",
        "a_01",
        "s_kitchen",
        "cost",
        {"type": "money", "v": 4800, "range": [1000, 20000]},
        "correction",
        "superseded",
        None,
    ),
    (
        "f_02",
        "a_01",
        "s_kitchen",
        "cost",
        {"type": "money", "v": 4200, "range": [1000, 20000]},
        "correction",
        "current",
        "f_01",
    ),
    ("f_03", "a_02", "s_boiler", "cost", {"type": "money", "v": 340, "range": [80, 900]}, "direct", "current", None),
    ("f_04", "a_02", "s_boiler", "visit_date", {"type": "date", "v": "2026-03-14"}, "qa", "current", None),
    ("f_05", "a_03", "s_offsite", "date", {"type": "date", "v": "2025-06-10"}, "contradiction", "disputed", None),
    ("f_06", "a_03", "s_offsite", "date", {"type": "date", "v": "2025-06-11"}, "contradiction", "disputed", None),
    ("f_07", "a_04", "s_dinner", "attendees", {"type": "person", "v": ["p_03", "p_04"]}, "list", "current", None),
    ("f_08", "a_05", "s_swim", "time", {"type": "time", "v": "17:15"}, "recurring", "current", None),
    (
        "f_09",
        "a_06",
        "s_budget",
        "total",
        {"type": "money", "v": 16500, "range": [5000, 30000]},
        "version",
        "current",
        "f_10",
    ),
    (
        "f_10",
        "a_06",
        "s_budget",
        "total",
        {"type": "money", "v": 18000, "range": [5000, 30000]},
        "version",
        "superseded",
        None,
    ),
    ("f_11", "a_07", "s_row", "venue", {"type": "place", "v": "Boathouse Grill"}, "direct", "current", None),
    ("f_12", "a_02", "s_boiler", "engineer", {"type": "person", "v": "p_05"}, "chain", "current", None),
]
STATEMENT_TEXT = {
    "f_01": "the kitchen quote came in at £4,800",
    "f_02": "sorry, kitchen is £4,200 after the discount",
    "f_03": "boiler fixed, £340 all in",
    "f_04": "boiler engineer can come on 14 March",
    "f_05": "offsite is on 10 June",
    "f_06": "offsite moved? I have 11 June",
    "f_07": "dinner: Priya Shah and Sam Holt confirmed",
    "f_08": "swimming now at 5:15pm on Wednesdays",
    "f_09": "budget FINAL total £16,500",
    "f_10": "budget v2 total £18,000",
    "f_11": "rowing club booked Boathouse Grill",
    "f_12": "boiler: Tom Bennett is the engineer",
}
PLANT_KIND = {"f_09": "document", "f_10": "document", "f_08": "calendar", "f_12": "payment", "f_07": "message"}


def _unit(rng: random.Random, u: int, size: str, extra: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    kind, sub, account, chat_type = KINDS[u % len(KINDS)]
    unit_id = f"u-{kind}-{u}"
    start = _ts(rng)
    slots, records = [], []
    for s in range(rng.randint(2, 5)):
        rid = f"{rng.getrandbits(40):010x}"
        when = start + timedelta(minutes=7 * s)
        author = FIRST[rng.randrange(len(FIRST))] + " " + LAST[rng.randrange(len(LAST))]
        body = f"{rng.choice(FILLER)} {rng.choice(TAILS)} {rng.randrange(10_000)} {RECORD_SENTINEL}"
        meta: dict[str, Any] = {"chat_type": chat_type, "native": {"id": f"{rng.getrandbits(64):016x}"}}
        if kind == "mail":
            cc = ["x@mail.example"] if s % 2 else []
            meta |= {"subject": "Re: plans", "mail_type": "auto" if s % 3 == 0 else "human", "cc": cc}
        if kind == "document":
            meta |= {"format": rng.choice(["docx", "pdf", "xlsx", "md"]), "filename": f"Notes {u}.docx"}
        if kind == "payment":
            amount = round(rng.uniform(3, 90), 2)
            meta |= {"amount": amount, "direction": "out", "counterparty": f"Shop {u % 7}", "payment_type": "card"}
        if kind == "call":
            meta |= {"direction": "in", "duration_s": rng.randint(20, 120)}
        records.append({
            "id": rid, "unit": unit_id, "slot": s, "kind": kind, "sub": sub, "account": account,
            "timestamp": when.isoformat(), "text": body, "author": author,
            "author_id": author.lower().replace(" ", "."), "source": f"{kind} {sub} {u % 4}", "thread": unit_id,
            "reply_to": None,
            "size": size, "writer": "codex", "metadata": meta,
        })  # fmt: skip
        slots.append({"slot": s, "id": rid, "time": when.isoformat(), "author": author, "reply_to_slot": None,
                      "thread": unit_id, "native": {}, "facts": []})  # fmt: skip
    unit = {
        "unit": unit_id, "kind": kind, "sub": sub, "account": account, "container": f"c{u % 4}", "chat_type": chat_type,
        "mail_type": "human", "date": start.date().isoformat(), "sizes": ["10x"] if extra else ["1x", "10x"],
        "pilot": u < 10 and not extra, "arc": None, "slots": slots,
    }  # fmt: skip
    return unit, records


def _jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def make_round(root: Path, size: str = "1x", seed: int = 3, added: int = 40) -> dict[str, Path]:
    """A 1x corpus of 90 units; with `size="10x"` also corpus/10x, which holds every 1x record unchanged plus
    `added` 10x-only units of filler."""
    rng = random.Random(seed)  # noqa: S311  # seeded fixture data
    (root / "world").mkdir(parents=True)
    (root / "world" / "world.json").write_text(json.dumps(world()))
    units: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    for u in range(90):
        unit, rows = _unit(rng, u, "1x", extra=False)
        units.append(unit)
        records += rows
    tags: list[dict[str, Any]] = []
    statements: dict[str, list[dict[str, Any]]] = {f[0]: [] for f in FACTS}
    tagged: set[str] = set()

    def plant(fid: str, record: dict[str, Any], phrase: str, speaker: str) -> None:
        record["text"] = f"{phrase} {RECORD_SENTINEL}"
        tagged.add(record["id"])
        tags.append({"record": record["id"], "fact": fid, "role": "states"})
        statements[fid].append({"unit": record["unit"], "slot": record["slot"], "role": "states", "speaker": speaker,
                                "wording_hint": f"{phrase} {HINT_SENTINEL}"})  # fmt: skip

    for fid, phrase in STATEMENT_TEXT.items():
        want = PLANT_KIND.get(fid, "message")
        pool = [r for r in records if r["kind"] == want and r["id"] not in tagged]
        plant(fid, pool[rng.randrange(len(pool))], phrase, "p_00")
        if fid == "f_12":
            other = next(r for r in records if r["kind"] == "mail" and r["id"] not in tagged)
            plant(fid, other, "invoice from Tom Bennett for the boiler", "p_05")
    ledger = []
    for fid, arc, subject, attribute, value, shape, status, supersedes in FACTS:
        ledger.append({
            "fact": fid, "arc": arc, "subject": subject, "attribute": attribute, "value": value,
            "valid_from": "2025-01-01", "valid_to": None, "status": status, "supersedes": supersedes,
            "superseded_by": next((f[0] for f in FACTS if f[7] == fid), None), "shape": shape,
            "statements": statements[fid], "key_eligible": True, "partition": None, "closed_world": False,
        })  # fmt: skip
    ledger.append({
        "fact": "f_bg", "arc": "a_01", "subject": "s_kitchen", "attribute": "colour",
        "value": {"type": "text", "v": "sage"}, "status": "current", "shape": "background", "statements": [],
        "key_eligible": False, "partition": "background",
    })  # fmt: skip
    big = list(records)
    if size == "10x":
        for u in range(90, 90 + added):
            unit, rows = _unit(rng, u, "10x", extra=True)
            units.append(unit)
            big += rows
    sealed = root / "sealed"
    sealed.mkdir(mode=0o700)
    _jsonl(sealed / "specs.jsonl", units)
    _jsonl(sealed / "ledger.jsonl", ledger)
    _jsonl(sealed / "tags.jsonl", tags)
    (sealed / "closed-world.json").write_text(json.dumps({"f_07": {"answers": {"1x": 2, "10x": 2}, "eligible": True}}))
    for name, rows in (("1x", records), ("10x", big)) if size == "10x" else (("1x", records),):
        corpus = root / "corpus" / name
        corpus.mkdir(parents=True)
        _jsonl(corpus / "corpus.jsonl", sorted(rows, key=lambda r: r["timestamp"]))
    return {"root": root, "size_dir": root / "corpus" / size, "sealed": sealed}


def append_record(size_dir: Path, record: dict[str, Any]) -> None:
    with (size_dir / "corpus.jsonl").open("a") as out:
        out.write(json.dumps(record) + "\n")


def read_corpus(size_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (size_dir / "corpus.jsonl").read_text().splitlines() if line.strip()]


def write_corpus(size_dir: Path, rows: list[dict[str, Any]]) -> None:
    _jsonl(size_dir / "corpus.jsonl", rows)

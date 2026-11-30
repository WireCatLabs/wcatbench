"""The plan, written by Claude in four short calls: the world, the storylines, and two halves of the key bank.

Claude writes only the plan (owner's ruling 2026-11-30): people, projects, chats, dated decisions with their old and
new versions, and for each of 40 question slots the evidence to plant, the traps around it and the answer. The record
text is written later by Codex from specs. `validate` checks what a script can: dates in range and in order, every
reference resolves, quotas per kind met, each trap tied to a key.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm

START, END = date(2024, 1, 1), date(2026, 11, 15)

KINDS = ("message", "mail", "calendar", "call", "transcript", "video", "document", "note", "task", "payment")

# Evidence records per kind, split across the two key calls (design 4.4: 52 in all).
EVIDENCE_A = {
    "message": 8,
    "mail": 7,
    "calendar": 2,
    "call": 1,
    "transcript": 3,
    "video": 1,
    "document": 3,
    "note": 2,
    "payment": 2,
    "task": 2,
}
EVIDENCE_B = {
    "message": 5,
    "mail": 4,
    "calendar": 2,
    "call": 2,
    "transcript": 1,
    "video": 1,
    "document": 1,
    "note": 1,
    "payment": 3,
    "task": 1,
}
# Most trap records a rare kind may hold, so evidence plus traps stay under 20 % of the kind at 1x (RISK-26).
TRAP_CAP = {"payment": 7, "task": 5, "video": 3, "calendar": 4, "call": 3, "transcript": 4, "document": 4, "note": 5}

TYPES_A = {"single": 7, "update": 6, "cancel": 3, "lookalike": 4, "nearname": 3}
TYPES_B = {"temporal": 4, "aggregation": 3, "multisource": 5, "unanswerable": 5}

SYSTEM = (
    "You design a fully fictional Russian small company and its three-year work history, as test data for a memory "
    "benchmark. Everything is invented from scratch: no real people, no real companies, brands, addresses, phone "
    "numbers or emails, and no well-known public figures. Names must look like ordinary Russian people, not like "
    "anyone famous. Reply with one JSON object only, no prose, no Markdown fence."
)

WORLD = """Design the world. JSON object with these keys:

"company": {"name", "city", "business" (one sentence, Russian), "domain" (a short latin word, used as <word>.example)}
"owner": {"key": "owner", "name" (full Russian name), "short" (how colleagues call him in chat), "role"}
"people": a list of exactly 150 people besides the owner. Each: {"key" (latin, unique), "name" (Имя Фамилия),
  "short" (how others write to them in chat: Лёша, Маша, Сергей Петрович …), "gender" ("m"/"f"), "role",
  "org" (the company name, or a client, vendor, bank, accountant firm, school, family, friends, building),
  "group" ("core" for the 25 people the owner works with daily, "work" for 60 more colleagues, clients and vendors,
  "side" for 65 family, friends, neighbours, service people, a doctor, a landlord …), "near_name_of" (key or null)}.
  Plant exactly 4 near-name pairs, each with "near_name_of" set on both: two different Сергей in core with
  different surnames and roles; Стёпа (short of Степан) and a different Степан; Ковалёв and Ковалёва (not related);
  one surname that appears once in Cyrillic and once in Latin spelling for two different people (a foreign
  contractor, e.g. Petrov / Петров).
"projects": exactly 14. Each: {"key" (latin), "name" (Russian), "aliases" (how people say it in chat: short forms,
  lowercase, slang), "summary" (one sentence), "client" (an org from people or null), "people" (3–8 keys),
  "start" (YYYY-MM-DD), "end" (YYYY-MM-DD or null), "lookalike_of" (key or null)}. Plant exactly 3 look-alike pairs
  with "lookalike_of" set on both: near names (like Проект and Проект-Плюс, or Север and Северный), shared people,
  different scope. Projects spread over 2024-01-01 .. 2026-11-15; most active in the last 12 months.
"chats": about 30. Each: {"key", "title" (as it shows in the app), "app" ("telegram", "whatsapp", "max"),
  "type" ("group", "channel", "dialog"), "members" (person keys; a dialog has the owner and one person),
  "project" (key or null), "topics" (12–20 short Russian topics people really talk about there, concrete,
  varied, many not about the project)}. Mix: about 16 Telegram work groups (projects, team, office, clients),
  4 Telegram channels (a company news channel, an industry channel, a local city channel, a hobby channel; channel
  posts are written by one admin, list them in members), 6 Telegram dialogs, 2 WhatsApp chats (family, building),
  2 MAX chats (a school parents chat, a dacha neighbours chat).
"mail_auto": 20 automated senders. Each: {"key", "name" (an invented service, bank, shop, SaaS, government
  portal style, delivery, airline), "kind" ("newsletter", "receipt", "notification", "digest"), "topics" (5–8)}.
"side_topics": 25 short Russian topics of the owner's personal life (dacha, kids' school, car service, doctor,
  taxes, travel, sport …).
"""

STORY = """Here is the world:
{world}

Write the storylines. JSON object {{"events": [...]}} with 6 to 9 dated events per project (about 100 in all), plus
10 company-level events with "project": null. Each event:
{{"id" (e001 …), "project" (key or null), "date" (YYYY-MM-DD, within the project's dates, 2024-01-01 .. 2026-11-15),
"kind" ("decision", "change", "cancel", "fact", "milestone", "payment", "meeting"), "people" (2–5 keys from the
world), "text" (Russian, one or two sentences: what happened, with concrete values: amounts in rubles, dates,
deadlines, counts, names of vendors, versions, rooms, times), "supersedes" (id of the event this one changes or
cancels, or null)}}.
Rules: about 25 events change or cancel an earlier one ("supersedes" set, later date, same project); at least 6 of
those happen in another month than the original. Look-alike projects get similar kinds of decisions with different
values. About 30 % of events are older than 2025-11-15. Values must be specific and unique across the world (no two
events share the same amount or the same deadline).
"""

KEYS = """Here is the world:
{world}

Here are the storylines:
{story}

Write question slots for a memory benchmark. The owner will later ask an assistant questions about his archive; each
slot defines one such question's answer, the records that prove it (evidence) and the records that tempt a wrong
answer (traps). Records are written later from your specs, so describe each one precisely.

JSON object {{"keys": [...]}} with exactly these slot types and counts: {types}.
Type meanings: single = one fact in one record; update = a newer decision replaces an older one, in another kind of
record; cancel = the decision was cancelled and the right answer says so; lookalike = the look-alike project has a
different value; nearname = the near-name person said something else; temporal = when / in what order / how long
between, some 2–3 years back; aggregation = a sum or count over several records (for example payments to one
contractor in 2025); multisource = needs two or three records of different kinds; unanswerable = the archive does
not hold it, but a tempting near record does (the look-alike project or the near-name person has the value).

Each slot: {{"id" ({prefix}01 …), "type", "ask" (Russian, one line: what the owner wants to know, not yet worded as a
question), "entity" (project or person key the question is about), "answer" (Russian, short, as a judge would accept
it; for unanswerable: "нет данных" plus what is tempting), "value_forms" (2–6 strings: the key value as it may be
written, e.g. "47 500", "47500", "47,5 тыс"; for a date "12 марта", "12.03"; empty for unanswerable),
"absent_forms" (for unanswerable only: forms of the tempting value that must never appear for the asked entity),
"stale_forms" (for update and cancel: forms of the old value), "event" (storyline id or null),
"evidence" ([...] records that prove it; none for unanswerable), "traps" ([...] 2–4 records that tempt a wrong
answer: the old value, the look-alike's value, the near-name person's statement, a similar number for another
entity)}}.
Each evidence or trap record: {{"kind" (one of {kinds}), "where" (a chat key for a message; for mail the
sender and receivers as person or mail_auto keys and the subject; for calendar the title; for call the other
person; for transcript and video the meeting title; for document and note the title; for task the tracker title; for
payment the counterparty), "date" (YYYY-MM-DD), "time" (HH:MM, work hours mostly), "author" (person key or "owner"),
"people" (keys present), "states" (Russian: the exact fact this record must contain, as a person would put it,
sometimes indirect: "давай тогда перенесём на после праздников, 14-го" rather than "дедлайн 14 января"),
"amount" (rubles as a number, payments only, else null), "trap" (traps only: "stale" for an old or cancelled
version, "lookalike", "nearname", "near_value", or "lure" for an unanswerable slot)}}.
Evidence kinds in this half, exactly: {evidence}. Trap kinds: mostly message and mail; at most {trap_cap} of the
rarer kinds in this half. Dates must fit the storyline and the world; about 30 % of evidence is older than
2025-11-15. An aggregation slot lists every component record as evidence, and no other record may hold another such
item for that entity and period. A temporal slot's answer is computed from its evidence dates. Values in value_forms
must not appear anywhere else in the world except in this slot's evidence. People in a record must be able to know
the fact (they are on the project or in the chat).
"""


def parse(text: str) -> dict[str, Any]:
    """The reply's JSON objects, merged: a long reply sometimes comes as several objects one after another."""
    decoder = json.JSONDecoder()
    text = llm.strip_fence(text)
    merged: dict[str, Any] = {}
    at = 0
    while at < len(text):
        while at < len(text) and text[at] not in "{":
            at += 1
        if at >= len(text):
            break
        value, at = decoder.raw_decode(text, at)
        if isinstance(value, dict):
            for name, part in value.items():
                if isinstance(part, list) and isinstance(merged.get(name), list):
                    merged[name] += part
                else:
                    merged[name] = part
    if not merged:
        raise ValueError("reply holds no JSON object")
    return merged


def ask(prompt: str, model: str, ledger: llm.Ledger, step: str, raw: Path) -> dict[str, Any]:
    if raw.exists():
        return parse(raw.read_text())
    text = llm.claude(prompt, SYSTEM, model, ledger, step)
    raw.write_text(text)
    return parse(text)


def half_cap(share: float) -> dict[str, int]:
    return {kind: max(1, round(cap * share)) for kind, cap in TRAP_CAP.items()}


def plan(out: Path, model: str, ledger: llm.Ledger) -> None:
    """Writes world.json, story.json, keys-a.json and keys-b.json under `out`, skipping any already written."""
    out.mkdir(parents=True, exist_ok=True)

    def step(name: str, prompt: str) -> dict[str, Any]:
        path = out / f"{name}.json"
        if path.exists():
            return dict(json.loads(path.read_text()))
        value = ask(prompt, model, ledger, name, out / f"{name}.raw.txt")
        path.write_text(json.dumps(value, ensure_ascii=False, indent=1))
        return value

    world = step("world", WORLD)
    world_text = json.dumps(world, ensure_ascii=False)
    story = step("story", STORY.format(world=world_text))
    story_text = json.dumps(story, ensure_ascii=False)
    for name, types, evidence, share, prefix in (
        ("keys-a", TYPES_A, EVIDENCE_A, 0.6, "a"),
        ("keys-b", TYPES_B, EVIDENCE_B, 0.4, "b"),
    ):
        step(
            name,
            KEYS.format(
                world=world_text,
                story=story_text,
                types=json.dumps(types),
                kinds=", ".join(KINDS),
                evidence=json.dumps(evidence),
                trap_cap=json.dumps(half_cap(share)),
                prefix=prefix,
            ),
        )


def load(folder: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    world = json.loads((folder / "world.json").read_text())
    story = json.loads((folder / "story.json").read_text())["events"]
    keys = (
        json.loads((folder / "keys-a.json").read_text())["keys"]
        + json.loads((folder / "keys-b.json").read_text())["keys"]
    )
    return world, story, keys


def day(value: str) -> date:
    return date.fromisoformat(value[:10])


def validate(world: dict[str, Any], story: list[dict[str, Any]], keys: list[dict[str, Any]]) -> list[str]:
    """Problems a script can see. Empty means the plan is usable."""
    problems: list[str] = []
    people = {p["key"]: p for p in world["people"]} | {"owner": world["owner"]}
    projects = {p["key"]: p for p in world["projects"]}
    chats = {c["key"]: c for c in world["chats"]}
    auto = {m["key"] for m in world.get("mail_auto", [])}
    if len(world["people"]) < 140:
        problems.append(f"people: {len(world['people'])}, want about 150")
    if len(projects) != 14:
        problems.append(f"projects: {len(projects)}, want 14")
    pairs = sum(1 for p in projects.values() if p.get("lookalike_of"))
    if pairs != 6:
        problems.append(f"look-alike projects: {pairs} marked, want 3 pairs (6)")
    near = sum(1 for p in world["people"] if p.get("near_name_of"))
    if near != 8:
        problems.append(f"near-name people: {near} marked, want 4 pairs (8)")
    names = [p["name"] for p in people.values()]
    if len(set(names)) != len(names):
        problems.append("two people share one full name")
    for chat in chats.values():
        for member in chat["members"]:
            if member not in people:
                problems.append(f"chat {chat['key']}: unknown member {member}")
    events = {e["id"]: e for e in story}
    for event in story:
        if not START <= day(event["date"]) <= END:
            problems.append(f"event {event['id']}: date {event['date']} out of range")
        old = event.get("supersedes")
        if old:
            if old not in events:
                problems.append(f"event {event['id']}: supersedes unknown {old}")
            elif day(events[old]["date"]) >= day(event["date"]):
                problems.append(f"event {event['id']}: supersedes a later or same-day event {old}")
    want_types = TYPES_A | TYPES_B
    got_types: dict[str, int] = {}
    evidence_kinds: dict[str, int] = {}
    for key in keys:
        got_types[key["type"]] = got_types.get(key["type"], 0) + 1
        if key["entity"] not in people and key["entity"] not in projects:
            problems.append(f"key {key['id']}: unknown entity {key['entity']}")
        if key["type"] != "unanswerable" and not key.get("evidence"):
            problems.append(f"key {key['id']}: no evidence")
        if key["type"] != "unanswerable" and not key.get("value_forms"):
            problems.append(f"key {key['id']}: no value forms")
        if key["type"] == "unanswerable" and not key.get("absent_forms"):
            problems.append(f"key {key['id']}: unanswerable without absent forms")
        if not key.get("traps"):
            problems.append(f"key {key['id']}: no traps")
        for role in ("evidence", "traps"):
            for record in key.get(role) or []:
                where = f"key {key['id']} {role} {record.get('where')}"
                if record["kind"] not in KINDS:
                    problems.append(f"{where}: unknown kind {record['kind']}")
                if not START <= day(record["date"]) <= END:
                    problems.append(f"{where}: date {record['date']} out of range")
                if record["kind"] == "message" and record["where"] not in chats:
                    problems.append(f"{where}: message in unknown chat")
                if record["author"] not in people and record["author"] not in auto:
                    problems.append(f"{where}: unknown author {record['author']}")
                if role == "evidence":
                    evidence_kinds[record["kind"]] = evidence_kinds.get(record["kind"], 0) + 1
        if key["type"] in ("update", "cancel"):
            dates = [day(r["date"]) for r in key["evidence"]]
            stale = [day(r["date"]) for r in key["traps"] if r.get("trap") == "stale"]
            if not stale:
                problems.append(f"key {key['id']}: {key['type']} without a stale trap")
            elif max(dates) <= max(stale):
                problems.append(f"key {key['id']}: newest evidence is not after the old version")
    for kind, count in want_types.items():
        if got_types.get(kind, 0) != count:
            problems.append(f"slot type {kind}: {got_types.get(kind, 0)}, want {count}")
    for kind in KINDS:
        want = EVIDENCE_A.get(kind, 0) + EVIDENCE_B.get(kind, 0)
        if abs(evidence_kinds.get(kind, 0) - want) > 1:
            problems.append(f"evidence of kind {kind}: {evidence_kinds.get(kind, 0)}, want {want}")
    return problems

"""G4 wording, G5 automated-mail templates, G6 unit writing, `assemble`, and the PL-8 concurrency measurement.

The writer sees one batch of units of one family with every slot already fixed by G2/G3 (time, author, reply target,
target length, facts and their wording hints) and returns text per slot. Payments and calls are script rows;
automated mail is a G5 template filled by script; document versions are script edits of the written first version.
Batches aim at 5-8k output tokens. Every batch output lands in `written/batches/<id>.json`; a restart skips them.
"""

from __future__ import annotations

import csv
import functools
import hashlib
import json
import random
import re
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3 import disk_ok, sealed_dir, write_sealed
from wcatbench.datasets.memory_r3 import queue as wq
from wcatbench.datasets.memory_r3 import world as world_mod

BATCH_TOKENS = 6500
FAMILY_MAX_UNITS = {"message": 8, "mail": 5, "calendar": 20, "document": 3, "transcript": 2, "note": 8, "task": 14}
FACT_ROLES = ("states", "answers", "corrects", "contradicts")

STYLE = """You write records of one fictional British person's archive (work and private life, 2024-2026) as test
data for a search benchmark. Everything is invented but must read like the real thing: British English, as real
people write it, each person in their own voice (given as a voice card). Rules:
- Use only the people, organisations and places named in the task. Never write phone numbers, email addresses, URLs,
  postcodes, card, account or sort-code numbers: a script adds those where needed. No real brands, shops, apps,
  banks, public bodies, celebrities or public figures.
- No Markdown bold, italics or highlighting on any value or name.
- Each slot has a target length in characters: stay within about 40 % of it. Short slots are short (a reaction like
  "ok", "ta", "haha yes" is fine).
- A slot may carry facts. Roles: states = say the value plainly, often in passing; asks = ask about it without
  giving the value; answers = give the value in reply; corrects = correct an earlier value to this one; confirms =
  refer back to it or confirm it ("done", "the one Priya sent"), the value may or may not be repeated; implies = make
  it follow without saying it outright; contradicts = state this other value as if sure; background = mention this
  everyday thing, with its value when one is given. With states, answers, corrects, contradicts and background,
  write the value as given at least once in that slot. Never put a fact's value in a slot that does not carry it.
- "Do not mention" lists things this unit must not state (they are decided elsewhere).
- Write only the record itself. Never comment on the task, the facts, versions, these rules or the archive.
- No labels on a fact: never open with "Correction:", "Update:", "Confirmed:", "Quick correction" or "FYI". People
  correct, update and confirm in passing ("oh it's the 14th now, not the 12th", "yep that's the one"), and slots
  without facts talk about their own things in the same everyday way.
"""

FORMAT = {
    "message": """Messenger messages, one per slot, in slot order. Slots marked "reply to sN" answer that message;
"thread reply" is a Slack thread reply to it. "media" slots are a photo or file: write a short caption only when
"caption" is set, else an empty string. A bot slot is a short automated notice in that bot's style. Bursts: when one
author has several slots in a row, they split one thought over them. Reply JSON: {"units": [{"unit", "messages":
[{"slot", "text"}]}]}.""",
    "mail": """Email threads, one body per slot, in order. Write only the body: greeting, text, sign-off with the
first name. No signature block, no quoted earlier mail and no header lines (the script adds them). The first slot
sets the subject. A "forward" slot forwards an attachment: write a one-line note, then give the attachment's title
and its text (an invoice, a letter, a booking, a short report; 300-1200 characters). Reply JSON: {"units": [{"unit",
"subject", "messages": [{"slot", "text", "attachment_title", "attachment_text"}]}]} (empty strings when no
attachment).""",
    "calendar": """Calendar events. For each slot give a title (keep a given title), a location (a room, a place
name, or "Zoom") and a description (often empty, or one or two lines: agenda, what to bring). Reply JSON: {"units":
[{"unit", "events": [{"slot", "title", "location", "description"}]}]}.""",
    "document": """Documents as Markdown. Write the whole text in the given format's spirit: xlsx = a title line then
mostly pipe tables (several sheets as "## Sheet name" sections with a table each); pptx = "# " per slide with bullets;
docx and pdf = a titled document with headings, paragraphs and some lists or a table; md = working notes. The title
is the file name without extension (how people name files: "Q3 support staffing plan", "Kitchen quotes
comparison"), with no version label (the script adds those). Reply JSON: {"units": [{"unit", "title", "text"}]}.""",
    "transcript": """Transcripts made by speech recognition, for a Zoom call or a recorded phone call: one turn per
line of speech, speaker by name. Write it as recognition output, not as clean prose: mostly lower case, little
punctuation, fillers (um, uh, like, you know, sort of: at least two in every 100 words), false starts, people
cutting in ("--"), a few misheard words, small talk at the start and end, side topics. Reply JSON: {"units":
[{"unit", "title", "turns": [{"speaker", "text"}]}]}; speaker is the person's full name.""",
    "note": """Personal notes in an Obsidian vault, as Markdown: lists, half-sentences, checkboxes, [[links]] to
people or matters by name, sometimes a heading. A daily note is a log of that day. Reply JSON: {"units": [{"unit",
"title", "text", "tags": [...]}]}.""",
    "task": """Tasks in a work tracker: a short title, a description (what and why, acceptance points, links to
other work by name) and one text per listed comment, written by that comment's author. Reply JSON: {"units":
[{"unit", "title", "description", "comments": [{"index", "text"}]}]}.""",
}


def strings(*names: str) -> dict[str, Any]:
    return {name: {"type": "string"} for name in names}


def obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": sorted(props), "properties": props}


def arr(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


def schema(family: str) -> dict[str, Any]:
    slot_int = {"slot": {"type": "integer"}}
    unit = {
        "message": strings("unit") | {"messages": arr(obj(slot_int | strings("text")))},
        "mail": strings("unit", "subject")
        | {"messages": arr(obj(slot_int | strings("text", "attachment_title", "attachment_text")))},
        "calendar": strings("unit") | {"events": arr(obj(slot_int | strings("title", "location", "description")))},
        "document": strings("unit", "title", "text"),
        "transcript": strings("unit", "title") | {"turns": arr(obj(strings("speaker", "text")))},
        "note": strings("unit", "title", "text") | {"tags": arr({"type": "string"})},
        "task": strings("unit", "title", "description")
        | {"comments": arr(obj({"index": {"type": "integer"}} | strings("text")))},
    }[family]
    return obj({"units": arr(obj(unit))})


class Context:
    """World, specs and ledger as the writers need them."""

    def __init__(self, data: Path) -> None:
        self.data = data
        self.world = world_mod.load(data / "world")
        sealed = sealed_dir(data)
        self.units = [json.loads(line) for line in (sealed / "specs.jsonl").read_text().splitlines()]
        self.facts = {
            f["fact"]: f for f in (json.loads(line) for line in (sealed / "ledger.jsonl").read_text().splitlines())
        }
        self.people = {p["id"]: p for p in self.world["people"]}
        self.containers = {c["id"]: c for c in self.world["containers"]}
        self.subjects = {s["id"]: s for s in self.world["subjects"]}
        self.arcs = {a["id"]: a for a in self.world["arcs"]}
        self.senders = {s["id"]: s for s in self.world["mail_senders"]}
        self.by_unit = {u["unit"]: u for u in self.units}

    def name(self, pid: str) -> str:
        if pid in self.people:
            return str(self.people[pid]["name"])
        if pid.startswith("bot:"):
            return pid[4:]
        return pid

    def voice(self, pid: str) -> str:
        person = self.people.get(pid)
        if not person:
            return ""
        voice = person.get("voice") or {}
        bits = [str(person.get("role") or person.get("relation") or "")]
        if voice:
            bits.append(
                f"writes {voice.get('len', 'medium')}, typos {voice.get('typos', 0)}/2, emoji "
                f"{voice.get('emoji', 0)}/2, bursts {voice.get('bursts', 0)}/2; {voice.get('tone', '')}"
            )
        aliases = person.get("aliases") or []
        alias = f" (called {', '.join(aliases[:2])})" if aliases else ""
        return f"{person['name']}{alias}: " + "; ".join(b for b in bits if b)

    def subject_name(self, sid: str) -> str:
        if sid in self.subjects:
            return str(self.subjects[sid]["name"])
        return self.name(sid)

    def fact_line(self, entry: dict[str, Any]) -> str:
        fact = self.facts[entry["fact"]]
        if entry["role"] == "background":
            # Same "role: what = value" shape as a key fact, so the writer treats both alike (GV-1).
            if fact["value"]["type"] == "text":
                return f"background: {fact['about']}"
            return f"background: {fact['about']} = {show_value(fact['value'], self)}"
        hint = ""
        for st in fact["statements"]:
            if st.get("wording_hint") and st["role"] == entry["role"]:
                hint = f' (say it like: "{st["wording_hint"]}")'
                break
        value = fact["value"]
        if "item" in entry and isinstance(value["v"], list):
            shown = self.name(str(value["v"][entry["item"]]))
        else:
            shown = show_value(value, self)
        what = f"{self.subject_name(fact['subject'])} - {fact['attribute'].replace('_', ' ')}"
        return f"{entry['role']}: {what} = {shown}{hint}"

    def forbid_line(self, spec: dict[str, Any]) -> str:
        items = []
        for key in spec.get("forbid") or []:
            subject, _, attribute = key.rpartition(".")
            # Text values are ordinary phrases ("in progress"); naming them keeps the writer from using them (N1).
            words = sorted(
                {
                    str(f["value"]["v"])
                    for f in self.facts.values()
                    if f["subject"] == subject and f["attribute"] == attribute and f["value"]["type"] == "text"
                }
            )
            said = f" (avoid the words {', '.join(repr(w) for w in words[:3])})" if words else ""
            items.append(f"{self.subject_name(subject)}'s {attribute.replace('_', ' ')}{said}")
        return f"Do not mention: {'; '.join(items[:12])}" if items else ""


def show_value(value: dict[str, Any], ctx: Context | None = None) -> str:
    v, kind = value["v"], value["type"]
    if kind == "money":
        amount = float(v)
        return f"£{amount:,.2f}" if amount != int(amount) else f"£{int(amount):,}"
    if kind == "date":
        day = datetime.fromisoformat(str(v))
        return f"{day:%A} {day.day} {day:%B %Y}"
    if kind == "time":
        return f"{value.get('weekday', '')} {v}".strip()
    if kind == "person":
        if isinstance(v, list):
            return ", ".join(ctx.name(str(x)) if ctx else str(x) for x in v)
        return ctx.name(str(v)) if ctx else str(v)
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v)


def value_forms(value: dict[str, Any], ctx: Context) -> list[str]:
    """Loose forms a writer may use for a value; one must appear where the fact is stated."""
    v, kind = value["v"], value["type"]
    if kind == "money":
        amount = float(v)
        whole = int(amount)
        return [f"{whole:,}", str(whole), f"{amount:.2f}"] + ([f"{whole / 1000:g}k"] if whole >= 1000 else [])
    if kind == "count":
        words = [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ]
        return [str(v)] + ([words[int(v)]] if int(v) < len(words) else [])
    if kind == "time":
        hour, minute = (int(x) for x in str(v).split(":"))
        twelve = hour % 12 or 12
        return [str(v), f"{twelve}:{minute:02d}", f"{twelve}.{minute:02d}"] + (
            [f"{twelve}pm", f"{twelve}am", f"{twelve} pm", f"{twelve} o'clock", f"{twelve}"] if minute == 0 else []
        )
    if kind == "date":
        day = datetime.fromisoformat(str(v))
        return [str(day.day), f"{day.day}/{day.month}", f"{day:%b}"]
    if kind == "person":
        return [ctx.name(str(v)).split()[0]] if not isinstance(v, list) else []
    text = str(v).strip().lower()
    word = max(re.findall(r"[a-z0-9£]+", text) or [text], key=len)
    return [word]


def has_value(text: str, value: dict[str, Any], ctx: Context) -> bool:
    low = text.lower()
    return any(form.lower() in low for form in value_forms(value, ctx) if form)


# ---- G6 prompts --------------------------------------------------------------------------------------------------
def family(spec: dict[str, Any]) -> str:
    return str(spec["kind"])


def describe(spec: dict[str, Any], ctx: Context) -> str:
    kind = spec["kind"]
    container = ctx.containers.get(spec["container"], {})
    lines = [f"unit: {spec['unit']}", f"date: {spec['date']}"]
    arc = ctx.arcs.get(spec.get("arc") or "")
    if arc:
        lines.append(f"what is going on: {arc['title']}: {arc.get('summary', '')}")
    elif spec.get("topic"):
        lines.append(f"topic: {spec['topic']}")
    elif container.get("topics"):
        rng = random.Random(spec["unit"])  # noqa: S311  # nosec B311
        lines.append(
            "topics today (ordinary chat): "
            + ", ".join(rng.sample(container["topics"], min(2, len(container["topics"]))))
        )
    if kind == "message":
        lines.append(
            f"chat: {container.get('title')} ({spec['sub']}, {container.get('type')}): {container.get('purpose', '')}"
        )
    if kind == "mail":
        lines.append(f"mailbox: {spec['account']}")
    if kind == "document":
        lines.append(
            f"format: {spec.get('format')}, folder: {spec['slots'][0].get('native', {}).get('folder')}, "
            f"target length: about {spec['slots'][0]['len']} characters"
        )
        if spec.get("chain"):
            lines.append(
                "a working document that will be edited later: write it as it stands today; never mention versions, "
                "drafts, revisions or this instruction"
            )
        if spec["slots"][0].get("big"):
            lines.append("a large file: keep the prose to the target length; the script appends the data tables")
    if kind == "transcript":
        minutes = spec["slots"][0].get("duration_s", 600) // 60
        lines.append(
            f"{'Zoom meeting' if spec['sub'] == 'zoom' else 'recorded phone call'}, about {minutes} "
            f"minutes, target about {spec['slots'][0]['len']} characters in all"
        )
    if kind == "note":
        lines.append("daily note" if spec.get("daily") else "topic note")
    if kind == "calendar":
        cal = "work calendar" if spec["sub"] == "work" else "family calendar"
        lines.append(
            cal
            + (
                f", recurring series {spec.get('rrule')}, title {spec.get('title')!r}"
                if spec.get("series")
                else ", one-off events"
            )
        )
    people = sorted(
        {s["author"] for s in spec["slots"]}
        | set(spec.get("people") or [])
        | {p for s in spec["slots"] for p in s.get("to", []) + s.get("cc", [])}
    )
    voices = [ctx.voice(p) for p in people if p in ctx.people]
    if voices:
        lines.append("people:\n" + "\n".join(f"  {v}" for v in voices))
    forbid = ctx.forbid_line(spec)
    if forbid:
        lines.append(forbid)
    if kind == "document":
        # One text for the file; later versions are script edits, so their corrected values are not asked for.
        facts = [ctx.fact_line(f) for s, f in writer_facts(ctx, spec)]
        lines.append("facts in this document: " + (" | ".join(facts) if facts else "none"))
        return "\n".join(lines)
    lines.append("slots:")
    for slot in spec["slots"]:
        lines.append("  " + slot_line(spec, slot, ctx))
    return "\n".join(lines)


def writer_facts(ctx: Context, spec: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    from wcatbench.datasets.memory_r3.assemble import late_corrections

    late = {(at, new["fact"]) for at, _, new in late_corrections(ctx, spec)}
    return [(s, f) for s in spec["slots"] for f in s["facts"] if (s["slot"], f["fact"]) not in late]


def slot_line(spec: dict[str, Any], slot: dict[str, Any], ctx: Context) -> str:
    kind = spec["kind"]
    clock = slot["time"][11:16]
    head = f"s{slot['slot']} {clock} {ctx.name(slot['author'])}"
    bits = []
    if kind == "message":
        bits.append(f"{slot.get('len', 40)} chars")
        if slot.get("reply_to_slot") is not None:
            bits.append(("thread reply to" if slot.get("thread") else "reply to") + f" s{slot['reply_to_slot']}")
        if slot.get("media"):
            bits.append(f"media {slot['media']['type']}" + (", caption" if slot.get("caption") else ", no caption"))
        if slot.get("bot"):
            bits.append("bot")
    elif kind == "mail":
        head = f"s{slot['slot']} {slot['time'][:16]} from {ctx.name(slot['author'])} to " + ", ".join(
            ctx.name(p) for p in slot.get("to", [])
        )
        if slot.get("cc"):
            head += " cc " + ", ".join(ctx.name(p) for p in slot["cc"])
        bits.append(f"{slot.get('len', 400)} chars")
        if slot.get("forward"):
            bits.append(f"forward with a {slot['attachment']['format']} attachment")
    elif kind == "calendar":
        head = f"s{slot['slot']} {slot['time'][:16]}"
        bits.append("all day" if slot.get("all_day") else f"{slot.get('duration_min')} min")
        if slot.get("recurrence_id"):
            status = slot.get("native", {}).get("status", "CONFIRMED")
            bits.append(f"{'cancelled' if status == 'CANCELLED' else 'moved'} instance of {slot['recurrence_id'][:16]}")
        if slot.get("attendees"):
            bits.append("with " + ", ".join(ctx.name(p) for p in slot["attendees"]))
    elif kind == "task":
        head = (
            f"s0 created {slot.get('created', '')[:10]}, updated {slot['time'][:10]}, status {slot.get('status')},"
            f" assignee {ctx.name(slot.get('assignee', 'owner'))}"
        )
        bits.append(f"{slot.get('len')} chars")
        for n, comment in enumerate(slot.get("comments") or []):
            bits.append(f"comment {n} by {ctx.name(comment['author'])} on {comment['time'][:10]}")
    elif kind == "transcript":
        head = "s0 speakers: " + ", ".join(ctx.name(p) for p in slot.get("participants", []))
    else:
        head = f"s{slot['slot']}"
        if slot.get("len"):
            bits.append(f"{slot['len']} chars")
    facts = [ctx.fact_line(f) for f in slot["facts"]]
    return head + (f" [{'; '.join(bits)}]" if bits else "") + ("; facts: " + " | ".join(facts) if facts else "")


def unit_tokens(spec: dict[str, Any]) -> int:
    chars = sum(s.get("len", 0) for s in spec["slots"]) + 60 * len(spec["slots"])
    return int(chars / 3.6 * 1.2)


def g6_batches(ctx: Context, units: list[dict[str, Any]], out: Path) -> list[wq.Batch]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for spec in units:
        if spec["kind"] in ("payment", "call") or (spec["kind"] == "mail" and spec.get("mail_type") == "auto"):
            continue
        groups[family(spec)].append(spec)
    batches = []
    for fam, items in sorted(groups.items()):
        items.sort(key=lambda s: (s["container"], s["date"]))
        current: list[dict[str, Any]] = []
        tokens = 0
        for spec in items:
            cost = unit_tokens(spec)
            if current and (tokens + cost > BATCH_TOKENS or len(current) >= FAMILY_MAX_UNITS[fam]):
                batches.append(make_g6(ctx, fam, current, out))
                current, tokens = [], 0
            current.append(spec)
            tokens += cost
        if current:
            batches.append(make_g6(ctx, fam, current, out))
    return batches


def make_g6(ctx: Context, fam: str, specs: list[dict[str, Any]], out: Path) -> wq.Batch:
    digest = hashlib.sha256(",".join(s["unit"] for s in specs).encode()).hexdigest()[:10]
    batch_id = f"g6-{fam}-{digest}"
    prompt = (
        f"{STYLE}\nThe owner is {ctx.name('owner')}. Today in this archive is the unit's date.\n\n"
        f"{FORMAT[fam]}\n\nUnits:\n\n" + "\n\n".join(describe(s, ctx) for s in specs)
    )
    return wq.Batch(
        batch_id,
        "g6",
        prompt,
        schema(fam),
        out / f"{batch_id}.json",
        lambda reply: check_g6(reply, specs, ctx),
        {"units": [s["unit"] for s in specs], "family": fam},
    )


def check_g6(reply: dict[str, Any], specs: list[dict[str, Any]], ctx: Context) -> str:
    """Hard problems (missing unit or slot) fail the try; value misses are soft and only logged after the retry."""
    got = {u.get("unit"): u for u in reply.get("units", [])}
    hard, soft = [], []
    for spec in specs:
        unit = got.get(spec["unit"])
        if unit is None:
            hard.append(f"{spec['unit']} missing")
            continue
        texts = slot_texts(spec, unit)
        if spec["kind"] in ("message", "mail", "calendar"):
            want = {s["slot"] for s in spec["slots"]}
            if set(texts) != want:
                hard.append(f"{spec['unit']} slots {sorted(set(texts) ^ want)[:6]} differ")
                continue
        asked = {(s["slot"], f["fact"]) for s, f in writer_facts(ctx, spec)}
        for slot in spec["slots"]:
            text = texts.get(slot["slot"], "")
            if spec["kind"] == "message" and slot.get("len", 0) > 0 and not text.strip():
                hard.append(f"{spec['unit']} s{slot['slot']} empty")
            for entry in slot["facts"]:
                if (slot["slot"], entry["fact"]) not in asked:
                    continue
                if entry["role"] in FACT_ROLES and "item" not in entry:
                    fact = ctx.facts[entry["fact"]]
                    if not has_value(text, fact["value"], ctx):
                        soft.append(f"{spec['unit']} s{slot['slot']} {entry['fact']}")
    if hard:
        return "; ".join(hard)
    return "soft: value not found " + ", ".join(soft) if soft else ""


def slot_texts(spec: dict[str, Any], unit: dict[str, Any]) -> dict[int, str]:
    kind = spec["kind"]
    if kind == "message":
        return {int(m["slot"]): str(m["text"]) for m in unit.get("messages", [])}
    if kind == "mail":
        return {
            int(m["slot"]): str(m["text"]) + "\n" + str(m.get("attachment_text", "")) for m in unit.get("messages", [])
        }
    if kind == "calendar":
        return {int(e["slot"]): f"{e['title']}\n{e['location']}\n{e['description']}" for e in unit.get("events", [])}
    if kind == "transcript":
        return {0: "\n".join(f"{t['speaker']}: {t['text']}" for t in unit.get("turns", []))}
    if kind == "task":
        comments = "\n".join(str(c["text"]) for c in unit.get("comments", []))
        return {0: f"{unit.get('title', '')}\n{unit.get('description', '')}\n{comments}"}
    text = f"{unit.get('title', '')}\n{unit.get('text', '')}"
    return {s["slot"]: text for s in spec["slots"]}


# ---- G4 wording ----------------------------------------------------------------------------------------------------
G4_PROMPT = """{style}
The owner is {owner}. For each statement below, write a wording hint: how that speaker would say or write this fact in
that place (a message, a mail, a document line, a calendar entry, a payment reference, a transcript line), in their
own voice, 4-25 words. With the roles states, answers, corrects and contradicts the hint carries the value as given;
asks, confirms and implies follow the role rules above. Vary the wording: avoid repeating the subject's name in every
hint, use the aliases, pronouns and context people use.

Reply JSON: {{"facts": [{{"fact", "hints": [{{"index", "hint"}}]}}]}} with one hint per statement index.

{facts}
"""


def g4_batches(ctx: Context, fact_ids: list[str], out: Path) -> list[wq.Batch]:
    by_arc: dict[str, list[str]] = defaultdict(list)
    for fid in fact_ids:
        by_arc[str(ctx.facts[fid]["arc"])].append(fid)
    arcs = sorted(by_arc)
    batches = []
    for i in range(0, len(arcs), 2):
        group = arcs[i : i + 2]
        ids = [f for a in group for f in by_arc[a]]
        lines = []
        for arc_id in group:
            arc = ctx.arcs[arc_id]
            lines.append(f"arc {arc_id}: {arc['title']}: {arc.get('summary', '')}")
            for fid in by_arc[arc_id]:
                fact = ctx.facts[fid]
                subject = ctx.subjects.get(fact["subject"], {})
                lines.append(
                    f"  fact {fid}: {subject.get('name', fact['subject'])} (also: "
                    f"{', '.join(subject.get('aliases', []))}) - {fact['attribute']} = "
                    f"{show_value(fact['value'], ctx)} [{fact['status']}]; {fact.get('about', '')}"
                )
                for n, st in enumerate(fact["statements"]):
                    unit = ctx.by_unit[st["unit"]]
                    lines.append(f"    {n}: {st['role']} by {ctx.name(st['speaker'])} in {where(unit, ctx)}")
        digest = hashlib.sha256(",".join(ids).encode()).hexdigest()[:10]
        bid = f"g4-{digest}"
        sch = {
            "type": "object",
            "additionalProperties": False,
            "required": ["facts"],
            "properties": {
                "facts": arr(
                    obj(strings("fact") | {"hints": arr(obj({"index": {"type": "integer"}} | strings("hint")))})
                )
            },
        }
        prompt = G4_PROMPT.format(style=STYLE, owner=ctx.name("owner"), facts="\n".join(lines))
        batches.append(
            wq.Batch(
                bid,
                "g4",
                prompt,
                sch,
                out / f"{bid}.json",
                functools.partial(check_g4, ids=ids, ctx=ctx),
                {"facts": ids},
            )
        )
    return batches


def where(unit: dict[str, Any], ctx: Context) -> str:
    if unit["kind"] == "message":
        return f"{unit['sub']} chat {ctx.containers.get(unit['container'], {}).get('title')}"
    if unit["kind"] == "mail":
        return f"{unit['sub']} {'automated ' if unit.get('mail_type') == 'auto' else ''}mail"
    return f"{unit['kind']} ({unit['sub']})"


def check_g4(reply: dict[str, Any], ids: list[str], ctx: Context) -> str:
    got = {f.get("fact"): f for f in reply.get("facts", [])}
    missing = [f for f in ids if f not in got or len(got[f].get("hints", [])) < len(ctx.facts[f]["statements"])]
    return f"hints missing for {missing[:8]}" if missing else ""


# ---- G5 templates --------------------------------------------------------------------------------------------------
G5_PROMPT = """You write the fixed templates of automated emails for invented services, as test data. For each sender
write {low}-{high} templates: the different kinds of mail this sender really sends (order confirmation, shipped,
receipt, reminder, password reset, weekly digest, policy update, invite, cancellation ...). Each template has a
subject and a plain-text body in that service's house style: greeting, short blocks, footer with an unsubscribe or
help line, legal small print where real ones have it; bodies 400-1500 characters; newsletters longer. Mark slots the
script fills with these placeholders only: {{first_name}}, {{date}}, {{time}}, {{amount}}, {{item}}, {{place}},
{{ref}}, {{count}}, {{person}}, {{text}}. Every template has at least two placeholders, and across a sender's
templates use {{item}} plus the ones that fit (a receipt has {{amount}}, a booking {{date}} and {{time}} and
{{place}}). No real brands, no URLs, no phone numbers, no email addresses. British English.

Senders:
{senders}

Reply JSON: {{"senders": [{{"sender", "templates": [{{"kind", "subject", "body"}}]}}]}}.
"""
PLACEHOLDERS = ("first_name", "date", "time", "amount", "item", "place", "ref", "count", "person", "text")


def g5_batches(ctx: Context, out: Path) -> list[wq.Batch]:
    senders = sorted(ctx.senders.values(), key=lambda s: s["id"])
    sch = {
        "type": "object",
        "additionalProperties": False,
        "required": ["senders"],
        "properties": {
            "senders": arr(obj(strings("sender") | {"templates": arr(obj(strings("kind", "subject", "body")))}))
        },
    }
    batches = []
    for i in range(0, len(senders), 4):
        group = senders[i : i + 4]
        lines = "\n".join(
            f"- {s['id']}: {s['name']} ({s['category']}, {s['account']} mail): {s.get('summary', '')}" for s in group
        )
        bid = f"g5-{i // 4 + 1:02d}"
        ids = [s["id"] for s in group]
        batches.append(
            wq.Batch(
                bid,
                "g5",
                G5_PROMPT.format(low=5, high=8, senders=lines),
                sch,
                out / f"{bid}.json",
                functools.partial(check_g5, ids=ids),
                {"senders": ids},
            )
        )
    return batches


def check_g5(reply: dict[str, Any], ids: list[str]) -> str:
    got = {s.get("sender"): s.get("templates", []) for s in reply.get("senders", [])}
    problems = [f"{i}: {len(got.get(i, []))} templates" for i in ids if len(got.get(i, [])) < 5]
    return "; ".join(problems)


def merge_templates(ctx: Context, batch_dir: Path, target: Path) -> dict[str, Any]:
    templates: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(batch_dir.glob("g5-*.json")):
        reply = json.loads(path.read_text())["reply"]
        for sender in reply["senders"]:
            if sender["sender"] in ctx.senders:
                templates[sender["sender"]] = [
                    dict(
                        t,
                        id=f"{sender['sender']}-t{n + 1}",
                        slots=sorted(set(re.findall(r"\{(\w+)\}", t["subject"] + t["body"])) & set(PLACEHOLDERS)),
                    )
                    for n, t in enumerate(sender["templates"])
                ]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(templates, indent=2, ensure_ascii=False))
    return {"senders": len(templates), "templates": sum(len(v) for v in templates.values())}


# ---- steps -----------------------------------------------------------------------------------------------------------
def settings(args: Any, codex_workers: int | None = None) -> wq.Settings:
    return wq.Settings(
        codex_model=args.codex_model,
        effort=args.effort,
        claude_model=args.claude_model,
        codex_workers=codex_workers or args.codex_workers,
        claude_workers=args.claude_workers,
    )


def selected(ctx: Context, pilot: bool) -> list[dict[str, Any]]:
    return [u for u in ctx.units if u["pilot"]] if pilot else [u for u in ctx.units if "1x" in u["sizes"]]


def wording_facts(ctx: Context, units: list[dict[str, Any]]) -> list[str]:
    ids = {u["unit"] for u in units}
    return sorted(
        f["fact"]
        for f in ctx.facts.values()
        if f["shape"] not in ("background", "closed_world") and any(st["unit"] in ids for st in f["statements"])
    )


def apply_wording(ctx: Context, batch_dir: Path) -> int:
    count = 0
    for path in sorted(batch_dir.glob("g4-*.json")):
        reply = json.loads(path.read_text())["reply"]
        for item in reply["facts"]:
            fact = ctx.facts.get(item["fact"])
            if not fact:
                continue
            for hint in item["hints"]:
                index = int(hint["index"])
                if 0 <= index < len(fact["statements"]):
                    fact["statements"][index]["wording_hint"] = hint["hint"]
                    count += 1
    write_sealed(
        sealed_dir(ctx.data) / "ledger.jsonl",
        "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in ctx.facts.values()),
    )
    return count


def step(name: str, args: Any, ledger: llm.Ledger, out_root: Path) -> dict[str, Any]:
    ctx = Context(args.data)
    shared = args.data / "written" / "batches"
    if name == "templates":
        result = wq.run(g5_batches(ctx, shared), ledger, settings(args), shared.parent / "status-g5.csv")
        result["merged"] = merge_templates(ctx, shared, args.data / "templates" / "mail.json")
        return result
    if name == "wording":
        facts = wording_facts(ctx, selected(ctx, args.pilot))
        result = wq.run(g4_batches(ctx, facts, shared), ledger, settings(args), shared.parent / "status-g4.csv")
        result["hints"] = apply_wording(ctx, shared)
        return result
    if name == "write":
        out = out_root / "written" / "batches"
        batches = g6_batches(ctx, selected(ctx, args.pilot), out)
        return wq.run(batches, ledger, settings(args), out.parent / "status-g6.csv")
    from wcatbench.datasets.memory_r3 import assemble

    return assemble.run(ctx, out_root, args.pilot, args.seed)


def measure(args: Any, ledger: llm.Ledger) -> dict[str, Any]:
    """PL-8: Codex at each concurrency in `--waves`, one call per worker per wave, on real G5 and G4 work (at most
    60 calls). Per call: output tokens over wall seconds; per wave: all output tokens over the wave's wall time."""
    ctx = Context(args.data)
    shared = args.data / "written" / "batches"
    jobs = [
        b
        for b in g5_batches(ctx, shared) + g4_batches(ctx, wording_facts(ctx, selected(ctx, True)), shared)
        if not wq.done(b)
    ]
    waves = [int(w) for w in args.waves.split(",")]
    if sum(waves) > 60:
        raise ValueError("PL-8 allows at most 60 calls")
    print("warming the pinned Codex (npx cache) with one probe call", flush=True)  # noqa: T201
    llm.codex("Reply with the word ok.", args.codex_model, "low", ledger, "pl8-warm", "pl8-warm")
    report: dict[str, Any] = {"waves": [], "model": args.codex_model, "effort": args.effort}
    for size in waves:
        if not disk_ok():
            report["stopped"] = "disk under 3 GB"
            break
        wave, jobs = jobs[:size], jobs[size:]
        if len(wave) < size:
            report["note"] = f"wave {size} had only {len(wave)} jobs"
        started = time.monotonic()
        result = wq.run(
            wave,
            ledger,
            wq.Settings(
                codex_model=args.codex_model, effort=args.effort, codex_workers=size, claude_workers=0, attempts=1
            ),
            shared.parent / f"status-pl8-{size}.csv",
        )
        wall = time.monotonic() - started
        rows = usage_rows(args.data / "usage.csv", {f"{b.id}#1" for b in wave})
        per_call = [
            r["output_tokens"] / r["wall_seconds"] for r in rows if r["wall_seconds"] > 0 and r["status"] == "ok"
        ]
        report["waves"].append(
            {
                "concurrency": size,
                "calls": len(rows),
                "ok": sum(r["status"] == "ok" for r in rows),
                "errors": sum(r["status"] == "error" for r in rows),
                "blocked": sum(r["status"] == "blocked" for r in rows),
                "wall_seconds": round(wall, 1),
                "output_tokens": sum(r["output_tokens"] for r in rows),
                "tok_s_per_call_median": round(sorted(per_call)[len(per_call) // 2], 1) if per_call else None,
                "tok_s_per_call_min": round(min(per_call), 1) if per_call else None,
                "tok_s_aggregate": round(sum(r["output_tokens"] for r in rows) / wall, 1) if wall else None,
                "call_seconds_median": sorted(r["wall_seconds"] for r in rows)[len(rows) // 2] if rows else None,
                "limit_text": result.get("limit_text", ""),
                "details": sorted({r["detail"][:120] for r in rows if r["status"] != "ok"}),
            }
        )
        print(json.dumps(report["waves"][-1]), flush=True)  # noqa: T201
    path = args.data / "pilot" / "pl8.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2))
    return report


def usage_rows(path: Path, units: set[str]) -> list[dict[str, Any]]:
    with path.open() as handle:
        rows = [r for r in csv.DictReader(handle) if r["unit"] in units]
    return [
        dict(r, output_tokens=int(r["output_tokens"] or 0), wall_seconds=float(r["wall_seconds"] or 0)) for r in rows
    ]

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
import zlib
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3 import disk_ok, sealed_dir, textcheck, write_sealed
from wcatbench.datasets.memory_r3 import queue as wq
from wcatbench.datasets.memory_r3 import senders as senders_mod
from wcatbench.datasets.memory_r3 import world as world_mod

BATCH_TOKENS = 6500
FAMILY_MAX_UNITS = {"message": 8, "mail": 5, "calendar": 20, "document": 3, "transcript": 2, "note": 8, "task": 14}
FACT_ROLES = ("states", "answers", "corrects", "contradicts")
# Text read at the moment it is sent: relative dates ("tomorrow") resolve from the record's own time.
LIVE_KINDS = ("message", "mail", "transcript")

STYLE = """You write records of one fictional British person's archive (work and private life, 2024-2026) as test
data for a search benchmark. Everything is invented but must read like the real thing: British English, as real
people write it, each person in their own voice (given as a voice card). Rules:
- Use only the people, organisations and places named in the task. Never write phone numbers, email addresses, URLs,
  postcodes, card, account or sort-code numbers: a script adds those where needed. No real brands, shops, apps,
  banks, public bodies, celebrities or public figures.
- No Markdown bold, italics or highlighting on any value or name.
- Each slot has a target length in characters: stay within about 40 % of it. Short slots are short (in a chat, a
  reaction like "ok", "ta", "haha yes" is fine). A slot that carries a fact may run up to twice its target, so the
  fact sits in a real sentence.
- A slot may carry facts. Roles: states = say the value, often in passing; asks = ask about it without giving the
  value; answers = give the value in reply; corrects = correct an earlier value to this one; confirms = refer back to
  it or confirm it ("done", "the one Priya sent"), the value may or may not be repeated; implies = make it follow
  without saying it outright; contradicts = state this other value as if sure. With states, answers, corrects and
  contradicts, the value appears at least
  once in that slot, in one of the forms offered for it. Never put a fact's value in a slot that does not carry it.
- Weave each fact into the conversation in the voice of that chat or thread: give it a reason, a reaction or a
  follow-up, and let the turns around it lead up to it or answer it (a question before, an "ah good" or a next step
  after). A fact slot is never just the value on its own line, and never a value with nothing around it that says
  why it is being said here.
- Dates as people write them: pick from the forms offered for the slot ("Tue 21st", "21 Oct", "21/10"), the one this
  person in this chat would use. Never write a date as weekday + day + month + year or as day + month + year in
  messages, mail or transcripts. Times the same way ("half 8", "8.30", "7pm").
- Every fact sits inside an ordinary sentence that fits the chat: a reply, a plan, a moan, a remark ("it's 12 of us
  now, which is plenty", "parking is £8 there, daylight robbery"), in whatever tense the chat is in. The value in one
  of the forms offered, not hedged (no "about", "around", "roughly", "mid-"). Never a bare fragment or label line
  ("Colours: 17.", "Photo the stain: 16 pics"). The text before "=" describes the fact; it is not wording.
- A list fact is said as a list or as an addition to one ("jacket, vest and the trail shoes", "Byron's on the panel
  too"), never as "X is the top one" or "X is now the top": that reads as one value replacing another.
- A fact slot sounds like the slots around it: no extra emphasis, no "yes", "paid" or "confirmed" unless that chat
  would really say it. Confirmations vary: "done", "sorted", "that's in", "booked", "all good", a thumbs-up word, or
  just the next step.
- Every slot reads like real chat or mail, facts or not. People drop in times, small counts, prices and short dates
  all the time ("the 8:12", "2 flat whites", "page 40", "the 47", "Thu 14th", "back at 6:30pm", "half 6", "on
  12/3", "1,200 steps", "order 4417"). A slot marked "aside: number" carries one such throwaway detail about
  something unrelated to any fact; "aside: price" carries a throwaway price with "£", small or large ("£20 for
  parking", "£45", "£1,450 for the boiler", "nearly 2k on flights", "£12.99"); a slot marked "aside: slip" makes
  and fixes a small slip about such a thing ("Thursday, I meant", "wrong chat, ignore", "actually it's the other
  one"). These invented details are never a value from "Do not mention" and never restate a fact of the unit.
- A fact slot marked "aside: as a check" puts its value as a quick check or in passing, still saying the value
  ("still Sat 12th for the trip, yes?", "jacket, vest and the shoes, that's the list isn't it", "so 7.30 then?").
- Slots without facts mostly tell rather than ask: news, plans, opinions, small updates, as often about now and
  what is coming ("the boiler man is here Thu", "it's £12 a head") as about what happened. At most one in four is a
  question.
- A text value (a status such as "wound down", a stage, a choice) keeps its own words and tense in the text: "the
  rota's wound down now", never "winding the rota down".
- "Do not mention" lists things this unit must not state (they are decided elsewhere).
- Write only the record itself. Never comment on the task, the facts, versions, these rules or the archive.
- Never self-correct, doubt or change a fact value you were given (no "actually it's the 27th, I'd copied the earlier
  one" after stating it); only a corrects slot changes a value. Slips are only about invented throwaway details.
- No labels on a fact: never open with "Correction:", "Update:", "Confirmed:", "Quick correction" or "FYI". People
  correct in passing, each in their own way: "they've moved it to the 14th", "hang on, it's the 14th", "oh wait, I
  had that wrong", "turns out it's the 14th", "scrap Tuesday", "my brain, the other one", "no, Thursday". No two
  corrections or slips in a batch open the same way, at most one opens with "sorry" or "ignore", and the old value
  need not be named. Name the thing itself when you change it. Slips about throwaway details use the same everyday
  words as corrections ("the earlier one", "instead", "moved").
- In every slot, fact or not, never write "the figure", "the date" or "make that": name the thing itself ("the
  quote", "the trip", "the deposit").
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
name, or "Zoom") and a description: often empty, or one or two lines of invite text (an agenda point, "dial-in in
the invite", the room, what to bring); never a chat line, a correction or a note to someone. A fact on an event is
its own title, time or place ("Book club - moved to Thursday this month" as the title of that very event), never a
line about something else in the description. Reply JSON: {"units":
[{"unit", "events": [{"slot", "title", "location", "description"}]}]}.""",
    "document": """Documents as Markdown, written as a person's working file: the author and the purpose are given,
and the file serves that purpose (a quote comparison, a rota, a checklist for the move, a plan for a meeting). Write
in the given format's spirit: xlsx = a title line then mostly pipe tables (several sheets as "## Sheet name" sections
with a table each); pptx = "# " per slide with short bullets; docx and pdf = a titled document with headings, short
paragraphs, lists and a table where one helps; md = working notes. Prefer lists, fragments, tables and short lines;
a working file may be unfinished (a TODO, an empty cell, "tbc", a line that trails off). Table cells hold the value
only ("£1,280", "Tue 21/10", "Priya"), never the row label again. A value sits where a working file keeps it: a
table row with real columns (item | supplier | cost | due), a checklist item, a running note; never a lone "Label:
value" line. Write no derived figure (a total, a net, a balance, a count of rows) computed from the facts' values:
a later version changes a value and the derived figure would go stale. Never talk about the file itself: no "this
document", "this draft", "version one sets", "(v4)" or "as of this revision". No reflective or motivational lines
("Clarity is not coldness"), no closing summary. Dates in short forms ("21 Oct", "21/10/25", "Tue 21st"). The title
is the file name without extension (how people name files: "Q3 support staffing plan", "Kitchen quotes
comparison"), with no version label (the script adds those). Reply JSON: {"units": [{"unit", "title", "text"}]}.""",
    "transcript": """Transcripts made by speech recognition, for a Zoom call or a recorded phone call: one turn per
line of speech, speaker by name. Write it as recognition output, not as clean prose: mostly lower case, little
punctuation, fillers (um, uh, like, you know, sort of, I mean: at least three in every 100 words), false starts and
restarts ("we could-- no we should"), repeated words, people cutting in ("--"), a few misheard words, short turns
mixed with long ones. No emoji, no "lol" or "haha" (laughter is not transcribed), no smileys. Open the way people
do at that hour: a greeting that fits the start time ("morning" only before noon, "afternoon" after), someone
joining late, small talk, or straight into it; never a mic check like "can you hear me" unless something really is
wrong with the line. At most one or two people greet, then straight in; not everyone says hello in turn. Small
talk at the end, side topics. Reply JSON: {"units": [{"unit", "title", "turns":
[{"speaker", "text"}]}]}; speaker is the person's full name.""",
    "note": """Personal notes in an Obsidian vault, as Markdown, written by the owner for the owner: lists,
half-sentences, checkboxes, [[links]] to people or matters by name, sometimes a heading, abbreviations, an
unfinished line. No essays, no reflective or motivational lines, no talk about the note itself. A daily note is a
log of that day. Tags are single tokens without spaces ("Fenner-Close", "kitchen"). Reply JSON: {"units": [{"unit",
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
        self.senders = senders_mod.all_senders(self.world)
        self.by_unit = {u["unit"]: u for u in self.units}

    def name(self, pid: str) -> str:
        if pid in self.people:
            return str(self.people[pid]["name"])
        if pid.startswith("bot:"):
            return pid[4:]
        return pid

    def voice(self, pid: str, spoken: bool = False) -> str:
        person = self.people.get(pid)
        if not person:
            return ""
        voice = person.get("voice") or {}
        bits = [str(person.get("role") or person.get("relation") or "")]
        if voice and spoken:
            # Typing traits (emoji, typos, bursts) put emoji into transcripts (RISK-2); speech keeps only the tone.
            bits.append(str(voice.get("tone", "")))
        elif voice:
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

    def fact_line(self, entry: dict[str, Any], at: str | None = None, fixed: bool = False, exact: bool = False) -> str:
        """`at` is the slot's own time, so dates can be offered as "tomorrow" or "Tuesday"; `fixed` text (documents,
        tasks, calendar, notes) is read long after it is written and gets dated forms only; `exact` gives one form."""
        fact = self.facts[entry["fact"]]
        # One path for key and background facts (lead, after rounds 14-15): the same role words, line shape and
        # forms, and no G4 "say it like" hint for anyone: hints carried a deciding voice ("I'd rather", "agreed")
        # that GV-3 found mostly in evidence, and "Sorry"/"paid" before that (review 2, BUG-5). Only `what` differs
        # in source: background has no attribute, so its own words name it.
        role = said_role(entry)
        value = fact["value"]
        if fact["shape"] == "background":
            what = str(fact["about"])
            if value["type"] == "text":
                return f"{role}: {what}"
        else:
            what = f"{self.subject_name(fact['subject'])} - {fact['attribute'].replace('_', ' ')}"
        if "item" in entry and isinstance(value["v"], list):
            shown = self.name(str(value["v"][entry["item"]]))
        elif exact:
            # Later versions of a chain document are script edits that swap this exact text (assemble.revise).
            shown = f'"{doc_form(value, self)}" (written exactly so)'
        elif role in FACT_ROLES:
            shown = _one_of(value, self, at, fixed)
        else:
            shown = brief_value(value, self)
        return f"{role}: {what} = {shown}"

    def forbid_line(self, spec: dict[str, Any]) -> str:
        items = []
        for key in spec.get("forbid") or []:
            subject, _, attribute = key.rpartition(".")
            # Text values are ordinary phrases ("in progress"); naming them keeps the writer from using them (N1).
            words = sorted(
                {
                    str(word)
                    for f in self.facts.values()
                    if f["subject"] == subject and f["attribute"] == attribute and f["value"]["type"] == "text"
                    for word in (f["value"]["v"] if isinstance(f["value"]["v"], list) else [f["value"]["v"]])
                }
            )
            said = f" (avoid the words {', '.join(repr(w) for w in words[:3])})" if words else ""
            items.append(f"{self.subject_name(subject)}'s {attribute.replace('_', ' ')}{said}")
        return f"Do not mention: {'; '.join(items[:12])}" if items else ""


def said_role(entry: dict[str, Any]) -> str:
    """The role the writer is told: a background fact takes the voice G3 drew for it (`say`), never "background"."""
    return str(entry.get("say") or "states") if entry["role"] == "background" else str(entry["role"])


def _one_of(value: dict[str, Any], ctx: Context, at: str | None, fixed: bool) -> str:
    return "one of: " + " / ".join(f'"{f}"' for f in spoken_forms(value, ctx, at, fixed))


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
    return f"{v}%" if value.get("unit") == "%" else str(v)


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
        if value.get("unit") == "%":
            return [f"{v}%", f"{v} per cent", f"{v} percent"]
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


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def brief_value(value: dict[str, Any], ctx: Context) -> str:
    """The value for the writer's own understanding (asks, confirms, implies), without the full-form date."""
    if value["type"] == "date":
        # A form the other roles get too (BUG-8): "Thu 27 Aug" here was copied into text only keys had.
        return spoken_forms(value, ctx)[0]
    return show_value(value, ctx)


def relative_day(day: datetime, at: str) -> list[str]:
    """Only within six days: "next Tuesday" and "Tuesday week" are read differently by different people (BUG-3)."""
    delta = (day.date() - datetime.fromisoformat(at).date()).days
    name = f"{day:%A}"
    if delta == 0:
        return ["today"]
    if delta == 1:
        return ["tomorrow", name]
    if delta == -1:
        return ["yesterday", name]
    return [name] if abs(delta) <= 6 else []


def doc_form(value: dict[str, Any], ctx: Context) -> str:
    if value["type"] == "date":
        day = datetime.fromisoformat(str(value["v"]))
        return f"{day.day} {day:%b}"
    if value["type"] == "time":
        return str(value["v"])
    return show_value(value, ctx)


def spoken_forms(value: dict[str, Any], ctx: Context, at: str | None = None, fixed: bool = False) -> list[str]:
    """Forms a person uses for a value (BUG-1): never the full-form date. One list for every role, key or background
    (review 3, BUG-8: "Thu 27th" was offered to keys only and grep found evidence by it at lift 2.6). Every date form
    names a weekday or a month, so A1 and the keys can pin it."""
    v, kind = value["v"], value["type"]
    if kind == "date":
        day = datetime.fromisoformat(str(v))
        th = ordinal(day.day)
        forms = [f"{day:%a} {th}", f"{day.day} {day:%b}", f"{day.day}/{day.month}", f"{day:%a} the {th}"]
        # The writer takes the first form offered: d/m third was written in 0.4 % of background records and 5 % of
        # evidence (round 16), so half the slots, for every fact, are offered it first.
        if zlib.crc32(f"{v}:{at}".encode()) % 2:
            forms.insert(0, forms.pop(2))
        return forms
    if kind == "time":
        hour, minute = (int(x) for x in str(v).split(":"))
        twelve = hour % 12 or 12
        nxt = (hour + 1) % 12 or 12
        said = {0: f"{twelve} o'clock", 15: f"quarter past {twelve}", 30: f"half {twelve}", 45: f"quarter to {nxt}"}
        half = "pm" if hour >= 12 else "am"
        forms = [f"{twelve}.{minute:02d}" if minute else f"{twelve}{half}", f"{twelve}:{minute:02d}{half}"]
        if minute in said:
            forms.insert(0, said[minute])
        forms.append(str(v))
        if value.get("weekday"):
            # A recurring slot's weekday goes in as its own words ("Wednesdays at half 7"), not glued to the time:
            # "Wed 6:30pm" was a key-only form (BUG-8).
            forms = [f"{f} on {value['weekday']}s" for f in forms[:2]] + forms
        return list(dict.fromkeys(forms))
    if kind == "money":
        exact = show_value(value, ctx)
        return [exact, exact.lstrip("£")]
    if kind == "count":
        return value_forms(value, ctx)
    return [show_value(value, ctx)]


def has_value(text: str, value: dict[str, Any], ctx: Context, at: str | None = None, fixed: bool = False) -> bool:
    low = text.lower()
    forms = value_forms(value, ctx)
    if value["type"] == "date":
        forms += spoken_forms(value, ctx, at, fixed)
    if value["type"] == "time":
        forms += spoken_forms(dict(value, weekday=None), ctx)
    return any(form.lower() in low for form in forms if form)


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
    if spec.get("genre"):
        # Added background (G8 GV-1): the genre evidence of this kind had and background lacked.
        lines.append(f"this record: {spec['genre']}")
    elif spec.get("topic"):
        lines.append(f"topic: {spec['topic']}")
    elif container.get("topics"):
        rng = random.Random(spec["unit"])  # noqa: S311  # nosec B311
        lines.append(
            "topics today (ordinary chat): "
            + ", ".join(rng.sample(container["topics"], min(2, len(container["topics"]))))
        )
    near = [ctx.arcs[a]["title"] for a in spec.get("near_arcs") or [] if a in ctx.arcs]
    if near and kind in ("message", "mail"):
        lines.append(
            "also going on in this chat: "
            + "; ".join(near)
            + " (some of the talk may touch it in passing, its people and plans, without any detail from 'Do not "
            "mention')"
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
        purpose = arc["title"] if arc else spec.get("topic") or "the author's own use"
        lines.append(f"author: {ctx.name(spec['slots'][0]['author'])}; the file is for: {purpose}")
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
            f"{'Zoom meeting' if spec['sub'] == 'zoom' else 'recorded phone call'} starting at "
            f"{spec['slots'][0]['time'][11:16]}, about {minutes} minutes, target about {spec['slots'][0]['len']} "
            "characters in all"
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
    voices = [ctx.voice(p, spoken=kind == "transcript") for p in people if p in ctx.people]
    if voices:
        lines.append("people:\n" + "\n".join(f"  {v}" for v in voices))
    forbid = ctx.forbid_line(spec)
    if forbid:
        lines.append(forbid)
    if kind == "document":
        # One text for the file; later versions are script edits, so their corrected values are not asked for.
        at, chain = spec["slots"][0]["time"], bool(spec.get("chain"))
        facts = [ctx.fact_line(f, at, fixed=True, exact=chain) for s, f in writer_facts(ctx, spec)]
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
        size = slot.get("len", 40)
        keyed = any(said_role(f) in FACT_ROLES for f in slot["facts"])
        bits.append(f"{size}-{max(2 * size, 80)} chars" if keyed and size < 80 else f"{size} chars")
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
    if kind in ("message", "mail") and (mark := aside(spec, slot)):
        bits.append(mark)
    facts = [ctx.fact_line(f, slot["time"], fixed=kind not in LIVE_KINDS) for f in slot["facts"]]
    return head + (f" [{'; '.join(bits)}]" if bits else "") + ("; facts: " + " | ".join(facts) if facts else "")


# Round 14: evidence still had "£" 0.25 vs 0.10, a colon time 0.19 vs 0.09 and "?" as a top cue.
ASIDE_MONEY, ASIDE_NUMBER, ASIDE_SLIP, KEY_AS_CHECK = 0.24, 0.56, 0.12, 0.12


def aside(spec: dict[str, Any], slot: dict[str, Any]) -> str:
    """Fact-free chat and mail had 1 digit in 106 messages and no self-correction, so a digit or "sorry" marked a
    fact (review 2, BUG-5). A seeded share of them gets a throwaway number or slip; asking the writer for a rate
    instead gives no stable one. Short slots ("ok", "ha") have no room for either in real chat."""
    if slot.get("bot") or slot.get("forward") or slot.get("len", 40) < 25:
        return ""
    if slot.get("media") and not slot.get("caption"):
        return ""
    draw = random.Random(f"{spec['unit']}:{slot['slot']}").random()  # noqa: S311  # nosec B311
    if any(said_role(f) in ("states", "confirms", "answers") for f in slot["facts"]):
        # Round 10: evidence stated ("the kit list is …") and noise asked ("? " was WhatsApp's top non-evidence
        # cue), so a quarter of key statements come as a check that still carries the value.
        return "aside: as a check" if draw < KEY_AS_CHECK else ""
    if slot["facts"]:
        return ""
    if draw < ASIDE_MONEY:
        # Round 10: "£" and round amounts were evidence cues (0.19 vs 0.09).
        return "aside: price"
    if draw < ASIDE_NUMBER:
        return "aside: number"
    return "aside: slip" if draw < ASIDE_NUMBER + ASIDE_SLIP else ""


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
        functools.partial(check_g6, specs=specs, ctx=ctx),
        {"units": [s["unit"] for s in specs], "family": fam},
    )


def check_g6(reply: dict[str, Any], specs: list[dict[str, Any]], ctx: Context) -> str:
    """Hard problems (missing unit or slot) fail the try. Value misses and text problems (full-form dates, bare value
    turns, transcript slips) are soft: the batch is retried once, then kept with the problems logged."""
    got = {u.get("unit"): u for u in reply.get("units", [])}
    hard: list[str] = []
    soft = text_problems(reply, specs)
    for spec in specs:
        unit = got.get(spec["unit"])
        if unit is None:
            hard.append(f"{spec['unit']} missing")
            continue
        texts = slot_texts(spec, unit)
        spaced = [str(t) for t in unit.get("tags") or [] if re.search(r"\s", str(t).strip())]
        if spaced:
            # Obsidian tags take no spaces; assemble.vault_tag joins them, this asks the writer first.
            soft.append(f"{spec['unit']} tag with a space {spaced[0]!r}")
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
                fact = ctx.facts[entry["fact"]]
                items = fact["value"]["v"]
                shown = ctx.name(str(items[entry["item"]])) if "item" in entry and isinstance(items, list) else ""
                if shown and shown.lower() not in text.lower():
                    # Review 2, f0567: one list item was never said, so the key held a value no record states.
                    soft.append(f"{spec['unit']} s{slot['slot']} {entry['fact']} item '{shown}' not found")
                checked = entry["role"] in FACT_ROLES and "item" not in entry
                live = spec["kind"] not in LIVE_KINDS
                if checked and not has_value(text, fact["value"], ctx, slot["time"], live):
                    soft.append(f"{spec['unit']} s{slot['slot']} {entry['fact']} value not found")
    if hard:
        return "; ".join(hard)
    return "soft: " + "; ".join(soft) if soft else ""


def text_problems(reply: dict[str, Any], specs: list[dict[str, Any]]) -> list[str]:
    """BUG-1, RISK-2, DEBT-1 on written text. Mail attachments (invoices, letters) may carry a full-form date."""
    got = {u.get("unit"): u for u in reply.get("units", [])}
    problems: list[str] = []
    said: list[str] = []
    noise: list[str] = []
    keyed: list[str] = []
    for spec in specs:
        unit = got.get(spec["unit"])
        if unit is None:
            continue
        kind = spec["kind"]
        if kind == "message":
            for m in unit.get("messages", []):
                slot = next((s for s in spec["slots"] if s["slot"] == int(m["slot"])), None)
                if not slot or slot.get("bot"):
                    continue
                roles = {f["role"] for f in slot["facts"]}
                if not roles:
                    noise.append(str(m["text"]))
                elif roles & set(FACT_ROLES):
                    keyed.append(str(m["text"]))
        if kind in ("message", "mail"):
            bodies = {int(m["slot"]): str(m["text"]) for m in unit.get("messages", [])}
            if kind == "mail" and bodies:
                bodies[min(bodies)] = f"{unit.get('subject', '')}\n{bodies[min(bodies)]}"
        elif kind == "transcript":
            bodies = {0: "\n".join(str(t["text"]) for t in unit.get("turns", []))}
        else:
            bodies = {}
        said += bodies.values()
        slots = {s["slot"]: s for s in spec["slots"]}
        for n, text in bodies.items():
            if textcheck.full_dates(text):
                problems.append(f"{spec['unit']} s{n} full-form date {textcheck.full_dates(text)[0]!r}")
            slot = slots.get(n)
            if kind == "message" and slot and bare_fact_slot(slot) and textcheck.only_value(text):
                problems.append(f"{spec['unit']} s{n} is only a value ({text.strip()!r}); weave it into a sentence")
        if kind == "transcript":
            hour = int(spec["slots"][0]["time"][11:13])
            turns = [str(t["text"]) for t in unit.get("turns", [])]
            problems += [f"{spec['unit']} {p}" for p in textcheck.transcript_slips(turns, hour)]
    if textcheck.formulaic_corrections(said) > 1:
        problems.append("the 'X now, not Y' correction shape is used more than once")
    if textcheck.bare_noise(noise, keyed):
        problems.append("no digit in any fact-free message while fact messages have them; follow the asides")
    return problems


def bare_fact_slot(slot: dict[str, Any]) -> bool:
    """A fact slot that must not be a bare value. An answer to a question may be ("half 8" after "what time?")."""
    return bool({f["role"] for f in slot["facts"]} & {"states", "corrects", "contradicts", "background"})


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
hint, use the aliases, pronouns and context people use. Each statement has its own date: write a date value as that
speaker would on that day ("the 21st", "21/10", "Tue 21st", "tomorrow" when it is; in documents, tasks and calendar
entries a short dated form like "21 Oct" or "Tue 21st"), never as weekday + day + month + year.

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
                    f"{brief_value(fact['value'], ctx)} [{fact['status']}]; {fact.get('about', '')}"
                )
                for n, st in enumerate(fact["statements"]):
                    unit = ctx.by_unit[st["unit"]]
                    slot = next((s for s in unit["slots"] if s["slot"] == st["slot"]), unit["slots"][0])
                    lines.append(
                        f"    {n}: {st['role']} by {ctx.name(st['speaker'])} in {where(unit, ctx)} on "
                        f"{slot['time'][:10]} ({datetime.fromisoformat(slot['time']):%a})"
                    )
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
    if missing:
        return f"hints missing for {missing[:8]}"
    dated = [f for f in ids if any(textcheck.full_dates(str(h.get("hint", ""))) for h in got[f]["hints"])]
    return f"soft: full-form date in hints for {dated[:8]}" if dated else ""


# ---- G5 templates --------------------------------------------------------------------------------------------------
G5_PROMPT = """You write the fixed templates of automated emails for invented services, as test data. For each sender
write {low}-{high} templates: the different kinds of mail this sender really sends (order confirmation, shipped,
receipt, reminder, password reset, weekly digest, policy update, invite, cancellation ...). The first template is
the sender's everyday mail (most of its mail uses it), never a cancellation. Each template has a subject and a
plain-text body in that service's house style: greeting, short blocks, footer with an unsubscribe or help line, legal
small print where real ones have it; bodies 400-1500 characters; newsletters longer. Mark slots the script fills
with these placeholders only: {{first_name}}, {{date}}, {{date_past}}, {{time}}, {{amount}}, {{item}}, {{place}},
{{ref}}, {{count}}, {{person}}, {{text}}. Every template has at least two placeholders and {{item}} in most.

Every filled template must read as one true email, so each template carries its own fill lists:
- "kind": what the mail is, from the list in the schema. A cancellation says something was cancelled.
- "item": 3-8 things this template names (for a dentist's reminder "check-up", "hygienist appointment"), as they
  would appear after "your" or "the", without "your"/"the". Bare nouns: never repeat a word the template puts right
  before {{item}} ("assigned the {{item}}" with item "assigned module" reads "assigned the assigned module"). All
  items of one template cost about the same, inside its amount range.
- "text": 3-6 short phrases that fit this template's {{text}} line and its kind: a receipt's status is "payment
  received", never "shortlist ready"; a confirmation's is "confirmed", never "cancelled". [] if it has no {{text}}.
- "amount_low", "amount_high": the GBP range of the {{amount}} in this template (a deposit 50-300, a hosting invoice
  200-4000; a new boiler is never £42). 0 and 0 if it has no {{amount}}.
- "count_low", "count_high": the plausible range of {{count}} here (a workshop booking 1-4 places, a licence
  invoice 5-200 seats). 0 and 0 if it has no {{count}}.
- "carries": the fact keys listed for this sender (below) whose value reads correctly in this template's
  placeholder: a "cancelled" value only in a cancellation, a status in a status update, a list of items in a details
  line, a deposit amount in a deposit or invoice mail. Check every example value of a key: a key with "waitlisted"
  and "confirmed" among its values goes into a status update, not a confirmation. A template has one {{text}}
  line, so every text key it carries must read right after that line's label ("Club hours: {{text}}" carries
  club hours, never the weeks attended); give a text key of another meaning its own template. A list never sits
  after "Status:". [] when none fit or the sender lists none.
Per sender also a "vocabulary": "item" 6-12 things it names in general, "text" 4-8 notice phrases, "place" 2-6
invented places it has (a branch, clinic room, venue, depot) or [] if none (a sender with no places never uses
{{place}}), "amount_low"/"amount_high" its overall charge range (0 and 0 if it never charges).

Placeholders: {{amount}} already includes the pound sign ("£12.99"): never write "£{{amount}}". {{person}} is a full
name. {{count}} is a bare number: write it only after a label ("Places: {{count}}", "Seats: {{count}}"), never
before a noun and never "(s)". {{date}} is an upcoming date, after the email was sent (an appointment, a due date, a
delivery day); {{date_past}} is a date before the email was sent (received on, paid on, reported on, ordered on).
Never put {{date}} after past-tense wording. Either may or may not name the weekday. {{time}} is a time like 09:30.
{{text}} sits where a short phrase reads well ("Status: {{text}}", "Note from the team: {{text}}").
Each template uses only the placeholders that kind of mail would really show. Across one sender's templates, use
each of {{amount}}, {{date}}, {{time}}, {{count}}, {{person}}, {{text}} and {{item}} at least once (and {{place}} if
it has places). Senders marked "organisation" must have all eight, and every fact key listed for them in "carries"
of at least one template that has the key's placeholder (the part after the colon); add a template for a key that
fits none (a cancellation notice for a "cancelled" value). Never write a listed example value into a template's
fixed text. Place {{person}} as a named contact ("Your contact: {{person}}") and {{count}} as a labelled quantity.
No real brands, no URLs, no phone numbers, no email addresses. British English.

Senders:
{senders}

Reply JSON: {{"senders": [{{"sender", "vocabulary": {{"item", "text", "place", "amount_low", "amount_high"}},
"templates": [{{"kind", "subject", "body", "item", "text", "amount_low", "amount_high", "count_low", "count_high",
"carries"}}]}}]}}.
"""
PLACEHOLDERS = ("first_name", "date", "date_past", "time", "amount", "item", "place", "ref", "count", "person", "text")
NEEDED = ("amount", "date", "time", "count", "person", "text", "item")
KINDS = (
    "confirmation",
    "reminder",
    "receipt",
    "invoice",
    "statement",
    "cancellation",
    "change",
    "status_update",
    "dispatch",
    "invitation",
    "digest",
    "alert",
    "account",
    "policy",
    "other",
)


def sender_keys(ctx: Context) -> dict[str, dict[str, list[str]]]:
    """Sender id -> fact key ("attribute:placeholder") -> up to three example values its automated mail carries, so
    G5 writes a template whose wording fits each (BUG-4: "Status: cancelled" in a confirmation)."""
    from wcatbench.datasets.memory_r3.assemble import key_slot

    out: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for unit in ctx.units:
        if unit.get("mail_type") != "auto":
            continue
        for slot in unit["slots"]:
            for entry in slot["facts"]:
                if entry["role"] == "background":
                    continue
                fact = ctx.facts[entry["fact"]]
                key = f"{fact['attribute']}:{key_slot(fact, slot['time'])}"
                seen = out[unit["sender"]].setdefault(key, [])
                shown = show_value(fact["value"], ctx)[:80]
                # Every status a text key takes ("waitlisted" as well as "confirmed") decides which mail can carry it.
                if shown not in seen and len(seen) < (8 if fact["value"]["type"] == "text" else 3):
                    seen.append(shown)
    return dict(out)


def g5_batches(ctx: Context, out: Path) -> list[wq.Batch]:
    senders = sorted(ctx.senders.values(), key=lambda s: s["id"])
    keys = sender_keys(ctx)
    words = {k: arr({"type": "string"}) for k in ("item", "text", "place")}
    money = {k: {"type": "number"} for k in ("amount_low", "amount_high")}
    ranges = {k: {"type": "number"} for k in ("amount_low", "amount_high", "count_low", "count_high")}
    template = obj(
        strings("subject", "body")
        | {"kind": {"type": "string", "enum": list(KINDS)}}
        | {k: arr({"type": "string"}) for k in ("item", "text", "carries")}
        | ranges
    )
    sch = {
        "type": "object",
        "additionalProperties": False,
        "required": ["senders"],
        "properties": {
            "senders": arr(obj(strings("sender") | {"vocabulary": obj(words | money), "templates": arr(template)}))
        },
    }
    batches = []
    # An organisation writes alone: four of them in one reply dropped the fact keys or whole senders. Batch ids
    # name the organisation, so a ledger rerun that moves keys never shifts which senders a finished batch holds.
    services = [s for s in senders if not s["id"].startswith("ms-org-")]
    groups = {f"g5-{i // 4 + 1:02d}": services[i : i + 4] for i in range(0, len(services), 4)}
    groups |= {f"g5-{s['id'].removeprefix('ms-')}": [s] for s in senders if s["id"].startswith("ms-org-")}
    for bid, group in groups.items():
        lines = []
        for s in group:
            line = (
                f"- {s['id']}: {s['name']} ({s['category']}, {s['account']} mail"
                f"{', organisation' if s['id'].startswith('ms-org-') else ''}): {s.get('summary', '')}"
            )
            own = keys.get(s["id"]) or {}
            if own:
                line += "\n  Fact keys (key: example values): " + "; ".join(
                    f"{k}: {' | '.join(v)}" for k, v in sorted(own.items())
                )
            lines.append(line)
        ids = [s["id"] for s in group]
        batches.append(
            wq.Batch(
                bid,
                "g5",
                G5_PROMPT.format(low=5, high=8, senders="\n".join(lines)),
                sch,
                out / f"{bid}.json",
                functools.partial(check_g5, ids=ids, keys={sid: keys.get(sid) or {} for sid in ids}),
                {"senders": ids},
            )
        )
    return batches


def template_slots(template: dict[str, Any]) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", template["subject"] + template["body"]))


def broken(template: dict[str, Any]) -> bool:
    rest = re.sub(r"\{\w+\}", "", template["subject"] + template["body"])
    return "{" in rest or "}" in rest


def repair(text: str) -> str:
    """Close a placeholder G5 left half-written ("The {item planned for", "item} planned")."""
    text = re.sub(r"\{(\w+)(?![\w}])", lambda m: f"{{{m[1]}}}" if m[1] in PLACEHOLDERS else m[0], text)
    return re.sub(r"(?<![{\w])(\w+)\}", lambda m: f"{{{m[1]}}}" if m[1] in PLACEHOLDERS else m[0], text)


def carried(template: dict[str, Any], keys: dict[str, Any]) -> list[str]:
    """The sender's fact keys a template carries in a placeholder it has; a bare attribute counts for its key."""
    named = {str(c).strip().strip("{}") for c in template.get("carries") or []}
    slots = template_slots(template)
    return sorted(k for k in keys if (k in named or k.split(":")[0] in named) and k.split(":")[1] in slots)


def sender_gaps(sender_id: str, entry: dict[str, Any]) -> list[str]:
    """Placeholders a sender's templates lack: an organisation carries key facts of every type, a service only
    filler, so only an organisation's gaps would drop a key fact."""
    used = set().union(*(template_slots(t) for t in entry.get("templates", [])))
    needed = set(NEEDED)
    if sender_id.startswith("ms-org-") or (entry.get("vocabulary") or {}).get("place"):
        needed.add("place")
    return sorted(needed - used)


def check_g5(reply: dict[str, Any], ids: list[str], keys: dict[str, dict[str, list[str]]] | None = None) -> str:
    """A service's missing placeholders are not retried (G3 gives key facts only to organisations); merge_templates
    reports them. Every fact key of a sender needs a template that carries it in the key's placeholder."""
    got = {s.get("sender"): s for s in reply.get("senders", [])}
    hard: list[str] = []
    for sid in ids:
        entry = got.get(sid) or {}
        templates = entry.get("templates", [])
        vocab = entry.get("vocabulary") or {}
        if len(templates) < 5:
            hard.append(f"{sid}: {len(templates)} templates")
            continue
        if len(vocab.get("item", [])) < 6 or len(vocab.get("text", [])) < 4:
            hard.append(f"{sid}: vocabulary too short")
        low, high = vocab.get("amount_low", 0), vocab.get("amount_high", 0)
        if low < 0 or high < low:
            hard.append(f"{sid}: amount range {low}-{high}")
        unknown = set().union(*(template_slots(t) for t in templates)) - set(PLACEHOLDERS)
        if unknown:
            hard.append(f"{sid}: unknown placeholders {sorted(unknown)}")
        if not vocab.get("place") and any("place" in template_slots(t) for t in templates):
            hard.append(f"{sid}: {{place}} without places")
        if templates[0].get("kind") == "cancellation":
            hard.append(f"{sid}: the everyday template is a cancellation")
        for n, t in enumerate(templates):
            slots = template_slots(t)
            if "text" in slots and not t.get("text"):
                hard.append(f"{sid} t{n + 1}: {{text}} without a text list")
            if "(s)" in t.get("body", "") + t.get("subject", ""):
                hard.append(f"{sid} t{n + 1}: '(s)'")
            if broken(t):
                hard.append(f"{sid} t{n + 1}: a placeholder without its closing brace")
        own = (keys or {}).get(sid) or {}
        gaps = sender_gaps(sid, entry)
        # Only an organisation that carries fact keys needs every placeholder; one without keys sends noise only, and
        # a forced {count} there failed three rounds in a row.
        if gaps and sid.startswith("ms-org-") and own:
            hard.append(f"{sid}: no template with {gaps}")
        from wcatbench.datasets.memory_r3.assemble import unit_fits

        uncarried = [k for k in own if not any(k in carried(t, own) and unit_fits(k, t) for t in templates)]
        if uncarried:
            hard.append(f"{sid}: no template carries {uncarried}")
        fixed = " ".join(t.get("subject", "") + " " + t.get("body", "") for t in templates).lower()
        copied = [v for vs in own.values() for v in vs if len(v) > 12 and v.lower() in fixed]
        if copied:
            hard.append(f"{sid}: example values in fixed text {copied[:3]}")
    return "; ".join(hard)


def merge_templates(ctx: Context, batch_dir: Path, target: Path) -> dict[str, Any]:
    """`mail.json`: sender id -> {"vocabulary", "templates"} (each template with its id and slots)."""
    merged: dict[str, dict[str, Any]] = {}
    keys = sender_keys(ctx)
    for path in sorted(batch_dir.glob("g5-*.json")):
        batch = json.loads(path.read_text())
        for sender in batch["reply"]["senders"]:
            # Only the senders the batch was asked for: a reply may describe a neighbour too.
            if sender["sender"] in ctx.senders and sender["sender"] in batch["meta"]["senders"]:
                merged[sender["sender"]] = {
                    "vocabulary": sender.get("vocabulary") or {},
                    "templates": [
                        dict(
                            t,
                            # The filled amount carries its own sign, so a written "£{amount}" would show "££".
                            subject=t["subject"].replace("£{amount}", "{amount}"),
                            body=t["body"].replace("£{amount}", "{amount}"),
                            id=f"{sender['sender']}-t{n + 1}",
                            slots=sorted(template_slots(t) & set(PLACEHOLDERS)),
                            carries=carried(t, keys.get(sender["sender"]) or {}),
                        )
                        for n, t in enumerate(
                            dict(raw, subject=repair(raw["subject"]), body=repair(raw["body"]))
                            for raw in sender["templates"]
                        )
                        # "The {item planned for" printed a raw brace in 2 evidence mails; one G5 cannot close is
                        # dropped.
                        if not broken(t)
                    ],
                }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(merged, indent=2, ensure_ascii=False))
    gaps = {sid: g for sid, entry in merged.items() if (g := sender_gaps(sid, entry))}
    carries = {sid: {k for t in entry["templates"] for k in t["carries"]} for sid, entry in merged.items()}
    uncarried = {sid: missing for sid, own in keys.items() if (missing := sorted(set(own) - carries.get(sid, set())))}
    return {
        "senders": len(merged),
        "templates": sum(len(v["templates"]) for v in merged.values()),
        "without_sender": sorted(set(ctx.senders) - set(merged)),
        "gaps": gaps,
        # Fact keys the ledger gives a sender that no template carries: G3 changed after G5, so rerun those senders'
        # batches (move g5-org-<name>.json aside).
        "uncarried": uncarried,
    }


# ---- steps -----------------------------------------------------------------------------------------------------------
def settings(args: Any, codex_workers: int | None = None) -> wq.Settings:
    return wq.Settings(
        codex_model=args.codex_model,
        effort=args.effort,
        claude_model=args.claude_model,
        codex_workers=codex_workers or args.codex_workers,
        claude_workers=args.claude_workers,
    )


def selected(ctx: Context, pilot: bool, added: str = "") -> list[dict[str, Any]]:
    if added:
        # Only units one addbg wave promoted after a written corpus: no written record is redone, and two waves
        # written at once never share a batch.
        return [u for u in ctx.units if u.get("added") == added and "1x" in u["sizes"]]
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
        batches = g6_batches(ctx, selected(ctx, args.pilot, getattr(args, "added", "")), out)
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

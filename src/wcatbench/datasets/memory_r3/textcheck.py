"""Script checks on G6 text: full-form dates, chat turns that are only a value, formulaic corrections, and transcript
slips (emoji, "lol", a greeting that does not fit the hour). The pilot review (BUG-1) found full-form dates in evidence
and background messages but never in noise, so they marked evidence for any reader.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
WEEKDAYS = "Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
ORD = r"(?:st|nd|rd|th)?"
MONTH = rf"(?:{MONTHS}|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?)"
DAY_NAME = rf"(?:(?:{WEEKDAYS}|Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun),?\s+)"
FULL_DATE = re.compile(
    rf"\b{DAY_NAME}?(?:the\s+)?\d{{1,2}}{ORD}\s+(?:of\s+)?{MONTH},?\s+(?:19|20)\d\d\b"
    rf"|\b{DAY_NAME}?{MONTH}\s+\d{{1,2}}{ORD},?\s+(?:19|20)\d\d\b"
)

SHORT_DAY = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?"
SHORT_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
VALUE_ONLY = re.compile(
    rf"""^(?:(?:on|at|by|the|it's|its|is|for|from|about|around|£)\s*)*(?:
        (?:{SHORT_DAY}\s*,?\s*)?(?:the\s+)?\d{{1,2}}{ORD}(?:\s+(?:of\s+)?{SHORT_MONTH})?(?:\s+\d{{4}})?
      | {SHORT_DAY}
      | \d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?
      | \d{{1,2}}[:.]\d\d\s*(?:am|pm)?
      | \d{{1,2}}\s*(?:am|pm|o'clock)
      | half\s+\d{{1,2}}
      | £?\d[\d,]*(?:\.\d\d)?k?
    )$""",
    re.IGNORECASE | re.VERBOSE,
)
DASHES = chr(0x2013) + chr(0x2014)
CORRECTION_FORMULA = re.compile(r"\bnow,?\s+not\b", re.IGNORECASE)
EMOJI = re.compile("[\U0001f300-\U0001faff☀-➿]")
LOL = re.compile(r"\b(?:lol|lmao|haha+)\b", re.IGNORECASE)
GREETED = r"(?:^\W*(?:hi|hey|hello|and)?\W*(?:good\s+)?{0}\b|\b{0}\s+(?:all|everyone|folks|team|guys)\b)"
MORNING = re.compile(GREETED.format("morning"), re.IGNORECASE)
AFTERNOON = re.compile(GREETED.format("(?:afternoon|evening)"), re.IGNORECASE)
# RISK-2 (review 2): 6 of 8 Zoom calls opened with every attendee greeting in turn.
HELLO = re.compile(r"\W*(?:hi|hey|hiya|hello|(?:good\s+)?(?:morning|afternoon|evening))\b", re.IGNORECASE)


QUOTE_HEADER = re.compile(r"^On .{5,80} wrote:\s*$", re.MULTILINE)

# The cues of the second pilot review (BUG-5): GV-1's style family read the role off these.
DIGIT = re.compile(r"\d")
CORRECTION = re.compile(
    r"\b(?:ignore|sorry|not the earlier|i meant|scratch that|my mistake|my bad|wrong (?:day|chat|one|date|time))\b",
    re.IGNORECASE,
)
HEDGE = re.compile(r"\b(?:about|around|roughly|approximately)\b|\bmid-\w", re.IGNORECASE)
CUES = ("full_date", "digit", "correction", "hedge")


def full_dates(text: str) -> list[str]:
    return [m.group(0) for m in FULL_DATE.finditer(text)]


def own_text(text: str) -> str:
    """A mail body without the quoted earlier mail, whose "On Tue, 11 Nov 2025 at 14:02, X wrote:" the script adds."""
    match = QUOTE_HEADER.search(text)
    return text[: match.start()] if match else text


def only_value(text: str) -> bool:
    """A turn whose whole text is a date, a time or an amount, give or take a preposition and punctuation."""
    core = text.strip(" \t\n.!?,;:()-" + DASHES)
    return bool(core) and VALUE_ONLY.match(core) is not None


def formulaic_corrections(texts: list[str]) -> int:
    return sum(1 for t in texts if CORRECTION_FORMULA.search(t))


def transcript_slips(turns: list[str], hour: int) -> list[str]:
    problems = []
    joined = "\n".join(turns)
    if EMOJI.search(joined):
        problems.append("emoji in a transcript")
    if LOL.search(joined):
        problems.append("'lol' or 'haha' in a transcript")
    opening = turns[:4]
    if hour >= 12 and any(MORNING.search(t) for t in opening):
        problems.append(f"'morning' greeting at {hour}:00")
    if hour < 12 and any(AFTERNOON.search(t) for t in opening):
        problems.append(f"'afternoon/evening' greeting at {hour}:00")
    if re.search(r"can (?:you|everyone) hear me", "\n".join(opening), re.IGNORECASE):
        problems.append("'can you hear me' opener")
    if sum(bool(HELLO.match(t)) for t in turns[:6]) >= 3:
        problems.append("three or more greetings in the opening; one or two, then straight in")
    return problems


def record_role(tags: list[dict[str, str]]) -> str:
    """Evidence = any tag other than background; background = background tags only; noise = no tag."""
    if not tags:
        return "noise"
    return "background" if all(t["role"] == "background" for t in tags) else "evidence"


def style_cues(text: str) -> dict[str, bool]:
    return {
        "full_date": bool(full_dates(text)),
        "digit": bool(DIGIT.search(text)),
        "correction": bool(CORRECTION.search(text)),
        "hedge": bool(HEDGE.search(text)),
    }


def cue_rates(records_path: Path, tags_path: Path) -> dict[str, dict[str, dict[str, int]]]:
    """Per kind and role: records, and records with each cue of `style_cues`. Script-written records (automated mail,
    payments, calls) are filled from templates, so they are left out."""
    by_record: dict[str, list[dict[str, str]]] = defaultdict(list)
    for line in tags_path.read_text().splitlines():
        tag = json.loads(line)
        by_record[tag["record"]].append(tag)
    counts: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    for line in records_path.read_text().splitlines():
        rec: dict[str, Any] = json.loads(line)
        if rec.get("writer") == "script":
            continue
        role = record_role(by_record.get(rec["id"], []))
        cues = style_cues(own_text(rec["text"]))
        for kind in (rec["kind"], "all"):
            counts[kind][role]["records"] += 1
            counts[kind][role].update(cue for cue, hit in cues.items() if hit)
    return {
        kind: {role: {k: counts[kind][role][k] for k in ("records", *CUES)} for role in sorted(counts[kind])}
        for kind in sorted(counts)
    }


def full_date_rates(records_path: Path, tags_path: Path) -> dict[str, dict[str, dict[str, int]]]:
    return {
        kind: {role: {"records": c["records"], "full_date": c["full_date"]} for role, c in roles.items()}
        for kind, roles in cue_rates(records_path, tags_path).items()
    }


def bare_noise(noise: list[str], evidence: list[str]) -> bool:
    """A batch whose fact slots carry digits while its many chatty fact-free slots carry none (BUG-5). Short slots
    ("ok", "ha") are left out: they have no room for a number in real chat either."""
    chatty = [t for t in noise if len(t) >= 25]
    if len(chatty) < 12 or any(DIGIT.search(t) for t in chatty):
        return False
    return sum(bool(DIGIT.search(t)) for t in evidence) >= 2


if __name__ == "__main__":
    import sys

    print(json.dumps(cue_rates(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))  # noqa: T201

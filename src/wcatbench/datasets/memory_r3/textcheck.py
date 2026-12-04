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


QUOTE_HEADER = re.compile(r"^On .{5,80} wrote:\s*$", re.MULTILINE)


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
    return problems


def record_role(tags: list[dict[str, str]]) -> str:
    """Evidence = any tag other than background; background = background tags only; noise = no tag."""
    if not tags:
        return "noise"
    return "background" if all(t["role"] == "background" for t in tags) else "evidence"


def full_date_rates(records_path: Path, tags_path: Path) -> dict[str, dict[str, dict[str, int]]]:
    """Per kind and role: records, and records with a full-form date. Script-written records (automated mail,
    payments, calls) use full-form dates by template, so they are left out."""
    by_record: dict[str, list[dict[str, str]]] = defaultdict(list)
    for line in tags_path.read_text().splitlines():
        tag = json.loads(line)
        by_record[tag["record"]].append(tag)
    total: dict[str, Counter[str]] = defaultdict(Counter)
    dated: dict[str, Counter[str]] = defaultdict(Counter)
    for line in records_path.read_text().splitlines():
        rec: dict[str, Any] = json.loads(line)
        if rec.get("writer") == "script":
            continue
        role = record_role(by_record.get(rec["id"], []))
        for kind in (rec["kind"], "all"):
            total[kind][role] += 1
            dated[kind][role] += bool(full_dates(own_text(rec["text"])))
    return {
        kind: {role: {"records": total[kind][role], "full_date": dated[kind][role]} for role in sorted(total[kind])}
        for kind in sorted(total)
    }


if __name__ == "__main__":
    import sys

    print(json.dumps(full_date_rates(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))  # noqa: T201

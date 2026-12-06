"""The scriptable items of the bench-preflight checklists (owner rule 2026-12-05) that no other check covers:

- L1 leaked labels and tool text: the attribute name "background" said in a background fact's line, fact ids, model
  boilerplate, markdown or JSON, prompt words, recorder headers (audit R-2, R-4).
- G1 garbage: empty records, empty or unnamed transcript turns, emoji and a trailing "x" or "lol" in spoken turns,
  a doubled mail greeting or sign-off (audit R-4, R-6).
- G2 settings: a "morning" greeting after noon or an "evening" one before 15:00, a transcript speaker outside its
  participants, a mail greeting naming a known person who is neither a recipient nor in the unit (audit R-1, R-5).
- S1 held-out seal: held-out folders 700 and their files 600, partition.json 600, and no held-out id in the open
  questions/ or checks/ files.
- J1 judge controls, data side: a key with an older value carries it as a stale form, and no stale form is also a
  form of the current value (the stale verdict would then mark a right answer wrong).
- GV-4 digit share of fact records against records with no fact, per kind (coordinator amendment 2026-12-05:
  non-fact chat lines carry digits about 25-35 % of the time). Report-only until the lead confirms its class.

Problems name record or question ids only, never text, so write() can seal the held-out ones."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions import sets as qsets
from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import Round, group_of, visible_text

from .answers import question_keys
from .common import _ID, config, heldout_ids, load, result, set_keys, write

LEAKS = {
    "fact id": re.compile(r"\bf(?:_\d{2,}|\d{4})\b"),
    "model boilerplate": re.compile(
        r"\bas an ai\b|\bas a language model\b|^\s*here(?: is|'s) (?:the|a|your) "
        r"(?:rewrite|rewritten|message|conversation|draft|thread|email|transcript)\b",
        re.I | re.M,
    ),
    "markdown or json": re.compile(r"```|\*\*\w|^\s*[\[{]\s*\"", re.M),
    "prompt words": re.compile(r"\b(?:must-say|voice card|wording hint|turn-by-turn|fact line)\b", re.I),
    "recorder header": re.compile(r"\brec-(?:zoom|phone)\b", re.I),
}
BACKGROUND = re.compile(r"\bbackground\b", re.I)
EMOJI = re.compile("[\U0001f300-\U0001faff☀-➿⭐✅❤\U0001f000-\U0001f2ff]")
TRAILING_X = re.compile(r"(?:\s+x+|\blol)[\s.!]*$", re.I)
TURN = re.compile(r"^([^:\n]{1,60}):[ \t]*(.*)$", re.M)
OPENING = r"^(?:[^:\n]{1,60}:\s*)?(?:(?:um|uh|oh|hi|hey|ok|okay|right|so|and),?\s+)*(?:good\s+)?"
MORNING = re.compile(OPENING + r"morning\b", re.I)
EVENING = re.compile(OPENING + r"evening\b", re.I)
GREETING = re.compile(r"^\s*(?:hi|hello|hey|dear|morning|afternoon|evening)\s+([A-Za-z][a-z]+)\b", re.I)
GROUP_WORDS = {"all", "team", "everyone", "folks", "guys", "both", "there", "again", "again,"}


def l1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    if not data.corpus:
        return write(data, result("L1", False, 0, None, 0, [], skipped="no corpus yet"))
    problems, found = [], Counter()
    for record in data.corpus:
        text = visible_text(record)
        for name, rx in LEAKS.items():
            if rx.search(text):
                found[name] += 1
                problems.append(f"{record['id']}: {name}")
        if BACKGROUND.search(text) and said_background(data, record):
            found["attribute name 'background'"] += 1
            problems.append(f"{record['id']}: says the attribute name 'background'")
    return write(data, result("L1", not problems, 0, dict(found), len(data.corpus), problems))


def l1_prefix(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    """A chat message that opens with "<Full Name>: " (coordinator 2026-12-05): a bug in our writer, not a text
    oddity, so it blocks while the rest of L1 reports (owner ruling 2026-12-05). A transcript's turns do by format."""
    data = load(size_dir, sealed_dir)
    if not data.corpus:
        return write(data, result("L1-prefix", False, 0, None, 0, [], skipped="no corpus yet"))
    cast = {str(p.get("name")) for p in data.world.get("people") or []}
    cast |= {str(r.get("author")) for r in data.corpus if " " in str(r.get("author") or "")}
    problems = []
    for record in data.corpus:
        body = str(record.get("text") or "").lstrip()
        if record["kind"] == "message" and ":" in body[:80] and body.split(":", 1)[0] in cast:
            problems.append(f"{record['id']}: speaker label")
    return write(data, result("L1-prefix", not problems, 0, None, len(data.corpus), problems))


def said_background(data: Round, record: dict[str, Any]) -> bool:
    """The record states a background fact whose own description has no word "background"."""
    for fid, role in data.tags_by_record.get(record["id"], []):
        fact = data.facts.get(fid) or {}
        if (
            role != "copy_of"
            and fact.get("attribute") == "background"
            and not BACKGROUND.search(str(fact.get("about") or ""))
        ):
            return True
    return False


def g1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    if not data.corpus:
        return write(data, result("G1", False, 0, None, 0, [], skipped="no corpus yet"))
    problems, found = [], Counter()

    def flag(record: dict[str, Any], what: str) -> None:
        found[what] += 1
        problems.append(f"{record['id']}: {what}")

    for record in data.corpus:
        text = str(record.get("text") or "")
        # A photo, sticker or voice note with no caption is a normal chat message.
        media = (record.get("metadata") or {}).get("media")
        if not text.strip() and not media and record["kind"] not in ("payment", "call", "calendar"):
            flag(record, "empty text")
        if record["kind"] == "transcript":
            turns = TURN.findall(text)
            if text.strip() and not turns:
                flag(record, "transcript without named turns")
            if any(not said.strip() for _who, said in turns):
                flag(record, "empty transcript turn")
            if any(EMOJI.search(said) for _who, said in turns):
                flag(record, "emoji in a spoken turn")
            if any(TRAILING_X.search(said) for _who, said in turns):
                flag(record, "trailing 'x' or 'lol' in a spoken turn")
        if group_of(record) == "mail.human":
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if len(lines) >= 2 and GREETING.match(lines[0]) and lines[0].lower() == lines[1].lower():
                flag(record, "mail greeting said twice")
            first = str(record.get("author") or "").split(" ")[0].lower()
            if first and sum(1 for line in lines[-4:] if line.lower().strip(",.") == first) >= 2:
                flag(record, "mail sign-off said twice")
    return write(data, result("G1", not problems, 0, dict(found), len(data.corpus), problems))


def g2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    if not data.corpus:
        return write(data, result("G2", False, 0, None, 0, [], skipped="no corpus yet"))
    first_names, by_address = people(data)
    cast: dict[str, set[str]] = {}
    for record in data.corpus:
        cast.setdefault(str(record.get("unit")), set()).add(str(record.get("author") or "").split(" ")[0].lower())
    problems, found = [], Counter()

    def flag(record: dict[str, Any], what: str) -> None:
        found[what] += 1
        problems.append(f"{record['id']}: {what}")

    for record in data.corpus:
        text = str(record.get("text") or "")
        meta = record.get("metadata") or {}
        hour = local_hour(str(record.get("timestamp") or ""))
        opening = text.lstrip()[:80]
        if hour is not None and record["kind"] in ("message", "transcript", "mail"):
            if hour >= 12 and MORNING.match(opening):
                flag(record, "'morning' greeting after 12:00")
            if hour < 15 and EVENING.match(opening):
                flag(record, "'evening' greeting before 15:00")
        if record["kind"] == "transcript" and meta.get("participants"):
            allowed = {str(p).strip().lower() for p in meta["participants"]}
            if {who.strip().lower() for who, _ in TURN.findall(text)} - allowed:
                flag(record, "speaker outside the participants")
        if group_of(record) == "mail.human":
            named = GREETING.match(text)
            to = [str(a).lower() for a in [*(meta.get("to") or []), *(meta.get("cc") or [])]]
            if named and to and all(a in by_address for a in to):
                name = named.group(1).lower()
                known = {by_address[a] for a in to} | cast.get(str(record.get("unit")), set())
                if name in first_names and name not in GROUP_WORDS and name not in known:
                    flag(record, "mail greeting names someone outside the recipients and the unit")
    return write(data, result("G2", not problems, 0, dict(found), len(data.corpus), problems))


def people(data: Round) -> tuple[set[str], dict[str, str]]:
    """First names of every world person, and each known address to its owner's first name."""
    names, addresses = set(), {}
    for person in data.world.get("people") or []:
        first = str(person.get("name") or "").split(" ")[0].lower()
        names.add(first)
        for address in ((person.get("accounts") or {}).get("email") or {}).values():
            addresses[str(address).lower()] = first
    return names, addresses


def local_hour(stamp: str) -> int | None:
    try:
        return datetime.fromisoformat(stamp).hour
    except ValueError:
        return None


def s1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    problems = []
    for part in qsets.heldout_names():
        folder = sealed_dir / part
        if not folder.exists():
            continue
        if folder.stat().st_mode & 0o777 != 0o700:
            problems.append(f"sealed/{part}: folder mode {oct(folder.stat().st_mode & 0o777)}, want 0o700")
        for path in folder.rglob("*"):
            if path.is_file() and path.stat().st_mode & 0o777 != 0o600:
                problems.append(f"sealed/{part}/{path.relative_to(folder)}: mode {oct(path.stat().st_mode & 0o777)}")
    partition = sealed_dir / "partition.json"
    if partition.exists() and partition.stat().st_mode & 0o777 != 0o600:
        problems.append(f"sealed/partition.json: mode {oct(partition.stat().st_mode & 0o777)}, want 0o600")
    sealed_ids = heldout_ids(data)
    records = set(data.records)
    scanned, shared = 0, []
    for folder in (data.root / "questions", data.root / "checks"):
        for path in sorted(folder.rglob("*")) if folder.exists() else []:
            if not path.is_file() or path.suffix not in (".json", ".jsonl", ".md", ".csv", ".txt"):
                continue
            scanned += 1
            ids = set(_ID.findall(path.read_text(errors="replace")))
            hits = ids & sealed_ids
            # Lead ruling 2026-12-05: a corpus record that holds both a dev and a held-out fact is visible to every
            # contestant anyway; the seal protects held-out questions, keys and picks. Such records are reported.
            if hits & records:
                shared.append(f"{path.relative_to(data.root)}: {len(hits & records)} records shared with held-out")
            hits -= records
            if hits:
                # A count, never the ids: this line is written to the open checks folder.
                problems.append(f"{path.relative_to(data.root)}: {len(hits)} held-out ids in an open file")
    leaks = dev_holds_heldout(data)
    value = {"open files scanned": scanned, "shared records (reported)": shared}
    out = result("S1", not problems and not leaks, 0, value, scanned, problems + leaks + shared)
    counts = {"seal": len(problems), "dev holds a held-out value": len(leaks), "shared records": len(shared)}
    return write(data, out | {"problem_counts_by_rule": counts})


def dev_holds_heldout(data: Round) -> list[str]:
    """A dev question or key that states a held-out fact's value beside that fact's subject. A value alone ("09:00",
    "£40") matches by chance; with its subject it gives the held-out answer away."""
    arcs = {arc for arc, part in data.partition.items() if part == "heldout"}
    held = [f for f in data.ledger if str(f.get("arc")) in arcs and f.get("subject")]
    out = []
    for key in set_keys(data, "dev"):
        parts = [key.get("text"), key.get("answer"), *(key.get("stale_forms") or []), *(key.get("value_forms") or [])]
        blob = text.norm(" ".join(str(p) for p in parts if p))
        for fact in held:
            if fact["fact"] == key.get("fact"):
                continue
            values = [f for group in data.value_forms(fact) for f in group]
            if any(text.has_form(blob, v) for v in values) and any(
                text.has_form(blob, n) for n in data.subject_names(str(fact["subject"]))
            ):
                out.append(f"{key['id']}: states a held-out fact's value with its subject")
                break
    return out


def j1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    keys = [k for k in question_keys(data) if k.get("answerable") and k.get("fact") in data.facts]
    if not keys:
        return write(data, result("J1", False, 0, None, 0, [], skipped="no question keys yet"))
    problems = []
    with_stale = 0
    for key in keys:
        older = qkeys.stale_facts(data, data.facts[key["fact"]])
        stale = {str(s).strip().lower() for s in key.get("stale_forms") or []}
        current = {str(s).strip().lower() for s in key.get("value_forms") or []}
        # A cancelled plan's answer is "cancelled"; its own value is stale on purpose (keys.stale_values).
        if "cancelled" in (key.get("required") or []):
            current = set()
        with_stale += bool(stale)
        dropped = "drop_stale" in (key.get("key_fixes") or [])
        if older and not stale and key.get("v3_type") != "contradiction" and not dropped:
            problems.append(f"{key['id']}: an older value exists but the key has no stale form")
        if stale & current:
            problems.append(f"{key['id']}: a stale form is also a form of the current value")
    value = {"answerable keys": len(keys), "keys with stale forms": with_stale}
    return write(data, result("J1", not problems, 0, value, len(keys), problems))


def gv4(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["GV4"]
    if not data.corpus or not data.tags:
        return write(data, result("GV-4", False, rules, None, 0, [], skipped="no tags or corpus yet"))
    stating = {rid for rid, tags in data.tags_by_record.items() if any(role != "copy_of" for _f, role in tags)}
    rows: dict[str, list[list[int]]] = {}
    for record in data.corpus:
        side = 0 if record["id"] in stating else 1
        cell = rows.setdefault(group_of(record), [[0, 0], [0, 0]])
        cell[side][0] += bool(re.search(r"\d", visible_text(record)))
        cell[side][1] += 1
    value, problems = {}, []
    low, high = rules["chat_nonfact_digit_band"]
    for kind, ((f_hit, f_n), (o_hit, o_n)) in sorted(rows.items()):
        fact, other = (round(f_hit / f_n, 3) if f_n else None), (round(o_hit / o_n, 3) if o_n else None)
        value[kind] = {"fact records with a digit": fact, "non-fact records with a digit": other, "n": [f_n, o_n]}
        if kind.startswith("message.") and other is not None and o_n >= rules["min_n"] and not low <= other <= high:
            problems.append(f"{kind}: {other:.0%} of non-fact records carry a digit, outside {low:.0%}-{high:.0%}")
    return write(data, result("GV-4", not problems, rules, value, len(data.corpus), problems))

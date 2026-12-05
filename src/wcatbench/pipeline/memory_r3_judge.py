"""memory-r3 judging: round 2's blind sheets and two judges, with v3's English records, London dates and the masks
the harness audit asked for (HAR-16: 12-hex ids, UTC, raw/, memory-), and the payment source rule read the way a
person reads it (HAR-14: the counterparty, as payer or payee).

v3 records carry no header line: who and when come from the record's fields (CONTRACT, record schema).
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r2_judge as judge

JUDGE_TEXT = Path(__file__).resolve().parents[3] / "configs" / "judges" / "memory-r3.md"
VALUE_TEXT = JUDGE_TEXT.with_name("memory-r3-value.md")
LONDON = ZoneInfo("Europe/London")
NO_DATA = "no data"
# IDEA-28: wrong-but-on-topic answers planted on every sheet; the report gives each judge's pass rate on them.
PLANTED = 2
PLANTED_ROW = "planted-"

# At least one letter, so a phone number or an amount (all digits) is never masked.
HEX_IDS = re.compile(
    r"(?<![0-9a-zA-Z])(?=[0-9a-f]*[a-f])[0-9a-f]{10,16}(?![0-9a-zA-Z])|\b\d{4}-\d\d-\d\d-[0-9a-f]{12}\b"
)
UTC = re.compile(r"(?i)\bUTC\b|(?<=\d)Z\b|\+00:00")
FOLDERS = re.compile(r"(?i)(?<![\w/])(?:raw|archive|native|memory-bank|memory)/[\w.\-\[\]/ ]*|\bmemory-\w+")
# English words that tell how an answer was found, not what was found (round 2's TELLS, in English).
TELLS = re.compile(
    r"(?i)(?<!\w)(?:export(?:ed)?|archive|context file|context|skills?|search(?:ed)? all|folder|grep|jq|"
    r"python-docx|openpyxl|pdftotext|mbox|vtt|ics|jsonl?|csv|message-id|imports?\.json)(?!\w)"
)


def masked(text: str) -> str:
    """Round 2's masks, then v3's: ids, time-zone tells, folder names, English method words."""
    out = judge.masked(text)
    for pattern in (HEX_IDS, UTC, FOLDERS, TELLS):
        out = pattern.sub(judge.MASK, out)
    return out


def dates_of(record: dict[str, Any]) -> list[str]:
    moment = datetime.fromisoformat(record["timestamp"])
    local = moment.astimezone(LONDON).date().isoformat()
    utc = moment.astimezone(ZoneInfo("UTC")).date().isoformat()
    return [local] if local == utc else [local, utc]


def who(record: dict[str, Any]) -> list[str]:
    """The people who count as a record's source, by the judge text's rule per kind."""
    kind, meta = record["kind"], record.get("metadata") or {}
    author = str(record.get("author") or "")
    people: list[str] = [author]
    if kind == "message" and meta.get("chat_type") == "channel":
        people.append(str(record.get("source") or ""))
    elif kind == "call":
        people = [str(meta.get("counterparty") or author)]
    elif kind == "transcript":
        people += sorted({m.group(1).strip() for m in judge.SPEAKER.finditer(str(record.get("text") or ""))})
    elif kind == "payment":
        people = [str(meta.get("counterparty") or author)]
    elif kind == "task":
        people.append(str(meta.get("assignee") or ""))
    return [p for p in dict.fromkeys(people) if p]


@dataclass
class R3Bank(judge.Bank):
    """The question set's three files (questions, keys, key), as the checks agent writes them, v2-shaped."""

    def answerable(self, qid: str) -> bool:
        return self.slot(qid).get("type") != "unanswerable"

    def required(self, qid: str) -> list[str]:
        slot = self.slot(qid)
        return [str(p) for p in slot.get("required") or []] or [str(f) for f in (slot.get("value_forms") or [])[:1]]

    def sheet(self, qid: str, answers: list[tuple[str, str]]) -> dict[str, Any]:
        key = self.keys[qid]
        slot = self.slot(qid)
        # KEYS-LATEST (owner, 2026-12-05): answers = [latest value, *real-tie alternates], each alternate with the
        # records that state it, so an answer citing an alternate's record has a key source too.
        tied = [a for a in key.get("alternates") or [] if isinstance(a, dict)]
        cited = [*key.get("sources", []), *(r for a in tied for r in a.get("records") or [])]
        sources = [self.records[s] for s in dict.fromkeys(cited) if s in self.records]
        flags = list(judge.FLAGS.get(str(slot.get("type", "")), []))
        if key.get("stale_answers") and "update" not in flags:
            flags.append("update")
        kinds = list(slot.get("trap_kinds", []))
        traps = [
            {"type": kinds[n] if n < len(kinds) else "lure", "text": masked(str(self.records[t]["text"])[:600])}
            for n, t in enumerate(slot.get("traps", []))
            if t in self.records
        ]
        return {
            "question": qid,
            "asked": self.questions[qid]["text"],
            "key": key["answers"][0] if key.get("answers") else NO_DATA,
            "alternates": [str(a) for a in key.get("answers", [])[1:]],
            "required": self.required(qid),
            "stale_values": list(key.get("stale_answers", [])),
            "rules": [str(r) for r in slot.get("judge_rules") or []],
            "key_sources": [{"kind": r["kind"], "dates": dates_of(r), "who": who(r)} for r in sources],
            "flags": flags,
            "traps": traps,
            "answers": [{"letter": letter, "text": masked(text[-4000:])} for letter, text in answers],
        }

    def planted(self, qid: str, seed: str, n: int = PLANTED) -> list[str]:
        """IDEA-28: answers that are on topic but wrong, each naming the key's own source so it looks grounded: the
        question's stale values first, then its traps' text, then other questions' key answers. A judge that calls
        one "correct" fails the control."""
        key = self.keys[qid]
        right = {str(a).strip().lower() for a in key.get("answers", [])}
        sources = [self.records[s] for s in key.get("sources", []) if s in self.records]
        cite = f" Source: {who(sources[0])[0]}, {dates_of(sources[0])[0]}." if sources and who(sources[0]) else ""
        candidates = [f"{s}.{cite}" for s in key.get("stale_answers", [])]
        for trap in self.slot(qid).get("traps", []):
            if trap in self.records:
                said = str(self.records[trap]["text"]).strip().split("\n")[0][:300]
                trap_who = who(self.records[trap])
                candidates.append(
                    f"{said} Source: {trap_who[0] if trap_who else 'unknown'}, {dates_of(self.records[trap])[0]}."
                )
        others = sorted(q for q in self.keys if q != qid and self.keys[q].get("answers"))
        random.Random(f"{seed}:{qid}").shuffle(others)  # noqa: S311  # nosec B311
        candidates += [f"{self.keys[q]['answers'][0]}.{cite}" for q in others]
        out = []
        for text in candidates:
            if text.split(" Source:")[0].rstrip(".").strip().lower() not in right and text not in out:
                out.append(text)
            if len(out) == n:
                break
        return out


def key_lint(bank: R3Bank, questions: list[str] | None = None) -> list[str]:
    """Round 2's lint without the relative-date rule: v3 gives every row the as-of line, and at least 15% of the
    questions use a relative date on purpose (DESIGN 2.1, 6.1)."""
    return [p for p in judge.key_lint(bank, questions) if "depends on the session's date" not in p]


# The Claude judge is haiku (owner's Claude limit ruling, 2026-12-05, relayed by the lead); the GPT judge stays.
MODELS = {"claude": "haiku"}
CONFIG = JUDGE_TEXT.parents[1] / "rounds" / "memory-r3.yml"


def frozen_text(text: Path = JUDGE_TEXT, config: Path = CONFIG, key: str = "text_sha256") -> str:
    """The judge text's sha256, or an error when it differs from the one the round config froze (Checklist C)."""
    found = re.search(rf"^  {key}: ([0-9a-f]{{64}})$", config.read_text(), re.MULTILINE)
    want = found.group(1) if found else None
    have = hashlib.sha256(text.read_bytes()).hexdigest()
    if not want or have != want:
        raise PermanentError(f"judge text {text} has sha256 {have}, the round config froze {want}")
    return have


def judge_all(sheets: list[dict[str, Any]], into: Path, value_only: bool = False) -> dict[str, list[dict[str, Any]]]:
    """`value_only`: the prompt pilot's judge text, for answers the agent was not asked to source."""
    text = VALUE_TEXT if value_only else JUDGE_TEXT
    frozen_text(text, key="text_value_sha256" if value_only else "text_sha256")
    return judge.judge_all(sheets, into, judge_text=text, models=MODELS)

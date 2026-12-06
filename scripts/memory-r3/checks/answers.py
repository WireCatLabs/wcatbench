"""A1-A5: each key's answer only in its evidence (subject + value, English stems), traps and unanswerable lures,
distractors per key, values inside their subject's range, and no markup on fact values (DESIGN §8)."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions import sets as qsets
from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import (
    SHAPES_WITH_TRAP,
    VALUE_ROLES,
    Round,
    answer_text,
    group_of,
    visible_text,
    when,
)

from .common import config, load, result, set_keys, write

BURST_GAP = timedelta(minutes=10)
# Lead ruling 2026-12-04: a status word ("agreed") or a bare date names nothing on its own, so outside the evidence it
# counts only beside the subject in one sentence (or in the record's title); money, counts, times, persons and places
# keep the record-level rule.
SENTENCE_LEVEL = frozenset({"text", "date"})
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# Amendment 2026-12-04 (pilot round 9, most outside hits were false): a speaker label, a greeting, a sign-off or a
# "wrote:" line names nobody, quoted or not. Quoted text itself stays: a reply quoting evidence is an evidence copy and
# must be tagged as one (lead ruling 2026-12-04).
FRAME = re.compile(
    r"^.*\bwrote:[ \t]*$"
    r"|^[ \t>]*[A-Z][\w'’.-]*(?: [A-Z][\w'’.-]*){0,3}:(?=[ \t])"  # noqa: RUF001  # a curly apostrophe in names
    r"|\b(?:Hi|Hello|Dear|Hey)\b[^\n.!?]{0,80},[ \t]*$"
    r"|^[ \t>]*(?:--)?[ \t]*[A-Z][\w'’-]*(?: [A-Z][\w'’-]*){0,2}[ \t]*$",  # noqa: RUF001
    re.M,
)
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
AMBIGUOUS_TIME = ("half ", "quarter ")
ORDINAL = re.compile(r"\b(?:the )?(\d{1,2})(?:st|nd|rd|th)\b")


def body_of(record: dict[str, Any]) -> str:
    """The record's own words: its text and native fields without the title and without the frame lines."""
    meta = record.get("metadata") or {}
    title = str(meta.get("subject") or "")
    full = answer_text(record)
    body = full[len(title) :] if title and full.startswith(title) else full
    return FRAME.sub(" ", body)


def spoken_forms(kind: str, item: Any) -> list[str]:
    """A date as people say it beside the record's own date: "Sat 3rd". Only for the evidence direction: outside the
    evidence a weekday and a day name nothing. Spoken times ("half 1") are value forms (text.time_forms)."""
    if kind != "date":
        return []
    try:
        day = datetime.fromisoformat(str(item)[:10])
    except (TypeError, ValueError):
        return []
    weekday = WEEKDAYS[day.weekday()]
    suffix = "th" if 10 <= day.day <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    ordinal = f"{day.day}{suffix}"
    return [f"{weekday[:3]} {ordinal}", f"{weekday} {ordinal}", f"{weekday} the {ordinal}"]


def superseded_since(data: Round, fact: dict[str, Any]) -> datetime | None:
    """When a superseded value stopped being current: the first record of the fact that replaced it. Amendment
    2026-12-04 (lead): an old status said before then is history, not a leak; after it, it is presented as current."""
    successor = fact.get("superseded_by")
    if fact.get("status") != "superseded" or not successor:
        return None
    times = [when(data.records[r]) for r in data.records_by_fact.get(str(successor), []) if r in data.records]
    return min(times) if times else None


def bare_ordinal_holds(data: Round, rids: list[str], item: Any) -> bool:
    """Amendment 2026-12-04 (round 10): "the 12th" in an evidence record holds the key date when the next 12th after
    the record's own date, within 31 days, is that date."""
    try:
        want = date.fromisoformat(str(item)[:10])
    except (TypeError, ValueError):
        return False
    for rid in rids:
        record = data.records[rid]
        sent = when(record).date()
        for match in ORDINAL.finditer(text.norm(answer_text(record))):
            day = int(match.group(1))
            ahead = next((sent + timedelta(days=n) for n in range(32) if (sent + timedelta(days=n)).day == day), None)
            if ahead == want:
                return True
    return False


MARKUP = re.compile(
    r"\*\*([^*\n]+)\*\*|__([^_\n]+)__|==([^=\n]+)==|<(?:b|strong|mark|em)>([^<]+)</|(?<![\w*])\*([^*\n]+)\*(?![\w*])"
)


class Index:
    """Records mentioning each subject, computed once per subject (the slow part at 10x)."""

    def __init__(self, data: Round) -> None:
        self.data = data
        self._mentions: dict[str, set[str]] = {}
        self._norm = {r["id"]: text.norm(answer_text(r)) for r in data.corpus}
        self._own: dict[str, tuple[str, str]] = {}

    def mentioning(self, subject: str) -> set[str]:
        """Records naming the subject, in their text or as a payment's counterparty."""
        if subject not in self._mentions:
            names = {text.norm(n) for n in self.data.subject_names(subject)}
            self._mentions[subject] = {
                r["id"]
                for r in self.data.corpus
                if self.data.mentions(r, subject)
                or text.norm(str((r.get("metadata") or {}).get("counterparty") or "")) in names
            }
        return self._mentions[subject]

    def holds(self, rid: str, forms: list[str]) -> bool:
        record = self.data.records[rid]
        return text.holds(self._norm[rid], forms, self.data.stems_of(record))

    def own(self, rid: str) -> tuple[str, str]:
        """The record's title and its own words, both normalised."""
        if rid not in self._own:
            record = self.data.records[rid]
            title = str((record.get("metadata") or {}).get("subject") or "")
            self._own[rid] = (text.norm(title), text.norm(body_of(record)))
        return self._own[rid]

    def own_holds(self, rid: str, forms: list[str]) -> bool:
        title, body = self.own(rid)
        own = f"{title}\n{body}"
        return text.holds(own, forms, set(text.stems(own)))

    def named(self, rid: str, subject: str) -> bool:
        """The record ties itself to the subject: a tag on a fact about it, a payment to it, or a name that picks
        it out in the title or the record's own words."""
        if any(self.data.facts.get(f, {}).get("subject") == subject for f, _ in self.data.tags_by_record.get(rid, [])):
            return True
        record = self.data.records[rid]
        names = {text.norm(n) for n in self.data.subject_names(subject)}
        if text.norm(str((record.get("metadata") or {}).get("counterparty") or "")) in names:
            return True
        title, body = self.own(rid)
        return any(text.has_form(title, n) or text.has_form(body, n) for n in self.data.subject_names(subject))

    def sentence_only(self, rid: str, kind: Any, forms: list[str]) -> bool:
        """The value names nothing on its own here, so it counts only beside its subject: a status word or a date
        (lead ruling), a person by first name or nickname only ("Carter has just joked"), or a time said only as
        "half 7", which may be morning or evening (amendments 2026-12-04)."""
        if kind in SENTENCE_LEVEL:
            return True
        if kind == "person":
            return not self.own_holds(rid, forms[:1])
        if kind == "time":
            precise = [f for f in forms if not text.weak(f) and not f.startswith(AMBIGUOUS_TIME)]
            return not self.own_holds(rid, precise)
        return False

    def same_sentence(self, rid: str, subject: str, forms: list[str]) -> bool:
        """The subject's name and the value in one sentence, or both in the record's title."""
        names = self.data.subject_names(subject)
        title, body = self.own(rid)
        if title and text.holds(title, forms) and any(text.has_form(title, n) for n in names):
            return True
        for sentence in SENTENCE.split(body):
            if text.holds(sentence, forms) and any(text.has_form(sentence, name) for name in names):
                return True
        return False


def burst_text(data: Round, rids: list[str]) -> list[str]:
    """Evidence said over a burst ("paid" / "4,200 for the kitchen" / "incl. VAT") counts as held by the burst."""
    records = sorted((data.records[r] for r in rids), key=lambda r: r["timestamp"])
    out, run = [], records[:1]
    for record in records[1:]:
        same = record.get("thread") == run[-1].get("thread") and record.get("author") == run[-1].get("author")
        close = datetime.fromisoformat(record["timestamp"]) - datetime.fromisoformat(run[-1]["timestamp"]) <= BURST_GAP
        if same and close:
            run.append(record)
            continue
        out.append("\n".join(answer_text(r) for r in run))
        run = [record]
    if run:
        out.append("\n".join(answer_text(r) for r in run))
    return out


def chain_records(data: Round, fact: dict[str, Any]) -> set[str]:
    """Records allowed to hold the fact's value: every record tagged with any fact of its chain or with another fact
    on the same subject and attribute (a contradiction's other side)."""
    facts = set(data.related_facts(fact))
    facts |= {
        f["fact"]
        for f in data.ledger
        if f.get("subject") == fact.get("subject") and f.get("attribute") == fact.get("attribute")
    }
    return {rid for fid in facts for rid in data.records_by_fact.get(fid, [])}


def a1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    if not data.ledger or not data.tags:
        return write(data, result("A1", False, 0, None, 0, [], skipped="no ledger or tags yet"))
    index = Index(data)
    problems: list[str] = []
    weak_hits: Counter[str] = Counter()
    stale_hits: Counter[str] = Counter()
    checked = 0
    asked = keyed_evidence(data)
    for fact in data.key_facts():
        # Lead ruling 2026-12-04 (G8): a closed-world fact (free/busy) is answered from the calendar as a whole and
        # has no evidence record by design; "free" in a note or document is not its value.
        if fact.get("closed_world"):
            continue
        # Coordinator ruling 2026-12-05: once questions exist, a fact no question asks about misleads no one.
        if asked and fact["fact"] not in asked:
            continue
        checked += 1
        own = data.value_records(fact["fact"])
        elements = data.value_forms(fact)
        implied = fact.get("shape") == "implied" or all(
            s.get("role") == "implies" for s in fact.get("statements") or []
        )
        if own and elements and not implied:
            said = burst_text(data, own)
            value = fact.get("value") or {}
            raw = value.get("v")
            items = raw if isinstance(raw, list) else [raw]
            for i, forms in enumerate(elements):
                spoken = spoken_forms(str(value.get("type")), items[i]) if i < len(items) else []
                if any(text.holds(text.norm(t), [*forms, *spoken]) for t in said):
                    continue
                if value.get("type") == "date" and i < len(items) and bare_ordinal_holds(data, own, items[i]):
                    continue
                problems.append(f"{fact['fact']}: no evidence record holds {forms[0]!r}")
        allowed = chain_records(data, fact) | asked.get(fact["fact"], set())
        for fid in data.related_facts(fact):
            other = data.facts[fid]
            if other.get("closed_world"):
                continue
            subject = str(other.get("subject"))
            kind = (other.get("value") or {}).get("type")
            items = data.value_forms(other)
            since = superseded_since(data, other)
            for forms in items:
                strong = [f for f in forms if not text.weak(f)]
                for rid in index.mentioning(subject) - allowed:
                    if strong and index.own_holds(rid, strong):
                        if since and when(data.records[rid]) < since:
                            stale_hits[fact["fact"]] += 1
                            continue
                        firm = index.named(rid, subject)
                        # Amendment 2026-12-04: one item of a list ("waterproof jacket") is not the list; it counts
                        # at record level only with a second item beside it.
                        single = len(items) > 1 and sum(index.own_holds(rid, f) for f in items) < 2
                        loose = index.sentence_only(rid, kind, forms) or single
                        if (loose or not firm) and not index.same_sentence(rid, subject, strong):
                            weak_hits[fact["fact"]] += 1
                            continue
                        problems.append(
                            f"{fact['fact']}: value {forms[0]!r} of {fid} with its subject outside evidence, {rid}"
                        )
                    elif not strong and index.holds(rid, forms):
                        weak_hits[fact["fact"]] += 1
    value = {
        "facts_checked": checked,
        "weak_value_hits_outside_evidence (reported)": sum(weak_hits.values()),
        "stale_values_from_before_their_successor (reported)": sum(stale_hits.values()),
    }
    return write(data, result("A1", not problems, 0, value, checked, problems))


def keyed_evidence(data: Round) -> dict[str, set[str]]:
    """Fact -> every record a question key lists as its evidence, a key fix's added records included."""
    out: dict[str, set[str]] = {}
    for key in question_keys(data):
        if key.get("fact"):
            out.setdefault(str(key["fact"]), set()).update(key.get("evidence") or [])
    return out


def question_keys(data: Round) -> list[dict[str, Any]]:
    """Question keys written so far: dev and, when this process may read it, held-out."""
    return [k for part in qsets.names() for k in set_keys(data, part)]


def a2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    if not data.ledger:
        return write(data, result("A2", False, 0, None, 0, [], skipped="no ledger yet"))
    index = Index(data)
    problems = []
    asked = keyed_evidence(data)
    for fact in data.key_facts():
        if fact.get("shape") not in SHAPES_WITH_TRAP or (asked and fact["fact"] not in asked):
            continue
        others = [f for f in chain_records(data, fact) if f not in data.value_records(fact["fact"])]
        if not others:
            problems.append(f"{fact['fact']} ({fact.get('shape')}): no trap record at {data.size}")
    keys = question_keys(data)
    for key in keys:
        if key.get("answerable", True):
            if (
                key.get("v3_type")
                in (
                    "latest value after a correction",
                    "cancelled or moved",
                    "contradiction",
                    "document version",
                )
                and not key.get("traps")
                and "drop_stale" not in (key.get("key_fixes") or [])
            ):
                problems.append(f"{key['id']}: no trap")
            continue
        if not key.get("traps"):
            problems.append(f"{key['id']} unanswerable: no lure record")
        forms = [f for f in key.get("absent_forms") or [] if f and not text.weak(f)]
        for rid in index.mentioning(str(key.get("subject"))):
            if rid not in set(key.get("traps") or []) and forms and index.holds(rid, forms):
                problems.append(f"{key['id']} unanswerable: {rid} holds the asked value for the asked subject")
    value = {"question_keys": len(keys)}
    return write(data, result("A2", not problems, 0, value, len(data.key_facts()) + len(keys), problems))


def a3(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    need = config()["A3"]["min_distractors"]
    if not data.ledger or not data.tags:
        return write(data, result("A3", False, need, None, 0, [], skipped="no ledger or tags yet"))
    index = Index(data)
    docs = {r["id"]: text.stems(visible_text(r)) for r in data.corpus}
    bm25 = text.Bm25(docs)
    problems, counts = [], {}
    for fact in data.key_facts():
        evidence = set(data.records_by_fact.get(fact["fact"], []))
        kinds = {group_of(data.records[r]) for r in evidence}
        if not kinds:
            continue
        query = text.stems(" ".join([*data.subject_names(str(fact.get("subject"))), str(fact.get("attribute") or "")]))
        near = {rid for rid, _ in bm25.ranked(query, 50)}
        pool = (index.mentioning(str(fact.get("subject"))) | near) - chain_records(data, fact)
        same = sum(1 for rid in pool if group_of(data.records[rid]) in kinds)
        counts[fact["fact"]] = same
        if same < need:
            problems.append(f"{fact['fact']}: {same} same-kind distractors, need {need}")
    report = "pilot: 5 % of the records, too few distractors by design" if data.pilot else None
    value = {
        "below": len(problems),
        "min": min(counts.values(), default=None),
        "median": sorted(counts.values())[len(counts) // 2] if counts else None,
    }
    return write(data, result("A3", not problems, need, value, len(counts), problems, report))


def value_range(data: Round, fact: dict[str, Any]) -> list[float] | None:
    value = fact.get("value") or {}
    found = value.get("range") or (data.world.get("value_ranges") or {}).get(
        f"{fact.get('subject')}.{fact.get('attribute')}"
    )
    return [float(found[0]), float(found[1])] if found else None


def a4(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    hard = config()["A4"]["hard"]
    if not data.ledger:
        return write(data, result("A4", False, hard, None, 0, [], skipped="no ledger yet"))
    problems, no_range = [], []
    checked = 0
    for fact in data.ledger:
        value = fact.get("value") or {}
        kind = value.get("type")
        if kind not in ("money", "count"):
            continue
        items = value.get("v") if isinstance(value.get("v"), list) else [value.get("v")]
        limits = value_range(data, fact)
        if limits is None:
            no_range.append(fact["fact"])
        for item in items:
            amount = item.get("amount") if isinstance(item, dict) else item
            try:
                number = float(amount)
            except (TypeError, ValueError):
                problems.append(f"{fact['fact']}: {kind} value {amount!r} is not a number")
                continue
            checked += 1
            lo, hi = hard[kind]
            if not lo <= number <= hi:
                problems.append(f"{fact['fact']}: {number} outside the hard bound {hard[kind]}")
            if limits and not limits[0] <= number <= limits[1]:
                problems.append(
                    f"{fact['fact']} {fact.get('subject')}.{fact.get('attribute')}: {number} outside {limits}"
                )
    value_out = {
        "values_checked": checked,
        "facts_without_range (reported)": len(no_range),
        "examples_without_range": no_range[:10],
    }
    return write(
        data,
        result(
            "A4",
            not problems,
            {"per_subject": "fact.value.range or world.value_ranges", "hard": hard},
            value_out,
            checked,
            problems,
        ),
    )


def a5(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    if not data.tags:
        return write(data, result("A5", False, 0, None, 0, [], skipped="no tags yet"))
    problems = []
    spans_by_kind: Counter[str] = Counter()
    for record in data.corpus:
        spans = [next(g for g in m.groups() if g) for m in MARKUP.finditer(str(record.get("text") or ""))]
        if not spans:
            continue
        spans_by_kind[group_of(record)] += len(spans)
        for fid, role in data.tags_by_record.get(record["id"], []):
            if role not in VALUE_ROLES or fid not in data.facts:
                continue
            for forms in data.value_forms(data.facts[fid]):
                if any(text.holds(text.norm(span), forms) for span in spans):
                    problems.append(f"{record['id']}: value {forms[0]!r} of {fid} inside markup")
    value = {"markup_spans_by_kind (reported)": dict(spans_by_kind)}
    return write(data, result("A5", not problems, 0, value, len(data.tags), problems))

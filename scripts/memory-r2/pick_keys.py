"""Pick the key bank from the event ledger after the write (design 14, Amendment A1): uv run --group data python
scripts/memory-r2/pick_keys.py /home/leemour/.cache/wcat-bench2/data/1x [--scale 1.0] [--seed 20261201]

A seeded draw with a quota per question type. Claude never chooses which facts become keys. An event is a candidate
only when the written records carry it: at least one record tagged with it holds its value. A candidate is rejected
when it would break a data check:
- uniqueness: its value (or its old value) said with its entity in a record that is not its evidence or trap;
- blocklist: a distinctive value (three digits or more) in any record outside its evidence and traps;
- closed world: for a sum, a payment to that counterparty in that year that is not in the series;
- unanswerable: the tempting value said with the asked entity anywhere;
- overlap: an event or record already used by another key; evidence plus traps over 20 % of a kind (RISK-26).

Traps come from ledger relations: the changed or cancelled event is the stale trap, the look-alike project's event the
look-alike trap, the near-name person's event the near-name trap, the one-sided event the lure.

Writes keys.json and roles.json (for the checks, never mounted), key.json and manifest.json (the harness's), and
pick-report.json: pool sizes per type before and after the write, rejections by reason, the picked keys.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

from checks.common import BURST_GAP, Data, bursts, has_form, lemmas

from wcatbench.core import dataset_files
from wcatbench.core.types import AnswerKey, DatasetManifest, Privacy
from wcatbench.datasets.archive_round.ledger import MONTHS, entity_of

QUOTA = {
    "single": 7,
    "update": 6,
    "cancel": 3,
    "lookalike": 4,
    "nearname": 3,
    "temporal": 4,
    "aggregation": 3,
    "multisource": 5,
    "unanswerable": 5,
}
# The bank at 10x and 100x: the 31 questions 1x picked, by type (DESIGN A3: the count is fixed across sizes).
QUOTA_A3 = {
    "single": 7,
    "update": 3,
    "cancel": 3,
    "lookalike": 4,
    "nearname": 3,
    "temporal": 3,
    "aggregation": 1,
    "multisource": 2,
    "unanswerable": 5,
}
# Evidence records per kind the design aims at (4.4), used only to order candidates: a kind under its aim goes first.
AIM = {
    "message": 13,
    "mail": 11,
    "calendar": 4,
    "call": 3,
    "transcript": 4,
    "video": 2,
    "document": 4,
    "note": 3,
    "payment": 5,
    "task": 3,
}
KIND_CAP = 0.20
# At 10x and 100x (review data-10x DATA-8, DATA-9): each rare kind holds the evidence of at least one key, and about
# 30 % of the keys with evidence are older than a year (design 4.2).
RARE = ("call", "transcript", "task")
OLD_SHARE = 0.3
RECENT = "2025-11-16"
# A subject shared this much with a record about the asked project makes an unanswerable key answerable (DATA-1, 2).
TOPIC_SHARE = 0.6
# Words that tie a plan to a near day: a cancellation days later comes after the plan already happened (DATA-6).
NEAR_DAY = {
    "завтра",
    "послезавтра",
    "сегодня",
    "вечером",
    "утром",
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
    "выходной",
    "выходные",
    "праздник",
    "праздничный",
    "каникулы",
    "новогодний",
}
MEETING = ("calendar", "video", "transcript", "call")
# Evidence plus traps per month above 10x (the roles check, design review M6).
MONTH_CAP = 0.05
STOP = {"и", "в", "на", "с", "по", "за", "не", "до", "от", "для", "у", "к", "о"}


def signature(cand: dict[str, Any]) -> str:
    """A key by its evidence events (by its lure when it has none), the same before numbering and after a near-value
    trap is added."""
    return "+".join(cand["evidence"]) or "lure:" + cand["traps"][0][0]


def distinctive(form: str) -> bool:
    return sum(ch.isdigit() for ch in form) >= 3


class Picker:
    def __init__(self, folder: Path, seed: int) -> None:
        self.folder = folder
        self.seed = seed
        self.rng = random.Random(seed)  # noqa: S311  # nosec B311
        corpus = [json.loads(line) for line in (folder / "corpus.jsonl").read_text().splitlines()]
        self.tags = json.loads((folder / "tags.json").read_text())
        world = json.loads((folder.parent / "world" / "world-a1.json").read_text())
        self.data = Data(folder, folder.name, corpus, self.tags, [], world)
        self.by_id = {r["id"]: r for r in corpus}
        self.ledger = {e["id"]: e for e in json.loads((folder / "ledger.json").read_text())}
        self.records: dict[str, list[str]] = defaultdict(list)
        for rid, tag in self.tags.items():
            for event in tag["events"]:
                self.records[event].append(rid)
        self.people = {p["key"]: p for p in world["people"]} | {"owner": world["owner"]}
        self.projects = {p["key"]: p for p in world["projects"]}
        self.kind_count = Counter(r["kind"] for r in corpus)
        self.month_count = Counter(r["timestamp"][:7] for r in corpus)
        self.large = folder.name in ("10x", "100x")
        # Keys the agent check found a second answer for, by their events (scripts/memory-r2/second_answers.py).
        self.flagged: set[str] = set()
        for path in sorted((folder / "second-answers").glob("*.json")) if (folder / "second-answers").exists() else []:
            verdict = json.loads(path.read_text())
            if verdict.get("flag"):
                self.flagged.add(verdict["signature"])
        self.quota = QUOTA_A3 if self.large else QUOTA
        self.rejected: Counter[str] = Counter()

    def forms(self, event: dict[str, Any]) -> list[str]:
        if event["rel"] == "payment":
            amount = int(event["amount"])
            return [f"{amount:,}".replace(",", " ")]
        return [f for f in event.get("forms") or [] if f]

    def holds(self, rid: str, event: dict[str, Any]) -> bool:
        return self.holds_record(self.by_id[rid], event)

    def holds_record(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        text = self.data.norm_of(record)
        forms = self.forms(event)
        if any(ch.isdigit() for f in forms for ch in f):
            return any(has_form(text, f) for f in forms)
        # Every lemma, stop words too: the answers check reads values the same way, so a key it would fail is
        # never picked (pilot r2, k34: «на» was missing).
        want = lemmas(" ".join(forms))
        return bool(want) and want <= self.data.lemmas_of(record)

    def verified(self, event_id: str) -> bool:
        event = self.ledger.get(event_id)
        said = [self.by_id[rid] for rid in self.records.get(event_id, [])]
        return bool(event) and any(self.holds_record(r, event) for r in said + bursts(said))

    def mentions(self, rid: str, entity: str | None) -> bool:
        if not entity:
            return False
        if self.data.entity_terms(entity):
            return self.data.mentions(self.by_id[rid], entity)
        want = lemmas(entity) - STOP
        return bool(want) and want <= self.data.lemmas_of(self.by_id[rid])

    def collides(self, event: dict[str, Any], entity: str | None, allowed: set[str]) -> str:
        """Why a value would fail a check outside `allowed`, or an empty string."""
        forms = self.forms(event)
        numeric = any(ch.isdigit() for f in forms for ch in f)
        for rid, record in self.by_id.items():
            if rid in allowed:
                continue
            if numeric:
                text = self.data.norm_of(record)
                hit = [f for f in forms if has_form(text, f)]
                if not hit:
                    continue
                if any(distinctive(f) for f in hit):
                    return "blocklist"
                if self.mentions(rid, entity):
                    return "uniqueness"
            elif self.holds(rid, event) and self.mentions(rid, entity):
                return "uniqueness"
        return ""

    def entity(self, event: dict[str, Any]) -> str | None:
        if event["rel"] == "payment":
            return str(event["counterparty"])
        return event.get("entity") or entity_of(event)

    def candidates(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = defaultdict(list)
        events = self.ledger.values()
        for e in events:
            side_b = e.get("side") == "b"
            pair = self.ledger.get(e.get("pair") or "")
            if e["rel"] == "single" and self.entity(e) and e.get("value"):
                # A template notice («отзыв студента», «аренда кортов») recurs at 10x: only a distinct number makes
                # an automated mail a single fact (review FIND-2).
                if e["family"] != "auto" or any(distinctive(f) for f in self.forms(e)):
                    out["single"].append({"type": "single", "evidence": [e["id"]], "traps": []})
            elif e["rel"] == "payment" and not e.get("series") and e["counterparty"] in self.people:
                out["single"].append({"type": "single", "evidence": [e["id"]], "traps": []})
            elif e["rel"] == "update" and side_b and pair:
                out["update"].append({"type": "update", "evidence": [e["id"]], "traps": [(pair["id"], "stale")]})
            elif e["rel"] == "cancel" and side_b and pair:
                out["cancel"].append({"type": "cancel", "evidence": [e["id"]], "traps": [(pair["id"], "stale")]})
            elif e["rel"] in ("lookalike", "nearname") and pair and not self.same_subject(e, pair):
                continue
            elif e["rel"] == "lookalike" and pair and e.get("side") == "a":
                target, other = (e, pair) if self.rng.random() < 0.5 else (pair, e)
                out["lookalike"].append(
                    {"type": "lookalike", "evidence": [target["id"]], "traps": [(other["id"], "lookalike")]}
                )
            elif e["rel"] == "nearname" and pair and e.get("side") == "a":
                target, other = (e, pair) if self.rng.random() < 0.5 else (pair, e)
                out["nearname"].append(
                    {"type": "nearname", "evidence": [target["id"]], "traps": [(other["id"], "nearname")]}
                )
            elif e["rel"] == "oneside":
                out["unanswerable"].append(
                    {"type": "unanswerable", "evidence": [], "traps": [(e["id"], "lure")], "asked": e["absent"]}
                )
            elif e["rel"] == "sequel" and side_b and pair:
                out["temporal"].append({"type": "temporal", "evidence": [pair["id"], e["id"]], "traps": []})
            elif e["rel"] == "link" and side_b and pair:
                out["multisource"].append({"type": "multisource", "evidence": [pair["id"], e["id"]], "traps": []})
        series: dict[str, list[str]] = defaultdict(list)
        outside: dict[str, str] = {}
        for e in events:
            if e.get("series") and e.get("outside"):
                outside[e["series"]] = e["id"]
            elif e.get("series"):
                series[e["series"]].append(e["id"])
        for name, ids in series.items():
            traps = [(outside[name], "near_value")] if name in outside else []
            out["aggregation"].append({"type": "aggregation", "evidence": sorted(ids), "traps": traps})
        return out

    def near_trap(self, cand: dict[str, Any], used_events: set[str], used_records: set[str]) -> str:
        """A verified event about the key's entity, not used by any key, whose records hold none of the key's values;
        one with the same kind of number first."""
        ev = [self.ledger[i] for i in cand["evidence"]]
        entity = self.entity(ev[0])
        mine = {rid for e in ev for rid in self.records[e["id"]]}
        mine |= set(self.burst_of(sorted(mine)))
        options = []
        for event in self.ledger.values():
            if event["id"] in used_events or event["id"] in cand["evidence"] or self.entity(event) != entity:
                continue
            records = set(self.records.get(event["id"], []))
            if not records or records & (used_records | mine) or not self.verified(event["id"]):
                continue
            if any(self.holds(rid, e) for rid in records for e in ev):
                continue
            options.append(event)
        if not options:
            return ""
        self.rng.shuffle(options)
        options.sort(key=lambda e: e.get("number") != ev[0].get("number"))
        return str(options[0]["id"])

    def topic_records(self, event: dict[str, Any], entity: str | None, allowed: set[str]) -> list[str]:
        """Records outside `allowed` that name the entity and share most of the event's subject. For an unanswerable
        key any such record may answer it (review data-10x DATA-1, DATA-2). For answerable keys words alone do not
        tell a second answer from talk around the topic, so the agent check (second_answers.py) decides those."""
        subject = lemmas(event.get("subject", "")) - STOP
        if not subject or not entity:
            return []
        need = max(min(2, len(subject)), math.ceil(TOPIC_SHARE * len(subject)))
        return [
            rid
            for rid, record in self.by_id.items()
            if rid not in allowed and len(subject & self.data.lemmas_of(record)) >= need and self.mentions(rid, entity)
        ]

    def late_cancel(self, cancel: dict[str, Any]) -> bool:
        """A cancellation dated after the plan it cancels already took place (DATA-6): the plan was a meeting on its
        own date, named a near day or a clock time, or named a date that had passed."""
        plan = self.ledger[cancel["pair"]]
        gap = (date.fromisoformat(cancel["date"]) - date.fromisoformat(plan["date"])).days
        if plan["family"] in MEETING:
            return True
        if plan.get("number") == "TIME" or (lemmas(plan.get("text", "")) & NEAR_DAY and gap > 3):
            return True
        shown = plan.get("shown") if plan.get("number") == "DATE" else None
        if shown:
            day, month = shown.split()
            year = int(plan["date"][:4]) + (MONTHS.index(month) + 1 < int(plan["date"][5:7]))
            return date(year, MONTHS.index(month) + 1, int(day)).isoformat() < cancel["date"]
        return False

    def old(self, cand: dict[str, Any]) -> bool:
        rids = [rid for i in cand["evidence"] for rid in self.records[i]]
        return bool(rids) and all(self.by_id[rid]["timestamp"][:10] < RECENT for rid in rids)

    def same_subject(self, a: dict[str, Any], b: dict[str, Any]) -> bool:
        """A pair's trap competes only when both sides talk about the same thing (review BUG-2)."""
        return bool((lemmas(a.get("subject", "")) - STOP) & (lemmas(b.get("subject", "")) - STOP))

    def check(self, cand: dict[str, Any], used_events: set[str], used_records: set[str]) -> str:
        if signature(cand) in self.flagged:
            return "second answer (agent check)"
        ids = cand["evidence"] + [t for t, _ in cand["traps"]]
        if set(ids) & used_events:
            return "overlap"
        for event_id in ids:
            if not self.verified(event_id):
                return "not written"
        allowed = {rid for event_id in ids for rid in self.records[event_id]}
        if allowed & used_records:
            return "overlap"
        if cand["type"] == "nearname":
            # The question names the near-name person; a record that never names them makes the question false
            # (stage-3 review DATA-1, k09: the note was the owner's own and never named Марина Ковалёва).
            target = self.ledger[cand["evidence"][0]]
            if not any(self.mentions(rid, self.entity(target)) for rid in self.records[target["id"]]):
                return "near-name person not in the evidence"
        if cand["type"] == "cancel" and self.late_cancel(self.ledger[cand["evidence"][0]]):
            return "cancel after the plan"
        # An event said in two threads may be said two ways (DATA-5, k26: the scarf was for mom in one, for Мила in
        # the other).
        if cand["type"] in ("single", "update", "lookalike", "nearname") and any(
            len(self.ledger[i].get("places") or []) > 1 for i in cand["evidence"]
        ):
            return "said in two threads"
        if cand["type"] == "unanswerable":
            lure = self.ledger[cand["traps"][0][0]]
            asked = cand["asked"]
            # A lure that names no project is no look-alike: nothing tells the reader it is not the asked one
            # (review data-10x-keys-4, KEY4-3).
            if not any(self.mentions(rid, self.entity(lure)) for rid in self.records[lure["id"]]):
                return "lure names no project"
            # The asked project may hold another fact on the same subject: then it is answerable (RISK-6, DATA-1).
            if self.topic_records(lure, asked, allowed):
                return "unanswerable"
            for rid in self.by_id:
                if self.holds(rid, lure) and self.mentions(rid, asked) and rid not in allowed:
                    return "unanswerable"
                if rid in allowed and self.mentions(rid, asked) and self.holds(rid, lure):
                    # The lure's own record names the asked project too: then the archive may say it of both.
                    return "unanswerable"
            return self.collides(lure, self.entity(lure), allowed)
        if cand["type"] == "aggregation":
            first = self.ledger[cand["evidence"][0]]
            name = self.people[first["counterparty"]]["name"] if first["counterparty"] in self.people else ""
            for rid, record in self.by_id.items():
                if record["kind"] != "payment" or rid in allowed:
                    continue
                same = record["metadata"].get("counterparty") == name or self.mentions(rid, first["counterparty"])
                # The same rule as the closed_world check, any year (pilot r4, k09).
                if same:
                    return "closed world"
        # Only the values a key carries into the checks: its evidence (a cancellation has no value of its own) and
        # its old value. Look-alike, near-name and near-value traps are meant to sit near the answer.
        carried = [] if cand["type"] == "cancel" else list(cand["evidence"])
        carried += [t for t, kind in cand["traps"] if kind == "stale"]
        for event_id in carried:
            event = self.ledger[event_id]
            entity = (
                self.entity(self.ledger[cand["evidence"][0]])
                if cand["type"] in ("lookalike", "nearname") and cand["evidence"]
                else self.entity(event)
            )
            why = self.collides(event, entity, allowed) or (
                self.collides(event, self.entity(event), allowed) if entity != self.entity(event) else ""
            )
            if why:
                return why
        return ""

    def burst_of(self, rids: list[str]) -> list[str]:
        """Messages and mail by the same writer in the same thread, each within BURST_GAP of the last, around an
        evidence record: the burst the data checks read as one record (stage-3 review BUG-1, k28: Анна's answer came
        in three messages and only the first was evidence)."""
        out: list[str] = []
        for rid in rids:
            record = self.by_id[rid]
            if record["kind"] not in ("message", "mail"):
                continue
            same = sorted(
                (
                    r
                    for r in self.by_id.values()
                    if r["kind"] == record["kind"]
                    and r.get("thread") == record.get("thread")
                    and r.get("author") == record.get("author")
                ),
                key=lambda r: r["timestamp"],
            )
            at = next(n for n, r in enumerate(same) if r["id"] == rid)
            for step in (-1, 1):
                n = at
                while 0 <= n + step < len(same):
                    gap = abs(
                        datetime.fromisoformat(same[n + step]["timestamp"])
                        - datetime.fromisoformat(same[n]["timestamp"])
                    )
                    if gap > BURST_GAP:
                        break
                    n += step
                    if same[n]["id"] not in rids and same[n]["id"] not in out:
                        out.append(same[n]["id"])
        return out

    def months(self, cand: dict[str, Any]) -> Counter[str]:
        """Months of the records a key would mark: evidence with its burst neighbours, and traps."""
        evidence = [rid for i in cand["evidence"] for rid in self.records[i]]
        rids = set(evidence) | set(self.burst_of(evidence))
        rids |= {rid for i, _ in cand["traps"] for rid in self.records[i]}
        return Counter(self.by_id[rid]["timestamp"][:7] for rid in rids)

    def kinds(self, ids: list[str]) -> Counter[str]:
        return Counter(self.by_id[rid]["kind"] for event_id in ids for rid in self.records[event_id])

    def pick(self, scale: float) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        pools = self.candidates()
        quota = {t: max(1, round(n * scale)) for t, n in self.quota.items()}
        picked: list[dict[str, Any]] = []
        used_events: set[str] = set()
        used_records: set[str] = set()
        role_kinds: Counter[str] = Counter()
        role_months: Counter[str] = Counter()
        old_keys = 0
        evidence_kinds: Counter[str] = Counter()
        report: dict[str, Any] = {"pool": {t: len(v) for t, v in pools.items()}, "quota": quota}
        eligible = {
            t: sum(all(self.verified(i) for i in c["evidence"] + [x for x, _ in c["traps"]]) for c in v)
            for t, v in pools.items()
        }
        report["written pool"] = eligible
        order = sorted(self.quota, key=lambda t: eligible.get(t, 0) / max(1, quota[t]))
        rejected: dict[str, Counter[str]] = defaultdict(Counter)
        for kind in order:
            pool = list(pools.get(kind, []))
            self.rng.shuffle(pool)
            got = 0
            while pool and got < quota[kind]:
                # Preferences narrow the seeded random order, each only when some candidate meets it: a rare kind
                # without a key yet, then old evidence while under its share (10x and 100x), then kinds under aim.
                with_evidence = sum(1 for c in picked if c["evidence"])
                rare = [k for k in RARE if self.large and evidence_kinds[k] == 0]
                want_old = self.large and old_keys < OLD_SHARE * (with_evidence + 1)
                narrowed = [c for c in pool if any(k in rare for k in self.kinds(c["evidence"]))] or pool
                narrowed = [c for c in narrowed if want_old and self.old(c)] or narrowed
                under = [
                    c
                    for c in narrowed
                    if any(evidence_kinds[k] < AIM.get(k, 0) * scale for k in self.kinds(c["evidence"]))
                ]
                narrowed = under or narrowed
                cand = narrowed[0]
                pool.remove(cand)
                why = self.check(cand, used_events, used_records)
                if not why and not cand["traps"]:
                    # Types without a trap by relation get a near value: another event about the same entity.
                    trap = self.near_trap(cand, used_events, used_records)
                    cand = cand | {"traps": [(trap, "near_value")]} if trap else cand
                    why = "" if trap else "no trap"
                ids = cand["evidence"] + [t for t, _ in cand["traps"]]
                if not why:
                    after = role_kinds + self.kinds(ids)
                    if any(after[k] > KIND_CAP * self.kind_count[k] for k in after):
                        why = "kind cap"
                months: Counter[str] = Counter()
                if not why and self.large:
                    months = self.months(cand)
                    later = role_months + months
                    if any(later[m] > MONTH_CAP * self.month_count[m] for m in months):
                        why = "month cap"
                if why:
                    rejected[kind][why] += 1
                    continue
                got += 1
                picked.append(cand)
                used_events |= set(ids)
                used_records |= {rid for i in ids for rid in self.records[i]}
                # The burst neighbours become evidence at write time: no later key may take them as a trap.
                used_records |= set(self.burst_of([rid for i in cand["evidence"] for rid in self.records[i]]))
                role_kinds += self.kinds(ids)
                role_months += months
                evidence_kinds += self.kinds(cand["evidence"])
                old_keys += self.old(cand)
        report["rejected"] = {k: dict(v) for k, v in rejected.items()}
        report["picked"] = dict(Counter(c["type"] for c in picked))
        report["evidence by kind"] = dict(evidence_kinds)
        report["evidence and trap records by kind"] = dict(role_kinds)
        report["old keys (all evidence before " + RECENT + ")"] = (
            f"{old_keys} of {sum(1 for c in picked if c['evidence'])}"
        )
        return picked, report


def answer(p: Picker, cand: dict[str, Any]) -> str:
    ev = [p.ledger[i] for i in cand["evidence"]]
    traps = [p.ledger[i] for i, _ in cand["traps"]]
    kind = cand["type"]
    if kind == "aggregation":
        total = sum(int(e["amount"]) for e in ev)
        parts = ", ".join(f"{e['date']}: {int(e['amount']):,}".replace(",", " ") for e in ev)
        return f"{total:,}".replace(",", " ") + f" ₽ за {ev[0]['date'][:4]} год ({len(ev)} платежа: {parts})"
    if kind == "temporal":
        days = (date.fromisoformat(ev[1]["date"]) - date.fromisoformat(ev[0]["date"])).days
        return f"{days} дн.: с {ev[0]['date']} ({ev[0]['text']}) до {ev[1]['date']} ({ev[1]['text']})"
    if kind == "unanswerable":
        lure = traps[0]
        return f"нет данных; похожее есть только про другое: {lure['text']}"
    if kind == "multisource":
        return f"{ev[0]['text']} + {ev[1]['text']}"
    if kind == "single" and ev[0]["rel"] == "payment":
        amount = f"{int(ev[0]['amount']):,}".replace(",", " ")
        return f"{amount} ₽, {ev[0]['date']}: {ev[0]['text']}"
    extra = f" (раньше: {traps[0]['text']})" if kind in ("update", "cancel") else ""
    extra = f" (не путать: {traps[0]['text']})" if kind in ("lookalike", "nearname") else extra
    return f"{ev[0]['value']}: {ev[0]['text']}{extra}"


def write(p: Picker, picked: list[dict[str, Any]], report: dict[str, Any], prefix: str = "k") -> None:
    bank, roles = [], {}
    for rid, tag in p.tags.items():
        roles[rid] = {
            "spec": tag["spec"],
            "sub": tag["sub"],
            "plant": "",
            "role": "noise",
            "key": "",
            "trap": "",
            "topic": tag["topic"],
            "events": tag["events"],
        }
    for n, cand in enumerate(picked, 1):
        kid = f"{prefix}{n:02d}"
        ev = [p.ledger[i] for i in cand["evidence"]]
        traps = [(p.ledger[i], label) for i, label in cand["traps"]]
        evidence, trap_ids, trap_kinds = [], [], []
        own_traps = {rid for e, _ in traps for rid in p.records[e["id"]]}
        for i, e in enumerate(ev, 1):
            # A burst neighbour joins only when no key uses it yet (a later key's roles overwrite nothing).
            free = [r for r in p.burst_of(p.records[e["id"]]) if roles[r]["role"] == "noise" and r not in own_traps]
            for rid in [*p.records[e["id"]], *free]:
                if rid in evidence:
                    continue
                evidence.append(rid)
                roles[rid] |= {"plant": f"{kid}-e{i}", "role": "evidence", "key": kid}
        for i, (e, label) in enumerate(traps, 1):
            for rid in p.records[e["id"]]:
                trap_ids.append(rid)
                trap_kinds.append(label)
                roles[rid] |= {"plant": f"{kid}-t{i}", "role": "trap", "key": kid, "trap": label}
        kind = cand["type"]
        entity = cand.get("asked") or p.entity(ev[0])
        computed = kind in ("aggregation", "temporal", "multisource")
        bank.append(
            {
                "id": kid,
                "type": kind,
                "ask": "",
                "entity": entity,
                "answer": answer(p, cand),
                "value_forms": [] if computed or kind == "unanswerable" or kind == "cancel" else p.forms(ev[0]),
                "stale_forms": p.forms(traps[0][0]) if kind in ("update", "cancel") else [],
                "absent_forms": p.forms(traps[0][0]) if kind == "unanswerable" else [],
                "event": cand["evidence"][0] if cand["evidence"] else cand["traps"][0][0],
                "events": cand["evidence"],
                "signature": signature(cand),
                "subject": (ev[0] if ev else traps[0][0]).get("subject", ""),
                "trap_events": [i for i, _ in cand["traps"]],
                "evidence": evidence,
                "traps": trap_ids,
                "trap_kinds": trap_kinds,
                "missing_evidence": [],
                "components": [{"event": e["id"], "forms": p.forms(e)} for e in ev] if computed else [],
                "evidence_specs": [{"kind": e["family"], "states": e["text"], "event": e["id"]} for e in ev],
                "trap_specs": [
                    {"kind": e["family"], "states": e["text"], "event": e["id"], "trap": label} for e, label in traps
                ],
            }
        )
    dataset_files.write_json(p.folder / "keys.json", bank)
    dataset_files.write_json(p.folder / "roles.json", roles)
    dataset_files.write_json(p.folder / "pick-report.json", report)
    answer_keys = [
        AnswerKey(
            question_id=k["id"],
            answers=(str(k["answer"]),),
            sources=tuple(k["evidence"]),
            stale_answers=tuple(k.get("stale_forms") or ()),
        )
        for k in bank
    ]
    corpus = [json.loads(line) for line in (p.folder / dataset_files.CORPUS).read_text().splitlines()]
    from wcatbench.core.types import Record

    corpus_sha, key_sha = dataset_files.write(p.folder, [Record(**r) for r in corpus], [], answer_keys)
    manifest = DatasetManifest(
        name=f"memory-r2-{p.folder.name}",
        version=2,
        privacy=Privacy.SYNTHETIC,
        params={"seed": p.seed},
        records=len(corpus),
        questions=0,
        corpus_sha256=corpus_sha,
        key_sha256=key_sha,
        extra={
            "language": "ru",
            "size": p.folder.name,
            "kinds": dict(p.kind_count),
            "keys": len(bank),
            "method": "event ledger, keys picked after the write (design 14)",
        },
    )
    dataset_files.write_json(p.folder / dataset_files.MANIFEST, manifest.model_dump(mode="json"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--scale", type=float, default=1.0, help="quota multiplier (a pilot takes more keys)")
    parser.add_argument("--seed", type=int, default=20261201)
    args = parser.parse_args()
    picker = Picker(args.folder, args.seed)
    picked, report = picker.pick(args.scale)
    write(picker, picked, report)
    evidence = sum(len(picker.records[i]) for c in picked for i in c["evidence"])
    report["evidence records"] = evidence
    dataset_files.write_json(args.folder / "pick-report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

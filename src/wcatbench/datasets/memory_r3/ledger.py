"""G3, the ledger (design §4.2-4.4): fact plans from the world become typed facts with shapes, statements are placed
into slots of 1x units, Q1 checks the §4.4 supply table and fails loudly, closed-world keys are computed from the 10x
specs, and the pilot selection is marked. Partition is left to the question picker (sealed/partition.json).

Every value comes from the plan's per-subject range or choices (A4). Superseded facts are traps, not keys. A unit
holds statements of one arc at most (messages, human mail, documents, transcripts, tasks), so a chat-day stays about
one thing; added 10x units may mention an arc only on its background lines and carry its key attributes as `forbid`.
"""

from __future__ import annotations

import json
import math
import random
import re
import subprocess  # nosec B404  # runs r3-checks' Q1 in its own worktree until the branches merge
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3 import AS_OF, SEED, rhythm, sealed_dir, write_sealed
from wcatbench.datasets.memory_r3 import senders as senders_mod
from wcatbench.datasets.memory_r3 import world as world_mod
from wcatbench.datasets.memory_r3.world import SUPPLY_NEED

EXCLUSIVE = {"message", "document", "transcript", "task"}
CHAIN_ARCS = 10
COUNT_MAX = 100_000
MAIL_SIZE_BONUS = 8
# §4.3 wants ~40 % of key facts stated in two or more records: someone echoes a plain statement or a correction
# later ("ok, Friday then"), as people do.
WORK_ACCOUNTS = {"work", "slack-work", "slack-community", "calendar-work", "zoom", "drive", "tracker"}
# Ordinary things a record may mention with a value when its unit has no matter of its own.
EVERYDAY = {
    "work": (
        "a meeting moved",
        "a supplier invoice",
        "a ticket queue",
        "a room booking",
        "a deadline for a small task",
        "a train to the office",
        "a team lunch",
        "a report someone sent",
    ),
    "private": (
        "a small purchase",
        "a time to meet",
        "a parcel delivery",
        "a dinner booking",
        "a household bill",
        "a kids' club",
        "a train or bus",
        "a doctor or dentist slot",
    ),
}
DIRECT_ECHO = 0.35
CORRECTION_ECHO = 0.30
PROMOTE_PENALTY = 400
SATURATED = 1.5
SAME_ARC_BONUS = {"document": 90, "note": 60, "transcript": 90, "task": 30, "message": 20, "mail": 20}
VERSIONS_PER_CHAIN = 6
# The roles that carry or point at the value; r3-checks' Q1 counts these (questions/data.py VALUE_ROLES).
VALUE_ROLES = frozenset({"states", "implies", "answers", "corrects", "confirms", "contradicts"})
MULTI_CAP = {"note": 4, "document": 6, "transcript": 5, "task": 2, "calendar": 1, "mail": 2, "message": 1}
CONVERSATION = ("slack", "wa_group", "wa_dm", "tg_dm", "work_human_mail", "personal_mail", "transcript")
DENSITY = {
    "message": 0.30,
    "mail:human": 0.55,
    "mail:auto": 0.12,
    "document": 0.35,
    "calendar": 0.30,
    "payment": 0.08,
    "call": 0.03,
    "transcript": 0.70,
    "note": 0.40,
    "task": 0.40,
}
# Share of a unit's slots that get a background value. Set from the round-9 pilot so the records that are not
# evidence carry a digit about as often as evidence does per kind (GV-1 all-kinds 0.71: digits in 0.58 of evidence,
# 0.37 of the rest): evidence digit share minus the kind's base rate, over a background record's digit rate (~0.85).
BACKGROUND_SHARE = {
    "message": 0.50,
    "mail:human": 0.70,
    "document": 0.90,
    "calendar": 0.70,
    "transcript": 0.60,
    "note": 0.90,
    "task": 0.15,
}
FAMILIES = {
    "single": ("direct", "implied"),
    "qa": ("qa",),
    "context": ("context",),
    "correction": ("correction",),
    "cancellation": ("cancellation",),
    "contradiction": ("contradiction",),
    "version": ("version",),
    "chain": ("chain",),
    "list": ("list",),
    "status": ("status", "recurring"),
}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# REVIEW-3 RISK-5: a club's £4,890 entry income became the owner's card payment to the club, and £1,562 rent went on
# the card. Money the owner receives or that is not hers has no outgoing row; big sums and rent leave by bank.
INCOME_WORDS = ("income", "payout", "takings", "revenue", "raised", "proceeds", "earnings", "salary", "grant")
BANK_WORDS = ("rent", "standing order", "mortgage", "deposit")
CARD_MAX = 1500.0
AUTO_MAIL_TYPES = ("money", "date", "time", "count")
# REVIEW-3 RISK-12: "I've reserved Thursday" posted on a Friday points at the next week, not one eleven weeks on.
HINT_DAYS = 6


def bucket_of(spec: dict[str, Any]) -> list[str]:
    """The §4.4 buckets a unit's statements count for."""
    kind, sub = spec["kind"], spec["sub"]
    if kind == "mail":
        out = ["auto_mail"] if spec.get("mail_type") == "auto" else []
        if sub == "work" and spec.get("mail_type") == "human":
            out.append("work_human_mail")
        if sub == "personal":
            out.append("personal_mail")
        return out
    if kind == "message":
        if sub.startswith("slack"):
            return ["slack"]
        if sub == "whatsapp":
            return ["wa_dm"] if spec.get("chat_type") == "dm" else ["wa_group"]
        return ["tg_dm"] if spec.get("chat_type") == "dm" else ["tg_large"]
    return [kind]


# A fee invoiced at £908.89 still reads as planted: fees and invoices are quoted round, only till-style amounts are not.
EXACT_MONEY = ("receipt", "bill", "statement", "refund", "order", "balance", "shop", "groceries", "fuel", "takeaway")
LIMIT_WORDS = ("cap", "limit", "max", "target", "word", "budget", "quota", "goal")


def round_money(value: float, low: float, high: float, pence: bool, words: str = "", mix: float = 1.0) -> float:
    """RISK-9: a planted £452.63 fee stands out; people quote fees and prices in whole pounds or fives, and only
    receipts, bills and shop totals keep their pence. Round 11: every key ended in 0 or 50 and GV-1 read "50", so
    `mix` (a draw in [0, 1)) keeps a fifth of prices at their pence (£37.49) and a third at whole pounds."""
    if pence or any(w in words for w in EXACT_MONEY) or (mix < 0.2 and high <= 3000):
        return round(value, 2)
    if mix < 0.55 or high <= 150:
        return float(max(low, round(value)))
    step = 5 if high <= 3000 else 50 if high <= 30000 else 250
    return float(max(low, round(value / step) * step))


def round_count(value: int, low: int, high: int, words: str, draw: random.Random) -> int:
    """RISK-9: word caps of 303 and 1,031 read as planted. Limits and targets are round numbers; other counts of 20
    and more are mostly multiples of five, as people report them."""
    step = 0
    if any(w in words for w in LIMIT_WORDS) and value >= 20:
        step = 100 if value >= 500 else 50 if value >= 100 else 10
    elif value >= 20 and draw.random() < 0.55:
        step = 5
    if not step:
        return value
    rounded = int(round(value / step) * step)
    return rounded if low <= rounded <= high else value


class Ledger:
    def __init__(self, world: dict[str, Any], units: list[dict[str, Any]], seed: int) -> None:
        self.world = world
        self.units = units
        self.draw = random.Random(f"{seed}:ledger")  # noqa: S311  # nosec B311  # data generation
        # Its own stream, so the rounding habit changes no other draw of the ledger.
        self.mix = random.Random(f"{seed}:ledger:mix")  # noqa: S311  # nosec B311
        self.seed = seed
        self.arcs = {a["id"]: a for a in world["arcs"]}
        self.people = {p["id"]: p for p in world["people"]}
        self.containers = {c["id"]: c for c in world["containers"]}
        self.plans = {p.get("plan"): p for p in world["fact_plans"]}
        self.senders = senders_mod.all_senders(world)
        orgs = {s["org"]: s["id"] for s in self.senders.values() if s.get("org")}
        self.arc_sender = {a["id"]: orgs.get(senders_mod.arc_org(world, a) or "") for a in world["arcs"]}
        self.facts: list[dict[str, Any]] = []
        self.problems: list[str] = []
        self.by_bucket: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for spec in units:
            for bucket in bucket_of(spec):
                self.by_bucket[bucket].append(spec)
        for items in self.by_bucket.values():
            items.sort(key=lambda s: s["date"])
        self.supply: Counter[str] = Counter()
        self.fact_buckets: dict[str, set[str]] = defaultdict(set)
        self.load: Counter[str] = Counter()
        # Values already in an arc's chain document: a version edit swaps a value wherever it stands, so two facts
        # of one document must never share one.
        self.chain_values: dict[str, set[Any]] = defaultdict(set)

    # ---- values --------------------------------------------------------------------------------------------
    def value(
        self, plan: dict[str, Any], avoid: Any = None, pence: bool = False, taken: set[Any] | None = None
    ) -> dict[str, Any]:
        draw, kind = self.draw, plan["type"]
        arc = self.arcs[plan["arc"]]
        for _ in range(20):
            if kind == "money":
                low, high = plan["range"]
                out: dict[str, Any] = {
                    "type": "money",
                    "v": round_money(draw.uniform(low, high), low, high, pence, plan_words(plan), self.mix.random()),
                    "currency": "GBP",
                    "range": [low, high],
                }
            elif kind == "count":
                low, high = plan["range"]
                # r3-checks A4 bounds every count at 100,000; a G1 range may reach past it.
                top = min(int(high), COUNT_MAX)
                n = round_count(draw.randint(min(int(low), top), top), int(low), top, plan_words(plan), draw)
                out = {"type": "count", "v": n, "range": [low, high]}
            elif kind == "date":
                first, last = self.date_range(plan, arc)
                span = max(0, (last - first).days)
                day = snap_date(first + timedelta(days=draw.randint(0, span)), plan_words(plan), last)
                out = {"type": "date", "v": day.isoformat()}
            elif kind == "time":
                low, high = (plan.get("range") or ["08:00", "19:00"])[:2]
                lo, hi = to_minutes(low), to_minutes(high)
                minute = draw.randint(lo // 15, max(lo // 15, hi // 15)) * 15
                out = {"type": "time", "v": f"{minute // 60:02d}:{minute % 60:02d}", "range": [low, high]}
            else:
                choices = [c for c in plan.get("choices") or [] if c != (avoid or {}).get("v")] or ["(unset)"]
                if plan["shape"] == "list":
                    out = {"type": kind, "v": list(plan.get("choices") or [])}
                else:
                    out = {"type": kind, "v": draw.choice(choices)}
            if (avoid is None or out["v"] != avoid.get("v")) and out["v"] not in (taken or ()):
                return out
        return out

    def date_range(self, plan: dict[str, Any], arc: dict[str, Any]) -> tuple[date, date]:
        raw = plan.get("range") if isinstance(plan.get("range"), list) else None
        try:
            first, last = (
                (date.fromisoformat(str(raw[0])[:10]), date.fromisoformat(str(raw[1])[:10]))
                if raw
                else (date.fromisoformat(arc["start"]), date.fromisoformat(arc["end"]))
            )
        except ValueError:
            first, last = date.fromisoformat(arc["start"]), date.fromisoformat(arc["end"])
        return min(first, last), max(first, last)

    def new_fact(
        self, plan: dict[str, Any], value: dict[str, Any], status: str, key: bool, **extra: Any
    ) -> dict[str, Any]:
        fact = {
            "fact": f"f{len(self.facts) + 1:04d}",
            "arc": plan["arc"],
            "subject": plan["subject"],
            "attribute": plan["attribute"],
            "value": value,
            "valid_from": None,
            "valid_to": None,
            "status": status,
            "supersedes": None,
            "superseded_by": None,
            "shape": plan["shape"],
            "statements": [],
            "key_eligible": key,
            "partition": None,
            "closed_world": False,
            "plan": plan["plan"],
            "about": plan.get("about", ""),
            **extra,
        }
        self.facts.append(fact)
        return fact

    @staticmethod
    def link(old: dict[str, Any], new: dict[str, Any]) -> None:
        old["superseded_by"], new["supersedes"] = new["fact"], old["fact"]

    # ---- shapes -> facts and statement requests --------------------------------------------------------------
    def pick_bucket(
        self, plan: dict[str, Any], allowed: tuple[str, ...] = tuple(SUPPLY_NEED), avoid: tuple[str, ...] = ()
    ) -> str:
        arc = self.arcs[plan["arc"]]
        if plan.get("type") != "person":
            # A call log row has no text: it can only hold who called (the pilot had booking statuses in calls).
            avoid = (*avoid, "call")
        if not self.arc_sender.get(arc["id"]) or plan.get("type") not in AUTO_MAIL_TYPES:
            # Automated mail comes from the organisation the matter is with; a matter with none gets no such mail.
            # A template fills in a figure or a date; "your breakfast club place at Devon coast" states nothing.
            avoid = (*avoid, "auto_mail")
        if any(w in plan_words(plan) for w in INCOME_WORDS):
            avoid = (*avoid, "payment")
        kinds = [k for k in plan.get("kinds") or [] if k in allowed and k not in avoid]
        anywhere = [k for k in allowed if k not in avoid and self.domain_ok(k, arc["domain"])]
        # A planned place already far over its §4.4 row gives way to one still short: every extra statement in a
        # saturated kind raises that kind's evidence density (GV-1) without adding supply anyone needs.
        if not kinds or all(self.supply[k] >= SUPPLY_NEED[k] * SATURATED for k in kinds):
            short = [k for k in anywhere if self.supply[k] < SUPPLY_NEED[k] * 1.15]
            kinds = short or kinds or anywhere
        need = {k: (SUPPLY_NEED.get(k, 1) * 1.15 - self.supply[k]) / SUPPLY_NEED.get(k, 1) for k in kinds}
        return max(kinds, key=lambda k: (need[k], self.draw.random()))

    @staticmethod
    def domain_ok(bucket: str, domain: str) -> bool:
        work = {"slack", "work_human_mail", "task", "transcript", "document", "calendar", "auto_mail"}
        private = {
            "wa_group",
            "wa_dm",
            "tg_large",
            "tg_dm",
            "personal_mail",
            "payment",
            "call",
            "note",
            "calendar",
            "document",
            "auto_mail",
            "transcript",
        }
        return bucket in (work if domain == "work" else private)

    def expand(self, plan: dict[str, Any]) -> list[dict[str, Any]]:
        """Facts for one plan and the ordered statement requests that place them."""
        shape, speaker = plan["shape"], plan.get("speaker") or "owner"
        reqs: list[dict[str, Any]] = []

        def req(fact: dict[str, Any], role: str, bucket: str, **extra: Any) -> None:
            reqs.append(
                {"fact": fact, "role": role, "bucket": bucket, "speaker": extra.pop("speaker", speaker), **extra}
            )

        if shape in ("direct", "context"):
            fact = self.new_fact(plan, self.value(plan), "current", True)
            first = self.pick_bucket(plan)
            req(fact, "states", first)
            if shape == "context" or self.draw.random() < DIRECT_ECHO:
                req(fact, "confirms", self.pick_bucket(plan, CONVERSATION), later=True, other_speaker=True)
        elif shape == "qa":
            fact = self.new_fact(plan, self.value(plan), "current", True)
            bucket = self.pick_bucket(plan, CONVERSATION)
            req(fact, "asks", bucket, other_speaker=True, avoid_author=speaker)
            req(fact, "answers", bucket, same_unit=True)
        elif shape == "correction":
            old = self.new_fact(plan, self.value(plan), "superseded", False)
            new = self.new_fact(plan, self.value(plan, old["value"]), "current", True)
            self.link(old, new)
            bucket = self.pick_bucket(plan)
            req(old, "states", bucket)
            second = self.pick_bucket(plan) if self.draw.random() < 0.4 else bucket
            if second == "calendar":
                # Two confirmed events for one meeting (review 2, f0588): the move is said elsewhere.
                second = self.pick_bucket(plan, CONVERSATION)
            req(
                new,
                "corrects",
                second,
                later=True,
                same_unit=bucket in CONVERSATION and self.draw.random() < 0.5,
            )
            if self.draw.random() < CORRECTION_ECHO:
                req(new, "confirms", self.pick_bucket(plan, CONVERSATION), later=True, other_speaker=True)
        elif shape == "cancellation":
            old = self.new_fact(plan, self.value(plan), "cancelled", True)
            new = self.new_fact(plan, {"type": "text", "v": "cancelled"}, "current", True)
            self.link(old, new)
            first = self.pick_bucket(plan)
            req(old, "states", first)
            second = (
                "auto_mail"
                if first == "calendar" and self.arc_sender.get(plan["arc"])
                else self.pick_bucket(plan, avoid=("calendar",))
            )
            req(new, "corrects", second, later=True)
        elif shape == "contradiction":
            a = self.new_fact(plan, self.value(plan), "disputed", True)
            b = self.new_fact(plan, self.value(plan, a["value"]), "disputed", True)
            first = self.pick_bucket(plan)
            req(a, "states", first)
            req(b, "contradicts", self.pick_bucket(plan, avoid=(first,)), later=True, other_speaker=True)
        elif shape == "version":
            taken = self.chain_values[plan["arc"]]
            old = self.new_fact(plan, self.value(plan, taken=taken), "superseded", False)
            taken.add(old["value"]["v"])
            new = self.new_fact(plan, self.value(plan, old["value"], taken=taken), "current", True)
            taken.add(new["value"]["v"])
            self.link(old, new)
            req(old, "states", "document", version="early")
            req(new, "corrects", "document", version="late", same_unit=True)
        elif shape == "chain":
            # A chain's fee is quoted, invoiced and paid at a round figure (RISK-9); till-style words still keep pence.
            fact = self.new_fact(plan, self.value(plan), "current", True)
            kinds = [
                k
                for k in plan.get("kinds") or []
                if k in SUPPLY_NEED
                and (k != "auto_mail" or (self.arc_sender.get(plan["arc"]) and plan.get("type") in AUTO_MAIL_TYPES))
            ][:3]
            # A work fee is paid by the company, not on the owner's card at 22:21 on a Saturday (review 2, RISK-5).
            no_row = self.arcs[plan["arc"]]["domain"] == "work" or any(w in plan_words(plan) for w in INCOME_WORDS)
            if no_row:
                kinds = [k for k in kinds if k != "payment"]
            for k in ("document", "payment"):
                if k == "payment" and no_row:
                    continue
                if plan["type"] == "money" and k not in kinds and len(kinds) < 3:
                    kinds.append(k)
            if len(kinds) < 2:
                kinds.append(self.pick_bucket(plan, CONVERSATION, tuple(kinds)))
            order = sorted(kinds, key=lambda k: {"document": 0, "auto_mail": 1, "payment": 2}.get(k, 3))
            for n, bucket in enumerate(order):
                req(fact, "states" if n == 0 else "confirms", bucket, later=n > 0)
        elif shape == "list":
            fact = self.new_fact(plan, self.value(plan), "current", True)
            bucket = self.pick_bucket(plan, CONVERSATION)
            for n, item in enumerate(fact["value"]["v"]):
                spk = item if item in self.people else speaker
                req(
                    fact,
                    "states",
                    bucket,
                    item=n,
                    same_unit=n > 0 and self.draw.random() < 0.6,
                    later=n > 0,
                    speaker=spk,
                )
        elif shape == "status":
            steps = list(plan.get("choices") or ["planned", "in progress", "done"])[:4]
            prev = None
            for n, step in enumerate(steps):
                fact = self.new_fact(
                    plan,
                    {"type": "text", "v": step},
                    "current" if n == len(steps) - 1 else "superseded",
                    n == len(steps) - 1,
                )
                if prev:
                    self.link(prev, fact)
                req(fact, "states", self.pick_bucket(plan), later=n > 0)
                prev = fact
        elif shape == "recurring":
            drawn = self.draw.choice(WEEKDAYS[:6])
            named = named_weekday(plan_words(plan))
            day = WEEKDAYS[named] if named is not None and named < 6 else drawn
            old = self.new_fact(plan, self.value(plan) | {"weekday": day}, "current", True)
            req(old, "states", "calendar", series=True)
            req(old, "confirms", self.pick_bucket(plan, CONVERSATION), later=True)
            if self.draw.random() < 0.6:
                old["status"], old["key_eligible"] = "superseded", False
                new_day = self.draw.choice([d for d in WEEKDAYS[:6] if d != day])
                new = self.new_fact(plan, self.value(plan) | {"weekday": new_day}, "current", True)
                # DEBT-7: "Saturday morning challenge run" stayed in `about` after the run moved to Thursday.
                new["about"] = re.sub(
                    r"\b(" + "|".join(WEEKDAYS) + r")s?\b\s*", "", str(new["about"]), flags=re.IGNORECASE
                ).strip()
                self.link(old, new)
                req(new, "corrects", self.pick_bucket(plan, CONVERSATION), later=True)
        elif shape == "implied":
            fact = self.new_fact(plan, self.value(plan), "current", True)
            req(fact, "implies", self.pick_bucket(plan, CONVERSATION))
            req(fact, "implies", "calendar", later=True)
        return reqs

    # ---- placement ---------------------------------------------------------------------------------------------
    def plan_versions(self) -> dict[str, Any]:
        """§4.4 wants ~52 version keys over 10 chains (<= 6 per chain), but the arc writers planned about one version
        fact per arc. So 10 chain arcs are picked, spread over the age bands, and each gets up to 6 version facts on
        its one chain document (its own version plans first, then numeric or date plans re-shaped); version plans of
        every other arc become corrections that keep a document kind."""
        plans = self.world["fact_plans"]
        # In order of preference: chain and cancellation plans are taken last, they have their own §4.3 shares.
        convertible = ("version", "direct", "correction", "context", "qa", "chain", "cancellation")
        by_arc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for plan in plans:
            if plan.get("arc") in self.arcs:
                by_arc[plan["arc"]].append(plan)

        def fit(plan: dict[str, Any]) -> bool:
            return plan.get("shape") == "version" or (
                plan.get("shape") in convertible and plan.get("type") in ("money", "count", "date", "time")
            )

        ranked = sorted(by_arc, key=lambda a: (-sum(fit(p) for p in by_arc[a]), a))
        full = [a for a in ranked if sum(fit(p) for p in by_arc[a]) >= VERSIONS_PER_CHAIN]
        ranked = full if len(full) >= CHAIN_ARCS else ranked[: CHAIN_ARCS * 2]
        ranked.sort(key=lambda a: self.arcs[a]["end"])
        chosen = (
            [ranked[round(i * (len(ranked) - 1) / (CHAIN_ARCS - 1))] for i in range(CHAIN_ARCS)]
            if len(ranked) >= CHAIN_ARCS
            else ranked
        )
        chosen = list(dict.fromkeys(chosen))
        moved: Counter[str] = Counter()
        for arc_id, arc_plans in by_arc.items():
            if arc_id in chosen:
                order = sorted(
                    arc_plans,
                    key=lambda p: convertible.index(p["shape"]) if p.get("shape") in convertible else len(convertible),
                )
                n = 0
                for plan in order:
                    if n < VERSIONS_PER_CHAIN and fit(plan):
                        if plan["shape"] != "version":
                            plan["planned_shape"], plan["shape"] = plan["shape"], "version"
                            moved["to_version"] += 1
                        n += 1
                    elif plan["shape"] == "version":
                        plan["planned_shape"], plan["shape"] = "version", "correction"
                        moved["to_correction"] += 1
                    if plan["shape"] == "version" and "document" not in (plan.get("kinds") or []):
                        plan["kinds"] = ["document", *(plan.get("kinds") or [])]
            else:
                for plan in arc_plans:
                    if plan.get("shape") == "version":
                        plan["planned_shape"], plan["shape"] = "version", "correction"
                        moved["to_correction"] += 1
        self.chain_arcs = chosen
        return {"chain_arcs": chosen, **moved}

    def place_all(self) -> None:
        self.versions = self.plan_versions()
        plans = list(self.world["fact_plans"])
        self.draw.shuffle(plans)
        chains = self.version_chains()
        for plan in plans:
            if plan.get("shape") not in world_mod.SHAPES or plan.get("arc") not in self.arcs:
                continue
            reqs = self.expand(plan)
            self.place(plan, reqs, chains)
        self.date_after_talk()

    def date_after_talk(self) -> None:
        """Where a dated fact could only be placed on or after its date (fixed chain-document versions, a full
        window), the date moves instead: a few days to three weeks after the last talk of it, on its named weekday.
        Facts stated in a calendar event keep their date, the event sits on it."""
        units = {u["unit"]: u for u in self.units}
        plans = {p.get("plan"): p for p in self.world["fact_plans"]}
        by_plan: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        for fact in self.facts:
            by_plan[fact["plan"]].append(fact)
        for plan_id, facts in by_plan.items():
            plan = plans.get(plan_id)
            if plan is None or event_date(plan, [{"fact": f} for f in facts]) is None:
                continue
            stated = [units[s["unit"]] for f in facts for s in f["statements"]]
            if any(u["kind"] == "calendar" for u in stated):
                continue
            taken = {str(f["value"]["v"]) for f in facts}
            words = plan_words(plan)
            for fact in facts:
                if fact["value"].get("type") != "date":
                    continue
                said = [
                    datetime.fromisoformat(units[s["unit"]]["slots"][s["slot"]]["time"]).date()
                    for s in fact["statements"]
                ]
                if not said or max(said) < date.fromisoformat(str(fact["value"]["v"])[:10]):
                    continue
                start = max(said) + timedelta(days=self.draw.randint(3, 21))
                day = snap_date(start, words, start + timedelta(days=6))
                while day <= max(said) or day.isoformat() in taken:
                    # A snapped bank holiday can fall back before the talk; look further ahead.
                    start += timedelta(days=14)
                    day = snap_date(start, words, start + timedelta(days=6))
                taken.add(day.isoformat())
                fact["value"]["v"] = day.isoformat()

    def version_chains(self) -> dict[str, dict[str, Any]]:
        """One 1x chain unit per arc with version facts (the 10 chains of §1.3)."""
        arcs = sorted({p["arc"] for p in self.world["fact_plans"] if p.get("shape") == "version"})
        chains = [u for u in self.units if u["kind"] == "document" and u.get("chain") and "1x" in u["sizes"]]
        spare = [u for u in self.units if u["kind"] == "document" and u.get("chain") and "1x" not in u["sizes"]]
        out = {}
        for arc_id in arcs:
            arc = self.arcs[arc_id]
            free = [u for u in chains + spare if u["arc"] is None]
            pool = (
                [u for u in chains if u["arc"] is None and len(u["slots"]) >= 3]
                or [u for u in free if len(u["slots"]) >= 3]
                or free
            )
            if not pool:
                self.problems.append(f"no chain unit left for arc {arc_id}")
                continue
            # A chain unit dated near the as-of time lost its later versions in G2; a chain needs at least three.
            unit = min(pool, key=lambda u: (len(u["slots"]) < 3, abs((date.fromisoformat(u["date"]) - mid(arc)).days)))
            self.move_unit(unit, mid(arc))
            unit["sizes"] = ["1x", "10x"]
            unit["arc"] = arc_id
            unit["domain"] = arc["domain"]
            out[arc_id] = unit
        return out

    def move_unit(self, unit: dict[str, Any], day: date) -> None:
        """Re-date a single-author unit (documents) so its versions fall inside the arc."""
        old = date.fromisoformat(unit["date"])
        shift = day - old
        for slot in unit["slots"]:
            moment = datetime.fromisoformat(slot["time"]) + shift
            slot["time"] = rhythm.iso(rhythm.clamp(rhythm.local(moment.date(), moment.hour * 60 + moment.minute)))
        unit["date"] = day.isoformat()
        unit["start"], unit["end"] = unit["slots"][0]["time"], unit["slots"][-1]["time"]

    def place(self, plan: dict[str, Any], reqs: list[dict[str, Any]], chains: dict[str, dict[str, Any]]) -> None:
        arc = self.arcs[plan["arc"]]
        lo, hi = date.fromisoformat(arc["start"]), min(date.fromisoformat(arc["end"]), AS_OF.date())
        try:
            target = date.fromisoformat(str(plan.get("when", ""))[:10])
        except ValueError:
            target = mid(arc)
        event = event_date(plan, reqs)
        if event is not None:
            # Talk about a dated event comes before it (BUG-3: a session was "cancelled" three weeks after its date).
            hi = min(hi, event - timedelta(days=1))
            if hi < lo:
                lo = max(date.fromisoformat(arc["start"]) - timedelta(days=21), event - timedelta(days=21))
                hi = max(lo, event - timedelta(days=1))
            for item in reqs:
                item["before_event"], item["event"] = True, event
        target = min(max(target, lo), hi)
        last_unit: dict[str, Any] | None = None
        last_date = lo
        last_time: datetime | None = None
        asker: str | None = None
        early_at = 0
        span = max(1, (hi - lo).days)
        for item in reqs:
            if item.get("later"):
                target = min(hi, last_date + timedelta(days=self.draw.randint(1, max(2, span // 5))))
            if item.get("later") or item["role"] in LATER_ROLES:
                # An answer or correction comes after what it follows, also on the same day (BUG-3).
                item["not_before"] = last_time
            if item["role"] == "answers" and asker:
                item["avoid_author"] = asker
            if item.get("series"):
                found = self.own_series(plan, item, arc, target)
                if found is None:
                    self.problems.append(f"plan {plan['plan']}: no week for its own series near {target}")
                    continue
                self.attach(*found, item, arc)
                last_unit, last_date = found[0], date.fromisoformat(found[1]["time"][:10])
                continue
            if item["role"] == "implies" and event is not None and item["bucket"] != "calendar":
                item["window"] = (event - timedelta(days=HINT_DAYS), event - timedelta(days=1))
                target = event - timedelta(days=self.draw.randint(1, HINT_DAYS))
            if item["bucket"] == "document" and item.get("version") and plan["arc"] in chains:
                unit = chains[plan["arc"]]
                versions = unit["slots"]
                # The change lands on any later version, so middle versions differ too, not only the last one.
                if item["version"] == "early":
                    index = self.draw.randint(0, max(0, len(versions) - 2))
                else:
                    index = min(len(versions) - 1, early_at + self.draw.choice((1, 1, 2)))
                early_at = index
                self.attach(unit, versions[index], item, arc)
                last_unit, last_date = unit, date.fromisoformat(versions[index]["time"][:10])
                last_time = datetime.fromisoformat(versions[index]["time"])
                continue
            found = self.locate(item, arc, target, last_date if item.get("later") else lo, hi, last_unit)
            if found is None and item["bucket"] not in ("calendar", "payment", "call"):
                # No fitting chat or sender in the window: the statement goes to another kind rather than a misfit.
                for other in (b for b in ("work_human_mail", "personal_mail", "note", "task") if b != item["bucket"]):
                    if self.domain_ok(other, arc["domain"]):
                        item["bucket"] = other
                        found = self.locate(item, arc, target, last_date if item.get("later") else lo, hi, last_unit)
                        if found is not None:
                            break
            moved = False
            if found is None and item.pop("window", None):
                # No record in the week before the date: the hint goes where talk fits and the date follows it.
                found = self.locate(item, arc, target, lo, hi, last_unit)
                moved = found is not None
            if found is None:
                self.problems.append(f"plan {plan['plan']}: no unit or slot for {item['bucket']} near {target}")
                continue
            unit, slot = found
            # Read before attach: a calendar slot is moved onto the event it states.
            said = datetime.fromisoformat(slot["time"])
            if moved and not self.date_after_hint(plan, item["fact"], said.date()):
                self.problems.append(f"plan {plan['plan']}: implied date kept {(event or said.date()) - said.date()}")
            self.attach(unit, slot, item, arc)
            if item["role"] == "asks":
                asker = slot["author"]
            last_unit, last_date = unit, said.date()
            if unit["kind"] != "calendar":
                last_time = said

    def date_after_hint(self, plan: dict[str, Any], fact: dict[str, Any], said: date) -> bool:
        """An implied date moved one to six days after its hint, on the plan's weekday when it names one."""
        words = plan_words(plan)
        if "bank holiday" in words or "bank-holiday" in words:
            return False
        want = named_weekday(words)
        days = [said + timedelta(days=n) for n in range(1, HINT_DAYS + 1)]
        days = [d for d in days if want is None or d.weekday() == want]
        if not days:
            return False
        fact["value"]["v"] = self.draw.choice(days).isoformat()
        return True

    def own_series(
        self, plan: dict[str, Any], item: dict[str, Any], arc: dict[str, Any], day: date
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """REVIEW-3 BUG-9: a routine went into an unrelated series' description ("Book club / School-gate handover
        has moved to Thu 6:30pm"), at a time the event did not have. A routine gets its own weekly series, titled
        after it, on its weekday and at its time; G2's series carry no facts."""
        fact = item["fact"]
        value = fact["value"]
        weekday = WEEKDAYS.index(value["weekday"]) if value.get("weekday") in WEEKDAYS else day.weekday()
        minute = to_minutes(value["v"]) if value.get("type") == "time" else 18 * 60
        first = day + timedelta(days=(weekday - day.weekday()) % 7)
        while first > AS_OF.date() - timedelta(days=7):
            first -= timedelta(days=7)
        rule = f"FREQ=WEEKLY;BYDAY={CODES[weekday]}"
        every = expand_rrule(rule, rhythm.local(first, minute), AS_OF)
        if not every:
            return None
        instances = every[: self.draw.randint(4, 16)]
        cal = "work" if arc["domain"] == "work" else "family"
        people = [
            p
            for p in arc.get("people") or []
            if p != "owner" and self.people.get(p, {}).get("relation") in world_mod.WORK_RELATIONS
        ]
        attendees = sorted(self.draw.sample(people, min(len(people), self.draw.randint(1, 4)))) if cal == "work" else []
        number = 1 + max(
            (
                int(u["unit"].rsplit("-", 1)[1])
                for u in self.units
                if u["kind"] == "calendar" and u["unit"][-1].isdigit()
            ),
            default=0,
        )
        start = rhythm.iso(instances[0])
        slot: dict[str, Any] = {
            "slot": 0,
            "id": self.rid(),
            "time": start,
            "author": "owner",
            "reply_to_slot": None,
            "thread": None,
            "native": {
                "uid": f"{self.rid(26)}@gcal.example",
                "recurrence_id": None,
                "sequence": 0,
                "exdate": [],
                "calendar_name": "Work" if cal == "work" else "Family",
            },
            "facts": [],
            "len": 60,
            "attendees": attendees,
            "meeting": "solo" if not attendees else "one_to_one" if len(attendees) == 1 else "group",
            "duration_min": self.draw.choice((30, 45, 60)),
            "all_day": False,
            "recurrence_id": None,
        }
        unit: dict[str, Any] = {
            "unit": f"u-calendar-{number}",
            "kind": "calendar",
            "sub": cal,
            "account": f"calendar-{cal}",
            "container": f"cal-{cal}",
            "date": instances[0].date().isoformat(),
            "start": start,
            "end": start,
            "sizes": ["1x", "10x"],
            "pilot": False,
            "arc": arc["id"],
            "people": ["owner"],
            "topic": arc.get("title"),
            "allowed_attributes": [],
            "forbid": [],
            "length": {"tokens": 15},
            "slots": [slot],
            "series": True,
            "title": series_title(str(plan.get("about") or fact["about"])),
            "rrule": f"{rule};COUNT={len(instances)}",
            "domain": arc["domain"],
            "own_plan": plan["plan"],
        }
        self.units.append(unit)
        self.by_bucket["calendar"].append(unit)
        return unit, slot

    def locate(
        self,
        item: dict[str, Any],
        arc: dict[str, Any],
        target: date,
        lo: date,
        hi: date,
        last_unit: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """A unit and slot for one statement: the previous unit when the shape wants the same one, else the best unit
        in the window; a full unit is skipped, and a window with nothing left is widened by three weeks (a later
        statement near the arc's end otherwise has a window of days)."""
        if item.get("same_unit") and last_unit is not None and item["bucket"] in bucket_of(last_unit):
            slot = self.find_slot(last_unit, item, arc, after=True)
            if slot is not None:
                return last_unit, slot
        tried: set[str] = set()
        windows = (
            [item["window"]]
            if item.get("window")
            else [(lo, hi), (lo - timedelta(days=21), hi)]
            if item.get("before_event")
            else [(lo, hi), (lo, min(AS_OF.date(), hi + timedelta(days=21)))]
        )
        for bottom, top in windows:
            for _ in range(4):
                unit = self.find_unit(item, arc, target, bottom, top, tried)
                if unit is None:
                    break
                slot = self.find_slot(unit, item, arc, after=unit is last_unit)
                if slot is not None:
                    return unit, slot
                tried.add(unit["unit"])
        return None

    def find_unit(
        self, item: dict[str, Any], arc: dict[str, Any], target: date, lo: date, hi: date, skip: set[str] | None = None
    ) -> dict[str, Any] | None:
        bucket = item["bucket"]
        best: tuple[float, dict[str, Any]] | None = None
        people = set(arc.get("people") or [])
        for spec in self.by_bucket.get(bucket, []):
            if skip and spec["unit"] in skip:
                continue
            day = date.fromisoformat(spec["date"])
            if not (lo - timedelta(days=3) <= day <= hi + timedelta(days=3)):
                continue
            if spec.get("series"):
                # A series holds only its own routine (own_series), never another matter's line (REVIEW-3 BUG-9).
                continue
            if spec["kind"] == "payment" and spec["account"] != "bank-current" and by_bank(item["fact"], self.plans):
                continue
            if spec["kind"] in EXCLUSIVE | {"mail"} and spec["arc"] not in (None, arc["id"]):
                continue
            if spec["kind"] == "mail" and spec.get("mail_type") == "auto":
                # Only the matter's own organisation sends its mail (BUG-4): a free automated mail of the same
                # account is handed to that sender when the fact is attached.
                own = self.arc_sender.get(arc["id"])
                if own is None or spec["arc"] is not None or any(s["facts"] for s in spec["slots"]):
                    continue
                # Personal automated mail also sits in the personal_mail bucket; a template carries a figure, a date
                # or a cancellation notice, never a place, a person or a list ("your place at Devon coast").
                fact = item["fact"]
                if item["role"] == "asks" or (
                    fact["value"]["type"] not in AUTO_MAIL_TYPES and fact["shape"] != "cancellation"
                ):
                    continue
                if spec["account"] != self.senders[own]["account"]:
                    continue
            if self.load[spec["unit"]] >= MULTI_CAP.get(spec["kind"], 1) * max(1, len(spec["slots"])):
                continue
            score: float = abs((day - target).days)
            if "1x" not in spec["sizes"]:
                # Promoting a 10x unit grows 1x past its §1.3 count; take it only when no 1x unit fits the window.
                score += PROMOTE_PENALTY
            container = self.containers.get(spec["container"], {})
            if spec["container"] in (arc.get("containers") or []):
                score -= 30
            elif spec["kind"] == "message":
                # A fact goes only to a chat where it fits (BUG-1: a private discount in a public news channel, a
                # repairs list sent to a sister as "Mum"): the arc's own chats, or a chat with the arc's people.
                members = set(container.get("members") or [])
                if container.get("type") in ("large_group", "channel"):
                    continue
                if container.get("domain") not in (None, arc["domain"]) or not members & people:
                    continue
                if container.get("type") == "dm":
                    score -= 25
            if spec.get("domain") and spec["domain"] != arc["domain"]:
                if spec["kind"] == "calendar":
                    # Review 2 RISK-5: knee physio on "1:1 Samuel", a work cohort on "Kids with their dad".
                    continue
                score += 40
            if spec["kind"] == "mail" and spec.get("mail_type") == "human":
                # Each thread got about one fact whatever its length, so a one-mail thread was 91 % evidence and a
                # 7+ thread 19 %: GV-1 read evidence off thread size. Longer threads draw facts in proportion.
                score -= MAIL_SIZE_BONUS * (min(len(spec["slots"]), 8) - 1)
            if spec["arc"] == arc["id"]:
                # Several facts of one matter share a document, note or transcript, as in life; spreading them one
                # per file would make nearly every file evidence (§4.4 densities).
                score -= SAME_ARC_BONUS.get(spec["kind"], 5)
            score += self.draw.random()
            if best is None or score < best[0]:
                best = (score, spec)
        return None if best is None else best[1]

    def find_slot(
        self, unit: dict[str, Any], item: dict[str, Any], arc: dict[str, Any], after: bool
    ) -> dict[str, Any] | None:
        cap = MULTI_CAP.get(unit["kind"], 1)
        slots: list[dict[str, Any]] = [
            s for s in unit["slots"] if len([f for f in s["facts"] if f["role"] != "background"]) < cap
        ]
        slots = [
            s for s in slots if (not s.get("bot") and s["author"] != "channel") or unit.get("chat_type") == "channel"
        ]
        slots = [s for s in slots if not s.get("media") or s.get("caption")]
        if item.get("not_before") and unit["kind"] != "calendar":
            slots = [s for s in slots if datetime.fromisoformat(s["time"]) > item["not_before"]]
        if item.get("event") and unit["kind"] != "calendar":
            slots = [s for s in slots if datetime.fromisoformat(s["time"]).date() < item["event"]]
        if item.get("window"):
            first, last = item["window"]
            slots = [s for s in slots if first <= datetime.fromisoformat(s["time"]).date() <= last]
        if item.get("avoid_author"):
            # Nobody asks a question and answers it themself (DEBT-7: 28 Q&A facts had one speaker for both).
            slots = [s for s in slots if s["author"] != item["avoid_author"]]
        if unit["kind"] == "payment" or unit["kind"] == "call":
            if item.get("not_before") and date.fromisoformat(unit["date"]) < item["not_before"].date():
                return None
            if item.get("event") and date.fromisoformat(unit["date"]) >= item["event"]:
                return None
            return self.add_row(unit, item, arc)
        if after and item.get("same_unit"):
            used = [
                s["slot"]
                for s in unit["slots"]
                if any(f["fact"] == item["fact"]["fact"] or f.get("plan") == item["fact"]["plan"] for f in s["facts"])
            ]
            if used:
                # No later turn here: the answer or follow-up goes to another unit, never the asking record itself.
                slots = [s for s in slots if s["slot"] > max(used)]
        if not slots:
            return None
        speaker = item["speaker"]
        container = self.containers.get(unit["container"], {})
        members = set(container.get("members") or [])
        mail_people = {p for s in unit["slots"] for p in [s["author"], *s.get("to", []), *s.get("cc", [])]}
        if (
            unit["kind"] == "message"
            and container.get("type") not in ("large_group", "channel")
            and speaker not in members
        ):
            speaker = "owner"
        if item.get("other_speaker"):
            options = [s for s in slots if s["author"] != "owner"]
            slots = options or slots
            exact = [s for s in slots if s["author"] == speaker]
            return self.draw.choice(exact or slots)
        # Any position in the thread: taking the first free slot put mail evidence on thread openers only, and the
        # later, quoting replies became a GV-1 giveaway (human mail AUC 0.95 on the pilot).
        exact = [s for s in slots if s["author"] == speaker]
        if exact:
            return self.draw.choice(exact)
        slot = self.draw.choice(slots)
        reassign = (
            unit["kind"] == "message" and container.get("type") not in ("large_group", "channel") and speaker in members
        ) or (unit["kind"] == "mail" and unit.get("mail_type") == "human" and speaker in mail_people)
        if reassign:
            slot["author"] = speaker
        return slot

    def add_row(self, unit: dict[str, Any], item: dict[str, Any], arc: dict[str, Any]) -> dict[str, Any]:
        """Payments and calls are script rows: the fact adds its own row to that day's unit."""
        fact = item["fact"]
        base = unit["slots"][0]
        moment = datetime.fromisoformat(base["time"]) + timedelta(minutes=self.draw.randint(10, 300))
        after = item.get("not_before")
        if after and after.date() == moment.date() and moment <= after:
            moment = after + timedelta(minutes=self.draw.randint(5, 90))
        if moment.date() != date.fromisoformat(unit["date"]):
            moment = datetime.fromisoformat(base["time"])
            if after and moment <= after:
                moment = after + timedelta(minutes=1)
        slot: dict[str, Any] = {
            "slot": len(unit["slots"]),
            "id": self.rid(),
            "time": rhythm.iso(rhythm.clamp(moment)),
            "author": "owner",
            "reply_to_slot": None,
            "thread": None,
            "facts": [],
            "len": 0,
        }
        party = self.counterparty(fact, arc)
        if unit["kind"] == "payment":
            amount = fact["value"]["v"] if fact["value"]["type"] == "money" else round(self.draw.uniform(12, 90), 2)
            bank = unit["account"] == "bank-current"
            standing = bank and any(
                w in plan_words(self.plans.get(fact["plan"], {})) for w in ("rent", "standing order")
            )
            code = ("SO" if standing else "FPO") if bank else "POS"
            slot |= {
                "account": unit["account"],
                "type": code,
                "payment_type": ("standing_order" if standing else "transfer") if bank else "card",
                "counterparty": party,
                "direction": "out",
                "amount": f"{float(amount):.2f}",
                "currency": "GBP",
                # As specs.py writes a reference: the payee's name, never the subject id (its arc id leaked here).
                "reference": f"{str(party)[:12].upper()} {self.rid(6).upper()}",
                "native": {
                    "type": code,
                    "external_id": self.rid(18).upper(),
                },
            }
        else:
            # A call row shows only who and when: the fact it holds is the person (pick_bucket sends only those).
            value = fact["value"]["v"]
            person = self.people.get(value) if fact["value"]["type"] == "person" and isinstance(value, str) else None
            person = person or (self.people.get(item["speaker"]) if item["speaker"] != "owner" else None)
            person = person or next(
                (
                    self.people[p]
                    for p in arc.get("people") or []
                    if p in self.people and self.people[p]["accounts"].get("phone")
                ),
                None,
            )
            number = (person or {}).get("accounts", {}).get("phone") or "+44 20 7946 0555"
            slot |= {
                "author": person["id"] if person else "unknown",
                # A call that states a fact was answered; a missed one has no talk.
                "direction": self.draw.choice(("in", "out", "in")),
                "duration_s": self.draw.randint(20, 420),
                "counterparty": person["name"] if person else number,
                "native": {"phone": number},
            }
        unit["slots"].append(slot)
        return slot

    def counterparty(self, fact: dict[str, Any], arc: dict[str, Any]) -> str:
        subject = next((s for s in self.world["subjects"] if s["id"] == fact["subject"]), None)
        orgs = {o["id"]: o for o in self.world["orgs"]}
        project: dict[str, Any] = next((p for p in self.world["projects"] if p["id"] == arc.get("matter")), {})
        if project.get("org") in orgs:
            return str(orgs[project["org"]]["name"])
        people = [self.people[p] for p in arc.get("people") or [] if p in self.people]
        if people:
            return str(people[0]["name"])
        return str((subject or {}).get("name", "Payment"))

    def rid(self, length: int = 10) -> str:
        return "".join(self.draw.choice("0123456789abcdef") for _ in range(length))

    def attach(self, unit: dict[str, Any], slot: dict[str, Any], item: dict[str, Any], arc: dict[str, Any]) -> None:
        fact = item["fact"]
        if "1x" not in unit["sizes"]:
            unit["sizes"] = ["1x", "10x"]
            unit["promoted"] = True
        org_sender = self.arc_sender.get(arc["id"])
        if unit["kind"] == "mail" and unit.get("mail_type") == "auto" and org_sender:
            # BUG-6: the record's author and its Message-ID domain follow the new sender, or the mbox shows the old.
            sender = self.senders[org_sender]
            unit["sender"] = sender["id"]
            for s in unit["slots"]:
                s["author"] = sender["id"]
                old = str(s.get("native", {}).get("message_id") or "")
                if "@mail." in old:
                    s["native"]["message_id"] = f"{old.split('@mail.')[0]}@mail.{sender['domain']}.example>"
        entry = {"fact": fact["fact"], "role": item["role"], "plan": fact["plan"]}
        if "item" in item:
            entry["item"] = item["item"]
        slot["facts"].append(entry)
        fact["statements"].append(
            {
                "unit": unit["unit"],
                "slot": slot["slot"],
                "role": item["role"],
                "speaker": slot["author"],
                "wording_hint": None,
                **({"item": item["item"]} if "item" in item else {}),
            }
        )
        if unit["kind"] in EXCLUSIVE | {"mail"} or unit["arc"] is None:
            unit["arc"] = unit["arc"] or arc["id"]
        unit["topic"] = unit["topic"] or arc.get("title")
        self.load[unit["unit"]] += 1
        if unit.get("series") and "weekday" in fact["value"] and "BYDAY=" in unit.get("rrule", ""):
            # The series states the weekday, so the fact takes the series' day (a "Tuesday" fact sat on a Thursday).
            code = unit["rrule"].split("BYDAY=")[1].split(";")[0].split(",")[0][-2:]
            fact["value"]["weekday"] = WEEKDAYS[DAYCODE[code]]
            later = next((f for f in self.facts if f["fact"] == fact.get("superseded_by")), None)
            if later is not None and later["value"].get("weekday") == fact["value"]["weekday"]:
                later["value"]["weekday"] = WEEKDAYS[(DAYCODE[code] + 1) % 6]
        if unit["kind"] == "calendar" and fact["value"]["type"] in ("time", "date") and not unit.get("series"):
            self.retime(unit, slot, fact)
        if fact["key_eligible"] and item["role"] in VALUE_ROLES:
            for bucket in bucket_of(unit):
                if bucket not in self.fact_buckets[fact["fact"]]:
                    self.fact_buckets[fact["fact"]].add(bucket)
                    self.supply[bucket] += 1

    @staticmethod
    def retime(unit: dict[str, Any], slot: dict[str, Any], fact: dict[str, Any]) -> None:
        """A one-off event that states a time or date starts then."""
        moment = datetime.fromisoformat(slot["time"])
        value = fact["value"]["v"]
        if fact["value"]["type"] == "time":
            hour, minute = (int(x) for x in str(value).split(":"))
            new = rhythm.local(moment.date(), hour * 60 + minute)
            if slot.get("all_day"):
                slot["all_day"], slot["duration_min"] = False, 30
        else:
            day = date.fromisoformat(str(value))
            new = rhythm.local(day, moment.hour * 60 + moment.minute)
            unit["date"] = day.isoformat() if len(unit["slots"]) == 1 else unit["date"]
        slot["time"] = rhythm.iso(rhythm.clamp(new))

    # ---- Q1 top-up and checks ----------------------------------------------------------------------------------
    def top_up(self) -> None:
        """Planned before the write (§4.4): a short bucket gets a confirming statement of a key fact that already
        exists in its arc, in a unit of that bucket inside the arc's window."""
        for bucket, need in SUPPLY_NEED.items():
            tries = 0
            while self.supply[bucket] < need and tries < need * 4:
                tries += 1
                candidates = [
                    f
                    for f in self.facts
                    if f["key_eligible"]
                    and bucket not in self.fact_buckets[f["fact"]]
                    and f["statements"]
                    and f["value"]["type"] != "list"
                    and (bucket != "auto_mail" or f["value"]["type"] in AUTO_MAIL_TYPES)
                    and (
                        bucket != "payment"
                        or not any(w in plan_words(self.plans.get(f["plan"], {})) for w in INCOME_WORDS)
                    )
                    and self.domain_ok(bucket, self.arcs[f["arc"]]["domain"])
                ]
                if not candidates:
                    break
                fact = self.draw.choice(candidates)
                arc = self.arcs[fact["arc"]]
                last = max(date.fromisoformat(s_unit_date(self.units_by_id(), st)) for st in fact["statements"])
                byid = self.units_by_id()
                said = max(
                    datetime.fromisoformat(byid[st["unit"]]["slots"][st["slot"]]["time"]) for st in fact["statements"]
                )
                item: dict[str, Any] = {
                    "fact": fact,
                    "role": "confirms",
                    "bucket": bucket,
                    "speaker": "owner",
                    "not_before": said,
                }
                hi = min(date.fromisoformat(arc["end"]), AS_OF.date())
                event = event_date(self.plans[fact["plan"]], [item]) if fact["plan"] in self.plans else None
                if event is not None:
                    item["event"] = event
                    hi = min(hi, event - timedelta(days=1))
                    if hi < last:
                        continue
                unit = self.find_unit(item, arc, min(hi, last + timedelta(days=2)), last, hi)
                if unit is None:
                    continue
                slot = self.find_slot(unit, item, arc, after=False)
                if slot is not None:
                    self.attach(unit, slot, item, arc)

    def units_by_id(self) -> dict[str, dict[str, Any]]:
        return {u["unit"]: u for u in self.units}

    def planned_supply(self) -> dict[str, Any]:
        """The placement's own running count, used to steer buckets; the Q1 verdict is r3-checks' (external_q1)."""
        rows = {
            k: {"need": need, "have": self.supply[k], "pass": self.supply[k] >= need} for k, need in SUPPLY_NEED.items()
        }
        shapes = Counter(f["shape"] for f in self.facts if f["key_eligible"])
        versions = Counter(f["arc"] for f in self.facts if f["shape"] == "version" and f["key_eligible"])
        # As r3-checks' supply_table counts: key-eligible contradiction facts (§4.4 "60 >= 4 x 12").
        contradiction = sum(1 for f in self.facts if f["shape"] == "contradiction" and f["key_eligible"])
        extra = {
            "contradiction_facts": {"need": 48, "have": contradiction, "pass": contradiction >= 48},
            "version_chains": {"need": 10, "have": len(versions), "pass": len(versions) >= 10},
            "version_keys_per_chain_max": {
                "need": 6,
                "have": max(versions.values(), default=0),
                "pass": max(versions.values(), default=0) <= 6,
            },
        }
        rows |= extra
        return {
            "pass": all(r["pass"] for r in rows.values()),
            "rows": rows,
            "key_facts": sum(shapes.values()),
            "shapes": dict(shapes),
        }

    # ---- background, forbid lists, closed world, pilot ---------------------------------------------------------
    def background(self) -> None:
        """Background facts give units ordinary content up to the §4.4 densities, so evidence is not the only
        content-bearing record (GV-1). They never share a key's subject + attribute."""
        # A background line must not carry a key's text value ("in progress", "support responsiveness"): N1 found
        # an added 10x record that stated two of them through its background line.
        key_texts: dict[str, set[str]] = defaultdict(set)
        # Nor a key's exact value: N1 found '10:00' of a key in an added record that only had background.
        key_values: dict[str | None, set[Any]] = defaultdict(set)
        for f in self.facts:
            if f["shape"] != "background" and not isinstance(f["value"]["v"], list):
                key_values[f["arc"]].add(f["value"]["v"])
        for fact in self.facts:
            if fact["shape"] != "background" and isinstance(fact["value"]["v"], str) and len(fact["value"]["v"]) > 3:
                key_texts[fact["arc"]].add(fact["value"]["v"].lower())
        self.key_ranges: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
        for f in self.facts:
            rng = f["value"].get("range")
            if (
                f["shape"] != "background"
                and f["arc"] in self.arcs
                and f["value"]["type"] in ("money", "count")
                and rng
            ):
                low, high = float(rng[0]), float(rng[1])
                if 0 < low < high:
                    self.key_ranges[(str(self.arcs[f["arc"]]["domain"]), f["value"]["type"])].append((low, high))
        lines: dict[str, list[tuple[str, str, str]]] = {}
        for arc in self.arcs.values():
            subject = (arc.get("subjects") or [f"{arc['id']}-s0"])[0]
            lines[arc["id"]] = [
                (subject, f"{arc['id']}-bg{n + 1}", text)
                for n, text in enumerate(arc.get("background") or [])
                if not any(value in text.lower() for value in key_texts[arc["id"]])
            ]
        by_container: dict[str, list[str]] = defaultdict(list)
        for arc in self.arcs.values():
            for cid in arc.get("containers") or []:
                by_container[cid].append(arc["id"])
        per_free = self.background_per_free()
        shape_rates = key_shape_rates(self.facts, self.units)
        for spec in self.units:
            if spec["kind"] in ("payment", "call") or spec.get("series"):
                # A series description is invite text, not talk: "Book club / Francesca's custody spreadsheet joke"
                # was a REVIEW-3 BUG-9 tell.
                continue
            share = BACKGROUND_SHARE.get(
                f"mail:{spec.get('mail_type')}" if spec["kind"] == "mail" else spec["kind"], 0.3
            )
            arc_id = spec["arc"]
            if arc_id is None and spec["kind"] in ("message", "note", "transcript", "document", "mail"):
                options = by_container.get(spec["container"], [])
                if options and self.draw.random() < 0.35 and spec.get("mail_type") != "auto":
                    arc_id = self.draw.choice(options)
                    spec["arc"] = arc_id
                    spec["background_only"] = True
                    spec["topic"] = spec["topic"] or self.arcs[arc_id].get("title")
            if spec.get("mail_type") == "auto":
                continue
            # GV-1 on the pilot: key evidence carried digits, money and dates (message: 50 % had a digit), other
            # records hardly any. So every unit, with an arc or not, gets value-bearing background at its kind's
            # density, written from the same "role: what = value" line a key fact gets.
            domain = self.unit_domain(spec, arc_id)
            mentions = lines.get(arc_id or "") or [("everyday", f"everyday-{domain}", t) for t in EVERYDAY[domain]]
            free = [
                s
                for s in spec["slots"]
                if not s["facts"] and not s.get("bot") and (not s.get("media") or s.get("caption"))
            ]
            # One density per free slot in every unit of a kind, at the evidence-unit level (lead, round 16: the
            # non-key slots of evidence units carried 0.72 background and fact-free 10x WhatsApp 0.46).
            exact = per_free.get(background_key(spec), share) * len(free)
            want = int(exact) + (self.draw.random() < exact - int(exact))
            picked = sorted(self.draw.sample(free, max(0, min(len(free), want))), key=lambda s: int(s["slot"]))
            while picked:
                slot = picked.pop(0)
                subject, plan_id, about = self.draw.choice(mentions)
                plan = {
                    "arc": arc_id,
                    "subject": subject,
                    "attribute": "background",
                    "shape": "background",
                    "plan": plan_id,
                    "about": about,
                }
                value = self.background_value(about, slot, domain, key_values[arc_id])
                mix = shape_rates.get(background_key(spec), BACKGROUND_SHAPES)
                shape = background_shape(f"{spec['unit']}:{slot['slot']}", value["type"], mix)
                later = [s for s in picked if shape != "qa" or s["author"] != slot["author"]]
                if shape in PAIR_VOICES and later:
                    partner = later[0]
                    picked.remove(partner)
                    first, second = PAIR_VOICES[shape]
                    fact = self.new_background(plan, value, "current")
                    if shape == "correction":
                        old = self.new_background(plan, self.other_value(value, about, slot, domain), "superseded")
                        old["superseded_by"], fact["supersedes"] = fact["fact"], old["fact"]
                        self.say_background(spec, slot, old, first)
                    else:
                        self.say_background(spec, slot, fact, first)
                    self.say_background(spec, partner, fact, second)
                    continue
                self.say_background(spec, slot, self.new_background(plan, value, "current"), LONE_VOICE.get(shape, ""))

    def background_per_free(self) -> dict[str, float]:
        """Background per free slot in units holding a key fact: the kind's share over all their slots, spread over
        the slots the keys left free. Every unit of the kind then gets that density on its own free slots."""
        slots: Counter[str] = Counter()
        free: Counter[str] = Counter()
        for spec in self.units:
            if spec["kind"] in ("payment", "call") or spec.get("series") or spec.get("mail_type") == "auto":
                continue
            if not any(s["facts"] for s in spec["slots"]):
                continue
            key = background_key(spec)
            slots[key] += len(spec["slots"])
            free[key] += sum(1 for s in spec["slots"] if not s["facts"] and not s.get("bot"))
        return {key: min(1.0, BACKGROUND_SHARE.get(key, 0.3) * slots[key] / free[key]) for key in slots if free[key]}

    def new_background(self, plan: dict[str, Any], value: dict[str, Any], status: str) -> dict[str, Any]:
        fact = self.new_fact(plan, value, status, False)
        fact["partition"] = "background"
        return fact

    def other_value(self, value: dict[str, Any], about: str, slot: dict[str, Any], domain: str) -> dict[str, Any]:
        """The earlier value a background correction replaces: same type, never the same value."""
        for _ in range(8):
            old = self.draw_background_value(about, slot, domain)
            if old["type"] == value["type"] and old["v"] != value["v"]:
                return old
        if value["type"] == "date":
            return dict(value, v=(date.fromisoformat(str(value["v"])) - timedelta(days=7)).isoformat())
        if value["type"] == "time":
            hour, minute = (int(x) for x in str(value["v"]).split(":"))
            return dict(value, v=f"{(hour + 1) % 24:02d}:{minute:02d}")
        step = 1 if value["type"] == "count" else max(5, round(float(value["v"]) * 0.1))
        return dict(value, v=value["v"] + step)

    @staticmethod
    def say_background(spec: dict[str, Any], slot: dict[str, Any], fact: dict[str, Any], voice: str) -> None:
        """The tag stays "background"; `say` is the role the writer is told, drawn like a key's (write.said_role)."""
        entry = {"fact": fact["fact"], "role": "background", "plan": fact["plan"]}
        if voice and voice != "states":
            entry["say"] = voice
        slot["facts"].append(entry)
        fact["statements"].append(
            {
                "unit": spec["unit"],
                "slot": slot["slot"],
                "role": "background",
                "speaker": slot["author"],
                "wording_hint": fact["about"],
            }
        )

    def unit_domain(self, spec: dict[str, Any], arc_id: str | None) -> str:
        if arc_id in self.arcs:
            return str(self.arcs[arc_id]["domain"])
        if spec.get("domain") in ("work", "private"):
            return str(spec["domain"])
        container = self.containers.get(spec["container"], {})
        if container.get("domain") in ("work", "private"):
            return str(container["domain"])
        return "work" if spec["account"] in WORK_ACCOUNTS else "private"

    def background_value(self, about: str, slot: dict[str, Any], domain: str, taken: set[Any]) -> dict[str, Any]:
        """An ordinary value for a background line, of the types key facts have, so a number or a date in a record
        says nothing about whether it is evidence; never a value a key of the same matter has."""
        for _ in range(6):
            value = self.draw_background_value(about, slot, domain)
            if value["type"] == "text" or value["v"] not in taken:
                return value
        return {"type": "text", "v": about}

    def draw_background_value(self, about: str, slot: dict[str, Any], domain: str) -> dict[str, Any]:
        """A value of a type and size that fits what the line is about (RISK-4: biscuits at £876.26 passed A4, which
        checks only values with a range); every number carries the range it was drawn from."""
        draw = self.draw
        types, money, count = background_kind(about, domain)
        kind = draw.choice(types) if types and draw.random() < 0.85 else "text"
        # Sizes as keys have them (lead, after round 15: key money median £1,340, background £39, so 3+ digit
        # numbers and "2k" lifted evidence): a key range of the same domain, unless the thing is small by nature.
        key_ranges: dict[tuple[str, str], list[tuple[float, float]]] = getattr(self, "key_ranges", {})
        ranges = key_ranges.get((domain, kind)) if not any(w in about.lower() for w in SMALL_THINGS) else None
        if ranges and kind in ("money", "count"):
            low, high = draw.choice(ranges)
            money, count = (low, high), (int(low), int(high))
        if kind != "text" and draw.random() < BACKGROUND_PERCENT:
            return {"type": "count", "v": draw.randint(2, 60), "range": [2, 60], "unit": "%"}
        if kind == "money":
            low, high = money
            amount = math.exp(draw.uniform(math.log(low), math.log(high)))
            v = round_money(amount, low, high, False, about.lower(), self.mix.random())
            return {"type": "money", "v": v, "currency": "GBP", "range": [low, high]}
        if kind == "date":
            # Ahead of the slot: talk of a date already past ("may want them around mid-June", posted 26 Jun) read
            # as a statement after its event (review 2, 9 background statements).
            day = date.fromisoformat(slot["time"][:10]) + timedelta(days=draw.randint(2, 25))
            return {"type": "date", "v": day.isoformat()}
        if kind == "time":
            minute = draw.randrange(7 * 60, 21 * 60 + 1, 15)
            return {"type": "time", "v": f"{minute // 60:02d}:{minute % 60:02d}", "range": ["07:00", "21:00"]}
        if kind == "count":
            n = round_count(draw.randint(*count), count[0], count[1], about.lower(), draw)
            return {"type": "count", "v": n, "range": list(count)}
        return {"type": "text", "v": about}

    def forbid(self) -> None:
        keys: dict[str, set[str]] = defaultdict(set)
        for fact in self.facts:
            if fact["shape"] != "background":
                keys[fact["arc"]].add(f"{fact['subject']}.{fact['attribute']}")
        by_id = self.units_by_id()
        near: dict[str, set[str]] = defaultdict(set)
        for fact in self.facts:
            if fact["shape"] != "background":
                for st in fact["statements"]:
                    near[by_id[st["unit"]]["container"]].add(fact["arc"])
        for spec in self.units:
            # Round 11: "panel" and "Mum's lunch" were said only in evidence, so GV-1 read the topic. Other talk in
            # the same chat touches the topic too, and a leak there (f0356 "your mum's offer of a school run") is
            # forbidden like in the arc's own units.
            others = sorted(near[spec["container"]] - {spec["arc"]})
            spec["near_arcs"] = others[:2]
            spec["forbid"] = sorted({k for a in others for k in keys[a]})
            if spec["arc"] is None:
                continue
            stated = {
                f"{f['subject']}.{f['attribute']}"
                for f in self.facts
                for st in f["statements"]
                if st["unit"] == spec["unit"]
            }
            # The unit's own arc first: the prompt names only the first 12.
            own = sorted(keys[spec["arc"]] - stated)
            spec["forbid"] = own + [k for k in spec["forbid"] if k not in stated and k not in own]
            spec["allowed_attributes"] = sorted(
                {
                    f"{f['subject']}.{f['attribute']}"
                    for f in self.facts
                    if f["arc"] == spec["arc"] and f["shape"] == "background"
                }
            )

    def select_script_days(self) -> None:
        """Calls and payments at 1x: every day holding a statement, then random days up to the §1.3 counts."""
        from wcatbench.datasets.memory_r3.specs import CALLS, PAYMENTS_1X

        for kind, target in (("call", CALLS[1]), ("payment", PAYMENTS_1X)):
            units = [u for u in self.units if u["kind"] == kind]
            for unit in units:
                unit["sizes"] = ["1x", "10x"] if any(s["facts"] for s in unit["slots"]) else ["10x"]
            got = sum(len(u["slots"]) for u in units if "1x" in u["sizes"])
            rest = [u for u in units if "1x" not in u["sizes"]]
            self.draw.shuffle(rest)
            if kind == "call":
                # R9 wants 0.12-0.28 of calls missed; the fact-holding days are all answered, so the filler days
                # bring the missed ones (round 10 had 0 of 14 at 1x).
                def missed(u: dict[str, Any]) -> int:
                    return sum(s.get("direction") == "missed" for s in u["slots"])

                need = round(0.2 * target) - sum(missed(u) for u in units if "1x" in u["sizes"])
                with_missed = [u for u in rest if missed(u)]
                first = []
                for u in with_missed:
                    if need <= 0:
                        break
                    first.append(u)
                    need -= missed(u)
                rest = first + [u for u in rest if u not in first]
            for unit in rest:
                if got >= target:
                    break
                unit["sizes"] = ["1x", "10x"]
                got += len(unit["slots"])

    def rebalance(self) -> None:
        """Promoted units pushed some kinds over plan; demote fact-free 1x units of the same kind and account."""
        from wcatbench.datasets.memory_r3.specs import summary

        before = summary(self.units)["1x"]["records"]
        promoted = Counter(key_of(u) for u in self.units if u.get("promoted"))
        for key, _ in promoted.items():
            over = [
                u
                for u in self.units
                if key_of(u) == key
                and "1x" in u["sizes"]
                and not any(s["facts"] for s in u["slots"])
                and not u.get("series")
                and not u.get("promoted")
            ]
            self.draw.shuffle(over)
            extra = sum(len(u["slots"]) for u in self.units if key_of(u) == key and u.get("promoted"))
            for unit in over:
                if extra <= 0:
                    break
                unit["sizes"] = ["10x"]
                extra -= len(unit["slots"])
        self.rebalanced = {"before": before}

    def drop_orphans(self) -> int:
        """A key fact whose value statement found no unit cannot be asked about: it stops being key-eligible."""
        dropped = 0
        for fact in self.facts:
            roles = {st["role"] for st in fact["statements"]}
            if fact["key_eligible"] and not roles & {"states", "answers", "corrects", "contradicts", "implies"}:
                fact["key_eligible"] = False
                fact["orphan"] = True
                dropped += 1
                for bucket in self.fact_buckets.pop(fact["fact"], set()):
                    self.supply[bucket] -= 1
        return dropped

    def fill_density(self) -> dict[str, Any]:
        """Where key statements are denser than §4.4 allows, fact-free 10x units of the same kind and account join
        1x until the share holds, so evidence records are not the only records of their kind (GV-1). This grows 1x
        past the §1.3 counts; the growth is reported."""
        draw = random.Random(f"{self.seed}:density")  # noqa: S311  # nosec B311
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for spec in self.units:
            if spec["kind"] in ("payment", "call") or spec.get("mail_type") == "auto" or spec.get("series"):
                continue
            groups[key_of(spec)].append(spec)
        added: dict[str, int] = {}
        for key, units in sorted(groups.items()):
            share = DENSITY["mail:human" if units[0]["kind"] == "mail" else units[0]["kind"]]
            ones = [u for u in units if "1x" in u["sizes"]]
            keyed = sum(1 for u in ones for s in u["slots"] if any(f["role"] != "background" for f in s["facts"]))
            records = sum(len(u["slots"]) for u in ones)
            want = int(keyed / share) + 1
            spare = [
                u
                for u in units
                if "1x" not in u["sizes"] and u["arc"] is None and not any(s["facts"] for s in u["slots"])
            ]
            draw.shuffle(spare)
            got = 0
            for unit in spare:
                if records >= want:
                    break
                unit["sizes"] = ["1x", "10x"]
                unit["density_fill"] = True
                records += len(unit["slots"])
                got += len(unit["slots"])
            if got:
                added[key] = got
            if records < want:
                self.problems.append(f"density {key}: {keyed} key records in {records}, want <= {share:.0%}")
        added |= self.balance_mail_sizes(draw)
        return added

    def balance_mail_sizes(self, draw: random.Random) -> dict[str, int]:
        """Short human-mail threads in 1x were nearly all evidence (a one-mail thread exists in 1x mostly because a
        fact was placed in it), so thread size gave evidence away (GV-1). Fact-free 10x threads of each short size
        join 1x until that size's evidence share is no higher than human mail's overall share."""
        added: dict[str, int] = {}
        for account in ("work", "personal"):
            threads = [
                u
                for u in self.units
                if u["kind"] == "mail" and u.get("mail_type") == "human" and u["account"] == account
            ]
            ones = [u for u in threads if "1x" in u["sizes"]]
            keyed = {
                u["unit"]: sum(1 for s in u["slots"] if any(f["role"] != "background" for f in s["facts"]))
                for u in ones
            }
            rows = sum(len(u["slots"]) for u in ones)
            overall = sum(keyed.values()) / rows if rows else 0.0
            for low, high in ((1, 1), (2, 3)):
                in_size = [u for u in ones if low <= len(u["slots"]) <= high]
                ev = sum(keyed[u["unit"]] for u in in_size)
                n = sum(len(u["slots"]) for u in in_size)
                spare = [
                    u
                    for u in threads
                    if "1x" not in u["sizes"]
                    and low <= len(u["slots"]) <= high
                    and u["arc"] is None
                    and not any(s["facts"] for s in u["slots"])
                ]
                draw.shuffle(spare)
                for unit in spare:
                    if not n or ev / n <= overall:
                        break
                    unit["sizes"] = ["1x", "10x"]
                    unit["density_fill"] = True
                    n += len(unit["slots"])
                    added[f"mail/{account}/human/size{low}-{high}"] = added.get(
                        f"mail/{account}/human/size{low}-{high}", 0
                    ) + len(unit["slots"])
        return added

    def closed_world(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        calls: dict[str, list[tuple[str, bool]]] = defaultdict(list)
        payments: dict[tuple[str, str], list[bool]] = defaultdict(list)
        for spec in self.units:
            in1 = "1x" in spec["sizes"]
            for slot in spec["slots"]:
                if spec["kind"] == "call" and slot["author"] in self.people:
                    calls[slot["author"]].append((slot["time"], in1))
                if spec["kind"] == "payment":
                    payments[(str(slot.get("counterparty")), slot["time"][:7])].append(in1)
        for person, items in sorted(calls.items()):
            last10 = max(t for t, _ in items)
            ones = [t for t, i in items if i]
            last1 = max(ones) if ones else None
            fact = self.new_fact(
                {
                    "arc": None,
                    "subject": person,
                    "attribute": "last_call",
                    "shape": "closed_world",
                    "plan": f"cw-call-{person}",
                    "about": "when the owner last spoke on the phone",
                },
                {"type": "date", "v": last10[:10]},
                "current",
                last1 == last10,
                closed_world=True,
            )
            out[fact["fact"]] = {"answers": {"1x": last1, "10x": last10}, "eligible": last1 == last10}
        for (party, month), flags in sorted(payments.items()):
            if len(flags) < 2:
                continue
            fact = self.new_fact(
                {
                    "arc": None,
                    "subject": party,
                    "attribute": f"payments_in_{month}",
                    "shape": "closed_world",
                    "plan": f"cw-pay-{party}-{month}",
                    "about": "how many payments to this counterparty that month",
                },
                {"type": "count", "v": len(flags), "range": [0, 200]},
                "current",
                sum(flags) == len(flags),
                closed_world=True,
            )
            out[fact["fact"]] = {"answers": {"1x": sum(flags), "10x": len(flags)}, "eligible": sum(flags) == len(flags)}
        for moment in self.busy_probes():
            busy1 = self.busy(moment, "1x")
            busy10 = self.busy(moment, "10x")
            fact = self.new_fact(
                {
                    "arc": None,
                    "subject": "owner",
                    "attribute": f"busy_at_{rhythm.iso(moment)}",
                    "shape": "closed_world",
                    "plan": f"cw-busy-{rhythm.iso(moment)}",
                    "about": "whether the owner's calendars hold an event at that moment",
                },
                {"type": "text", "v": "busy" if busy10 else "free"},
                "current",
                busy1 == busy10,
                closed_world=True,
            )
            out[fact["fact"]] = {"answers": {"1x": busy1, "10x": busy10}, "eligible": busy1 == busy10}
        return out

    def busy_probes(self) -> list[datetime]:
        draw = random.Random(f"{self.seed}:busy")  # noqa: S311  # nosec B311
        out: list[datetime] = []
        while len(out) < 40:
            day = rhythm.pick_day(draw, "work")
            out.append(rhythm.local(day, draw.choice(range(9 * 60, 18 * 60, 30))))
        return out

    def busy(self, moment: datetime, size: str) -> bool:
        for spec in self.units:
            if spec["kind"] != "calendar" or size not in spec["sizes"]:
                continue
            for slot in spec["slots"]:
                minutes = slot.get("duration_min") or 0
                if not minutes:
                    continue
                starts = (
                    expand_rrule(spec["rrule"], datetime.fromisoformat(slot["time"]), moment)
                    if spec.get("series") and slot["slot"] == 0
                    else [datetime.fromisoformat(slot["time"])]
                )
                if any(s <= moment < s + timedelta(minutes=minutes) for s in starts):
                    return True
        return False

    def pilot(self) -> dict[str, Any]:
        """5 % of 1x units per kind and account, every unit of 10 keys (one per shape family), and a few 10x-only
        units in the same containers, so N6 can compare ids across sizes."""
        draw = random.Random(f"{self.seed}:pilot")  # noqa: S311  # nosec B311
        chosen: set[str] = set()
        keys = {}
        for family, shapes in FAMILIES.items():
            options = sorted(
                {
                    f["plan"]
                    for f in self.facts
                    if f["shape"] in shapes and f["key_eligible"] and len({st["unit"] for st in f["statements"]}) >= 1
                }
            )
            if not options:
                continue
            plan = draw.choice(options)
            keys[family] = plan
            for fact in self.facts:
                if fact["plan"] == plan:
                    chosen |= {st["unit"] for st in fact["statements"]}
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for spec in self.units:
            if "1x" in spec["sizes"]:
                groups[(spec["kind"], spec["account"])].append(spec)
        by_id = self.units_by_id()
        key_rooms = {by_id[u]["container"] for u in chosen if by_id[u]["kind"] in ("message", "mail")}
        for (kind, _account), units in sorted(groups.items()):
            take = max(1, round(len(units) * 0.05))
            if kind in ("message", "mail"):
                # Round 10: the keys' topics ("panel", "top rewrites") showed up only in evidence, because the 5 %
                # sample came from other chats. Half the chat and mail sample comes from the keys' own rooms.
                near = [u for u in units if u["container"] in key_rooms and u["unit"] not in chosen]
                picked = draw.sample(near, min(take // 2 + 1, len(near)))
                chosen |= {u["unit"] for u in picked}
                take -= len(picked)
            rest = [u for u in units if u["unit"] not in chosen]
            chosen |= {u["unit"] for u in draw.sample(rest, max(0, min(take, len(rest))))}
        containers = sorted({by_id[u]["container"] for u in chosen if by_id[u]["kind"] in ("message", "mail")})
        extra = 0
        for cid in containers:
            options = [
                u
                for u in self.units
                if u["container"] == cid and "1x" not in u["sizes"] and u.get("mail_type") != "auto"
            ]
            if options and extra < 16:
                chosen.add(draw.choice(options)["unit"])
                extra += 1
        # RISK-7: the 10x slice had only messages and mail, so N6 never saw .ics, documents or the other files grow.
        ten_only: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for spec in self.units:
            if "1x" not in spec["sizes"]:
                ten_only[(spec["kind"], str(spec.get("mail_type") or spec.get("sub") or ""))].append(spec)
        for _key, units in sorted(ten_only.items()):
            if not any(u["unit"] in chosen for u in units):
                chosen.add(draw.choice(sorted(units, key=lambda u: u["unit"]))["unit"])
                extra += 1
        mail = self.pilot_human_mail(chosen)
        chosen |= mail
        chosen |= self.pilot_keyed_share(chosen)
        for spec in self.units:
            spec["pilot"] = spec["unit"] in chosen
        return {"keys": keys, "units": len(chosen), "ten_x_only": extra, "gv_human_mail": len(mail)}

    def pilot_keyed_share(self, chosen: set[str]) -> set[str]:
        """Round 11's pilot had 28 payments and none with a key fact while full 1x has 44 key statements on payments,
        so "card" read as noise in GV-1. Each kind gets at least the share of keyed units it has at full 1x."""
        draw = random.Random(f"{self.seed}:pilot-keyed")  # noqa: S311  # nosec B311
        keyed = {
            st["unit"] for f in self.facts if f["key_eligible"] and f["shape"] != "background" for st in f["statements"]
        }
        added: set[str] = set()
        kinds = sorted({u["kind"] for u in self.units} - {"mail"})
        for kind in kinds:
            full = [u for u in self.units if u["kind"] == kind and "1x" in u["sizes"]]
            have = [u for u in full if u["unit"] in chosen]
            share = sum(u["unit"] in keyed for u in full) / max(1, len(full))
            want = round(share * len(have)) - sum(u["unit"] in keyed for u in have)
            options = sorted(u["unit"] for u in full if u["unit"] in keyed and u["unit"] not in chosen)
            added |= set(draw.sample(options, max(0, min(want, len(options)))))
        return added

    def pilot_human_mail(self, chosen: set[str]) -> set[str]:
        """GV-1 on human mail needs more than the ~10 threads a 5 % sample gives (one big fact-free thread decided
        it): 20 threads with key facts and 20 without, from a separate draw so the rest of the pilot is unchanged."""
        draw = random.Random(f"{self.seed}:pilot-mail")  # noqa: S311  # nosec B311
        keyed = {
            st["unit"] for f in self.facts if f["key_eligible"] and f["shape"] != "background" for st in f["statements"]
        }
        threads = [
            u
            for u in self.units
            if u["kind"] == "mail" and u.get("mail_type") == "human" and "1x" in u["sizes"] and u["unit"] not in chosen
        ]
        with_keys = sorted(u["unit"] for u in threads if u["unit"] in keyed)
        without = sorted(u["unit"] for u in threads if u["unit"] not in keyed)
        return set(draw.sample(with_keys, min(20, len(with_keys)))) | set(draw.sample(without, min(20, len(without))))


def key_of(unit: dict[str, Any]) -> str:
    return f"{unit['kind']}/{unit['sub']}/{unit.get('mail_type', '')}/{bool(unit.get('series'))}"


def s_unit_date(units: dict[str, dict[str, Any]], statement: dict[str, Any]) -> str:
    unit = units[statement["unit"]]
    return str(unit["slots"][statement["slot"]]["time"][:10])


def mid(arc: dict[str, Any]) -> date:
    a, b = date.fromisoformat(arc["start"]), date.fromisoformat(arc["end"])
    return a + (b - a) / 2


PAST_WORDS = ("paid", "receipt", "received", "completed", "happened", "last ", "previous", "was held")


def event_date(plan: dict[str, Any], reqs: list[dict[str, Any]]) -> date | None:
    """The earliest date value among a date plan's facts, unless the plan is about something already done."""
    if plan.get("type") != "date" or any(w in plan_words(plan) for w in PAST_WORDS):
        return None
    days = [
        date.fromisoformat(str(r["fact"]["value"]["v"])[:10]) for r in reqs if r["fact"]["value"].get("type") == "date"
    ]
    return min(days) if days else None


# Words in a background line → the value types it can carry, a money range in GBP and a count range. First match
# wins, so the specific words come before the general ones.
BACKGROUND_KINDS: tuple[tuple[tuple[str, ...], tuple[str, ...], tuple[float, float], tuple[int, int]], ...] = (
    (("coffee", "biscuit", "snack", "cake", "sandwich"), ("money", "time"), (2, 25), (2, 12)),
    (("lunch", "dinner", "meal", "takeaway", "restaurant"), ("money", "time", "count"), (12, 180), (2, 14)),
    (("train", "bus", "taxi", "parking", "petrol", "fuel"), ("money", "time"), (3, 90), (1, 4)),
    (("parcel", "delivery", "order"), ("date", "time", "money"), (5, 150), (1, 6)),
    (("rent", "deposit"), ("money", "date"), (300, 1800), (1, 3)),
    (("bill", "utility", "council tax", "broadband", "energy"), ("money", "date"), (15, 320), (1, 3)),
    (("invoice", "contract", "licence", "renewal", "budget", "fee"), ("money", "date"), (150, 18000), (1, 10)),
    (("purchase", "shop", "bought", "kit", "uniform", "present", "gift"), ("money",), (4, 160), (1, 6)),
    (("club", "class", "lesson", "session", "practice", "run"), ("time", "money", "date"), (4, 90), (2, 20)),
    (("doctor", "dentist", "appointment", "physio", "optician"), ("time", "date"), (20, 90), (1, 3)),
    (("ticket", "queue", "backlog", "case"), ("count",), (10, 400), (5, 400)),
    (("meeting", "call", "slot", "time to meet", "booking", "room"), ("time", "date"), (10, 200), (2, 12)),
    (("deadline", "due"), ("date",), (10, 200), (1, 5)),
    (("report", "survey", "review", "dashboard"), ("count", "date"), (10, 200), (3, 300)),
    (("team", "hires", "people", "guests", "kids", "children"), ("count", "time"), (10, 200), (2, 30)),
)


def background_kind(about: str, domain: str) -> tuple[tuple[str, ...], tuple[float, float], tuple[int, int]]:
    text = about.lower()
    for words, types, money, count in BACKGROUND_KINDS:
        if any(w in text for w in words):
            return types, money, count
    # Money only where the line is about spending: a "£" in other records but not in Slack evidence was a GV-1 cue.
    # Work lines may carry a budget-sized sum: key money had a median of £1,340 and background £39, so "£" with
    # 3+ digits and "2k" lifted evidence in GV-3 (round 14).
    if domain == "work":
        return (("date", "time", "count", "money"), (150, 9000), (2, 40))
    return (("date", "time", "count"), (4, 120), (2, 40))


# Key shapes on the round-15 ledger, closed world left out (1,232 facts): correction 20 %, contradiction 10 %, qa
# 7.5 %, implied 2.5 %, and a "confirms" after a statement in about 15 %. Background facts are planned with the
# same shapes at those rates (lead, after round 15: correction words and "agreed"/"yes" lifted evidence in 23 and 15
# arcs because only keys had a real earlier statement, an ask before an answer or a confirm).
# Percent keys (discount_percent, response_rate_percent...) are 3.3 % of numeric keys; background had none, so a
# "%" marked evidence (round 16: 4.3 % of evidence records, 0 of background).
BACKGROUND_PERCENT = 0.035
BACKGROUND_SHAPES = (
    ("correction", 0.20),
    ("contradiction", 0.10),
    ("qa", 0.075),
    ("implied", 0.025),
    ("confirm", 0.15),
)
# A shape that needs a later slot falls back to one statement in this voice when the unit has none to spare.
LONE_VOICE = {
    "correction": "corrects",
    "contradiction": "contradicts",
    "qa": "answers",
    "implied": "implies",
    "confirm": "confirms",
}
PAIR_VOICES = {"correction": ("states", "corrects"), "qa": ("asks", "answers"), "confirm": ("states", "confirms")}
# Everyday things whose price or count stays small whatever key money looks like (RISK-4: biscuits at £876).
SMALL_THINGS = (
    "coffee", "biscuit", "snack", "cake", "sandwich", "lunch", "dinner", "meal", "takeaway", "restaurant", "train",
    "bus", "taxi", "parking", "petrol", "fuel", "parcel", "delivery", "purchase", "shop", "bought", "kit", "uniform",
    "present", "gift", "ticket", "queue",
)  # fmt: skip


def background_key(spec: dict[str, Any]) -> str:
    return f"mail:{spec.get('mail_type')}" if spec["kind"] == "mail" else str(spec["kind"])


SHAPE_OF_ROLE = {"corrects": "correction", "contradicts": "contradiction", "asks": "qa", "implies": "implied"}


def key_shape_rates(
    facts: list[dict[str, Any]], units: list[dict[str, Any]]
) -> dict[str, tuple[tuple[str, float], ...]]:
    """Per unit kind, the share of key statements in each shape's voice, so a background correction, confirm or ask
    lands in mail threads and documents as often as a key one (lead, after round 16: key corrections sat in formal
    mail and versioned documents, background ones in chat). Kinds with few key statements use the overall mix."""
    kind_of = {u["unit"]: background_key(u) for u in units}
    roles: dict[str, Counter[str]] = defaultdict(Counter)
    for fact in facts:
        if fact["shape"] in ("background", "closed_world"):
            continue
        for st in fact["statements"]:
            if st["unit"] in kind_of:
                roles[kind_of[st["unit"]]][st["role"]] += 1
    rates = {}
    for kind, got in roles.items():
        total = sum(got.values())
        if total < 20:
            continue
        mix = [(SHAPE_OF_ROLE[r], n / total) for r, n in got.items() if r in SHAPE_OF_ROLE]
        mix.append(("confirm", got["confirms"] / total))
        rates[kind] = tuple(mix)
    return rates


def background_shape(seed: str, kind: str, mix: tuple[tuple[str, float], ...] = BACKGROUND_SHAPES) -> str:
    draw = random.Random(f"{seed}:shape").random()  # noqa: S311  # nosec B311
    for shape, share in mix:
        if draw < share:
            # A text background value is the line's own words: there is no other value to correct it from.
            return "direct" if kind == "text" and shape in ("correction", "contradiction") else shape
        draw -= share
    return "direct"


FIRST_ROLES = ("states", "asks")
LATER_ROLES = ("answers", "corrects", "contradicts", "confirms")


def date_problems(facts: list[dict[str, Any]], units: list[dict[str, Any]], plans: list[dict[str, Any]]) -> list[str]:
    """BUG-3 as a check: a date that its plan's weekday words contradict, talk of an event dated on or after it, and
    an answer or correction earlier than the statement it follows."""
    by_unit = {u["unit"]: u for u in units}
    by_plan = {p.get("plan"): p for p in plans}
    out: list[str] = []

    def when(st: dict[str, Any]) -> datetime:
        return datetime.fromisoformat(str(by_unit[st["unit"]]["slots"][st["slot"]]["time"]))

    first_said: dict[Any, datetime] = {}
    for fact in facts:
        plan = by_plan.get(fact.get("plan"))
        if plan is None or fact.get("shape") == "background":
            continue
        for st in fact["statements"]:
            if by_unit[st["unit"]]["kind"] == "calendar":
                continue
            if st["role"] in FIRST_ROLES and (fact["plan"] not in first_said or when(st) < first_said[fact["plan"]]):
                first_said[fact["plan"]] = when(st)
    for fact in facts:
        plan = by_plan.get(fact.get("plan"))
        if plan is None or fact.get("shape") == "background":
            continue
        if fact["value"].get("type") == "date":
            day = date.fromisoformat(str(fact["value"]["v"])[:10])
            want = named_weekday(plan_words(plan))
            if want is not None and day.weekday() != want:
                out.append(f"{fact['fact']} {day} is not a {WEEKDAYS[want]}")
            words = plan_words(plan)
            plain_holiday = ("bank holiday" in words or "bank-holiday" in words) and not re.search(
                r"before|after|weekend", words
            )
            weekday = named_weekday(words.replace("bank holiday", ""))
            if plain_holiday and weekday in (None, 0) and day not in UK_BANK_HOLIDAYS:
                out.append(f"{fact['fact']} {day} is not a bank holiday")
            if event_date(plan, [{"fact": fact}]) is not None:
                for st in fact["statements"]:
                    if by_unit[st["unit"]]["kind"] != "calendar" and when(st).date() >= day:
                        out.append(f"{fact['fact']} said on {when(st).date()} about {day}")
        for st in fact["statements"]:
            start = first_said.get(fact["plan"])
            if by_unit[st["unit"]]["kind"] == "calendar":
                continue
            if st["role"] in LATER_ROLES and start and when(st) < start:
                out.append(f"{fact['fact']} {st['role']} at {when(st):%Y-%m-%d %H:%M} before the first ({start:%H:%M})")
    return out


def plan_words(plan: dict[str, Any]) -> str:
    return " ".join(str(plan.get(k, "")) for k in ("attribute", "about")).replace("_", " ").lower()


def named_weekday(words: str) -> int | None:
    """The weekday a plan's words name, the first one when several appear; a bank holiday or long weekend is a
    Monday and a bare weekend a Saturday (UK)."""
    found = [(words.find(day.lower()), i) for i, day in enumerate(WEEKDAYS) if day.lower() in words]
    if found:
        return min(found)[1]
    if "bank holiday" in words or "bank-holiday" in words:
        return 0
    if "weekend" in words:
        return 5
    return None


def snap_date(day: date, words: str, last: date) -> date:
    """A drawn date moved onto the weekday its plan names (BUG-3: "the Wednesday trip" fell on a Tuesday), forward
    when that stays inside the range, else back. A bank holiday is a real one (BUG-7), and "the Friday before" or
    "the Tuesday after" it is counted from it."""
    if "bank holiday" in words or "bank-holiday" in words:
        return bank_holiday_date(day, words)
    want = named_weekday(words)
    if want is None:
        return day
    ahead = day + timedelta(days=(want - day.weekday()) % 7)
    return ahead if ahead <= last else ahead - timedelta(days=7)


# England and Wales bank holidays over the span, as https://www.gov.uk/bank-holidays.json lists them (fetched
# 2026-12-04 to data/v3-lists/raw/uk-bank-holidays/; a test compares). 2026 Boxing Day is substituted by 28 December.
UK_BANK_HOLIDAYS = tuple(
    date.fromisoformat(d)
    for d in (
        "2024-01-01", "2024-03-29", "2024-04-01", "2024-05-06", "2024-05-27", "2024-08-26", "2024-12-25", "2024-12-26",
        "2025-01-01", "2025-04-18", "2025-04-21", "2025-05-05", "2025-05-26", "2025-08-25", "2025-12-25", "2025-12-26",
        "2026-01-01", "2026-04-03", "2026-04-06", "2026-05-04", "2026-05-25", "2026-08-31", "2026-12-25", "2026-12-28",
        "2027-01-01",
    )
)  # fmt: skip
MONTH_WORDS = {"easter": (3, 4), "may": (5,), "spring": (5,), "august": (8,), "summer": (8,), "christmas": (12,)}


NAMED_HOLIDAYS: dict[str, Callable[[date], bool]] = {
    "good friday": lambda h: h.month in (3, 4) and h.weekday() == 4,
    "easter monday": lambda h: h.month in (3, 4) and h.weekday() == 0,
    "boxing day": lambda h: h.month == 12 and h.day >= 26,
    "christmas day": lambda h: h.month == 12 and h.day == 25,
    "new year": lambda h: h.month == 1,
}


def bank_holiday_date(day: date, words: str) -> date:
    named = next((test for name, test in NAMED_HOLIDAYS.items() if name in words), None)
    if named is not None:
        holiday = min((h for h in UK_BANK_HOLIDAYS if named(h)), key=lambda h: abs((h - day).days))
        return relative_to_holiday(holiday, words, skip=("friday" if "good friday" in words else "monday"))
    months = next((m for w, m in MONTH_WORDS.items() if re.search(rf"\b{w}\b", words)), None)
    options = [h for h in UK_BANK_HOLIDAYS if months is None or h.month in months] or list(UK_BANK_HOLIDAYS)
    if not re.search(r"christmas|boxing|new year|good friday", words):
        # Plain "the bank holiday" is a Monday one in speech, and the rest of G3 reads it as a Monday.
        options = [h for h in options if h.weekday() == 0] or options
    holiday = min(options, key=lambda h: abs((h - day).days))
    return relative_to_holiday(holiday, words)


def relative_to_holiday(holiday: date, words: str, skip: str = "") -> date:
    """The holiday itself, or the weekday the words name before, after or in its weekend; that weekday is kept."""
    rest = words.replace("bank holiday", "").replace("bank-holiday", "")
    if skip:
        rest = rest.replace(f"easter {skip}", "").replace(f"good {skip}", "")
    want = named_weekday(rest)
    if want is None or want == holiday.weekday():
        return holiday
    if "before" in words:
        return holiday - timedelta(days=(holiday.weekday() - want) % 7 or 7)
    if "after" in words:
        return holiday + timedelta(days=(want - holiday.weekday()) % 7 or 7)
    # "the Saturday of the bank holiday weekend": the named day nearest the holiday, before it.
    return holiday - timedelta(days=(holiday.weekday() - want) % 7)


def to_minutes(text: str) -> int:
    try:
        hour, minute = (int(x) for x in str(text)[:5].split(":"))
    except ValueError:
        return 9 * 60
    return hour * 60 + minute


DAYCODE = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
CODES = tuple(DAYCODE)
DAY_WORDS = "|".join(WEEKDAYS)


def series_title(about: str) -> str:
    """A calendar title from a routine's plan text: "Time of the weekly Tuesday evening physio session, moved once"
    → "Physio session"."""
    text = re.sub(r"^(the |a |an )?(start )?time of (the |a |an )?", "", about.strip(), flags=re.IGNORECASE)
    text = re.split(
        r"[,;(]| moved\b| shifted\b| every\b| each\b| at this time\b| at the end\b", text, flags=re.IGNORECASE
    )[0]
    text = re.sub(
        rf"\b({DAY_WORDS})s?\b(\s+(to|and|or)\s+({DAY_WORDS})s?\b)?([- ](morning|afternoon|evening|lunchtime|night))?",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\b(weekly|fortnightly|monthly|regular)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" .-")
    text = re.sub(r"^(the|a|an)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+((start )?time|meets|runs|takes place)$", "", text, flags=re.IGNORECASE)
    text = " ".join(text.split()[:7])
    return text[:1].upper() + text[1:] if text else "Weekly slot"


def by_bank(fact: dict[str, Any], plans: dict[Any, dict[str, Any]]) -> bool:
    """A payment the owner would not put on a card: a big sum, rent or a deposit."""
    value = fact["value"]
    if value.get("type") == "money" and float(value["v"]) > CARD_MAX:
        return True
    return any(w in plan_words(plans.get(fact["plan"], {})) for w in BANK_WORDS)


QA_WORDS = re.compile(r"\b(asks?(?! for)|asked|answers?|answered)\b", re.IGNORECASE)


def qa_core(about: str, attribute: str) -> str:
    """What a Q&A fact is about, without who asks and who answers."""
    kept = []
    for part in about.split(";"):
        part = re.sub(r",?\s*\b(asked|answered)\b.*$", "", part.strip(), flags=re.IGNORECASE)
        if QA_WORDS.search(part):
            part = re.sub(r"^\s*(\S+|a parent|the \w+) asks,?\s*(if |whether )?", "", part, flags=re.IGNORECASE)
            part = re.sub(r"[,;]?\s*(and )?(\S+ )?gets? (the|an) answer.*$", "", part, flags=re.IGNORECASE)
            part = re.sub(r"[,;]?\s*(and )?(\S+|the \w+) answers.*$", "", part, flags=re.IGNORECASE)
        part = part.strip(" .,")
        if part and not QA_WORDS.search(part):
            kept.append(part)
    text = "; ".join(kept) or attribute.replace("_", " ")
    return text[:1].upper() + text[1:]


def qa_abouts(facts: list[dict[str, Any]], units: list[dict[str, Any]], world: dict[str, Any]) -> None:
    """DEBT-7: "Jackie asks, Sarah answers" stayed in `about` while Byron asked and Jackie answered. Every statement
    takes its slot's final author, and a Q&A fact's `about` names those people."""
    by_unit = {u["unit"]: u for u in units}
    names = {p["id"]: str(p["name"]).split()[0] for p in world["people"]}
    names |= {k: str(s.get("name") or "someone") for k, s in senders_mod.all_senders(world).items()}
    for fact in facts:
        for st in fact["statements"]:
            st["speaker"] = by_unit[st["unit"]]["slots"][st["slot"]]["author"]
        if fact["shape"] != "qa":
            continue
        who = {st["role"]: names.get(st["speaker"], "someone") for st in fact["statements"]}
        core = qa_core(str(fact["about"]), str(fact["attribute"]))
        said = f"{who['asks']} asks" if "asks" in who else ""
        if "answers" in who:
            said = f"{said}, {who['answers']} answers" if said else f"{who['answers']} answers"
        fact["about"] = f"{core}; {said}" if said else core


def shared_lists(facts: list[dict[str, Any]], arcs: dict[str, dict[str, Any]]) -> list[str]:
    """RISK-10: two matters' "People on the interview panel" shared most of their people, so a question could not
    say which panel. A key list sharing two or more items with another matter's names its matter in `about`."""
    lists = [f for f in facts if f["shape"] == "list" and f["key_eligible"] and isinstance(f["value"]["v"], list)]
    marked: dict[str, dict[str, Any]] = {}
    for n, a in enumerate(lists):
        for b in lists[n + 1 :]:
            if a["arc"] != b["arc"] and len(set(a["value"]["v"]) & set(b["value"]["v"])) >= 2:
                marked[a["fact"]], marked[b["fact"]] = a, b
    for fact in marked.values():
        fact["about"] = f"{str(fact['about']).rstrip('. ')} ({arcs[fact['arc']]['title']})"
    return sorted(marked)


def implied_gaps(facts: list[dict[str, Any]], units: dict[str, dict[str, Any]]) -> list[str]:
    """RISK-12 as a check: a hint at a date ("I've reserved Thursday") is posted one to six days before it."""
    out = []
    for fact in facts:
        if fact["value"].get("type") != "date" or fact["shape"] == "background":
            continue
        day = date.fromisoformat(str(fact["value"]["v"])[:10])
        for st in fact["statements"]:
            unit = units[st["unit"]]
            if st["role"] != "implies" or unit["kind"] == "calendar":
                continue
            gap = (day - date.fromisoformat(unit["slots"][st["slot"]]["time"][:10])).days
            if not 1 <= gap <= HINT_DAYS:
                out.append(f"{fact['fact']} implied {gap} days before {day}")
    return out


def expand_rrule(rule: str, start: datetime, until: datetime) -> list[datetime]:
    """Instances of the few rule forms G2 writes (DAILY/WEEKLY with BYDAY and INTERVAL, MONTHLY with BYDAY=nXX),
    from `start` up to `until`, at the same local wall time."""
    parts = dict(p.split("=", 1) for p in rule.split(";"))
    interval = int(parts.get("INTERVAL", "1"))
    minute = start.hour * 60 + start.minute
    out: list[datetime] = []
    day = start.date()
    if parts["FREQ"] in ("DAILY", "WEEKLY"):
        days = {DAYCODE[d] for d in parts.get("BYDAY", "").split(",") if d} or {day.weekday()}
        week0 = day - timedelta(days=day.weekday())
        while day <= until.date():
            week = (day - timedelta(days=day.weekday()) - week0).days // 7
            if day.weekday() in days and (parts["FREQ"] == "DAILY" or week % interval == 0):
                out.append(rhythm.local(day, minute))
            day += timedelta(days=1)
    elif parts["FREQ"] == "MONTHLY":
        code = parts.get("BYDAY", "1MO")
        nth, weekday = int(code[:-2]), DAYCODE[code[-2:]]
        month = 0
        cursor = date(day.year, day.month, 1)
        while cursor <= until.date():
            if month % interval == 0:
                first = cursor + timedelta(days=(weekday - cursor.weekday()) % 7)
                hit = first + timedelta(weeks=nth - 1)
                if hit.month == cursor.month and hit >= day:
                    out.append(rhythm.local(hit, minute))
            month += 1
            cursor = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
    if "COUNT" in parts:
        out = out[: int(parts["COUNT"])]
    return [o for o in out if o <= until]


def build(world_dir: Path, data: Path, seed: int = SEED) -> dict[str, Any]:
    world = world_mod.load(world_dir)
    sealed = sealed_dir(data)
    units = [json.loads(line) for line in (sealed / "specs-g2.jsonl").read_text().splitlines()]
    led = Ledger(world, units, seed)
    led.place_all()
    led.problems += implied_gaps(led.facts, led.units_by_id())
    orphans = led.drop_orphans()
    shared = shared_lists(led.facts, led.arcs)
    led.top_up()
    plan_supply = led.planned_supply()
    # Rebalance before background lines: those would make every unit look fact-bearing and block demotion.
    led.rebalance()
    density = led.fill_density()
    led.background()
    led.select_script_days()
    led.forbid()
    closed = led.closed_world()
    pilot = led.pilot()
    for spec in units:
        spec["slots"].sort(key=lambda s: s["slot"])
    wrong = date_problems(led.facts, units, world["fact_plans"])
    if wrong:
        raise SystemExit(f"G3 date order: {len(wrong)} problems, e.g. {wrong[:5]}")
    from wcatbench.datasets.memory_r3.specs import author_ids

    author_ids(units, world, seed)
    qa_abouts(led.facts, units, world)
    write_sealed(sealed / "specs.jsonl", "".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units))
    write_sealed(sealed / "ledger.jsonl", "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in led.facts))
    write_sealed(sealed / "closed-world.json", json.dumps(closed, indent=2))
    q1 = external_q1(sealed)
    supply = {"q1": q1, "planning_supply": plan_supply, "arcs": arc_marginals(led), "problems": led.problems}
    write_sealed(sealed / "supply.json", json.dumps(supply, indent=2))
    from wcatbench.datasets.memory_r3.specs import summary

    return {
        "q1": q1,
        "planning_supply": plan_supply["rows"],
        "problems": len(led.problems),
        "problem_sample": led.problems[:15],
        "pilot": pilot,
        "versions": led.versions,
        "orphans": orphans,
        "shared_lists": shared,
        "own_series": sum(1 for u in units if u.get("own_plan")),
        "density_fill": density,
        "closed_world": {"keys": len(closed), "eligible": sum(1 for v in closed.values() if v["eligible"])},
        "facts": len(led.facts),
        "counts": summary(units),
    }


def arc_marginals(led: Ledger) -> dict[str, Any]:
    """What the question picker needs per arc: key facts, buckets, accounts and the newest evidence date."""
    units = led.units_by_id()
    out: dict[str, Any] = {}
    for fact in led.facts:
        if not fact["key_eligible"] or fact["closed_world"]:
            continue
        arc = out.setdefault(
            fact["arc"],
            {"key_facts": 0, "buckets": Counter(), "accounts": Counter(), "shapes": Counter(), "newest": ""},
        )
        arc["key_facts"] += 1
        arc["shapes"][fact["shape"]] += 1
        for st in fact["statements"]:
            unit = units[st["unit"]]
            for bucket in bucket_of(unit):
                arc["buckets"][bucket] += 1
            arc["accounts"][unit["account"]] += 1
            arc["newest"] = max(arc["newest"], unit["slots"][st["slot"]]["time"])
    return {k: {kk: dict(vv) if isinstance(vv, Counter) else vv for kk, vv in v.items()} for k, v in out.items()}


CHECKS_WORKTREE = Path("/home/leemour/Projects/AI/wcatbench-wt-r3-checks")


def external_q1(sealed: Path) -> dict[str, Any]:
    """Q1 is r3-checks' `questions.supply.supply_table` (lead ruling: one Q1). Imported once the branches are merged;
    until then run in the r3-checks worktree on the sealed files just written."""
    try:
        from wcatbench.datasets.memory_r3.questions import (  # type: ignore[import-not-found,import-untyped,unused-ignore]
            supply as checks_supply,
        )
    except ImportError:
        code = (
            "import json,sys;from pathlib import Path;from wcatbench.datasets.memory_r3.questions.supply import "
            "supply_table as t;s=Path(sys.argv[1]);r=lambda n:[json.loads(x) for x in (s/n).read_text()"
            ".splitlines()];print(json.dumps(t(r('ledger.jsonl'),r('specs.jsonl'))))"
        )
        done = subprocess.run(  # noqa: S603  # nosec B603
            ["uv", "run", "python", "-c", code, str(sealed)],  # noqa: S607
            cwd=CHECKS_WORKTREE,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )  # nosec B603 B607
        if done.returncode != 0:
            return {
                "id": "Q1",
                "pass": False,
                "problems": [f"r3-checks Q1 did not run: {done.stderr[-400:]}"],
                "source": str(CHECKS_WORKTREE),
            }
        return dict(json.loads(done.stdout.strip().splitlines()[-1]), source=str(CHECKS_WORKTREE))
    units = [json.loads(line) for line in (sealed / "specs.jsonl").read_text().splitlines()]
    facts = [json.loads(line) for line in (sealed / "ledger.jsonl").read_text().splitlines()]
    return dict(checks_supply.supply_table(facts, units), source="module")

"""The seeded picker (DESIGN §6.1 step 1, §6.3, §7.2): arcs are split into dev, held-out and spare before any question
is written, stratified by the §6.3 marginals; then facts are drawn per partition (at most 3 held-out questions per
arc), given a type, a form and flags, and the unanswerable items are built from the ledger in four flavours."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import Round

ARC_CAP = 3
MIN_ARCS = {"heldout": 52, "dev": 25}
SPARE_SHARE = 0.10
DOMAIN_TOLERANCE = 0.05
DOMAIN_NAMES = ("work", "private")
FORMS = {"keywords": 0.20, "dictation": 0.20, "vague": 0.10, "sentence": 0.50}
# Minimum shares per set (§6.1); the picker assigns a little above each so the error pass can drop one.
FLAG_SHARES = {
    "no_source": 0.72,
    "typo": 0.27,
    "misremembered": 0.06,
    "two_asks": 0.05,
    "two_meaning": 0.05,
    "relative_date": 0.16,
    "judgement": 0.10,
}
NEAR_NAME_TYPOS = {"heldout": 10, "dev": 5}
MANGLED = {"heldout": 3, "dev": 2}
VARIANTS = 15
DETAIL = {
    "date": "start time",
    "money": "who paid it",
    "time": "finish time",
    "place": "room or table number",
    "count": "names of everyone",
    "person": "the reason given",
    "text": "date it was agreed",
}


@dataclass
class Need:
    """What a set still lacks: exact type counts and §6.3 minimums."""

    types: Counter[str]
    kinds: Counter[str]
    second: int
    both: int
    old: int
    recent: int
    unanswerable: int
    arcs: int
    total: int = 0
    domains: Counter[str] = field(default_factory=Counter)
    taken: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def of(cls, part: str, answerable: int | None = None) -> Need:
        """The §6.2/§6.3 needs of a set, scaled to `answerable` questions (default: the design's 132 held-out,
        60 dev); the held-out count is still open with the owner."""
        half = part == "dev"
        design = Counter({t: (dev if half else held) for t, (held, dev, _) in qkeys.TYPES.items()})
        base = sum(design.values())
        total = answerable or base
        factor = total / base
        types = scaled(design, total)
        kinds = Counter({k: math.ceil((v / 2 if half else v) * factor) for k, v in qkeys.KIND_MIN.items()})
        scale = (0.5 if half else 1.0) * factor
        return cls(
            types=types,
            kinds=kinds,
            second=math.ceil(qkeys.ACCOUNT_MIN["second"] * scale),
            both=math.ceil(qkeys.ACCOUNT_MIN["both"] * scale),
            old=math.ceil(qkeys.AGE_MIN["older_than_12_months"] * total),
            recent=math.ceil(qkeys.AGE_MIN["within_30_days"] * total),
            unanswerable=round(qkeys.UNANSWERABLE[part] * factor),
            arcs=math.ceil(MIN_ARCS[part] * factor),
            total=total,
        )

    def copy(self) -> Need:
        return Need(
            Counter(self.types), Counter(self.kinds), self.second, self.both, self.old, self.recent,
            self.unanswerable, self.arcs, self.total, Counter(self.domains),
        )  # fmt: skip

    def domain_cap(self) -> int:
        return math.floor(self.total * (0.5 + DOMAIN_TOLERANCE))

    def gain(self, cand: dict[str, Any]) -> tuple[float, str | None]:
        """How much one candidate fact helps, and the type it would take (the eligible type with the most left).
        A domain already at 55 % of the set takes no more (owner ruling 2026-12-04: work and private 50/50)."""
        options = [t for t in cand["types"] if self.types[t] > 0]
        domain = cand.get("domain")
        if not options or (domain and self.domains[domain] >= self.domain_cap()):
            return 0.0, None
        kind = max(options, key=lambda t: self.types[t])
        score = 3.0 + sum(1.0 for k in cand["kinds"] if self.kinds[k] > 0)
        score += 1.0 if domain and self.domains[domain] < self.total / 2 else 0.0
        score += 1.0 if cand["second"] and self.second > 0 else 0.0
        score += 1.0 if cand["both"] and self.both > 0 else 0.0
        age = cand["age_days"]
        score += 1.0 if age is not None and age > 365 and self.old > 0 else 0.0
        score += 1.0 if age is not None and age <= 30 and self.recent > 0 else 0.0
        return score, kind

    def take(self, cand: dict[str, Any], kind: str) -> None:
        self.types[kind] -= 1
        for k in cand["kinds"]:
            self.kinds[k] -= 1
        self.second -= bool(cand["second"])
        self.both -= bool(cand["both"])
        age = cand["age_days"]
        self.old -= age is not None and age > 365
        self.recent -= age is not None and age <= 30
        if cand.get("domain"):
            self.domains[cand["domain"]] += 1
        self.taken.append(cand | {"v3_type": kind})

    def open(self) -> bool:
        return any(v > 0 for v in self.types.values())


def candidates(data: Round) -> list[dict[str, Any]]:
    """Key-eligible facts whose evidence is in the 1x records: one per fact, with its §6.3 profile."""
    out = []
    for fact in data.ledger:
        if not fact.get("key_eligible") or fact.get("partition") == "background" or fact.get("arc") is None:
            continue
        profile = qkeys.profile(data, fact)
        if not profile["evidence"]:
            continue
        out.append({"fact": fact["fact"], "arc": str(fact["arc"]), "domain": data.arc_domain(fact["arc"])} | profile)
    return out


def scaled(design: Counter[str], total: int) -> Counter[str]:
    """The design's per-type counts scaled to `total`, by largest remainder so they sum to it exactly."""
    base = sum(design.values())
    raw = {t: v * total / base for t, v in design.items()}
    out = Counter({t: math.floor(v) for t, v in raw.items()})
    for t in sorted(raw, key=lambda t: raw[t] - out[t], reverse=True)[: total - sum(out.values())]:
        out[t] += 1
    return out


def _best(
    need: Need, pool: list[dict[str, Any]], used: set[str], per_arc: Counter[str]
) -> tuple[float, dict[str, Any] | None, str | None]:
    best: tuple[float, dict[str, Any] | None, str | None] = (0.0, None, None)
    for cand in pool:
        if cand["fact"] in used or per_arc[cand["arc"]] >= ARC_CAP:
            continue
        score, kind = need.gain(cand)
        if score > best[0]:
            best = (score, cand, kind)
    return best


def arc_gain(need: Need, facts: list[dict[str, Any]]) -> float:
    """Gain of an arc: its best ARC_CAP facts for what the set still lacks."""
    trial = need.copy()
    total = 0.0
    used: set[str] = set()
    for _ in range(ARC_CAP):
        score, cand, kind = _best(trial, facts, used, Counter())
        if cand is None or kind is None:
            break
        total += score
        used.add(cand["fact"])
        trial.take(cand, kind)
    return total


def arc_caps(total: int) -> dict[str, int]:
    """Held-out is filled first and greedily, so it is capped: dev keeps its 25 arcs (or its share of a small world)
    and at least SPARE_SHARE of the arcs stay spare for replacements after the audit."""
    spare = math.ceil(total * SPARE_SHARE)
    dev_share = MIN_ARCS["dev"] / (MIN_ARCS["dev"] + MIN_ARCS["heldout"])
    dev = min(MIN_ARCS["dev"], math.ceil((total - spare) * dev_share))
    return {"heldout": max(0, total - spare - dev), "dev": dev, "spare": spare}


def partition(
    data: Round, seed: int, answerable: dict[str, int] | None = None
) -> tuple[dict[str, str], dict[str, Need]]:
    """Arcs to dev, held-out and spare, held-out first, each set greedy on what it still lacks; ties in seeded order.
    `answerable` sets each set's answerable count (default: the design's)."""
    pool = candidates(data)
    by_arc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for option in pool:
        by_arc[option["arc"]].append(option)
    order = sorted(by_arc)
    random.Random(seed).shuffle(order)  # noqa: S311  # nosec B311  # a seeded draw, not a secret
    parts: dict[str, str] = {}
    needs = {}
    caps = arc_caps(len(order))
    for part in ("heldout", "dev"):
        need = Need.of(part, (answerable or {}).get(part))
        chosen: list[str] = []
        cap = caps[part] if part == "heldout" else len(order) - caps["spare"] - len(parts)
        need.arcs = min(need.arcs, cap)
        while len(chosen) < cap:
            free = [a for a in order if a not in parts]
            if not free:
                break
            gains = {a: arc_gain(need, by_arc[a]) for a in free}
            arc = max(free, key=lambda a: gains[a])
            if gains[arc] <= 0 and len(chosen) >= need.arcs:
                break
            parts[arc] = part
            chosen.append(arc)
            per_arc: Counter[str] = Counter()
            used = {c["fact"] for c in need.taken}
            for _ in range(ARC_CAP):
                score, cand, kind = _best(need, by_arc[arc], used, per_arc)
                if cand is None or kind is None or score <= 0:
                    break
                need.take(cand, kind)
                used.add(cand["fact"])
                per_arc[arc] += 1
            if not need.open() and len(chosen) >= need.arcs:
                break
        needs[part] = need
    for arc in order:
        parts.setdefault(arc, "spare")
    return parts, needs


def unanswerable(
    data: Round,
    arcs: list[str],
    count: int,
    taken: Counter[str],
    seed: int,
    closed: frozenset[str] = frozenset(),
    domains: Counter[str] | None = None,
) -> list[dict[str, Any]]:
    """Unanswerable items in the four flavours, round-robin, from the set's own arcs (arc cap counts them too).
    `closed` are the other set's arcs: a look-alike lure never comes from them, so a key never lists their records."""
    attributes: dict[str, set[str]] = defaultdict(set)
    for fact in data.ledger:
        attributes[str(fact.get("subject"))].add(str(fact.get("attribute")))
    common = [a for a, _ in Counter(str(f.get("attribute")) for f in data.ledger).most_common(30)]
    options: dict[str, list[dict[str, Any]]] = {f: [] for f in qkeys.FLAVOURS}
    for arc in arcs:
        facts = [f for f in data.ledger if str(f.get("arc")) == arc and f.get("partition") != "background"]
        for subject in sorted({str(f.get("subject")) for f in facts}):
            have = attributes[subject]
            looks = set(data.lookalike(subject))
            for other in data.ledger:
                look = str(other.get("subject"))
                if look in looks and str(other.get("arc")) not in closed and str(other.get("attribute")) not in have:
                    forms = [g[0] for g in text.forms_of(other.get("value") or {}, data.names)]
                    options["lookalike"].append(
                        {
                            "arc": arc,
                            "flavour": "lookalike",
                            "subject": subject,
                            "attribute": other.get("attribute"),
                            "lure_facts": [other["fact"]],
                            "absent_forms": forms,
                            "avoid": data.subject_names(look),
                        }
                    )
            for fact in facts:
                if fact.get("subject") != subject:
                    continue
                detail = DETAIL.get(str((fact.get("value") or {}).get("type")), "")
                if not detail or detail in have:
                    continue
                flavour = "cancelled before the detail" if fact.get("status") == "cancelled" else "without that detail"
                options[flavour].append(
                    {
                        "arc": arc,
                        "flavour": flavour,
                        "subject": subject,
                        "attribute": detail,
                        "lure_facts": [fact["fact"]],
                        "absent_forms": [],
                        "about": fact.get("attribute"),
                    }
                )
            missing = [a for a in common if a not in have]
            if missing:
                lure = [r for f in facts if f.get("subject") == subject for r in data.value_records(f["fact"])][:3]
                options["never discussed"].append(
                    {
                        "arc": arc,
                        "flavour": "never discussed",
                        "subject": subject,
                        "attribute": missing[0],
                        "lure_facts": [],
                        "lure_records": lure,
                        "absent_forms": [],
                    }
                )
    rng = random.Random(seed + 1)  # noqa: S311  # nosec B311
    for items in options.values():
        rng.shuffle(items)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    balance = Counter(domains or {})

    def pop(pool: list[dict[str, Any]]) -> dict[str, Any]:
        """The next spec, from the domain the set has fewer of so far (work and private 50/50)."""
        want = min(DOMAIN_NAMES, key=lambda d: balance[d])
        at = next((i for i in range(len(pool) - 1, -1, -1) if data.arc_domain(pool[i]["arc"]) == want), len(pool) - 1)
        return pool.pop(at)

    while len(out) < count and any(options.values()):
        for flavour in qkeys.FLAVOURS:
            while options[flavour]:
                spec = pop(options[flavour])
                pair = (spec["subject"], str(spec["attribute"]))
                if pair in seen or taken[spec["arc"]] >= ARC_CAP:
                    continue
                seen.add(pair)
                taken[spec["arc"]] += 1
                balance[data.arc_domain(spec["arc"]) or ""] += 1
                out.append(spec)
                break
            if len(out) >= count:
                break
    return out


def near_name_people(data: Round) -> set[str]:
    """People whose first name is one or two edits from another person's (two Sams, Jon and John)."""
    people = [
        (k, str(e.get("name") or "").split()[0])
        for k, e in data.entities.items()
        if e.get("group") == "people" and e.get("name")
    ]
    out: set[str] = set()
    for i, (a, na) in enumerate(people):
        for b, nb in people[i + 1 :]:
            if _distance(na.lower(), nb.lower()) <= 2:
                out.update((a, b))
    return out


def _distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def assign_style(items: list[dict[str, Any]], part: str, data: Round, seed: int) -> None:
    """Forms and flags drawn before any question is written (§6.1 step 2)."""
    rng = random.Random(seed + 2)  # noqa: S311  # nosec B311
    n = len(items)
    forms = [f for f, share in FORMS.items() for _ in range(round(share * n))]
    forms += ["sentence"] * (n - len(forms))
    rng.shuffle(forms)
    for item, form in zip(items, forms[:n], strict=False):
        item["form"] = form
        item["flags"] = {}
    near = near_name_people(data)
    meanings = {word: {"arcs": arcs} for word, arcs in data.two_meaning_arcs.items()}

    def people_of(item: dict[str, Any]) -> set[str]:
        fact = data.facts.get(item.get("fact") or "", {})
        subject = item.get("subject") or fact.get("subject")
        found = {str(subject)} | {str(s.get("speaker")) for s in fact.get("statements") or []}
        return found & near

    for flag, share in FLAG_SHARES.items():
        want = math.ceil(share * n)
        pool = list(items)
        if flag == "judgement":
            want -= sum(1 for i in items if i.get("v3_type") == "judgement on top of facts")
            pool = [i for i in items if i.get("v3_type") != "judgement on top of facts"]
        if flag == "relative_date":
            pool = [
                i
                for i in items
                if (i.get("profile") or {}).get("age_days") is not None and i["profile"]["age_days"] <= 365
            ]
        if flag == "two_meaning":
            pool = [
                i
                for i in items
                if any(str(i.get("arc")) in [str(a) for a in m.get("arcs", [])] for m in meanings.values())
            ]
        if flag == "typo":
            first = [i for i in items if people_of(i)]
            rng.shuffle(first)
            for item in first[: NEAR_NAME_TYPOS[part]]:
                item["flags"]["typo"] = "near-name"
            want -= min(len(first), NEAR_NAME_TYPOS[part])
            pool = [i for i in items if "typo" not in i["flags"]]
            rng.shuffle(pool)
            for item in pool[: MANGLED[part]]:
                item["flags"]["typo"] = "mangled-name"
            want -= MANGLED[part]
            pool = pool[MANGLED[part] :]
        rng.shuffle(pool)
        for item in pool[: max(0, want)]:
            item["flags"][flag] = item["flags"].get(flag) or True
        if flag == "two_meaning":
            for item in items:
                if item["flags"].get("two_meaning"):
                    item["flags"]["two_meaning"] = next(
                        w for w, m in meanings.items() if str(item.get("arc")) in [str(a) for a in m.get("arcs", [])]
                    )


def domain_report(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Work share of a set's questions, all and answerable, against 50 % ± 5 points."""
    out: dict[str, Any] = {}
    for name, group in (("all", items), ("answerable", [i for i in items if i["v3_type"] != "unanswerable"])):
        counts = Counter(str(i.get("domain")) for i in group)
        known = counts["work"] + counts["private"]
        work = round(counts["work"] / known, 3) if known else None
        out[name] = {"counts": dict(counts), "work_share": work}
    work = out["all"]["work_share"]
    out["pass"] = work is not None and abs(work - 0.5) <= DOMAIN_TOLERANCE
    return out


def build(data: Round, seed: int, answerable: dict[str, int] | None = None) -> dict[str, Any]:
    """The whole plan: partition, then each set's items with keys' structured inputs. Writes nothing."""
    parts, needs = partition(data, seed, answerable)
    rng = random.Random(seed + 3)  # noqa: S311  # nosec B311
    sets: dict[str, list[dict[str, Any]]] = {}
    shortfall: dict[str, Any] = {}
    for part in ("heldout", "dev"):
        need = needs[part]
        per_arc = Counter(c["arc"] for c in need.taken)
        arcs = sorted(a for a, p in parts.items() if p == part)
        items = [
            {
                "id": "",
                "fact": c["fact"],
                "arc": c["arc"],
                "v3_type": c["v3_type"],
                "profile": {k: c[k] for k in ("evidence", "kinds", "accounts", "second", "both", "age_days")},
            }
            for c in need.taken
        ]
        other_set = frozenset(a for a, p in parts.items() if p not in (part, "spare"))
        for spec in unanswerable(data, arcs, need.unanswerable, per_arc, seed, other_set, need.domains):
            items.append(
                {
                    "id": "",
                    "fact": None,
                    "arc": spec["arc"],
                    "v3_type": "unanswerable",
                    "subject": spec["subject"],
                    "unanswerable": spec,
                }
            )
        rng.shuffle(items)
        for item in items:
            item["id"] = f"q{rng.getrandbits(32):08x}"
        assign_style(items, part, data, seed + (0 if part == "heldout" else 100))
        for item in items:
            item["domain"] = data.arc_domain(item["arc"])
        sets[part] = items
        shortfall[part] = {
            "domain": domain_report(items),
            "types": {t: v for t, v in need.types.items() if v > 0},
            "kinds": {k: v for k, v in need.kinds.items() if v > 0},
            "second": max(0, need.second),
            "both": max(0, need.both),
            "old": max(0, need.old),
            "recent": max(0, need.recent),
            "unanswerable": need.unanswerable - sum(1 for i in items if i["v3_type"] == "unanswerable"),
            "arcs": sum(1 for p in parts.values() if p == part),
        }
    dev_answerable = [i for i in sets["dev"] if i["v3_type"] != "unanswerable"]
    variants = []
    for item in rng.sample(dev_answerable, min(VARIANTS, len(dev_answerable))):
        for form, suffix in (("keywords", "kw"), ("sentence", "sent"), ("dictation", "dict")):
            variants.append(
                {
                    **item,
                    "id": f"{item['id']}-{suffix}",
                    "variant_of": item["id"],
                    "form": form,
                    "flags": {"no_source": True},
                }
            )
    return {"seed": seed, "partition": parts, "sets": sets, "variants": variants, "shortfall": shortfall}

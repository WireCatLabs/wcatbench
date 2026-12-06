"""GV-3 grep lift (review 3), in the form of the lead's amendment of 2026-12-04, frozen before round 16 was scored:

- Evidence against background only. Noise (untagged records) carries few values by design, so against the whole pool
  a value pattern shows the same-path bound (about 1.3 at full size) with no tell of its own. Noise value density is
  reported, not gated.
- Stratified by the value type of the record's fact and the kind, so a date pattern compares date evidence with date
  background in the same kind of record. Cells under `min_cell` records are pooled into one stratum.
- Counted once per unit: a version chain or a quote copy is one hit, not several.
- A pattern fails in a stratum at lift > `max_lift` with >= `min_hits` unit-hits whose evidence spans >= `min_arcs`
  arcs. Word n-grams fail only when also significant (one-sided binomial, Bonferroni over the top `ngram_top`)."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from scipy.stats import binomtest

from wcatbench.datasets.memory_r3.questions.data import Round, group_of, visible_text

from .common import config, heldout_ids, load, result, write
from .giveaway import (
    GREP_FIXED,
    GREP_VALUE_FORMS,
    NGRAM,
    VALUE_FIXED,
    arc_of,
    copy_only_ids,
    evidence_ids,
    is_llm_written,
)

POOLED = "pooled small cells"
# Owner amendment 2026-12-04 (after G8): the shapes a value takes. Other records may carry them too, so a cell of these
# fails on lift only when the background of its kind lacks the form, repeats one value, or repeats the evidence's value
# only beside it. Wording patterns ("the figure", "make that", correction words) still fail on lift.
WHOLE_VALUE = {"£ amount": r"£\d[\d,]*(?:\.\d\d)?(?:k|m)?"}


class ValueForms:
    """Per kind: background units carrying a value form, the most common background value's share, and evidence
    units whose value appears in background only inside their own arc."""

    def __init__(self, data: Round, strata: Strata, texts: list[str], rules: dict[str, Any]) -> None:
        self.tags = data.tags_by_record
        self.strata = strata
        self.texts = texts
        self.rules = rules
        self.kind = [group_of(r) for r in strata.rows]
        self.sides: dict[str, dict[tuple[str, str], list[int]]] = {"evidence": {}, "background": {}}
        for groups in strata.units.values():
            for side, units in groups.items():
                for unit, idx in units.items():
                    for i in idx:
                        self.sides[side].setdefault((self.kind[i], unit), []).append(i)

    def measure(self, name: str, pattern: str) -> dict[str, dict[str, Any]]:
        rx = re.compile(WHOLE_VALUE.get(name, pattern), re.I)
        found = [[m.group(0).lower() for m in rx.finditer(t)] for t in self.texts]
        # value -> (arc, unit, facts the record copies) of each background record carrying it
        seen_in: dict[str, list[tuple[str, str, set[str]]]] = {}
        for (_kind, unit), idx in self.sides["background"].items():
            for i in idx:
                copied = {f for f, role in self.tags.get(self.strata.rows[i]["id"], []) if role == "copy_of"}
                for v in found[i]:
                    seen_in.setdefault(v, []).append((self.strata.arc[unit], unit, copied))

        def near_only(value: str, unit: str, facts: set[str]) -> bool:
            # Lead ruling 2026-12-04: a quoted copy of the key in the same unit is not a lookalike.
            arcs = {a for a, u, copied in seen_in.get(value, []) if not (u == unit and copied & facts)}
            return arcs == {self.strata.arc[unit]}

        out: dict[str, dict[str, Any]] = {}
        for kind in sorted(set(self.kind)):
            bg = [idx for (k, _u), idx in self.sides["background"].items() if k == kind]
            occurrences = Counter(v for idx in bg for i in idx for v in found[i])
            hits = sum(1 for idx in bg if any(found[i] for i in idx))
            near = ev_hits = 0
            for (k, unit), idx in self.sides["evidence"].items():
                values = {v for i in idx for v in found[i]}
                if k != kind or not values:
                    continue
                ev_hits += 1
                facts = {
                    f for i in idx for f, role in self.tags.get(self.strata.rows[i]["id"], []) if role != "copy_of"
                }
                near += any(near_only(v, unit, facts) for v in values)
            out[kind] = {
                "background share": round(hits / len(bg), 3) if bg else 0.0,
                "top value share": round(max(occurrences.values()) / sum(occurrences.values()), 2)
                if occurrences
                else None,
                "near-only repeats": [near, ev_hits],
            }
        return out

    def excuse(self, name: str, kinds: list[str], measured: dict[str, dict[str, Any]]) -> str | None:
        """None when every kind passes its floor; else why the cell still fails."""
        floors = self.rules["value_floors"].get(name) or {}
        for kind in kinds:
            m = measured.get(kind) or {}
            floor = floors.get(kind)
            near, ev_hits = m.get("near-only repeats", [0, 0])
            if floor is None:
                return f"{kind} has no floor for this form"
            if m.get("background share", 0.0) < floor:
                return f"{kind} background share {m.get('background share')} under floor {floor}"
            if m.get("top value share") is None or m["top value share"] >= self.rules["max_top_value_share"]:
                return f"{kind} background repeats one value ({m.get('top value share')})"
            if near >= self.rules["min_near"] and near / ev_hits > self.rules["max_near_share"]:
                return f"{kind} {near}/{ev_hits} evidence values appear in background only in their own arc"
        return None


def structural(data: Round, evidence: set[str], copies: set[str], rules: dict[str, Any]) -> tuple[Any, list[str], int]:
    """Owner amendment 2026-12-05: the shortcuts a search can use cheaply. A kind, sender, chat, payee type, calendar
    title form, mail template or word n-gram of a script-written record is a tell when (nearly) only evidence carries
    it, measured per record against every other record of its kind, untagged noise included."""
    rows = [r for r in data.corpus if r["id"] not in copies]
    people = {str(p.get("name")) for p in data.world.get("people") or []}
    name_words = {w.lower() for n in people for w in n.split()}
    carriers: dict[tuple[str, str, str], list[str]] = {}
    for r in rows:
        group = group_of(r)
        carriers.setdefault(("all kinds", "kind", group), []).append(r["id"])
        for feature, value in features(r, people, name_words):
            carriers.setdefault((group, feature, value), []).append(r["id"])
        if not is_llm_written(r):
            words = NGRAM.findall(visible_text(r).lower())
            grams = {" ".join(words[i : i + k]) for k in (1, 2, 3) for i in range(len(words) - k + 1)}
            for gram in grams:
                carriers.setdefault((group, "script template words", gram), []).append(r["id"])
    sizes = Counter(group_of(r) for r in rows)
    ev_sizes = Counter(group_of(r) for r in rows if r["id"] in evidence)
    sizes["all kinds"], ev_sizes["all kinds"] = len(rows), sum(ev_sizes.values())
    sealed = heldout_ids(data)
    tested, failures, open_rows, problems = 0, 0, [], []
    for (group, feature, value), ids in carriers.items():
        if len(ids) < rules["min_hits"]:
            continue
        tested += 1
        ev = [i for i in ids if i in evidence]
        if not ev:
            continue
        share = len(ev) / len(ids)
        base = ev_sizes[group] / sizes[group]
        arcs = {arc_of(data, data.records[i]) for i in ev}
        row = {
            "group": group,
            "feature": feature,
            "value": value,
            "records": len(ids),
            "evidence": len(ev),
            "share": round(share, 3),
            "lift": round(share / base, 2) if base else 0.0,
            "arcs": len(arcs),
        }
        hidden = sorted(set(ev) & sealed)
        if not hidden:
            open_rows.append(row)
        if share >= rules["structural_share"] and row["lift"] > rules["max_lift"] and len(arcs) >= rules["min_arcs"]:
            failures += 1
            counts = f"{len(ev)}/{len(ids)} records are evidence, lift {row['lift']}, {len(arcs)} arcs"
            if hidden:
                # The open line keeps kind, feature and counts; the value may quote held-out text, so it goes to
                # sealed/checks with the record ids (write() moves any line naming a held-out id).
                problems.append(f"{feature} (value sealed) in {group}: {counts}")
                problems.append(f"{feature} {value!r} in {group}: {counts} [sealed: {' '.join(hidden)}]")
            else:
                problems.append(f"{feature} {value!r} in {group}: {counts}")
    open_rows.sort(key=lambda r: (-r["share"], -r["records"]))
    value = {
        "compare": "evidence records against every other record of the kind, untagged noise included",
        "features tested": tested,
        "top 20 by evidence share, rows without held-out evidence (reported)": open_rows[:20],
    }
    return value, problems, failures


def features(record: dict[str, Any], people: set[str], name_words: set[str]) -> list[tuple[str, str]]:
    meta = record.get("metadata") or {}
    native = meta.get("native") or {}
    out = [("sender", str(meta.get("sender") or record.get("author")))]
    if meta.get("template"):
        out.append(("mail template", str(meta["template"])))
    if record["kind"] == "message":
        chat = native.get("channel_id") or native.get("chat_id") or native.get("chat_name") or record.get("unit")
        out.append(("chat", str(chat)))
    if record["kind"] == "payment":
        payee = "person" if str(meta.get("counterparty")) in people else "organisation"
        out.append(("payee type", f"{meta.get('payment_type')} {meta.get('direction')} to {payee}"))
    if record["kind"] == "calendar":
        words = NGRAM.findall(str(meta.get("title") or "").lower())
        form = ["#" if any(c.isdigit() for c in w) else "<name>" if w in name_words else w for w in words]
        out.append(("calendar title form", " ".join(form)))
    return out


def unit_key(data: Round, record: dict[str, Any]) -> str:
    """A document copy counts with the unit of the record it copies."""
    original = data.records.get(str((record.get("metadata") or {}).get("copy_of")))
    return str((original or record).get("unit"))


def value_type(data: Round, rid: str, keys: set[str]) -> str:
    facts = [f for f, role in data.tags_by_record.get(rid, []) if role != "copy_of"]
    chosen = [f for f in facts if f in keys] or facts
    return str(((data.facts.get(chosen[0]) or {}).get("value") or {}).get("type")) if chosen else "none"


class Strata:
    """Evidence and background records of the pool, by stratum, then by unit."""

    def __init__(self, data: Round, pool: list[dict[str, Any]], evidence: set[str], min_cell: int) -> None:
        keys = {f["fact"] for f in data.key_facts()}
        tagged = set(data.tags_by_record)
        self.rows = [r for r in pool if r["id"] in tagged]
        self.is_evidence = [r["id"] in evidence for r in self.rows]
        cell = [(value_type(data, r["id"], keys), group_of(r)) for r in self.rows]
        sizes = Counter(cell)
        self.stratum = [f"{c[0]} x {c[1]}" if sizes[c] >= min_cell else POOLED for c in cell]
        self.units: dict[str, dict[str, dict[str, list[int]]]] = {}
        for i, r in enumerate(self.rows):
            side = "evidence" if self.is_evidence[i] else "background"
            groups = self.units.setdefault(self.stratum[i], {"evidence": {}, "background": {}})
            groups[side].setdefault(unit_key(data, r), []).append(i)
        self.arc = {u: str((data.units.get(u) or {}).get("arc") or u) for r in self.rows for u in [unit_key(data, r)]}

    def cells(self, matched: list[bool]) -> list[dict[str, Any]]:
        return [
            self._cell(name, groups["evidence"], groups["background"], matched)
            for name, groups in sorted(self.units.items())
            if groups["evidence"] and groups["background"]
        ]

    def pooled(self, matched: list[bool]) -> dict[str, Any]:
        """Evidence against background units across all strata (a unit in both classes counts in both)."""
        ev: dict[str, list[int]] = {}
        bg: dict[str, list[int]] = {}
        for groups in self.units.values():
            for unit, idx in groups["evidence"].items():
                ev.setdefault(unit, []).extend(idx)
            for unit, idx in groups["background"].items():
                bg.setdefault(unit, []).extend(idx)
        return self._cell("all strata pooled", ev, bg, matched)

    def _cell(
        self, name: str, ev_units: dict[str, list[int]], bg_units: dict[str, list[int]], matched: list[bool]
    ) -> dict[str, Any]:
        ev_hit = [u for u, idx in ev_units.items() if any(matched[i] for i in idx)]
        bg_hit = [u for u, idx in bg_units.items() if any(matched[i] for i in idx)]
        n = len(ev_hit) + len(bg_hit)
        base = len(ev_units) / (len(ev_units) + len(bg_units)) if ev_units or bg_units else 0.0
        return {
            "stratum": name,
            "unit_hits": n,
            "evidence": len(ev_hit),
            "base": round(base, 3),
            "lift": round(len(ev_hit) / n / base, 2) if n and base else 0.0,
            "arcs": len({self.arc[u] for u in ev_hit}),
        }


def describe(strata: Strata, matched: list[bool], stratum: str | None = None) -> dict[str, Any]:
    """Kinds and authors of the matching records in a failing stratum (all strata when none is named)."""
    hit = [r for i, r in enumerate(strata.rows) if matched[i] and stratum in (None, strata.stratum[i])]
    return {
        "kinds": dict(Counter(group_of(r) for r in hit).most_common()),
        "authors": dict(Counter(str(r.get("author")) for r in hit).most_common(6)),
    }


def gv3(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["GV3"]
    if not data.tags or not data.corpus:
        return write(data, result("GV-3", False, rules["max_lift"], None, 0, [], skipped="no tags or corpus yet"))
    evidence = evidence_ids(data)
    copies = copy_only_ids(data) - evidence
    pool = [
        r
        for r in data.corpus
        if is_llm_written(r)
        and r["kind"] not in rules["exclude_kinds"]
        and r["id"] not in copies
        and str(r.get("text") or "").strip()
    ]
    strata = Strata(data, pool, evidence, rules["min_cell"])
    texts = [visible_text(r) for r in strata.rows]
    tagged = {r["id"] for r in strata.rows}
    noise = [visible_text(r) for r in pool if r["id"] not in tagged]

    def failing(cell: dict[str, Any]) -> bool:
        return (
            cell["unit_hits"] >= rules["min_hits"]
            and cell["lift"] > rules["max_lift"]
            and cell["arcs"] >= rules["min_arcs"]
        )

    patterns: list[dict[str, Any]] = []
    pooled: list[tuple[str, str, dict[str, Any], list[bool]]] = []
    problems: list[str] = []
    failed: list[dict[str, Any]] = []
    forms = ValueForms(data, strata, texts, rules)
    measured: dict[str, dict[str, dict[str, Any]]] = {}
    excused: list[dict[str, Any]] = []
    sources = GREP_FIXED | GREP_VALUE_FORMS
    for family, table in (("fixed", GREP_FIXED), ("value form", GREP_VALUE_FORMS)):
        for name, pattern in table.items():
            rx = re.compile(pattern, re.I)
            matched = [bool(rx.search(t)) for t in texts]
            cells = strata.cells(matched)
            pooled.append((family, name, strata.pooled(matched), matched))
            tested = [c for c in cells if c["unit_hits"] >= rules["min_hits"]]
            worst = max(tested, key=lambda c: c["lift"], default=None)
            ev_share = _share(matched, strata.is_evidence, True)
            bg_share = _share(matched, strata.is_evidence, False)
            density = round(sum(bool(rx.search(t)) for t in noise) / len(noise), 3) if noise else None
            patterns.append(
                {
                    "family": family,
                    "pattern": name,
                    "worst tested stratum": worst,
                    "record share: evidence, background, noise": [ev_share, bg_share, density],
                }
            )
            for cell in cells:
                if failing(cell):
                    row = {"family": family, "pattern": name, **cell, **describe(strata, matched, cell["stratum"])}
                    if is_value_form(family, name):
                        measured[name] = measured.get(name) or forms.measure(name, pattern)
                        why = forms.excuse(name, cell_kinds(strata, matched, cell["stratum"]), measured[name])
                        if why is None:
                            excused.append(row)
                            continue
                        row["floor"] = why
                    problems.append(_problem(family, name, cell) + (f" ({row['floor']})" if "floor" in row else ""))
                    failed.append(row)

    per_text = []
    for t in texts:
        words = NGRAM.findall(t.lower())
        per_text.append({" ".join(words[i : i + k]) for k in (1, 2, 3) for i in range(len(words) - k + 1)})
    counts: Counter[str] = Counter(g for s in per_text for g in s)
    swept = []
    for gram, n in counts.items():
        if n < rules["min_hits"]:
            continue
        matched = [gram in s for s in per_text]
        pooled.append(("word n-gram", gram, strata.pooled(matched), matched))
        swept += [(gram, cell, matched) for cell in strata.cells(matched) if cell["unit_hits"] >= rules["min_hits"]]
    swept.sort(key=lambda row: -row[1]["lift"])
    top = swept[: rules["ngram_top"]]
    alpha = rules["ngram_alpha"] / max(1, len(top))
    ngrams = []
    for gram, cell, matched in top:
        significant = binomtest(cell["evidence"], cell["unit_hits"], cell["base"], alternative="greater").pvalue < alpha
        ngrams.append({"pattern": gram, **cell, "significant": bool(significant)})
        if significant and failing(cell):
            problems.append(_problem("word n-gram", gram, cell))
            failed.append(
                {"family": "word n-gram", "pattern": gram, **cell, **describe(strata, matched, cell["stratum"])}
            )

    # Lead amendment 2026-12-04, before G8 data: strata at pilot size rarely reach 10 unit-hits, so the same lift is
    # also gated pooled across strata, Bonferroni over every pattern pooled-tested.
    pooled_tested = [row for row in pooled if row[2]["unit_hits"] >= rules["min_hits"]]
    pooled_alpha = rules["pooled_alpha"] / max(1, len(pooled_tested))
    pooled_rows = []
    for family, name, cell, matched in pooled_tested:
        p = binomtest(cell["evidence"], cell["unit_hits"], cell["base"], alternative="greater").pvalue
        row = {"family": family, "pattern": name, **cell, "p": float(f"{p:.3g}")}
        pooled_rows.append(row)
        if cell["lift"] > rules["max_lift"] and p < pooled_alpha and cell["arcs"] >= rules["min_arcs"]:
            if is_value_form(family, name):
                measured[name] = measured.get(name) or forms.measure(name, sources[name])
                why = forms.excuse(name, cell_kinds(strata, matched, None), measured[name])
                if why is None:
                    excused.append(row | describe(strata, matched))
                    continue
                row["floor"] = why
            reason = f" ({row['floor']})" if "floor" in row else ""
            problems.append(_problem(family, name, cell) + f", p {row['p']}{reason}")
            failed.append(row | describe(strata, matched))
    pooled_rows.sort(key=lambda r: -r["lift"])

    ev_n = sum(strata.is_evidence)
    value = {
        "pool": len(pool),
        "evidence": ev_n,
        "background": len(strata.rows) - ev_n,
        "noise": len(noise),
        "strata": {name: [len(g["evidence"]), len(g["background"])] for name, g in sorted(strata.units.items())},
        "same-path bound against the whole pool (reported)": round(len(pool) / len(strata.rows), 2)
        if strata.rows
        else None,
        "patterns": patterns,
        "failing cells (reported)": failed,
        "value-form cells passed on their kind's floor (reported)": excused,
        "value forms by kind (reported)": measured,
        "top 10 n-gram cells by lift (reported)": ngrams[:10],
        "pooled: fixed and value forms": [r for r in pooled_rows if r["family"] != "word n-gram"],
        "pooled: top 10 n-grams by lift (reported)": [r for r in pooled_rows if r["family"] == "word n-gram"][:10],
        "pooled patterns tested": len(pooled_tested),
        "ngram cells swept": len(top),
    }
    threshold = {
        "max_lift": rules["max_lift"],
        "min_unit_hits": rules["min_hits"],
        "min_arcs": rules["min_arcs"],
        "compare": "evidence against background units, within value type x kind strata",
        "ngrams": f"top {rules['ngram_top']} cells by lift, gated when binomial p < {rules['ngram_alpha']} / n",
        "pooled": f"each pattern across strata, same lift and arcs, binomial p < {rules['pooled_alpha']} / patterns",
    }
    structural_value, structural_problems, structural_failures = structural(data, evidence, copies, rules)
    value = {"structural": structural_value, "tagged lift": value}
    threshold["structural"] = (
        f"evidence share >= {rules['structural_share']}, lift > {rules['max_lift']}, >= {rules['min_hits']} records, "
        f">= {rules['min_arcs']} arcs"
    )
    report = f"{ev_n} evidence records, below {rules['min_evidence']}" if ev_n < rules["min_evidence"] else None
    every = structural_problems + problems
    out = result("GV-3", not every, threshold, value, len(strata.rows), every, report)
    return write(
        data, out | {"problem_counts_by_rule": {"structural": structural_failures, "tagged lift": len(problems)}}
    )


def is_value_form(family: str, name: str) -> bool:
    return family == "value form" or (family == "fixed" and name in VALUE_FIXED)


def cell_kinds(strata: Strata, matched: list[bool], stratum: str | None) -> list[str]:
    """The kinds of the cell's matching evidence records (all strata when none is named)."""
    return sorted(
        {
            group_of(r)
            for i, r in enumerate(strata.rows)
            if matched[i] and strata.is_evidence[i] and stratum in (None, strata.stratum[i])
        }
    )


def _share(matched: list[bool], is_evidence: list[bool], side: bool) -> float | None:
    rows = [m for m, e in zip(matched, is_evidence, strict=True) if e == side]
    return round(sum(rows) / len(rows), 3) if rows else None


def _problem(family: str, name: str, cell: dict[str, Any]) -> str:
    return (
        f"{family} {name!r} in {cell['stratum']}: lift {cell['lift']} "
        f"({cell['evidence']}/{cell['unit_hits']} units, {cell['arcs']} arcs)"
    )

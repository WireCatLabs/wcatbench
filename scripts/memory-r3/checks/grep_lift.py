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

from .common import config, load, result, write
from .giveaway import (
    GREP_FIXED,
    GREP_VALUE_FORMS,
    NGRAM,
    copy_only_ids,
    evidence_ids,
    is_llm_written,
)

POOLED = "pooled small cells"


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
        out = []
        for name, groups in sorted(self.units.items()):
            ev_units, bg_units = groups["evidence"], groups["background"]
            if not ev_units or not bg_units:
                continue
            ev_hit = [u for u, idx in ev_units.items() if any(matched[i] for i in idx)]
            bg_hit = [u for u, idx in bg_units.items() if any(matched[i] for i in idx)]
            n = len(ev_hit) + len(bg_hit)
            base = len(ev_units) / (len(ev_units) + len(bg_units))
            out.append(
                {
                    "stratum": name,
                    "unit_hits": n,
                    "evidence": len(ev_hit),
                    "base": round(base, 3),
                    "lift": round(len(ev_hit) / n / base, 2) if n else 0.0,
                    "arcs": len({self.arc[u] for u in ev_hit}),
                }
            )
        return out


def describe(strata: Strata, matched: list[bool], stratum: str) -> dict[str, Any]:
    """Kinds and authors of the matching records in a failing stratum."""
    hit = [r for i, r in enumerate(strata.rows) if matched[i] and strata.stratum[i] == stratum]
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
    problems: list[str] = []
    failed: list[dict[str, Any]] = []
    for family, table in (("fixed", GREP_FIXED), ("value form", GREP_VALUE_FORMS)):
        for name, pattern in table.items():
            rx = re.compile(pattern, re.I)
            matched = [bool(rx.search(t)) for t in texts]
            cells = strata.cells(matched)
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
                    problems.append(_problem(family, name, cell))
                    failed.append(
                        {"family": family, "pattern": name, **cell, **describe(strata, matched, cell["stratum"])}
                    )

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
        "top 10 n-gram cells by lift (reported)": ngrams[:10],
        "ngram cells swept": len(top),
    }
    threshold = {
        "max_lift": rules["max_lift"],
        "min_unit_hits": rules["min_hits"],
        "min_arcs": rules["min_arcs"],
        "compare": "evidence against background units, within value type x kind strata",
        "ngrams": f"top {rules['ngram_top']} cells by lift, gated when binomial p < {rules['ngram_alpha']} / n",
    }
    report = f"{ev_n} evidence records, below {rules['min_evidence']}" if ev_n < rules["min_evidence"] else None
    return write(data, result("GV-3", not problems, threshold, value, len(strata.rows), problems, report))


def _share(matched: list[bool], is_evidence: list[bool], side: bool) -> float | None:
    rows = [m for m, e in zip(matched, is_evidence, strict=True) if e == side]
    return round(sum(rows) / len(rows), 3) if rows else None


def _problem(family: str, name: str, cell: dict[str, Any]) -> str:
    return (
        f"{family} {name!r} in {cell['stratum']}: lift {cell['lift']} "
        f"({cell['evidence']}/{cell['unit_hits']} units, {cell['arcs']} arcs)"
    )

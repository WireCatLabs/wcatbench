"""GV-1: can a classifier tell key evidence from other records by kind, length, hour, weekday, date and recency,
thread shape and style? AUC at most 0.70, folds grouped by unit. GV-2: key evidence against other ledger records,
two-sample KS on length, hour, thread size and age, at most the chance level for that n (DESIGN §8)."""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.preprocessing import OneHotEncoder

from checks.roles import ks
from wcatbench.datasets.memory_r3.questions.data import AS_OF, Round, group_of, visible_text, when

from .common import config, load, result, write


def evidence_ids(data: Round) -> set[str]:
    """Records holding a statement of a fact a question may ask about (any role, the asking half of a Q&A too), not
    counting copies."""
    keys = {f["fact"] for f in data.key_facts()}
    return {
        t["record"]
        for t in data.tags
        if t["fact"] in keys and t["record"] in data.records and t.get("role") != "copy_of"
    }


def is_llm_written(record: dict[str, Any]) -> bool:
    return bool(record.get("writer")) and record.get("writer") != "script"


def arc_of(data: Round, record: dict[str, Any]) -> str:
    return str((data.units.get(str(record.get("unit"))) or {}).get("arc") or record.get("unit"))


def copy_only_ids(data: Round) -> set[str]:
    """Records tagged only as copies of evidence (a quoting reply, a later document version). Amendment 2026-12-04:
    they leave both classes, since they hold the value only by copying a record already scored, and as positives they
    teach the classifier that a quoted reply is evidence."""
    roles: dict[str, set[str]] = {}
    for t in data.tags:
        roles.setdefault(t["record"], set()).add(str(t.get("role")))
    return {rid for rid, seen in roles.items() if seen == {"copy_of"}}


def _numeric(data: Round, records: list[dict[str, Any]]) -> dict[str, np.ndarray]:
    threads = Counter(str(r.get("thread")) for r in data.corpus)
    position: dict[str, int] = {}
    seen: Counter[str] = Counter()
    for record in sorted(data.corpus, key=lambda r: r["timestamp"]):
        seen[str(record.get("thread"))] += 1
        position[record["id"]] = seen[str(record.get("thread"))]
    times = [when(r) for r in records]
    return {
        "length": np.array([[math.log1p(len(str(r.get("text") or "")))] for r in records]),
        "hour": np.array([[t.hour + t.minute / 60] for t in times]),
        "weekday": np.array([[float(t.weekday() >= 5), float(t.weekday())] for t in times]),
        "date_recency": np.array([[(AS_OF - t).days / 730, float((AS_OF - t).days <= 30)] for t in times]),
        "thread": np.array(
            [
                [
                    math.log1p(threads[str(r.get("thread"))]),
                    float(bool(r.get("reply_to"))),
                    math.log1p(position[r["id"]]),
                ]
                for r in records
            ]
        ),
    }


def _auc(x: Any, y: np.ndarray, groups: list[str], rules: dict[str, Any]) -> float | str:
    if y.sum() < rules["min_class"] or len(y) - y.sum() < rules["min_class"]:
        return f"too few ({int(y.sum())} evidence, {int(len(y) - y.sum())} other)"
    splits = min(rules["folds"], len(set(groups)), int(y.sum()))
    if splits < 2:
        return "too few units to fold"
    folds = StratifiedGroupKFold(n_splits=splits, shuffle=True, random_state=rules["seed"])
    proba = np.zeros(len(y))
    for train, test in folds.split(x, y, groups):
        if len(set(y[train])) < 2:
            continue
        model = LogisticRegression(max_iter=3000, class_weight="balanced")
        model.fit(x[train], y[train])
        proba[test] = model.predict_proba(x[test])[:, 1]
    return round(float(roc_auc_score(y, proba)), 3)


def _matrix(data: Round, records: list[dict[str, Any]], families: list[str]) -> Any:
    numeric = _numeric(data, records)
    parts = []
    for family in families:
        if family == "kind":
            parts.append(sparse.csr_matrix(OneHotEncoder().fit_transform([[group_of(r)] for r in records])))
        elif family == "style":
            texts = [str(r.get("text") or "") for r in records]
            vectorizer = TfidfVectorizer(
                analyzer="char_wb", ngram_range=(2, 4), min_df=2, sublinear_tf=True, max_features=50000
            )
            parts.append(vectorizer.fit_transform(texts))
        else:
            parts.append(sparse.csr_matrix(numeric[family]))
    return sparse.hstack(parts).tocsr()


FAMILIES = ["kind", "length", "hour", "weekday", "date_recency", "thread", "style"]
DIGIT = re.compile(r"\d")
CORRECTION = re.compile(
    r"\b(?:ignore (?:that|me|my)|sorry,? (?:the|i|that|it)|not the earlier|i meant|scratch that|correction)\b", re.I
)
HEDGE = re.compile(r"\b(?:about|around|roughly|approximately|mid-\w+)\b", re.I)


def role_cues(data: Round, evidence: set[str], copies: set[str]) -> dict[str, Any]:
    """Review 2 BUG-5: the share of written records with a digit, a correction phrase or a hedge, for key evidence,
    background and noise (untagged), so a cue that marks one role shows directly."""
    tagged = {t["record"] for t in data.tags}

    def role(record: dict[str, Any]) -> str:
        if record["id"] in evidence:
            return "evidence"
        return "background" if record["id"] in tagged else "noise"

    out: dict[str, Any] = {}
    written = [r for r in data.corpus if r.get("writer") and str(r.get("text") or "").strip() and r["id"] not in copies]
    for scope, rows in (("all", written), ("messages", [r for r in written if r["kind"] == "message"])):
        by_role: dict[str, list[dict[str, Any]]] = {"evidence": [], "background": [], "noise": []}
        for record in rows:
            by_role[role(record)].append(record)
        out[scope] = {
            name: {
                "n": len(group),
                **{
                    cue: round(sum(bool(rx.search(str(r.get("text")))) for r in group) / len(group), 3)
                    if group
                    else None
                    for cue, rx in (("digit", DIGIT), ("correction", CORRECTION), ("hedge", HEDGE))
                },
            }
            for name, group in by_role.items()
        }
    return out


def auc_problems(gated: dict[str, Any], max_auc: float) -> list[str]:
    """Lead amendment 2026-12-04, before round 16: per family and per kind the gate is two-sided. An AUC far below
    0.5 separates evidence as well as one far above it (round 15 WhatsApp at 10x: 0.23). "all" stays one-sided."""
    low = round(1 - max_auc, 2)
    out = []
    for name, auc in gated.items():
        if not isinstance(auc, float):
            continue
        if auc > max_auc:
            out.append(f"{name}: AUC {auc} above {max_auc}")
        elif name != "all" and auc < low:
            out.append(f"{name}: AUC {auc} below {low} (inverted)")
    return out


def gv1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["GV1"]
    if not data.tags or not data.corpus:
        return write(data, result("GV-1", False, rules["max_auc"], None, 0, [], skipped="no tags or corpus yet"))
    evidence = evidence_ids(data)
    copies = copy_only_ids(data) - evidence
    records = [r for r in data.corpus if str(r.get("text") or "").strip() and r["id"] not in copies]
    y = np.array([int(r["id"] in evidence) for r in records])
    groups = [str(r.get("unit")) for r in records]
    value: dict[str, Any] = {"all": _auc(_matrix(data, records, FAMILIES), y, groups, rules)}
    value["copies left out"] = len(copies & set(data.records))
    # Review 2 (2026-12-04): each feature family is gated too, so one strong cue cannot hide behind the others.
    value["by_family"] = {f: _auc(_matrix(data, records, [f]), y, groups, rules) for f in FAMILIES}
    # Review 3 (2026-12-04): on all records the style family re-learns kind from the script-written records (kind
    # has its own gate), and folds by unit let it learn an arc's topic words. Style is gated on LLM-written records,
    # folds grouped by arc; the all-records number stays reported.
    value["style, all records by unit (reported)"] = value["by_family"]["style"]
    written = [i for i, r in enumerate(records) if is_llm_written(r)]
    value["by_family"]["style"] = _auc(
        _matrix(data, [records[i] for i in written], ["style"]),
        y[written],
        [arc_of(data, records[i]) for i in written],
        rules,
    )
    value["cues_by_role (reported)"] = role_cues(data, evidence, copies)
    by_kind: dict[str, Any] = {}
    for kind in sorted({group_of(r) for r in records}):
        idx = [i for i, r in enumerate(records) if group_of(r) == kind]
        subset = [records[i] for i in idx]
        by_kind[kind] = _auc(
            _matrix(data, subset, [f for f in FAMILIES if f != "kind"]), y[idx], [groups[i] for i in idx], rules
        )
    value["by_kind"] = by_kind
    value["by_kind counts: evidence, other, units (reported)"] = {
        kind: [
            int(sum(y[i] for i, r in enumerate(records) if group_of(r) == kind)),
            sum(1 for i, r in enumerate(records) if group_of(r) == kind and not y[i]),
            len({groups[i] for i, r in enumerate(records) if group_of(r) == kind}),
        ]
        for kind in by_kind
    }
    gated = (
        {"all": value["all"]}
        | {f"family {f}": v for f, v in value["by_family"].items()}
        | {f"kind {k}": v for k, v in by_kind.items()}
    )
    problems = auc_problems(gated, rules["max_auc"])
    untested = [name for name, auc in gated.items() if isinstance(auc, str)]
    value["not tested (too few)"] = untested
    report = "no group had enough records to test" if all(isinstance(a, str) for a in gated.values()) else None
    if int(y.sum()) < rules["min_n"]:
        # A cross-validated AUC on a handful of evidence records is noise (the pilot has about a dozen).
        report = f"{int(y.sum())} evidence records, below {rules['min_n']}"
    return write(
        data,
        result(
            "GV-1",
            not problems,
            {
                "max_auc": rules["max_auc"],
                "family and kind": f"two-sided, |AUC - 0.5| <= {round(rules['max_auc'] - 0.5, 2)}",
                "folds": "StratifiedGroupKFold by unit; the style family on LLM-written records, by arc",
            },
            value,
            int(y.sum()),
            problems,
            report,
        ),
    )


def critical_d(n: int, m: int, alpha: float) -> float:
    """Two-sample KS critical value, asymptotic: c(alpha) * sqrt((n + m) / (n m))."""
    return math.sqrt(-0.5 * math.log(alpha / 2)) * math.sqrt((n + m) / (n * m))


def gv2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["GV2"]
    if not data.tags:
        return write(data, result("GV-2", False, None, None, 0, [], skipped="no tags yet"))
    evidence = evidence_ids(data)
    tagged = {t["record"] for t in data.tags if t["record"] in data.records} - copy_only_ids(data)
    threads = Counter(str(r.get("thread")) for r in data.corpus)
    features = {
        "length": lambda r: float(len(str(r.get("text") or ""))),
        "hour": lambda r: float(when(r).hour),
        "thread_size": lambda r: float(threads[str(r.get("thread"))]),
        "age_days": lambda r: float((AS_OF - when(r)).days),
    }
    tests: list[tuple[str, str, list[float], list[float]]] = []
    for kind in sorted({group_of(r) for r in data.corpus}):
        ev = [r for r in data.corpus if r["id"] in evidence and group_of(r) == kind]
        other = [r for r in data.corpus if r["id"] in tagged and r["id"] not in evidence and group_of(r) == kind]
        for name, fn in features.items():
            tests.append((kind, name, [fn(r) for r in ev], [fn(r) for r in other]))
    runnable = [t for t in tests if len(t[2]) >= rules["min_n"] and len(t[3]) >= rules["min_n"]]
    alpha = rules["alpha"] / max(1, len(runnable)) if rules["bonferroni"] else rules["alpha"]
    value: dict[str, Any] = {}
    problems = []
    for kind, name, a, b in tests:
        row: dict[str, Any] = {"n_evidence": len(a), "n_other": len(b)}
        if a and b:
            row["D"] = round(ks(a, b), 3)
        if (kind, name, a, b) in runnable:
            row["critical"] = round(critical_d(len(a), len(b), alpha), 3)
            if row["D"] > row["critical"]:
                problems.append(f"{kind} {name}: KS D {row['D']} above {row['critical']} (n {len(a)}/{len(b)})")
        else:
            row["tested"] = False
        value[f"{kind}.{name}"] = row
    report = "no kind had enough records on both sides" if not runnable else None
    threshold = {"alpha": rules["alpha"], "bonferroni_over": len(runnable), "min_n": rules["min_n"]}
    return write(data, result("GV-2", not problems, threshold, value, len(evidence), problems, report))


MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# Review 3's table: forms a grep finds evidence by.
GREP_FIXED = {
    "weekday + day or time": r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]* \d",
    "£ amount": r"£\d",
    "clock time or Npm": r"\b\d{1,2}:\d\d\b|\b\d{1,2}(?:\.\d\d)? ?[ap]m\b",
    "'the figure' / 'the date'": r"\bthe (?:figure|date)\b",
    "'make that'": r"\bmake that\b",
    "correction words": r"\b(?:earlier|correction|has moved|instead|not the)\b",
    "'the Nth'": r"\bthe \d{1,2}(?:st|nd|rd|th)\b",
    "spoken time": r"\b(?:half (?:past )?\d{1,2}|quarter (?:to|past) \d{1,2})\b",
}
# The shapes a value takes, swept like the fixed table.
GREP_VALUE_FORMS = {
    "percent": r"\d(?:\.\d+)?\s?%",
    "d/m date": r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b",
    "day month": rf"\b\d{{1,2}}(?:st|nd|rd|th)? {MONTHS}\b",
    "month day": rf"\b{MONTHS} \d{{1,2}}(?:st|nd|rd|th)?\b",
    "Nk or grand": r"\b\d+(?:\.\d)?k\b|\bgrand\b",
    "amount with pence": r"\b\d+\.\d\d\b",
    "number of 3+ digits": r"\b\d{3,}\b",
    "small count + noun": r"\b(?:\d{1,2}|two|three|four|five|six|seven|eight|nine|ten|twelve) [a-z]+s\b",
}
VALUE_SHAPED = {"weekday + day or time", "£ amount", "clock time or Npm", "'the Nth'", "spoken time"}
NGRAM = re.compile(r"[a-z0-9£']+")


def _lift(hits: list[bool], y: list[int], base: float) -> tuple[int, int, float]:
    n = sum(hits)
    ev = sum(1 for h, e in zip(hits, y, strict=True) if h and e)
    return n, ev, round((ev / n) / base, 2) if n and base else 0.0


def gv3(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    """Grep lift (review 3): can a fixed regex, a value-shape regex or a common word n-gram pick out key evidence
    among LLM-written records (notes aside)? Lift is the evidence precision of a pattern over the evidence base
    rate. A pattern with enough hits and a lift above the limit fails."""
    from scipy.stats import binomtest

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
    texts = [visible_text(r) for r in pool]
    y = [int(r["id"] in evidence) for r in pool]
    arcs = [arc_of(data, r) for r in pool]
    base = sum(y) / len(y) if y else 0.0

    def spread(hits: list[bool]) -> int:
        return len({a for a, h, e in zip(arcs, hits, y, strict=True) if h and e})

    rows: list[dict[str, Any]] = []
    for family, table in (("fixed", GREP_FIXED), ("value form", GREP_VALUE_FORMS)):
        for name, pattern in table.items():
            rx = re.compile(pattern, re.I)
            hits = [bool(rx.search(t)) for t in texts]
            n, ev, lift = _lift(hits, y, base)
            row = {"family": family, "pattern": name, "hits": n, "evidence": ev, "lift": lift, "arcs": spread(hits)}
            rows.append(row | {"gated": True})
    grams: Counter[str] = Counter()
    per_text = []
    for t in texts:
        words = NGRAM.findall(t.lower())
        seen = {" ".join(words[i : i + k]) for k in (1, 2, 3) for i in range(len(words) - k + 1)}
        per_text.append(seen)
        grams.update(seen)
    swept = []
    for gram, n in grams.items():
        if n < rules["min_hits"]:
            continue
        hits = [gram in s for s in per_text]
        swept.append((gram, *_lift(hits, y, base), spread(hits)))
    swept.sort(key=lambda row: -row[3])
    top = swept[: rules["ngram_top"]]
    # A word n-gram sweep tests hundreds of patterns, so some exceed the lift by chance on a few hundred records:
    # an n-gram fails only when its evidence share is also unlikely by chance (one-sided binomial, Bonferroni).
    alpha = rules["ngram_alpha"] / max(1, len(top))
    for gram, n, ev, lift, spread_ in top:
        p = binomtest(ev, n, base, alternative="greater").pvalue if base else 1.0
        row = {"family": "word n-gram", "pattern": gram, "hits": n, "evidence": ev, "lift": lift, "arcs": spread_}
        rows.append(row | {"gated": bool(p < alpha)})
    # Lead amendment 2026-12-04, before round 15: a pattern whose evidence hits sit in one or two storylines is that
    # storyline's topic, not a tell a grep can use across the archive, so it fails only from min_arcs arcs.
    over = [r for r in rows if r["gated"] and r["hits"] >= rules["min_hits"] and r["lift"] > rules["max_lift"]]
    problems = [
        f"{r['family']} {r['pattern']!r}: lift {r['lift']} above {rules['max_lift']} "
        f"({r['evidence']}/{r['hits']}, {r['arcs']} arcs)"
        for r in over
        if r["arcs"] >= rules["min_arcs"]
    ]
    ranked = sorted((r for r in rows if r["hits"] >= rules["min_hits"]), key=lambda r: -r["lift"])
    tagged = {t["record"] for t in data.tags}
    background = sum(1 for r in pool if r["id"] in tagged and r["id"] not in evidence)
    # If evidence and background said values alike and noise never did, a value pattern would show this lift without
    # any tell of its own.
    same_path = round(len(pool) / (sum(y) + background), 2) if sum(y) + background else None
    shapes = [r for r in rows if r["family"] == "value form" or r["pattern"] in VALUE_SHAPED]
    value = {
        "pool": len(pool),
        "evidence": sum(y),
        "background": background,
        "base_rate": round(base, 3),
        "over the lift, with arcs (reported)": [
            {k: r[k] for k in ("family", "pattern", "lift", "evidence", "hits", "arcs")} for r in over
        ],
        "same-path bound (reported)": same_path,
        "value patterns above the flag (reported)": [
            f"{r['pattern']} {r['lift']}"
            for r in shapes
            if r["hits"] >= rules["min_hits"] and r["lift"] > rules["same_path_flag"]
        ],
        "fixed": [r for r in rows if r["family"] == "fixed"],
        "value forms": [r for r in rows if r["family"] == "value form"],
        "top 10 by lift (reported)": ranked[:10],
        "ngrams swept": len(top),
    }
    threshold = {
        "max_lift": rules["max_lift"],
        "min_hits": rules["min_hits"],
        "ngrams": f"top {rules['ngram_top']} by lift, gated when binomial p < {rules['ngram_alpha']} / n",
        "min_arcs": rules["min_arcs"],
    }
    report = f"{sum(y)} evidence records, below {rules['min_evidence']}" if sum(y) < rules["min_evidence"] else None
    return write(data, result("GV-3", not problems, threshold, value, len(pool), problems, report))

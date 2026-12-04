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
from wcatbench.datasets.memory_r3.questions.data import AS_OF, Round, group_of, when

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
    value["cues_by_role (reported)"] = role_cues(data, evidence, copies)
    by_kind: dict[str, Any] = {}
    for kind in sorted({group_of(r) for r in records}):
        idx = [i for i, r in enumerate(records) if group_of(r) == kind]
        subset = [records[i] for i in idx]
        by_kind[kind] = _auc(
            _matrix(data, subset, [f for f in FAMILIES if f != "kind"]), y[idx], [groups[i] for i in idx], rules
        )
    value["by_kind"] = by_kind
    gated = (
        {"all": value["all"]}
        | {f"family {f}": v for f, v in value["by_family"].items()}
        | {f"kind {k}": v for k, v in by_kind.items()}
    )
    problems = [
        f"{name}: AUC {auc} above {rules['max_auc']}"
        for name, auc in gated.items()
        if isinstance(auc, float) and auc > rules["max_auc"]
    ]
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
            {"max_auc": rules["max_auc"], "folds": "StratifiedGroupKFold by unit"},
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

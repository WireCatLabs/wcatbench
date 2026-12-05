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


def _matrix(data: Round, records: list[dict[str, Any]], families: list[str], mask: bool = False) -> Any:
    numeric = _numeric(data, records)
    parts = []
    for family in families:
        if family == "kind":
            parts.append(sparse.csr_matrix(OneHotEncoder().fit_transform([[group_of(r)] for r in records])))
        elif family == "style":
            texts = [str((masked(r) if mask else r).get("text") or "") for r in records]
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
    # Lead 2026-12-05: stratified by "has a digit", so the number tell (audit R-3) is read apart from the rest.
    by_digit: dict[str, Any] = {}
    for label, wanted in (("with a digit", True), ("without a digit", False)):
        idx = [i for i, r in enumerate(records) if bool(re.search(r"\d", visible_text(r))) == wanted]
        by_digit[label] = _auc(
            _matrix(data, [records[i] for i in idx], FAMILIES), y[idx], [groups[i] for i in idx], rules
        )
    value["by digit (reported)"] = by_digit
    by_kind: dict[str, Any] = {}
    for kind in sorted({group_of(r) for r in records}):
        idx = [i for i, r in enumerate(records) if group_of(r) == kind]
        subset = [records[i] for i in idx]
        by_kind[kind] = _auc(
            _matrix(data, subset, [f for f in FAMILIES if f != "kind"]), y[idx], [groups[i] for i in idx], rules
        )
    value["by_kind"] = by_kind
    # Owner and coordinator, 2026-12-04 (G8 rerun), reported only: how much of each kind's AUC above 0.5 the value
    # shapes carry, as the AUC with every £, number, date and time cut from the style text against the AUC as is.
    # Lead 2026-12-05: the refit's answer is known (about 0 % of the excess), so it runs only when the config asks.
    carried: dict[str, Any] = {}
    for kind, auc in by_kind.items() if rules.get("value_shape_refit") else []:
        if not isinstance(auc, float):
            continue
        idx = [i for i, r in enumerate(records) if group_of(r) == kind]
        without = _auc(
            _matrix(data, [records[i] for i in idx], [f for f in FAMILIES if f != "kind"], mask=True),
            y[idx],
            [groups[i] for i in idx],
            rules,
        )
        share = round((auc - without) / (auc - 0.5), 2) if isinstance(without, float) and auc != 0.5 else None
        carried[kind] = {"auc": auc, "without value shapes": without, "share of excess": share}
    value["by_kind value-shape share (reported)"] = carried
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
    # Lead clarification 2026-12-04 (G8): a 4-digit year is a date, not a number ("2025" was 51 % of background
    # document numbers).
    "number of 3+ digits": r"\b(?!(?:19|20)\d\d\b)\d{3,}\b",
    "small count + noun": r"\b(?:\d{1,2}|two|three|four|five|six|seven|eight|nine|ten|twelve) [a-z]+s\b",
}
NGRAM = re.compile(r"[a-z0-9£']+")
# The fixed patterns that are value shapes, not wording (owner amendment to GV-3, 2026-12-04).
VALUE_FIXED = ("£ amount", "clock time or Npm", "weekday + day or time", "'the Nth'", "spoken time")
VALUE_SPANS = re.compile(
    "|".join(f"(?:{p})" for p in [*(GREP_FIXED[n] for n in VALUE_FIXED), *GREP_VALUE_FORMS.values(), r"£?\d+"]), re.I
)


def masked(record: dict[str, Any]) -> dict[str, Any]:
    """The record with every value shape (£, numbers, dates, times) cut from its text."""
    return record | {"text": VALUE_SPANS.sub(" ", str(record.get("text") or ""))}

"""D1, work against private (owner rulings 2026-12-04). Each question set (dev and every held-out set) must hold its
answerable questions at 50 % work within the band; a question's domain is its arc's. Records are not rebalanced: their
split is reported only. A record's domain is its unit's arc domain, else its chat or channel's, else its account's
(work mail, Slack, the work calendar and Zoom are work), else private. A set below min_questions reports only."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions import sets as qsets

from .common import band, config, load, result, write


def _share(counts: Counter[str]) -> float | None:
    known = counts["work"] + counts["private"]
    return round(counts["work"] / known, 3) if known else None


def _questions(folder: Path) -> list[dict[str, Any]]:
    """The set's keys when finalized, else its plan."""
    for name in ("keys.json", "plan.json"):
        path = folder / name
        if path.exists():
            found = json.loads(path.read_text())
            return list(found["items"] if isinstance(found, dict) else found)
    return []


def d1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["D1"]
    low_high = rules["work_share"]
    records = Counter(data.domain_of(r) for r in data.corpus)
    by_kind: dict[str, Counter[str]] = {}
    for record in data.corpus:
        by_kind.setdefault(str(record["kind"]), Counter())[data.domain_of(record)] += 1
    value: dict[str, Any] = {
        "records (reported)": {"counts": dict(records), "work_share": _share(records)},
        "records_by_kind (reported)": {k: {"work_share": _share(c), "n": sum(c.values())} for k, c in by_kind.items()},
        "questions": {},
    }
    problems, small = [], []
    for part in qsets.names():
        found = [q for q in _questions(qsets.folder(data.root, part)) if not q.get("variant_of")]
        answerable = [q for q in found if q.get("answerable", q.get("v3_type") != "unanswerable")]
        if not answerable:
            continue
        counts = Counter(data.arc_domain(q.get("arc")) or "unknown" for q in answerable)
        share = _share(counts)
        value["questions"][part] = {"answerable": dict(counts), "work_share": share, "n": len(answerable)}
        if len(answerable) < rules["min_questions"]:
            small.append(part)
        elif not band(share, low_high) or counts["unknown"]:
            problems.append(f"{part} questions: work share {share} outside {low_high} or unknown domain")
    if small:
        value["questions"]["report_only"] = f"{', '.join(small)}: fewer than {rules['min_questions']} questions"
    n = sum(v["n"] for k, v in value["questions"].items() if k != "report_only")
    if not n:
        return write(data, result("D1", False, low_high, value, 0, [], skipped="no question set yet"))
    return write(data, result("D1", not problems, low_high, value, n, problems))

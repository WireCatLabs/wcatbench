"""D1, work against private (owner ruling 2026-12-04: the data and the questions about 50/50). A record's domain is
its unit's arc domain, else its chat or channel's, else its account's (work mail, Slack, the work calendar and Zoom are
work), else private. A question's domain is its arc's. Fails when the records or a question set fall outside the band;
a question set with fewer than min_questions reports only."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .common import band, config, load, result, write


def _share(counts: Counter[str]) -> float | None:
    known = counts["work"] + counts["private"]
    return round(counts["work"] / known, 3) if known else None


def _questions(path: Path) -> list[dict[str, Any]]:
    if path.name == "plan.json":
        return list(json.loads(path.read_text())["items"]) if path.exists() else []
    return list(json.loads(path.read_text())) if path.exists() else []


def d1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["D1"]
    low_high = rules["work_share"]
    records = Counter(data.domain_of(r) for r in data.corpus)
    by_kind: dict[str, Counter[str]] = {}
    for record in data.corpus:
        by_kind.setdefault(str(record["kind"]), Counter())[data.domain_of(record)] += 1
    share = _share(records)
    problems = [] if band(share, low_high) else [f"records: work share {share} outside {low_high}"]
    value: dict[str, Any] = {
        "records": {"counts": dict(records), "work_share": share},
        "records_by_kind (reported)": {k: {"work_share": _share(c), "n": sum(c.values())} for k, c in by_kind.items()},
        "questions": {},
    }
    sets = {
        "dev": data.root / "questions" / "dev",
        "heldout": data.sealed / "heldout",
    }
    small = []
    for part, folder in sets.items():
        found = _questions(folder / "keys.json") or _questions(folder / "plan.json")
        found = [q for q in found if not q.get("variant_of")]
        if not found:
            continue
        counts = Counter(data.arc_domain(q.get("arc")) or "unknown" for q in found)
        part_share = _share(counts)
        value["questions"][part] = {"counts": dict(counts), "work_share": part_share, "n": len(found)}
        if len(found) < rules["min_questions"]:
            small.append(part)
        elif not band(part_share, low_high):
            problems.append(f"{part} questions: work share {part_share} outside {low_high}")
    if small:
        value["questions"]["report_only"] = f"{', '.join(small)}: fewer than {rules['min_questions']} questions"
    return write(data, result("D1", not problems, low_high, value, len(data.corpus), problems))

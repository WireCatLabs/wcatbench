"""What every memory-r3 check shares: the thresholds, the round data, the v2 checks it reuses and the result file.

v2's checks import each other as the top-level package `checks`, so `scripts/memory-r2` goes on the path and this
package is loaded under the name `r3checks` by check_all.py (and by the tests).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
V2 = REPO / "scripts" / "memory-r2"
if str(V2) not in sys.path:
    sys.path.insert(0, str(V2))

from wcatbench.datasets.memory_r3.questions import sets as qsets  # noqa: E402
from wcatbench.datasets.memory_r3.questions.data import Round  # noqa: E402

CONFIG = REPO / "configs" / "rounds" / "memory-r3-checks.json"
_ID = re.compile(r"[\w-]+")


def config() -> dict[str, Any]:
    return dict(json.loads(CONFIG.read_text()))


def load(size_dir: Path, sealed_dir: Path) -> Round:
    return Round.load(size_dir, sealed_dir)


def result(
    check: str,
    ok: bool,
    threshold: Any,
    value: Any,
    n: int,
    problems: list[str],
    report_only: str | None = None,
    skipped: str | None = None,
) -> dict[str, Any]:
    """The contract's shape: {id, pass, threshold, value, n, problems}. A report-only or skipped check passes and says
    why, so check_all never fails on a check that could not be judged."""
    out: dict[str, Any] = {
        "id": check,
        "pass": ok or bool(report_only) or bool(skipped),
        "threshold": threshold,
        "value": value,
        "n": n,
        "problems": problems[:200],
        "problem_count": len(problems),
    }
    if report_only:
        out["report_only"] = report_only
        out["would_pass"] = ok
    if skipped:
        out["skipped"] = skipped
    return out


def heldout_ids(data: Round) -> set[str]:
    arcs = {arc for arc, part in data.partition.items() if part == "heldout"}
    facts = {f["fact"] for f in data.ledger if str(f.get("arc")) in arcs}
    questions: set[str] = set()
    traps: set[str] = set()
    for part in qsets.heldout_names():
        plan = data.sealed / part / "plan.json"
        if plan.exists():
            questions |= {str(i["id"]) for i in json.loads(plan.read_text())["items"]}
        keys = data.sealed / part / "keys.json"
        if keys.exists():
            traps |= {str(r) for k in json.loads(keys.read_text()) for r in k.get("traps") or []}
    return facts | questions | traps | {rid for t in data.tags if t["fact"] in facts for rid in [t["record"]]}


def set_keys(data: Round, part: str) -> list[dict[str, Any]]:
    """A set's finished keys; a held-out set's are read only when this process may read sealed/."""
    path = (data.sealed / part if qsets.is_heldout(part) else data.root / "questions" / part) / "keys.json"
    return list(json.loads(path.read_text())) if path.exists() else []


def write(data: Round, out: dict[str, Any]) -> dict[str, Any]:
    """checks/ shows held-out problems as a count only (runbook: held-out sets show totals only); their lines go to
    sealed/checks/, mode 600."""
    sealed_ids = heldout_ids(data)
    if sealed_ids and out["problems"]:
        hidden = [p for p in out["problems"] if set(_ID.findall(p)) & sealed_ids]
        if hidden:
            folder = data.sealed / "checks" / data.size
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            path = folder / f"{out['id']}.json"
            path.write_text(json.dumps(hidden, indent=1) + "\n")
            path.chmod(0o600)
            out["problems"] = [p for p in out["problems"] if p not in hidden]
            out["heldout_problems (details sealed)"] = len(hidden)
    data.checks_dir.mkdir(parents=True, exist_ok=True)
    (data.checks_dir / f"{out['id']}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=str) + "\n"
    )
    return out


def band(value: float | None, low_high: list[float]) -> bool:
    return value is not None and low_high[0] <= value <= low_high[1]


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = q * (len(ordered) - 1)
    lo = int(index)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)


def share(items: list[Any], test: Any) -> float | None:
    return round(sum(bool(test(i)) for i in items) / len(items), 3) if items else None

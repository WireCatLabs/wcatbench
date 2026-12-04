"""Final v2 comparison (AM-22): wcat-b against mem0-b on joint sheets, with the exact McNemar test fixed before the
runs (reviews/final-v2/PREREG.md).

  uv run --frozen python -I scripts/memory-r2/final_v2.py k20      # rejudge k20 on the 1x joint sheets (key fix)
  uv run --frozen python -I scripts/memory-r2/final_v2.py tables   # set 3, set 2 and both pooled, with the tests

A joint run folder holds results.jsonl, blind-map.json and verdicts/<judge>/<question>.json (memory_r2_joint).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from math import comb
from pathlib import Path
from typing import Any

from wcatbench.pipeline import memory_r2_joint as joint
from wcatbench.pipeline import memory_r2_judge as judge
from wcatbench.pipeline import memory_r2_report as report
from wcatbench.pipeline.memory_r2 import ROOT

JUDGES = ("claude", "gpt")
ROWS = ("wcat-b", "mem0-b")
RUNS = 3
OUT = ROOT / "runs" / "10x" / "final-v2"
SETS = {
    "set3": (ROOT / "data" / "heldout-3" / "10x", "set3-joint-run-{n}"),
    "set2": (ROOT / "data" / "heldout-2" / "10x", "set2-joint-run-{n}"),
}
METRICS = {"Pass@5": 5, "Acc@10": report.HARD_STOP}
BAR = 0.10
K20_RUNS = ROOT / "runs" / "1x" / "wcat-3111-1x" / "joint-mask2h-run-{n}"
K20_OUT = ROOT / "runs" / "1x" / "final-v2" / "k20-run-{n}"


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar: a binomial test on the discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def passed(folder: Path, budget: int, unans: list[str]) -> dict[str, dict[tuple[str, str], bool]]:
    """Per judge: (row, question) -> right within the budget, big-output form; with a source unless the question has
    no answer (a right "not found" cites nothing)."""
    results = joint.load(folder / "results.jsonl")
    verdicts = joint.recorded(folder)
    out: dict[str, dict[tuple[str, str], bool]] = {}
    for name in JUDGES:
        out[name] = {}
        for r in results:
            key = (r["row"], r["question"])
            out[name][key] = report.passes(r, verdicts[name].get(key), budget, True, r["question"] not in unans)
    return out


def pairs(run: dict[tuple[str, str], bool], questions: list[str]) -> tuple[dict[str, bool], dict[str, bool]]:
    return {q: run[("wcat-b", q)] for q in questions}, {q: run[("mem0-b", q)] for q in questions}


def answerable(dataset: Path) -> tuple[list[str], list[str]]:
    bank = judge.Bank(dataset)
    ids = sorted(bank.questions)
    unans = [q for q in ids if bank.slot(q).get("type") == "unanswerable"]
    return [q for q in ids if q not in unans], unans


def spread(values: list[int]) -> str:
    if not values:
        return "-"
    return f"{statistics.mean(values):.1f} ({min(values)}-{max(values)})"


def test(wcat: dict[str, bool], mem0: dict[str, bool], questions: list[str]) -> dict[str, Any]:
    b = sum(wcat[q] and not mem0[q] for q in questions)
    c = sum(mem0[q] and not wcat[q] for q in questions)
    return {"wcat_only": b, "mem0_only": c, "p": round(mcnemar(b, c), 4), "n": len(questions)}


def runs_of(name: str) -> list[Path]:
    _dataset, pattern = SETS[name]
    return [OUT / pattern.format(n=n) for n in range(1, RUNS + 1)]


def tables() -> dict[str, Any]:
    out: dict[str, Any] = {"bar": BAR, "sets": {}}
    per: dict[str, Any] = {}
    for name, (dataset, _pattern) in SETS.items():
        folders = runs_of(name)
        if not all((f / "results.jsonl").exists() for f in folders):
            out["sets"][name] = "not judged yet"
            continue
        ans, unans = answerable(dataset)
        per[name] = {"ans": ans, "unans": unans, "by_metric": {}}
        block: dict[str, Any] = {"answerable": len(ans), "unanswerable": len(unans)}
        for metric, budget in METRICS.items():
            runs = [passed(f, budget, unans) for f in folders]
            per[name]["by_metric"][metric] = runs
            for name_j in JUDGES:
                cell: dict[str, Any] = {}
                for row in ROWS:
                    cell[row] = spread([sum(run[name_j][(row, q)] for q in ans) for run in runs])
                    right = [sum(run[name_j][(row, q)] for q in unans) for run in runs]
                    cell[f"{row} unanswerable right"] = spread(right)
                cell["per run"] = [test(*pairs(run[name_j], ans), ans) for run in runs]
                major = {row: {q: sum(run[name_j][(row, q)] for run in runs) >= 2 for q in ans} for row in ROWS}
                cell["majority"] = test(major["wcat-b"], major["mem0-b"], ans)
                block[f"{metric} {name_j}"] = cell
        out["sets"][name] = block
    if {"set2", "set3"} <= set(per):
        pooled: dict[str, Any] = {}
        for metric in METRICS:
            for name_j in JUDGES:
                major: dict[str, dict[str, bool]] = {row: {} for row in ROWS}
                per_run = []
                for n in range(RUNS):
                    w, m, qs = {}, {}, []
                    for name in ("set2", "set3"):
                        run = per[name]["by_metric"][metric][n][name_j]
                        for q in per[name]["ans"]:
                            key = f"{name}:{q}"
                            qs.append(key)
                            w[key], m[key] = run[("wcat-b", q)], run[("mem0-b", q)]
                    per_run.append(test(w, m, qs))
                for name in ("set2", "set3"):
                    runs = per[name]["by_metric"][metric]
                    for row in ROWS:
                        for q in per[name]["ans"]:
                            major[row][f"{name}:{q}"] = sum(run[name_j][(row, q)] for run in runs) >= 2
                qs = sorted(major["wcat-b"])
                pooled[f"{metric} {name_j}"] = {
                    "per run": per_run,
                    "majority": test(major["wcat-b"], major["mem0-b"], qs),
                }
        out["sets"]["pooled"] = pooled
    return out


def k20() -> list[dict[str, Any]]:
    """Every row's k20 answer of the three 1x joint runs, judged again under the fixed key on one sheet per run."""
    bank = judge.Bank(ROOT / "data" / "1x")
    rows = []
    for n in range(1, RUNS + 1):
        base = Path(str(K20_RUNS).format(n=n))
        into = Path(str(K20_OUT).format(n=n))
        into.mkdir(parents=True, exist_ok=True)
        results = [r for r in joint.load(base / "results.jsonl") if r["question"] == "k20"]
        sheets, mapping = joint.blind(bank, results, f"k20-{into.name}")
        (into / "blind-map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1))
        (into / "sheets.json").write_text(json.dumps(sheets, ensure_ascii=False, indent=1))
        new = joint.unblind(judge.judge_all(sheets, into / "verdicts", JUDGES), mapping)
        old = joint.recorded(base)
        for r in results:
            key = (r["row"], "k20")
            line: dict[str, Any] = {"run": n, "row": r["row"]}
            for name in JUDGES:
                for label, verdicts in (("was", old), ("now", new)):
                    v = verdicts[name].get(key) or {}
                    line[f"{name} {label}"] = f"{v.get('verdict')}/{'src' if v.get('source_ok') else '-'}"
                    line[f"{name} {label} Pass@5"] = report.passes(r, verdicts[name].get(key), 5, True, True)
            rows.append(line)
    (ROOT / "runs" / "1x" / "final-v2" / "k20.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("what", choices=("tables", "k20"))
    args = parser.parse_args()
    result = tables() if args.what == "tables" else k20()
    if args.what == "tables":
        (OUT / "tables.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

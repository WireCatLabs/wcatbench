"""Joint blind judging and the tables of the provider-tier round.

Every cell (agent CLI + model) ran the same questions twice, one stage per cell, run and question set, with
`round.py stage --no-judge`. Here each question gets one blind sheet with every cell's answer of both runs and two
planted wrong answers, judged by memory-r3's frozen value-only judges (Claude Haiku 5.5 and gpt-5.6-terra). A run is
correct when both judges say "correct", or a third reader settled a split as correct (third-reads.jsonl).

  python -I scripts/provider-tier/joint.py judge --plan <plan.json> --out <folder>
  python -I scripts/provider-tier/joint.py tables --plan <plan.json> --out <folder>

plan.json: {"sets": {"<set>": {"keys": "reviewed" | "", "questions": [ids]}},
            "cells": {"<cell>": {"stages": {"1": "<stage name>", "2": "<stage name>"}, "row": "wcat-b"}}}
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
import statistics
import sys
from pathlib import Path
from typing import Any

from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_judge as judge3
from wcatbench.pipeline import memory_r3_report as report3

ROUND = Path(__file__).resolve().parents[1] / "memory-r3" / "round.py"
spec = importlib.util.spec_from_file_location("round_r3", ROUND)
round_r3 = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
sys.modules["round_r3"] = round_r3
spec.loader.exec_module(round_r3)  # type: ignore[union-attr]

SEED = "provider-tier-20261213"
RESAMPLES = 10_000


def bank_of(name: str, keys: str) -> judge3.R3Bank:
    args = argparse.Namespace(size="1x", set=name, keys=keys)
    view = r3.dataset_view(round_r3.corpus_of("1x"), round_r3.questions_of(name), round_r3.view_of(args), keys)
    return judge3.R3Bank(view)


def results_of(plan: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """Every session of the set, its row renamed `<cell>#r<run>` so one sheet holds every cell and run."""
    out = []
    for cell, spec_ in plan["cells"].items():
        for run, stage in spec_["stages"].items():
            path = r3.RUNS / "1x" / name / stage / "results.jsonl"
            if not path.exists():
                continue
            for line in path.read_text().splitlines():
                if not line.strip():
                    continue
                result = json.loads(line)
                if result.get("row") != spec_.get("row", "wcat-b"):
                    continue
                result["cell"], result["run"] = cell, int(run)
                result["row"] = f"{cell}#r{run}"
                out.append(result)
    return out


def judge(plan: dict[str, Any], out: Path) -> int:
    for name, spec_ in plan["sets"].items():
        bank = bank_of(name, spec_.get("keys", ""))
        results = results_of(plan, name)
        valid = [r for r in results if round_r3.valid_session(r)]
        invalid = sorted(f"{r['row']}|{r['question']}" for r in results if not round_r3.valid_session(r))
        folder = out / name
        folder.mkdir(parents=True, exist_ok=True)
        sheets, mapping = round_r3.joint_sheets(bank, valid, spec_["questions"], f"{SEED}-{name}")
        (folder / "sheets.json").write_text(json.dumps(sheets, ensure_ascii=False, indent=1))
        (folder / "blind-map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1))
        (folder / "invalid.json").write_text(json.dumps(invalid, indent=1))
        (folder / "results.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
        judge3.judge_all(sheets, folder / "verdicts", value_only=True)
        print(f"{name}: {len(sheets)} sheets, {len(valid)} answers, {len(invalid)} invalid")
    return 0


def verdicts_of(folder: Path, mapping: dict[str, dict[str, str]]) -> dict[str, dict[tuple[str, str], dict]]:
    """The judges' verdicts by (row, question), as round.py's stage reads them; judge_all skips sheets already
    judged, so this reads the saved verdicts (and judges a sheet only if one is missing)."""
    sheets = json.loads((folder / "sheets.json").read_text())
    raw = judge3.judge_all(sheets, folder / "verdicts", value_only=True)
    return {
        name: {
            (mapping[v["question"]][v["letter"]], v["question"]): v
            for v in items
            if v["letter"] in mapping[v["question"]]
        }
        for name, items in raw.items()
    }


def interval(values: list[float]) -> tuple[float, float]:
    rng = random.Random(SEED)  # noqa: S311  # nosec B311
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(RESAMPLES))
    return means[int(0.025 * RESAMPLES)], means[int(0.975 * RESAMPLES) - 1]


def sign_test(diffs: list[float]) -> float:
    plus, minus = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
    n, k = plus + minus, min(plus, minus)
    return 1.0 if n == 0 else min(1.0, 2 * report3.binom_cdf(k, n))


def tables(plan: dict[str, Any], out: Path) -> int:
    per: dict[tuple[str, str], list[float]] = {}  # (cell, question) -> correct per run
    answerable: set[str] = set()
    sessions: dict[str, list[dict[str, Any]]] = {}
    planted: dict[str, dict[str, int]] = {}
    family_accept: dict[str, dict[str, list[int]]] = {}
    splits_total = 0
    for name, spec_ in plan["sets"].items():
        folder = out / name
        bank = bank_of(name, spec_.get("keys", ""))
        answerable |= {q for q in spec_["questions"] if bank.answerable(q)}
        mapping = json.loads((folder / "blind-map.json").read_text())
        verdicts = verdicts_of(folder, mapping)
        thirds = report3.third_reads(folder / "third-reads.jsonl")
        splits_total += len(report3.splits(verdicts))
        for judge_name, got in report3.planted_pass(verdicts, judge3.PLANTED_ROW).items():
            mine = planted.setdefault(judge_name, {"n": 0, "passed": 0})
            mine["n"] += got["n"]
            mine["passed"] += got["passed"]
        results = [json.loads(line) for line in (folder / "results.jsonl").read_text().splitlines() if line]
        for result in results:
            sessions.setdefault(result["cell"], []).append(result)
            key = (result["row"], result["question"])
            if not round_r3.valid_session(result):
                continue
            ok = bool(report3.run_outcome(verdicts, key, thirds))
            per.setdefault((result["cell"], result["question"]), []).append(float(ok))
            family = plan["cells"][result["cell"]].get("family", "")
            for judge_name, items in verdicts.items():
                v = items.get(key)
                if v is not None and result["question"] in answerable and not ok:
                    acc = family_accept.setdefault(judge_name, {}).setdefault(family, [0, 0])
                    acc[0] += v.get("verdict") == "correct"
                    acc[1] += 1
    cells = list(plan["cells"])
    questions = sorted({q for spec_ in plan["sets"].values() for q in spec_["questions"]})
    table = {}
    for cell in cells:
        mine = [s for s in sessions.get(cell, []) if round_r3.valid_session(s)]
        ans = [statistics.fmean(per[(cell, q)]) for q in sorted(answerable) if (cell, q) in per]
        none = [statistics.fmean(per[(cell, q)]) for q in questions if q not in answerable and (cell, q) in per]
        tokens = [int((s.get("usage") or {}).get("input_tokens") or 0) for s in mine]
        uncached = [
            int((s.get("usage") or {}).get("input_tokens") or 0)
            - int((s.get("usage") or {}).get("cache_read_tokens") or 0)
            for s in mine
        ]
        output = [int((s.get("usage") or {}).get("output_tokens") or 0) for s in mine]
        calls = [int((s.get("r3") or {}).get("memory", (s.get("calls") or {}).get("memory", 0))) for s in mine]
        seconds = [float(s.get("seconds") or 0) for s in mine]
        # The design's tool gate: only the shell and the skill tool. The converters write any other tool call as a
        # terminal call `[<tool>] <input>` (cli_agents.py); web calls are the round's own `web` list.
        other_tools = sum(
            1
            for s in sessions.get(cell, [])
            for c in s.get("per_call") or []
            if c.get("tool") not in ("terminal", "skill_view") or str(c.get("command") or "").startswith("[")
        ) + sum(len(s.get("web") or []) for s in sessions.get(cell, []))
        correct_runs = sum(sum(per[(cell, q)]) for q in answerable if (cell, q) in per)
        low, high = interval(ans) if ans else (0.0, 0.0)
        table[cell] = {
            "answerable_questions": len(ans),
            "correct_mean": round(sum(ans), 2),
            "correct_share": round(statistics.fmean(ans), 3) if ans else None,
            "ci95": [round(low, 3), round(high, 3)],
            "by_run": {
                run: sum(
                    v[int(run) - 1] for (c, q), v in per.items() if c == cell and q in answerable and len(v) >= int(run)
                )
                for run in ("1", "2")
            },
            "no_answer_said": round(sum(none), 2),
            "no_answer_questions": len(none),
            "sessions_valid": len(mine),
            "sessions_invalid": len([s for s in sessions.get(cell, []) if not round_r3.valid_session(s)]),
            "other_tool_calls": other_tools,
            "input_tokens_median": statistics.median(tokens) if tokens else None,
            "input_tokens_p90": sorted(tokens)[int(0.9 * (len(tokens) - 1))] if tokens else None,
            "uncached_input_median": statistics.median(uncached) if uncached else None,
            "output_tokens_median": statistics.median(output) if output else None,
            "input_tokens_per_correct": round(sum(tokens) / correct_runs) if correct_runs else None,
            "memory_calls_median": statistics.median(calls) if calls else None,
            "memory_calls_p90": sorted(calls)[int(0.9 * (len(calls) - 1))] if calls else None,
            "seconds_median": round(statistics.median(seconds), 1) if seconds else None,
            "seconds_p90": round(sorted(seconds)[int(0.9 * (len(seconds) - 1))], 1) if seconds else None,
        }
    pairs = {}
    for a, b in plan.get("pairs", []):
        diffs = [
            statistics.fmean(per[(a, q)]) - statistics.fmean(per[(b, q)])
            for q in sorted(answerable)
            if (a, q) in per and (b, q) in per
        ]
        low, high = interval(diffs) if diffs else (0.0, 0.0)
        pairs[f"{a} - {b}"] = {
            "n": len(diffs),
            "diff_points": round(100 * statistics.fmean(diffs), 1) if diffs else None,
            "ci95_points": [round(100 * low, 1), round(100 * high, 1)],
            "sign_test_p": round(sign_test(diffs), 3),
        }
    # The design's provider comparison at the top tier is Holm-corrected over its own pairs (plan "holm").
    family = [f"{a} - {b}" for a, b in plan.get("holm", []) if f"{a} - {b}" in pairs]
    ordered = sorted(family, key=lambda name: pairs[name]["sign_test_p"])
    running = 0.0
    for rank, name in enumerate(ordered):
        running = max(running, min(1.0, (len(ordered) - rank) * pairs[name]["sign_test_p"]))
        pairs[name]["holm_p"] = round(running, 3)
    pooled = {}
    for label, members in plan.get("pooled", {}).items():
        diffs = []
        for a, b in members:
            diffs += [
                statistics.fmean(per[(a, q)]) - statistics.fmean(per[(b, q)])
                for q in sorted(answerable)
                if (a, q) in per and (b, q) in per
            ]
        low, high = interval(diffs) if diffs else (0.0, 0.0)
        pooled[label] = {
            "n": len(diffs),
            "diff_points": round(100 * statistics.fmean(diffs), 1) if diffs else None,
            "ci95_points": [round(100 * low, 1), round(100 * high, 1)],
            "sign_test_p": round(sign_test(diffs), 3),
        }
    result = {
        "answerable": sorted(answerable),
        "questions": questions,
        "cells": table,
        "pairs": pairs,
        "pooled": pooled,
        "planted": planted,
        "judge_splits": splits_total,
        "judge_accepts_wrong_by_family": family_accept,
        "per_question": {f"{c}|{q}": v for (c, q), v in sorted(per.items())},
    }
    (out / "tables.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(out / "tables.json")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("judge", "tables"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    return judge(plan, args.out) if args.step == "judge" else tables(plan, args.out)


if __name__ == "__main__":
    sys.exit(main())

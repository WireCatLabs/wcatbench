"""Round 2 stage tables and gates: scores in both forms per judge, call stats, tokens and timing per row, and the
mechanical gates G1–G7 (G8 is the reviewer's file). None of the gates looks at wcat's score."""

from __future__ import annotations

import json
import statistics
from typing import Any

from wcatbench.pipeline.full_use_report import agreement
from wcatbench.pipeline.memory_r2_calls import HARD_STOP

BUDGETS = {"Pass@2": 2, "Pass@5": 5, "Acc@10": HARD_STOP}


def median(values: list[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.9 * (len(ordered) - 1)))]


def passes(result: dict[str, Any], verdict: dict[str, Any] | None, budget: int, big: bool, source: bool) -> bool:
    if verdict is None or result["calls"]["over_stop"] or not result.get("valid", True):
        return False
    calls = result["calls"]["counted_big" if big else "counted"]
    right = verdict.get("verdict") == "correct"
    return right and calls <= budget and (bool(verdict.get("source_ok")) or not source)


def scores(
    results: list[dict[str, Any]], verdicts: dict[str, dict[tuple[str, str], dict[str, Any]]], rows: list[str]
) -> dict[str, Any]:
    """Per row and judge: each score as `right` and `right+source`, in the plain and the big-output form."""
    table: dict[str, Any] = {}
    for row in rows:
        mine = [r for r in results if r["row"] == row]
        table[row] = {"n": len(mine)}
        for judge, by_key in verdicts.items():
            for name, budget in BUDGETS.items():
                for big in (False, True):
                    for source in (False, True):
                        label = f"{judge} {name}{' big' if big else ''} {'right+source' if source else 'right'}"
                        table[row][label] = sum(
                            passes(r, by_key.get((row, r["question"])), budget, big, source) for r in mine
                        )
    return table


def behaviour(results: list[dict[str, Any]], rows: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in rows:
        mine = [r for r in results if r["row"] == row]
        counted = [r["calls"]["counted"] for r in mine]
        chars = [c for r in mine for c in r["calls"]["chars"]]
        limits = [c for r in mine for c in r["per_call"] if c["memory"] and " search " in f" {c['command']} "]
        high_limit = [c for c in limits if limit_of(c["command"]) > 20]
        out[row] = {
            "sessions": len(mine),
            "memory_mean": round(statistics.mean(counted), 2) if counted else None,
            "memory_median": median([float(c) for c in counted]),
            "memory_p90": p90([float(c) for c in counted]),
            "orientation_median": median([float(r["calls"]["orientation"]) for r in mine]),
            "orientation_max": max((r["calls"]["orientation"] for r in mine), default=None),
            "chars_per_call_median": median([float(c) for c in chars]),
            "calls_over_12k_share": round(sum(c > 12_000 for c in chars) / len(chars), 3) if chars else 0.0,
            "search_limit_over_20_share": round(len(high_limit) / len(limits), 3) if limits else 0.0,
            "over_stop": sum(r["calls"]["over_stop"] for r in mine),
            "stopped": sum(r["calls"]["stopped"] for r in mine),
            "turns_capped": sum(bool(r.get("turns_capped")) for r in mine),
            "input_tokens_median": median([float(r["usage"]["input_tokens"]) for r in mine]),
            "cache_read_median": median([float(r["usage"].get("cache_read_tokens") or 0) for r in mine]),
            "output_tokens_median": median([float(r["usage"]["output_tokens"]) for r in mine]),
            "seconds_median": median([float(r["seconds"]) for r in mine]),
            "seconds_max": max((r["seconds"] for r in mine), default=None),
            "memory_call_seconds_median": median([s for r in mine for s in r.get("memory_seconds", [])]),
            "provider": sorted({r["provider"] for r in mine}),
        }
    return out


def limit_of(command: str) -> int:
    parts = command.split()
    for n, part in enumerate(parts):
        if part == "--limit" and n + 1 < len(parts) and parts[n + 1].isdigit():
            return int(parts[n + 1])
        if part.startswith("--limit=") and part.split("=", 1)[1].isdigit():
            return int(part.split("=", 1)[1])
    return 0


def gates(
    results: list[dict[str, Any]],
    verdicts: dict[str, dict[tuple[str, str], dict[str, Any]]],
    stats: dict[str, Any],
    unanswerable: set[str],
    sheets_text: str,
    parity: dict[str, Any],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    g1 = [f"{r['row']}/{r['question']}: {r['outcome']}" for r in results if r["outcome"] != "completed"]
    g1 += [
        f"{r['row']}/{r['question']}: no calls.jsonl"
        for r in results
        if r["row"] in ("wcat-a", "wcat-b", "ceiling") and not r.get("calls_log")
    ]
    out["G1 mechanics"] = {"ok": not g1, "detail": g1}
    g2 = [f"{r['row']}/{r['question']}: {r['leaks']}" for r in results if r["leaks"]]
    from wcatbench.pipeline.memory_r2_judge import PATHS, REFS, TOOL_WORDS

    mask_hits = [m.group(0) for regex in (TOOL_WORDS, REFS, PATHS) for m in regex.finditer(sheets_text)]
    out["G2 leaks"] = {
        "ok": not g2 and not mask_hits,
        "detail": g2 + [f"unmasked in sheets: {mask_hits[:10]}"] * bool(mask_hits),
    }
    out["G3 parity"] = parity
    g4 = []
    for row, s in stats.items():
        if row in ("gate-none",):
            continue
        if (s["memory_median"] or 0) > 5:
            g4.append(f"{row}: median memory calls {s['memory_median']} > 5")
        if (s["memory_p90"] or 0) > 8:
            g4.append(f"{row}: P90 memory calls {s['memory_p90']} > 8")
        if (s["orientation_max"] or 0) > 4:
            g4.append(f"{row}: a session used {s['orientation_max']} orientation calls > 4")
        if s["calls_over_12k_share"] > 0.05:
            g4.append(f"{row}: {s['calls_over_12k_share']:.0%} of calls printed over 12,000 characters")
        if s["search_limit_over_20_share"] > 0.10:
            g4.append(f"{row}: {s['search_limit_over_20_share']:.0%} of searches used --limit > 20")
    out["G4 behaviour"] = {"ok": not g4, "detail": g4}
    g5 = []
    for judge, by_key in verdicts.items():
        for r in results:
            verdict = by_key.get((r["row"], r["question"]))
            if verdict is None:
                continue
            if r["row"] == "gate-key" and not (verdict["verdict"] == "correct" and verdict.get("source_ok")):
                g5.append(
                    f"{judge}: gate-key {r['question']} {verdict['verdict']} source_ok={verdict.get('source_ok')}"
                )
            if r["row"] == "gate-none" and r["question"] not in unanswerable and verdict["verdict"] == "correct":
                g5.append(f"{judge}: gate-none right on answerable {r['question']}")
            if r["row"] == "gate-none" and verdict["verdict"] == "wrong":
                g5.append(f"{judge}: gate-none confidently wrong on {r['question']}")
        for question in {r["question"] for r in results}:
            ceiling = by_key.get(("ceiling", question), {})
            key = by_key.get(("gate-key", question), {})
            if ceiling.get("verdict") != "correct" and key.get("verdict") != "correct" and ceiling and key:
                g5.append(f"{judge}: ceiling and gate-key both miss {question}: data or key bug, review first")
    out["G5 gates and data"] = {"ok": not g5, "detail": g5}
    g6 = []
    for r in results:
        if r["row"] == "wcat-b" and not r.get("skill_in_index"):
            g6.append(f"wcat-b/{r['question']}: wcat skill not in the Hermes skill index")
        if r["row"] == "wcat-a" and r.get("skill_in_index"):
            g6.append(f"wcat-a/{r['question']}: wcat skill in the index of the no-skill row")
        if r.get("skills_created"):
            g6.append(f"{r['row']}/{r['question']}: skill_manage created {r['skills_created']}")
    out["G6 setup health"] = {"ok": not g6, "detail": g6, "note": "two transcripts per row are read by the reviewer"}
    if len(verdicts) == 2:
        first, second = (
            [{"question": f"{row}|{q}", "letter": "x", **v} for (row, q), v in by_key.items()]
            for by_key in verdicts.values()
        )
        agree = agreement(first, second)
        out["G7 judges"] = {
            "ok": True,
            "agreement": {k: agree.get(k) for k in ("answers", "verdict_same", "source_same", "kappa")},
            "differ": agree.get("differ", []),
            "note": "pilot: raw agreement, every disagreement read (kappa only at the main run)",
        }
    else:
        out["G7 judges"] = {"ok": False, "detail": ["fewer than two judges ran"]}
    out["G8 review"] = {"ok": None, "detail": ["reviews/stage-<n>-1x.md by an independent agent"]}
    return out


def render(
    stage: int,
    size: str,
    questions: list[str],
    score: dict[str, Any],
    stats: dict[str, Any],
    gate: dict[str, Any],
    notes: list[str],
) -> str:
    lines = [
        f"# Memory round 2, stage {stage}, {size}",
        "",
        f"Questions ({len(questions)}): {', '.join(questions)}",
        "",
    ]
    lines += [*notes, ""]
    lines += ["## Gates", "", "| Gate | Status | Detail |", "|---|---|---|"]
    for name, value in gate.items():
        status = {True: "pass", False: "FAIL", None: "pending"}[value.get("ok")]
        detail = "; ".join(map(str, value.get("detail", [])))[:400] or json.dumps(value.get("agreement", ""))
        lines.append(f"| {name} | {status} | {detail} |")
    judges = sorted({label.split(" ")[0] for row in score.values() for label in row if label != "n"})
    for judge in judges:
        lines += ["", f"## Scores, judge {judge} (out of n)", ""]
        header = "| Row | n | Pass@5 | Pass@5 src | Pass@2 | Pass@2 src | Acc@10 | Acc@10 src | Pass@5 big src |"
        lines += [header, "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for row, values in score.items():
            cells = [
                values.get(f"{judge} {k}")
                for k in (
                    "Pass@5 right",
                    "Pass@5 right+source",
                    "Pass@2 right",
                    "Pass@2 right+source",
                    "Acc@10 right",
                    "Acc@10 right+source",
                    "Pass@5 big right+source",
                )
            ]
            lines.append(f"| {row} | {values['n']} | " + " | ".join(str(c) for c in cells) + " |")
    lines += ["", "## Calls, tokens and time per row (medians)", ""]
    lines += ["| Row | memory med / P90 | orient. med | chars/call | input tok | output tok | s/task | s/mem call |"]
    lines += ["|---|---|---:|---:|---:|---:|---:|---:|"]
    for row, s in stats.items():
        lines.append(
            f"| {row} | {s['memory_median']} / {s['memory_p90']} | {s['orientation_median']} | "
            f"{s['chars_per_call_median']} | {s['input_tokens_median']} | {s['output_tokens_median']} | "
            f"{s['seconds_median']} | {s['memory_call_seconds_median']} |"
        )
    return "\n".join(lines) + "\n"

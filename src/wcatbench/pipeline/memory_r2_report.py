"""Round 2 stage tables and gates: scores in both forms per judge, call stats, tokens and timing per row, and the
mechanical gates G1–G7 (G8 is the reviewer's file). None of the gates looks at wcat's score."""

from __future__ import annotations

import json
import re
import statistics
from typing import Any

from wcatbench.pipeline.full_use_report import agreement
from wcatbench.pipeline.memory_r2_calls import HARD_STOP

BUDGETS = {"Pass@2": 2, "Pass@5": 5, "Acc@10": HARD_STOP}
# DESIGN 5.2 asks for both forms for every row; the big-output form leads (owner, 2026-12-02, AM-9), since a call that
# prints a whole store's worth of text is not one look.
BIG_FORM_NOTE = (
    "A call's output counts as ⌈characters / 12,000⌉ calls, for every row. Acc@10 is the same in both forms: it is "
    "limited by the hard stop of 10 calls only."
)
# Tool replies that mean a row's search did not run as meant (owner, 2026-12-02): the model service behind it down
# (OpenViking without its embedder fell back to grep in 79 sessions), a sign-in missing (`wcat show` handing off to an
# unsigned `tg`), a search mode the store lacks. Over this share of a row's sessions, the next batch waits.
TOOL_ERRORS = {
    "model service down": re.compile(r"Upstream model service unavailable|Circuit breaker is OPEN"),
    "connection refused": re.compile(r"Connection refused|Connect call failed|Errno 111"),
    "sign-in missing": re.compile(r"authentication_error|no session for profile"),
    "search mode not supported": re.compile(r"is not supported by the configured"),
    # A hosted rival's plan limit (Mem0's monthly reads) would otherwise read as a wrong «не нашёл» (AM-14 review).
    "plan limit": re.compile(r"(?i)quota exceeded|out of quota|rate limit exceeded|too many requests|usage limit"),
}
TOOL_ERROR_SHARE = 0.10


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
    # Acc@10 is "right within the hard stop, calls aside" (DESIGN 5.2): only `over_stop` limits it.
    within = budget == HARD_STOP or calls <= budget
    return right and within and (bool(verdict.get("source_ok")) or not source)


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
    parity: dict[str, Any] | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    g1 = [f"{r['row']}/{r['question']}: {r['outcome']}" for r in results if r["outcome"] != "completed"]
    g1 += [
        f"{r['row']}/{r['question']}: no calls.jsonl"
        for r in results
        if r["row"] in ("wcat-a", "wcat-b", "ceiling", "gate-key") and not r.get("calls_log")
    ]
    g1 += [
        f"{r['row']}/{r['question']}: {r['calls'].get('unmatched_shim')} shim reads matched no tool call"
        for r in results
        if r["calls"].get("unmatched_shim")
    ]
    g1 += [
        f"{r['row']}/{r['question']}: shim state does not match its log"
        for r in results
        if r.get("shim_state_ok") is False
    ]
    out["G1 mechanics"] = {"ok": not g1, "detail": g1}
    g2 = [f"{r['row']}/{r['question']}: {r['leaks']}" for r in results if r["leaks"]]
    hits = sorted({word for word in tells(results) if word in sheets_text.lower()})
    out["G2 leaks"] = {"ok": not g2 and not hits, "detail": g2 + [f"in the masked sheets: {hits[:12]}"] * bool(hits)}
    out["G3 parity"] = parity or compare_inputs(results)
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
    # DESIGN 7: a breach caused by a row's normal output is reported, not a stop; the ceiling's raw search over the
    # whole export is the design's own example.
    raw_output = [line for line in g4 if line.startswith("ceiling:") and "over 12,000 characters" in line]
    stops = [line for line in g4 if line not in raw_output]
    reported = [f"{line} (reported: the ceiling's raw search output)" for line in raw_output]
    out["G4 behaviour"] = {"ok": not stops, "detail": stops + reported}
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
            # Pilots: pass when the judges agree on every answer; a disagreement waits until it is read.
            "ok": True if not agree.get("differ") else None,
            "agreement": {k: agree.get(k) for k in ("answers", "verdict_same", "source_same", "kappa")},
            "differ": agree.get("differ", []),
            "note": "pilot: raw agreement, every disagreement read (kappa only at the main run)",
        }
    else:
        out["G7 judges"] = {"ok": False, "detail": ["fewer than two judges ran"]}
    out["G8 review"] = {"ok": None, "detail": ["reviews/stage-<n>-<size>.md by an independent agent"]}
    return out


def tool_errors(
    outputs: list[tuple[str, str, str]], known: dict[str, dict[str, float]] | None = None
) -> dict[str, dict[str, Any]]:
    """Per row, from (row, question, the tools' replies): the sessions whose replies show an error pattern. A pattern
    the reference runs already showed for the row (`known`, with its tolerated share) counts only above that share."""
    rows: dict[str, dict[str, Any]] = {}
    for row, question, text in outputs:
        entry = rows.setdefault(row, {"sessions": 0, "patterns": {}, "found": []})
        entry["sessions"] += 1
        found = [name for name, pattern in TOOL_ERRORS.items() if pattern.search(text)]
        entry["found"].append(found)
        for name in found:
            entry["patterns"].setdefault(name, []).append(question)
    for row, entry in rows.items():
        # Under 10 sessions (a pilot) one known hand-off is a big share: a known pattern is allowed at any share.
        allowed = {
            name: share
            for name, share in (known or {}).get(row, {}).items()
            if entry["sessions"] < 10 or len(entry["patterns"].get(name, [])) / entry["sessions"] <= share
        }
        entry["known"] = sorted(allowed)
        entry["hit"] = sum(bool(set(found) - set(allowed)) for found in entry.pop("found"))
        entry["share"] = round(entry["hit"] / entry["sessions"], 3)
        entry["ok"] = entry["share"] <= TOOL_ERROR_SHARE
    return rows


def tool_error_gate(found: dict[str, dict[str, Any]]) -> dict[str, Any]:
    detail = [
        f"{row}: {e['hit']}/{e['sessions']} sessions"
        + (f" (known at the reference's share, not counted: {', '.join(e['known'])})" if e.get("known") else "")
        + "; "
        + ", ".join(f"{name} in {len(qs)} ({' '.join(qs[:6])})" for name, qs in e["patterns"].items())
        for row, e in found.items()
        if e["patterns"]
    ]
    return {"ok": all(e["ok"] for e in found.values()), "detail": detail, "share": TOOL_ERROR_SHARE}


# Checked apart from the judge masks, so a word the masks miss still shows (review BUG-5).
SHEET_TELLS = (
    "wcat",
    "wirecat",
    "ripgrep",
    " rg ",
    "grep",
    " jq",
    "python",
    "sqlite",
    "выгрузк",
    "архив",
    "context.md",
    "файл контекста",
    "search all",
    "skill",
    "result.json",
    "mail.mbox",
    ".vtt",
    ".ics",
    ".csv",
    "/work",
    "/home/agent",
    "msg:",
    "document:",
    "hermes",
)
SHELL_WORDS = frozenset({"cd", "ls", "cat", "echo", "head", "tail", "for", "do", "done", "if", "then", "fi", "true"})
# Per-row shim settings, like the memory roots; AM-11 added the guides, which reused older sessions do not carry.
ALLOWED_ENV = ("PATH", "WCATBENCH_MEMORY_ROOTS", "WCATBENCH_MEMORY_GUIDES", "XDG_")


def tells(results: list[dict[str, Any]]) -> set[str]:
    """The fixed list plus each program a session ran, by name."""
    found = set(SHEET_TELLS)
    for r in results:
        for call in r.get("per_call", []):
            head = (call.get("command") or "").split(maxsplit=1)[:1]
            if head and len(head[0]) >= 3 and head[0] not in SHELL_WORDS and head[0].isascii():
                found.add(head[0].rsplit("/", 1)[-1].lower())
    return found


def compare_inputs(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Rows of one question may differ only where the round config's allowed_differences say."""
    problems: list[str] = []
    by_question: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        by_question.setdefault(r["question"], []).append(r)
    for question, rows in by_question.items():
        inputs = [(r["row"], r.get("inputs") or {}) for r in rows]
        if any(not given for _, given in inputs):
            problems.append(f"{question}: a session has no input record")
            continue
        for field in ("prompt_without_tool", "hermes_config_sha256", "system_prompt_sha256"):
            values = {given.get(field) for _, given in inputs}
            if len(values) > 1:
                problems.append(f"{question}: {field} differs between rows")
        keys = {k for _, given in inputs for k in given["env"] if not k.startswith(ALLOWED_ENV)}
        for key in sorted(keys):
            values = {given["env"].get(key) for _, given in inputs}
            if len(values) > 1:
                problems.append(f"{question}: env {key} differs between rows")
    return {"ok": not problems, "detail": problems}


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
    for form, big in (("big-output form, the headline", " big"), ("plain form", "")):
        for judge in judges:
            lines += ["", f"## Scores, judge {judge}, {form} (out of n)", ""]
            if big:
                lines += [BIG_FORM_NOTE, ""]
            header = "| Row | n | Pass@5 | Pass@5 src | Pass@2 | Pass@2 src | Acc@10 | Acc@10 src |"
            lines += [header, "|---|---:|---:|---:|---:|---:|---:|---:|"]
            for row, values in score.items():
                cells = [
                    values.get(f"{judge} {metric}{big} {kind}")
                    for metric in ("Pass@5", "Pass@2", "Acc@10")
                    for kind in ("right", "right+source")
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

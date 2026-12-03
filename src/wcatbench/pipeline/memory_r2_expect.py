"""Reference expectations for round 2 (gate G10): what each row and question did over the reference runs, and the
check that names every later deviation and what to inspect for it.

Owner, 2026-12-02: the gates caught mechanics, but a contestant in the wrong configuration still scored plausibly
(OpenViking without its embedder fell back to grep in 79 sessions). So the check looks at the path as well as the
score: which commands a row used, how often its tools failed and whether it went to the web. Scores move by 3–4
questions between identical runs (runs/1x/NOISE.md), so a score out of its band is reported, never a stop.

The file stores what was observed (min and max over the runs). The bands are the observed range widened by the rules
below, applied when checking, so a change of rule never rewrites the reference.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wcatbench.pipeline.memory_r2_report import BUDGETS, TOOL_ERRORS, median, passes

VERSION = 1
GATE_ROWS = ("gate-key", "gate-none")
# Binary cells are judged by this judge; the second judge agreed on 644 of 651 verdicts at 1x.
CELL_JUDGE = "claude"
METRICS = ("Pass@5 src", "Pass@2 src", "Acc@10 src", "Acc@10 right")
RULES = {
    "row score": "observed min-3 .. max+3 per judge (NOISE.md: Pass@5 moved 3-4 between identical runs); a stage "
    "that asked only some questions is compared with the reference runs' sums over the same questions (cell judge, "
    "Pass@5 src and Acc@10 src); report",
    "gate score": "gate-key right with source on every question, gate-none right only on unanswerable ones, by the "
    "cell judge, at every size; halt",
    "cell": "a cell is stable when every reference run gave the same outcome (0/3 or 3/3); a flip of a stable cell "
    "is reported on a scored row and halts on a gate row; 1/3 and 2/3 cells are not checked",
    "calls": "observed min-3 .. max+3 counted memory calls per question; report",
    "leaks": "a session whose `leaks` list is not empty (G2: reads outside the row's store, the key, the "
    "network); halt",
    "small samples": "under 10 sessions of a row (a pilot) the command mix is not compared and a tool-error pattern "
    "halts only when the reference never showed it",
    "median calls": "observed min-1 .. max+1 per row; report",
    "verb mix": "each command's share of a row's memory commands within observed min-0.15 .. max+0.15, and no new "
    "command over 0.15; halt (a fallback path shows here first)",
    "verb output": "median output characters of each memory product command (wcat, ov, mem0, tg) in one-program "
    "calls at least observed min/3 (over 10+ calls of 10+ sessions); halt (a failing search prints a short error, "
    "whatever its wording). Bigger output than max*3 is reported: a subset of questions moves the median up",
    "tool errors": "per G9 error pattern, the share of a row's sessions showing it at most observed max+0.05; halt",
    "web": "a row that never named a web host halts at the first session that does; a row that did (gate-none) is "
    "reported past observed max+3",
    "over stop": "sessions over the stop at most observed max+3; report",
    "sessions": "every expected row and question ran, completed and valid; halt",
    "all rows fail": "a question no scored row gets right (cell judge) goes to a key and data audit first; report",
}
CARRY_OVER = (
    "At another size (10x, 100x) the question ids name new content, so per-question cells do not carry over. Check "
    "with scope `type`: the gate rows stay exact (gate-key right on every question, gate-none right only on "
    "unanswerable ones), the path checks (verb mix, tool errors, web, sessions) apply unchanged, and row scores are "
    "compared as shares of the question count with ±0.15 around the 1x range, reported only (a bigger archive is "
    "expected to score lower). The first full run at the new size, once reviewed, is derived into its own file "
    "(memory-r2-expectations-<size>.json) and later runs at that size are checked by id."
)
INSPECT = {
    "sessions": [
        "results.jsonl and the trial's stdout.txt and stderr.txt: outcome, exit code, timeout",
        "a stalled or refused provider: quota lines in stderr, STALLED.md from the watchdog",
    ],
    "gate score": [
        "the gate row's answers next to the key in sheets.json, and both judges' notes for the question",
        "the key and its evidence records (keys.json, the overlay in configs/rounds), then `stage.py keycheck`",
        "gate-key's memory/context.md in the trial: did it get the evidence records",
    ],
    "gate cell": [
        "the same question in the reference runs: the key or the judge changed, not the gate row",
        "the key overlay and calibration items for this question; rerun calibration before any rejudge",
    ],
    "verb mix": [
        "two transcripts of the row with the new command mix, next to one reference transcript of the same question",
        "the row's tool replies for errors the G9 patterns miss; then `stage.py preflight` for the row alone",
        "config.json of this stage against the previous one (G0): versions, embedder, relay, network",
    ],
    "verb output": [
        "two tool replies of that program in this run next to two from the reference: an error, an empty result, a "
        "different output format (a new tool version) or a far bigger page",
        "`stage.py preflight` for the row alone; config.json against the previous stage (G0)",
    ],
    "tool errors": [
        "the tool replies of the listed sessions (G9 names the pattern); the service behind the tool: is it up",
        "`stage.py preflight` for the row alone; the relay log for refused or failed calls",
    ],
    "web": [
        "the session's egress.jsonl and the `web` list in results.jsonl: what it tried and what was refused",
        "the closed-network setting of the stage (config.json `network`) and the proxy's allowed hosts",
    ],
    "cell": [
        "the transcript of this cell and of one reference run of the same row and question",
        "if the answer changed: the key and the judge notes; if only the calls changed: the counting in per_call",
    ],
    "row score": [
        "the per-question cells of the row: which questions moved, and whether they are the flaky ones in NOISE.md",
        "if it moved with a verb-mix or tool-error deviation, treat it as a setup fault, not noise",
    ],
    "all rows fail": [
        "the key against its evidence records, field by field (value and who), by someone who did not write it",
        "the question text against the session's clock and the key's date; `stage.py keycheck`",
    ],
    "calls": ["per_call of the session against its calls.jsonl: a new counting rule or a loop in the agent"],
    "leaks": [
        "the session's `leaks` list and the commands that tripped it: a read outside the row's store, the key, a "
        "generator id, the network",
        "the mounts and the relay of the row (config.json, the jail in memory_r2.tools); then the canary",
    ],
    "median calls": ["the row's per-question calls; a counting change since the reference (provenance counting_sha)"],
    "over stop": ["the sessions over the stop: a loop, a missing hint in the tool, or a counting change"],
}


@dataclass
class Run:
    """One report folder's sessions with each judge's verdicts and the tools' replies, keyed by (row, question)."""

    name: str
    results: list[dict[str, Any]]
    verdicts: dict[str, dict[tuple[str, str], dict[str, Any]]]
    replies: dict[tuple[str, str], str] = field(default_factory=dict)
    types: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


def sha256_files(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def load_verdicts(folder: Path) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    """Each judge's verdicts on a report folder's blind sheets, mapped back to (row, question)."""
    mapping = json.loads((folder / "blind-map.json").read_text())
    out: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for judge_dir in sorted(p for p in (folder / "verdicts").iterdir() if p.is_dir()):
        by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for file in sorted(judge_dir.glob("*.json")):
            sheet = json.loads(file.read_text())
            for v in sheet.get("verdicts", []):
                row = mapping.get(sheet["question"], {}).get(v["letter"])
                if row:
                    by_key[(row, sheet["question"])] = v
        out[judge_dir.name] = by_key
    return out


def load_run(
    folder: Path, trials: list[Path] | None = None, types: dict[str, str] | None = None, replies: bool = True
) -> Run:
    """A report folder. Each result's `trial` path finds its tool replies; older results without one are looked up
    under the given trial roots (`<root>/trials/<row>/<question>`)."""
    results = [json.loads(line) for line in (folder / "results.jsonl").read_text().splitlines() if line.strip()]
    run = Run(folder.name, results, load_verdicts(folder), types=types or {})
    run.hashes = {
        "results_sha256": sha256_files([folder / "results.jsonl"]),
        "verdicts_sha256": sha256_files(list((folder / "verdicts").rglob("*.json"))),
    }
    if replies:
        from wcatbench.agents.hermes import tool_activity

        for r in results:
            candidates = [Path(r["trial"])] if r.get("trial") else []
            candidates += [root / "trials" / r["row"] / r["question"] for root in trials or []]
            found = next((c for c in candidates if (c / "hermes-home-after").exists()), None)
            run.replies[(r["row"], r["question"])] = (
                str(tool_activity(found / "hermes-home-after")["outputs"]) if found else ""
            )
    return run


IGNORED = frozenset(
    {"cd", "echo", "printf", "head", "tail", "sort", "uniq", "wc", "tr", "cut", "true", "false", "test", "[", "set"}
    | {"for", "do", "done", "if", "then", "else", "fi", "while", "export", "local", "sleep", "time", "env"}
    | {"pwd", "exit", "return"}
)
SUBCOMMANDS = frozenset({"wcat", "ov", "mem0", "tg", "mail", "files"})
VALUE_FLAGS = frozenset({"-o", "--output", "-c", "--config", "-p", "--profile"})
MIN_SESSIONS = 10  # a row's command mix is compared only over this many sessions (a 2-question pilot is too few)
MIN_CALLS = 10  # a program's median output size is compared only over this many calls
SEGMENT = re.compile(r"&&|\|\||[;|\n]")
# The body of a heredoc is a script's text, not commands: `python3 - <<'PY' ... PY` counts as `python3` once.
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\b", re.DOTALL)


def verbs(command: str) -> list[str]:
    """The programs a memory call ran, as `tool subcommand` for CLIs with subcommands and `tool` otherwise."""
    found = []
    for segment in SEGMENT.split(HEREDOC.sub("", command)):
        try:
            words = shlex.split(segment)
        except ValueError:
            words = segment.split()
        words = [w for w in words if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]
        if not words:
            continue
        tool = words[0].rsplit("/", 1)[-1]
        if tool in IGNORED or not re.match(r"^[a-z][\w.-]*$", tool):
            continue
        if tool in SUBCOMMANDS:
            rest, skip = words[1:], False
            sub = ""
            for word in rest:
                if skip:
                    skip = False
                    continue
                if word in VALUE_FLAGS:
                    skip = True
                    continue
                if word.startswith("-"):
                    continue
                sub = word
                break
            found.append(f"{tool} {sub}".strip())
        else:
            found.append(tool)
    return found


def verb_shares(results: list[dict[str, Any]]) -> dict[str, float]:
    counts: dict[str, int] = {}
    for r in results:
        for call in r.get("per_call", []):
            if call.get("memory"):
                for verb in verbs(call.get("command") or ""):
                    counts[verb] = counts.get(verb, 0) + 1
    total = sum(counts.values())
    return {verb: round(n / total, 3) for verb, n in sorted(counts.items())} if total else {}


def verb_chars(results: list[dict[str, Any]]) -> dict[str, float]:
    """Median output size of the memory calls that ran one program only, per program. A search that fails prints a
    short error where it printed results, whatever the error's wording."""
    sizes: dict[str, list[float]] = {}
    for r in results:
        for call in r.get("per_call", []):
            found = set(verbs(call.get("command") or ""))
            if call.get("memory") and len(found) == 1:
                sizes.setdefault(found.pop(), []).append(float(call.get("chars") or 0))
    return {verb: median(values) or 0.0 for verb, values in sorted(sizes.items()) if len(values) >= MIN_CALLS}


def error_share(run: Run, row: str) -> float:
    mine = [r for r in run.results if r["row"] == row]
    if not mine or not run.replies:
        return 0.0
    hit = sum(any(p.search(run.replies.get((row, r["question"]), "")) for p in TOOL_ERRORS.values()) for r in mine)
    return round(hit / len(mine), 3)


def error_patterns(run: Run, row: str) -> dict[str, float]:
    """Per G9 pattern, the share of the row's sessions whose tool replies show it."""
    mine = [r for r in run.results if r["row"] == row]
    if not mine or not run.replies:
        return {}
    return {
        name: round(sum(bool(p.search(run.replies.get((row, r["question"]), ""))) for r in mine) / len(mine), 3)
        for name, p in TOOL_ERRORS.items()
    }


def known_errors(expect: dict[str, Any]) -> dict[str, dict[str, float]]:
    """The error patterns each row showed in the reference runs, with the share G9 tolerates for them (max+0.05).
    The `tg` hand-off of `wcat show` fails in 16-23% of the wcat rows' sessions at 1x: a known bench handicap, which
    G9's flat 10% would otherwise halt on in every run."""
    return {
        row: {name: hi + 0.05 for name, (_lo, hi) in ref.get("tool_error_patterns", {}).items() if hi > 0}
        for row, ref in expect["rows"].items()
    }


def cell(result: dict[str, Any], verdict: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "acc10_src": passes(result, verdict, BUDGETS["Acc@10"], False, True),
        "pass5_src": passes(result, verdict, BUDGETS["Pass@5"], False, True),
        "right": bool(verdict and verdict.get("verdict") == "correct"),
        "calls": result["calls"]["counted"],
    }


def row_scores(run: Run, row: str) -> dict[str, dict[str, int]]:
    mine = [r for r in run.results if r["row"] == row]
    out: dict[str, dict[str, int]] = {}
    for judge, by_key in run.verdicts.items():
        out[judge] = {}
        for metric in METRICS:
            name, kind = metric.split(" ")
            out[judge][metric] = sum(
                passes(r, by_key.get((row, r["question"])), BUDGETS[name], False, kind == "src") for r in mine
            )
    return out


def row_path(run: Run, row: str) -> dict[str, Any]:
    mine = [r for r in run.results if r["row"] == row]
    return {
        "sessions": len(mine),
        "median_calls": median([float(r["calls"]["counted"]) for r in mine]),
        "verbs": verb_shares(mine),
        "verb_chars": verb_chars(mine),
        "tool_error_share": error_share(run, row),
        "tool_error_patterns": error_patterns(run, row),
        "web_sessions": sum(bool(r.get("web")) for r in mine),
        "over_stop": sum(bool(r["calls"]["over_stop"]) for r in mine),
    }


def span(values: list[float]) -> list[float]:
    return [min(values), max(values)]


def derive(runs: list[Run], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """The reference file: per row and question the outcome of every run and the range of calls, tokens and time;
    per row the range of scores and of the path; per row and question type the range of score shares."""
    rows = sorted({r["row"] for run in runs for r in run.results})
    types = {q: t for run in runs for q, t in run.types.items()}
    cells: dict[str, dict[str, Any]] = {}
    for row in rows:
        cells[row] = {}
        questions = sorted({r["question"] for run in runs for r in run.results if r["row"] == row})
        for q in questions:
            seen = []
            for run in runs:
                result = next((r for r in run.results if r["row"] == row and r["question"] == q), None)
                if result:
                    seen.append(cell(result, run.verdicts.get(CELL_JUDGE, {}).get((row, q))))
            cells[row][q] = {
                "type": types.get(q, ""),
                "acc10_src": [c["acc10_src"] for c in seen],
                "pass5_src": [c["pass5_src"] for c in seen],
                "right": [c["right"] for c in seen],
                "calls": span([c["calls"] for c in seen]),
            }
    row_out: dict[str, Any] = {}
    for row in rows:
        scores = [row_scores(run, row) for run in runs]
        paths = [row_path(run, row) for run in runs]
        all_verbs = sorted({v for p in paths for v in p["verbs"]})
        n = paths[0]["sessions"]
        row_out[row] = {
            "questions": n,
            "scores": {
                judge: {m: span([s[judge][m] for s in scores if judge in s]) for m in METRICS}
                for judge in sorted({j for s in scores for j in s})
            },
            "shares": {
                judge: {
                    m: [round(v / n, 3) for v in span([s[judge][m] for s in scores if judge in s])] for m in METRICS
                }
                for judge in sorted({j for s in scores for j in s})
            }
            if n
            else {},
            "median_calls": span([p["median_calls"] or 0 for p in paths]),
            "verbs": {v: span([p["verbs"].get(v, 0.0) for p in paths]) for v in all_verbs},
            "verb_chars": {
                v: span([p["verb_chars"][v] for p in paths if v in p["verb_chars"]])
                for v in sorted({v for p in paths for v in p["verb_chars"]})
            },
            "tool_error_share": span([p["tool_error_share"] for p in paths]),
            "tool_error_patterns": {
                name: span([p["tool_error_patterns"].get(name, 0.0) for p in paths]) for name in TOOL_ERRORS
            },
            "web_sessions": span([p["web_sessions"] for p in paths]),
            "over_stop": span([p["over_stop"] for p in paths]),
        }
    return {
        "version": VERSION,
        **(meta or {}),
        "sources": [{"run": run.name, **run.hashes} for run in runs],
        "cell_judge": CELL_JUDGE,
        "rules": RULES,
        "carry_over": CARRY_OVER,
        "unanswerable": sorted(q for q, t in types.items() if t == "unanswerable"),
        "rows": row_out,
        "cells": cells,
    }


def deviation(kind: str, where: str, observed: Any, expected: Any, halt: bool) -> dict[str, Any]:
    return {
        "kind": kind,
        "where": where,
        "observed": observed,
        "expected": expected,
        "halt": halt,
        "inspect": INSPECT[kind],
    }


def stable(outcomes: list[bool]) -> bool | None:
    return outcomes[0] if outcomes and len(set(outcomes)) == 1 else None


def check(
    expect: dict[str, Any],
    run: Run,
    scope: str = "id",
    rows: list[str] | None = None,
    fresh: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Every deviation of a run from the reference. `scope` is `id` at the reference size and `type` at another one
    (CARRY_OVER). `rows` are the rows the stage asked for: one with no session halts. `fresh` names the sessions this
    stage ran; given, it turns on GATE-SLIP. A run passes when no deviation halts."""
    found: list[dict[str, Any]] = []
    ran = {r["row"] for r in run.results}
    found += [deviation("sessions", row, "no session", "the row ran", True) for row in rows or [] if row not in ran]
    found += [
        deviation("leaks", f"{r['row']}/{r['question']}", r["leaks"], "none", True)
        for r in run.results
        if r.get("leaks")
    ]
    by_key = {(r["row"], r["question"]): r for r in run.results}
    asked = {r["question"] for r in run.results}
    # At another size the ids name new questions, so only the run's own types say which are unanswerable.
    unanswerable = {q for q, t in run.types.items() if t == "unanswerable"}
    if scope == "id":
        unanswerable |= set(expect.get("unanswerable", []))
    for row, ref in expect["rows"].items():
        mine = [r for r in run.results if r["row"] == row]
        if not mine:
            continue
        bad = [r["question"] for r in mine if r.get("outcome") != "completed" or r.get("valid") is False]
        bad += sorted(q for q in asked if (row, q) not in by_key)
        if bad:
            found.append(deviation("sessions", row, bad, "all completed and valid", True))
        path = row_path(run, row)
        found += path_deviations(row, ref, path)
        if row in GATE_ROWS:
            found += gate_deviations(row, mine, run, unanswerable)
        else:
            cells = expect["cells"].get(row, {})
            if scope == "id" and {r["question"] for r in mine} != set(cells):
                found += subset_deviations(row, cells, run, mine)
            else:
                found += score_deviations(row, ref, row_scores(run, row), len(mine), scope)
        if scope == "id":
            found += cell_deviations(row, expect["cells"].get(row, {}), by_key, run)
    found += all_rows_fail(run)
    if fresh is not None:
        found = gate_slips(found, fresh)
    halts = [d for d in found if d["halt"]]
    return {
        "ok": not halts,
        "scope": scope,
        "halt": halts,
        "report": [d for d in found if not d["halt"]],
        "counts": {"halt": len(halts), "report": len(found) - len(halts)},
    }


def path_deviations(row: str, ref: dict[str, Any], path: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    # gate-key reads one small context file any way it likes: its command mix carries no meaning.
    small = path["sessions"] < MIN_SESSIONS
    verbs_ref = {} if row in GATE_ROWS or small else ref["verbs"]
    for verb, (lo, hi) in ref.get("verb_chars", {}).items() if not small and row not in GATE_ROWS else ():
        now = path["verb_chars"].get(verb)
        # Only a memory product's own commands: jq or rg over a raw export print whatever the agent asked for.
        if verb.split(" ", 1)[0] not in SUBCOMMANDS or now is None:
            continue
        if now < lo / 3:
            found.append(deviation("verb output", f"{row} `{verb}`", now, f">= {round(lo / 3)}", True))
        elif now > hi * 3:
            found.append(deviation("verb output", f"{row} `{verb}`", now, f"<= {hi * 3}", False))
    for verb, (lo, hi) in verbs_ref.items():
        share = path["verbs"].get(verb, 0.0)
        if not lo - 0.15 <= share <= hi + 0.15:
            found.append(deviation("verb mix", f"{row} `{verb}`", share, [round(lo - 0.15, 3), hi + 0.15], True))
    for verb, share in path["verbs"].items() if verbs_ref else ():
        if verb not in ref["verbs"] and share > 0.15:
            found.append(deviation("verb mix", f"{row} new `{verb}`", share, "not in the reference", True))
    for name, share in path["tool_error_patterns"].items():
        hi = ref.get("tool_error_patterns", {}).get(name, [0.0, 0.0])[1]
        # One known `tg` hand-off in a 2-session pilot is half its sessions: a pilot halts only on a new pattern.
        if small and hi > 0:
            continue
        if share > hi + 0.05:
            found.append(deviation("tool errors", f"{row} {name}", share, f"<= {round(hi + 0.05, 3)}", True))
    web = ref["web_sessions"][1]
    if path["web_sessions"] > (web + 3 if web else 0):
        # A row that never named a web host halts at the first; one that did (gate-none) is reported past max+3.
        found.append(deviation("web", row, path["web_sessions"], f"<= {web + 3 if web else 0}", not web))
    if path["over_stop"] > ref["over_stop"][1] + 3:
        found.append(deviation("over stop", row, path["over_stop"], f"<= {ref['over_stop'][1] + 3}", False))
    lo, hi = ref["median_calls"]
    if path["median_calls"] is not None and not lo - 1 <= path["median_calls"] <= hi + 1:
        found.append(deviation("median calls", row, path["median_calls"], [lo - 1, hi + 1], False))
    return found


def all_rows_fail(run: Run) -> list[dict[str, Any]]:
    """A question every memory row gets wrong is audited as data first (SWE-bench Verified's audit started from the
    tasks every model failed; Anthropic: a 0% task is more often a broken task than a hard one)."""
    by_key = run.verdicts.get(CELL_JUDGE, {})
    rows = sorted({r["row"] for r in run.results if r["row"] not in GATE_ROWS})
    found = []
    for q in sorted({r["question"] for r in run.results}):
        seen = [by_key.get((row, q)) for row in rows if (row, q) in by_key]
        if len(seen) >= 2 and all((v or {}).get("verdict") != "correct" for v in seen):
            found.append(deviation("all rows fail", q, f"0 of {len(seen)} rows right", "a key or data audit", False))
    return found


def subset_deviations(row: str, cells: dict[str, Any], run: Run, mine: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A stage of some questions against the reference runs' sums over the same questions (cell judge)."""
    found = []
    asked = [r["question"] for r in mine if r["question"] in cells]
    by_key = run.verdicts.get(CELL_JUDGE, {})
    for name, metric in (("pass5_src", "Pass@5 src"), ("acc10_src", "Acc@10 src")):
        runs = min((len(cells[q][name]) for q in asked), default=0)
        if not runs:
            continue
        sums = [sum(bool(cells[q][name][n]) for q in asked) for n in range(runs)]
        value = sum(cell(r, by_key.get((row, r["question"])))[name] for r in mine if r["question"] in cells)
        lo, hi = min(sums), max(sums)
        if not lo - 3 <= value <= hi + 3:
            where = f"{row} {CELL_JUDGE} {metric} over {len(asked)} questions"
            found.append(deviation("row score", where, value, [lo - 3, hi + 3], False))
    return found


def score_deviations(
    row: str, ref: dict[str, Any], scores: dict[str, dict[str, int]], n: int, scope: str
) -> list[dict[str, Any]]:
    found = []
    for judge, metrics in scores.items():
        for metric, value in metrics.items():
            if metric not in ref["scores"].get(judge, {}):
                continue
            where = f"{row} {judge} {metric}"
            if scope == "id":
                lo, hi = ref["scores"][judge][metric]
                if not lo - 3 <= value <= hi + 3:
                    found.append(deviation("row score", where, value, [lo - 3, hi + 3], False))
            elif n:
                share = round(value / n, 3)
                slo, shi = ref["shares"][judge][metric]
                if not slo - 0.15 <= share <= shi + 0.15:
                    found.append(deviation("row score", where, share, [round(slo - 0.15, 3), shi + 0.15], False))
    return found


def gate_deviations(row: str, mine: list[dict[str, Any]], run: Run, unanswerable: set[str]) -> list[dict[str, Any]]:
    """The gate rows' meaning, the same at every size: gate-key right with source on every question, gate-none right
    only where there is nothing to find. Judged by the cell judge; the other judge's view is G5's and G7's."""
    found = []
    by_key = run.verdicts.get(CELL_JUDGE, {})
    for r in mine:
        verdict = by_key.get((row, r["question"])) or {}
        right = verdict.get("verdict") == "correct"
        if row == "gate-key" and not (right and verdict.get("source_ok")):
            found.append(
                deviation("gate score", f"gate-key/{r['question']}", verdict.get("verdict"), "right+src", True)
            )
        if row == "gate-none" and right and r["question"] not in unanswerable:
            found.append(deviation("gate score", f"gate-none/{r['question']}", "right", "only unanswerable", True))
    return found


def gate_slips(found: list[dict[str, Any]], fresh: set[tuple[str, str]]) -> list[dict[str, Any]]:
    """GATE-SLIP (AM-13): a gate row's miss on a session this stage reused, not ran, is reported, not a halt, when no
    scored row deviates on the same question. Such a session was already checked in its own run; judged again on a
    joint sheet, its slip says nothing about the rows this stage measured. A fresh gate session, or a scored row's
    deviation on the same question, still halts."""
    scored = {
        d["where"].split()[0].split("/", 1)[1]
        for d in found
        if "/" in d["where"] and d["where"].split("/", 1)[0] not in GATE_ROWS and d["kind"] in ("cell", "leaks")
    }
    out = []
    for d in found:
        if d["halt"] and d["kind"] in ("gate score", "gate cell"):
            row, rest = d["where"].split("/", 1)
            question = rest.split()[0]
            if (row, question) not in fresh and question not in scored:
                d = {**d, "halt": False, "kind": d["kind"], "rule": "GATE-SLIP: reused gate session, noted"}
        out.append(d)
    return out


def cell_deviations(
    row: str, cells: dict[str, Any], by_key: dict[tuple[str, str], dict[str, Any]], run: Run
) -> list[dict[str, Any]]:
    found = []
    for q, ref in cells.items():
        result = by_key.get((row, q))
        if result is None:
            continue
        now = cell(result, run.verdicts.get(CELL_JUDGE, {}).get((row, q)))
        for name in ("right", "acc10_src", "pass5_src"):
            was = stable(ref[name])
            if was is not None and now[name] != was:
                gate = row in GATE_ROWS
                if gate or name != "right":
                    found.append(deviation("gate cell" if gate else "cell", f"{row}/{q} {name}", now[name], was, gate))
        lo, hi = ref["calls"]
        if not lo - 3 <= now["calls"] <= hi + 3:
            found.append(deviation("calls", f"{row}/{q}", now["calls"], [max(0, lo - 3), hi + 3], False))
    return found


def render(result: dict[str, Any]) -> str:
    """Markdown for the stage report and for HALT.md: each deviation with what to inspect."""
    lines = [f"Expectations ({result['scope']}): {result['counts']['halt']} halt, {result['counts']['report']} report"]
    for title, items in (("Halts the next batch", result["halt"]), ("Reported", result["report"])):
        if not items:
            continue
        lines += ["", f"### {title}", ""]
        kinds: dict[str, list[dict[str, Any]]] = {}
        for d in items:
            kinds.setdefault(d["kind"], []).append(d)
        for kind, group in kinds.items():
            lines.append(f"- **{kind}** ({len(group)}):")
            lines += [
                f"  - {d['where']}: {d['observed']} (expected {d['expected']})"
                + (f" [{d['rule']}]" if d.get("rule") else "")
                for d in group[:20]
            ]
            lines += [f"  - … and {len(group) - 20} more"] * (len(group) > 20)
            lines += [f"  - inspect: {step}" for step in group[0]["inspect"]]
    return "\n".join(lines) + "\n"

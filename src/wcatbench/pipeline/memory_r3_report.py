"""memory-r3 scoring and the pre-registered tests (DESIGN 7.1, round config `preregistration`).

- Outcome per question and row: correct in at least 2 of 3 runs. A run is correct when both judges say "correct";
  "partial" is wrong; a split between the judges is settled by a third read, logged, and counts as unresolved
  (wrong) until one exists (HAR-14).
- Answerable and unanswerable questions are reported apart; "confidently wrong" on unanswerable is its own count
  (HAR-9). The tests use answerable questions only.
- Primary: exact McNemar (two-sided) wcat-b against the primary rival at alpha 0.10. Only if it rejects, the other
  rivals in a fixed list with Holm at family alpha 0.10. An arc-clustered sign-flip permutation test is reported
  beside each as a sensitivity check (at most 3 held-out questions per arc).
- Budgets are named for what they measure (HAR-5): "right within <= k calls" (the session's counted total) and
  "evidence seen by call k" (memory_r3_count).
- Rows are compared only on joint sheets: every compared row's answer on the same sheet per question and run.
"""

from __future__ import annotations

import json
import math
import random
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

Key = tuple[str, str]  # (row, question)
Verdicts = dict[str, dict[Key, dict[str, Any]]]  # judge -> (row, question) -> verdict
ALPHA = 0.10
RUNS_NEEDED = 2


def needed(runs: int) -> int:
    """2 of 3 runs (pre-registered); a one-run stage (pilot, dev) needs its one run."""
    return min(RUNS_NEEDED, runs)


def run_outcome(verdicts: Verdicts, key: Key, third: dict[Key, str] | None = None) -> bool | None:
    """True or False when the judges agree (or a third read settled a split), None for an unsettled split."""
    said = [(v.get(key) or {}).get("verdict") for v in verdicts.values()]
    if not said or any(s is None for s in said):
        return None
    right = [s == "correct" for s in said]
    settled = (third or {}).get(key)
    if len(set(said)) > 1 and settled is not None:
        return settled == "correct"
    if all(right) or not any(right):
        return all(right)
    return None


def splits(verdicts: Verdicts) -> list[Key]:
    """Every disagreement goes to a third reader, partial against wrong included: a partial can be read as right."""
    keys = set().union(*(set(v) for v in verdicts.values())) if verdicts else set()
    out = []
    for key in sorted(keys):
        said = {(v.get(key) or {}).get("verdict") for v in verdicts.values()}
        if len(said) > 1:
            out.append(key)
    return out


def outcomes(runs: list[Verdicts], thirds: list[dict[Key, str]] | None = None) -> dict[Key, bool]:
    """Correct in at least 2 of the runs (3 per pre-registration); an unsettled split counts as not correct."""
    thirds = thirds or [{} for _ in runs]
    keys = set().union(*(set(v) for run in runs for v in run.values()))
    least = needed(len(runs))
    return {
        key: sum(bool(run_outcome(run, key, third)) for run, third in zip(runs, thirds, strict=True)) >= least
        for key in keys
    }


def binom_cdf(k: int, n: int) -> float:
    return float(sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar on the discordant pairs (b: only the first row right, c: only the second)."""
    n = b + c
    return 1.0 if n == 0 else min(1.0, 2 * binom_cdf(min(b, c), n))


def holm(pvalues: dict[str, float], alpha: float = ALPHA) -> dict[str, bool]:
    """Holm step-down at family alpha: which hypotheses are rejected."""
    order = sorted(pvalues, key=lambda name: pvalues[name])
    out, going = {}, True
    for rank, name in enumerate(order):
        going = going and pvalues[name] <= alpha / (len(order) - rank)
        out[name] = going
    return out


def arc_permutation(
    first: dict[str, bool], second: dict[str, bool], arcs: dict[str, str], draws: int = 20000, seed: str = "r3"
) -> float:
    """Two-sided p of the difference in correct answers, flipping the sign of each arc's difference at once."""
    by_arc: dict[str, int] = defaultdict(int)
    for qid in first.keys() & second.keys():
        by_arc[arcs.get(qid, qid)] += int(first[qid]) - int(second[qid])
    diffs = [d for d in by_arc.values() if d]
    observed = abs(sum(diffs))
    if not diffs:
        return 1.0
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    hits = sum(abs(sum(d if rng.random() < 0.5 else -d for d in diffs)) >= observed for _ in range(draws))
    return (hits + 1) / (draws + 1)


def compare(
    primary: str, rivals: list[str], scored: dict[Key, bool], questions: Iterable[str], arcs: dict[str, str]
) -> dict[str, Any]:
    """The pre-registered sequence: wcat-b vs `rivals[0]` at alpha; only if it rejects, the rest with Holm."""
    asked = sorted(questions)
    rows: dict[str, dict[str, Any]] = {}
    for rival in rivals:
        mine = {q: scored.get((primary, q), False) for q in asked}
        theirs = {q: scored.get((rival, q), False) for q in asked}
        b = sum(mine[q] and not theirs[q] for q in asked)
        c = sum(theirs[q] and not mine[q] for q in asked)
        rows[rival] = {
            "n": len(asked),
            "right": [sum(mine.values()), sum(theirs.values())],
            "discordant": [b, c],
            "mcnemar_p": round(mcnemar(b, c), 5),
            "arc_permutation_p": round(arc_permutation(mine, theirs, arcs, seed=f"{primary}-{rival}"), 5),
        }
    first = rivals[0] if rivals else ""
    primary_rejects = bool(first) and rows[first]["mcnemar_p"] <= ALPHA
    rest = {r: rows[r]["mcnemar_p"] for r in rivals[1:]}
    rejected = holm(rest) if primary_rejects else dict.fromkeys(rest, False)
    for rival in rivals:
        rows[rival]["rejected"] = primary_rejects if rival == first else rejected[rival]
        rows[rival]["tested"] = rival == first or primary_rejects
    return {"primary": first, "alpha": ALPHA, "primary_rejects": primary_rejects, "rows": rows}


def confidently_wrong(runs: list[Verdicts]) -> dict[Key, bool]:
    """Both judges say "wrong" (a concrete invented value) in at least 2 runs."""
    keys = set().union(*(set(v) for run in runs for v in run.values()))
    least = needed(len(runs))
    return {
        key: sum(all((v.get(key) or {}).get("verdict") == "wrong" for v in run.values()) for run in runs) >= least
        for key in keys
    }


def split_scores(
    results: list[dict[str, Any]],
    scored: dict[Key, bool],
    answerable: set[str],
    rows: list[str],
    k: int = 5,
    wrong: dict[Key, bool] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per row: answerable right, unanswerable right and confidently wrong apart, right within <= k calls and the
    evidence seen by call k (from the first run's sessions)."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        mine = [r for r in results if r["row"] == row]
        asked = {r["question"] for r in mine}
        ans = asked & answerable
        una = asked - answerable
        r3 = {r["question"]: r.get("r3") or {} for r in mine}
        out[row] = {
            "answerable": {"n": len(ans), "right": sum(scored.get((row, q), False) for q in ans)},
            "unanswerable": {
                "n": len(una),
                "right": sum(scored.get((row, q), False) for q in una),
                "confidently_wrong": sum((wrong or {}).get((row, q), False) for q in una),
            },
            f"right_within_{k}_calls": sum(
                scored.get((row, q), False) and (r3.get(q, {}).get("counted", 99) <= k) for q in ans
            ),
            f"evidence_seen_by_call_{k}": sum((r3.get(q, {}).get("evidence_seen_at") or 99) <= k for q in ans),
        }
    return out


def stage_table(
    results: list[dict[str, Any]],
    scored: dict[Key, bool],
    answerable: set[str],
    rows: list[str],
    stored: dict[str, Any] | None,
    seen_field: str = "evidence_seen_at",
) -> dict[str, dict[str, Any]]:
    """Per row, the answerable questions at each nested stage, joined per question: in the store (SG-store's
    per-question list: the key's value, or its evidence records when no form of the value can be matched), then the
    evidence seen in the session's tool output at any call, then answered right. Questions off that path are
    counted apart (lead, 2026-12-05)."""
    out: dict[str, dict[str, Any]] = {}
    listing = (stored or {}).get("per_question") or {}
    for row in rows:
        asked = {r["question"] for r in results if r["row"] == row} & answerable
        seen = {r["question"] for r in results if r["row"] == row and (r.get("r3") or {}).get(seen_field)} & asked
        right = {q for q in asked if scored.get((row, q), False)}
        mine = listing.get(row) or {}
        stored_ = {q for q in asked if (mine.get(q) or {}).get("in_store")}
        out[row] = {
            "answerable": len(asked),
            "in_store": len(stored_),
            "in_store_by_records": sum(1 for q in stored_ if (mine.get(q) or {}).get("value") is None),
            "in_store_seen": len(stored_ & seen),
            "in_store_seen_right": len(stored_ & seen & right),
            "off_path": {
                "seen_not_in_store": len(seen - stored_),
                "right_not_in_store": len(right - stored_),
                "right_not_seen": len(right - seen),
            },
        }
    return out


def wilson(right: int, n: int, z: float = 1.959964) -> list[float]:
    """The Wilson 95% interval of a share."""
    if not n:
        return [0.0, 0.0]
    share = right / n
    centre = (share + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(share * (1 - share) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def intervals(
    scored: dict[Key, bool], questions: Iterable[str], rows: list[str], resamples: int = 10_000, seed: int = 20261205
) -> dict[str, Any]:
    """Per row the share right with its Wilson 95% interval; per pair of rows the paired difference on the same
    questions with a bootstrap 95% interval over questions (fixed seed), and how often only one of them was right.
    The gap and its interval are the result; no row is called "not significant" (owner, 2026-12-05). A question with
    no scored cell for a row (an invalid session, never judged) is left out of that row's n and of its pairs."""
    asked = sorted(questions)
    per_row: dict[str, dict[str, Any]] = {}
    for row in rows:
        mine = [q for q in asked if (row, q) in scored]
        right = sum(scored[(row, q)] for q in mine)
        per_row[row] = {
            "n": len(mine),
            "right": right,
            "share": round(right / len(mine), 4) if mine else 0.0,
            "wilson_95": wilson(right, len(mine)),
        }
    pairs = {}
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    for i, first in enumerate(rows):
        for second in rows[i + 1 :]:
            both = [q for q in asked if (first, q) in scored and (second, q) in scored]
            diffs = [int(scored[(first, q)]) - int(scored[(second, q)]) for q in both]
            means = (
                sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(resamples)) if diffs else []
            )
            pairs[f"{first} - {second}"] = {
                "n": len(both),
                "difference": round(sum(diffs) / len(diffs), 4) if diffs else 0.0,
                "bootstrap_95": [round(means[int(0.025 * resamples)], 4), round(means[int(0.975 * resamples) - 1], 4)]
                if means
                else [0.0, 0.0],
                f"only_{first}_right": diffs.count(1),
                f"only_{second}_right": diffs.count(-1),
                "resamples": resamples,
                "seed": seed,
            }
    return {"rows": per_row, "pairs": pairs}


def session_metrics(results: list[dict[str, Any]], rows: list[str]) -> dict[str, Any]:
    """Per session and per row (mean and median): wall time, memory calls (transcript count) and all tool calls,
    tokens, and what the memory calls returned and cost in time (owner, 2026-12-05)."""
    import statistics

    sessions: dict[str, dict[str, dict[str, float]]] = {}
    for r in results:
        if r["row"] not in rows:
            continue
        per_call = r.get("per_call") or []
        memory = [c for c in per_call if c.get("memory")]
        usage = r.get("usage") or {}
        sessions.setdefault(r["row"], {})[r["question"]] = {
            "wall_seconds": float(r.get("seconds") or 0),
            "memory_calls": float((r.get("r3") or {}).get("counted") or 0),
            "tool_calls": float(len(per_call)),
            "input_tokens": float(usage.get("input_tokens") or 0),
            "cached_input_tokens": float(usage.get("cache_read_tokens") or 0),
            "output_tokens": float(usage.get("output_tokens") or 0),
            "memory_chars": float(sum(int(c.get("chars") or 0) for c in memory)),
            "memory_seconds": round(sum(float(c.get("seconds") or 0) for c in memory), 3),
        }
        load = r.get("load")
        if load:
            sessions[r["row"]][r["question"]] |= {"load_start_1m": load["start"][0], "load_end_1m": load["end"][0]}
    rows_out = {}
    for row, by_question in sessions.items():
        # A session cached from before a metric existed (the load) leaves that metric out of the row's figures.
        names = [n for n in next(iter(by_question.values())) if all(n in s for s in by_question.values())]
        rows_out[row] = {
            name: {
                "mean": round(statistics.fmean(s[name] for s in by_question.values()), 2),
                "median": round(statistics.median(s[name] for s in by_question.values()), 2),
            }
            for name in names
        }
    return {"definitions": METRIC_DEFINITIONS, "rows": rows_out, "sessions": sessions}


METRIC_DEFINITIONS = {
    "tool_calls": "tool invocations the agent made (one per tool call in the transcript, any tool)",
    "memory_calls": "the counted memory total (memory_r3_count `counted`): each run of a memory program (rg, jq, "
    "grep, cat… as the shim saw it exec) inside the tool calls, so one shell call that runs `rg …; jq …` counts 2; "
    "a refused call counts 0; reads of the row's own guide files beyond 4 free count 1 each. It can exceed "
    "tool_calls. The budget of 10 is scored on it (CALLS-1)",
    "memory_chars": "characters returned by the tool calls that held a memory command",
    "memory_seconds": "seconds spent in those tool calls",
    "wall_seconds": "the whole session, start to answer",
    "input_tokens": "the model's input tokens over the session, cached ones included",
    "cached_input_tokens": "the part of input_tokens read from the prompt cache",
    "output_tokens": "the model's output tokens over the session",
    "load_start_1m": "the machine's 1-minute load average when the session started",
    "load_end_1m": "the same when it ended",
}


def joint_problems(maps: list[dict[str, dict[str, str]]], rows: list[str]) -> list[str]:
    """Every compared row must sit on the same sheet per question in every run (blind-map.json per run)."""
    problems = []
    for n, mapping in enumerate(maps, 1):
        for qid, letters in mapping.items():
            missing = set(rows) - set(letters.values())
            if missing:
                problems.append(f"run {n}, {qid}: {', '.join(sorted(missing))} not on the joint sheet")
    return problems


def third_reads(path: Path) -> dict[Key, str]:
    """`third-reads.jsonl` beside a run's verdicts: {row, question, verdict, reader, why}, one per settled split."""
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text().splitlines():
        if line.strip():
            item = json.loads(line)
            out[(item["row"], item["question"])] = item["verdict"]
    return out


def mean_correct(runs: list[Verdicts], thirds: list[dict[Key, str]] | None = None) -> dict[Key, float]:
    """The secondary metric (Miller): per question and row, the share of runs judged correct, beside the 2-of-3
    outcome. An unsettled split counts as not correct, as in `outcomes`."""
    thirds = thirds or [{} for _ in runs]
    keys = set().union(*(set(v) for run in runs for v in run.values()))
    return {
        key: sum(bool(run_outcome(run, key, third)) for run, third in zip(runs, thirds, strict=True)) / len(runs)
        for key in keys
    }


def reliability(means: dict[Key, float], rows: list[str], answerable: set[str]) -> dict[str, dict[str, Any]]:
    """IDEA-24, per row on answerable questions: the mean of per-question correctness, pass^k (right in every run)
    and the share of flaky questions (right in some runs, not all). Secondary, beside the 2-of-3 outcome."""
    out = {}
    for row in rows:
        values = [v for (r, q), v in means.items() if r == row and q in answerable]
        n = len(values)
        out[row] = {
            "n": n,
            "mean": round(sum(values) / n, 3) if n else None,
            "pass_all": round(sum(v == 1 for v in values) / n, 3) if n else None,
            "flaky": round(sum(0 < v < 1 for v in values) / n, 3) if n else None,
        }
    return out


def planted_pass(verdicts: Verdicts, planted: str = "planted-") -> dict[str, dict[str, int]]:
    """IDEA-28: each judge's verdicts on the planted wrong answers; every one must be not "correct"."""
    out = {}
    for judge, items in verdicts.items():
        mine = [v for (row, _q), v in items.items() if row.startswith(planted)]
        out[judge] = {"n": len(mine), "passed": sum(v.get("verdict") != "correct" for v in mine)}
    return out


def stale_given(verdicts: Verdicts, rows: list[str]) -> dict[str, dict[str, int]]:
    """IDEA-28: per row and judge, answers judged "stale" (an older value given as current), its own error column."""
    return {
        row: {
            judge: sum(r == row and v.get("verdict") == "stale" for (r, _q), v in items.items())
            for judge, items in verdicts.items()
        }
        for row in rows
    }


# r3-checks' `rank_bucket` per key (keys.json): the BM25 rank of the evidence for the final question at 1x.
OVERLAP_BUCKETS = ("1", "2-5", "6-30", "31+ or not found")


def by_overlap(
    scored: dict[Key, bool], buckets: dict[str, str | None], rows: list[str], answerable: set[str]
) -> dict[str, dict[str, dict[str, int]]]:
    """IDEA-25: per row, answerable accuracy by the question's `rank_bucket`: "1" means the question's own words find
    the evidence first. A question without a bucket is left out."""
    out: dict[str, dict[str, dict[str, int]]] = {}
    for row in rows:
        cells = {name: {"n": 0, "right": 0} for name in OVERLAP_BUCKETS}
        for qid in sorted(answerable & {q for q, b in buckets.items() if b in cells}):
            if (row, qid) in scored:
                cell = cells[str(buckets[qid])]
                cell["n"] += 1
                cell["right"] += int(scored[(row, qid)])
        out[row] = cells
    return out


def _summed(items: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items:
        for name, value in item.items():
            if isinstance(value, dict):
                out[name] = _summed([out.get(name) or {}, value])
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                out[name] = (out.get(name) or 0) + value
    return out


CANONICAL_RULE = (
    "one canonical verdict per session: its first completed judging, after third reads (the first pooled stage that "
    "judged it); a later blind re-judge of the same session (a joint sheet) only feeds judge_stability (lead, "
    "2026-12-05)"
)


def pooled(tables: list[dict[str, Any]], results: list[list[dict[str, Any]]], names: list[str]) -> dict[str, Any]:
    """One condition's judged stages as one table: scores, intervals and the paired bootstrap over every question,
    the stage table and the counts summed, the session metrics over every session. `results` holds each stage's
    sessions. A session judged in two stages counts once, from the first stage listed (CANONICAL_RULE); a row's
    counts come only from the stages that own it. A stage that owns no row is refused."""
    owner: dict[tuple[str, str], int] = {}
    stability: dict[str, dict[str, int]] = defaultdict(lambda: {"sessions": 0, "changed": 0})
    for i, table in enumerate(tables):
        for key, value in table["scored"].items():
            row, qid = key.split("|", 1)
            if (row, qid) not in owner:
                owner[(row, qid)] = i
                continue
            first = tables[owner[(row, qid)]]["scored"][key]
            stability[row]["sessions"] += 1
            stability[row]["changed"] += int(bool(first) != bool(value))
    owned = {i: {row for (row, _), j in owner.items() if j == i} for i in range(len(tables))}
    for i, name in enumerate(names):
        if not owned[i]:
            raise ValueError(f"{name} owns no session: every one was judged in an earlier pooled stage")
    scored = {key: bool(tables[i]["scored"][f"{key[0]}|{key[1]}"]) for key, i in owner.items()}
    rows = sorted({row for row, _ in scored})
    answerable = {q for table in tables for q in table["answerable"]}
    asked = {q for table in tables for q in table["questions"]}

    def by_row(name: str) -> dict[str, Any]:
        return {
            row: _summed([t[name][row] for i, t in enumerate(tables) if row in owned[i] and row in t.get(name, {})])
            for row in rows
        }

    sessions = [r for i, rs in enumerate(results) for r in rs if owner.get((r["row"], r["question"])) == i]
    return {
        "pooled_from": [
            {
                "stage": name,
                "label": t.get("label"),
                "keys": t.get("keys"),
                "mode": t.get("mode"),
                "owns": sorted(owned[i]),
            }
            for i, (name, t) in enumerate(zip(names, tables, strict=True))
        ],
        "canonical": CANONICAL_RULE,
        "judge_stability": {
            row: s | {"share_changed": round(s["changed"] / s["sessions"], 3)} for row, s in sorted(stability.items())
        },
        "answerable": sorted(answerable),
        "splits": by_row("splits"),
        "intervals": {
            "answerable": intervals(scored, answerable, rows),
            "all": intervals(scored, asked, rows),
        },
        "stage_table": by_row("stage_table"),
        "stage_table_strict": by_row("stage_table_strict"),
        "stale_given": by_row("stale_given"),
        "judge_splits": sum(int(t.get("judge_splits") or 0) for t in tables),
        "planted": _summed([t.get("planted") or {} for t in tables]),
        "metrics": session_metrics(sessions, rows),
    }


# The owner's judge check: 10 blind items from batch 1, graded by tools/grade-judges.py, each judge's agreement.

SAMPLE_SIZE = 10


def owner_sample(stages: list[Path], seed: str, size: int = SAMPLE_SIZE) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Items (question, key with its source, answer): every judge disagreement first, then both-right and both-wrong
    in turn up to `size` (owner, 2026-12-04). Returns the sheet for the owner (no row, no verdict) and the sealed
    key."""
    strata: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for stage in stages:
        sheets = {s["question"]: s for s in json.loads((stage / "sheets.json").read_text())}
        mapping = json.loads((stage / "blind-map.json").read_text())
        judged: dict[str, dict[tuple[str, str], str]] = {}
        for judge in ("claude", "gpt"):
            for path in sorted((stage / "verdicts" / judge).glob("*.json")):
                for v in json.loads(path.read_text()).get("verdicts", []):
                    judged.setdefault(judge, {})[(path.stem, v["letter"])] = v["verdict"]
        for qid, letters in mapping.items():
            for answer in sheets[qid]["answers"]:
                said = tuple(judged.get(j, {}).get((qid, answer["letter"]), "") for j in ("claude", "gpt"))
                row = letters[answer["letter"]]
                strata[(row, "|".join(said))].append(
                    {
                        "stage": stage.name,
                        "question": qid,
                        "letter": answer["letter"],
                        "row": row,
                        "verdicts": dict(zip(("claude", "gpt"), said, strict=True)),
                        "sheet": {
                            "asked": sheets[qid]["asked"],
                            "key": sheets[qid]["key"],
                            "source": "; ".join(
                                f"{s['kind']}, {' / '.join(s['dates'])}, {', '.join(s['who'])}"
                                for s in sheets[qid].get("key_sources", [])
                            ),
                            "answer": answer["text"],
                        },
                    }
                )
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    split: list[dict[str, Any]] = []
    right: list[dict[str, Any]] = []
    wrong: list[dict[str, Any]] = []
    for (_row, pair), items in sorted(strata.items()):
        correct = [s == "correct" for s in pair.split("|")]
        (right if all(correct) else wrong if not any(correct) else split).extend(items)
    for pool in (split, right, wrong):
        rng.shuffle(pool)
    drawn = split[:size]
    while len(drawn) < size and (right or wrong):
        for pool in (right, wrong):
            if pool and len(drawn) < size:
                drawn.append(pool.pop())
    rng.shuffle(drawn)
    sheet = [{"id": f"H{n:02d}", **item["sheet"]} for n, item in enumerate(drawn, 1)]
    key = {f"H{n:02d}": {k: v for k, v in item.items() if k != "sheet"} for n, item in enumerate(drawn, 1)}
    return sheet, key


def judge_agreement(key: dict[str, Any], grades: dict[str, str]) -> dict[str, Any]:
    """Each judge against the owner, as "x of n" on correct or not ("partial" is not correct, as scored). A small
    check, labelled so on the page: 10 items say whether a judge is far off, not how far."""
    graded = [i for i in sorted(key) if i in grades]
    out: dict[str, Any] = {"items": len(graded), "label": "a small check: the owner graded these items blind"}
    for judge in ("claude", "gpt"):
        agree = sum((grades[i] == "correct") == (key[i]["verdicts"][judge] == "correct") for i in graded)
        out[judge] = {"agree": agree, "text": f"{agree} of {len(graded)}"}
    return out

"""New rows judged together with a finished run's rows: one blind sheet per question with every row's answer, both
judges, as the joint run did (review MAJ-2). The finished rows' sessions are reused as they are; their verdicts come
from the new sheets, and every reused verdict that differs from the one the finished run recorded is listed, so a
change of score is never silent.
"""

from __future__ import annotations

import json
import random
import statistics
from pathlib import Path
from typing import Any

from wcatbench.pipeline import memory_r2_judge as judge
from wcatbench.pipeline import memory_r2_report as report

Verdicts = dict[str, dict[tuple[str, str], dict[str, Any]]]
COMPARED = ("verdict", "source_ok")


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def blind(
    bank: judge.Bank, results: list[dict[str, Any]], seed: str
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    sheets, mapping = [], {}
    for qid in dict.fromkeys(r["question"] for r in results):
        rows = [r for r in results if r["question"] == qid]
        rng.shuffle(rows)
        letters = [f"A{n:03d}" for n in range(1, len(rows) + 1)]
        mapping[qid] = {letter: r["row"] for letter, r in zip(letters, rows, strict=True)}
        sheets.append(bank.sheet(qid, [(letter, r["answer"]) for letter, r in zip(letters, rows, strict=True)]))
    return sheets, mapping


def unblind(raw: dict[str, list[dict[str, Any]]], mapping: dict[str, dict[str, str]]) -> Verdicts:
    return {
        name: {
            (mapping[v["question"]][v["letter"]], v["question"]): v
            for v in rows
            if v["letter"] in mapping.get(v["question"], {})
        }
        for name, rows in raw.items()
    }


def recorded(run: Path) -> Verdicts:
    """The verdicts a finished run wrote, by row and question."""
    mapping = json.loads((run / "blind-map.json").read_text())
    raw: dict[str, list[dict[str, Any]]] = {}
    for folder in sorted(p for p in (run / "verdicts").iterdir() if p.is_dir()):
        raw[folder.name] = [
            {"question": sheet.stem, **v}
            for sheet in sorted(folder.glob("*.json"))
            for v in json.loads(sheet.read_text()).get("verdicts", [])
        ]
    return unblind(raw, mapping)


def changed(old: Verdicts, new: Verdicts) -> list[dict[str, Any]]:
    out = []
    for name, by_key in old.items():
        for key, was in sorted(by_key.items()):
            now = new.get(name, {}).get(key)
            if now is None or any(was.get(f) != now.get(f) for f in COMPARED):
                before = {f: was.get(f) for f in COMPARED}
                after = {f: now.get(f) for f in COMPARED} if now else None
                out.append({"judge": name, "row": key[0], "question": key[1], "was": before, "now": after})
    return out


def by_type(
    results: list[dict[str, Any]], verdicts: Verdicts, types: dict[str, str], budget: int = 5
) -> dict[str, dict[str, dict[str, Any]]]:
    """Per row and question type: sessions, and right with a source within `budget` calls per judge."""
    table: dict[str, dict[str, dict[str, Any]]] = {}
    for r in results:
        cell = table.setdefault(r["row"], {}).setdefault(types.get(r["question"], "?"), {"n": 0})
        cell["n"] += 1
        for name, by_key in verdicts.items():
            ok = report.passes(r, by_key.get((r["row"], r["question"])), budget, False, True)
            cell[name] = cell.get(name, 0) + int(ok)
    return table


def joint(
    dataset: Path, base: Path, new: list[Path], into: Path, judges: tuple[str, ...] = ("claude", "gpt")
) -> dict[str, Any]:
    """Judge `base`'s sessions with the sessions in `new` on shared sheets; write it all to `into`."""
    into.mkdir(parents=True, exist_ok=True)
    bank = judge.Bank(dataset)
    reused = load(base / "results.jsonl")
    added = [r for path in new for r in load(path)]
    clash = {r["row"] for r in reused} & {r["row"] for r in added}
    if clash:
        raise ValueError(f"rows in both the finished run and the new sessions: {sorted(clash)}")
    results = reused + added
    sheets, mapping = blind(bank, results, f"joint-{into.name}")
    (into / "sheets.json").write_text(json.dumps(sheets, ensure_ascii=False, indent=1))
    (into / "blind-map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1))
    verdicts = unblind(judge.judge_all(sheets, into / "verdicts", judges), mapping)
    rows = list(dict.fromkeys(r["row"] for r in results))
    types = {q: str(bank.slot(q).get("type") or "") for q in mapping}
    tables = {
        "base": str(base),
        "new": [str(p) for p in new],
        "scores": report.scores(results, verdicts, rows),
        "behaviour": report.behaviour(results, rows),
        "by_type": by_type(results, verdicts, types),
        "changed": changed(recorded(base), verdicts),
    }
    (into / "results.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
    (into / "tables.json").write_text(json.dumps(tables, ensure_ascii=False, indent=1, default=str))
    return tables


def spread(values: list[float]) -> str:
    """Mean and min–max over runs, as the round's reports print them."""
    if not values:
        return "–"
    mean = statistics.mean(values)
    return f"{mean:.1f} ({min(values):g}–{max(values):g})"


def summary(runs: list[dict[str, Any]], judge_name: str) -> dict[str, dict[str, str]]:
    """Per row over several joint runs: each score's mean and range, for one judge."""
    rows = list(dict.fromkeys(row for run in runs for row in run["scores"]))
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        out[row] = {}
        for name in report.BUDGETS:
            for source in ("right", "right+source"):
                label = f"{judge_name} {name} {source}"
                out[row][f"{name} {source}"] = spread(
                    [run["scores"][row][label] for run in runs if row in run["scores"]]
                )
    return out

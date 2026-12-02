"""Where a round 2 number comes from: the harness commit, the counting code, the sessions and verdicts it was computed
from, and the keys. A report's tables carry this block; a check recomputes the tables and compares the hashes, and a
post's `<!-- numbers: <run> sha256:<12 hex> -->` stamp must name the tables it quotes as they are now.

Owner, 2026-12-02: a draft post quoted Pass@5 from a run the noise repeats had already put in context, and a recount
on render can change an old folder's numbers. A number is publishable only with a stamp that still matches.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import subprocess  # nosec B404
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline import memory_r2_calls, memory_r2_report
from wcatbench.pipeline.memory_r2_expect import load_verdicts, sha256_files
from wcatbench.pipeline.memory_r2_report import scores

REPO = Path(__file__).resolve().parents[3]
STAMP = re.compile(r"<!--\s*numbers:\s*(\S+)\s+sha256:([0-9a-f]{12})\s*-->")


def harness() -> dict[str, Any]:
    def git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603  # nosec B603
            ["/usr/bin/git", "-C", str(REPO), *args], capture_output=True, text=True, check=False
        )
        return done.stdout.strip()

    return {
        "harness_commit": git("rev-parse", "HEAD"),
        "harness_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "counting_sha256": counting_sha(),
    }


def counting_sha() -> str:
    """The code that turns a transcript into counted calls and a verdict into a pass: the counting module and the
    scoring rule only, so a reworded gate message does not mark every table stale."""
    digest = hashlib.sha256(Path(memory_r2_calls.__file__).read_bytes())
    digest.update(inspect.getsource(memory_r2_report.passes).encode())
    digest.update(json.dumps(memory_r2_report.BUDGETS, sort_keys=True).encode())
    return digest.hexdigest()


def bank_sha(dataset: Path) -> str:
    files = [dataset / "key.json", dataset / "questions.json"] + [archive.KEY_FIXES] * archive.KEY_FIXES.exists()
    return sha256_files([f for f in files if f.exists()])


def stamp(folder: Path, dataset: Path) -> dict[str, Any]:
    results = sha256_files([folder / "results.jsonl"])
    return {
        "run": f"{folder.parent.name}/{folder.name}",
        "results_sha256": results,
        "verdicts_sha256": sha256_files(list((folder / "verdicts").rglob("*.json"))),
        "bank_sha256": bank_sha(dataset),
        "written": datetime.now(UTC).isoformat(timespec="seconds"),
        **harness(),
    }


def tables_sha(folder: Path) -> str:
    return hashlib.sha256((folder / "tables.json").read_bytes()).hexdigest()


def check(folder: Path, dataset: Path | None = None) -> list[str]:
    """Problems that make a report's numbers stale or untraceable. Empty means the tables still follow from the
    sessions and verdicts in the folder."""
    problems = []
    tables = json.loads((folder / "tables.json").read_text())
    block = tables.get("provenance")
    if not block:
        problems.append("tables.json has no provenance block (written before 2026-12-02): hashes not checked")
    else:
        if block["results_sha256"] != sha256_files([folder / "results.jsonl"]):
            problems.append("results.jsonl changed after the tables were written")
        if block["verdicts_sha256"] != sha256_files(list((folder / "verdicts").rglob("*.json"))):
            problems.append("verdicts changed after the tables were written")
        if block.get("counting_sha256") != counting_sha():
            problems.append("the counting code changed since the tables were written: recount before quoting")
        if dataset and block.get("bank_sha256") != bank_sha(dataset):
            problems.append("the keys or their overlay changed since the tables were written: rejudge before quoting")
        if block.get("harness_dirty"):
            problems.append("the tables were written from a harness with uncommitted changes")
    results = [json.loads(line) for line in (folder / "results.jsonl").read_text().splitlines() if line.strip()]
    rows = list(dict.fromkeys(r["row"] for r in results))
    now = scores(results, load_verdicts(folder), rows)
    stored = tables.get("scores", {})
    for row in rows:
        for label, value in now[row].items():
            if stored.get(row, {}).get(label) != value:
                problems.append(f"{row} {label}: tables say {stored.get(row, {}).get(label)}, recomputed {value}")
    return problems


def check_doc(text: str, runs: Path) -> list[str]:
    """Each numbers stamp in a post or page must name a run folder whose tables still hash to the stamp."""
    stamps = STAMP.findall(text)
    if not stamps:
        return ["no `<!-- numbers: <run> sha256:<12 hex> -->` stamp: the numbers cannot be traced to a run"]
    problems = []
    for run, prefix in stamps:
        folder = runs / run
        if not (folder / "tables.json").exists():
            problems.append(f"{run}: no tables.json")
        elif not tables_sha(folder).startswith(prefix):
            problems.append(f"{run}: tables.json changed since the stamp ({prefix} vs {tables_sha(folder)[:12]})")
        else:
            problems += [f"{run}: {p}" for p in check(folder) if "no provenance block" not in p]
    return problems

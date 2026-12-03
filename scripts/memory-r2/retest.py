"""Retest one wcat version on the unseen sets (AM-21): uv run --frozen python -I scripts/memory-r2/retest.py 3.10.15

1. Pins the version: tools/wcat-<version> with the companion CLIs current on npm, and each size's store re-embedded
   from the 3.10.8 copy (as in AM-13). Both are done once per version.
2. Pauses the Hindsight runs (they compete for the CPU) and resumes them at the end.
3. Runs wcat-b in the family retest-<version>, 5 sessions at a time: the dev set (data/unseen, u01-u08) once per size,
   and set 2 (data/heldout-2, 8 questions at 1x, 16 at 10x) three times per size once that set is frozen. It never
   prints set 2's questions.
4. Prints wcat-b against mem0-b's sessions on the same questions and writes it to runs/RETEST-<version>.md.

A finished stage is not run again: a rerun with the same version only prints the table.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import statistics
import subprocess  # nosec B404
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path("/home/leemour/.cache/wcat-bench2")
WORKTREE = Path(__file__).resolve().parents[2]
STAGE = WORKTREE / "scripts" / "memory-r2" / "stage.py"
WATCH = WORKTREE / "scripts" / "memory-r2" / "watch.py"
TOOLS = ROOT / "tools"
SHIMS = TOOLS / "shim-retest"
DATA = ROOT / "data"
RUNS = ROOT / "runs"
LOGS = ROOT / "rivals" / "logs"
SIZES = ("1x", "10x")
COMPANIONS = ("tg-cli", "mail-cli", "files-cli", "whatsapp-cli", "max-cli")
SETS = {"dev": ("unseen", 1), "set2": ("heldout-2", 3)}
# mem0-b's sessions on the same questions, judged in their own stages.
MEM0 = {
    "dev": ("unseen", ["stage-2-unseen", "stage-2-unseen-run-1", "stage-2-unseen-run-2"]),
    "set2": ("heldout-2", ["stage-2-heldout-2", "stage-2-heldout-2-run-1", "stage-2-heldout-2-run-2"]),
}
HINDSIGHT_UNIT = "wcat-r2-hindsight-runs"
HINDSIGHT_SCRIPT = ROOT / "rivals" / "hindsight-runs.sh"
HINDSIGHT_PID = Path("/var/tmp/wcat-r2-rivals/stores/1x/hindsight/server.pid")  # noqa: S108  # nosec B108
AMENDMENT = "AM-21"


def log(text: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {text}", flush=True)


def run(argv: list[str], env: dict[str, str], out: Path, cwd: Path = WORKTREE) -> int:
    with out.open("a") as handle:
        return subprocess.run(argv, env=env, cwd=cwd, stdout=handle, stderr=subprocess.STDOUT, check=False).returncode  # noqa: S603  # nosec B603


def stage_cmd(*args: str) -> list[str]:
    return ["uv", "run", "--frozen", "python", "-I", str(STAGE), *args]


def install(version: str, env: dict[str, str]) -> dict[str, str]:
    prefix = TOOLS / f"wcat-{version}"
    manifest = prefix / "package.json"
    if not (prefix / "node_modules" / "@wirecat" / "wirecat" / "package.json").exists():
        prefix.mkdir(parents=True, exist_ok=True)
        deps = {"@wirecat/wirecat": version}
        for name in COMPANIONS:
            done = subprocess.run(  # noqa: S603  # nosec B603
                ["npm", "view", f"@wirecat/{name}", "version"],  # noqa: S607
                capture_output=True,
                text=True,
                check=True,
                env=env,
            )
            deps[f"@wirecat/{name}"] = done.stdout.strip()
        manifest.write_text(json.dumps({"name": "wcat-r2-tools", "private": True, "dependencies": deps}))
        log(f"installing {deps}")
        code = run(["pnpm", "install", "--ignore-workspace"], env, LOGS / f"retest-{version}-install.log", prefix)
        if code:
            raise SystemExit(f"pnpm install failed: {LOGS / f'retest-{version}-install.log'}")
    got = json.loads((prefix / "node_modules" / "@wirecat" / "wirecat" / "package.json").read_text())["version"]
    if got != version:
        raise SystemExit(f"{prefix} holds wcat {got}, not {version}")
    return dict(json.loads(manifest.read_text())["dependencies"])


def reembed(version: str, size: str, env: dict[str, str]) -> None:
    built = RUNS.parent / "stores" / size / f"wcat-{version}" / "store" / "built.json"
    if built.exists() and "reembedded" in json.loads(built.read_text()):
        return
    log(f"re-embedding the {size} store for {version}")
    out = LOGS / f"retest-{version}-reembed-{size}.log"
    if run(stage_cmd("reembed", "--dataset", str(DATA / size), "--size", size), env, out):
        raise SystemExit(f"reembed {size} failed: {out}")


def pause_hindsight() -> bool:
    active = subprocess.run(["systemctl", "--user", "is-active", "-q", HINDSIGHT_UNIT], check=False).returncode == 0  # noqa: S603, S607  # nosec
    if active:
        log("pausing the Hindsight runs")
        subprocess.run(["systemctl", "--user", "stop", HINDSIGHT_UNIT], check=False)  # noqa: S603, S607  # nosec
    if HINDSIGHT_PID.exists():
        # The server runs in its own session and outlives the stage; its pid file is ours (memory_r2_hindsight.start).
        with contextlib.suppress(ProcessLookupError):
            os.killpg(int(HINDSIGHT_PID.read_text()), 15)
        HINDSIGHT_PID.unlink()
    return active


def resume_hindsight(env: dict[str, str]) -> None:
    log("resuming the Hindsight runs")
    subprocess.run(["systemctl", "--user", "reset-failed", HINDSIGHT_UNIT], check=False)  # noqa: S603, S607  # nosec
    subprocess.run(  # noqa: S603  # nosec B603
        [  # noqa: S607
            "systemd-run",
            "--user",
            "--unit",
            HINDSIGHT_UNIT,
            f"--working-directory={WORKTREE}",
            f"--setenv=PATH={env['PATH']}",
            f"--setenv=HOME={env['HOME']}",
            "/bin/bash",
            str(HINDSIGHT_SCRIPT),
        ],
        check=False,
    )


def questions_of(folder: Path) -> list[str]:
    return [q["id"] for q in json.loads((folder / "questions.json").read_text())]


def copy_calibration(size: str, family: str, bank: str) -> bool:
    name = "calibration" if bank == "unseen" else f"calibration-{bank}"
    target = RUNS / size / family / name
    if target.exists():
        return True
    source = RUNS / size / bank / name
    if not (source / "result.json").exists():
        return False
    shutil.copytree(source, target)
    return True


def canary(size: str, family: str, env: dict[str, str]) -> None:
    if any(json.loads(p.read_text()).get("passed") for p in (RUNS / size / family).glob("canary*/canary.json")):
        return
    log(f"canary {size}")
    out = LOGS / f"{family}-canary-{size}.log"
    dataset = str(DATA / "unseen" / size)
    run(stage_cmd("canary", "--dataset", dataset, "--size", size, "--rows", "wcat-b", "--family", family), env, out)
    if "canary PASSED" not in out.read_text():
        raise SystemExit(f"canary {size} failed: {out}")


def stage(size: str, family: str, bank: str, ids: list[str], repeat: int, report: str, env: dict[str, str]) -> None:
    if (RUNS / size / family / report / "REPORT.md").exists():
        return
    log(f"{size} {report}: {len(ids)} questions")
    started = time.monotonic()
    out = LOGS / f"{family}-{report}-{size}.log"
    argv = [
        "uv",
        "run",
        "--frozen",
        "python",
        "-I",
        str(WATCH),
        "--idle-minutes",
        "20",
        "--max-minutes",
        "120",
        "--progress",
        str(RUNS / size / family),
        "--report",
        str(ROOT / "rivals" / f"STALLED-{family}-{size}.md"),
        "--",
        *stage_cmd(
            "stage",
            "--dataset",
            str(DATA / bank / size),
            "--size",
            size,
            "--rows",
            "wcat-b",
            "--family",
            family,
            "--stage",
            "2",
            "--questions",
            ",".join(ids),
            "--repeat",
            str(repeat),
            "--report",
            report,
            "--amendment",
            AMENDMENT,
        ),
    ]
    code = run(argv, env, out)
    log(f"{size} {report}: exit {code}, {round(time.monotonic() - started)} s")


def scores(report: Path, row: str) -> dict[str, tuple[int, int]] | None:
    """Pass@5 with source and Acc@10 with source per judge, big-output form, from a stage report."""
    if not report.exists():
        return None
    text = report.read_text()
    out = {}
    for judge in ("claude", "gpt"):
        found = re.search(rf"## Scores, judge {judge}, big-output form.*?\n(.*?)\n## ", text, re.S)
        line = next((x for x in (found.group(1) if found else "").splitlines() if x.startswith(f"| {row} |")), None)
        if line is None:
            return None
        cells = [c.strip() for c in line.strip("|").split("|")]
        out[judge] = (int(cells[3]), int(cells[7]))
    return out


def cell(values: list[int]) -> str:
    if not values:
        return "-"
    if len(values) == 1:
        return str(values[0])
    return f"{statistics.mean(values):.1f} ({min(values)}–{max(values)})"


def table(version: str, family: str) -> str:
    lines = [
        f"# Retest of wcat {version} (AM-21), {datetime.now(UTC).date()}",
        "",
        f"wcat-b {version} against mem0-b, and against wcat-b 3.10.11 where it ran, on the same questions. Counts of",
        "questions: the dev set has 8, set 2 has 8 at 1x and 16 at 10x.",
        "Pass@5 with source, big-output form, then Acc@10 with source; mean (min–max) over runs. The other rows are",
        "their own sessions, judged on their own sheets. Runs: this version / mem0-b / 3.10.11.",
        "",
        "| Set | Size | Judge | Pass@5 | mem0-b | 3.10.11 | Acc@10 | mem0-b | 3.10.11 | runs |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, (_bank, runs) in SETS.items():
        mem_bank, mem_reports = MEM0[name]
        for size in SIZES:
            mine = [RUNS / size / family / f"{name}-run-{n}" / "REPORT.md" for n in range(1, runs + 1)]
            ours = [s for s in (scores(p, "wcat-b") for p in mine) if s]
            mem = [RUNS / size / mem_bank / r / "REPORT.md" for r in mem_reports]
            theirs = [s for s in (scores(p, "mem0-b") for p in mem) if s]
            old = [s for s in (scores(p, "wcat-b") for p in mem) if s]
            for judge in ("claude", "gpt"):
                cells = [cell([s[judge][k] for s in group]) for k in (0, 1) for group in (ours, theirs, old)]
                lines.append(
                    f"| {name} | {size} | {judge} | {' | '.join(cells)} | {len(ours)} / {len(theirs)} / {len(old)} |"
                )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", help="the npm version of @wirecat/wirecat, e.g. 3.10.15")
    parser.add_argument("--only-table", action="store_true", help="print the table of finished stages, run nothing")
    args = parser.parse_args()
    version, family = args.version, f"retest-{args.version}"
    if args.only_table:
        print(table(version, family))
        return 0
    LOGS.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "WCATBENCH_R2_WCAT_VERSION": version, "WCATBENCH_R2_SHIMS": str(SHIMS)}
    started = time.monotonic()
    paused = pause_hindsight()
    try:
        log(f"wcat {version}: {install(version, env)}")
        for size in SIZES:
            reembed(version, size, env)
        for size in SIZES:
            (RUNS / size / family).mkdir(parents=True, exist_ok=True)
            canary(size, family, env)
            for name, (bank, runs) in SETS.items():
                folder = DATA / bank / size
                if not (folder / "FROZEN.sha256").exists():
                    log(f"{name} {size}: not frozen yet, skipped")
                    continue
                if not copy_calibration(size, family, bank):
                    log(f"{name} {size}: no judge calibration for {bank} yet, skipped")
                    continue
                for n in range(runs):
                    stage(size, family, bank, questions_of(folder), n, f"{name}-run-{n + 1}", env)
    finally:
        if paused:
            resume_hindsight(env)
    text = table(version, family)
    out = RUNS / f"RETEST-{version}.md"
    out.write_text(text)
    print(text)
    log(f"done in {round((time.monotonic() - started) / 60, 1)} min; {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

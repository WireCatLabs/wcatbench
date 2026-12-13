"""Run the provider-tier round's stages, one lane per provider, lanes side by side.

Each lane runs its cells' stages one after another with its own width (sessions at once); the widths add up to at
most 4 (owner, 2026-12-13). A stage is `round.py stage --no-judge` for one cell, one run and one question set, so the
joint judging (joint.py) puts every cell's answers on one sheet. A finished stage is skipped on restart (round.py
reuses finished sessions). A stage that exits non-zero stops its lane only; a quota refusal backs off inside the stage.

  python -I scripts/provider-tier/lanes.py --plan <plan.json> --phase pilot|stage5|full [--lanes claude,codex]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path

ROUND = Path(__file__).resolve().parents[1] / "memory-r3" / "round.py"
LOG = Path(os.environ["WCATBENCH_R3_RUNS"]) / "lanes"
SHIMS = os.environ["WCATBENCH_R3_SHIMS"]


def available_gb() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def free_home_gb() -> float:
    return shutil.disk_usage("/home").free / 1024**3


def stage_argv(cell: dict, name: str, set_: str, questions: list[str], keys: str, judge: bool) -> list[str]:
    argv = [
        sys.executable,
        "-I",
        str(ROUND),
        "stage",
        "--size",
        "1x",
        "--set",
        set_,
        "--rows",
        cell.get("row", "wcat-b"),
        "--questions",
        ",".join(questions),
        "--name",
        name,
        "--prompt",
        "b",
        "--judge-mode",
        "value",
        "--agent",
        cell["agent"],
        "--agent-model",
        cell["model"],
        "--label",
        f"provider-tier {name}: {cell['agent']} {cell['model']} effort {cell.get('effort') or 'default'}",
    ]
    if cell.get("effort"):
        argv += ["--effort", cell["effort"]]
    if keys:
        argv += ["--keys", keys]
    if not judge:
        argv.append("--no-judge")
    return argv


def jobs(plan: dict, phase: str, lane: str) -> list[tuple[str, list[str]]]:
    out = []
    cells = {n: c for n, c in plan["cells"].items() if c["lane"] == lane}
    if phase == "pilot":
        for name, cell in cells.items():
            out.append((f"dev/{name}-pilot", stage_argv(cell, f"{name}-pilot", "dev", plan["pilot"], "", True)))
        return out
    runs = ["1"] if phase == "stage5" else ["1", "2"]
    for run in runs:
        for name, cell in cells.items():
            if cell.get("runs") and run not in cell["runs"]:
                continue
            for set_, spec in plan["sets"].items():
                questions = spec["questions"]
                if phase == "stage5":
                    questions = [q for q in questions if q in plan["stage5"]]
                if not questions:
                    continue
                # Stage 5 is the first questions of run 1 under run 1's own name: the full run reuses them.
                stage = f"{name}-r{run}"
                out.append((f"{set_}/{stage}", stage_argv(cell, stage, set_, questions, spec.get("keys", ""), False)))
    return out


def lane_run(lane: str, width: int, items: list[tuple[str, list[str]]], halt: threading.Event) -> None:
    # Each lane writes its own shims: a stage rewrites them at its start, while another lane's sessions run.
    shims = f"{SHIMS}-{lane}"
    env = dict(os.environ, WCATBENCH_R3_WORKERS=str(width), WCATBENCH_R3_SHIMS=shims)
    LOG.mkdir(parents=True, exist_ok=True)
    for label, argv in items:
        if halt.is_set():
            return
        while available_gb() < 6 or free_home_gb() < 2.5:
            print(f"[{lane}] waiting: {available_gb():.1f} GB memory, {free_home_gb():.1f} GB disk", flush=True)
            time.sleep(60)
        log = LOG / f"{label.replace('/', '__')}.log"
        started = time.monotonic()
        with log.open("a") as handle:
            done = subprocess.run(argv, env=env, stdout=handle, stderr=subprocess.STDOUT, check=False)  # noqa: S603  # nosec B603
        print(f"[{lane}] {label} exit {done.returncode} in {time.monotonic() - started:.0f}s ({log})", flush=True)
        if done.returncode != 0:
            print(f"[{lane}] STOPPED at {label}", flush=True)
            return


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--phase", choices=("pilot", "stage5", "full"), required=True)
    parser.add_argument("--lanes", default="")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    lanes = args.lanes.split(",") if args.lanes else list(plan["lanes"])
    if sum(plan["lanes"][lane] for lane in lanes) > 4:
        raise SystemExit("lane widths add up to more than 4 sessions at a time")
    halt = threading.Event()
    threads = []
    for lane in lanes:
        items = jobs(plan, args.phase, lane)
        print(f"[{lane}] {len(items)} stages, width {plan['lanes'][lane]}", flush=True)
        thread = threading.Thread(target=lane_run, args=(lane, plan["lanes"][lane], items, halt))
        thread.start()
        threads.append(thread)
        # Stages that start at the same moment race on the shared shim and wrapper files (memory-r3 darm.sh).
        time.sleep(20)
    for thread in threads:
        thread.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())

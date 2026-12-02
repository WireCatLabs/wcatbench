"""Run a long round 2 step (data write, store build, stage) and stop it when it stops making progress.

  uv run python -I scripts/memory-r2/watch.py --idle-minutes 15 --progress <run folder> --report <dir>/STALLED.md \
      -- uv run python -I scripts/memory-r2/stage.py stage --dataset <dir> --size 1x --stage 3 --questions ...

Relative paths (--progress, --report, --halt) are under the round root (WCATBENCH_R2_ROOT), where the stage reads
runs/<size>/HALT.md. Progress is a new output line or a changed file under a --progress path. The default 15 minutes
is above the longest model stall seen at 1x (430 s for one session that then finished) and under the 20-minute
session timeout. Exit code: the step's own, or 124 when the watchdog stopped it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from wcatbench.core.watchdog import STALLED, watch
from wcatbench.pipeline.memory_r2 import ROOT


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--idle-minutes", type=float, default=15.0)
    parser.add_argument("--progress", action="append", default=[])
    parser.add_argument("--report", default="STALLED.md")
    parser.add_argument("--max-minutes", type=float, default=0.0, help="a total budget, e.g. twice the expected time")
    parser.add_argument(
        "--halt", default="", help="also copy the report here (runs/<size>/HALT.md stops the next stage)"
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command after --")
    report, halt = (ROOT / p if p and not Path(p).is_absolute() else Path(p) for p in (args.report, args.halt))
    status = watch(
        command,
        args.idle_minutes * 60,
        [ROOT / p if not Path(p).is_absolute() else Path(p) for p in args.progress],
        report,
        max_seconds=args.max_minutes * 60,
    )
    if status == STALLED and args.halt:
        halt.write_text(report.read_text())
    return status


if __name__ == "__main__":
    sys.exit(main())

"""Find verdicts judged before their final answer (2026-12-06). Before the sheet hash, judge_all kept a verdict file
by its existence only, so a session run again after a gateway failure kept the verdict of its empty first answer.
For every stage under the runs folder, list each judge's verdict file older than the end time of any row's final
session for that question. Ids and times only; exit 1 when any is found.
Usage: stale_verdict_audit.py [runs folder, default runs/v3/1x of the benchmark cache]"""

import json
import sys
from datetime import datetime
from pathlib import Path

RUNS = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".cache/wcat-bench2/runs/v3/1x"


def stamp(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%H:%M:%S")


def stale(stage: Path) -> list[str]:
    found = []
    trials = stage / "sessions" / "trials"
    for judge in sorted(p for p in (stage / "verdicts").iterdir() if p.is_dir()):
        for verdict in judge.glob("q*.json"):
            # The session's own end time, not the file's: later stage runs rewrite result.json without a new answer.
            for result in trials.glob(f"*/{verdict.stem}/result.json"):
                finished = json.loads(result.read_text()).get("finished")
                if finished and datetime.fromisoformat(finished).timestamp() > verdict.stat().st_mtime:
                    ended = datetime.fromisoformat(finished).astimezone().strftime("%H:%M:%S")
                    row = result.parent.parent.name
                    found.append(f"{judge.name}:{verdict.stem} verdict {stamp(verdict)} < answer {ended} ({row})")
    return sorted(found)


def main() -> int:
    total = checked = 0
    stages = [p for p in RUNS.glob("*/*") if (p / "verdicts").is_dir() and (p / "sessions" / "trials").is_dir()]
    for stage in sorted(stages):
        checked += 1
        found = stale(stage)
        if found:
            total += len(found)
            print(f"{stage.relative_to(RUNS)}: {len(found)} stale")
            for line in found:
                print("   ", line)
    print(f"stages checked {checked}; stale verdict files {total}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())

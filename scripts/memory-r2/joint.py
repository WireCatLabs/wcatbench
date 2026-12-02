"""Judge new rows' sessions together with a finished run's rows (memory_r2_joint).

  uv run python -I scripts/memory-r2/joint.py --dataset <dir> --base runs/1x/full31-run-1 \
      --new runs/1x/rivals-2/stage-2/results.jsonl --into runs/1x/rivals-2/joint-run-1

Paths are under <ROOT> unless absolute. A restart skips the verdicts already written.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from wcatbench.pipeline import memory_r2_joint as joint
from wcatbench.pipeline.memory_r2 import ROOT


def under_root(path: str) -> Path:
    return Path(path) if Path(path).is_absolute() else ROOT / path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument(
        "--base", required=True, help="a finished run's folder: results.jsonl, verdicts/, blind-map.json"
    )
    parser.add_argument("--new", required=True, help="comma-separated results.jsonl files of the new rows")
    parser.add_argument("--into", required=True)
    args = parser.parse_args()
    into = under_root(args.into)
    tables = joint.joint(Path(args.dataset), under_root(args.base), [under_root(p) for p in args.new.split(",")], into)
    print(json.dumps({"scores": tables["scores"], "changed": len(tables["changed"])}, ensure_ascii=False, indent=1))
    print("joint run written to", into)
    return 0


if __name__ == "__main__":
    sys.exit(main())

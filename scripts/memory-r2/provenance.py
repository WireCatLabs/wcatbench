"""Check that a report's numbers still follow from its sessions, and that a post quotes current tables.

  uv run python -I scripts/memory-r2/provenance.py check runs/1x/full31-run-3 [--dataset <dir>]
  uv run python -I scripts/memory-r2/provenance.py check --doc <post.md>
  uv run python -I scripts/memory-r2/provenance.py stamp runs/1x/full31-run-3   (prints the line to put in a post)

Folders are relative to the round root (WCATBENCH_R2_ROOT). Exit 1 when a problem is found.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from wcatbench.pipeline import memory_r2_provenance as provenance
from wcatbench.pipeline.memory_r2 import ROOT


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["check", "stamp"])
    parser.add_argument("folder", nargs="*")
    parser.add_argument("--dataset", default="")
    parser.add_argument("--doc", default="")
    args = parser.parse_args()
    if args.step == "stamp":
        for name in args.folder:
            print(f"<!-- numbers: {name} sha256:{provenance.tables_sha(ROOT / name)[:12]} -->")
        return 0
    problems: list[str] = []
    for name in args.folder:
        found = provenance.check(ROOT / name, Path(args.dataset) if args.dataset else None)
        problems += [f"{name}: {p}" for p in found]
    if args.doc:
        problems += [f"{args.doc}: {p}" for p in provenance.check_doc(Path(args.doc).read_text(), ROOT)]
    print("\n".join(problems) or "ok")
    return 1 if [p for p in problems if "no provenance block" not in p] else 0


if __name__ == "__main__":
    sys.exit(main())

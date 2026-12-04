"""`python -m wcatbench.datasets.memory_r3.export --size 1x [--pilot] [--data DIR] [--check]`: G7, then I1, T1, T2
and N6 when `--check` is given."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from wcatbench.datasets.memory_r3 import ingest
from wcatbench.datasets.memory_r3.export import build

DATA = Path("/home/leemour/.cache/wcat-bench2/data/v3")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memory_r3.export")
    parser.add_argument("--size", choices=["1x", "10x"], required=True)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--check", action="store_true", help="run I1, T1, T2 and N6 after the export")
    args = parser.parse_args(argv)
    data = args.data / "pilot" if args.pilot else args.data
    summary = build(data, args.size)
    print(json.dumps(summary))  # noqa: T201
    if not args.check:
        return 0
    results = ingest.run_all(data, args.size)
    print(json.dumps({k: {"pass": v["pass"], "value": v["value"], "n": v["n"]} for k, v in results.items()}))  # noqa: T201
    return 0 if all(v["pass"] for v in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

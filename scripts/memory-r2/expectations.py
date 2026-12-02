"""Reference expectations for round 2 (gate G10): derive them from reviewed runs, check a run against them.

  uv run python -I scripts/memory-r2/expectations.py derive --dataset <dir> \
      --run runs/1x/full31-run-1=runs/1x --run runs/1x/full31-run-2=runs/1x/repeat-1 ... \
      --out configs/rounds/memory-r2-expectations-1x.json
  uv run python -I scripts/memory-r2/expectations.py check --dataset <dir> --run <report folder>[=<trial root>] \
      [--expect configs/rounds/memory-r2-expectations-1x.json] [--scope id|type]
  uv run python -I scripts/memory-r2/expectations.py loo --dataset <dir> --run ... (derive from all but one, check it)

A run is a report folder (results.jsonl, blind-map.json, verdicts/), optionally `=<trial root>` for results written
before each result named its trial. Paths are relative to the round root (WCATBENCH_R2_ROOT). Exit 0 when no deviation
halts, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from wcatbench.pipeline import memory_r2_expect as expect
from wcatbench.pipeline import memory_r2_provenance as provenance
from wcatbench.pipeline.memory_r2 import ROOT
from wcatbench.pipeline.memory_r2_judge import Bank

DEFAULT = Path(__file__).resolve().parents[2] / "configs" / "rounds" / "memory-r2-expectations-1x.json"


def runs_of(specs: list[str], dataset: Path) -> list[expect.Run]:
    bank = Bank(dataset)
    types = {q: str(bank.slot(q).get("type") or "") for q in bank.questions}
    out = []
    for spec in specs:
        folder, _, trials = spec.partition("=")
        out.append(expect.load_run(ROOT / folder, [ROOT / trials] if trials else None, types))
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["derive", "check", "loo"])
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--run", action="append", default=[])
    parser.add_argument("--expect", default=str(DEFAULT))
    parser.add_argument("--out", default="")
    parser.add_argument("--scope", choices=["id", "type"], default="id")
    args = parser.parse_args()
    runs = runs_of(args.run, Path(args.dataset))
    if args.step == "derive":
        meta = {"size": Path(args.dataset).name, **provenance.harness()}
        meta["bank_sha256"] = provenance.bank_sha(Path(args.dataset))
        Path(args.out or args.expect).write_text(
            json.dumps(expect.derive(runs, meta), ensure_ascii=False, indent=1) + "\n"
        )
        print(args.out or args.expect)
        return 0
    if args.step == "loo":
        failed = 0
        for n, held in enumerate(runs):
            reference = expect.derive(runs[:n] + runs[n + 1 :])
            result = expect.check(reference, held, args.scope)
            failed += not result["ok"]
            print(f"## {held.name} against the other {len(runs) - 1}\n")
            print(expect.render(result))
        return 1 if failed else 0
    reference = json.loads(Path(args.expect).read_text())
    status = 0
    for run in runs:
        result = expect.check(reference, run, args.scope)
        print(f"## {run.name}\n")
        print(expect.render(result))
        status |= not result["ok"]
    return status


if __name__ == "__main__":
    sys.exit(main())

"""uv run python -m wcatbench.datasets.memory_r3 <step> [--size 1x|10x] [--pilot]

Steps: names (name pool), world (G1), validate, specs (G2), ledger (G3, runs Q1), wording (G4), templates (G5),
write (G6), assemble, measure (PL-8 concurrency waves). Every step stops when /home has under 3 GB free.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from wcatbench.datasets.memory_r3 import DATA, SEED, disk_ok, usage


def main(argv: list[str] | None = None) -> int:
    # DEBT-5: world/ and the G4 hints name the keys as plainly as sealed/ does, so nothing the generator writes is
    # readable by other users.
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="memory_r3")
    parser.add_argument(
        "step",
        choices=[
            "names",
            "world",
            "validate",
            "specs",
            "ledger",
            "wording",
            "templates",
            "write",
            "assemble",
            "measure",
            "pregate",
            "addbg",
            "fixups",
        ],
    )
    parser.add_argument(
        "--added", nargs="?", const="g8-r17", default="", help="write: only units with this addbg tag (wave)"
    )
    parser.add_argument("--needs", default="{}", help='addbg: JSON units per group or topic, {"transcript": 35}')
    parser.add_argument("--share-ratio", type=float, default=1.3, help="pregate: max group share / overall share")
    parser.add_argument("--form-ratio", type=float, default=1.3, help="pregate: max evidence / background form rate")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--size", default="1x", choices=["1x", "10x"])
    parser.add_argument("--pilot", action="store_true", help="only the pilot selection; output under DATA/pilot/")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--claude-model", default="sonnet")
    parser.add_argument("--codex-model", default="gpt-5.6-terra")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--codex-workers", type=int, default=12)
    parser.add_argument("--claude-workers", type=int, default=6)
    parser.add_argument("--waves", default="8,12,20", help="measure: concurrency per wave")
    args = parser.parse_args(argv)
    if not disk_ok():
        print("stopped: /home has under 3 GB free")  # noqa: T201
        return 3
    ledger = usage.ledger(args.data / "usage.csv")
    world_dir = args.data / "world"
    out_root = args.data / "pilot" if args.pilot else args.data
    if args.step == "names":
        from wcatbench.datasets.memory_r3 import names

        pool = names.build()
        print(f"first {len(pool['first'])}, last {len(pool['last'])}: {names.NAMES}")  # noqa: T201
        return 0
    if args.step == "addbg":
        from wcatbench.datasets.memory_r3 import addbg

        needs = json.loads(args.needs)
        step = addbg.wave2 if needs.pop("wave", 1) == 2 else addbg.plan
        print(json.dumps(step(args.data, needs, args.seed), indent=2))  # noqa: T201
        return 0
    if args.step == "fixups":
        from wcatbench.datasets.memory_r3 import fixups

        mix = fixups.script_mix(args.data, args.seed)
        caps = fixups.cap_counts(args.data, args.data / "written" / "batches", args.seed)
        a1 = {"tags": fixups.a1_tags(args.data), "not_key": fixups.not_key(args.data)}
        print(json.dumps({"script_mix": mix, "a4": caps, "a1": a1}, indent=2))  # noqa: T201
        return 0
    if args.step == "pregate":
        from wcatbench.datasets.memory_r3 import pregate

        gate = pregate.run(args.data, args.size, args.share_ratio, args.form_ratio)
        out = args.data / "checks" / args.size
        out.mkdir(parents=True, exist_ok=True)
        (out / "pregate.json").write_text(json.dumps(gate, indent=2))
        print("\n".join(gate["problems"]) or "pregate pass")  # noqa: T201
        return 0 if gate["pass"] else 1
    if args.step in ("world", "validate"):
        from wcatbench.datasets.memory_r3 import world

        if args.step == "world":
            world.plan(world_dir, args.claude_model, ledger, args.seed)
        result = world.validate(world.load(world_dir))
        (world_dir / "validate.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result["counts"]))  # noqa: T201
        print("\n".join(result["problems"]) or "world valid")  # noqa: T201
        return 1 if result["problems"] else 0
    from wcatbench.datasets.memory_r3 import ledger as facts
    from wcatbench.datasets.memory_r3 import specs, write

    if args.step == "specs":
        summary = specs.build(world_dir, args.data, args.seed)
    elif args.step == "ledger":
        summary = facts.build(world_dir, args.data, args.seed)
        print(json.dumps(summary, indent=2))  # noqa: T201
        return 0 if summary["q1"]["pass"] else 1
    elif args.step == "measure":
        summary = write.measure(args, ledger)
    else:
        summary = write.step(args.step, args, ledger, out_root)
    print(json.dumps(summary, indent=2))  # noqa: T201
    return 0 if summary.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())

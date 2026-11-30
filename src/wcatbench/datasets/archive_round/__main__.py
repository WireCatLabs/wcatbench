"""uv run python -m wcatbench.datasets.archive_round <step> …: probe, plan, specs, write, export, sample."""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404
import sys
from pathlib import Path

from wcatbench.datasets.archive_round import SEED, llm, world

DATA = Path("/home/leemour/.cache/wcat-bench2/data")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="archive_round")
    parser.add_argument("step", choices=["probe", "plan", "validate", "specs", "rebuild", "write", "export", "sample"])
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--size", default="1x")
    parser.add_argument("--family", default="", help="write: only this batch family, most planted first")
    parser.add_argument("--kinds", default="message,mail", help="rebuild: the record kinds to redraw")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--tool", choices=["claude", "codex"], default="codex")
    parser.add_argument("--claude-model", default="sonnet")
    parser.add_argument("--codex-model", default="gpt-5.6-terra")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--writer", choices=["codex", "claude"], default="codex", help="one writer for a whole size")
    parser.add_argument("--limit", type=int, default=0, help="write at most this many batches (a pilot)")
    args = parser.parse_args(argv)
    ledger = llm.Ledger(args.data / "usage.csv")
    world_dir = args.data / "world"
    size_dir = args.data / args.size
    if args.step == "probe":
        model = args.claude_model if args.tool == "claude" else args.codex_model
        reply = llm.probe(args.tool, model, ledger)
        email = subprocess.run(["git", "config", "user.email"], capture_output=True, text=True, check=False)  # noqa: S607  # nosec
        own = email.stdout.strip().lower()
        if own and (own in reply.lower() or own.split("@")[0] in reply.lower()):
            print("email seen in the reply: yes; reply not saved or printed")  # noqa: T201
            return 1
        (args.data / "probes").mkdir(parents=True, exist_ok=True)
        (args.data / "probes" / f"{args.tool}.txt").write_text(reply + "\n")
        print("email seen in the reply: no\n" + reply)  # noqa: T201
        return 0
    if args.step == "plan":
        world.plan(world_dir, args.claude_model, ledger)
        args.step = "validate"
    if args.step == "validate":
        problems = world.validate(*world.load(world_dir))
        (world_dir / "validate.json").write_text(json.dumps(problems, ensure_ascii=False, indent=1))
        print("\n".join(problems) or "plan valid")  # noqa: T201
        return 1 if problems else 0
    from wcatbench.datasets.archive_round import export, specs, write

    if args.step == "specs":
        specs.build(world_dir, size_dir, args.size, args.seed)
    elif args.step == "rebuild":
        specs.rebuild(world_dir, size_dir, args.size, args.seed, set(args.kinds.split(",")))
    elif args.step == "write":
        model = args.claude_model if args.writer == "claude" else args.codex_model
        return write.run(size_dir, model, args.effort, args.workers, args.limit, ledger, args.writer, args.family)
    elif args.step == "export":
        export.build(world_dir, size_dir, args.size, args.seed)
    elif args.step == "sample":
        export.blind_sample(size_dir, args.seed)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""uv run python -m wcatbench.datasets.archive_round <step> …: probe, plan, specs, ledger, write, export, questions,
sample. Keys are picked between export and questions by scripts/memory-r2/pick_keys.py (design 14)."""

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
    parser.add_argument(
        "step", choices=["probe", "plan", "validate", "specs", "ledger", "write", "export", "questions", "sample"]
    )
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--size", default="1x")
    parser.add_argument("--partial", action="store_true", help="export: a pilot, keep every written record")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--tool", choices=["claude", "codex"], default="codex")
    parser.add_argument("--claude-model", default="sonnet")
    parser.add_argument("--codex-model", default="gpt-5.6-terra")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--writer", choices=["codex", "claude"], default="codex", help="one writer for a whole size")
    parser.add_argument("--limit", type=int, default=0, help="write at most this many batches (a pilot)")
    parser.add_argument("--only", default="", help="questions: ask again only these key ids (comma-separated)")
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
    from wcatbench.datasets.archive_round import export, questions, specs, write
    from wcatbench.datasets.archive_round import ledger as events

    if args.step == "specs":
        specs.build(world_dir, size_dir, args.size, args.seed)
    elif args.step == "ledger":
        problems = events.build(world_dir, size_dir, args.seed, args.claude_model, ledger, args.workers)
        print(f"{len(problems)} ledger problems; {size_dir / 'ledger-problems.json'}")  # noqa: T201
    elif args.step == "write":
        model = args.claude_model if args.writer == "claude" else args.codex_model
        return write.run(size_dir, model, args.effort, args.workers, args.limit, ledger, args.writer)
    elif args.step == "export":
        export.build(world_dir, size_dir, args.size, args.seed, args.partial)
    elif args.step == "questions":
        only = set(args.only.split(",")) if args.only else None
        questions.write(size_dir, args.claude_model, ledger, args.seed, only)
    elif args.step == "sample":
        export.blind_sample(size_dir, args.seed)
    return 0


if __name__ == "__main__":
    sys.exit(main())

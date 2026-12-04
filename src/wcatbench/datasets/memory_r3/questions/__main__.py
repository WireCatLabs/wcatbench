"""uv run python -m wcatbench.datasets.memory_r3.questions <step> [--set dev|heldout] [--size 1x|10x] [--pilot]
[--root DATA]

Steps in order: pick, write, errors, gate, audit, (replace, then write/errors/gate/audit again), finalize, seal.
n1-audit (after check_all at 10x) asks a model about each N1 candidate.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from wcatbench.datasets.memory_r3.questions import n1_audit, pipeline, writer
from wcatbench.datasets.memory_r3.questions.data import DATA

SEED = 20261204


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="memory_r3.questions")
    steps = ["pick", "write", "errors", "gate", "audit", "replace", "finalize", "seal", "n1-audit"]
    parser.add_argument("step", choices=steps)
    parser.add_argument("--set", dest="part", choices=["dev", "heldout"], default="dev")
    parser.add_argument("--size", choices=["1x", "10x"], default="1x")
    parser.add_argument("--pilot", action="store_true", help="use <root>/pilot")
    parser.add_argument("--root", type=Path, default=DATA, help=f"data root (default {DATA})")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--heldout-answerable", type=int, default=None, help="pick: held-out answerable count")
    parser.add_argument("--dev-answerable", type=int, default=None, help="pick: dev answerable count")
    parser.add_argument("--style-cards", type=Path, default=None)
    args = parser.parse_args(argv)
    root = args.root / "pilot" if args.pilot else args.root
    cards = args.style_cards or root / "questions" / "style-cards.md"
    counts = {"heldout": args.heldout_answerable, "dev": args.dev_answerable}
    answerable = {part: n for part, n in counts.items() if n}
    # Callers are looked up when a step runs, not bound at import, so a test can stand in for the models.
    run = {
        "pick": lambda: pipeline.pick(root, args.seed, answerable or None),
        "write": lambda: pipeline.write(root, args.part, cards, writer.call),
        "errors": lambda: pipeline.errors(root, args.part, writer.call),
        "gate": lambda: pipeline.gate(root, args.part, args.size, writer.call),
        "audit": lambda: pipeline.audit(root, args.part, args.size, writer.call),
        "replace": lambda: pipeline.replace(root, args.part, args.seed),
        "finalize": lambda: pipeline.finalize(root, args.part),
        "seal": lambda: pipeline.seal(root),
        "n1-audit": lambda: n1_audit.audit(root, args.size, n1_audit.call),
    }
    if args.step == "write" and not cards.exists():
        raise SystemExit(f"no approved style cards at {cards}: the owner approves style-cards-proposal.md first")
    print(json.dumps(run[args.step](), indent=1, default=str))  # noqa: T201


if __name__ == "__main__":
    main()

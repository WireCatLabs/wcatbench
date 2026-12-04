"""uv run python -m wcatbench.datasets.memory_r3.questions <step> [--set dev|heldout] [--size 1x|10x] [--pilot]

Steps in order: pick, write, errors, gate, audit, (replace, then write/errors/gate/audit again), finalize, seal.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from wcatbench.datasets.memory_r3.questions import pipeline
from wcatbench.datasets.memory_r3.questions.data import DATA

SEED = 20261204


def main() -> None:
    parser = argparse.ArgumentParser(prog="memory_r3.questions")
    parser.add_argument("step", choices=["pick", "write", "errors", "gate", "audit", "replace", "finalize", "seal"])
    parser.add_argument("--set", dest="part", choices=["dev", "heldout"], default="dev")
    parser.add_argument("--size", choices=["1x", "10x"], default="1x")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--style-cards", type=Path, default=None)
    args = parser.parse_args()
    root = DATA / "pilot" if args.pilot else DATA
    cards = args.style_cards or root / "questions" / "style-cards.md"
    steps = {
        "pick": lambda: pipeline.pick(root, args.seed),
        "write": lambda: pipeline.write(root, args.part, cards),
        "errors": lambda: pipeline.errors(root, args.part),
        "gate": lambda: pipeline.gate(root, args.part, args.size),
        "audit": lambda: pipeline.audit(root, args.part, args.size),
        "replace": lambda: pipeline.replace(root, args.part, args.seed),
        "finalize": lambda: pipeline.finalize(root, args.part),
        "seal": lambda: pipeline.seal(root),
    }
    if args.step == "write" and not cards.exists():
        raise SystemExit(f"no approved style cards at {cards}: the owner approves style-cards-proposal.md first")
    print(json.dumps(steps[args.step](), indent=1, default=str))  # noqa: T201


if __name__ == "__main__":
    main()

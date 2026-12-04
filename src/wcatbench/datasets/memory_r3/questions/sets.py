"""The question sets and their sizes (owner rulings 2026-12-04), read from the checks config `question_sets`:
dev, held-out batch 1, held-out batch 2 and a sealed held-out spare pool. Every held-out set is written by Claude,
audited by Codex and sealed apart under sealed/<set>/ with its own sha256; dev lives in questions/dev/."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions.supply import CONFIG


def config() -> dict[str, dict[str, Any]]:
    return dict(json.loads(CONFIG.read_text())["question_sets"]["sets"])


def names() -> list[str]:
    return list(config())


def heldout_names() -> list[str]:
    return [name for name in config() if is_heldout(name)]


def is_heldout(part: str) -> bool:
    return part != "dev"


def group(part: str) -> str:
    """dev or heldout: which writer family, prompt and half of the style cards a set uses."""
    return "heldout" if is_heldout(part) else "dev"


def folder(root: Path, part: str) -> Path:
    return root / "questions" / "dev" if part == "dev" else root / "sealed" / part


def domain_quota(answerable: int) -> dict[str, int]:
    """Work and private by count, 50/50; an odd count gives work the extra one."""
    return {"work": answerable - answerable // 2, "private": answerable // 2}

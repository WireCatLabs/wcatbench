"""memory-r3: a synthetic English archive of one persona (P1 Mixed) for the memory benchmark's third round, corpus v3.

Design: /home/leemour/.cache/wcat-bench2/reviews/v3-design/DESIGN.md. Build contract: v3-lead/CONTRACT.md beside it.
Stages here: G1 world (Claude), G2 specs and G3 ledger (script), G4 wording, G5 mail templates and G6 records (writer
queue: Codex first, Claude while Codex is blocked), `assemble` (corpus per size and the sealed tags).
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SEED = 20261204
VERSION = "v3.0"
DATA = Path("/home/leemour/.cache/wcat-bench2/data/v3")
LONDON = ZoneInfo("Europe/London")
SPAN_START = date(2024, 12, 1)
SPAN_END = date(2026, 11, 30)
AS_OF = datetime(2026, 11, 30, 9, 30, tzinfo=LONDON)
SIZES = ("1x", "10x")


def sealed_dir(root: Path) -> Path:
    """`sealed/` with mode 700; files inside are written by `write_sealed` with mode 600."""
    path = root / "sealed"
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_sealed(path: Path, text: str) -> None:
    """Atomic write that never exists with wider rights than 600, temp file included."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    tmp.replace(path)
    path.chmod(0o600)


def disk_ok(path: Path = Path("/home"), floor_gb: float = 3.0) -> bool:
    stat = os.statvfs(path)
    return stat.f_bavail * stat.f_frsize / 1e9 >= floor_gb

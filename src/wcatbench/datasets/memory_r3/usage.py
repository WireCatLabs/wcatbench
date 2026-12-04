"""The usage ledger of v2 with a `writer` column (contract: usage.csv gets one), leaving v2's ledger as it is."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path

from wcatbench.datasets.archive_round import llm

FIELDS = [*llm.USAGE_FIELDS, "writer"]


class Ledger(llm.Ledger):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        with path.open() as handle:
            header = next(csv.reader(handle), [])
        if header != FIELDS:
            raise ValueError(f"{path} has another header: {header}")

    def add(
        self, tool: str, model: str, step: str, unit: str, status: str, usage: llm.Usage, wall: float, detail: str
    ) -> None:
        row = [
            datetime.now(UTC).isoformat(timespec="seconds"),
            tool,
            model,
            step,
            unit,
            status,
            usage.input_tokens,
            usage.cached_input_tokens,
            usage.output_tokens,
            usage.reasoning_tokens,
            f"{wall:.1f}",
            detail[:300].replace("\n", " "),
            tool,
        ]
        with self.lock, self.path.open("a", newline="") as handle:
            csv.writer(handle).writerow(row)
            handle.flush()


def ledger(path: Path) -> Ledger:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as handle:
            csv.writer(handle).writerow(FIELDS)
    return Ledger(path)

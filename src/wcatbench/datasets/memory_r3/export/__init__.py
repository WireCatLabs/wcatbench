"""G7: write one size's native files (design §3) and `native/<size>/imports.json`, the run-ordered list of files and
the argv that imports each.

`imports.json` holds record ids, so it is for the harness and the checks only: a contestant (the ceiling too) gets
`native/<size>/` without it.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.export import (
    calendar,
    calls,
    documents,
    mail,
    notes,
    payments,
    slack,
    tasks,
    telegram,
    transcripts,
    whatsapp,
)
from wcatbench.datasets.memory_r3.export.common import Entry, Inputs

IMPORTS = "imports.json"
# Run order: the people-heavy sources first, so later imports link to people the store already knows.
EXPORTERS: tuple[Callable[[Inputs], list[Entry]], ...] = (
    telegram.build,
    slack.build,
    whatsapp.build,
    mail.build,
    calendar.build,
    documents.build,
    transcripts.build,
    notes.build,
    tasks.build,
    calls.build,
    payments.build,
)


def build(data: Path, size: str) -> dict[str, Any]:
    inputs = Inputs.load(data, size)
    if inputs.out.exists():
        shutil.rmtree(inputs.out)
    inputs.out.mkdir(parents=True)
    entries: list[Entry] = []
    for exporter in EXPORTERS:
        entries += exporter(inputs)
    (inputs.out / IMPORTS).write_text(json.dumps([e.json() for e in entries], ensure_ascii=False, indent=2) + "\n")
    covered = {rid for e in entries if e.command for rid in e.records}
    missing = [r["id"] for r in inputs.records if r["id"] not in covered]
    return {
        "size": size,
        "records": len(inputs.records),
        "exported": len(covered),
        "missing": missing[:20],
        "missing_count": len(missing),
        "files": sum(1 for e in entries if e.path and e.kind != "setup"),
    }

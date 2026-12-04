"""Documents from Drive and the local disk, one file per record: Markdown rendered to .docx, .xlsx, text-layer .pdf or
.pptx, or kept as .md. Every version of a chain and every near-duplicate copy is its own record, edited by script
before the corpus, so the exporter only renders. Each file's mtime is the record's time.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any

from wcatbench.datasets.memory_r3.export import render
from wcatbench.datasets.memory_r3.export.common import (
    Entry,
    Inputs,
    file_safe,
    local,
    meta,
    native,
    rel,
    write_bytes,
    write_text,
)


def relative_path(record: dict[str, Any]) -> PurePosixPath:
    info = meta(record)
    name = file_safe(str(info.get("filename") or f"{info.get('title') or 'Untitled'}.{info.get('format') or 'md'}"))
    folder = PurePosixPath(*(file_safe(p) for p in str(native(record).get("folder") or "").split("/") if p))
    return folder / name


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    by_sub: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("document"):
        by_sub[str(record.get("sub") or "local")].append(record)
    for sub, records in sorted(by_sub.items()):
        root = inputs.out / "documents" / sub
        seen: set[PurePosixPath] = set()
        for record in sorted(records, key=lambda r: r["timestamp"]):
            path = relative_path(record)
            if path in seen:
                raise ValueError(f"two documents write {sub}/{path}: names must be unique per folder")
            seen.add(path)
            target = root / path
            text = str(record.get("text") or "")
            extension = path.suffix.lower().lstrip(".")
            title = str(meta(record).get("title") or path.stem)
            if extension in render.RENDERERS:
                data = render.RENDERERS[extension](
                    text, title, str(record.get("author") or ""), local(record["timestamp"])
                )
                write_bytes(target, data, record["timestamp"])
            else:
                write_text(target, text, record["timestamp"])
        account = str(records[0].get("account") or sub)
        entries.append(
            Entry(
                "document",
                account,
                None,
                rel(inputs.out, root),
                [r["id"] for r in records],
                ["files", "import", "{path}", "--account", f"import:{sub}"],
            )
        )
    return entries

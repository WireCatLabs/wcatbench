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


def file_name(record: dict[str, Any]) -> str:
    """The spec's name, else title plus the chain's version label (`Budget FY26 v2`, `FINAL (1)`); a near-duplicate
    is named as Drive (`Copy of …`) or a desktop (`… - Copy`) names a copy."""
    info = meta(record)
    if info.get("filename"):
        return str(info["filename"])
    title = str(info.get("subject") or info.get("title") or "Untitled").strip()
    fmt = str(info.get("format") or "md")
    label = str(info.get("version_label") or "").strip()
    if label == "copy":
        stem = f"Copy of {title}" if record.get("sub") == "drive" else f"{title} - Copy"
    else:
        stem = f"{title} {label}" if label else title
    return f"{stem}.{fmt}"


def relative_path(record: dict[str, Any]) -> PurePosixPath:
    name = file_safe(file_name(record))
    folder = PurePosixPath(*(file_safe(p) for p in str(native(record).get("folder") or "").split("/") if p))
    return folder / name


def paths(records: list[dict[str, Any]]) -> dict[str, PurePosixPath]:
    """Each file's path under its account's folder. A second file with the same name gets ` (1)`, ` (2)`, as a
    download or a sync client names it; 1x files take names first, so a 1x file's path is the same at 10x."""
    out: dict[str, PurePosixPath] = {}
    taken: set[tuple[str, PurePosixPath]] = set()
    for record in sorted(records, key=lambda r: (r.get("size") != "1x", r["timestamp"], r["id"])):
        sub, path = str(record.get("sub") or "local"), relative_path(record)
        copy = 0
        while (sub, path) in taken:
            copy += 1
            plain = relative_path(record)
            path = plain.with_name(f"{plain.stem} ({copy}){plain.suffix}")
        taken.add((sub, path))
        out[record["id"]] = path
    return out


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    by_sub: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("document"):
        by_sub[str(record.get("sub") or "local")].append(record)
    where = paths(inputs.of("document"))
    first: dict[str, str] = {}
    for record in inputs.of("document"):
        chain = str(meta(record).get("version_chain") or record["id"])
        first[chain] = min(first.get(chain, record["timestamp"]), record["timestamp"])
    for sub, records in sorted(by_sub.items()):
        root = inputs.out / "documents" / sub
        for record in sorted(records, key=lambda r: r["timestamp"]):
            path = where[record["id"]]
            target = root / path
            text = str(record.get("text") or "")
            extension = path.suffix.lower().lstrip(".")
            title = str(meta(record).get("subject") or meta(record).get("title") or path.stem)
            if extension in render.RENDERERS:
                author = inputs.world.name(str(record.get("author") or "owner"))
                created = local(first[str(meta(record).get("version_chain") or record["id"])])
                data = render.render(extension, text, title, author, local(record["timestamp"]), created)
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

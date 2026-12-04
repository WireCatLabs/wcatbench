"""An Obsidian vault: a `.obsidian/` settings folder, notes with YAML front matter (`date`, `tags`), `[[links]]` as
the writer put them, and daily notes in `Daily/YYYY-MM-DD.md`. wcat reads it as a notes folder of format obsidian.
"""

from __future__ import annotations

import json
from typing import Any

from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, file_safe, local, meta, pick, rel, write_text

VAULT = "Vault"
SETTINGS = {
    "app.json": {"alwaysUpdateLinks": True, "newFileLocation": "root", "attachmentFolderPath": "Attachments"},
    "appearance.json": {"accentColor": "", "theme": "obsidian"},
    "core-plugins.json": ["file-explorer", "global-search", "backlink", "daily-notes", "templates", "outline"],
    "daily-notes.json": {"folder": "Daily", "format": "YYYY-MM-DD", "template": "Templates/Daily"},
}


def path_of(record: dict[str, Any]) -> str:
    info = meta(record)
    if pick(record, "daily"):
        return f"Daily/{local(record['timestamp']):%Y-%m-%d}.md"
    name = str(info.get("filename") or f"{info.get('subject') or info.get('title') or 'Untitled'}.md")
    name = file_safe(name if name.endswith(".md") else f"{name}.md")
    folder = "/".join(file_safe(p) for p in str(pick(record, "folder") or "").split("/") if p)
    return f"{folder}/{name}" if folder else name


def paths(records: list[dict[str, Any]]) -> dict[str, str]:
    """Each note's path in the vault. A second daily note on a day takes its title into the name; a note whose name
    is taken gets ` 1`, ` 2`, as Obsidian names a new note with a used title. 1x notes take names first, so a 1x
    note's path is the same at 10x."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for record in sorted(records, key=lambda r: (r.get("size") != "1x", r["timestamp"], r["id"])):
        path = path_of(record)
        if path in taken and pick(record, "daily"):
            title = (
                meta(record).get("subject") or meta(record).get("title") or local(record["timestamp"]).strftime("%H%M")
            )
            path = f"{path.removesuffix('.md')} {file_safe(str(title))}.md"
        stem, copy = path.removesuffix(".md"), 0
        while path in taken:
            copy += 1
            path = f"{stem} {copy}.md"
        taken.add(path)
        out[record["id"]] = path
    return out


def body(record: dict[str, Any]) -> str:
    text = str(record.get("text") or "")
    if text.startswith("---\n"):
        return text
    tags = pick(record, "tags") or []
    # With its offset: a naive date is read in the machine's zone, which need not be London.
    front = ["---", f"date: {local(record['timestamp']).isoformat()}"]
    if tags:
        front += ["tags:", *(f"  - {t}" for t in tags)]
    return "\n".join([*front, "---", "", text, ""])


def build(inputs: Inputs) -> list[Entry]:
    records = sorted(inputs.of("note"), key=lambda r: r["timestamp"])
    if not records:
        return []
    root = inputs.out / "notes" / VAULT
    for name, value in SETTINGS.items():
        write_text(root / ".obsidian" / name, json.dumps(value, indent=2), records[0]["timestamp"])
    where = paths(records)
    for record in records:
        write_text(root / where[record["id"]], body(record), record["timestamp"])
    account = str(records[0].get("account") or "obsidian")
    return [
        Entry(
            "note",
            account,
            None,
            rel(inputs.out, root),
            [r["id"] for r in records],
            ["files", "folders", "add", "{path}", "--format", "obsidian"],
        ),
        Entry("note", account, None, None, [], ["files", "sync"]),
    ]

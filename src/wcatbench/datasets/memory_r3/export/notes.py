"""An Obsidian vault: a `.obsidian/` settings folder, notes with YAML front matter (`date`, `tags`), `[[links]]` as
the writer put them, and daily notes in `Daily/YYYY-MM-DD.md`. wcat reads it as a notes folder of format obsidian.
"""

from __future__ import annotations

import json
from typing import Any

from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, file_safe, local, meta, native, rel, write_text

VAULT = "Vault"
SETTINGS = {
    "app.json": {"alwaysUpdateLinks": True, "newFileLocation": "root", "attachmentFolderPath": "Attachments"},
    "appearance.json": {"accentColor": "", "theme": "obsidian"},
    "core-plugins.json": ["file-explorer", "global-search", "backlink", "daily-notes", "templates", "outline"],
    "daily-notes.json": {"folder": "Daily", "format": "YYYY-MM-DD", "template": "Templates/Daily"},
}


def path_of(record: dict[str, Any]) -> str:
    nat, info = native(record), meta(record)
    if nat.get("daily"):
        return f"Daily/{local(record['timestamp']):%Y-%m-%d}.md"
    name = str(info.get("filename") or f"{info.get('title') or info.get('subject') or 'Untitled'}.md")
    name = file_safe(name if name.endswith(".md") else f"{name}.md")
    folder = "/".join(file_safe(p) for p in str(nat.get("folder") or "").split("/") if p)
    return f"{folder}/{name}" if folder else name


def body(record: dict[str, Any]) -> str:
    text = str(record.get("text") or "")
    if text.startswith("---\n"):
        return text
    tags = native(record).get("tags") or []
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
    seen: set[str] = set()
    for record in records:
        path = path_of(record)
        if path in seen:
            raise ValueError(f"two notes write {path}: names must be unique in the vault")
        seen.add(path)
        write_text(root / path, body(record), record["timestamp"])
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

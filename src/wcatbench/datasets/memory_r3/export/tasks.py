"""Tasks as a tracker's per-issue export writes them: one Markdown file per task, front matter (id, title, status,
assignee, created, updated), the description, then the comments. The file's mtime is the last update.

DEV-T: WireCat has no task record type for an import, so tasks land as documents (`files import`).
"""

from __future__ import annotations

from typing import Any

from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, file_safe, local, meta, native, rel, write_text


def title_of(record: dict[str, Any]) -> tuple[str, str]:
    info, text = meta(record), str(record.get("text") or "")
    title = info.get("subject") or info.get("title")
    if title:
        return str(title), text
    first, _, rest = text.partition("\n")
    return first.strip(), rest.strip()


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def markdown(record: dict[str, Any]) -> str:
    nat = native(record)
    title, description = title_of(record)
    created = nat.get("created") or record["timestamp"]
    updated = nat.get("updated") or record["timestamp"]
    lines = [
        "---",
        f"id: {nat['key']}",
        f"title: {quoted(title)}",
        f"status: {nat.get('status') or meta(record).get('status') or 'Open'}",
        f"assignee: {quoted(str(nat.get('assignee') or ''))}",
        f"created: {local(created).isoformat()}",
        f"updated: {local(updated).isoformat()}",
        "---",
        "",
        f"# {nat['key']} {title}",
        "",
        description,
    ]
    comments = nat.get("comments") or []
    if comments:
        lines += ["", "## Comments"]
        for comment in comments:
            when = local(str(comment.get("time") or updated))
            lines += ["", f"{comment.get('author')}, {when:%d %b %Y %H:%M}:", str(comment.get("text") or "")]
    return "\n".join(lines) + "\n"


def build(inputs: Inputs) -> list[Entry]:
    records = sorted(inputs.of("task"), key=lambda r: r["timestamp"])
    if not records:
        return []
    root = inputs.out / "tasks"
    for record in records:
        nat = native(record)
        write_text(
            root / f"{file_safe(str(nat['key']))}.md", markdown(record), nat.get("updated") or record["timestamp"]
        )
    return [
        Entry(
            "task",
            str(records[0].get("account") or "tracker"),
            None,
            rel(inputs.out, root),
            [r["id"] for r in records],
            ["files", "import", "{path}", "--account", "import:tracker"],
        )
    ]

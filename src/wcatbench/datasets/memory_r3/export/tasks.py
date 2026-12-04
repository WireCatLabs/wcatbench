"""Tasks as a tracker's per-issue export writes them: one Markdown file per task, front matter (id, title, status,
assignee, created, updated), the description, then the comments. The file's mtime is the last update.

DEV-T: WireCat has no task record type for an import, so tasks land as documents (`files import`).
"""

from __future__ import annotations

from typing import Any

from wcatbench.datasets.memory_r3.export.common import (
    Entry,
    Inputs,
    World,
    file_safe,
    local,
    meta,
    native,
    pick,
    rel,
    write_text,
)


def title_of(record: dict[str, Any]) -> tuple[str, str]:
    info, text = meta(record), str(record.get("text") or "")
    title = info.get("subject") or info.get("title")
    if title:
        return str(title), text
    first, _, rest = text.partition("\n")
    return first.strip(), rest.strip()


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


STATUS = {
    "todo": "To Do",
    "in_progress": "In Progress",
    "review": "In Review",
    "done": "Done",
    "cancelled": "Cancelled",
}


def markdown(record: dict[str, Any], world: World) -> str:
    nat = native(record)
    title, description = title_of(record)
    created = pick(record, "created") or record["timestamp"]
    updated = pick(record, "updated") or record["timestamp"]
    status = str(pick(record, "status") or "todo")
    assignee = pick(record, "assignee")
    lines = [
        "---",
        f"id: {nat['key']}",
        f"title: {quoted(title)}",
        f"status: {STATUS.get(status, status)}",
        f"assignee: {quoted(world.name(str(assignee)) if assignee else '')}",
        f"created: {local(created).isoformat()}",
        f"updated: {local(updated).isoformat()}",
        "---",
        "",
        f"# {nat['key']} {title}",
        "",
        description,
    ]
    comments = [c for c in pick(record, "comments") or [] if str(c.get("text") or "").strip()]
    if comments:
        lines += ["", "## Comments"]
        for comment in comments:
            when = local(str(comment.get("time") or updated))
            author = world.name(str(comment.get("author") or "owner"))
            lines += ["", f"{author}, {when:%d %b %Y %H:%M}:", str(comment["text"])]
    return "\n".join(lines) + "\n"


def build(inputs: Inputs) -> list[Entry]:
    records = sorted(inputs.of("task"), key=lambda r: r["timestamp"])
    if not records:
        return []
    root = inputs.out / "tasks"
    for record in records:
        name = f"{file_safe(str(native(record)['key']))}.md"
        write_text(root / name, markdown(record, inputs.world), pick(record, "updated") or record["timestamp"])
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

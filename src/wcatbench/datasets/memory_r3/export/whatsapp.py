"""WhatsApp's "Export chat" in UK format: Android writes `WhatsApp Chat with <name>.txt` (`dd/mm/yyyy, HH:MM - `,
minutes only, `<Media omitted>`), iPhone a zip holding `_chat.txt` (`[dd/mm/yyyy, HH:MM:SS] `, `<attached: …>`).

The format has no message ids or reply links (true of real exports), so checks match a record by chat, time, sender
and text. Which chats come as an iPhone zip is fixed by the chat's name, so it is the same at every size.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections import defaultdict
from typing import Any

from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, file_safe, local, native, rel, set_mtime

LRM = "‎"
NOTICE = (
    "Messages and calls are end-to-end encrypted. Only people in this chat can read, listen to, or share them. "
    "Learn more."
)
EDITED = "<This message was edited>"


def is_iphone(chat: str, records: list[dict[str, Any]]) -> bool:
    given = native(records[0]).get("zip")
    if isinstance(given, bool):
        return given
    return hashlib.sha256(chat.encode()).digest()[0] % 3 == 0


def android(record: dict[str, Any]) -> str:
    when = local(record["timestamp"])
    text = record.get("text") or ""
    media = native(record).get("media") or {}
    if media and "<Media omitted>" not in text:
        text = "<Media omitted>" + (f"\n{text}" if text else "")
    if native(record).get("edited"):
        text += f" {EDITED}"
    return f"{when:%d/%m/%Y, %H:%M} - {record.get('author')}: {text}"


def iphone(record: dict[str, Any]) -> str:
    when = local(record["timestamp"])
    text = (record.get("text") or "").replace("<Media omitted>", "").strip()
    media = native(record).get("media") or {}
    if media:
        name = media.get("file_name") or f"{when:%Y-%m-%d-%H-%M-%S}-PHOTO.jpg"
        text = f"{LRM}<attached: {name}>" + (f"\n{text}" if text else "")
    if native(record).get("edited"):
        text += f" {LRM}{EDITED}"
    return f"[{when:%d/%m/%Y, %H:%M:%S}] {record.get('author')}: {text}"


def build(inputs: Inputs) -> list[Entry]:
    records = inputs.of("message", "whatsapp")
    if not records:
        return []
    owner = inputs.world.owner
    me = str((owner.get("accounts") or {}).get("whatsapp_name") or owner["name"])
    chats: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        chats[str(record.get("source"))].append(record)
    out = inputs.out / "whatsapp"
    entries = []
    for chat, rows in sorted(chats.items()):
        rows.sort(key=lambda r: (r["timestamp"], r.get("slot") or 0))
        first, newest = local(rows[0]["timestamp"]), rows[-1]["timestamp"]
        if is_iphone(chat, rows):
            lines = [f"[{first:%d/%m/%Y, %H:%M:%S}] {chat}: {LRM}{NOTICE}", *map(iphone, rows)]
            path = out / f"WhatsApp Chat - {file_safe(chat)}.zip"
            path.parent.mkdir(parents=True, exist_ok=True)
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                stamp = local(newest).timetuple()[:6]
                archive.writestr(zipfile.ZipInfo("_chat.txt", date_time=stamp), "\n".join(lines) + "\n")
            path.write_bytes(buffer.getvalue())
        else:
            lines = [f"{first:%d/%m/%Y, %H:%M} - {NOTICE}", *map(android, rows)]
            path = out / f"WhatsApp Chat with {file_safe(chat)}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        set_mtime(path, newest)
        entries.append(
            Entry(
                "whatsapp",
                str(rows[0].get("account") or "whatsapp"),
                None,
                rel(inputs.out, path),
                [r["id"] for r in rows],
                [
                    "wcat",
                    "records",
                    "import",
                    "{path}",
                    "--account",
                    "import:whatsapp",
                    "--me",
                    me,
                    "--date-order",
                    "dmy",
                    "--timezone",
                    "Europe/London",
                ],
            )
        )
    return entries

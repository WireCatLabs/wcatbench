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

from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, file_safe, local, native, pick, rel, set_mtime

LRM = "‎"
NOTICE = (
    "Messages and calls are end-to-end encrypted. Only people in this chat can read, listen to, or share them. "
    "Learn more."
)
EDITED = "<This message was edited>"
IPHONE_KINDS = {
    "photo": ("PHOTO", "jpg"),
    "video_file": ("VIDEO", "mp4"),
    "video": ("VIDEO", "mp4"),
    "voice_message": ("AUDIO", "opus"),
    "audio": ("AUDIO", "opus"),
    "sticker": ("STICKER", "webp"),
    "gif": ("GIF", "mp4"),
}


def is_iphone(chat: str, records: list[dict[str, Any]]) -> bool:
    given = native(records[0]).get("zip")
    if isinstance(given, bool):
        return given
    return hashlib.sha256(chat.encode()).digest()[0] % 3 == 0


def android(record: dict[str, Any]) -> str:
    when = local(record["timestamp"])
    text = record.get("text") or ""
    media = pick(record, "media") or {}
    if media and "<Media omitted>" not in text:
        text = "<Media omitted>" + (f"\n{text}" if text else "")
    if pick(record, "edited"):
        text += f" {EDITED}"
    return f"{when:%d/%m/%Y, %H:%M} - {record.get('author')}: {text}"


def iphone_media_name(media: dict[str, Any], when: Any, number: int) -> str:
    """iPhone numbers an export's attachments in order and names them by kind and time,
    `00000012-PHOTO-2023-05-14-21-07-02.jpg` (Android: `IMG-20230514-WA0007.jpg`); a shared file keeps its own name
    after the number. Source: https://flaviocopes.com/apps/tutorials/open-whatsapp-chat-export-mac/ (checked
    2026-12-04); the file rule is not documented there."""
    original = str(media.get("file_name") or "")
    kind = IPHONE_KINDS.get(str(media.get("type") or "photo"))
    if kind is None:
        return f"{number:08d}-{original or 'file'}"
    extension = original.rsplit(".", 1)[-1] if "." in original else kind[1]
    return f"{number:08d}-{kind[0]}-{when:%Y-%m-%d-%H-%M-%S}.{extension}"


def iphone(record: dict[str, Any], number: int = 1) -> str:
    when = local(record["timestamp"])
    text = (record.get("text") or "").replace("<Media omitted>", "").strip()
    media = pick(record, "media") or {}
    if media:
        name = iphone_media_name(media, when, number)
        text = f"{LRM}<attached: {name}>" + (f"\n{text}" if text else "")
    if pick(record, "edited"):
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
            numbers, count = [], 0
            for row in rows:
                count += bool(pick(row, "media"))
                numbers.append(count)
            lines = [f"[{first:%d/%m/%Y, %H:%M:%S}] {chat}: {LRM}{NOTICE}", *map(iphone, rows, numbers)]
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

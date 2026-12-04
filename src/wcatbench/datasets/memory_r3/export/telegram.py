"""Telegram Desktop's full JSON export (`result.json`), as its writer lays it out (tdesktop
`export/output/export_output_json.cpp`); tg-cli reads it with `tg <profile> import`.

The profile must first be the exporting account, or tg refuses a full export made by another one: a one-chat
synthetic `tg store import` records the account (design §3), which adds an empty "Saved Messages" chat.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

from wcatbench.datasets.memory_r3.export.common import (
    Entry,
    Inputs,
    edited_at,
    local,
    meta,
    native,
    pick,
    rel,
    unix,
    write_text,
)

NOT_INCLUDED = "(File not included. Change data exporting settings to download.)"
URL = re.compile(r"https?://\S+")
MIME = {"video_file": "video/mp4", "voice_message": "audio/ogg", "audio_file": "audio/mpeg", "sticker": "image/webp"}


def entities(text: str) -> list[dict[str, str]]:
    """Plain runs and links, as the export splits a message's text."""
    out: list[dict[str, str]] = []
    last = 0
    for match in URL.finditer(text):
        if match.start() > last:
            out.append({"type": "plain", "text": text[last : match.start()]})
        out.append({"type": "link", "text": match.group(0)})
        last = match.end()
    if last < len(text) or not out:
        out.append({"type": "plain", "text": text[last:]})
    return out


def flat_text(parts: list[dict[str, str]]) -> str | list[Any]:
    if len(parts) == 1 and parts[0]["type"] == "plain":
        return parts[0]["text"]
    return [p["text"] if p["type"] == "plain" else p for p in parts]


def message(record: dict[str, Any], ids: dict[str, int], owner: dict[str, Any]) -> dict[str, Any]:
    nat = native(record)
    when = local(record["timestamp"])
    from_id = nat.get("from_id") or (
        f"user{owner['accounts']['telegram_id']}"
        if record.get("author_id") in (owner.get("id"), owner.get("key"))
        else None
    )
    out: dict[str, Any] = {
        "id": int(nat["message_id"]),
        "type": "message",
        "date": when.strftime("%Y-%m-%dT%H:%M:%S"),
        "date_unixtime": str(unix(record["timestamp"])),
        "from": record.get("author"),
        "from_id": from_id,
    }
    edited = edited_at(record)
    if edited:
        out["edited"] = local(edited).strftime("%Y-%m-%dT%H:%M:%S")
        out["edited_unixtime"] = str(unix(edited))
    target = record.get("reply_to")
    if nat.get("reply_to_message_id"):
        out["reply_to_message_id"] = int(nat["reply_to_message_id"])
    elif target and target in ids:
        out["reply_to_message_id"] = ids[target]
    if pick(record, "forwarded_from"):
        out["forwarded_from"] = pick(record, "forwarded_from")
    media = pick(record, "media") or {}
    if media.get("type") == "photo":
        out |= {"photo": NOT_INCLUDED, "photo_file_size": 120_000 + int(nat["message_id"]) % 90_000}
        out |= {"width": 1280, "height": 960}
    elif media:
        out |= {"file": NOT_INCLUDED, "file_name": media.get("file_name") or "file", "file_size": 48_000}
        if media.get("type") in MIME:
            out |= {"media_type": media["type"], "mime_type": MIME[media["type"]]}
        else:
            out["mime_type"] = "application/octet-stream"
    parts = entities(record.get("text") or "")
    out["text"] = flat_text(parts) if record.get("text") else ""
    out["text_entities"] = parts if record.get("text") else []
    return out


def build(inputs: Inputs) -> list[Entry]:
    records = inputs.of("message", "telegram")
    if not records:
        return []
    owner = inputs.world.owner
    user_id = int(owner["accounts"]["telegram_id"])
    ids = {r["id"]: int(native(r)["message_id"]) for r in records}
    chats: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        chats[int(native(record)["chat_id"])].append(record)
    listing = []
    for chat_id, rows in sorted(chats.items(), key=lambda kv: max(r["timestamp"] for r in kv[1]), reverse=True):
        rows.sort(key=lambda r: int(native(r)["message_id"]))
        first = rows[0]
        listing.append(
            {
                "name": first.get("source"),
                "type": native(first).get("chat_type") or meta(first).get("chat_type") or "private_group",
                "id": chat_id,
                "messages": [message(r, ids, owner) for r in rows],
            }
        )
    first_name, _, last_name = str(owner["name"]).partition(" ")
    export = {
        "about": "Here is the data you requested. Remember: Telegram is ad free, it doesn't sell your data.",
        "personal_information": {
            "user_id": user_id,
            "first_name": first_name,
            "last_name": last_name,
            "phone_number": owner["accounts"].get("phone", ""),
            "username": "",
            "bio": "",
        },
        "profile_pictures": [],
        "chats": {"about": "This is the list of all chats with their messages.", "list": listing},
        "left_chats": {"about": "This is the list of chats you left or were removed from.", "list": []},
    }
    out = inputs.out / "telegram"
    newest = max(r["timestamp"] for r in records)
    result = write_text(out / "DataExport" / "result.json", json.dumps(export, ensure_ascii=False, indent=1), newest)
    account = {
        "synthetic": True,
        "account": {"id": str(user_id), "name": owner["name"], "username": None},
        "chats": [{"id": str(user_id), "title": "Saved Messages", "kind": "saved"}],
    }
    setup = write_text(inputs.out / "setup" / "telegram-account.json", json.dumps(account), newest)
    acct = str(records[0].get("account") or "telegram")
    profile = "tg"
    return [
        Entry("setup", acct, profile, None, [], ["tg", "{profile}", "config", "set", "limit", "20"]),
        Entry(
            "setup",
            acct,
            profile,
            rel(inputs.out, setup),
            [],
            ["tg", "{profile}", "store", "import", "{path}", "--yes"],
        ),
        Entry(
            "telegram",
            acct,
            profile,
            rel(inputs.out, result),
            [r["id"] for r in sorted(records, key=lambda r: r["timestamp"])],
            ["tg", "{profile}", "import", "{path}", "--yes"],
        ),
    ]

"""Slack, per workspace: the WireCat seed file `slk <profile> store import` loads (`"synthetic": true`, a thread reply
carries `replyToId`), and, for the ceiling only, a zip shaped like Slack's own workspace export (users.json,
channels.json, groups.json, dms.json, mpims.json and one JSON file per channel and day).

DEV-S: Slack has no file import in WireCat; the seed keeps text, author, time and the reply link, and nothing of
threads files, channel topics, files or reactions reaches wcat.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections import defaultdict
from datetime import UTC
from typing import Any

from wcatbench.datasets.memory_r3.export.common import (
    Entry,
    Inputs,
    exported_at,
    local,
    meta,
    native,
    rel,
    set_mtime,
    write_text,
)

KINDS = {"channel": "group", "dm": "dialog", "group_dm": "group"}


def workspace_of(record: dict[str, Any]) -> str:
    return str(record.get("sub", "slack-work")).removeprefix("slack-")


def user_id(inputs: Inputs, record: dict[str, Any], workspace: str) -> str:
    given = native(record).get("user_id")
    if given:
        return str(given)
    person = inputs.world.person(record.get("author_id"), record.get("author"))
    ids = (person.get("accounts") or {}).get("slack_user_id") or {}
    return str(ids.get(workspace) if isinstance(ids, dict) else ids)


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    by_space: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("message", "slack-work", "slack-community"):
        by_space[workspace_of(record)].append(record)
    owner = inputs.world.owner
    for workspace, records in sorted(by_space.items()):
        records.sort(key=lambda r: float(native(r)["ts"]))
        owner_ids = (owner.get("accounts") or {}).get("slack_user_id") or {}
        account_id = str(owner_ids.get(workspace) if isinstance(owner_ids, dict) else owner_ids)
        people: dict[str, dict[str, Any]] = {}
        chats: dict[str, dict[str, Any]] = {}
        members: dict[str, list[str]] = defaultdict(list)
        messages = []
        for record in records:
            nat = native(record)
            uid = user_id(inputs, record, workspace)
            people.setdefault(uid, {"id": uid, "name": record.get("author"), "username": None})
            channel = str(nat["channel_id"])
            kind = str(nat.get("channel_type") or "channel")
            chats.setdefault(
                channel, {"id": channel, "title": nat.get("channel_name") or record.get("source"), "kind": KINDS[kind]}
            )
            if uid not in members[channel]:
                members[channel].append(uid)
            message = {
                "id": str(nat["ts"]),
                "chatId": channel,
                "senderId": uid,
                "senderName": record.get("author"),
                "timestamp": local(record["timestamp"]).isoformat(),
                "text": record.get("text") or "",
            }
            if nat.get("thread_ts") and nat["thread_ts"] != nat["ts"]:
                message["replyToId"] = str(nat["thread_ts"])
            messages.append(message)
        people.pop(account_id, None)
        seed = {
            "synthetic": True,
            "account": {"id": account_id, "name": owner["name"], "username": None},
            "people": sorted(people.values(), key=lambda p: p["id"]),
            "chats": sorted(chats.values(), key=lambda c: c["id"]),
            "members": {
                c: [{"id": u, "name": (people.get(u) or {}).get("name", owner["name"]), "username": None} for u in us]
                for c, us in members.items()
            },
            "messages": messages,
        }
        newest = records[-1]["timestamp"]
        out = inputs.out / "slack" / workspace
        path = write_text(out / "seed.json", json.dumps(seed, ensure_ascii=False, indent=1), newest)
        account = str(records[0].get("account") or f"slack-{workspace}")
        profile = f"slk-{workspace}"
        entries += [
            Entry("setup", account, profile, None, [], ["slk", "{profile}", "config", "set", "limit", "20"]),
            Entry(
                "slack",
                account,
                profile,
                rel(inputs.out, path),
                [r["id"] for r in records],
                ["slk", "{profile}", "store", "import", "{path}", "--yes"],
            ),
        ]
        stamp = exported_at(newest)
        ceiling = slack_export(records, seed, owner["name"], account_id, stamp.astimezone(UTC).timetuple()[:6])
        zipped = out / f"{workspace} Slack export.zip"
        zipped.write_bytes(ceiling)
        set_mtime(zipped, stamp)
        entries.append(Entry("slack-export", account, None, rel(inputs.out, zipped), [r["id"] for r in records], None))
    return entries


def slack_export(
    records: list[dict[str, Any]],
    seed: dict[str, Any],
    owner: str,
    owner_id: str,
    stamp: tuple[int, ...] = (2026, 11, 30, 9, 18, 0),
) -> bytes:
    """Slack's workspace export layout; message objects as the export writes them (type, user, text, ts, thread_ts,
    reply_count and replies on a thread's parent)."""
    names = {p["id"]: p["name"] for p in seed["people"]} | {owner_id: owner}
    users = [
        {"id": uid, "name": str(name).lower().replace(" ", "."), "real_name": name, "deleted": False, "is_bot": False}
        for uid, name in sorted(names.items())
    ]
    replies: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for record in records:
        nat = native(record)
        if nat.get("thread_ts") and nat["thread_ts"] != nat["ts"]:
            replies[(str(nat["channel_id"]), str(nat["thread_ts"]))].append(
                {"user": nat.get("user_id", ""), "ts": nat["ts"]}
            )
    days: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    lists: dict[str, list[dict[str, Any]]] = {"channel": [], "dm": [], "group_dm": []}
    seen: set[str] = set()
    for record in records:
        nat = native(record)
        channel = str(nat["channel_id"])
        kind = str(nat.get("channel_type") or "channel")
        folder = str(nat.get("channel_name") or record.get("source")) if kind == "channel" else channel
        if channel not in seen:
            seen.add(channel)
            ids = seed["members"].get(channel, [])
            lists[kind].append(
                {"id": channel, "name": folder, "members": [m["id"] for m in ids], "created": int(float(nat["ts"]))}
            )
        body: dict[str, Any] = {
            "type": "message",
            "user": nat.get("user_id"),
            "text": record.get("text") or "",
            "ts": nat["ts"],
        }
        if meta(record).get("chat_type") == "bot" or str(record.get("author_id", "")).startswith("bot:"):
            body |= {"subtype": "bot_message", "username": record.get("author"), "bot_id": nat.get("user_id")}
            body.pop("user")
        if nat.get("thread_ts"):
            body["thread_ts"] = nat["thread_ts"]
            if nat["thread_ts"] == nat["ts"] and (channel, nat["ts"]) in replies:
                body["reply_count"] = len(replies[(channel, nat["ts"])])
                body["replies"] = replies[(channel, nat["ts"])]
        days[(folder, local(record["timestamp"]).strftime("%Y-%m-%d"))].append(body)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:

        def put(name: str, body: str) -> None:
            # Entries carry the export's time, as Slack's server writes them, never this machine's clock.
            entry = zipfile.ZipInfo(name, date_time=stamp[:6])  # type: ignore[arg-type]
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, body)

        put("users.json", json.dumps(users, indent=4))
        put("channels.json", json.dumps(lists["channel"], indent=4))
        put("dms.json", json.dumps(lists["dm"], indent=4))
        put("mpims.json", json.dumps(lists["group_dm"], indent=4))
        put("groups.json", "[]")
        for (folder, day), bodies in sorted(days.items()):
            put(f"{folder}/{day}.json", json.dumps(bodies, ensure_ascii=False, indent=4))
    return buffer.getvalue()

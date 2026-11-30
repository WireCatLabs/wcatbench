"""How chat-like the chats are, per chat kind (work or personal, dialog or group, channel): the share of messages
under 20 characters, with digits, with links or media placeholders, quoted replies, messages that follow the same
author (bursts), authors per chat, and the length quartiles; planted and noise side by side. Report only: no targets
until the owner gives aggregates from his own chats."""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from typing import Any

from checks.common import Data, Result

MEDIA = re.compile(
    r"\[(стикер|фото|видео|голосовое|файл|ссылка|переслано|контакт|звонок|пропущенный|gif|кружок)[^\]]*\]|https?://",
    re.I,
)
REPLY = "↪ в ответ"


def message_text(text: str) -> str:
    body = text.split("\n", 1)[1] if "\n" in text else text
    body = re.sub(r"^.+? \(\d{2}:\d{2}\): ", "", body, count=1)
    return body.split("\n", 1)[1] if body.startswith(REPLY) and "\n" in body else body


def stats(rows: list[dict[str, Any]], follows: dict[str, bool]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    texts = [message_text(r["text"]) for r in rows]
    n = len(texts)
    return {
        "n": n,
        "short_share": round(sum(len(t) < 20 for t in texts) / n, 2),
        "digit_share": round(sum(bool(re.search(r"\d", t)) for t in texts) / n, 2),
        "media_share": round(sum(bool(MEDIA.search(t)) for t in texts) / n, 2),
        "reply_share": round(sum(REPLY in r["text"] for r in rows) / n, 2),
        "burst_share": round(sum(follows[r["id"]] for r in rows) / n, 2),
        "length_quartiles": [round(q) for q in statistics.quantiles([len(t) for t in texts], n=4)] if n > 1 else [],
    }


def check(data: Data) -> Result:
    kinds = {c["title"]: c.get("kind") or c.get("type", "") for c in data.world["chats"]}
    chats: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in data.corpus:
        if record["kind"] == "message":
            chats[record.get("source") or ""].append(record)
    follows: dict[str, bool] = {}
    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    authors: dict[str, list[int]] = defaultdict(list)
    for title, rows in chats.items():
        rows.sort(key=lambda r: r["timestamp"])
        for previous, record in zip([None, *rows], rows, strict=False):
            follows[record["id"]] = bool(previous) and previous["author"] == record["author"]
        kind = kinds.get(title, "unknown")
        by_kind[kind].extend(rows)
        authors[kind].append(len({r["author"] for r in rows}))
    numbers: dict[str, Any] = {}
    for kind, rows in sorted(by_kind.items()):
        numbers[kind] = {
            "chats": len(authors[kind]),
            "median_authors_per_chat": statistics.median(authors[kind]),
            "noise": stats([r for r in rows if not data.planted(r)], follows),
            "planted": stats([r for r in rows if data.planted(r)], follows),
        }
    return Result("chatstyle", True, "reported per chat kind, no targets yet", [], numbers, fails=False)

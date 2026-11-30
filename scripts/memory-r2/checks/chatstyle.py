"""How chat-like the chats are, per chat type, side by side with the owner's style profile: aggregates over his real
Telegram chats for the last 365 days, at most 2,000 messages per chat, received on 2026-11-30 (no wording, names or
numbers from them). A share more than 1.5x off either way is listed. Report only: the set may still be used while a
listed share is being tuned."""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from checks.common import Data, Result

TYPES = {"dialog": "one_to_one", "group": "small_group", "channel": "large_group_channel"}
PROFILE: dict[str, dict[str, Any]] = {
    "one_to_one": {
        "length": [10, 22, 53, 132, 378],
        "short": 0.20,
        "digits": 0.25,
        "money": 0.033,
        "link": 0.11,
        "media": 0.21,
        "forward": 0.024,
        "reply": 0.076,
        "emoji": 0.095,
        "empty": 0.12,
        "single_runs": 0.57,
        "authors_long": 0.27,
        "authors_short": 0.17,
    },
    "small_group": {
        "length": [12, 25, 61, 159, 379],
        "short": 0.15,
        "digits": 0.22,
        "money": 0.016,
        "link": 0.10,
        "media": 0.18,
        "forward": 0.03,
        "reply": 0.23,
        "emoji": 0.055,
        "empty": 0.19,
        "single_runs": 0.63,
        "authors_long": 0.38,
        "authors_short": 0.12,
    },
    "large_group_channel": {
        "length": [26, 57, 134, 459, 966],
        "short": 0.05,
        "digits": 0.32,
        "money": 0.083,
        "link": 0.05,
        "media": 0.45,
        "forward": 0.09,
        "reply": 0.34,
        "emoji": 0.24,
        "empty": 0.26,
        "single_runs": 0.84,
        "authors_long": 0.49,
        "authors_short": 0.04,
    },
}
ACTIVITY = {"day_10_19": None, "night_01_07": None, "sat": 0.11, "sun": 0.10}
OFF = 1.5

ENTRY = re.compile(r"\[[^\]]*\]")
MEDIA = re.compile(r"\[(стикер|фото|видео|голосовое|файл|gif|кружок|контакт|документ)[^\]]*\]", re.I)
LINK = re.compile(r"https?://|\[ссылка[^\]]*\]", re.I)
FORWARD = re.compile(r"\[переслано", re.I)
MONEY = re.compile(r"\d[\d  .,]*\s?(₽|руб|р\.|тыс|к\b|k\b|€|\$|евро|долл)", re.I)
EMOJI = re.compile("[\U0001f300-\U0001faff☀-➿]")
REPLY = "↪ в ответ"


def message_text(text: str) -> str:
    body = text.split("\n", 1)[1] if "\n" in text else text
    body = re.sub(r"^.+? \(\d{2}:\d{2}\): ", "", body, count=1)
    return body.split("\n", 1)[1] if body.startswith(REPLY) and "\n" in body else body


def share(rows: list[Any], test: Any) -> float:
    return round(sum(bool(test(r)) for r in rows) / len(rows), 3) if rows else 0.0


def stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    texts = [message_text(r["text"]) for r in rows]
    plain = [ENTRY.sub("", t).strip() for t in texts]
    # The profile's quartiles are over messages with text, so media-only entries stay out of lengths and "short".
    lengths = sorted(len(t) for t, p in zip(texts, plain, strict=True) if p)
    out: dict[str, Any] = {"n": len(rows)}
    if len(lengths) > 1:
        deciles = statistics.quantiles(lengths, n=20)
        out["length"] = [round(deciles[i]) for i in (1, 4, 9, 14, 17)]
    out |= {
        "short": share([t if p else "x" * 20 for t, p in zip(texts, plain, strict=True)], lambda t: len(t) < 20),
        "digits": share(plain, lambda t: re.search(r"\d", t)),
        "money": share(plain, MONEY.search),
        "link": share(texts, LINK.search),
        "media": share(texts, MEDIA.search),
        "forward": share(texts, FORWARD.search),
        "reply": share(rows, lambda r: REPLY in r["text"]),
        "emoji": share(texts, EMOJI.search),
        "empty": share(plain, lambda t: not t),
    }
    return out


def runs(chats: list[list[dict[str, Any]]]) -> dict[str, float]:
    lengths: list[int] = []
    for rows in chats:
        current = 0
        for previous, record in zip([None, *rows], rows, strict=False):
            if previous is not None and previous["author"] == record["author"]:
                current += 1
            else:
                if current:
                    lengths.append(current)
                current = 1
        if current:
            lengths.append(current)
    if not lengths:
        return {}
    count = Counter(min(n, 4) for n in lengths)
    return {
        "single_runs": round(count[1] / len(lengths), 3),
        "runs_2": round(count[2] / len(lengths), 3),
        "runs_3": round(count[3] / len(lengths), 3),
        "runs_4_plus": round(count[4] / len(lengths), 3),
    }


def authors(rows: list[dict[str, Any]]) -> dict[str, float]:
    by_author: dict[str, list[int]] = defaultdict(list)
    for record in rows:
        by_author[record["author"]].append(len(message_text(record["text"])))
    medians = [statistics.median(v) for v in by_author.values() if len(v) >= 3]
    if not medians:
        return {}
    return {"authors_long": share(medians, lambda m: m > 100), "authors_short": share(medians, lambda m: m < 30)}


def activity(rows: list[dict[str, Any]]) -> dict[str, float]:
    times = [datetime.fromisoformat(r["timestamp"]) for r in rows]
    return {
        "day_10_19": share(times, lambda t: 10 <= t.hour < 19),
        "night_01_07": share(times, lambda t: 1 <= t.hour < 7),
        "sat": share(times, lambda t: t.weekday() == 5),
        "sun": share(times, lambda t: t.weekday() == 6),
    }


def off(ours: dict[str, Any], target: dict[str, Any], label: str) -> list[str]:
    found = []
    for key, want in target.items():
        got = ours.get(key)
        if want is None or got is None:
            continue
        pairs = list(zip(got, want, strict=True)) if isinstance(want, list) else [(got, want)]
        for i, (g, w) in enumerate(pairs):
            if w and (g / w > OFF or g / w < 1 / OFF):
                name = f"{key}[p{[10, 25, 50, 75, 90][i]}]" if isinstance(want, list) else key
                found.append(f"{label} {name}: ours {g}, profile {w}")
    return found


def chat_type(chat: dict[str, Any]) -> str:
    """The profile's own split: a channel, or a group of 50 or more members, is large."""
    if chat.get("type") == "group" and len(chat.get("members") or []) >= 50:
        return "large_group_channel"
    return TYPES.get(chat.get("type", ""), "small_group")


def check(data: Data) -> Result:
    types = {c["title"]: chat_type(c) for c in data.world["chats"]}
    chats: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in data.corpus:
        if record["kind"] == "message":
            chats[record.get("source") or ""].append(record)
    grouped: dict[str, list[list[dict[str, Any]]]] = defaultdict(list)
    for title, rows in chats.items():
        rows.sort(key=lambda r: r["timestamp"])
        grouped[types.get(title, "small_group")].append(rows)
    numbers: dict[str, Any] = {}
    problems: list[str] = []
    every: list[dict[str, Any]] = []
    for kind, chat_rows in sorted(grouped.items()):
        rows = [r for c in chat_rows for r in c]
        every.extend(rows)
        ours = stats(rows) | runs(chat_rows) | authors(rows)
        ours["planted_median_length"] = statistics.median(
            [len(message_text(r["text"])) for r in rows if data.planted(r)] or [0]
        )
        target = PROFILE[kind]
        numbers[kind] = {"ours": ours, "profile": PROFILE[kind], "compared": sorted(target)}
        problems += off(ours, target, kind)
    numbers["activity"] = {"ours": activity(every), "profile": ACTIVITY}
    problems += off(numbers["activity"]["ours"], ACTIVITY, "activity")
    summary = f"{len(problems)} shares more than {OFF}x off the owner's profile" if problems else "within 1.5x"
    return Result("chatstyle", True, summary, problems, numbers, fails=False)

"""How chat-like the chats are, per chat type: the share of messages under 20 characters, with digits, with links or
media placeholders, and the length quartiles; planted and noise side by side. Reported next to the giveaway AUC, with
no targets until the owner gives his own style profile (aggregates only)."""

from __future__ import annotations

import re
import statistics
from typing import Any

from checks.common import Data, Result

MEDIA = re.compile(r"\[(стикер|фото|видео|голосовое|файл|ссылка|переслано|gif|кружок)[^\]]*\]|https?://", re.I)
TARGETS = {
    "short_share": "about 0.4-0.6",
    "digit_share": "work about 0.25, personal about 0.10",
    "media_share": "about 0.10",
}


def message_text(text: str) -> str:
    line = text.split("\n", 1)[1] if "\n" in text else text
    return re.sub(r"^[^:(]+ \(\d{2}:\d{2}\): ", "", line, count=1)


def stats(texts: list[str]) -> dict[str, Any]:
    if not texts:
        return {"n": 0}
    return {
        "n": len(texts),
        "short_share": round(sum(len(t) < 20 for t in texts) / len(texts), 2),
        "digit_share": round(sum(bool(re.search(r"\d", t)) for t in texts) / len(texts), 2),
        "media_share": round(sum(bool(MEDIA.search(t)) for t in texts) / len(texts), 2),
        "length_quartiles": [round(q) for q in statistics.quantiles([len(t) for t in texts], n=4)]
        if len(texts) > 1
        else [],
        "median_length": statistics.median(len(t) for t in texts),
    }


def check(data: Data) -> Result:
    numbers: dict[str, Any] = {"targets": TARGETS}
    for sub in sorted({data.bucket(r) for r in data.corpus if r["kind"] == "message"}):
        rows = [r for r in data.corpus if r["kind"] == "message" and data.bucket(r) == sub]
        numbers[sub] = {
            "noise": stats([message_text(r["text"]) for r in rows if not data.planted(r)]),
            "planted": stats([message_text(r["text"]) for r in rows if data.planted(r)]),
        }
    return Result("chatstyle", True, "reported per chat type (targets are assumptions)", [], numbers, fails=False)

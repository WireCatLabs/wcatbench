"""Speech-recognition transcripts as WebVTT. Zoom recordings are named `YYYY-MM-DD_HHMM_<topic>.vtt` with the
meeting's start in London time, as Zoom's local recording folders are, and as zoom-cli 0.86.7 reads a .vtt name
(`files.js` fileMeeting; "start = name time minus the last cue" holds only for its .txt files). The name has minutes
only, so a store's start is the spec start floored to the minute (DEV-Z). The file's mtime is the recording's end.

A phone recorder's file is named after the other side and the call's start, and its mtime is the call's start, which
files-cli reads as its date. Cues are timed by script from "Speaker: words" lines, in proportion to their words, over
the record's duration.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from wcatbench.datasets.memory_r3.export.common import (
    Entry,
    Inputs,
    file_safe,
    local,
    meta,
    native,
    pick,
    rel,
    write_text,
)

LINE = re.compile(r"^\s*([^:\n]{1,60}):\s+(.+)$")


def turns(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for line in text.splitlines():
        match = LINE.match(line)
        if match:
            out.append((match.group(1).strip(), match.group(2).strip()))
        elif line.strip() and out:
            out[-1] = (out[-1][0], f"{out[-1][1]} {line.strip()}")
        elif line.strip():
            out.append(("", line.strip()))
    return out


def clock(seconds: float) -> str:
    # Round to whole milliseconds first: rounding the fraction alone can give ".1000", which is not a timestamp.
    total = round(seconds * 1000)
    whole, millis = divmod(total, 1000)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}.{millis:03d}"


def span_of(record: dict[str, Any]) -> float:
    words = len(str(record.get("text") or "").split())
    return float(meta(record).get("duration_s") or max(30, words * 0.4))


def vtt(record: dict[str, Any], span: float) -> str:
    parts = turns(str(record.get("text") or ""))
    weights = [max(1, len(words.split())) for _, words in parts]
    total, cursor = sum(weights) or 1, 0.0
    cues = ["WEBVTT", ""]
    for n, ((speaker, words), weight) in enumerate(zip(parts, weights, strict=True), 1):
        end = span if n == len(parts) else cursor + span * weight / total
        cues += [str(n), f"{clock(cursor)} --> {clock(end)}", f"{speaker}: {words}" if speaker else words, ""]
        cursor = end
    return "\n".join(cues)


def topic_of(record: dict[str, Any]) -> str:
    """The meeting's topic as the file name holds it."""
    info = meta(record)
    return file_safe(str(pick(record, "topic") or info.get("subject") or info.get("title") or "Zoom meeting"), 80)


def zoom_name(record: dict[str, Any]) -> str:
    return f"{local(record['timestamp']):%Y-%m-%d_%H%M}_{topic_of(record)}.vtt"


def recording_name(record: dict[str, Any], owner: str) -> str:
    when = local(record["timestamp"])
    other = next((s for s, _ in turns(str(record.get("text") or "")) if s and s != owner), "")
    name = native(record).get("file_name") or f"Call recording {other or 'Unknown'}_{when:%y%m%d_%H%M%S}.vtt"
    return file_safe(str(name))


def unique(names: list[str]) -> None:
    """Two recordings with one name would overwrite each other and lose a record without an error."""
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise ValueError(f"two recordings write {name}")
        seen.add(name)


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    zoom = sorted(inputs.of("transcript", "zoom"), key=lambda r: r["timestamp"])
    if zoom:
        folder = inputs.out / "meetings" / "zoom"
        unique([zoom_name(r) for r in zoom])
        for record in zoom:
            span = span_of(record)
            end = local(record["timestamp"]) + timedelta(seconds=span)
            write_text(folder / zoom_name(record), vtt(record, span), end)
        account = str(zoom[0].get("account") or "zoom")
        entries += [
            Entry(
                "setup",
                account,
                "zm",
                None,
                [],
                ["zm", "{profile}", "config", "set", "files.timezone", "Europe/London"],
            ),
            Entry(
                "transcript",
                account,
                "zm",
                rel(inputs.out, folder),
                [r["id"] for r in zoom],
                ["zm", "{profile}", "meetings", "import", "{path}"],
            ),
        ]
    phone = sorted(inputs.of("transcript", "phone-recorder"), key=lambda r: r["timestamp"])
    if phone:
        folder = inputs.out / "recordings"
        unique([recording_name(r, str(inputs.world.owner["name"])) for r in phone])
        for record in phone:
            name = recording_name(record, str(inputs.world.owner["name"]))
            write_text(folder / name, vtt(record, span_of(record)), record["timestamp"])
        entries.append(
            Entry(
                "transcript",
                str(phone[0].get("account") or "phone-recorder"),
                None,
                rel(inputs.out, folder),
                [r["id"] for r in phone],
                ["files", "import", "{path}", "--account", "phone:recorder"],
            )
        )
    return entries

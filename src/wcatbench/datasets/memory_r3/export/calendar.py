"""Google Calendar's export: one `.ics` per calendar (X-WR-CALNAME), times in Europe/London with its VTIMEZONE, a
series as RRULE with EXDATEs, a moved instance as a RECURRENCE-ID override, a cancelled one as STATUS:CANCELLED.

Known gap (BUG-5, being fixed apart): wcat keeps RRULE as text without expanding it and drops cancelled events
(cli-core `src/calendar/ics-envelope.ts`). The files stay as Google writes them; I1 and T1 count that as an expected
difference, never a fix in the file.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, timedelta
from typing import Any

from wcatbench.datasets.memory_r3.export.common import (
    EXPORTED_AT,
    Entry,
    Inputs,
    World,
    at,
    file_safe,
    local,
    meta,
    native,
    pick,
    rel,
    write_text,
)

VTIMEZONE = [
    "BEGIN:VTIMEZONE",
    "TZID:Europe/London",
    "X-LIC-LOCATION:Europe/London",
    "BEGIN:DAYLIGHT",
    "TZOFFSETFROM:+0000",
    "TZOFFSETTO:+0100",
    "TZNAME:BST",
    "DTSTART:19700329T010000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
    "END:DAYLIGHT",
    "BEGIN:STANDARD",
    "TZOFFSETFROM:+0100",
    "TZOFFSETTO:+0000",
    "TZNAME:GMT",
    "DTSTART:19701025T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
    "END:STANDARD",
    "END:VTIMEZONE",
]


def escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def fold(line: str) -> str:
    """RFC 5545 §3.1: lines over 75 octets continue on the next line after a space."""
    data = line.encode()
    if len(data) <= 75:
        return line
    parts: list[str] = []
    start = 0
    while start < len(data):
        end = min(len(data), start + (75 if not parts else 74))
        while end < len(data) and (data[end] & 0xC0) == 0x80:
            end -= 1
        parts.append(data[start:end].decode())
        start = end
    return "\r\n ".join(parts)


def stamp(value: str, all_day: bool = False) -> str:
    if all_day:
        return f";VALUE=DATE:{local(value):%Y%m%d}"
    return f";TZID=Europe/London:{local(value):%Y%m%dT%H%M%S}"


def utc(value: str) -> str:
    return f"{at(value).astimezone(UTC):%Y%m%dT%H%M%SZ}"


def split_text(record: dict[str, Any]) -> tuple[str, str]:
    """SUMMARY is the subject when the record has one, else the text's first line; DESCRIPTION is the rest."""
    info, text = meta(record), str(record.get("text") or "")
    title = info.get("subject") or info.get("title")
    if title:
        return str(title), text
    first, _, rest = text.partition("\n")
    return first.strip(), rest.strip()


def end_of(record: dict[str, Any], all_day: bool) -> str:
    """DTEND: the spec's end, else start plus the slot's length; an all-day event ends the next day (exclusive)."""
    given = pick(record, "end")
    if given:
        return str(given)
    start = local(record["timestamp"])
    if all_day:
        return (start + timedelta(days=1)).isoformat()
    minutes = pick(record, "duration_min")
    seconds = int(minutes) * 60 if minutes is not None else int(pick(record, "duration_s") or 1800)
    return (start + timedelta(seconds=seconds)).isoformat()


def created_times(records: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Record id → (CREATED, LAST-MODIFIED). A series and its overrides share the CREATED Google gave the series,
    2 to 23 days before its first start (fixed by the UID, so the same at every size) and before the export. An
    override or a cancellation was edited later, before its instance."""
    first: dict[str, str] = {}
    for record in records:
        uid = str(native(record)["uid"])
        first[uid] = min(first.get(uid, record["timestamp"]), record["timestamp"])
    out = {}
    for record in records:
        nat = native(record)
        uid = str(nat["uid"])
        seed = int(hashlib.sha256(uid.encode()).hexdigest()[:8], 16)
        given = nat.get("created")
        made = at(str(given)) if given else at(first[uid]) - timedelta(days=2 + seed % 22, minutes=seed % 600)
        made = min(made, EXPORTED_AT - timedelta(days=1))
        edited = made
        if nat.get("recurrence_id") or str(pick(record, "status") or "").upper() == "CANCELLED":
            later = made + timedelta(hours=1 + seed % 70)
            edited = max(made, min(later, at(record["timestamp"]) - timedelta(hours=1), EXPORTED_AT))
        out[record["id"]] = (made.isoformat(), edited.isoformat())
    return out


def vevent(record: dict[str, Any], world: World, prefer: str, created: str, modified: str | None = None) -> list[str]:
    nat, info = native(record), meta(record)
    all_day = bool(pick(record, "all_day"))
    summary, description = split_text(record)
    lines = [
        "BEGIN:VEVENT",
        f"DTSTART{stamp(record['timestamp'], all_day)}",
        f"DTEND{stamp(end_of(record, all_day), all_day)}",
    ]
    # An override (RECURRENCE-ID) is one instance: the series' rule and exceptions belong to the master only.
    if info.get("rrule") and not nat.get("recurrence_id"):
        lines.append(f"RRULE:{str(info['rrule']).removeprefix('RRULE:')}")
        lines += [f"EXDATE{stamp(day, all_day)}" for day in nat.get("exdate") or []]
    lines.append(f"DTSTAMP:{utc(EXPORTED_AT.isoformat())}")
    organizer = world.address(str(nat.get("organizer") or "owner"), prefer)
    lines.append(f"ORGANIZER;CN={world.name(organizer)}:mailto:{organizer}")
    lines.append(f"UID:{nat['uid']}")
    if nat.get("recurrence_id"):
        lines.append(f"RECURRENCE-ID{stamp(nat['recurrence_id'], all_day)}")
    for who in info.get("attendees") or []:
        address = world.address(str(who), prefer)
        name = world.name(address)
        lines.append(
            f"ATTENDEE;CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED;CN={name};X-NUM-GUESTS=0:mailto:{address}"
        )
    lines += [
        f"CREATED:{utc(created)}",
        f"DESCRIPTION:{escape(description)}",
        f"LAST-MODIFIED:{utc(modified or created)}",
        f"LOCATION:{escape(str(info.get('location') or ''))}",
        f"SEQUENCE:{int(nat.get('sequence') or 0)}",
        f"STATUS:{str(pick(record, 'status') or 'CONFIRMED').upper()}",
        f"SUMMARY:{escape(summary)}",
        "TRANSP:OPAQUE",
        "END:VEVENT",
    ]
    return lines


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    by_calendar: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("calendar"):
        by_calendar[str(record.get("sub") or "work")].append(record)
    for sub, records in sorted(by_calendar.items()):
        # A series' master first, then its overrides, as Google writes them; UID order keeps it stable at every size.
        records.sort(key=lambda r: (str(native(r)["uid"]), native(r).get("recurrence_id") or ""))
        calendar = str(native(records[0]).get("calendar_name") or sub.title())
        newest = max(r["timestamp"] for r in records)
        lines = [
            "BEGIN:VCALENDAR",
            "PRODID:-//Google Inc//Google Calendar 70.9054//EN",
            "VERSION:2.0",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            f"X-WR-CALNAME:{escape(calendar)}",
            "X-WR-TIMEZONE:Europe/London",
            *VTIMEZONE,
        ]
        made = created_times(records)
        for record in records:
            created, modified = made[record["id"]]
            lines += vevent(record, inputs.world, "work" if sub == "work" else "personal", created, modified)
        lines.append("END:VCALENDAR")
        path = write_text(
            inputs.out / "calendar" / f"{file_safe(calendar)}.ics", "\r\n".join(fold(x) for x in lines) + "\r\n", newest
        )
        account = str(records[0].get("account") or f"calendar-{sub}")
        entries.append(
            Entry(
                "calendar",
                account,
                None,
                rel(inputs.out, path),
                [r["id"] for r in records],
                ["wcat", "records", "import", "{path}", "--account", f"import:calendar-{sub}"],
            )
        )
    return entries

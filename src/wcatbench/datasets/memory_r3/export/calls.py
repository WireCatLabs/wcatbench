"""The phone's call log, one file per day unit: the CSV an Android call-log backup app writes (for the ceiling), and
the same calls in WireCat's `event` template, which `wcat records import --type event` reads.

DEV-C: there is no native call-log import in WireCat; the template keeps direction, number, name, start and duration.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from typing import Any

from wcatbench.datasets.memory_r3.export.common import Entry, Inputs, at, local, meta, native, rel, write_text

RAW = ["Name", "Number", "Date", "Time", "Duration", "Type"]
TEMPLATE = ["external_id", "kind", "direction", "phone", "name", "started_at", "duration"]
TYPES = {"in": "Incoming", "out": "Outgoing", "missed": "Missed"}


def table(header: list[str], rows: list[list[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def phone_of(inputs: Inputs, record: dict[str, Any]) -> str:
    given = native(record).get("phone")
    if given:
        return str(given)
    person = inputs.world.person(record.get("author_id"), meta(record).get("counterparty") or record.get("author"))
    return str((person.get("accounts") or {}).get("phone") or "")


def build(inputs: Inputs) -> list[Entry]:
    entries: list[Entry] = []
    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in inputs.of("call"):
        days[local(record["timestamp"]).strftime("%Y-%m-%d")].append(record)
    for day, records in sorted(days.items()):
        records.sort(key=lambda r: r["timestamp"])
        raw, rows = [], []
        for record in records:
            info, when = meta(record), local(record["timestamp"])
            direction = str(info.get("direction") or "in")
            seconds = 0 if direction == "missed" else int(info.get("duration_s") or 0)
            phone = phone_of(inputs, record)
            name = str(info.get("counterparty") or "")
            raw.append([name, phone, f"{when:%d/%m/%Y}", f"{when:%H:%M:%S}", seconds, TYPES[direction]])
            external = (
                native(record).get("external_id")
                or f"{phone.replace(' ', '')}-{int(at(record['timestamp']).timestamp())}"
            )
            rows.append([external, "call", direction, phone, name, when.isoformat(), seconds])
        newest = records[-1]["timestamp"]
        raw_path = write_text(inputs.out / "calls" / "raw" / f"calllog_{day}.csv", table(RAW, raw), newest)
        path = write_text(inputs.out / "calls" / "events" / f"calls_{day}.csv", table(TEMPLATE, rows), newest)
        account = str(records[0].get("account") or "phone")
        ids = [r["id"] for r in records]
        entries += [
            Entry(
                "call",
                account,
                None,
                rel(inputs.out, path),
                ids,
                ["wcat", "records", "import", "{path}", "--type", "event", "--account", "import:phone"],
            ),
            Entry("call-log", account, None, rel(inputs.out, raw_path), ids, None),
        ]
    return entries

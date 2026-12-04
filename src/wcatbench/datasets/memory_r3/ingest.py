"""Ingestion checks on the native files (design §8): I1 (each file imports in a throwaway profile, record count and text
match), T1 (each store's record time equals the spec time, no stub records), T2 (no generator id in anything a
contestant sees) and N6 (a 1x record keeps its native ids and content at 10x).

I1 and T1 run every imports.json entry in one offline jail (runner.Profile), then read the store read-only and match
each corpus record to its stored row by the native id the store keeps. Known WireCat gaps are pre-registered in
EXPECTED and reported apart: they are not failures of the export, and never worked around in the files.
"""

from __future__ import annotations

import json
import mailbox
import os
import re
import shutil
import tempfile
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parseaddr
from pathlib import Path
from typing import Any
from urllib.parse import quote

from wcatbench.datasets.memory_r3.export import IMPORTS, documents, notes, transcripts
from wcatbench.datasets.memory_r3.export.common import Inputs, at, file_safe, local, native, pick
from wcatbench.datasets.memory_r3.export.mail import gmail_decimal
from wcatbench.datasets.memory_r3.export.render import words_of
from wcatbench.datasets.memory_r3.runner import Profile

# Reader engines (unpdf) installed once online; any pin can use them, so a new pin needs no folder of its own.
ENGINES = Path(os.environ.get("WCATBENCH_R3_ENGINES", "/home/leemour/.cache/wcat-bench2/tools/wcat-3.10.24-engines"))
TEXT_FLOOR = 0.98
# Pre-registered differences (WireCat as it ships, tracked apart): checked, counted and reported, never a failure.
EXPECTED = {
    "calendar-cancelled": "BUG-5, pin 3.10.21 only: wcat drops STATUS:CANCELLED events; kept since cli-core 3.12.8",
    "calendar-recurring": "BUG-5, pin 3.10.21 only: RRULE kept as text, one record per VEVENT; expanded since 3.12.8",
    "calendar-expanded": "cli-core >= 3.12.8 stores one row per occurrence: a calendar holds more rows than records",
    "zoom-download-names": "known limit: zoom-cli refuses real Zoom download names, so files are named by START time",
    "search-skips-cancelled": "known limit: wcat word search skips cancelled events (found here by store row)",
    "zoom-minute": "DEV-Z: a .vtt name holds HH:MM, so the store's start is the spec start floored to the minute",
    "payment-search-time": "pins 3.10.21/3.10.23 only: search shows a transaction's import time; "
    "since cli-core 3.12.10 it shows the statement date at 12:00 UTC",
    "slack-search-all": "DEV-S2, pins 3.10.21/3.10.23 only: `wcat search all` leaves Slack out; "
    "in since cli-core 3.12.10",
    "call-no-text": "DEV-C: a call has no text; I1 counts it, the text check skips it",
    "notes-tag-review": "WireCat finding (files-cli 0.6.8): `files sync` exits 1 with tag-review.required when vault "
    "tags differ only by case or form (Easter/easter, repair/repairs); the notes are stored, the tags wait for review",
    "calendar-all-day": "an all-day event (DATE, no zone) is stored at midnight in the machine's zone, not London's",
}
PEER_PREFIX = {
    "private_group": "-",
    "private_supergroup": "-100",
    "public_supergroup": "-100",
    "private_channel": "-100",
    "public_channel": "-100",
}


def path_key(relative: str) -> str:
    """files-cli keys a document by its path in the folder, percent-encoded with `~` for `%`."""
    return quote(relative, safe="").replace("%", "~")


def ms(stamp: str) -> int:
    return int(at(stamp).timestamp() * 1000)


@dataclass
class Row:
    """One stored item as the check reads it back."""

    at: int | None
    text: str
    extra: dict[str, Any] = field(default_factory=dict)


def store_rows(profile: Profile) -> dict[tuple[str, ...], Row]:
    """Every stored item keyed the way the corpus side can rebuild the key from a record's native ids."""
    out: dict[tuple[str, ...], Row] = {}
    for provider, chat, title, ext, sent, text, sender, outgoing in profile.query(
        "SELECT a.provider, c.external_id, c.title, m.external_id, m.sent_at, m.text, m.sender_name, "
        "m.outgoing FROM messages m JOIN chats c ON c.id = m.chat_id JOIN accounts a ON a.id = m.account_id "
        "WHERE m.deleted_at IS NULL"
    ):
        if provider == "telegram":
            out[("telegram", str(chat), str(ext))] = Row(sent, text)
        elif provider == "slack":
            out[("slack", str(ext))] = Row(sent, text)
        else:
            out[("whatsapp", str(title), str(ext))] = Row(sent, text, {"sender": sender, "outgoing": outgoing})
    for ext, sent, body in profile.query("SELECT external_id, sent_at, body_text FROM emails WHERE deleted_at IS NULL"):
        out[("mail", str(ext))] = Row(sent, body or "")
    by_record = {
        (rtype, str(ext)): (etype, eid)
        for rtype, ext, etype, eid in profile.query("SELECT type, external_id, entity_type, entity_id FROM records")
    }
    events = {
        eid: (start, f"{title or ''}\n{description or ''}")
        for eid, start, title, description in profile.query("SELECT id, starts_at, title, description FROM events")
    }
    documents = {
        did: (updated, body or "", path, provider)
        for did, updated, body, path, provider in profile.query(
            "SELECT d.id, d.external_updated_at, d.body, d.external_id, a.provider FROM documents d "
            "JOIN accounts a ON a.id = d.account_id WHERE d.deleted_at IS NULL"
        )
    }
    money = {
        tid: (date, description or "")
        for tid, date, description in profile.query(
            "SELECT id, statement_date, description FROM financial_transactions WHERE deleted_at IS NULL"
        )
    }
    for (_, ext), (etype, eid) in by_record.items():
        if etype == "event" and eid in events:
            out[("event", ext)] = Row(events[eid][0], events[eid][1])
        elif etype == "document" and eid in documents:
            out[("document", ext)] = Row(documents[eid][0], documents[eid][1])
        elif etype == "transaction" and eid in money:
            out[("transaction", ext)] = Row(None, money[eid][1], {"date": money[eid][0]})
    # An Obsidian note's title is its first heading, so a note is keyed by its path in the vault.
    for did, (updated, body, path, provider) in documents.items():
        if provider == "obsidian":
            out[("note", str(path))] = Row(updated, body, {"id": did})
    rows = defaultdict(list)
    for meeting, speaker, text in profile.query(
        "SELECT t.meeting_id, r.speaker_name, r.text FROM meeting_transcript_rows r JOIN meeting_transcripts t "
        "ON t.id = r.meeting_transcript_id ORDER BY r.position"
    ):
        rows[meeting].append(f"{speaker}: {text}" if speaker else str(text or ""))
    for mid, title, started in profile.query("SELECT id, title, started_at FROM meetings WHERE deleted_at IS NULL"):
        out[("zoom", str(title), str(started))] = Row(started, "\n".join(rows[mid]))
    return out


def floor_minute(value: int) -> int:
    return value - value % 60_000


def record_key(record: dict[str, Any], inputs: Inputs, files: dict[str, str]) -> tuple[str, ...]:
    """The store key a record should land under, built from its native ids and the entry's file."""
    nat, kind, sub = native(record), record["kind"], record.get("sub")
    if kind == "message" and sub == "telegram":
        chat_type = str(nat.get("chat_type") or "private_group")
        return ("telegram", f"{PEER_PREFIX.get(chat_type, '')}{nat['chat_id']}", str(nat["message_id"]))
    if kind == "message" and str(sub).startswith("slack"):
        return ("slack", str(nat["ts"]))
    if kind == "message":
        return ("whatsapp", str(record.get("source")))
    if kind == "mail":
        return ("mail", gmail_decimal(nat["gmail_id"]))
    if kind == "calendar":
        rid = nat.get("recurrence_id")
        suffix = f"/{at(rid).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z')}" if rid else ""
        return ("event", f"{nat['uid']}{suffix}")
    if kind == "call":
        phone = str(nat.get("phone") or "").replace(" ", "")
        return ("event", str(nat.get("external_id") or f"{phone}-{int(at(record['timestamp']).timestamp())}"))
    if kind == "payment":
        return ("transaction", str(nat["external_id"]))
    if kind == "note":
        return ("note", files[record["id"]])
    if kind == "transcript" and sub == "zoom":
        return ("zoom", transcripts.topic_of(record).replace("-", " "), str(floor_minute(ms(record["timestamp"]))))
    return ("document", path_key(relative_file(record, inputs, files)))


def file_paths(inputs: Inputs) -> dict[str, str]:
    """Where the exporter put each document and note, decided over all of a size's records at once."""
    found = {rid: str(path) for rid, path in documents.paths(inputs.of("document")).items()}
    return found | notes.paths(inputs.of("note"))


def relative_file(record: dict[str, Any], inputs: Inputs, files: dict[str, str]) -> str:
    """The file's path inside the folder its entry imports, as files-cli keys it."""
    if record["kind"] == "document":
        return files[record["id"]]
    if record["kind"] == "task":
        return f"{file_safe(str(native(record)['key']))}.md"
    return transcripts.recording_name(record, str(inputs.world.owner["name"]))


def word_recall(source: str, stored: str) -> tuple[int, int]:
    want = words_of(source)
    have = set(words_of(stored))
    return sum(1 for w in want if w in have), len(want)


def result(
    check: str, passed: bool, value: Any, n: int, threshold: str, problems: list[Any], **extra: Any
) -> dict[str, Any]:
    return {
        "id": check,
        "pass": passed,
        "threshold": threshold,
        "value": value,
        "n": n,
        "problems": problems[:200],
    } | extra


def run_imports(inputs: Inputs, root: Path, engines: Path | None) -> tuple[Profile, list[dict[str, Any]]]:
    profile = Profile(root=root, native=inputs.out, engines=engines if engines and engines.exists() else None)
    log = []
    for entry in json.loads((inputs.out / IMPORTS).read_text()):
        if not entry.get("command"):
            continue
        calls = profile.entry(entry)
        last = calls[-1]
        item = last.reply.get("item") or {}
        log.append(
            {
                "kind": entry["kind"],
                "path": entry.get("path"),
                "exit": last.code,
                "runs": len(calls),
                "seconds": round(sum(c.seconds for c in calls), 2),
                "records": len(entry.get("records") or []),
                "reported": reported_count(item),
                "error": (last.reply.get("error") or {}).get("message"),
                "skipped": item.get("skipped") or [],
                "warnings": item.get("warnings") or [],
                "failed": sorted({str(f.get("reason_id") or f.get("code")) for f in item.get("failed") or []}),
            }
        )
    return profile, log


def reported_count(item: dict[str, Any]) -> Any:
    for key in ("created", "saved", "meetings", "transcript_rows"):
        if isinstance(item.get(key), int):
            return item[key]
    messages = item.get("messages") or item.get("added") or {}
    return messages.get("new", messages.get("messages")) if isinstance(messages, dict) else None


TAG_REVIEW = "tag-review.required"
MEDIA_ROW = re.compile(r"\s*‎?(?:<Media omitted>|<attached: )")


def match(inputs: Inputs, stored: dict[tuple[str, ...], Row]) -> list[dict[str, Any]]:
    """One line per corpus record: its stored row (or none), the time and text comparison, and any expected
    difference that explains a miss."""
    entries = json.loads((inputs.out / IMPORTS).read_text())
    entry_of = {rid: e for e in entries if e.get("command") for rid in e["records"]}
    whatsapp: dict[str, list[tuple[tuple[str, ...], Row]]] = defaultdict(list)
    for stored_key, stored_row in stored.items():
        if stored_key[0] == "whatsapp":
            whatsapp[stored_key[1]].append((stored_key, stored_row))
    used: set[tuple[str, ...]] = set()
    files = file_paths(inputs)
    lines = []
    for record in sorted(inputs.records, key=lambda r: r["timestamp"]):
        entry = entry_of.get(record["id"])
        if entry is None:
            lines.append({"id": record["id"], "kind": record["kind"], "found": False, "why": "no imports.json entry"})
            continue
        key = record_key(record, inputs, files)
        want_ms, tolerance, expected = ms(record["timestamp"]), 1000, None
        row: Row | None
        if record["kind"] == "message" and record.get("sub") == "whatsapp":
            candidates = [
                (k, r)
                for k, r in whatsapp[key[1]]
                if k not in used and r.at == want_ms and (record.get("text") or "").strip() in (r.text or "")
            ]
            # An empty (media-only) text is contained in every row: take the exact text first, then a media row for
            # a media record, then the shortest, so it never takes a same-minute row that a worded record needs.
            text = (record.get("text") or "").strip()
            candidates.sort(
                key=lambda c: (
                    (c[1].text or "").strip() != text,
                    not text and not MEDIA_ROW.match(c[1].text or ""),
                    len(c[1].text or ""),
                )
            )
            found = candidates[0] if candidates else None
            key, row = (found[0], found[1]) if found else (key, None)
        else:
            row = stored.get(key)
            if row is None and record["kind"] == "calendar" and len(key) == 2:
                # cli-core >= 3.12.8 expands a series: its master is stored as its first instance, `uid/<start UTC>`.
                # An all-day series keeps its DATE: the first instance sits at UTC midnight of the local day.
                if pick(record, "all_day"):
                    first = f"{local(record['timestamp']):%Y-%m-%d}T00:00:00.000Z"
                else:
                    first = at(record["timestamp"]).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                key = ("event", f"{key[1]}/{first}")
                row = stored.get(key)
            if record["kind"] == "transcript" and record.get("sub") == "zoom":
                want_ms, expected = floor_minute(want_ms), "zoom-minute"
            if record["kind"] == "calendar" and pick(record, "all_day") and row is not None and row.at is not None:
                # A DATE value has no zone: wcat places it at midnight in the machine's zone (UTC in this jail).
                day = local(record["timestamp"]).date()
                floating = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)
                if int(row.at) == floating:
                    want_ms, expected = floating, "calendar-all-day"
        if row is not None:
            used.add(key)
        line: dict[str, Any] = {
            "id": record["id"],
            "kind": record["kind"],
            "sub": record.get("sub"),
            "key": list(key),
            "found": row is not None,
        }
        if row is None:
            if record["kind"] == "calendar" and str(pick(record, "status") or "").upper() == "CANCELLED":
                line["expected"] = "calendar-cancelled"
            lines.append(line)
            continue
        if record["kind"] == "payment":
            line["time_ok"] = row.extra.get("date") == local(record["timestamp"]).strftime("%Y-%m-%d")
        elif row.at is None:
            line["time_ok"] = False
        else:
            line["time_ok"] = abs(int(row.at) - want_ms) < tolerance
            line["delta_s"] = round((int(row.at) - ms(record["timestamp"])) / 1000)
        if expected:
            line["expected"] = expected
        if record["kind"] != "call":
            hit, total = word_recall(str(record.get("text") or ""), row.text or "")
            line |= {"words": total, "words_found": hit, "stored_empty": not (row.text or "").strip()}
        lines.append(line)
    return lines


def by_kind(lines: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for line in lines:
        name = f"{line['kind']}/{line.get('sub')}"
        part = out.setdefault(
            name, {"records": 0, "found": 0, "expected_missing": 0, "time_ok": 0, "words": 0, "words_found": 0}
        )
        part["records"] += 1
        part["found"] += int(line["found"])
        part["expected_missing"] += int(not line["found"] and "expected" in line)
        part["time_ok"] += int(bool(line.get("time_ok")))
        part["words"] += line.get("words", 0)
        part["words_found"] += line.get("words_found", 0)
    for part in out.values():
        part["text_ratio"] = round(part["words_found"] / part["words"], 4) if part["words"] else None
    return out


def stored_counts(profile: Profile) -> Counter[tuple[str, ...]]:
    """Rows of each record type per store account. The CLIs' own `created` counts also count the people an import
    adds (a calendar's attendees, a chat's senders), so the check counts rows in the store instead."""
    counts: Counter[tuple[str, ...]] = Counter()
    for provider, ext, n in profile.query(
        "SELECT a.provider, a.external_id, count(*) FROM messages m JOIN accounts a ON a.id = m.account_id "
        "WHERE m.deleted_at IS NULL GROUP BY 1, 2"
    ):
        counts[("message", str(provider), str(ext))] = n
    for ext, n in profile.query(
        "SELECT a.external_id, count(*) FROM emails e JOIN accounts a ON a.id = e.account_id "
        "WHERE e.deleted_at IS NULL GROUP BY 1"
    ):
        counts[("mail", str(ext))] = n
    for provider, ext, n in profile.query(
        "SELECT a.provider, a.external_id, count(*) FROM documents d JOIN accounts a ON a.id = d.account_id "
        "WHERE d.deleted_at IS NULL GROUP BY 1, 2"
    ):
        counts[("document", "obsidian") if provider == "obsidian" else ("document", str(provider), str(ext))] = n
    for rtype, ext, n in profile.query(
        "SELECT r.type, a.external_id, count(*) FROM records r JOIN accounts a ON a.id = r.account_id "
        "WHERE r.type IN ('event', 'transaction') GROUP BY 1, 2"
    ):
        counts[(str(rtype), str(ext))] = n
    counts[("zoom",)] = sum(n for (n,) in profile.query("SELECT count(*) FROM meetings WHERE deleted_at IS NULL"))
    return counts


def bucket(record: dict[str, Any], inputs: Inputs) -> tuple[str, ...]:
    """The store account a record's import lands in (the `--account` names the exporters pass)."""
    kind, sub = record["kind"], str(record.get("sub"))
    accounts = inputs.world.owner.get("accounts") or {}
    if kind == "message" and sub == "telegram":
        return ("message", "telegram", str(accounts.get("telegram_id")))
    if kind == "message" and sub.startswith("slack"):
        ids = accounts.get("slack_user_id") or {}
        return ("message", "slack", str(ids.get(sub.removeprefix("slack-")) if isinstance(ids, dict) else ids))
    if kind == "message":
        return ("message", "import", "whatsapp")
    if kind == "mail":
        info = inputs.world.accounts.get(str(record.get("account"))) or {}
        return ("mail", str(info.get("address") or inputs.world.email(inputs.world.owner, sub)))
    fixed = {
        "calendar": ("event", f"calendar-{sub}"),
        "call": ("event", "phone"),
        "payment": ("transaction", "bank"),
        "document": ("document", "import", sub),
        "task": ("document", "import", "tracker"),
        "note": ("document", "obsidian"),
    }
    if kind in fixed:
        return fixed[kind]
    return ("zoom",) if sub == "zoom" else ("document", "phone", "recorder")


def event_uids(profile: Profile) -> dict[str, set[str]]:
    """The calendar UIDs behind each account's stored events (an expanded instance is `uid/<start>`)."""
    out: dict[str, set[str]] = defaultdict(set)
    for ext, external in profile.query(
        "SELECT a.external_id, r.external_id FROM records r JOIN accounts a ON a.id = r.account_id "
        "WHERE r.type = 'event'"
    ):
        out[str(ext)].add(str(external).split("/", 1)[0])
    return out


def count_rows(
    lines: list[dict[str, Any]],
    inputs: Inputs,
    stored: Counter[tuple[str, ...]],
    uids: dict[str, set[str]] | None = None,
) -> list[dict[str, Any]]:
    """Per store account: corpus records (minus pre-registered drops) against the rows the store holds. A calendar
    whose series wcat expanded (cli-core >= 3.12.8) holds more rows than records: it passes when every record is
    found and every stored event comes from one of the file's UIDs (`calendar-expanded`)."""
    by_id = {r["id"]: r for r in inputs.records}
    want: Counter[tuple[str, ...]] = Counter()
    for line in lines:
        if line["found"] or "expected" not in line:
            want[bucket(by_id[line["id"]], inputs)] += 1
    known: dict[str, set[str]] = defaultdict(set)
    missing: Counter[tuple[str, ...]] = Counter()
    for line in lines:
        record = by_id[line["id"]]
        if record["kind"] == "calendar":
            known[f"calendar-{record.get('sub')}"].add(str(native(record)["uid"]))
            missing[bucket(record, inputs)] += int(not line["found"])
    out = []
    for key in sorted(set(want) | {k for k, v in stored.items() if v}):
        expected, have = want[key], stored.get(key, 0)
        count: dict[str, Any] = {"store": list(key), "expected": expected, "stored": have, "ok": expected == have}
        account = key[1] if key[0] == "event" else ""
        if have > expected and account in known and uids is not None:
            from_file = uids.get(account, set()) <= known[account]
            count |= {"ok": from_file and not missing[key], "expected": "calendar-expanded", "records": expected}
        out.append(count)
    return out


def i1(lines: list[dict[str, Any]], log: list[dict[str, Any]], counts: list[dict[str, Any]]) -> dict[str, Any]:
    refused = [e for e in log if e["exit"] != 0 and e["failed"] and set(e["failed"]) <= {TAG_REVIEW}]
    for entry in refused:
        entry["expected"] = "notes-tag-review"
    problems: list[Any] = [e for e in log if (e["exit"] != 0 and e not in refused) or e["warnings"] or e["skipped"]]
    problems += [{"why": "stored rows differ from records", **c} for c in counts if not c["ok"]]
    problems += [
        {"id": x["id"], "kind": x["kind"], "why": "not in store"}
        for x in lines
        if not x["found"] and "expected" not in x
    ]
    kinds = by_kind(lines)
    short = {
        k: v["text_ratio"] for k, v in kinds.items() if v["text_ratio"] is not None and v["text_ratio"] < TEXT_FLOOR
    }
    problems += [{"kind": k, "why": f"text ratio {v} < {TEXT_FLOOR}"} for k, v in short.items()]
    return result(
        "I1",
        not problems,
        {"by_kind": kinds, "counts": counts},
        len(lines),
        "every file exits 0; per store account, stored rows = records exactly (pre-registered drops apart); every "
        "record found; per kind, share of the source's words "
        f"(Markdown and table syntax removed on both sides) found in the stored text >= {TEXT_FLOOR}",
        problems,
        imports=log,
        expected=EXPECTED,
    )


def t1(lines: list[dict[str, Any]]) -> dict[str, Any]:
    found = [x for x in lines if x["found"]]
    problems = [
        {"id": x["id"], "kind": x["kind"], "sub": x.get("sub"), "delta_s": x.get("delta_s")}
        for x in found
        if not x.get("time_ok")
    ]
    stubs = [{"id": x["id"], "kind": x["kind"]} for x in found if x.get("stored_empty") and x.get("words")]
    return result(
        "T1",
        not problems and not stubs,
        {"time_ok": len(found) - len(problems), "stubs": len(stubs)},
        len(found),
        "stored time = spec time (1 s; minute floor where the format has minutes only; statement day for payments); "
        "no stored row with empty text for a record with text",
        problems + stubs,
        expected={k: EXPECTED[k] for k in ("zoom-minute", "payment-search-time", "calendar-all-day")},
    )


TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
PARTS = re.compile(r"[-_]")


WORLD_LISTS = ("people", "orgs", "containers", "mail_senders", "arcs", "subjects", "projects")
TEXT_SUFFIXES = (".mbox", ".json", ".ics", ".csv", ".txt", ".md", ".vtt")
ZIP_SUFFIXES = (".zip", ".docx", ".xlsx", ".pptx")


def world_ids(raw: dict[str, Any]) -> set[str]:
    """The generator's own ids for people, organisations, chats, senders, arcs and subjects (`p014`, `ms-pagerbell`,
    `dm-slack-work-p014`). A plain word (`owner`) is left out: it is ordinary text too."""
    found = {str(item["id"]) for name in WORLD_LISTS for item in raw.get(name) or [] if item.get("id")}
    found |= {str(plan["plan"]) for plan in raw.get("fact_plans") or [] if plan.get("plan")}
    return {x for x in found if re.search(r"[\d-]", x)}


def readable(path: Path) -> list[tuple[str, str]]:
    """The text a contestant can read without a renderer: text files, and the members of zips and Office files.
    PDF streams are compressed and are not screened here (their text is the record's, checked by PII and A5)."""
    if path.suffix in TEXT_SUFFIXES:
        return [("", path.read_text(errors="replace"))]
    if path.suffix in ZIP_SUFFIXES:
        with zipfile.ZipFile(path) as archive:
            return [(f"!{n}", archive.read(n).decode(errors="replace")) for n in archive.namelist()]
    return []


LIBRARY = re.compile(r"python|openpyxl|xlsxwriter|reportlab|pypdf|fpdf|steve canny|generated (?:by|using)", re.I)
OFFICE_PEOPLE = ("dc:creator", "cp:lastModifiedBy")
OFFICE_TOOLS = ("dc:description", "Application", "Company", "Manager", "Template")
PDF_PEOPLE = ("Author",)
PDF_TOOLS = ("Creator", "Producer", "Subject", "Keywords")


def metadata_fields(path: Path) -> list[tuple[str, str, str]]:
    """(field, value, role) from an Office file's docProps/core.xml and app.xml or a PDF's info dictionary. The role
    is `person` for author fields, `tool` for the fields that name the program which wrote the file."""
    out: list[tuple[str, str, str]] = []
    if path.suffix in (".docx", ".xlsx", ".pptx"):
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            xml = "".join(
                archive.read(n).decode(errors="replace")
                for n in ("docProps/core.xml", "docProps/app.xml")
                if n in names
            )
        for tag in OFFICE_PEOPLE + OFFICE_TOOLS:
            for value in re.findall(rf"<{tag}(?:\s[^>]*)?>([^<]*)</{tag}>", xml):
                out.append((tag, value, "person" if tag in OFFICE_PEOPLE else "tool"))
    elif path.suffix == ".pdf":
        raw = path.read_bytes()
        for key in PDF_PEOPLE + PDF_TOOLS:
            for value in re.findall(rb"/" + key.encode() + rb"\s*\(((?:[^()\\]|\\.)*)\)", raw):
                out.append((key, value.decode("latin-1"), "person" if key in PDF_PEOPLE else "tool"))
    return out


DOMAIN = re.compile(r"@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def on_domain(domain: str, own: str) -> bool:
    return domain == own or domain.endswith(f".{own}")


def mail_header_domains(inputs: Inputs) -> list[dict[str, str]]:
    """BUG-6: an automated mail (a Gmail category tab) has its Message-ID on its From domain, and no header names the
    domain of another sender, as a mail written from another sender's template would."""
    mails = []
    for path in sorted((inputs.out / "mail").rglob("*.mbox")):
        box = mailbox.mbox(path, create=False)
        try:
            mails += [(str(path.relative_to(inputs.out)), message) for message in box]
        finally:
            box.close()
    automated = [(rel, m) for rel, m in mails if "Category " in str(m.get("X-Gmail-Labels") or "")]
    owners = {domain_of(str(m.get("Delivered-To") or "")) for _, m in automated}
    senders = {domain_of(str(m.get("From") or "")) for _, m in automated} - owners
    problems = []
    for rel, mail in automated:
        own = domain_of(str(mail.get("From") or ""))
        where = f"{rel}!{mail.get('Message-ID')}"
        if not on_domain(domain_of(str(mail.get("Message-ID") or "")), own):
            problems.append({"path": where, "id": str(mail.get("Message-ID")), "where": "header.Message-ID"})
        for name, value in mail.items():
            for found in {d.lower() for d in DOMAIN.findall(str(value))}:
                if not on_domain(found, own) and any(on_domain(found, other) for other in senders - {own}):
                    problems.append({"path": where, "id": found, "where": f"header.{name}"})
    return problems


ANDROID_LINE = re.compile(r"^\d\d/\d\d/\d{4}, \d\d:\d\d - ")
ANDROID_MEDIA = re.compile(r"\b(?:IMG|VID|PTT|AUD|STK|DOC)-\d{8}-WA\d{4}|<Media omitted>")


def whatsapp_platforms(inputs: Inputs) -> list[dict[str, str]]:
    """The persona has one phone: every WhatsApp export has one platform's shape. iPhone: a zip with `_chat.txt`,
    `[dd/mm/yyyy, HH:MM:SS] ` lines and iPhone media names; an Android file, line or media name is a mix."""
    problems = []
    for path in sorted((inputs.out / "whatsapp").glob("*")) if (inputs.out / "whatsapp").exists() else []:
        rel = str(path.relative_to(inputs.out))
        if path.suffix != ".zip":
            problems.append({"path": rel, "id": path.suffix, "where": "whatsapp.platform"})
            continue
        with zipfile.ZipFile(path) as archive:
            text = archive.read("_chat.txt").decode() if "_chat.txt" in archive.namelist() else ""
        if not text:
            problems.append({"path": rel, "id": "_chat.txt", "where": "whatsapp.platform"})
        for line in text.splitlines():
            if ANDROID_LINE.match(line) or ANDROID_MEDIA.search(line):
                problems.append({"path": rel, "id": line[:60], "where": "whatsapp.platform"})
    return problems


def domain_of(header: str) -> str:
    address = parseaddr(header)[1] or header
    return address.strip("<> ").rsplit("@", 1)[-1].lower()


def t2(inputs: Inputs) -> dict[str, Any]:
    """No record id, unit id or world id (person, organisation, chat, sender, arc) in a path, file name, identifier
    or file content a contestant sees. imports.json is the harness's file, never mounted for a contestant."""
    ids = {r["id"] for r in inputs.records}
    units = {str(r.get("unit")) for r in inputs.records}
    banned = ids | units | world_ids(inputs.world.raw)
    raw = inputs.world.raw
    people = {str(p["name"]) for p in raw.get("people") or []} | {str(s["name"]) for s in raw.get("mail_senders") or []}

    def tokens(text: str) -> set[str]:
        # Every word-or-dash run, and each dash-free part of it, checked against the banned ids: one pass per file.
        found: set[str] = set()
        for run in set(TOKEN.findall(text)):
            found |= {run, *PARTS.split(run)} & banned
            found |= {run.lower()} & ids
        return found

    problems: list[dict[str, str]] = []
    for path in sorted(inputs.out.rglob("*")):
        rel = str(path.relative_to(inputs.out))
        if rel == IMPORTS or not path.is_file():
            continue
        problems += [{"path": rel, "id": token, "where": "path"} for token in sorted(tokens(rel))]
        for member, text in readable(path):
            problems += [{"path": rel + member, "id": token, "where": "content"} for token in sorted(tokens(text))]
        for key, value, role in metadata_fields(path):
            if LIBRARY.search(value) or (role == "person" and value and value not in people):
                problems.append({"path": rel, "id": value, "where": f"metadata.{key}"})
    problems += mail_header_domains(inputs)
    problems += whatsapp_platforms(inputs)
    for record in inputs.records:
        nat = native(record)
        for name in ("message_id", "gmail_id", "thrid", "uid", "ts", "external_id", "key", "chat_id"):
            value = str(nat.get(name) or "")
            if value and (record["id"] in value or str(record.get("unit")) in value):
                problems.append({"path": "", "id": record["id"], "where": f"native.{name}"})
    return result(
        "T2", not problems, len(problems), len(ids), "0 generator ids in paths, names or identifiers", problems
    )


COMPARED = ("text", "timestamp", "author", "thread", "reply_to", "kind", "sub", "account", "source")


def n6(data: Path) -> dict[str, Any]:
    """A 1x record has the same native ids, reply target, thread, text, time and author at 10x; for WhatsApp, chat,
    time, sender and text. Corpus level, plus the native files' own ids rebuilt from each size's records."""
    small_inputs, large_inputs = Inputs.load(data, "1x"), Inputs.load(data, "10x")
    small = {r["id"]: r for r in small_inputs.records}
    large = {r["id"]: r for r in large_inputs.records}
    problems: list[dict[str, Any]] = []
    # File names are native ids too, and the only ones a size can shift (a taken name gets a suffix).
    small_names, large_names = file_names(small_inputs), file_names(large_inputs)
    problems += [
        {"id": rid, "field": "file name", "1x": name, "10x": large_names.get(rid)}
        for rid, name in small_names.items()
        if large_names.get(rid) != name
    ]
    for rid, one in small.items():
        ten = large.get(rid)
        if ten is None:
            problems.append({"id": rid, "why": "missing at 10x"})
            continue
        for name in COMPARED:
            if one.get(name) != ten.get(name):
                problems.append({"id": rid, "field": name})
        if native(one) != native(ten):
            problems.append({"id": rid, "field": "metadata.native"})
    large_ids = native_ids(data, "10x")
    for name, mine in native_ids(data, "1x").items():
        theirs = large_ids.get(name)
        if theirs is not None and mine != theirs:
            problems.append({"native": name, "why": "native file holds other ids at 10x"})
    return result("N6", not problems, len(problems), len(small), "0 differences", problems)


def file_names(inputs: Inputs) -> dict[str, str]:
    """Each file-per-record name the exporters write: documents, notes, tasks, Zoom and phone recordings."""
    names = file_paths(inputs)
    for record in inputs.of("task") + inputs.of("transcript", "phone-recorder"):
        names[record["id"]] = relative_file(record, inputs, names)
    for record in inputs.of("transcript", "zoom"):
        names[record["id"]] = transcripts.zoom_name(record)
    return names


def native_ids(data: Path, size: str) -> dict[str, Any]:
    """Ids as the exported files hold them, by record: Telegram message ids and replies, Gmail ids and threads."""
    out: dict[str, Any] = {}
    folder = data / "native" / size
    result_json = folder / "telegram" / "DataExport" / "result.json"
    if result_json.exists():
        for chat in json.loads(result_json.read_text())["chats"]["list"]:
            for message in chat["messages"]:
                out[f"tg:{chat['id']}:{message['id']}"] = [message.get("reply_to_message_id"), message.get("text")]
    for mbox in folder.glob("mail/*/Takeout/Mail/*.mbox"):
        for block in mbox.read_text().split("\nFrom ")[0:]:
            head = block.split("\n\n", 1)[0]
            gid = re.match(r"(?:From )?(\d+)@xxx", head)
            if gid:
                out[f"mail:{gid.group(1)}"] = re.findall(r"^(?:X-GM-THRID|Message-ID|In-Reply-To): .*$", head, re.M)
    return out


def run_all(data: Path, size: str, engines: Path | None = ENGINES, keep: Path | None = None) -> dict[str, Any]:
    inputs = Inputs.load(data, size)
    root = keep or Path(tempfile.mkdtemp(prefix="r3-i1-"))
    try:
        profile, log = run_imports(inputs, root, engines)
        lines = match(inputs, store_rows(profile))
        counts = count_rows(lines, inputs, stored_counts(profile), event_uids(profile))
    finally:
        if keep is None:
            shutil.rmtree(root, ignore_errors=True)
    results = {"I1": i1(lines, log, counts), "T1": t1(lines), "T2": t2(inputs)}
    if (data / "corpus" / "10x" / "corpus.jsonl").exists() and (data / "corpus" / "1x" / "corpus.jsonl").exists():
        results["N6"] = n6(data)
    out = data / "checks" / size
    out.mkdir(parents=True, exist_ok=True)
    for name, value in results.items():
        (out / f"{name}.json").write_text(json.dumps(value | {"at": datetime.now(UTC).isoformat()}, indent=1))
    (out / "I1-records.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return results

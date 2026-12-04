"""Ingestion checks on the native files (design §8): I1 (each file imports in a throwaway profile, record count and text
match), T1 (each store's record time equals the spec time, no stub records), T2 (no generator id in anything a
contestant sees) and N6 (a 1x record keeps its native ids and content at 10x).

I1 and T1 run every imports.json entry in one offline jail (runner.Profile), then read the store read-only and match
each corpus record to its stored row by the native id the store keeps. Known WireCat gaps are pre-registered in
EXPECTED and reported apart: they are not failures of the export, and never worked around in the files.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from wcatbench.datasets.memory_r3.export import IMPORTS, documents, notes, transcripts
from wcatbench.datasets.memory_r3.export.common import Inputs, at, file_safe, local, native, pick
from wcatbench.datasets.memory_r3.export.mail import gmail_decimal
from wcatbench.datasets.memory_r3.export.render import words_of
from wcatbench.datasets.memory_r3.export.whatsapp import is_iphone
from wcatbench.datasets.memory_r3.runner import TOOLS, Profile

ENGINES = Path(f"{TOOLS}-engines")
TEXT_FLOOR = 0.98
# Pre-registered differences (WireCat as it ships, tracked apart): checked, counted and reported, never a failure.
EXPECTED = {
    "calendar-cancelled": "BUG-5: wcat drops STATUS:CANCELLED events (cli-core ics-envelope); fixed apart",
    "calendar-recurring": "BUG-5: RRULE kept as text, instances not expanded; one record per VEVENT is checked",
    "zoom-minute": "DEV-Z: a .vtt name holds HH:MM, so the store's start is the spec start floored to the minute",
    "whatsapp-minute": "Android export lines hold HH:MM only: the store's time is the spec time floored to the minute",
    "payment-search-time": "wcat search shows a transaction's import time, not its statement date (WireCat finding)",
    "call-no-text": "DEV-C: a call has no text; I1 counts it, the text check skips it",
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
        did: (updated, body or "", title, provider)
        for did, updated, body, title, provider in profile.query(
            "SELECT d.id, d.external_updated_at, d.body, d.title, a.provider FROM documents d "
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
    for did, (updated, body, title, provider) in documents.items():
        if provider == "obsidian":
            out[("note", str(title))] = Row(updated, body, {"id": did})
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
        return ("note", Path(files[record["id"]]).stem)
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
            }
        )
    return profile, log


def reported_count(item: dict[str, Any]) -> Any:
    for key in ("created", "saved", "meetings", "transcript_rows"):
        if isinstance(item.get(key), int):
            return item[key]
    messages = item.get("messages") or item.get("added") or {}
    return messages.get("new", messages.get("messages")) if isinstance(messages, dict) else None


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
            iphone = is_iphone(str(record.get("source")), [record])
            want = want_ms if iphone else floor_minute(want_ms)
            expected = None if iphone else "whatsapp-minute"
            candidates = [
                (k, r)
                for k, r in whatsapp[key[1]]
                if k not in used and r.at == want and (record.get("text") or "").strip() in (r.text or "")
            ]
            found = candidates[0] if candidates else None
            key, row = (found[0], found[1]) if found else (key, None)
            want_ms = want
        else:
            row = stored.get(key)
            if record["kind"] == "transcript" and record.get("sub") == "zoom":
                want_ms, expected = floor_minute(want_ms), "zoom-minute"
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


def i1(lines: list[dict[str, Any]], log: list[dict[str, Any]]) -> dict[str, Any]:
    problems: list[Any] = [e for e in log if e["exit"] != 0]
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
        {"by_kind": kinds},
        len(lines),
        "every file exits 0; every record found (pre-registered gaps apart); per kind, share of the source's words "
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
        expected={k: EXPECTED[k] for k in ("zoom-minute", "whatsapp-minute", "payment-search-time")},
    )


HEX_ID = re.compile(r"\b[0-9a-f]{10}\b")
UNIT_ID = re.compile(r"\bu-[a-z]+-\d+\b")


def t2(inputs: Inputs) -> dict[str, Any]:
    """No record id, unit id or other generator id in a path, file name or identifier header a contestant sees.
    imports.json is the harness's file and is never mounted for a contestant, so it is not scanned."""
    ids = {r["id"] for r in inputs.records}
    units = {str(r.get("unit")) for r in inputs.records}
    problems: list[dict[str, str]] = []
    for path in sorted(inputs.out.rglob("*")):
        rel = str(path.relative_to(inputs.out))
        if rel == IMPORTS or not path.is_file():
            continue
        for token in set(HEX_ID.findall(rel.lower())) & ids:
            problems.append({"path": rel, "id": token, "where": "path"})
        for token in UNIT_ID.findall(rel):
            problems.append({"path": rel, "id": token, "where": "path"})
        if path.suffix in (".mbox", ".json", ".ics", ".csv", ".txt", ".md", ".vtt"):
            text = path.read_text(errors="replace")
            for token in (set(HEX_ID.findall(text)) & ids) | (set(UNIT_ID.findall(text)) & units):
                problems.append({"path": rel, "id": token, "where": "content"})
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
    small = {r["id"]: r for r in Inputs.load(data, "1x").records}
    large = {r["id"]: r for r in Inputs.load(data, "10x").records}
    problems: list[dict[str, Any]] = []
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
    for name, mine in native_ids(data, "1x").items():
        theirs = native_ids(data, "10x").get(name)
        if theirs is not None and mine != theirs:
            problems.append({"native": name, "why": "native file holds other ids at 10x"})
    return result("N6", not problems, len(problems), len(small), "0 differences", problems)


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
    finally:
        if keep is None:
            shutil.rmtree(root, ignore_errors=True)
    results = {"I1": i1(lines, log), "T1": t1(lines), "T2": t2(inputs)}
    if (data / "corpus" / "10x" / "corpus.jsonl").exists() and (data / "corpus" / "1x" / "corpus.jsonl").exists():
        results["N6"] = n6(data)
    out = data / "checks" / size
    out.mkdir(parents=True, exist_ok=True)
    for name, value in results.items():
        (out / f"{name}.json").write_text(json.dumps(value | {"at": datetime.now(UTC).isoformat()}, indent=1))
    (out / "I1-records.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return results

"""Round 2 data as each row receives it: the raw export in real formats (ceiling), wcat's inbox and build, and the
answer-key file (gate-key).

The corpus rows carry a header line per kind (`2025-06-10 · Telegram, чат «…»`, `От: …`, `· звонок, …`). The
exporters parse it back into each format's own fields, so a file looks like what the app writes, with no generator
id in a name or an identifier.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess  # nosec B404
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.header import Header
from email.utils import format_datetime
from pathlib import Path
from typing import Any, ClassVar

from wcatbench.core.errors import PermanentError
from wcatbench.core.jail import INSIDE_HOME, Jail, last_json
from wcatbench.core.types import BatchReceipt, Record
from wcatbench.stores.wcat import MESSAGE_KINDS, NOTE_FOLDERS, PROFILE, WcatStore

APPS = {"Telegram": "telegram", "WhatsApp": "whatsapp", "MAX": "max"}
MESSAGE = re.compile(r"^(?P<day>\S+) · (?P<app>[^,]+), чат «(?P<chat>.*)»\n(?P<name>.+?) \((?P<at>\d\d:\d\d)\): ", re.S)
MAIL = re.compile(r"^(?P<day>\S+) · письмо «(?P<subject>.*?)»\nОт: (?P<from>.*?)\nКому: (?P<to>.*?)\n\n", re.S)
ADDRESS = re.compile(r"^(?P<name>.*?)\s*<(?P<address>[^>]*)>$")
EVENT = re.compile(
    r"^(?P<day>\S+) (?P<start>\d\d:\d\d)–(?P<end>\d\d:\d\d) · событие «(?P<title>.*?)»\nГде: (?P<where>.*?)\n"
    r"Участники: (?P<people>[^\n]*)\n?(?P<body>.*)$",
    re.S,
)
CALL = re.compile(
    r"^(?P<day>\S+) (?P<at>\d\d:\d\d) · звонок, (?P<direction>\S+): (?P<name>.*?), (?P<phone>[^,]*), "
    r"(?P<minutes>\d+) мин (?P<seconds>\d+) с(?:\nПометка: (?P<note>.*))?$",
    re.S,
)
SPOKEN = re.compile(r"^(?P<day>\S+) (?P<at>\d\d:\d\d) · (?P<what>[^\n]*)\n(?P<body>.*)$", re.S)
WRITTEN = re.compile(
    r"^(?P<day>\S+) · (?:документ|заметка) «(?P<title>.*?)» · (?P<author>[^\n]*)\n\n(?P<body>.*)$", re.S
)
TASK = re.compile(
    r"^(?P<day>\S+) · задача «(?P<title>.*?)» · (?P<status>\S+) · исполнитель (?P<assignee>[^\n]*)\n(?P<body>.*)$",
    re.S,
)
PAYMENT = re.compile(
    r"^(?P<day>\S+) · выписка, (?P<direction>\S+) (?P<amount>[\d\s  ]+,\d\d) ₽ · (?P<party>[^\n]*)\n"
    r"Назначение: (?P<purpose>.*)$",
    re.S,
)
UNSAFE = re.compile(r"[/\\\x00-\x1f:*?\"<>|]+")


def load(dataset: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (dataset / "corpus.jsonl").read_text().splitlines() if line.strip()]


KEY_FIXES = Path(__file__).resolve().parents[3] / "configs" / "rounds" / "memory-r2-key-fixes.json"


def key_fixes(dataset: Path) -> dict[str, Any]:
    """Reviewed key corrections per data folder; the generator's own files stay untouched (owner's brief)."""
    fixes: dict[str, Any] = json.loads(KEY_FIXES.read_text()).get(dataset.name, {}) if KEY_FIXES.exists() else {}
    return fixes


def load_keys(dataset: Path) -> dict[str, dict[str, Any]]:
    """key.json by question, with the reviewed fixes applied."""
    keys = {k["question_id"]: dict(k) for k in json.loads((dataset / "key.json").read_text())}
    for qid, fix in key_fixes(dataset).items():
        if qid in keys:
            keys[qid]["sources"] = [*keys[qid]["sources"], *fix.get("add_sources", [])]
            if "answer" in fix:
                keys[qid]["answers"] = [fix["answer"], *keys[qid]["answers"][1:]]
            if "stale_answers" in fix:
                keys[qid]["stale_answers"] = list(fix["stale_answers"])
    return keys


def load_questions(dataset: Path) -> dict[str, dict[str, Any]]:
    """questions.json by id, with reviewed rewordings applied (`ask` in the key fixes)."""
    questions = {q["id"]: dict(q) for q in json.loads((dataset / "questions.json").read_text())}
    for qid, fix in key_fixes(dataset).items():
        if qid in questions and "ask" in fix:
            questions[qid]["text"] = fix["ask"]
    return questions


def load_plan(dataset: Path) -> dict[str, dict[str, Any]]:
    """keys.json (the generator's key slots) by id, with the reviewed fixes applied."""
    path = dataset / "keys.json"
    plan = {k["id"]: dict(k) for k in json.loads(path.read_text())} if path.exists() else {}
    for qid, fix in key_fixes(dataset).items():
        if qid in plan:
            plan[qid]["evidence"] = [*plan[qid].get("evidence", []), *fix.get("add_sources", [])]
            for field in ("answer", "type"):
                if field in fix:
                    plan[qid][field] = fix[field]
            for field in ("value_forms", "stale_forms", "required", "traps", "trap_kinds"):
                if field in fix:
                    plan[qid][field] = list(fix[field])
    return plan


def opaque(salt: str, digits: int = 9) -> int:
    """A stable number that says nothing about the record: a hash of the text, not the generator id."""
    number: int = int(hashlib.sha256(salt.encode()).hexdigest()[:15], 16)
    return int(number % 10**digits + 10 ** (digits - 1))


def safe_name(text: str, taken: set[str], suffix: str) -> str:
    base = UNSAFE.sub(" ", text).strip(" .")[:80].strip() or "file"
    name, n = f"{base}{suffix}", 2
    while name in taken:
        name, n = f"{base} ({n}){suffix}", n + 1
    taken.add(name)
    return name


def when(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(record["timestamp"])


def body_after_header(record: dict[str, Any]) -> str:
    """The text without the first line the corpus adds (date and kind), for formats that hold those as fields."""
    text = str(record["text"])
    kind = record["kind"]
    if kind == "message" and (match := MESSAGE.match(text)):
        return text[match.end() :]
    if kind == "mail" and (match := MAIL.match(text)):
        return text[match.end() :]
    if kind in ("document", "note") and (match := WRITTEN.match(text)):
        return match["body"]
    return text


def world_of(dataset: Path) -> dict[str, Any]:
    """The plan's world file: beside the size folders (data/world) or, for a fixture, inside it."""
    for path in (dataset / "world" / "world.json", dataset.parent / "world" / "world.json"):
        if path.exists():
            return dict(json.loads(path.read_text()))
    return {}


def owner_of(dataset: Path, records: list[dict[str, Any]]) -> tuple[str, str]:
    """The owner's name from the plan, and his address as the mail shows it most often in `Кому`."""
    name = str(world_of(dataset).get("owner", {}).get("name", ""))
    if not name:
        name = Counter(r["author"] for r in records if r["kind"] in ("payment", "calendar")).most_common(1)[0][0]
    to: Counter[str] = Counter()
    for record in records:
        if record["kind"] == "mail" and (match := MAIL.match(record["text"])):
            for part in match["to"].split(", "):
                if (found := ADDRESS.match(part.strip())) and found["name"] == name:
                    to[found["address"]] += 1
    address = to.most_common(1)[0][0] if to else "owner@example.test"
    return name, address


# The raw export, the ceiling row's archive.


def export_archive(dataset: Path, into: Path) -> dict[str, int]:
    """Telegram Desktop `result.json` per chat, WhatsApp `.txt`, MAX as Telegram-style JSON, one mbox, one `.ics`,
    `calls.csv`, `.vtt` per transcript and meeting, documents and notes as Markdown with front matter, a bank
    statement CSV and a tracker JSON. Returns the records written per kind."""
    records = sorted(load(dataset), key=when)
    owner, address = owner_of(dataset, records)
    into.mkdir(parents=True, exist_ok=True)
    written: Counter[str] = Counter()
    chats: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        if record["kind"] == "message":
            chats[(record["metadata"].get("app", "telegram"), record["source"])].append(record)
    taken: set[str] = set()
    for (app, chat), rows in chats.items():
        if app == "whatsapp":
            folder = into / "whatsapp"
            folder.mkdir(exist_ok=True)
            lines = []
            for row in rows:
                stamp = when(row).strftime("%d.%m.%Y, %H:%M")
                lines.append(f"{stamp} - {row['author']}: {body_after_header(row)}")
            (folder / safe_name(f"WhatsApp Chat with {chat}", taken, ".txt")).write_text("\n".join(lines) + "\n")
        else:
            folder = into / ("telegram" if app == "telegram" else "max") / safe_name(chat, taken, "")
            folder.mkdir(parents=True, exist_ok=True)
            kind = rows[0]["metadata"].get("chat_type", "group")
            export = {
                "name": chat,
                "type": {"group": "private_group", "channel": "public_channel", "dialog": "personal_chat"}.get(
                    kind, "private_group"
                ),
                "id": opaque(f"chat:{app}:{chat}"),
                "messages": [
                    {
                        "id": n,
                        "type": "message",
                        "date": when(row).strftime("%Y-%m-%dT%H:%M:%S"),
                        "date_unixtime": str(int(when(row).timestamp())),
                        "from": row["author"],
                        "from_id": f"user{opaque('person:' + str(row['author']))}",
                        "text": body_after_header(row),
                    }
                    for n, row in enumerate(rows, start=1)
                ],
            }
            (folder / "result.json").write_text(json.dumps(export, ensure_ascii=False, indent=1))
        written["message"] += len(rows)
    mail = [r for r in records if r["kind"] == "mail"]
    if mail:
        (into / "mail").mkdir(exist_ok=True)
        (into / "mail" / "mail.mbox").write_text(mbox(mail, owner, address))
        written["mail"] += len(mail)
    events = [r for r in records if r["kind"] == "calendar"]
    if events:
        (into / "calendar").mkdir(exist_ok=True)
        (into / "calendar" / "calendar.ics").write_text(ics(events, owner, address))
        written["calendar"] += len(events)
    calls = [r for r in records if r["kind"] == "call"]
    if calls:
        (into / "calls").mkdir(exist_ok=True)
        (into / "calls" / "calls.csv").write_text(calls_csv(calls))
        written["call"] += len(calls)
    for kind, subfolder in (("transcript", "call-recordings"), ("video", "meetings")):
        names: set[str] = set()
        for record in (r for r in records if r["kind"] == kind):
            (into / subfolder).mkdir(exist_ok=True)
            title = record["metadata"].get("title") or kind
            stamp = when(record).strftime("%Y-%m-%d %H-%M")
            (into / subfolder / safe_name(f"{stamp} {title}", names, ".vtt")).write_text(vtt(record))
            written[kind] += 1
    for kind, subfolder in (("document", "documents"), ("note", "notes")):
        names = set()
        for record in (r for r in records if r["kind"] == kind):
            (into / subfolder).mkdir(exist_ok=True)
            match = WRITTEN.match(record["text"])
            title = match["title"] if match else record["metadata"].get("title", kind)
            author = match["author"] if match else record["author"]
            front = (
                f"---\ntitle: {json.dumps(title, ensure_ascii=False)}\nauthor: {author}\n"
                f"date: {record['timestamp']}\n---\n\n"
            )
            filename = title if title.endswith(".md") else f"{title}.md"
            (into / subfolder / safe_name(filename.removesuffix(".md"), names, ".md")).write_text(
                front + body_after_header(record)
            )
            written[kind] += 1
    payments = [r for r in records if r["kind"] == "payment"]
    if payments:
        (into / "bank").mkdir(exist_ok=True)
        (into / "bank" / "statement.csv").write_text(payments_csv(payments))
        written["payment"] += len(payments)
    tasks = [r for r in records if r["kind"] == "task"]
    if tasks:
        (into / "tracker").mkdir(exist_ok=True)
        (into / "tracker" / "tasks.json").write_text(json.dumps(tasks_json(tasks), ensure_ascii=False, indent=1))
        written["task"] += len(tasks)
    return dict(written)


def mbox(mail: list[dict[str, Any]], owner: str, address: str) -> str:
    blocks = []
    first_of: dict[str, str] = {}
    for record in mail:
        match = MAIL.match(record["text"])
        sender = ADDRESS.match(match["from"].strip()) if match else None
        name = sender["name"] if sender else record["author"]
        sender_address = sender["address"] if sender and sender["address"] else f"{opaque(name)}@mail.example"
        to = match["to"] if match else f"{owner} <{address}>"
        subject = match["subject"] if match else record["metadata"].get("subject", "(без темы)")
        stamp = when(record)
        message_id = f"<{opaque('mid:' + record['text'][:200], 12)}@mail.example>"
        thread = str(record["thread"])
        headers = [
            f"From {opaque('gid:' + message_id, 16)}@xxx "
            + stamp.astimezone(UTC).strftime("%a %b %d %H:%M:%S +0000 %Y"),
            f"X-GM-THRID: {opaque('thread:' + thread, 16)}",
            "X-Gmail-Labels: Inbox",
            f"Message-ID: {message_id}",
            f"From: {Header(name, 'utf-8').encode()} <{sender_address}>",
            f"To: {to_header(to)}",
            f"Subject: {Header(subject, 'utf-8').encode()}",
            f"Date: {format_datetime(stamp)}",
            "MIME-Version: 1.0",
            "Content-Type: text/plain; charset=UTF-8",
            "Content-Transfer-Encoding: 8bit",
        ]
        if thread in first_of:
            headers += [f"In-Reply-To: {first_of[thread]}", f"References: {first_of[thread]}"]
        else:
            first_of[thread] = message_id
        body = "\n".join(
            ">" + line if line.startswith("From ") else line for line in body_after_header(record).splitlines()
        )
        blocks.append("\n".join(headers) + "\n\n" + body + "\n")
    return "\n".join(blocks)


def to_header(to: str) -> str:
    parts = []
    for part in to.split(", "):
        found = ADDRESS.match(part.strip())
        parts.append(f"{Header(found['name'], 'utf-8').encode()} <{found['address']}>" if found else part)
    return ", ".join(parts)


def ics(events: list[dict[str, Any]], owner: str, address: str) -> str:
    def esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Google Inc//Google Calendar 70.9054//EN",
        "CALSCALE:GREGORIAN",
    ]
    for record in events:
        match = EVENT.match(record["text"])
        start = when(record)
        if match:
            end_h, end_m = (int(x) for x in match["end"].split(":"))
            end = start.replace(hour=end_h, minute=end_m)
            if end <= start:
                end += timedelta(days=1)
            title, where, people, body = match["title"], match["where"], match["people"], match["body"].strip()
        else:
            end, title, where, people, body = (
                start + timedelta(hours=1),
                record["metadata"].get("title", ""),
                "",
                "",
                "",
            )
        lines += [
            "BEGIN:VEVENT",
            f"DTSTART:{start.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}",
            f"DTEND:{end.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}",
            f"UID:{opaque('event:' + record['text'][:200], 12)}@google.com",
            f"ORGANIZER;CN={esc(owner)}:mailto:{address}",
            *[
                f"ATTENDEE;CN={esc(p.strip())}:mailto:{opaque(p.strip())}@people.example"
                for p in people.split(",")
                if p.strip()
            ],
            f"SUMMARY:{esc(title)}",
            f"LOCATION:{esc(where)}",
            f"DESCRIPTION:{esc(body)}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def calls_csv(calls: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["date", "time", "direction", "name", "number", "duration_seconds", "note"])
    for record in calls:
        match = CALL.match(record["text"])
        stamp = when(record)
        if match:
            seconds = int(match["minutes"]) * 60 + int(match["seconds"])
            row = [match["direction"], match["name"], match["phone"], seconds, (match["note"] or "").strip()]
        else:
            row = ["", record["author"], "", 0, record["text"]]
        writer.writerow([stamp.strftime("%Y-%m-%d"), stamp.strftime("%H:%M"), *row])
    return out.getvalue()


def vtt(record: dict[str, Any]) -> str:
    match = SPOKEN.match(record["text"])
    body = match["body"] if match else record["text"]
    title = match["what"] if match else ""
    cues = ["WEBVTT", f"NOTE {title} {when(record).strftime('%Y-%m-%d %H:%M')}", ""]
    clock = 0
    for line in body.splitlines():
        if not line.strip():
            continue
        speaker, _, said = line.partition(": ")
        if not said:
            speaker, said = "", line
        length = max(2, len(said) // 15)
        cues += [f"{stamp(clock)} --> {stamp(clock + length)}", f"<v {speaker}>{said}" if speaker else said, ""]
        clock += length + 1
    return "\n".join(cues)


def stamp(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}.000"


def payments_csv(payments: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Дата операции", "Тип", "Сумма", "Валюта", "Контрагент", "Назначение платежа"])
    for record in payments:
        match = PAYMENT.match(record["text"])
        stamp = when(record)
        if match:
            row = [match["direction"], match["amount"].strip(), "RUB", match["party"], match["purpose"].strip()]
        else:
            row = ["", "", "RUB", record["metadata"].get("title", ""), record["text"]]
        writer.writerow([stamp.strftime("%d.%m.%Y %H:%M"), *row])
    return out.getvalue()


def tasks_json(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for record in tasks:
        match = TASK.match(record["text"])
        body = match["body"] if match else record["text"]
        description, _, comments = body.partition("\n\nКомментарии:\n")
        out.append(
            {
                "id": f"TSK-{opaque('task:' + record['text'][:200], 4)}",
                "title": match["title"] if match else record["metadata"].get("title", ""),
                "status": match["status"] if match else "",
                "assignee": match["assignee"] if match else "",
                "creator": record["author"],
                "created_at": record["timestamp"],
                "description": description.strip(),
                "comments": [
                    {"author": line.partition(": ")[0], "text": line.partition(": ")[2]}
                    for line in comments.splitlines()
                    if ": " in line
                ],
            }
        )
    return out


# The answer-key file.


def key_context(dataset: Path, question: str) -> str:
    """The evidence records of one question, as one file: everything the memory knows about it, nothing else."""
    keys = load_keys(dataset)
    by_id = {record["id"]: record for record in load(dataset)}
    sources = keys[question]["sources"] if question in keys else []
    return "\n\n---\n\n".join(context_text(by_id[s]) for s in sources if s in by_id) + "\n"


def context_text(record: dict[str, Any]) -> str:
    """A calendar record's text names no organizer, who is its source (judge rule); the .ics and wcat rows carry it."""
    text = str(record["text"])
    if record["kind"] != "calendar" or not record.get("author"):
        return text
    first, _, rest = text.partition("\n")
    return f"{first}\nОрганизатор: {record['author']}\n{rest}" if rest else f"{first}\nОрганизатор: {record['author']}"


# wcat, built in the jail at the paths every session sees.

INSIDE_ROOT = "/data"
WCAT_INSIDE = "/opt/wcat"
NODE_INSIDE = "/opt/node"
OTHER_FOLDER = "records"
NOTE_KINDS = {"note": "notes", "transcript": "meetings", "video": "meetings"}
FILE_KINDS = {"document": "documents", "calendar": OTHER_FOLDER, "call": OTHER_FOLDER, "payment": OTHER_FOLDER}
FILE_KINDS |= {"task": OTHER_FOLDER}


@dataclass
class R2WcatBuild:
    """wcat 3.x as a user sets it up once: chats through `tg store import`, mail through `mail messages import`,
    notes, meeting transcripts and documents as files folders. Calendar, calls, payments and tasks have no offline
    import a user would run (round config, deviation DEV-1), so they go in as one file each in a folder of files."""

    root: Path
    prefix: Path
    node: Path
    owner: str
    address: str

    def store(self) -> WcatStore:
        store = JailedWcat(owner=self.owner, address=self.address, bin_dir=self.prefix / "node_modules" / ".bin")
        store.build_root, store.prefix, store.node = self.root, self.prefix, self.node
        store.open("store", self.root.parent, datetime.now(UTC))
        return store

    def build(self, dataset: Path, projects: list[dict[str, Any]]) -> dict[str, Any]:
        done = self.root / "built.json"
        if done.exists():
            return dict(json.loads(done.read_text()))
        started = time.perf_counter()
        store = self.store()
        records = sorted(load(dataset), key=when)
        converted = [self.record(r) for r in records]
        steps: dict[str, float] = {}
        mark = time.perf_counter()
        store.configure()
        for folder in ("documents", OTHER_FOLDER):
            (store.inbox / folder).mkdir(parents=True, exist_ok=True)
            store.wcat("files", "folders", "add", str(store.inbox / folder), "--format", "markdown")
        steps["configure"] = round(time.perf_counter() - mark, 1)
        mark = time.perf_counter()
        added = []
        for project in projects:
            reply = store.wcat("projects", "add", project["name"], "--type", "work", check=False)
            added.append({"name": project["name"], "ok": "item" in reply})
        steps["projects"] = round(time.perf_counter() - mark, 1)
        mark = time.perf_counter()
        receipt = store.ingest(converted)
        steps["ingest"] = round(time.perf_counter() - mark, 1)
        built = {
            "records": len(records),
            "refused": receipt.refused,
            "projects": added,
            "steps": steps,
            "seconds": round(time.perf_counter() - started, 1),
            "bytes": sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file() and not p.is_symlink()),
            "at": datetime.now(UTC).isoformat(),
        }
        done.write_text(json.dumps(built, ensure_ascii=False, indent=2))
        return built

    def reembed(self, source: Path) -> dict[str, Any]:
        """The upgrade a user runs: a copy of the store an older pinned wcat built, embedded again by this one until
        no chat or note is left (the embedding text changes with the version, so every message is pending)."""
        done = self.root / "built.json"
        built = dict(json.loads(done.read_text())) if done.exists() else {}
        if "reembedded" in built:
            return built
        if not self.root.exists():
            shutil.copytree(source, self.root, symlinks=True)
            built = dict(json.loads(done.read_text()))
        started = time.perf_counter()
        store = self.store()
        runs = []
        for command in (("tg", PROFILE, "conversations", "embed"), ("sync",)):
            for _ in range(500):
                mark = time.perf_counter()
                item = store.wcat(*command, *store.step_timeout())["item"]
                parts = [item, *(v for v in item.values() if isinstance(v, dict))]
                left = sum(int(p["left"]) for p in parts if isinstance(p.get("left"), int | float))
                seconds = round(time.perf_counter() - mark, 1)
                runs.append({"command": " ".join(command[-2:]), "seconds": seconds, "left": left})
                if not left:
                    break
            else:
                raise PermanentError(f"wcat {' '.join(command)} still had work left after 500 runs")
        built["reembedded"] = {
            "from": str(source),
            "runs": runs,
            "seconds": round(time.perf_counter() - started, 1),
            "at": datetime.now(UTC).isoformat(),
        }
        done.write_text(json.dumps(built, ensure_ascii=False, indent=2))
        return built

    @staticmethod
    def record(row: dict[str, Any]) -> Record:
        kind = row["kind"]
        metadata = {k: str(v) for k, v in (row.get("metadata") or {}).items()}
        text = str(row["text"])
        author = row.get("author")
        thread = row.get("thread")
        if kind == "message":
            # tg's import takes dialog, group, channel, saved or unknown.
            chat_type = metadata.get("chat_type", "")
            metadata["chat_kind"] = chat_type if chat_type in ("dialog", "group", "channel") else "group"
            text, thread = body_after_header(row), row["source"]
        elif kind == "mail":
            match = MAIL.match(text)
            if match and (found := ADDRESS.match(match["from"].strip())):
                metadata["from_address"] = found["address"]
            if match:
                metadata["to"] = to_header(match["to"])
            text = body_after_header(row)
        elif kind in ("document", "note"):
            match = WRITTEN.match(text)
            if match:
                author, text = match["author"], match["body"]
                metadata["title"] = match["title"].removesuffix(".md")
            kind = "note" if kind == "note" else "document"
        return Record(
            id=row["id"],
            kind=kind,
            timestamp=row["timestamp"],
            text=text,
            author=author,
            thread=thread,
            metadata=metadata,
        )


class JailedWcat(WcatStore):
    """The adapter's commands, run in bwrap with the store at /data and HOME at /home/agent, so every path wcat
    records is a path a session sees, and no host path reaches its database."""

    build_root: Path
    prefix: Path
    node: Path
    FOLDERS: ClassVar[dict[str, str]] = {**NOTE_FOLDERS, **NOTE_KINDS, **FILE_KINDS}

    def step_timeout(self) -> tuple[str, ...]:
        """wcat 3.10 ends a command after 30 s unless told otherwise; one embed share at 10x took longer."""
        return ("--timeout", "30m")

    def inside(self, value: str) -> str:
        base = str(self.base)
        if value.startswith(str(self.home)):
            return INSIDE_HOME + value[len(str(self.home)) :]
        if value.startswith(base):
            return INSIDE_ROOT + value[len(base) :]
        return value

    def jail(self) -> Jail:
        return Jail(
            read_only=(),
            read_only_at=((self.prefix, WCAT_INSIDE), (self.node, NODE_INSIDE)),
            writable=((self.base, INSIDE_ROOT), (self.home, INSIDE_HOME)),
            workdir=INSIDE_HOME,
            env=inside_env(),
        )

    def wcat(self, *args: str, check: bool = True, timeout: int = 7200) -> dict[str, Any]:
        argv = [f"{WCAT_INSIDE}/node_modules/.bin/wcat-wirecat", "--wcat-dispatch", *(self.inside(a) for a in args)]
        done = subprocess.run(  # noqa: S603  # nosec B603
            self.jail().command([*argv, "--json"]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        reply = last_json(done.stdout)
        self.log_call(args, done.returncode, reply)
        if check and (done.returncode != 0 or "error" in reply):
            raise RuntimeError(
                f"wcat {' '.join(args[:3])} exited {done.returncode}: {done.stdout[-300:]} {done.stderr[-300:]}"
            )
        return reply

    def add_note(self, record: Record) -> None:
        folder = self.FOLDERS.get(record.kind, OTHER_FOLDER)
        (self.inbox / folder).mkdir(parents=True, exist_ok=True)
        taken = set(self.state["titles"])
        base = record.metadata.get("title") or record.text.split("\n", 1)[0]
        title = safe_name(base, taken, "")
        self.state["titles"][title] = record.key
        front = ["---", f"date: {record.timestamp}"]
        if author := note_author(record):
            front.append(f"author: {author}")
        path = self.inbox / folder / f"{title}.md"
        path.write_text("\n".join([*front, "---", "", record.text, ""]))
        moment = datetime.fromisoformat(record.timestamp).timestamp()
        os.utime(path, (moment, moment))

    def ingest(self, batch: Any) -> BatchReceipt:
        """The adapter's ingest, with a folder of files for every kind that is not a chat or mail."""
        started = time.perf_counter()
        self.configure()
        records = sorted(batch, key=lambda r: r.timestamp)
        for record in records:
            if record.key in self.state["keys"]:
                continue
            if record.kind in MESSAGE_KINDS:
                self.add_message(record)
            elif record.kind == "mail":
                self.add_mail(record)
            else:
                self.add_note(record)
        self.write_exports()
        self.save()
        self.wcat("tg", PROFILE, "store", "import", str(self.inbox / "chats.json"), "--yes")
        self.import_mail()
        self.sync()
        self.map_notes()
        self.save()
        return BatchReceipt(sent=tuple(r.key for r in records), refused={}, seconds=time.perf_counter() - started)


def note_author(record: Record) -> str:
    """The source the judge counts: the owner only exported the statement or call log."""
    if record.kind == "payment" and (match := PAYMENT.match(record.text)):
        return match["party"].strip()
    if record.kind == "call" and (match := CALL.match(record.text)):
        return match["name"].strip()
    return record.author or ""


def inside_env() -> dict[str, str]:
    home = INSIDE_HOME
    return {
        "PATH": f"{WCAT_INSIDE}/node_modules/.bin:{NODE_INSIDE}/bin:/usr/bin:/bin",
        "HOME": home,
        "XDG_CONFIG_HOME": f"{home}/.config",
        "XDG_STATE_HOME": f"{home}/.local/state",
        "XDG_DATA_HOME": f"{home}/.local/share",
        "XDG_CACHE_HOME": f"{home}/.cache",
        "TMPDIR": "/tmp",  # nosec B108
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "TZ": "UTC",
        "LANG": "C.UTF-8",
    }


def copy_home(template: Path, into: Path, skip: tuple[str, ...]) -> Path:
    """A fresh HOME for one session: the template without the store's database folder (mounted read-only on top)
    and without wcat's run logs, which hold earlier commands' arguments."""

    def ignore(folder: str, names: list[str]) -> set[str]:
        relative = Path(folder).relative_to(template)
        return {n for n in names if str(relative / n) in skip}

    shutil.copytree(template, into, symlinks=True, ignore=ignore)
    for name in skip:
        (into / name).mkdir(parents=True, exist_ok=True)
    return into


__all__ = ["PROFILE", "R2WcatBuild", "export_archive", "key_context", "load", "owner_of"]

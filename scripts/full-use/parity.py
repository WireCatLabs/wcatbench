"""Input parity: for every record of a full-use dataset, what each contestant was given, and where it differs.

The reference is the record as Mem0 and OpenViking ingest it (corpus.jsonl: one text per record, a "date · who" header).
The raw files are what files-rg searches and what the Memory Bank curator reads. memo's view is what its store holds
after the build and the forgetting. Memory Bank's curated bank is the curator's own summary, so it is not compared
record by record.

For each record and view: the date, the people named, the project, and whether every body line is there. A row
differs when a fact of the reference is missing from the view. Run as
`WCATBENCH_FULL_USE_ROOT=... uv run python scripts/full-use/parity.py <dataset folder> <memo store folder> <out dir>`.
"""

import csv
import json
import mailbox
import re
import sqlite3
import sys
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path

from wcatbench.datasets.company_round import content

ZONE = timezone(timedelta(hours=3))  # the data's own zone (Moscow), as the corpus timestamps carry it
dataset, store, out = (Path(arg) for arg in sys.argv[1:4])
out.mkdir(parents=True, exist_ok=True)
corpus = [json.loads(line) for line in (dataset / "corpus.jsonl").read_text().splitlines()]
ids = json.loads((dataset / "ids.json").read_text())
files = dataset / "sources" / "files"
gone = {
    s["id"]: ("deleted" if s.get("deleted") else "revoked")
    for s in content.SOURCES
    if s.get("deleted") or s.get("revoked")
}


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def reference(record: dict) -> dict:
    head, _, body = record["text"].partition("\n")
    kind = record["kind"]
    if kind == "chat":
        people = set(re.findall(r"^(.+?) \(\d\d:\d\d\): ", body, re.M))
        lines = [re.sub(r"^.+? \(\d\d:\d\d\): ", "", line) for line in body.splitlines()]
    elif kind == "mail":
        people = set(re.findall(r"^От: (.+?)\. Кому:", record["text"], re.M))
        lines = [
            line
            for line in record["text"].splitlines()
            if line and not line.startswith("От: ") and " · письмо «" not in line
        ]
    elif kind == "meeting":
        people = set(re.findall(r"^(.+?): ", body, re.M))
        lines = [re.sub(r"^.+?: ", "", line) for line in body.splitlines()]
    else:
        people = {head.split(" · ", 1)[1]}
        lines = body.splitlines()
    return {
        "date": record["timestamp"][:10],
        "people": people,
        # The project as the record's own text shows it. The corpus's project tag reaches no store: Mem0 gets the
        # text and a key, OpenViking a dated file of the text.
        "project": project
        if (project := (record.get("metadata") or {}).get("project") or "").lower() in record["text"].lower()
        else "",
        "lines": [squash(line) for line in lines if squash(line)],
    }


def local_date(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, ZONE).date().isoformat() if ms else ""


def header(value: str | None) -> str:
    return str(make_header(decode_header(value or "")))


def front(text: str) -> tuple[dict, str]:
    """Front matter fields and the body, or a "date · author" header line."""
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if match:
        fields = dict(line.split(": ", 1) for line in match.group(1).splitlines() if ": " in line)
        return fields, text[match.end() :]
    first, _, rest = text.partition("\n")
    if re.match(r"\d{4}-\d\d-\d\d · ", first):
        date, author = first.split(" · ", 1)
        return {"date": date, "author": author}, rest
    return {}, text


def view_files() -> dict[str, dict]:
    views: dict[str, dict] = {}
    by_chat: dict[str, dict] = {}
    for path in (files / "chats").glob("*/result.json"):
        chat = json.loads(path.read_text())
        for message in chat["messages"]:
            by_chat[f"{chat['id']}/{message['id']}"] = {"chat": chat["name"], **message}
    for key, source in ids["messages"].items():
        message = by_chat.get(key)
        if message:
            view = views.setdefault(source, {"dates": set(), "people": set(), "text": "", "where": ""})
            view["dates"].add(message["date"][:10])
            view["people"].add(message["from"])
            view["text"] += " " + str(message["text"])
            view["where"] += " " + message["chat"]
    for message in mailbox.mbox(files / "mail" / "mail.mbox"):
        source = ids["mail"].get(message.get("X-GM-THRID", ""))
        if not source:
            continue
        view = views.setdefault(source, {"dates": set(), "people": set(), "text": "", "where": ""})
        sent = datetime.strptime(message["Date"], "%a, %d %b %Y %H:%M:%S %z").astimezone(ZONE)
        view["dates"].add(sent.date().isoformat())
        view["people"].add(parseaddr(header(message["From"]))[0])
        body = message.get_payload(decode=True) or b""
        view["text"] += " " + header(message["Subject"]) + " " + body.decode("utf-8", "replace")
        view["where"] += " " + header(message["Subject"])
    for name, source in ids["files"].items():
        candidates = [files / folder / name.replace(".docx", ".txt") for folder in ("meetings", "notes", "docs", "hr")]
        path = next((p for p in candidates if p.exists()), None)
        if path is None:
            continue
        text = path.read_text()
        view = {"dates": set(), "people": set(), "text": "", "where": str(path.relative_to(files))}
        if path.suffix == ".vtt":
            view["people"] = set(re.findall(r"<v ([^>]+)>", text))
            view["text"] = " ".join(re.findall(r"<v [^>]+>(.*)", text))
            view["dates"].add(name[:10])
        else:
            fields, body = front(text)
            view["people"] = {fields["author"]} if "author" in fields else set()
            view["dates"] = {fields["date"]} if "date" in fields else set()
            view["text"] = body
        view["dates"].add(datetime.fromtimestamp(path.stat().st_mtime, ZONE).date().isoformat() + " (mtime)")
        views[source] = view
    return views


def view_memo() -> dict[str, dict]:
    database = sqlite3.connect(f"file:{store / 'wirecat-state' / 'wirecat.db'}?mode=ro", uri=True)
    views: dict[str, dict] = {}
    rows = database.execute(
        "SELECT c.external_id, m.external_id, m.sender_name, m.sent_at, m.text, c.title "
        "FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.deleted_at IS NULL"
    )
    for chat, message, sender, sent, text, title in rows:
        source = ids["messages"].get(f"{chat}/{message}")
        if source:
            view = views.setdefault(source, {"dates": set(), "people": set(), "text": "", "where": ""})
            view["dates"].add(local_date(sent))
            view["people"].add(sender or "")
            view["text"] += " " + (text or "")
            view["where"] += " " + (title or "")
    rows = database.execute(
        "SELECT t.external_id, e.from_name, e.sent_at, e.subject, e.body_text "
        "FROM emails e JOIN email_threads t ON t.id = e.email_thread_id WHERE e.deleted_at IS NULL"
    )
    for thread, sender, sent, subject, body in rows:
        source = ids["mail"].get(thread)
        if source:
            view = views.setdefault(source, {"dates": set(), "people": set(), "text": "", "where": ""})
            view["dates"].add(local_date(sent))
            view["people"].add(sender or "")
            view["text"] += f" {subject} {body}"
            view["where"] += f" {subject}"
    rows = database.execute(
        "SELECT kind, external_id, title, front_matter, body, external_created_at, metadata FROM documents "
        "WHERE deleted_at IS NULL"
    )
    for kind, external, title, matter, body, created, _ in rows:
        name = urllib.parse.unquote(external.replace("~", "%")) if kind == "text" else external
        # memo shortens a long imported file name to a prefix and a hash: the title keeps the file's stem.
        stems = {Path(key).stem: key for key in ids["files"]}
        if name not in ids["files"] and kind == "text" and title in stems:
            name = stems[title]
        source = ids["files"].get(name)
        if not source:
            continue
        fields = json.loads(matter) if matter else {}
        text_fields, rest = front(body or "")
        fields = {**text_fields, **fields}
        view = {
            "dates": {fields["date"]} if "date" in fields else set(),
            "people": {fields["author"]} if "author" in fields else set(),
            "text": f"{title} {rest}",
            "where": f"{name} {title}",
        }
        if created:
            view["dates"].add(local_date(created) + " (stored)")
        if name.endswith(".vtt"):
            view["people"] |= set(re.findall(r"^(.+?): ", body or "", re.M))
            view["dates"].add(name[:10])
        views[source] = view
    database.close()
    return views


def compare(record: dict, view: dict | None) -> dict:
    ref = reference(record)
    if view is None:
        return {"present": False}
    dates = {d.removesuffix(" (mtime)").removesuffix(" (stored)") for d in view["dates"]}
    plain = squash(view["text"])
    return {
        "present": True,
        "date": ref["date"] in dates,
        "date_only_from": ""
        if any(d == ref["date"] for d in view["dates"])
        else ",".join(sorted(d for d in view["dates"] if d.startswith(ref["date"]))),
        "people": sorted(ref["people"] - view["people"]),
        "project": squash(ref["project"]) in squash(view["where"] + " " + view["text"]) if ref["project"] else True,
        "text": all(line in plain for line in ref["lines"]),
    }


views = {"files (ceiling, curator)": view_files(), "memo": view_memo()}
rows, summary = [], Counter()
for record in corpus:
    for name, by_source in views.items():
        result = compare(record, by_source.get(record["id"]))
        expected_gone = record["id"] in gone and name == "memo"
        status = "ok"
        if not result["present"]:
            status = f"absent ({gone[record['id']]}, expected)" if expected_gone else "absent"
        else:
            missing = [
                fact
                for fact, ok in (
                    ("date", result["date"]),
                    ("people", not result["people"]),
                    ("project", result["project"]),
                    ("text", result["text"]),
                )
                if not ok
            ]
            if result.get("date_only_from"):
                missing.append(f"date only as {result['date_only_from']}")
            status = "ok" if not missing else "missing " + ", ".join(missing)
        summary[(name, record["kind"], status)] += 1
        rows.append(
            {
                "record": record["id"],
                "kind": record["kind"],
                "rule_source": record["id"].startswith("s"),
                "view": name,
                "status": status,
                "people_missing": "; ".join(result.get("people", [])),
            }
        )
with (out / "parity.csv").open("w", newline="") as handle:
    writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
lines = ["| View | Kind | Status | Records |", "|---|---|---|---|"]
lines += [f"| {v} | {k} | {s} | {n} |" for (v, k, s), n in sorted(summary.items())]
(out / "parity.md").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
print(f"rows: {out / 'parity.csv'}")
print("rule sources that differ:", sorted({r["record"] for r in rows if r["rule_source"] and r["status"] != "ok"}))

"""Native files for the LifeBench part of a v3-lb10 data root, appended to its native/<size>/imports.json (the v3
part is exported by memory_r3.export as before).

  python3 -I lb_native.py <data root> <size>

- SMS: one chat export per persona and contact, in WhatsApp's iPhone "Export chat" text format inside a zip
  (`phones-sms/<persona>/<chat>.zip`). wcat has no SMS import of its own; its WhatsApp chat import is the only offline
  chat-export import, so the chats go through it with --account import:sms and --me <persona> (the phone's owner).
- Phone notes, assistant chats, notifications and photo descriptions: Markdown files in one folder `phones/<persona>/`
  (`Notes/`, `Assistant chats/`, `Notifications/` one file per day, `Photos/` one file per photo), added as a markdown
  notes folder, then `files sync`.

The Markdown rows (qmd, Basic Memory, MemPalace) read the same text through memory_r3.units; every field is in the
record's text, so both routes carry the same words. Prints counts.
"""

from __future__ import annotations

import collections
import datetime as dt
import io
import json
import os
import pathlib
import re
import shutil
import sys
import zipfile

KIND = "lifebench"
LRM = "‎"
NOTICE = (
    "Messages and calls are end-to-end encrypted. Only people in this chat can read, listen to, or share them. "
    "Learn more."
)


def safe(name: str, limit: int = 80) -> str:
    name = re.sub(r"[\\/:*?\"<>|\n\r\t]+", " ", name).strip().strip(".")
    return name[:limit].rstrip() or "Untitled"


def stamp(path: pathlib.Path, when: dt.datetime) -> None:
    t = when.timestamp()
    os.utime(path, (t, t))


def front(record: dict) -> str:
    return f"---\ndate: {record['timestamp']}\nsource: {json.dumps(record['source'], ensure_ascii=False)}\n---\n\n"


def main() -> int:
    root, size = pathlib.Path(sys.argv[1]), sys.argv[2]
    native = root / "native" / size
    corpus = [json.loads(x) for x in (root / "corpus" / size / "corpus.jsonl").read_text().splitlines() if x.strip()]
    lb = [r for r in corpus if r.get("writer") == "lifebench"]
    entries = [e for e in json.loads((native / "imports.json").read_text()) if not str(e.get("kind")).startswith(KIND)]
    for folder in ("phones", "phones-sms"):
        if (native / folder).exists():
            shutil.rmtree(native / folder)
    persona = lambda r: r["metadata"]["lifebench"].split(":")[2]  # noqa: E731
    owner = {}
    for r in lb:
        if r["kind"] != "message" and r["kind"] != "notification":
            owner[persona(r)] = r["author"]
    sms = collections.defaultdict(list)
    files: dict[pathlib.Path, list[dict]] = collections.defaultdict(list)
    for r in sorted(lb, key=lambda r: (r["timestamp"], r["id"])):
        who = owner.get(persona(r), persona(r))
        base = native / "phones" / safe(who)
        when = dt.datetime.fromisoformat(r["timestamp"])
        if r["kind"] == "message":
            sms[(who, r["source"])].append(r)
        elif r["sub"] == "phone-notes":
            title = r["metadata"].get("title") or "Note"
            files[base / "Notes" / f"{when:%Y-%m-%d %H%M} {safe(title, 60)}.md"].append(r)
        elif r["sub"] == "assistant-chat":
            files[base / "Assistant chats" / f"{when:%Y-%m-%d} chat {r['id'][:6]}.md"].append(r)
        elif r["kind"] == "notification":
            files[base / "Notifications" / f"{when:%Y-%m-%d}.md"].append(r)
        elif r["kind"] == "photo":
            name = r["metadata"].get("filename") or f"IMG_{when:%Y%m%d_%H%M%S}"
            files[base / "Photos" / f"{safe(name, 60)} {r['id'][:4]}.md"].append(r)
        else:
            raise SystemExit(f"no native route for {r['kind']}/{r['sub']}")
    md_ids = []
    for path, rows in sorted(files.items()):
        path.parent.mkdir(parents=True, exist_ok=True)
        if rows[0]["kind"] == "notification":
            body = "\n\n".join(
                f"{dt.datetime.fromisoformat(r['timestamp']):%H:%M} · {r['author']}\n{r['text']}" for r in rows
            )
        else:
            body = "\n\n".join(r["text"] for r in rows)
        path.write_text(front(rows[0]) + body + "\n")
        stamp(path, dt.datetime.fromisoformat(rows[-1]["timestamp"]))
        md_ids += [r["id"] for r in rows]
    new = []
    for (who, chat), rows in sorted(sms.items()):
        first = dt.datetime.fromisoformat(rows[0]["timestamp"])
        lines = [f"[{first:%d/%m/%Y, %H:%M:%S}] {chat}: {LRM}{NOTICE}"]
        for r in rows:
            t = dt.datetime.fromisoformat(r["timestamp"])
            lines.append(f"[{t:%d/%m/%Y, %H:%M:%S}] {r['author']}: {r['text']}")
        path = native / "phones-sms" / safe(who) / f"{safe(chat)}.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        last = dt.datetime.fromisoformat(rows[-1]["timestamp"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(zipfile.ZipInfo("_chat.txt", date_time=last.timetuple()[:6]), "\n".join(lines) + "\n")
        path.write_bytes(buf.getvalue())
        stamp(path, last)
        new.append(
            {
                "kind": f"{KIND}-sms",
                "account": "sms",
                "profile": None,
                "path": str(path.relative_to(native)),
                "records": [r["id"] for r in rows],
                "command": [
                    "wcat",
                    "records",
                    "import",
                    "{path}",
                    "--account",
                    "import:sms",
                    "--me",
                    who,
                    "--date-order",
                    "dmy",
                    "--timezone",
                    "Europe/London",
                ],
            }
        )
    if md_ids:
        new.append(
            {
                "kind": f"{KIND}-files",
                "account": "phones",
                "profile": None,
                "path": "phones",
                "records": md_ids,
                "command": ["files", "folders", "add", "{path}", "--format", "markdown"],
            }
        )
        new.append(
            {
                "kind": f"{KIND}-files",
                "account": "phones",
                "profile": None,
                "path": None,
                "records": [],
                "command": ["files", "sync"],
            }
        )
    (native / "imports.json").write_text(json.dumps(entries + new, ensure_ascii=False, indent=2) + "\n")
    covered = {i for e in new for i in e["records"]}
    missing = [r["id"] for r in lb if r["id"] not in covered]
    out = {
        "lifebench_records": len(lb),
        "covered": len(covered),
        "missing": len(missing),
        "sms_chats": len(sms),
        "markdown_files": len(files),
        "entries_added": len(new),
    }
    print(json.dumps(out))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())

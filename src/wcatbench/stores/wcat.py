"""WireCat (`@wirecat/wirecat`, the `wcat` command) with each kind imported the way a user's sync would store it.

Chats go in through `tg <profile> store import` (a file marked synthetic) and `tg <profile> conversations embed`,
mail through `mail <profile> messages import <mbox>` and `wcat sync`, notes and meetings as Markdown folders through
`files folders add` and `files sync`, memories through `wcat memories add`. Search is `wcat search all`, as an agent
calls it with no flag, and `wcat search memories` for memories.

Every run gets its own HOME and `DBUS_SESSION_BUS_ADDRESS=disabled:`, so the owner's store and keyring are never
reached. The profile is a named throwaway one, never a default. Exported ids (message ids, Message-IDs, Gmail ids,
note file names) are opaque and seeded: a record id in an identifier would tell a contestant which record is which.

Memories are written as the owner: under a pseudo terminal, with no agent variable set, which is how wcat tells the
owner from an agent. Without a terminal wcat files a memory as `proposed` by "unattended", and refuses to confirm one.
"""

from __future__ import annotations

import json
import os
import random
import re
import shlex
import sqlite3
import subprocess  # nosec B404
import time
from collections.abc import Sequence
from datetime import datetime
from email.header import Header
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from wcatbench.core.errors import PermanentError
from wcatbench.core.types import BatchReceipt, Hit, ItemState, Record

# The pinned install (`npm i @wirecat/wirecat@<v> @wirecat/files-cli @wirecat/tg-cli @wirecat/mail-cli`), never the
# `wcat` on PATH: the round's versions are frozen from stage 1.
PINNED_BIN = Path(os.environ.get("WCATBENCH_WCAT_BIN", "/home/leemour/.cache/stale-facts/wcat-cli/node_modules/.bin"))
NODE_BIN = Path(os.environ.get("WCATBENCH_NODE_BIN", "/home/leemour/.nvm/versions/node/v24.19.0/bin"))
PROFILE = "bench"
ACCOUNT_ID = "1001"
MESSAGE_KINDS = frozenset({"message", "telegram", "chat"})
NOTE_FOLDERS = {"notes": "notes", "note": "notes", "meetings": "meetings", "meeting": "meetings"}
OWNER_FIELDS = "ref,status,supersedes"
_UNSAFE = re.compile(r"[^\w\-]+", re.UNICODE)


def note_title(text: str, taken: set[str]) -> str:
    words = re.findall(r"\w+", text, re.UNICODE)[:6]
    base = _UNSAFE.sub("-", "-".join(words)).strip("-")[:60].lower() or "note"
    title, n = base, 2
    while title in taken:
        title, n = f"{base}-{n}", n + 1
    taken.add(title)
    return title


def last_json(stdout: str) -> dict[str, Any]:
    """wcat prints progress lines before its reply: the reply is the last JSON object."""
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    return {}


class WcatStore:
    name = "wcat"
    hosted = False

    def __init__(
        self,
        owner: str = "Sam Okafor",
        address: str = "sam.okafor@gmail.com",
        seed: int = 20261130,
        bin_dir: Path | None = None,
    ) -> None:
        self.owner, self.address, self.seed = owner, address, seed
        self.bin_dir = bin_dir or PINNED_BIN
        self.root: Path | None = None
        self.state: dict[str, Any] = {}

    # The environment and the commands.

    @property
    def base(self) -> Path:
        if self.root is None:
            raise PermanentError("open() the store before using it")
        return self.root

    @property
    def home(self) -> Path:
        return self.base / "home"

    @property
    def inbox(self) -> Path:
        return self.base / "inbox"

    @property
    def database(self) -> Path:
        return self.home / ".local/share/WireCat/wirecat.db"

    def env(self) -> dict[str, str]:
        home = self.home
        return {
            "PATH": f"{self.bin_dir}:{NODE_BIN}:/usr/bin:/bin",
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "TMPDIR": str(self.base / "tmp"),
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "TZ": "UTC",
            "LANG": "C.UTF-8",
        }

    def argv(self, args: Sequence[str]) -> list[str]:
        return [str(self.bin_dir / "wcat-wirecat"), "--wcat-dispatch", *args]

    def wcat(self, *args: str, check: bool = True, timeout: int = 7200) -> dict[str, Any]:
        done = subprocess.run(  # noqa: S603  # nosec B603
            self.argv([*args, "--json"]),
            env=self.env(),
            cwd=self.home,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        reply = last_json(done.stdout)
        self.log_call(args, done.returncode, reply)
        if check and (done.returncode != 0 or "error" in reply):
            raise PermanentError(f"wcat {' '.join(args[:3])} exited {done.returncode}: {done.stdout[-300:]}")
        return reply

    def as_owner(self, *args: str) -> dict[str, Any]:
        """A write the owner makes at a terminal. `--json` at a terminal must name its fields."""
        command = shlex.join(self.argv([*args, f"--json={OWNER_FIELDS}"]))
        done = subprocess.run(  # noqa: S603  # nosec B603
            ["/usr/bin/script", "-qec", command, "/dev/null"],
            env=self.env(),
            cwd=self.home,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        reply = last_json(done.stdout.replace("\r", ""))
        self.log_call(args, done.returncode, reply)
        if done.returncode != 0 or "item" not in reply:
            raise PermanentError(f"wcat {' '.join(args[:2])} as the owner failed: {done.stdout[-300:]}")
        return dict(reply["item"])

    def log_call(self, args: Sequence[str], code: int, reply: dict[str, Any]) -> None:
        with (self.base / "calls.jsonl").open("a") as lines:
            lines.write(json.dumps({"args": list(args[:4]), "exit": code, "error": reply.get("error")}) + "\n")

    def version(self) -> str:
        reply = subprocess.run(  # noqa: S603  # nosec B603
            [*self.argv(["--json"])], env=self.env() if self.root else None, capture_output=True, text=True, check=False
        )
        try:
            tools = json.loads(reply.stdout)
        except json.JSONDecodeError:
            return "unknown"
        return json.dumps(tools, sort_keys=True)[:400]

    # The build.

    def open(self, space: str, workdir: Path, started: datetime) -> None:
        self.root = workdir / space
        for folder in (self.home, self.inbox / "notes", self.inbox / "meetings", self.base / "tmp"):
            folder.mkdir(parents=True, exist_ok=True)
        path = self.base / "state.json"
        self.state = (
            json.loads(path.read_text())
            if path.exists()
            else {
                "refs": {},
                "keys": {},
                "titles": {},
                "chats": {},
                "people": {},
                "threads": {},
                "messages": [],
                "mail": [],
                "configured": False,
            }
        )

    def save(self) -> None:
        (self.base / "state.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=1))

    def rng(self, salt: str) -> random.Random:
        return random.Random(f"{self.seed}:{salt}")  # noqa: S311  # nosec B311  # opaque ids, not secrets

    def opaque(self, salt: str, low: int = 10**6, high: int = 10**9) -> str:
        return str(self.rng(salt).randint(low, high))

    def configure(self) -> None:
        if self.state["configured"]:
            return
        self.wcat("models", "download", "embeddinggemma")
        self.wcat("tg", PROFILE, "config", "set", "limit", "20")
        self.wcat("mail", PROFILE, "config", "set", "address", self.address)
        # A Takeout mbox joins only a Gmail profile; no sign-in exists, so mail-cli only reads the file it is given.
        self.wcat("mail", PROFILE, "config", "set", "imap_host", "imap.gmail.com")
        for folder in ("notes", "meetings"):
            self.wcat("files", "folders", "add", str(self.inbox / folder), "--format", "markdown")
        self.state["configured"] = True
        self.save()

    def person(self, name: str) -> dict[str, str]:
        if name == self.owner:
            return {"id": ACCOUNT_ID, "name": name, "username": self.username(name)}
        people = self.state["people"]
        if name not in people:
            people[name] = self.opaque(f"person:{name}", 2000, 999999)
        return {"id": people[name], "name": name, "username": self.username(name)}

    @staticmethod
    def username(name: str) -> str:
        return re.sub(r"\W+", "", name.lower())[:24] or "user"

    def chat(self, record: Record) -> str:
        title = record.thread or record.author or "chat"
        chats = self.state["chats"]
        if title not in chats:
            kind = record.metadata.get("chat_kind", "group")
            chats[title] = {"id": self.opaque(f"chat:{title}", 5000, 999999), "kind": kind, "members": []}
        chat = chats[title]
        members = filter(None, record.metadata.get("members", "").split("|"))
        for name in [record.author or self.owner, self.owner, *members]:
            if name not in chat["members"]:
                chat["members"].append(name)
        return str(chat["id"])

    def add_message(self, record: Record) -> None:
        chat_id = self.chat(record)
        message_id = self.opaque(f"msg:{record.key}")
        sender = self.person(record.author or self.owner)
        self.state["messages"].append(
            {
                "id": message_id,
                "chatId": chat_id,
                "senderId": sender["id"],
                "senderName": sender["name"],
                "timestamp": datetime.fromisoformat(record.timestamp).isoformat(),
                "text": record.text,
            }
        )
        self.remember(f"msg:telegram/{ACCOUNT_ID}/{chat_id}/{message_id}", record.key)

    def add_mail(self, record: Record) -> None:
        thread_key = record.thread or record.key
        threads = self.state["threads"]
        first = thread_key not in threads
        if first:
            threads[thread_key] = {"thrid": self.opaque(f"thread:{thread_key}", 10**15, 10**16), "first": None}
        thread = threads[thread_key]
        gid = self.opaque(f"gid:{record.key}", 10**15, 10**16)
        message_id = f"<{self.rng(f'mid:{record.key}').getrandbits(64):016x}@mail.example.test>"
        self.state["mail"].append(
            {
                "gid": gid,
                "thrid": thread["thrid"],
                "message_id": message_id,
                "in_reply_to": thread["first"],
                "from_name": record.author or self.owner,
                "from_address": record.metadata.get("from_address") or self.address_of(record.author or self.owner),
                "to": record.metadata.get("to") or f"{self.owner} <{self.address}>",
                "subject": record.metadata.get("subject") or record.thread or "(no subject)",
                "timestamp": record.timestamp,
                "body": record.text,
            }
        )
        thread["first"] = thread["first"] or message_id
        self.remember(f"msg:email/{quote(self.address, safe='')}/{thread['thrid']}/{gid}", record.key)

    def address_of(self, name: str) -> str:
        if name == self.owner:
            return self.address
        return f"{self.username(name)}@example.test"

    def add_note(self, record: Record) -> None:
        folder = NOTE_FOLDERS[record.kind]
        taken = set(self.state["titles"])
        title = record.metadata.get("title") or note_title(record.text, taken)
        taken.add(title)
        self.state["titles"][title] = record.key
        front = ["---", f"date: {record.timestamp[:10]}"]
        if record.author:
            front.append(f"author: {record.author}")
        path = self.inbox / folder / f"{title}.md"
        path.write_text("\n".join([*front, "---", record.text, ""]))
        stamp = datetime.fromisoformat(record.timestamp).timestamp()
        os.utime(path, (stamp, stamp))

    def remember(self, ref: str, key: str) -> None:
        self.state["refs"][ref] = key
        self.state["keys"][key] = ref

    def write_exports(self) -> None:
        chats = self.state["chats"]
        export = {
            "synthetic": True,
            "account": {"id": ACCOUNT_ID, "name": self.owner, "username": self.username(self.owner)},
            "people": [self.person(name) for name in self.state["people"]],
            "chats": [{"id": chat["id"], "title": title, "kind": chat["kind"]} for title, chat in chats.items()],
            "members": {chat["id"]: [self.person(name) for name in chat["members"]] for chat in chats.values()},
            "messages": sorted(self.state["messages"], key=lambda m: m["timestamp"]),
        }
        (self.inbox / "chats.json").write_text(json.dumps(export, ensure_ascii=False))
        (self.inbox / "mail.mbox").write_text(self.mbox())

    def mbox(self) -> str:
        blocks = []
        for mail in sorted(self.state["mail"], key=lambda m: m["timestamp"]):
            when = datetime.fromisoformat(mail["timestamp"])
            headers = [
                f"From {mail['gid']}@xxx {when.strftime('%a %b %d %H:%M:%S %z %Y')}",
                f"X-GM-THRID: {mail['thrid']}",
                "X-Gmail-Labels: Inbox",
                f"Message-ID: {mail['message_id']}",
                f"From: {Header(mail['from_name'], 'utf-8').encode()} <{mail['from_address']}>",
                f"To: {mail['to']}",
                f"Subject: {Header(mail['subject'], 'utf-8').encode()}",
                f"Date: {format_datetime(when)}",
                "MIME-Version: 1.0",
                "Content-Type: text/plain; charset=UTF-8",
                "Content-Transfer-Encoding: 8bit",
            ]
            if mail["in_reply_to"]:
                headers += [f"In-Reply-To: {mail['in_reply_to']}", f"References: {mail['in_reply_to']}"]
            body = "\n".join(">" + line if line.startswith("From ") else line for line in mail["body"].splitlines())
            blocks.append("\n".join(headers) + "\n\n" + body + "\n")
        return "\n".join(blocks)

    def ingest(self, batch: Sequence[Record]) -> BatchReceipt:
        started = time.perf_counter()
        self.configure()
        records = sorted(batch, key=lambda r: r.timestamp)
        refused: dict[str, str] = {}
        for record in records:
            if record.key in self.state["keys"]:
                continue
            if record.kind in MESSAGE_KINDS:
                self.add_message(record)
            elif record.kind == "mail":
                self.add_mail(record)
            elif record.kind in NOTE_FOLDERS:
                self.add_note(record)
            elif record.kind != "memory":
                refused[record.key] = f"no wcat route for kind {record.kind}"
        self.write_exports()
        self.save()
        self.wcat("tg", PROFILE, "store", "import", str(self.inbox / "chats.json"), "--yes")
        self.import_mail()
        self.sync()
        self.map_notes()
        for record in records:
            if record.kind == "memory" and record.key not in self.state["keys"]:
                self.add_memory(record)
        self.save()
        sent = tuple(r.key for r in records if r.key not in refused)
        return BatchReceipt(sent=sent, refused=refused, seconds=time.perf_counter() - started)

    def import_mail(self) -> None:
        """One import saves at most 200 new emails and says how many are left (`complete`, `remaining`)."""
        for _ in range(1000):
            item = self.wcat("mail", PROFILE, "messages", "import", str(self.inbox / "mail.mbox"))["item"]
            if item.get("complete") and not item.get("remaining"):
                return
        raise PermanentError("mail messages import still had emails left after 1000 runs")

    def step_timeout(self) -> tuple[str, ...]:
        """No `--timeout` by default: the older pinned wcat other rounds use keeps its own limits."""
        return ()

    def sync(self) -> None:
        """Each embed run does a bounded share and says what is left, so each runs until nothing is."""
        for _ in range(500):
            item = self.wcat("tg", PROFILE, "conversations", "embed", *self.step_timeout())["item"]
            if not item.get("left") and not (item.get("messages") or {}).get("left"):
                break
        else:
            raise PermanentError("tg conversations embed still had chunks left after 500 runs")
        for _ in range(500):
            item = self.wcat("sync", *self.step_timeout())["item"]
            parts = [value for value in item.values() if isinstance(value, dict) and "left" in value]
            if not any(part["left"] for part in parts):
                return
        raise PermanentError("wcat sync still had chunks left after 500 runs")

    def map_notes(self) -> None:
        with self.connect() as db:
            rows = db.execute("SELECT id, title, local_path FROM documents WHERE deleted_at IS NULL").fetchall()
        for document_id, title, local_path in rows:
            stem = Path(str(local_path or title or "")).stem
            key = self.state["titles"].get(stem)
            if key:
                self.remember(f"document:{document_id}", key)

    def add_memory(self, record: Record) -> None:
        """`supersedes` links the new memory to an older one (the linked store). `invalidates` adds it with no link
        and marks the older one with `memories invalidate` (the invalidated store). Neither: two confirmed memories."""
        meta = record.metadata
        evidence = [self.state["keys"][key] for key in meta.get("evidence", "").split("|") if key in self.state["keys"]]
        if not evidence:
            raise PermanentError(f"memory {record.key}: wcat needs --evidence, and none of its records is stored")
        args = [
            "memories",
            "add",
            record.text,
            "--kind",
            meta.get("memory_kind", "summary"),
            "--scope",
            meta.get("scope", "personal"),
            "--evidence",
            *evidence,
        ]
        older = meta.get("supersedes")
        if older:
            args += ["--supersedes", self.state["keys"][older]]
        item = self.as_owner(*args)
        self.remember(str(item["ref"]), record.key)
        if item.get("status") != "confirmed":
            item = self.as_owner("memories", "confirm", str(item["ref"]))
        if meta.get("invalidates"):
            self.as_owner("memories", "invalidate", self.state["keys"][meta["invalidates"]])

    # What the store holds and finds.

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)

    def held(self) -> dict[str, ItemState]:
        return dict.fromkeys(self.state["keys"], ItemState.DONE)

    def settled(self, held: dict[str, ItemState]) -> bool:
        return True

    def contents(self) -> list[str]:
        """What wcat itself stored, read from its database read-only: the text of every message, mail body, note
        body and memory."""
        with self.connect() as db:
            texts = [row[0] for row in db.execute("SELECT text FROM messages WHERE deleted_at IS NULL")]
            texts += [row[0] for row in db.execute("SELECT body_text FROM emails WHERE deleted_at IS NULL")]
            texts += [row[0] for row in db.execute("SELECT body FROM documents WHERE deleted_at IS NULL")]
            texts += [row[0] for row in db.execute("SELECT body FROM memories WHERE deleted_at IS NULL")]
        return [str(text or "") for text in texts]

    def statuses(self) -> dict[str, str]:
        """Every memory's status by record key, from `wcat memories list` (all statuses)."""
        out: dict[str, str] = {}
        for status in ("proposed", "confirmed", "stale", "superseded"):
            reply = self.wcat("memories", "list", f"status:{status}", "--limit", "500")
            for item in reply.get("items", []):
                key = self.state["refs"].get(str(item.get("ref")))
                if key:
                    out[key] = str(item.get("status"))
        return out

    def raw(self, query: str, k: int, what: str = "all") -> list[dict[str, Any]]:
        """The hits as wcat prints them, each with the record key it maps to (`_key`, None when it maps to none)."""
        reply = self.wcat("search", what, query, "--limit", str(k))
        items = []
        for item in reply.get("items", [])[:k]:
            items.append({**item, "_key": self.state["refs"].get(str(item.get("ref")))})
        return items

    def search(self, query: str, k: int) -> list[Hit]:
        return [
            Hit(
                keys=(item["_key"],) if item["_key"] else (), text=str(item.get("excerpt") or ""), kind=item.get("kind")
            )
            for item in self.raw(query, k)
        ]

    def describe(self) -> dict[str, object]:
        return {
            "records": len(self.state["keys"]),
            "messages": len(self.state["messages"]),
            "mail": len(self.state["mail"]),
            "notes": len(self.state["titles"]),
            "profile": PROFILE,
            "embedding_model": "embeddinggemma",
        }

    def clear(self) -> None:
        raise PermanentError("a wcat build is a folder: start a new space instead of clearing one")

    def close(self) -> None:
        return None

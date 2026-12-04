"""What every exporter shares: the inputs of one size, times, file names and the imports.json entries.

Native ids come from each record's `metadata.native`, filled from the spec by the generator; nothing here numbers a
record by its position, so a 1x record keeps its ids, path and text at 10x (design §2.2, check N6).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
# The persona's "now" (memory_r3.AS_OF on feat/memory-r3-gen). A person exports their data a little before it, so a
# file's export stamp (zip entries, DTSTAMP) is EXPORTED_AT, never the machine's clock.
AS_OF = datetime(2026, 11, 30, 9, 30, tzinfo=LONDON)
EXPORTED_AT = AS_OF - timedelta(minutes=12)


def exported_at(newest: str) -> datetime:
    """When a person exported a file whose newest item is `newest`: EXPORTED_AT, or just after a later item."""
    return max(EXPORTED_AT, datetime.fromisoformat(newest).astimezone(LONDON) + timedelta(minutes=2))


SIZES = ("1x", "10x")


def at(stamp: str) -> datetime:
    """An ISO time with its offset; a naive one is London wall time."""
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=LONDON)


def local(stamp: str) -> datetime:
    return at(stamp).astimezone(LONDON)


def unix(stamp: str) -> int:
    return int(at(stamp).timestamp())


def set_mtime(path: Path, stamp: str | datetime) -> None:
    """files-cli dates a record from the file's birth time, else its mtime: the mtime is the record's time."""
    when = stamp if isinstance(stamp, datetime) else at(stamp)
    seconds = when.timestamp()
    os.utime(path, (seconds, seconds))


UNSAFE = re.compile(r"[\\/:*?\"<>|\x00-\x1f]+")


def file_safe(name: str, limit: int = 120) -> str:
    """A name a real app could write: no path separators or characters Windows refuses, trimmed."""
    return UNSAFE.sub("_", name).strip(" .")[:limit] or "untitled"


def slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit] or "x"


def native(record: dict[str, Any]) -> dict[str, Any]:
    meta = record.get("metadata") or {}
    value = meta.get("native") or {}
    return value if isinstance(value, dict) else {}


def meta(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("metadata") or {}
    return value if isinstance(value, dict) else {}


def pick(record: dict[str, Any], name: str, default: Any = None) -> Any:
    """A field the spec may hold among the native ids or with the slot's other details (filled into metadata)."""
    for source in (native(record), meta(record)):
        if source.get(name) is not None:
            return source[name]
    return default


def edited_at(record: dict[str, Any]) -> str | None:
    """The spec marks an edit with a time or just `true`; then the edit lands one to five minutes after sending,
    fixed by the record's own time so it is the same at every size."""
    edited = pick(record, "edited")
    if not edited:
        return None
    if isinstance(edited, str):
        return edited
    sent = at(record["timestamp"])
    return (sent + timedelta(seconds=60 + int(sent.timestamp()) % 240)).isoformat()


SPEC_FIELDS = ("rrule", "title", "format", "daily", "chain", "series", "mail_type", "sender", "domain", "copy")
SLOT_SKIP = frozenset({"slot", "id", "time", "author", "reply_to_slot", "thread", "native", "facts", "len"})


def enrich(record: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Fill what the corpus record leaves out from its spec slot: native ids and the slot's details (recipients,
    durations, status, version labels...). The record's own values win, so a corpus that already carries them is
    read as is."""
    slots = {int(s["slot"]): s for s in spec.get("slots") or []}
    slot = slots.get(int(record.get("slot") or 0)) or {}
    info = dict(meta(record))
    for name in SPEC_FIELDS:
        if spec.get(name) is not None and info.get(name) is None:
            info[name] = spec[name]
    for name, value in slot.items():
        if name not in SLOT_SKIP and value is not None and info.get(name) is None:
            info[name] = value
    info["native"] = {**(slot.get("native") or {}), **native(record)}
    return {**record, "metadata": info}


def write_text(path: Path, text: str, stamp: str | datetime | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if stamp is not None:
        set_mtime(path, stamp)
    return path


def write_bytes(path: Path, data: bytes, stamp: str | datetime | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if stamp is not None:
        set_mtime(path, stamp)
    return path


@dataclass
class World:
    raw: dict[str, Any]
    people: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    containers: dict[str, dict[str, Any]] = field(default_factory=dict)
    accounts: dict[str, dict[str, Any]] = field(default_factory=dict)
    senders: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, raw: dict[str, Any]) -> World:
        world = cls(raw)
        for person in raw.get("people") or []:
            world.people[str(person.get("id") or person["key"])] = person
            world.by_name[str(person["name"])] = person
        world.containers = {str(c["id"]): c for c in raw.get("containers") or []}
        world.accounts = {str(a["account"]): a for a in raw.get("accounts") or []}
        world.senders = {str(s["id"]): s for s in raw.get("mail_senders") or []}
        return world

    SENDER_BOX: ClassVar[dict[str, str]] = {
        "receipt": "receipts",
        "shipping": "shipping",
        "delivery": "delivery",
        "booking": "bookings",
        "travel": "bookings",
        "newsletter": "news",
        "invite": "calendar-notification",
        "security": "security",
        "hr": "people",
    }

    def address(self, who: str, prefer: str = "work") -> str:
        """A person id, a mail sender id or an address, as the mail address it stands for."""
        if "@" in who:
            return who
        sender = self.senders.get(who)
        if sender is not None:
            box = self.SENDER_BOX.get(str(sender.get("category")), "no-reply")
            return f"{box}@{sender['domain']}.example"
        return self.email(self.person(who), prefer)

    def name(self, who: str) -> str:
        sender = self.senders.get(who)
        if sender is not None:
            return str(sender["name"])
        if "@" in who:
            for person in self.people.values():
                mails = (person.get("accounts") or {}).get("email") or {}
                if who in (mails.values() if isinstance(mails, dict) else [mails]):
                    return str(person["name"])
            return who
        return str(self.person(who).get("name") or who)

    @property
    def owner(self) -> dict[str, Any]:
        for person in self.people.values():
            if person.get("relation") == "self":
                return person
        raise ValueError("world.json has no person with relation 'self'")

    def person(self, key: str | None, name: str | None = None) -> dict[str, Any]:
        if key and key in self.people:
            return self.people[key]
        if name and name in self.by_name:
            return self.by_name[name]
        return {"key": key or "", "name": name or key or "", "accounts": {}}

    def email(self, person: dict[str, Any], prefer: str = "work") -> str:
        mails = (person.get("accounts") or {}).get("email") or {}
        if isinstance(mails, str):
            return mails
        found = mails.get(prefer) or next(iter(mails.values()), None)
        return str(found) if found else f"{slug(str(person.get('name', 'someone')), 30).replace('-', '.')}@mail.example"


@dataclass
class Inputs:
    """One size's corpus with the world and the specs it was written from."""

    data: Path
    size: str
    records: list[dict[str, Any]]
    specs: dict[str, dict[str, Any]]
    world: World

    @property
    def out(self) -> Path:
        return self.data / "native" / self.size

    @classmethod
    def load(cls, data: Path, size: str) -> Inputs:
        corpus = data / "corpus" / size / "corpus.jsonl"
        records = [json.loads(line) for line in corpus.read_text().splitlines() if line.strip()]
        specs_path = data / "sealed" / "specs.jsonl"
        specs = {}
        if specs_path.exists():
            for line in specs_path.read_text().splitlines():
                if line.strip():
                    spec = json.loads(line)
                    specs[str(spec["unit"])] = spec
        world = World.load(json.loads((data / "world" / "world.json").read_text()))
        records = [enrich(r, specs[str(r.get("unit"))]) if str(r.get("unit")) in specs else r for r in records]
        return cls(data, size, records, specs, world)

    def of(self, kind: str, *subs: str) -> list[dict[str, Any]]:
        return [r for r in self.records if r["kind"] == kind and (not subs or r.get("sub") in subs)]

    def container(self, record: dict[str, Any]) -> dict[str, Any]:
        spec = self.specs.get(str(record.get("unit"))) or {}
        return self.world.containers.get(str(spec.get("container"))) or {}


@dataclass
class Entry:
    """One line of imports.json: a native file and the command that imports it, in run order. `command` is an argv
    list whose first item is the CLI (wcat, tg, mail, files, slk, zm); None marks a file only the ceiling reads."""

    kind: str
    account: str
    profile: str | None
    path: str | None
    records: list[str]
    command: list[str] | None
    repeat_until: dict[str, Any] | None = None
    max_runs: int | None = None
    note: str | None = None

    def json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None or k in ("path", "command", "profile")}


def rel(out: Path, path: Path) -> str:
    return str(path.relative_to(out))

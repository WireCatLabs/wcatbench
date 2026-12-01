"""Assemble the written batches into the corpus the harness reads, trim noise to the exact count per kind, and write
the key bank with record ids. Scripts fill only dates, times, amounts, phone numbers, addresses and ids.

Files under the size folder: corpus.jsonl, questions.json (empty until the question bank is written by the
AGENT-TESTS method), key.json, manifest.json (the harness's four), keys.json (the full key bank with evidence and
trap record ids), roles.json (record id → spec, plant, role; for the checks, never mounted) and blind-sample.md.
"""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from wcatbench.core import dataset_files
from wcatbench.core.types import Record
from wcatbench.datasets.archive_round import COUNTS, MAIL_HUMAN_SHARE, messenger, specs

TZ = "+03:00"
# One fixed fictional block for every phone number (pii check allows only this prefix).
PHONE_BLOCK = "+7 (900) 000-"

TRANSLIT = dict(
    zip(
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
        [
            "a",
            "b",
            "v",
            "g",
            "d",
            "e",
            "e",
            "zh",
            "z",
            "i",
            "y",
            "k",
            "l",
            "m",
            "n",
            "o",
            "p",
            "r",
            "s",
            "t",
            "u",
            "f",
            "kh",
            "ts",
            "ch",
            "sh",
            "shch",
            "",
            "y",
            "",
            "e",
            "yu",
            "ya",
        ],
        strict=True,
    )
)
APP = {"telegram": "Telegram", "whatsapp": "WhatsApp", "max": "MAX"}


def latin(text: str) -> str:
    return "".join(TRANSLIT.get(ch, ch) for ch in text.lower() if ch.isalnum() or ch in " -").replace(" ", ".")


class World:
    def __init__(self, plan: dict[str, Any], seed: int) -> None:
        self.plan = plan
        self.people = specs.people_index(plan)
        self.chats = {c["key"]: c for c in plan["chats"]}
        self.auto = {m["key"]: m for m in plan["mail_auto"]}
        rng = random.Random(seed)  # noqa: S311  # nosec B311
        numbers = rng.sample(range(10000), len(self.people))
        self.phone = {
            key: f"{PHONE_BLOCK}{n // 100:02d}-{n % 100:02d}" for key, n in zip(self.people, numbers, strict=True)
        }
        domain = latin(plan["company"].get("domain") or "company")
        self.address = {}
        for key, person in self.people.items():
            org = person.get("org") or ""
            org_domain = (
                domain if org == plan["company"]["name"] or key == "owner" else latin(org)[:20].strip(".") or "mail"
            )
            self.address[key] = f"{latin(person['name'])}@{org_domain}.example"
        for key, sender in self.auto.items():
            self.address[key] = f"noreply@{latin(sender['name'])[:24].strip('.') or key}.example"

    def name(self, key: str) -> str:
        if key in self.people:
            return str(self.people[key]["name"])
        if key in self.auto:
            return str(self.auto[key]["name"])
        return key


def stamp(day: str, hhmm: str) -> str:
    hhmm = hhmm if re.fullmatch(r"\d{2}:\d{2}", hhmm or "") else "12:00"
    return f"{day}T{hhmm}:00{TZ}"


def times(start: str, count: int, given: list[str], rng: random.Random) -> list[str]:
    """The writer's times when they are valid and in order, else a plausible spread after `start`."""
    ok = all(re.fullmatch(r"\d{2}:\d{2}", t or "") for t in given) and given == sorted(given) and given[:1] >= [start]
    if ok and len(given) == count:
        return unround(given, rng)
    base = datetime.strptime(start if re.fullmatch(r"\d{2}:\d{2}", start) else "10:00", "%H:%M")
    out = []
    for _ in range(count):
        out.append(base.strftime("%H:%M"))
        base += timedelta(minutes=rng.choice([0, 1, 1, 2, 3, 5, 8, 15, 30, 60]))
        if base.hour >= 23:
            base = base.replace(hour=23, minute=min(base.minute, 58))
    return out


def unround(clock: list[str], rng: random.Random) -> list[str]:
    """Writers like round minutes (11:00, 12:30), and planned facts carry them most: a minute on a multiple of 5 moves
    by up to 4, keeping the order, so no record stands out by its clock."""
    out: list[str] = []
    for at in clock:
        hour, minute = int(at[:2]), int(at[3:])
        if minute % 5 == 0:
            minute = min(59, max(0, minute + rng.randint(-4, 4)))
        value = f"{hour:02d}:{minute:02d}"
        out.append(max(value, out[-1]) if out else value)
    return out


def inn_like(digits: str) -> bool:
    d = [int(c) for c in digits]

    def control(weights: list[int], part: list[int]) -> int:
        return sum(w * x for w, x in zip(weights, part, strict=False)) % 11 % 10

    if len(d) == 10:
        return control([2, 4, 10, 3, 5, 9, 4, 6, 8], d) == d[9]
    if len(d) == 12:
        return (
            control([7, 2, 4, 10, 3, 5, 9, 4, 6, 8], d) == d[10]
            and control([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8], d) == d[11]
        )
    return False


def luhn_like(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def clean(text: str, world_: World) -> str:
    """What a writer may slip in: a plan key in place of a name, or a tax or card number that passes its checksum and
    so could be a real one. Keys become names; such a number gets its last digit changed, which breaks the checksum."""

    def key_to_name(match: re.Match[str]) -> str:
        key = match.group(0)
        return world_.name(key) if key in world_.people or key in world_.auto else key

    text = re.sub(r"\b[a-z]+(?:_[a-z]+)+\b", key_to_name, text)

    def break_checksum(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = re.sub(r"\D", "", raw)
        if (len(digits) in (10, 12) and inn_like(digits)) or (13 <= len(digits) <= 19 and luhn_like(digits)):
            last = raw.rstrip()[-1]
            return raw[: raw.rstrip().rfind(last)] + str((int(last) + 1) % 10) + raw[len(raw.rstrip()) :]
        return raw

    return re.sub(r"(?<![\d-])\d(?:[ -]?\d){9,18}(?![\d-])", break_checksum, text)


def money(amount: float) -> str:
    whole, cents = divmod(round(amount * 100), 100)
    return f"{whole:,}".replace(",", " ") + f",{cents:02d} ₽"


def noise_amount(rng: random.Random) -> int:
    value = rng.lognormvariate(9.3, 1.3)
    step = 10 if value < 5000 else 100 if value < 100000 else 1000
    return max(150, round(value / step) * step)


def message_row(
    world_: World, spec: dict[str, Any], chat: dict[str, Any], name: str, at: str, text: str, events: list[str]
) -> dict[str, Any]:
    day = spec["date"]
    return {
        "kind": "message",
        "timestamp": stamp(day, at),
        "text": f"{day} · {APP[chat['app']]}, чат «{chat['title']}»\n{name} ({at}): {text}",
        "raw": text,
        "source": chat["title"],
        "thread": f"{chat['key']}",
        "author": name,
        "events": events,
        "metadata": {"app": chat["app"], "chat_type": chat["type"], "chat": chat["title"]},
    }


SENTENCE = re.compile(r"(?<=[.!?…)])\s+(?=\S)|\n+")
CLAUSE = re.compile(r",\s+|\s+[—–-]\s+|;\s+")
WORD = re.compile(r"[а-яёa-z0-9]+")


def manner(name: str) -> tuple[float, int]:
    """A person's way of sending a thought, fixed by the name: about a third send it as a burst of short messages, a
    quarter write long and whole, the rest split now and then. Returns the chance to split a message longer than the
    person's limit, and that limit. It never looks at what a message is about."""
    draw = random.Random(f"manner:{name}")  # noqa: S311  # nosec B311
    u = draw.random()
    if u < 0.35:
        return 0.85, draw.randint(35, 70)
    if u < 0.6:
        return 0.05, 220
    return 0.35, draw.randint(70, 140)


def pieces(text: str, rng: random.Random) -> list[str]:
    parts = [p.strip() for p in SENTENCE.split(text) if p.strip()]
    if len(parts) < 2:
        parts = [p.strip() for p in CLAUSE.split(text) if p.strip()]
    if len(parts) < 2:
        return [text]
    count = min(len(parts), rng.choice([2, 2, 3, 3, 4, 5, 6]))
    size = sum(map(len, parts)) / count
    out: list[str] = []
    for part in parts:
        if out and (len(out[-1]) < size * 0.6 or len(out) >= count or len(part) < 8):
            out[-1] = f"{out[-1]} {part}"
        else:
            out.append(part)
    return [p.rstrip(".") if rng.random() < 0.5 else p for p in out]


def stems(text: str) -> set[str]:
    return {w[:5] for w in WORD.findall(text.lower()) if len(w) > 2}


def holder(fragments: list[str], event: dict[str, Any]) -> int:
    """The fragment that says the event: the one with its value, else the most words of its wording."""
    forms = [f for f in event.get("forms") or [] if f]
    for n, text in enumerate(fragments):
        if forms and holds_number(text, forms):
            return n
    want = stems(" ".join([*forms, str(event.get("value") or ""), str(event.get("subject") or "")]))
    scores = [len(want & stems(text)) for text in fragments]
    return scores.index(max(scores))


def bursts(
    world_: World,
    spec: dict[str, Any],
    rows: list[dict[str, Any]],
    ledger: dict[str, dict[str, Any]],
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Messages over the author's limit split into a burst of short messages at sentence or clause ends, by the
    author's manner alone (the owner's chats: 43 % of 1-1 messages sit in runs of two or more). An event stays on
    the fragment that says it; the other fragments carry none."""
    chat = world_.chats[spec["where"]]
    if chat["type"] == "channel":
        return rows
    out = []
    for row in rows:
        chance, limit = manner(row["author"])
        raw = row["raw"]
        quote = ""
        if raw.startswith("↪ в ответ"):
            quote, _, raw = raw.partition("\n")
            quote += "\n"
        if row["author"].startswith("Бот") or len(raw) <= limit or rng.random() >= chance:
            out.append(row)
            continue
        fragments = pieces(raw, rng)
        if len(fragments) < 2:
            out.append(row)
            continue
        owner = {e: holder(fragments, ledger.get(e) or {}) for e in row["events"]}
        at = row["timestamp"][11:16]
        for n, text in enumerate(fragments):
            events = [e for e, k in owner.items() if k == n]
            out.append(message_row(world_, spec, chat, row["author"], at, (quote if n == 0 else "") + text, events))
    return out


def render(
    world_: World, spec: dict[str, Any], records: list[dict[str, Any]], rng: random.Random
) -> list[dict[str, Any]]:
    """One output row per written record: harness fields plus the event tags, which stay out of the text."""
    kind, day = spec["kind"], spec["date"]
    known = {e["id"] for e in spec.get("events", [])}
    tags = [[t for t in r.get("events") or [] if t in known] for r in records]
    rows = []
    if kind == "message":
        chat = world_.chats[spec["where"]]
        clock = times(spec["start"], len(records), [r.get("time", "") for r in records], rng)
        said_by: list[str] = []
        for index, (record, at) in enumerate(zip(records, clock, strict=True)):
            if record.get("author") == "bot":
                name = chat.get("bot") or f"Бот «{chat['title']}»"
            else:
                name = world_.name(
                    str(record.get("author") if record.get("author") in world_.people else spec["people"][0])
                )
            said_by.append(name)
            target = record.get("reply_to", -1)
            quote = ""
            # A real export keeps only the id of the message replied to, not a copy of its text, so a reply carries
            # the events it says itself and no others.
            if isinstance(target, int) and 0 <= target < index:
                quote = f"↪ в ответ {said_by[target]}\n"
            events = list(tags[index])
            rows.append(message_row(world_, spec, chat, name, at, quote + record["text"], events))
        return rows
    if kind == "mail":
        clock = times(spec["start"], len(records), [r.get("time", "") for r in records], rng)
        subject_root = ""
        for record, at, events in zip(records, clock, tags, strict=True):
            sender = record.get("author") or spec.get("sender") or "owner"
            receivers = [r for r in record.get("to") or [] if r in world_.address] or ["owner"]
            subject = record.get("subject") or subject_root or "(без темы)"
            subject_root = subject_root or subject
            head = (
                f"{day} · письмо «{subject}»\nОт: {world_.name(sender)} <{world_.address.get(sender, '')}>\n"
                "Кому: " + ", ".join(f"{world_.name(r)} <{world_.address[r]}>" for r in receivers)
            )
            rows.append(
                {
                    "kind": "mail",
                    "timestamp": stamp(day, at),
                    "text": f"{head}\n\n{record['text']}",
                    "source": "почта",
                    "thread": spec["id"],
                    "author": world_.name(sender),
                    "events": events,
                    "metadata": {"mail": spec["sub"], "subject": subject},
                }
            )
        return rows
    record = records[0]
    events = tags[0]
    others = [p for p in spec["people"] if p != "owner"] or ["owner"]
    at = spec["start"]
    names = ", ".join(world_.name(p) for p in spec["people"])
    metadata: dict[str, Any] = {}
    if kind == "calendar":
        end = (datetime.strptime(at, "%H:%M") + timedelta(minutes=int(record.get("duration_min") or 60))).strftime(
            "%H:%M"
        )
        text = f"{day} {at}–{end} · событие «{record['title']}»\nГде: {record.get('location', '')}\nУчастники: {names}"
        text += f"\n{record['description']}" if record.get("description") else ""
        title = record["title"]
    elif kind == "call":
        direction = {"incoming": "входящий", "outgoing": "исходящий", "missed": "пропущенный"}.get(
            record.get("direction", ""), "входящий"
        )
        seconds = 0 if direction == "пропущенный" else max(3, int(record.get("duration_sec") or 40))
        text = (
            f"{day} {at} · звонок, {direction}: {world_.name(others[0])}, {world_.phone.get(others[0], '')}, "
            f"{seconds // 60} мин {seconds % 60:02d} с"
        )
        text += f"\nПометка: {record['note']}" if record.get("note") else ""
        title = "звонок"
    elif kind in ("transcript", "video"):
        lines = [
            f"{world_.name(t['speaker']) if t['speaker'] in world_.people else t['speaker']}: {t['text']}"
            for t in record["turns"]
        ]
        what = (
            f"расшифровка звонка: {world_.name(others[0])}" if kind == "transcript" else f"встреча «{record['title']}»"
        )
        text = f"{day} {at} · {what}\n" + "\n".join(lines)
        title = record.get("title") or what
    elif kind in ("document", "note"):
        label = "документ" if kind == "document" else "заметка"
        author = others[0] if kind == "document" and rng.random() < 0.5 else "owner"
        text = f"{day} · {label} «{record['title']}» · {world_.name(author)}\n\n{record['text']}"
        title = record["title"]
    elif kind == "task":
        assignee = str(record.get("assignee") if record.get("assignee") in world_.people else others[0])
        comments = "\n".join(f"{world_.name(c['author'])}: {c['text']}" for c in record.get("comments") or [])
        text = (
            f"{day} · задача «{record['title']}» · {record.get('status', 'todo')} · исполнитель "
            f"{world_.name(assignee)}\n{record['description']}"
        )
        text += f"\n\nКомментарии:\n{comments}" if comments else ""
        title = record["title"]
    else:
        amount = float(spec.get("amount") or noise_amount(rng))
        direction = "поступление" if spec.get("direction") == "credit" else "списание"
        counterparty = spec.get("counterparty") or "перевод"
        text = f"{day} · выписка, {direction} {money(amount)} · {counterparty}\nНазначение: {record['purpose']}"
        title = counterparty
        metadata = {"counterparty": counterparty, "amount": f"{amount:.2f}", "direction": direction}
    return [
        {
            "kind": kind,
            "timestamp": stamp(day, at),
            "text": text,
            "source": kind,
            "thread": spec["id"],
            "author": world_.name(others[0] if kind in ("call", "transcript") else "owner"),
            "events": events,
            "metadata": {"title": str(title), **metadata},
        }
    ]


# Chat entries a writer does not produce well, added by script in the owner's shares per chat type, the same for
# every chat-day whatever it holds (design 14): media-only entries (the profile's empty-text share), captions on
# written messages (media share above empty share), links (half appended, half alone) and forwards.
STYLE_ROW = {
    "tg_dialog": "1-1 scope unset",
    "tg_group": "group scope unset",
    "whatsapp": "group scope unset",
    "max": "group scope unset",
    "tg_large": "large group or channel",
    "tg_channel": "large group or channel",
}
MEDIA = [("фото", 0.45), ("видео", 0.1), ("голосовое", 0.2), ("стикер", 0.15), ("файл", 0.05), ("кружок", 0.05)]
FILES = ["смета.xlsx", "график.pdf", "договор.docx", "IMG_2291.jpg", "отчёт.xlsx", "скрин.png", "план.pdf", "акт.pdf"]
SITES = ["docs", "drive", "maps", "shop", "news", "club", "tracker", "video", "forms", "wiki", "market", "tickets"]


def media_entry(rng: random.Random) -> str:
    kind = rng.choices([k for k, _ in MEDIA], weights=[w for _, w in MEDIA])[0]
    if kind in ("голосовое", "кружок"):
        return f"[{kind} 0:{rng.randint(3, 59):02d}]"
    if kind == "файл":
        return f"[файл: {rng.choice(FILES)}]"
    return f"[{kind}]"


def link(rng: random.Random) -> str:
    path = rng.choice(["p", "item", "s", "view", "r"])
    return f"https://{rng.choice(SITES)}.example/{path}/{rng.randrange(1000, 99999)}"


def chance(rng: random.Random, value: float) -> int:
    whole = int(value)
    return whole + (1 if rng.random() < value - whole else 0)


def related(world_: World, chat: dict[str, Any], other_key: str) -> bool:
    """Where a forward may come from: a channel, a chat of the same project, or a chat sharing someone besides the
    owner (review FIND-3)."""
    other = world_.chats.get(other_key) or {}
    if other.get("type") == "channel":
        return True
    if chat.get("project") and other.get("project") == chat.get("project"):
        return True
    return bool((set(chat["members"]) & set(other.get("members") or [])) - {"owner"})


DIGITS = re.compile(r"(?<=\d)[ \u00a0.](?=\d{3}\b)")


def holds_number(text: str, forms: list[str]) -> bool:
    flat = DIGITS.sub("", text.lower())
    return any(
        re.search(rf"(?<![\w]){re.escape(DIGITS.sub('', f.lower()))}(?![\w])", flat)
        for f in forms
        if re.search(r"\d", f)
    )


def tag_values(rows: list[dict[str, Any]], spec: dict[str, Any], ledger: dict[str, dict[str, Any]]) -> None:
    """A record in the thread that holds an event's number is a record of that event, tagged or not: the script
    decides from the text, the same way for every event (review BUG-4)."""
    for event in spec.get("events", []):
        forms = (ledger.get(event["id"]) or {}).get("forms") or []
        if not any(re.search(r"\d", f) for f in forms):
            continue
        for row in rows:
            if event["id"] not in row["events"] and holds_number(row.get("raw") or row["text"], forms):
                row["events"] = [*row["events"], event["id"]]


def entries(
    world_: World,
    spec: dict[str, Any],
    rows: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    shares: dict[str, float],
    rng: random.Random,
) -> list[dict[str, Any]]:
    """The chat-day with media, link and forward entries added. Forwards copy a message from another chat (or a
    channel post) said before, with its event tags."""
    chat = world_.chats[spec["where"]]
    empty, media, links, forward = (shares.get(k, 0.0) for k in ("empty_text", "media", "link", "forward"))
    total = len(rows) / max(0.3, 1 - empty - forward - links / 2)
    caption = max(0.0, media - empty) * total / max(1, len(rows))
    out = []
    for row in rows:
        text = row["raw"]
        if rng.random() < caption:
            text = f"[{rng.choice(['фото', 'фото', 'видео'])}] {text}"
        if rng.random() < links / 2 * total / max(1, len(rows)):
            text = f"{text} {link(rng)}"
        if text != row["raw"]:
            row = message_row(world_, spec, chat, row["author"], row["timestamp"][11:16], text, row["events"])
        out.append(row)
    authors = [world_.name(p) for p in (chat["members"][:1] if chat["type"] == "channel" else spec["people"])]
    earlier = [
        r
        for r in pool
        if r["timestamp"] < out[0]["timestamp"] and r["source"] != chat["title"] and related(world_, chat, r["thread"])
    ]
    added: list[tuple[str, list[str]]] = []
    added += [(media_entry(rng), []) for _ in range(chance(rng, empty * total))]
    added += [(link(rng), []) for _ in range(chance(rng, links / 2 * total))]
    for _ in range(chance(rng, forward * total)):
        if not earlier:
            break
        source = rng.choice(earlier)
        added.append((f"[переслано от {source['author']}]\n{source['raw']}", list(source["events"])))
    for text, events in added:
        at = rng.randrange(len(out) + 1)
        clock = out[max(0, at - 1)]["timestamp"][11:16]
        name = rng.choice(authors)
        out.insert(at, message_row(world_, spec, chat, name, clock, text, events))
    return out


def bucket(row: dict[str, Any], spec: dict[str, Any]) -> str:
    return specs.bucket_of(str(spec["sub"])) if row["kind"] in ("message", "mail") else str(row["kind"])


def targets(size: str) -> dict[str, int]:
    counts = COUNTS[size]
    human = round(counts["mail"] * MAIL_HUMAN_SHARE)
    out = {k: v for k, v in counts.items() if k not in ("message", "mail")}
    return out | messenger(size) | {"human": human, "auto": counts["mail"] - human}


def trim(
    rows: list[dict[str, Any]], spec_of: dict[str, dict[str, Any]], size: str, rng: random.Random
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Drop rows until each bucket meets its target, blind to events: whole threads first, then the tail of a thread,
    so a chat-day never loses its middle."""
    want = targets(size)
    keep = list(rows)
    short: dict[str, int] = {}
    for name, target in want.items():
        mine = [r for r in keep if bucket(r, spec_of[r["spec"]]) == name]
        excess = len(mine) - target
        if excess < 0:
            short[name] = -excess
            continue
        threads: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in mine:
            threads[row["spec"]].append(row)
        order = list(threads)
        rng.shuffle(order)
        drop: set[int] = set()
        for spec_id in order:
            if excess <= 0:
                break
            if len(threads[spec_id]) <= excess:
                drop.update(id(r) for r in threads[spec_id])
                excess -= len(threads[spec_id])
        for spec_id in order:
            for row in reversed(threads[spec_id]):
                if excess <= 0 or len([r for r in threads[spec_id] if id(r) not in drop]) <= 1:
                    break
                if id(row) not in drop:
                    drop.add(id(row))
                    excess -= 1
        keep = [r for r in keep if id(r) not in drop]
    return keep, short


def build(world_dir: Path, size_dir: Path, size: str, seed: int, partial: bool = False) -> dict[str, Any]:
    """The corpus and tags.json (record id → spec, bucket, events). Keys are picked after this, by keys.py. A partial
    export (a pilot) keeps every written record and trims nothing."""
    plan = json.loads((world_dir / "world-a1.json").read_text())
    world_ = World(plan, seed)
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    profile = specs.load_profile()
    spec_list = [json.loads(line) for line in (size_dir / "specs.jsonl").read_text().splitlines()]
    spec_of = {s["id"]: s for s in spec_list}
    written: dict[str, list[dict[str, Any]]] = {}
    for path in sorted((size_dir / "written").glob("b*.json")):
        for thread in json.loads(path.read_text())["threads"]:
            written[thread["spec"]] = thread["records"]
    missing = []
    rendered: dict[str, list[dict[str, Any]]] = {}
    for spec in spec_list:
        records = written.get(spec["id"])
        if not records:
            missing.append(spec["id"])
            continue
        rendered[spec["id"]] = [
            row | {"spec": spec["id"], "text": clean(row["text"], world_)} for row in render(world_, spec, records, rng)
        ]
    ledger_path = size_dir / "ledger.json"
    ledger = {e["id"]: e for e in json.loads(ledger_path.read_text())} if ledger_path.exists() else {}
    for spec_id, spec_rows in rendered.items():
        if spec_of[spec_id]["kind"] == "message":
            rendered[spec_id] = spec_rows = bursts(world_, spec_of[spec_id], spec_rows, ledger, rng)
        tag_values(spec_rows, spec_of[spec_id], ledger)
    pool = [r for rows in rendered.values() for r in rows if r["kind"] == "message" and 20 <= len(r["raw"]) <= 600]
    rows: list[dict[str, Any]] = []
    for spec_id, spec_rows in rendered.items():
        spec = spec_of[spec_id]
        if spec["kind"] == "message":
            shares = specs.chat_style(profile, STYLE_ROW[spec["sub"]]).get("shares", {})
            spec_rows = [r | {"spec": spec_id} for r in entries(world_, spec, spec_rows, pool, shares, rng)]
        rows += spec_rows
    short: dict[str, int] = {}
    if not partial:
        rows, short = trim(rows, spec_of, size, rng)
    rng.shuffle(rows)
    ids = rng.sample(range(16**10), len(rows))
    thread_names = sorted({row["thread"] for row in rows})
    opaque = dict(zip(thread_names, (f"{n:08x}" for n in rng.sample(range(16**8), len(thread_names))), strict=True))
    corpus, tags = [], {}
    for row, n in zip(rows, ids, strict=True):
        rid = f"{n:010x}"
        corpus.append(
            Record(
                id=rid,
                kind=row["kind"],
                timestamp=row["timestamp"],
                text=row["text"],
                source=row["source"],
                thread=opaque[row["thread"]],
                author=row["author"],
                metadata=row["metadata"],
            )
        )
        spec = spec_of[row["spec"]]
        tags[rid] = {
            "spec": row["spec"],
            "sub": bucket(row, spec),
            "chat_sub": spec["sub"],
            "events": row["events"],
            "topic": spec.get("project") or spec.get("where") or "",
        }
    corpus_sha, _ = dataset_files.write(size_dir, corpus, [], [])
    dataset_files.write_json(size_dir / "tags.json", tags)
    kinds: dict[str, int] = defaultdict(int)
    for record in corpus:
        kinds[record.kind] += 1
    summary = {"records": len(corpus), "kinds": dict(kinds), "short": short, "missing_specs": len(missing)}
    dataset_files.write_json(size_dir / "export-summary.json", summary | {"corpus_sha256": corpus_sha})
    print(json.dumps(summary, ensure_ascii=False))  # noqa: T201
    return summary


SAMPLE = {
    "message": 12,
    "mail": 10,
    "calendar": 2,
    "call": 2,
    "transcript": 3,
    "video": 2,
    "document": 3,
    "note": 2,
    "task": 2,
    "payment": 2,
}
CAP = 2500


def blind_sample(size_dir: Path, seed: int) -> Path:
    """40 records mixed across kinds, in random order, with no id, role or spec: for the owner's and a reviewer's
    blind read. Which records they are stays in blind-sample-key.json beside it, not in the sample."""
    rng = random.Random(seed + 40)  # noqa: S311  # nosec B311
    corpus = [json.loads(line) for line in (size_dir / dataset_files.CORPUS).read_text().splitlines()]
    roles = json.loads((size_dir / "roles.json").read_text())
    chosen = []
    for kind, count in SAMPLE.items():
        pool = [r for r in corpus if r["kind"] == kind]
        if kind == "mail":
            human = [r for r in pool if r["metadata"].get("mail") == "human"]
            auto = [r for r in pool if r["metadata"].get("mail") == "auto"]
            chosen += rng.sample(human, min(len(human), count // 2)) + rng.sample(
                auto, min(len(auto), count - count // 2)
            )
        else:
            chosen += rng.sample(pool, min(len(pool), count))
    rng.shuffle(chosen)
    lines = [
        f"# Blind reading sample, memory-r2 {size_dir.name}",
        "",
        "40 records drawn at random across kinds, ids and roles masked. For each, mark **real** (reads like a",
        "real work or personal message, mail, call, document, note or payment) or **filler** (template, "
        "padding, AI tone). Pass: at least 36 of 40 real for each reader (design 4.7 `realism`, scaled to 40).",
        "Long records are cut at 2,500 characters.",
        "",
    ]
    key = []
    for n, record in enumerate(chosen, 1):
        text = record["text"] if len(record["text"]) <= CAP else record["text"][:CAP] + "\n[…обрезано]"
        lines += [f"## Запись {n} ({record['kind']})", "", "```text", text, "```", "", "Оценка: real / filler", ""]
        key.append({"n": n, "id": record["id"], "kind": record["kind"], "role": roles[record["id"]]["role"]})
    out = size_dir / "blind-sample.md"
    out.write_text("\n".join(lines))
    (size_dir / "blind-sample-key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1))
    print(out)  # noqa: T201
    return out

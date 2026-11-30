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
from wcatbench.core.types import AnswerKey, DatasetManifest, Privacy, Record
from wcatbench.datasets.archive_round import COUNTS, MAIL_HUMAN_SHARE, MESSENGER, specs, world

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


NUMBER = re.compile(r"(?<![\d,.:(+])(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,})(?![\d:])")


def key_numbers(keys: list[dict[str, Any]]) -> set[int]:
    forms = [
        f for k in keys for f in [*k.get("value_forms", []), *k.get("stale_forms", []), *k.get("absent_forms", [])]
    ]
    return {int(re.sub(r"\D", "", m.group(0))) for f in forms for m in NUMBER.finditer(str(f))}


def shift_key_numbers(text: str, taken: set[int]) -> str:
    """The writer reuses a planted number in other specs of the same batch. Scripts own amounts, so a key number in a
    noise record moves to a near value of the same shape."""

    def shift(match: re.Match[str]) -> str:
        raw = match.group(0)
        value = int(re.sub(r"\D", "", raw))
        year = 1990 <= value <= 2030 and re.match(r"\s*(год|г\.)", match.string[match.end() :])
        if value not in taken or year:
            return raw
        step = 100 if value % 100 == 0 else 10 if value % 10 == 0 else 7
        new = value + step
        while new in taken:
            new += step
        digits = str(new)
        if " " in raw or "\u00a0" in raw:
            digits = f"{new:,}".replace(",", raw[-4])
        return digits

    return NUMBER.sub(shift, text)


def money(amount: float) -> str:
    whole, cents = divmod(round(amount * 100), 100)
    return f"{whole:,}".replace(",", " ") + f",{cents:02d} ₽"


def noise_amount(rng: random.Random) -> int:
    value = rng.lognormvariate(9.3, 1.3)
    step = 10 if value < 5000 else 100 if value < 100000 else 1000
    return max(150, round(value / step) * step)


def render(
    world_: World, spec: dict[str, Any], records: list[dict[str, Any]], rng: random.Random
) -> list[dict[str, Any]]:
    """One output row per written record: harness fields plus the plant tag, which stays out of the text."""
    kind, day = spec["kind"], spec["date"]
    rows = []
    if kind == "message":
        chat = world_.chats[spec["where"]]
        clock = times(spec["start"], len(records), [r.get("time", "") for r in records], rng)
        said_by: list[str] = []
        for index, (record, at) in enumerate(zip(records, clock, strict=True)):
            if record.get("author") == "bot":
                name = f"Бот «{chat['title']}»"
            else:
                name = world_.name(
                    str(record.get("author") if record.get("author") in world_.people else spec["people"][0])
                )
            said_by.append(name)
            target = record.get("reply_to", -1)
            quote = ""
            if isinstance(target, int) and 0 <= target < index:
                quoted = records[target]
                # A quote copies the earlier text, so a planted value would show up outside its evidence record.
                snippet = (
                    "" if quoted.get("plant") else f": «{quoted['text'][:60]}{'…' if len(quoted['text']) > 60 else ''}»"
                )
                quote = f"↪ в ответ {said_by[target]}{snippet}\n"
            text = f"{day} · {APP[chat['app']]}, чат «{chat['title']}»\n{name} ({at}): {quote}{record['text']}"
            rows.append(
                {
                    "kind": "message",
                    "timestamp": stamp(day, at),
                    "text": text,
                    "source": chat["title"],
                    "thread": f"{chat['key']}",
                    "author": name,
                    "plant": record.get("plant", ""),
                    "metadata": {"app": chat["app"], "chat_type": chat["type"], "chat": chat["title"]},
                }
            )
        return rows
    if kind == "mail":
        clock = times(spec["start"], len(records), [r.get("time", "") for r in records], rng)
        subject_root = ""
        for record, at in zip(records, clock, strict=True):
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
                    "plant": record.get("plant", ""),
                    "metadata": {"mail": spec["sub"], "subject": subject},
                }
            )
        return rows
    record = records[0]
    others = [p for p in spec["people"] if p != "owner"] or ["owner"]
    at = spec["start"]
    names = ", ".join(world_.name(p) for p in spec["people"])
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
        author = (
            spec["plants"][0]["author"]
            if spec["plants"]
            else (others[0] if kind == "document" and rng.random() < 0.5 else "owner")
        )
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
        plant_amount = next((p.get("amount") for p in spec["plants"] if p.get("amount")), None)
        amount = float(plant_amount) if plant_amount else noise_amount(rng)
        direction = "поступление" if record.get("direction") == "credit" else "списание"
        text = (
            f"{day} · выписка, {direction} {money(amount)} · {record['counterparty']}\nНазначение: {record['purpose']}"
        )
        title = record["counterparty"]
    return [
        {
            "kind": kind,
            "timestamp": stamp(day, at),
            "text": text,
            "source": kind,
            "thread": spec["id"],
            "author": world_.name(others[0] if kind in ("call", "transcript") else "owner"),
            "plant": record.get("plant", ""),
            "metadata": {"title": str(title)},
        }
    ]


def bucket(row: dict[str, Any], spec: dict[str, Any]) -> str:
    return str(spec["sub"]) if row["kind"] in ("message", "mail") else str(row["kind"])


def targets(size: str) -> dict[str, int]:
    counts = COUNTS[size]
    human = round(counts["mail"] * MAIL_HUMAN_SHARE)
    out = {k: v for k, v in counts.items() if k not in ("message", "mail")}
    return out | dict(MESSENGER) | {"human": human, "auto": counts["mail"] - human}


def trim(
    rows: list[dict[str, Any]], spec_of: dict[str, dict[str, Any]], size: str, rng: random.Random
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Drop noise rows until each bucket meets its target. Planted rows stay; whole noise threads go first, then
    the tail of a thread, then the head, so a chat-day never loses its middle."""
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
            noise = [r for r in threads[spec_id] if not r["plant"]]
            if len(noise) == len(threads[spec_id]) and len(noise) <= excess:
                drop.update(id(r) for r in noise)
                excess -= len(noise)
        for spec_id in order:
            if excess <= 0:
                break
            tail = [r for r in reversed(threads[spec_id]) if id(r) not in drop]
            for row in tail:
                if excess <= 0 or row["plant"] or len([r for r in threads[spec_id] if id(r) not in drop]) <= 1:
                    break
                drop.add(id(row))
                excess -= 1
        # Days whose tail is planted can still lose noise from their head.
        for spec_id in order:
            for row in threads[spec_id]:
                if excess <= 0 or row["plant"] or len([r for r in threads[spec_id] if id(r) not in drop]) <= 1:
                    break
                if id(row) not in drop:
                    drop.add(id(row))
                    excess -= 1
        keep = [r for r in keep if id(r) not in drop]
    return keep, short


def build(world_dir: Path, size_dir: Path, size: str, seed: int) -> dict[str, Any]:
    plan, _story, keys = world.load(world_dir)
    world_ = World(plan, seed)
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    spec_list = [json.loads(line) for line in (size_dir / "specs.jsonl").read_text().splitlines()]
    spec_of = {s["id"]: s for s in spec_list}
    rows: list[dict[str, Any]] = []
    missing = []
    written: dict[str, list[dict[str, Any]]] = {}
    for path in sorted((size_dir / "written").glob("b*.json")):
        for thread in json.loads(path.read_text())["threads"]:
            written[thread["spec"]] = thread["records"]
    taken = key_numbers(keys)
    for spec in spec_list:
        records = written.get(spec["id"])
        if not records:
            missing.append(spec["id"])
            continue
        for row in render(world_, spec, records, rng):
            text = clean(row["text"], world_)
            rows.append(row | {"spec": spec["id"], "text": text if row["plant"] else shift_key_numbers(text, taken)})
    rows, short = trim(rows, spec_of, size, rng)
    rng.shuffle(rows)
    ids = rng.sample(range(16**10), len(rows))
    corpus, roles = [], {}
    plant_role = {p["plant"]: p for p in specs.planted(keys)}
    thread_names = sorted({row["thread"] for row in rows})
    opaque = dict(zip(thread_names, (f"{n:08x}" for n in rng.sample(range(16**8), len(thread_names))), strict=True))
    for row, n in zip(rows, ids, strict=True):
        rid = f"{n:010x}"
        row["id"] = rid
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
        plant = plant_role.get(row["plant"]) if row["plant"] else None
        roles[rid] = {
            "spec": row["spec"],
            "sub": spec_of[row["spec"]]["sub"],
            "plant": row["plant"],
            "role": plant["role"] if plant else "noise",
            "key": plant["key"] if plant else "",
            "trap": plant.get("trap", "") if plant else "",
            "topic": spec_of[row["spec"]].get("mention") or spec_of[row["spec"]].get("where") or "",
        }
    # A planted fact may be split over 2-3 messages: every record that carries its plant id is evidence (or trap).
    by_plant: dict[str, list[str]] = defaultdict(list)
    for rid, role in roles.items():
        if role["plant"]:
            by_plant[role["plant"]].append(rid)
    bank = []
    for key in keys:
        evidence_plants = [f"{key['id']}-e{n + 1}" for n in range(len(key.get("evidence") or []))]
        trap_plants = [f"{key['id']}-t{n + 1}" for n in range(len(key.get("traps") or []))]
        evidence = [rid for plant in evidence_plants for rid in by_plant.get(plant, [])]
        traps = [rid for plant in trap_plants for rid in by_plant.get(plant, [])]
        trap_labels = [t.get("trap", "") for t in key.get("traps") or []]
        trap_kinds = [
            label for plant, label in zip(trap_plants, trap_labels, strict=True) for _ in by_plant.get(plant, [])
        ]
        missing = [plant for plant in evidence_plants if plant not in by_plant]
        bank.append(
            {
                k: key.get(k)
                for k in (
                    "id",
                    "type",
                    "ask",
                    "entity",
                    "answer",
                    "value_forms",
                    "stale_forms",
                    "absent_forms",
                    "event",
                )
            }
            | {
                "evidence": evidence,
                "traps": traps,
                "trap_kinds": trap_kinds,
                "missing_evidence": missing,
                "evidence_specs": key.get("evidence") or [],
                "trap_specs": key.get("traps") or [],
            }
        )
    answer_keys = [
        AnswerKey(
            question_id=k["id"],
            answers=(str(k["answer"]),),
            sources=tuple(e for e in k["evidence"] if e),
            stale_answers=tuple(k.get("stale_forms") or ()),
        )
        for k in bank
    ]
    corpus_sha, key_sha = dataset_files.write(size_dir, corpus, [], answer_keys)
    dataset_files.write_json(size_dir / "keys.json", bank)
    dataset_files.write_json(size_dir / "roles.json", roles)
    kinds: dict[str, int] = defaultdict(int)
    for record in corpus:
        kinds[record.kind] += 1
    manifest = DatasetManifest(
        name=f"memory-r2-{size}",
        version=1,
        privacy=Privacy.SYNTHETIC,
        params={"seed": seed},
        records=len(corpus),
        questions=0,
        corpus_sha256=corpus_sha,
        key_sha256=key_sha,
        extra={
            "language": "ru",
            "size": size,
            "kinds": dict(kinds),
            "short": short,
            "missing_specs": len(missing),
            "keys": len(bank),
            "note": "questions are written after the owner's review of the data",
        },
    )
    dataset_files.write_json(size_dir / dataset_files.MANIFEST, manifest.model_dump(mode="json"))
    summary = {"records": len(corpus), "kinds": dict(kinds), "short": short, "missing_specs": len(missing)}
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
        "# Blind reading sample, memory-r2 1x",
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

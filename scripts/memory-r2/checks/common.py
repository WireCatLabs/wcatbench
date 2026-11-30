"""What every check reads: the corpus, the roles of its records, the key bank and the world plan."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pymorphy3

WORD = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)


@cache
def morph() -> pymorphy3.MorphAnalyzer:
    return pymorphy3.MorphAnalyzer()


@cache
def lemma(word: str) -> str:
    word = word.lower().replace("ё", "е")
    if not re.search("[а-я]", word):
        return word
    return str(morph().parse(word)[0].normal_form).replace("ё", "е")


def lemmas(text: str) -> set[str]:
    return {lemma(w) for w in WORD.findall(text)}


def norm(text: str) -> str:
    """Lowercase, yo as ye, any space between digits removed, so «47 500» and «47500» compare equal."""
    text = text.lower().replace("ё", "е").replace(" ", " ").replace(" ", " ")
    return re.sub(r"(?<=\d)[ .](?=\d{3}\b)", "", text)


NUMBER_WORDS = {
    "ноль": 0,
    "один": 1,
    "два": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
    "сто": 100,
    "двести": 200,
    "триста": 300,
    "четыреста": 400,
    "пятьсот": 500,
    "шестьсот": 600,
    "семьсот": 700,
    "восемьсот": 800,
    "девятьсот": 900,
    "первый": 1,
    "второй": 2,
    "третий": 3,
    "четвёртый": 4,
    "пятый": 5,
    "шестой": 6,
    "седьмой": 7,
    "восьмой": 8,
    "девятый": 9,
    "десятый": 10,
    "одиннадцатый": 11,
    "двенадцатый": 12,
    "тринадцатый": 13,
    "четырнадцатый": 14,
    "пятнадцатый": 15,
    "шестнадцатый": 16,
    "семнадцатый": 17,
    "восемнадцатый": 18,
    "девятнадцатый": 19,
    "двадцатый": 20,
    "тридцатый": 30,
    "сороковой": 40,
    "пятидесятый": 50,
    "сотый": 100,
}
SCALES = {"тысяча": 1000, "миллион": 1_000_000}


def place(value: int) -> int:
    return 10 ** (len(str(value)) - 1)


def spoken_numbers(text: str) -> str:
    """Speech-to-text writes numbers as words («семь миллионов девятьсот сорок тысяч»); turn them into digits so a
    value form can match a transcript."""
    out: list[str] = []
    total = current = 0
    smallest = 0
    started = False

    def flush() -> None:
        nonlocal total, current, smallest, started
        if started:
            out.append(str(total + current))
        total = current = smallest = 0
        started = False

    gap = ""
    for token in re.split(r"(\w+)", text):
        if started and token and not token.strip():
            gap = token
            continue
        lemma = morph().parse(token)[0].normal_form if token.isalpha() else ""
        value = NUMBER_WORDS.get(lemma) if lemma else None
        scale = SCALES.get(lemma) if lemma else None
        if value is not None:
            if started and current and not (place(smallest) > place(value)):
                flush()
            if not started:
                out.append(gap)
            gap = ""
            current += value
            smallest = value
            started = True
            continue
        if scale:
            if not started:
                out.append(gap)
            total += (current or 1) * scale
            current = smallest = 0
            started = True
            gap = ""
            continue
        flush()
        out.append(gap)
        gap = ""
        out.append(token)
    flush()
    out.append(gap)
    return "".join(out)


def has_form(text_norm: str, form: str) -> bool:
    form_norm = norm(form).strip()
    if not form_norm:
        return False
    pattern = re.escape(form_norm)
    return re.search(rf"(?<![\w]){pattern}(?![\w])", text_norm) is not None


def body(text: str) -> str:
    """The record without its first line (date and place), which every record of a kind shares in shape."""
    return text.split("\n", 1)[1] if "\n" in text else text


@dataclass
class Result:
    name: str
    ok: bool
    summary: str
    details: list[str] = field(default_factory=list)
    numbers: dict[str, Any] = field(default_factory=dict)
    fails: bool = True


@dataclass
class Data:
    folder: Path
    size: str
    corpus: list[dict[str, Any]]
    roles: dict[str, dict[str, Any]]
    keys: list[dict[str, Any]]
    world: dict[str, Any]
    _lemmas: dict[str, set[str]] = field(default_factory=dict)
    _norm: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, folder: Path) -> Data:
        corpus = [json.loads(line) for line in (folder / "corpus.jsonl").read_text().splitlines()]
        world_dir = folder.parent / "world"
        world_file = world_dir / "world-a1.json" if (world_dir / "world-a1.json").exists() else world_dir / "world.json"
        return cls(
            folder=folder,
            size=folder.name,
            corpus=corpus,
            roles=json.loads((folder / "roles.json").read_text()),
            keys=json.loads((folder / "keys.json").read_text()),
            world=json.loads(world_file.read_text()),
        )

    def lemmas_of(self, record: dict[str, Any]) -> set[str]:
        if record["id"] not in self._lemmas:
            self._lemmas[record["id"]] = lemmas(record["text"])
        return self._lemmas[record["id"]]

    def norm_of(self, record: dict[str, Any]) -> str:
        if record["id"] not in self._norm:
            text = record["text"]
            self._norm[record["id"]] = norm(spoken_numbers(text) if record["kind"] in ("transcript", "video") else text)
        return self._norm[record["id"]]

    def planned_text(self, record: dict[str, Any]) -> str:
        """The plan's own wording for a planted record (empty for noise): what the plan meant it to say."""
        plant = self.roles[record["id"]].get("plant") or ""
        if not plant:
            return ""
        key_id, _, tail = plant.rpartition("-")
        key = next((k for k in self.keys if k["id"] == key_id), None)
        if key is None:
            return ""
        specs = key["evidence_specs"] if tail.startswith("e") else key["trap_specs"]
        index = int(tail[1:]) - 1
        return str(specs[index].get("states", "")) if 0 <= index < len(specs) else ""

    def bucket(self, record: dict[str, Any]) -> str:
        return str(self.roles[record["id"]]["sub"])

    def planted(self, record: dict[str, Any]) -> bool:
        return self.roles[record["id"]]["role"] != "noise"

    def entity_terms(self, key: str) -> list[set[str]]:
        """Each way of naming a project or a person, as a set of lemmas that must all occur."""
        terms: list[str] = []
        for project in self.world["projects"]:
            if project["key"] == key:
                terms += [project["name"], *project.get("aliases", [])]
        people = {p["key"]: p for p in self.world["people"]} | {"owner": self.world["owner"]}
        if key in people:
            person = people[key]
            shorts = [p.get("short", "") for p in people.values()]
            short = person.get("short", "")
            terms += [person["name"], person["name"].split()[-1], short if shorts.count(short) == 1 else ""]
        for sender in self.world.get("mail_auto", []):
            if sender["key"] == key:
                terms.append(sender["name"])
        mine = [lemmas(t) for t in terms if t and lemmas(t)]
        # An alias that is part of another project's name («логист» inside «Логист-Плюс») names neither: drop it, so a
        # look-alike's record does not count as this project's.
        others = [
            lemmas(n) for p in self.world["projects"] if p["key"] != key for n in [p["name"], *p.get("aliases", [])]
        ]
        return [t for t in mine if not any(t < o or t == o for o in others)] or mine

    def mentions(self, record: dict[str, Any], key: str) -> bool:
        """The record names the entity in its text, or sits in a thread about that project: a chat's title tells the
        reader what the chat is about even when no message names it (review RISK-2)."""
        if (self.roles.get(record["id"]) or {}).get("topic") == key:
            return True
        have = self.lemmas_of(record)
        return any(term <= have for term in self.entity_terms(key))


BURST_GAP = timedelta(minutes=10)


def bursts(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Records of one author in one thread, each within 10 minutes of the previous one, joined into one record. A fact
    said over a burst («перевёл» / «18к за корт» / «за двоих») counts as held by the burst (DESIGN 14, round 4)."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in sorted(records, key=lambda r: r["timestamp"]):
        groups.setdefault((record.get("thread", ""), record.get("author", "")), []).append(record)
    out = []
    for items in groups.values():
        run = [items[0]]
        for record in [*items[1:], None]:
            gap = (
                datetime.fromisoformat(record["timestamp"]) - datetime.fromisoformat(run[-1]["timestamp"])
                if record
                else BURST_GAP * 2
            )
            if record and gap <= BURST_GAP:
                run.append(record)
                continue
            if len(run) > 1:
                ids = "+".join(r["id"] for r in run)
                out.append({"id": f"burst:{ids}", "kind": run[0]["kind"], "text": "\n".join(r["text"] for r in run)})
            if record:
                run = [record]
    return out

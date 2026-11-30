"""What every check reads: the corpus, the roles of its records, the key bank and the world plan."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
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
        return cls(
            folder=folder,
            size=folder.name,
            corpus=corpus,
            roles=json.loads((folder / "roles.json").read_text()),
            keys=json.loads((folder / "keys.json").read_text()),
            world=json.loads((world_dir / "world.json").read_text()),
        )

    def lemmas_of(self, record: dict[str, Any]) -> set[str]:
        if record["id"] not in self._lemmas:
            self._lemmas[record["id"]] = lemmas(record["text"])
        return self._lemmas[record["id"]]

    def norm_of(self, record: dict[str, Any]) -> str:
        if record["id"] not in self._norm:
            self._norm[record["id"]] = norm(record["text"])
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
        mine = [lemmas(t) for t in terms if t and lemmas(t)]
        # An alias that is part of another project's name («логист» inside «Логист-Плюс») names neither: drop it, so a
        # look-alike's record does not count as this project's.
        others = [
            lemmas(n) for p in self.world["projects"] if p["key"] != key for n in [p["name"], *p.get("aliases", [])]
        ]
        return [t for t in mine if not any(t < o or t == o for o in others)] or mine

    def mentions(self, record: dict[str, Any], key: str) -> bool:
        have = self.lemmas_of(record)
        return any(term <= have for term in self.entity_terms(key))

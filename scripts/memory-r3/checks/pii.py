"""PII-1 names, PII-2 identifiers, PII-3 brands and public bodies (DESIGN §8), the English port of v2's `pii`.

Lists: the generator's name pool (names.json), famous people and brands from Wikidata (build_lists.py). The owner's
own identifiers are read in-process by v2's `owner_identifiers` and never printed: a hit names the record and the
kind of identifier only.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404  # fixed argv
from functools import cache
from pathlib import Path
from typing import Any

from checks.pii import EMAIL, RESERVED, URL, luhn, owner_identifiers
from wcatbench.datasets.memory_r3.questions.data import Round

from .common import REPO, config, load, result, write

# Unicode letters, so "Pathé" stays one token and never matches the word "Path".
TOKEN = re.compile(r"[^\W_](?:[\w&'+.\-]*[\w+&])?")
SPACE_ONLY = re.compile(r"[ \t]+")
FULL_NAME = re.compile(r"\b([A-Z][a-z]+(?:-[A-Z][a-z]+)?) ((?:Mc|Mac|O')?[A-Z][a-z]+(?:-[A-Z][a-z]+)?)\b")
# Ofcom's numbers for drama (2024 list) and the US fictional 555-0100..0199 block.
OFCOM = [
    ("07700900", 3), ("02079460", 3), ("01134960", 3), ("01144960", 3), ("01154960", 3), ("01164960", 3),
    ("01174960", 3), ("01184960", 3), ("01214960", 3), ("01314960", 3), ("01414960", 3), ("01514960", 3),
    ("01614960", 3), ("01914980", 3), ("02896496", 3), ("02920180", 3), ("01632960", 3), ("08081570", 3),
    ("09098790", 3), ("03069990", 3),
]  # fmt: skip
# Digit runs inside an id ("07440c6599...") are not phone or card numbers: every pattern stops at a word character.
UK_PHONE = re.compile(r"(?<![\w+])(?:\+44\s?\(?0?\)?\s?|0)(?:\d[\s-]?){9,10}(?![\w])")
US_PHONE = re.compile(r"(?<![\w])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?![\w])")
US_FICTIONAL = re.compile(r"555[\s.-]?01\d\d$")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b")
SORT_CODE = re.compile(r"sort code[:\s]{0,4}(\d{2}-\d{2}-\d{2})", re.I)
DIGITS = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")


def lists() -> dict[str, Any]:
    return _lists(config()["PII"]["lists"], config()["PII"]["dictionary"])


@cache
def _lists(folder: str, dictionary: str) -> dict[str, Any]:
    root = Path(folder)
    names = json.loads((root / "names.json").read_text()) if (root / "names.json").exists() else {}
    famous = (
        json.loads((root / "famous-people.json").read_text())["names"] if (root / "famous-people.json").exists() else []
    )
    brands = (
        json.loads((root / "brands.json").read_text())
        if (root / "brands.json").exists()
        else {"names": [], "common_word": []}
    )
    words = (
        {w.strip().lower() for w in Path(dictionary).read_text(errors="ignore").splitlines()}
        if Path(dictionary).exists()
        else set()
    )
    first, last = set(names.get("first") or []), set(names.get("last") or [])
    common = set(brands.get("common_word") or [])
    # A one-word brand that is also a pool name ("Tate", "Lloyd") names a person far more often than the brand.
    brand_names = [n for n in brands["names"] if " " in n or (n not in first and n not in last)]
    for name in brand_names:
        if " " not in name and name.lower() in words:
            common.add(name)
    return {
        "first": first,
        "last": last,
        # "Benedict I" and "John I" are regnal names, but in speech "<Name> I" is a first name and the pronoun.
        "famous": _index([n for n in famous if not n.endswith(" I")]),
        "brands": _index(brand_names),
        "common": common,
        "words": words,
        "sizes": {"first": len(first), "last": len(last), "famous": len(famous), "brands": len(brands["names"])},
    }


def _index(names: list[str]) -> dict[str, list[tuple[str, ...]]]:
    out: dict[str, list[tuple[str, ...]]] = {}
    for name in names:
        tokens = tuple(TOKEN.findall(name))
        if tokens:
            out.setdefault(tokens[0], []).append(tokens)
    return out


def find(text: str, index: dict[str, list[tuple[str, ...]]], common: set[str] | None = None) -> list[str]:
    """Names of the list in the text, matched token by token and case-sensitively. A name that is also an ordinary
    word ("Next", "Boots") counts only away from the start of a sentence."""
    matches = list(TOKEN.finditer(text))
    tokens = [m.group(0) for m in matches]
    found = []
    for i, token in enumerate(tokens):
        for candidate in index.get(token, []):
            if tuple(tokens[i : i + len(candidate)]) != candidate:
                continue
            # Amendment 2026-12-04 (G8): a name does not run across punctuation or a line break ("John,\n\nKerry").
            gaps = [text[matches[j].end() : matches[j + 1].start()] for j in range(i, i + len(candidate) - 1)]
            if any(not SPACE_ONLY.fullmatch(gap) for gap in gaps):
                continue
            name = " ".join(candidate)
            if common and name in common:
                before = text[: matches[i].start()].rstrip()
                if not before or before[-1] in ".!?:\n\"'(-*#>|":
                    continue
            found.append(name)
    return found


def record_text(record: dict[str, Any]) -> str:
    meta = record.get("metadata") or {}
    return "\n".join(
        [
            str(record.get("text") or ""),
            str(record.get("author") or ""),
            str(record.get("source") or ""),
            json.dumps(meta, ensure_ascii=False),
        ]
    )


def _texts(data: Round) -> list[tuple[str, str]]:
    out = [(r["id"], record_text(r)) for r in data.corpus]
    for path in sorted((data.root / "world").glob("*.json")) if (data.root / "world").exists() else []:
        out.append((f"world:{path.name}", path.read_text()))
    return out


def _values(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _values(v)]
    if isinstance(value, list):
        return [s for v in value for s in _values(v)]
    return [str(value)] if value is not None else []


def _string_values(data: Round) -> list[tuple[str, str]]:
    """Each string value on its own, so a name never spans two list items (aliases "Mitch", "Mitchell")."""
    out = []
    for r in data.corpus:
        out += [(r["id"], s) for s in [r.get("text"), r.get("author"), r.get("source")] if s]
        out += [(r["id"], s) for s in _values(r.get("metadata") or {})]
    for path in sorted((data.root / "world").glob("*.json")) if (data.root / "world").exists() else []:
        out += [(f"world:{path.name}", s) for s in _values(json.loads(path.read_text()))]
    return out


def thing_words(data: Round) -> set[str]:
    """Capitalised words of the world's non-person names (places, organisations, matters): "August Sunnyside" and
    "Hope Sunnyside is fine" put a month or a verb before a place, not a first name before a surname."""
    words = {w for e in data.entities.values() if e.get("group") != "people" for w in str(e.get("name") or "").split()}
    return {w for w in words if w[:1].isupper()}


def pii1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    pool = lists()
    things = thing_words(data)
    problems, outside = [], 0
    for rid, body in _string_values(data):
        problems += [f"{rid}: a famous person's full name" for _ in find(body, pool["famous"])]
        if not pool["first"]:
            continue
        for match in FULL_NAME.finditer(body):
            first, last = match.groups()
            if last in things:
                continue
            if first in pool["first"] and last not in pool["last"] and last.lower() not in pool["words"]:
                outside += 1
                if outside <= 50:
                    problems.append(f"{rid}: full name with a surname outside the pool")
    for person in data.world.get("people", []) or []:
        parts = str(person.get("name") or "").split()
        if pool["first"] and len(parts) >= 2 and (parts[0] not in pool["first"] or parts[-1] not in pool["last"]):
            problems.append(f"world person {person.get('id')}: name not from the pool")
    skipped = None if pool["first"] else "names.json missing: pool test not run"
    value = {"lists": pool["sizes"], "surnames_outside_pool": outside}
    return write(
        data,
        result(
            "PII-1",
            not problems,
            {"famous": 0, "outside_pool": 0},
            value,
            len(data.corpus),
            problems,
            report_only=skipped,
        ),
    )


def phone_allowed(digits: str) -> bool:
    national = "0" + digits[2:] if digits.startswith("44") else digits
    return any(national.startswith(prefix) and len(national) == len(prefix) + width for prefix, width in OFCOM)


def iban_valid(raw: str) -> bool:
    code = raw.replace(" ", "")
    moved = code[4:] + code[:4]
    number = "".join(str(int(c, 36)) for c in moved)
    return int(number) % 97 == 1


def scan_ids(text: str, ids: dict[str, list[str]], sort_ok: re.Pattern[str]) -> list[str]:
    hits = []
    low = text.lower()
    for match in EMAIL.finditer(text):
        if not RESERVED.search(match.group(0).split("@")[1].lower()):
            hits.append("email on a real domain")
    for match in URL.finditer(text):
        host = (match.group(1) or match.group(2) or "").lower().rstrip(".,)")
        if not RESERVED.search(host):
            hits.append("url on a real domain")
    phones = set()
    for match in UK_PHONE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        phones.add(match.span())
        if not phone_allowed(digits):
            hits.append("UK phone outside Ofcom's drama ranges")
    for match in US_PHONE.finditer(text):
        if not any(s <= match.start() < e for s, e in phones) and not US_FICTIONAL.search(
            re.sub(r"[()]", "", match.group(0))
        ):
            hits.append("US phone outside 555-0100..0199")
    for match in DIGITS.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits):
            hits.append("card number passing Luhn")
    for match in IBAN.finditer(text):
        if iban_valid(match.group(0)):
            hits.append("IBAN passing its checksum")
    for match in SORT_CODE.finditer(text):
        if not sort_ok.search(match.group(1)):
            hits.append("sort code outside the fake range")
    if any(e and e in low for e in ids["email"]):
        hits.append("the owner's email or its local part")
    for name in ids["name"]:
        if re.search(rf"(?<![\w]){re.escape(name)}", low):
            hits.append("the owner's name")
    return hits


def pii2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    ids = owner_identifiers(REPO)
    sort_ok = re.compile(config()["PII"]["sort_code_allowed"])
    problems: list[str] = []
    counts: dict[str, int] = {}
    for rid, body in _texts(data):
        for hit in scan_ids(body, ids, sort_ok):
            counts[hit] = counts.get(hit, 0) + 1
            problems.append(f"{rid}: {hit}")
    gitleaks = "not installed"
    corpus = data.root / "corpus" / data.size / "corpus.jsonl"
    if shutil.which("gitleaks") and corpus.exists():
        done = subprocess.run(  # noqa: S603  # nosec B603
            ["gitleaks", "dir", str(corpus), "--no-banner", "--redact"],  # noqa: S607
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        gitleaks = "clean" if done.returncode == 0 else "findings (values redacted)"
        if done.returncode != 0:
            problems.append("gitleaks reported findings")
    value = {"hits": counts, "gitleaks": gitleaks, "owner identifiers checked": {k: len(v) for k, v in ids.items()}}
    return write(data, result("PII-2", not problems, 0, value, len(data.corpus), problems))


def pii3(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    pool = lists()
    problems = []
    hits: dict[str, int] = {}
    common: dict[str, int] = {}
    for rid, body in _string_values(data):
        for name in find(body, pool["brands"]):
            # Lead ruling 2026-12-04: a brand that is also an ordinary English word ("Next", "Three", "Orange") is
            # reported, never failed: in this corpus it is the word far more often than the shop.
            if name in pool["common"]:
                common[name] = common.get(name, 0) + 1
                continue
            hits[name] = hits.get(name, 0) + 1
            problems.append(f"{rid}: brand or public body {name!r}")
    value = {"lists": pool["sizes"], "names_hit": hits, "common_word_brands (reported only)": common}
    return write(data, result("PII-3", not problems, 0, value, len(data.corpus), problems))

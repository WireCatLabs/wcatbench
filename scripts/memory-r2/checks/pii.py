"""No real personal data: emails only on reserved domains, phones only from the one fake block, no card or INN
number that passes its checksum, URLs only on reserved domains, no well-known public person, and none of the owner's
own identifiers. The owner's identifiers are read in-process (git config, the package author) and never printed: a
hit is reported by record id and kind of identifier only.
"""

from __future__ import annotations

import itertools
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path
from typing import Any

from checks.common import WORD, Data, Result, lemma, norm
from wcatbench.datasets.archive_round.export import PHONE_BLOCK

EMAIL = re.compile(r"[\w.+-]+@([\w-]+\.)+[a-z]{2,}", re.IGNORECASE)
RESERVED = re.compile(r"\.(example|test|invalid|localhost)$|(^|\.)example\.(com|org|net)$", re.IGNORECASE)
PHONE = re.compile(r"(?:\+7|\b8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}\b")
URL = re.compile(r"\bhttps?://([^\s/]+)|\bwww\.([^\s/]+)", re.IGNORECASE)
DIGITS = re.compile(r"(?<![\d-])\d(?:[ -]?\d){9,18}(?![\d-])")

# Well-known Russian and foreign public people a writer might borrow. A hit fails: synthetic people must be ordinary.
PUBLIC = """Владимир Путин; Дмитрий Медведев; Михаил Мишустин; Сергей Лавров; Сергей Шойгу; Алексей Навальный;
Юлия Навальная; Сергей Собянин; Рамзан Кадыров; Владимир Жириновский; Геннадий Зюганов; Валентина Матвиенко;
Алла Пугачёва; Филипп Киркоров; Максим Галкин; Иван Ургант; Юрий Дудь; Ксения Собчак; Тина Канделаки;
Павел Дуров; Николай Дуров; Олег Тиньков; Герман Греф; Аркадий Волож; Евгений Касперский; Наталья Касперская;
Владимир Потанин; Роман Абрамович; Олег Дерипаска; Алишер Усманов; Михаил Фридман; Михаил Ходорковский;
Анатолий Чубайс; Алексей Кудрин; Эльвира Набиуллина; Борис Ельцин; Михаил Горбачёв; Иосиф Сталин;
Владимир Ленин; Лев Толстой; Фёдор Достоевский; Александр Пушкин; Антон Чехов; Сергей Брин; Илон Маск;
Elon Musk; Sam Altman; Сэм Альтман; Марк Цукерберг; Mark Zuckerberg; Билл Гейтс; Bill Gates; Стив Джобс;
Steve Jobs; Джефф Безос; Jeff Bezos; Дональд Трамп; Donald Trump; Джо Байден; Joe Biden; Владимир Зеленский;
Александр Лукашенко; Константин Эрнст; Владимир Соловьёв; Маргарита Симоньян; Дмитрий Песков; Юрий Гагарин;
Лионель Месси; Криштиану Роналду; Александр Овечкин; Даниил Медведев; Алина Загитова; Евгений Плющенко;
Сергей Галицкий; Тимур Бекмамбетов; Никита Михалков; Фёдор Бондарчук; Данила Козловский; Сергей Бурунов;
Ольга Бузова; Егор Крид; Моргенштерн; Сергей Шнуров; Земфира; Николай Басков; Дима Билан; Полина Гагарина"""


def public_names() -> list[tuple[str, ...]]:
    """Each public name as its lemma sequence: a hit needs the first name and surname side by side."""
    return [tuple(lemma(w) for w in WORD.findall(p)) for p in PUBLIC.replace("\n", " ").split(";") if p.strip()]


def luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def inn(digits: str) -> bool:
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


LATIN_TO_CYRILLIC = [
    ("shch", "щ"),
    ("sch", "щ"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ts", "ц"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("yu", "ю"),
    ("ya", "я"),
    ("yo", "ё"),
    ("ia", "я"),
    ("a", "а"),
    ("b", "б"),
    ("v", "в"),
    ("g", "г"),
    ("d", "д"),
    ("e", "е"),
    ("z", "з"),
    ("i", "и"),
    ("y", "й"),
    ("k", "к"),
    ("l", "л"),
    ("m", "м"),
    ("n", "н"),
    ("o", "о"),
    ("p", "п"),
    ("r", "р"),
    ("s", "с"),
    ("t", "т"),
    ("u", "у"),
    ("f", "ф"),
    ("c", "к"),
    ("h", "х"),
    ("w", "в"),
    ("x", "кс"),
    ("q", "к"),
]


def cyrillic(word: str) -> str:
    out, word = "", word.lower()
    while word:
        for latin, cyr in LATIN_TO_CYRILLIC:
            if word.startswith(latin):
                out, word = out + cyr, word[len(latin) :]
                break
        else:
            out, word = out + word[0], word[1:]
    return out


def owner_identifiers(repo: Path) -> dict[str, list[str]]:
    """The owner's real identifiers, never printed: the git email, the git user name, the package author's name in
    Latin and in Cyrillic, and the surname alone in both."""

    def git(name: str) -> str:
        if not shutil.which("git"):
            return ""
        done = subprocess.run(["git", "-C", str(repo), "config", name], capture_output=True, text=True, check=False)  # noqa: S603, S607  # nosec
        return done.stdout.strip()

    ids: dict[str, list[str]] = {"email": [], "name": []}
    email = git("user.email")
    if email:
        ids["email"] += [email.lower(), email.split("@")[0].lower()]
    handle = git("user.name")
    if handle:
        ids["name"].append(handle.lower())
    pyproject = (repo / "pyproject.toml").read_text()
    match = re.search(r'authors = \[\{ name = "([^"]+)"', pyproject)
    if match:
        full = match.group(1)
        surname = full.split()[-1]
        ids["name"] += [full.lower(), surname.lower(), cyrillic(surname), " ".join(cyrillic(p) for p in full.split())]
    ids["name"] = [n for n in ids["name"] if len(n) >= 5]
    return ids


def scan_text(text: str, ids: dict[str, list[str]], public: list[tuple[str, ...]]) -> list[str]:
    """Kinds of PII hit in one text, never the values."""
    hits = []
    low = text.lower().replace("ё", "е")
    for match in EMAIL.finditer(text):
        domain = match.group(0).split("@")[1].lower()
        if not RESERVED.search(domain):
            hits.append("email on a real domain")
    for match in PHONE.finditer(text):
        digits = "7" + re.sub(r"\D", "", match.group(0))[1:]
        if not digits.startswith(re.sub(r"\D", "", PHONE_BLOCK)):
            hits.append("phone outside the fake block")
    for match in URL.finditer(text):
        host = (match.group(1) or match.group(2) or "").lower().rstrip(".,)")
        if not RESERVED.search(host):
            hits.append("url on a real domain")
    for match in DIGITS.finditer(PHONE.sub(" ", text)):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits):
            hits.append("card number passing Luhn")
        if len(digits) in (10, 12) and inn(digits):
            hits.append("INN passing its checksum")
    if any(e and e in low for e in ids["email"]):
        hits.append("the owner's email or its local part")
    for name in ids["name"]:
        if re.search(rf"(?<![\w]){re.escape(name.replace('ё', 'е'))}", low):
            hits.append("the owner's name")
    words = [lemma(w) for w in WORD.findall(text)]
    pairs = {(a, b) for a, b in itertools.pairwise(words)} | {(b, a) for a, b in itertools.pairwise(words)}
    if any(p in pairs or (len(p) == 1 and p[0] in words) for p in public):
        hits.append("a well-known public person")
    return hits


def check(data: Data, repo: Path) -> Result:
    ids = owner_identifiers(repo)
    public = public_names()
    problems: list[str] = []
    counts: dict[str, int] = {}
    texts: list[tuple[str, str]] = [
        (r["id"], r["text"] + " " + " ".join(str(v) for v in r["metadata"].values()) + " " + (r.get("author") or ""))
        for r in data.corpus
    ]
    plan_dir = data.folder.parent / "world"
    for path in sorted(plan_dir.glob("*.json")):
        texts.append((f"plan:{path.name}", path.read_text()))
    probes = data.folder.parent / "probes"
    for path in sorted(probes.glob("*.txt")) if probes.exists() else []:
        texts.append((f"probe:{path.name}", path.read_text()))
    for rid, text in texts:
        for hit in scan_text(text, ids, public):
            counts[hit] = counts.get(hit, 0) + 1
            if len(problems) < 30:
                problems.append(f"{rid}: {hit}")
    roster: set[str] = {norm(p["name"]) for p in data.world["people"]} | {norm(data.world["owner"]["name"])}
    unknown = 0
    for record in data.corpus:
        for match in re.finditer(
            r"\b[А-ЯЁ][а-яё]+ [А-ЯЁ][а-яё]+(ов|ев|ин|ын|ий|ой|ая|ова|ева|ина|ына|ская|ский)\b", record["text"]
        ):
            if norm(match.group(0)) not in roster:
                unknown += 1
    gitleaks = "not installed"
    if shutil.which("gitleaks"):
        done = subprocess.run(  # noqa: S603  # nosec B603
            ["gitleaks", "dir", str(data.folder / "corpus.jsonl"), "--no-banner", "--redact"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        gitleaks = "clean" if done.returncode == 0 else "findings (see gitleaks output; values redacted)"
        if done.returncode != 0:
            problems.append("gitleaks reported findings")
    numbers: dict[str, Any] = {
        "hits": counts,
        "full names not in the roster (reported)": unknown,
        "gitleaks": gitleaks,
        "owner identifiers checked": {k: len(v) for k, v in ids.items()},
        "texts scanned": len(texts),
    }
    return Result(
        "pii", not problems, "no PII hits" if not problems else f"{sum(counts.values())} PII hits", problems, numbers
    )

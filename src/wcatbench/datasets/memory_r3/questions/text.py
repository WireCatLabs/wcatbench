"""English text tools shared by the memory-r3 checks and question pipeline: stems (Snowball English), value forms
of a ledger value, and BM25 (DESIGN §6.4: k1 1.2, b 0.75, stop words removed)."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date
from functools import cache
from typing import Any

import Stemmer  # type: ignore[import-not-found]  # PyStemmer ships no type stubs

K1 = 1.2
B = 0.75
WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")

STOP = frozenset(
    WORD.findall(
        "a about above after again against all also am an and any are aren't as at be because been before "
        "being below between both but by can can't could couldn't did didn't do does doesn't doing don't down "
        "during each few for from further get got had has have having he her here hers herself him himself "
        "his how i i'd i'll i'm i've if in into is isn't it it's its itself just let's me more most my myself "
        "no nor not now of off oh ok okay on once only or other our ours ourselves out over own same she "
        "should shouldn't so some such than that that's the their theirs them themselves then there there's "
        "these they this those through to too under until up very was wasn't we were weren't what what's when "
        "where which while who whom why will with won't would wouldn't yeah yes you you're you've your yours "
        "yourself yourselves"
    )
)

MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
NUMBER_WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
]


@cache
def stemmer() -> Stemmer.Stemmer:
    return Stemmer.Stemmer("english")


def norm(text: str) -> str:
    """Lowercase, curly quotes straight, and digit-group commas removed, so "£4,200" and "4200" compare equal."""
    text = text.lower().replace("’", "'").replace(" ", " ")  # noqa: RUF001  # a curly quote and a no-break space, on purpose
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)


def words(text: str) -> list[str]:
    return WORD.findall(norm(text))


def stems(text: str) -> list[str]:
    """Content stems in order: stop words dropped, numbers kept."""
    kept = [w for w in words(text) if w not in STOP]
    return [str(s) for s in stemmer().stemWords(kept)]


def has_form(text_norm: str, form: str) -> bool:
    """A form as a whole token run in normalised text: "42" does not match inside "1420" or "4.2"."""
    wanted = norm(form).strip()
    if not wanted:
        return False
    return re.search(rf"(?<![\w.,]){re.escape(wanted)}(?![\w]|[.,]\d)", text_norm) is not None


def _ordinal(day: int) -> str:
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def money_forms(amount: float) -> list[str]:
    whole = int(amount)
    forms = []
    if amount != whole:
        forms += [f"{amount:.2f}", f"{amount:,.2f}"]
    else:
        forms += [str(whole), f"{whole}.00"]
        if whole >= 1000 and whole % 100 == 0:
            thousands = whole / 1000
            short = f"{thousands:g}"
            forms += [f"{short}k", f"{short} k", f"{short} grand"]
    return forms


def date_forms(value: str) -> list[str]:
    day = date.fromisoformat(value[:10])
    month = MONTHS[day.month - 1]
    short = month[:3]
    d, o = str(day.day), _ordinal(day.day)
    return [
        value[:10],
        f"{d} {month}",
        f"{o} {month}",
        f"{o} of {month}",
        f"{month} {d}",
        f"{month} {o}",
        f"{d} {short}",
        f"{short} {d}",
        f"{day.day:02d}/{day.month:02d}/{day.year}",
        f"{d}/{day.month}/{day.year}",
        f"{day.day:02d}/{day.month:02d}",
        f"{d}/{day.month}",
        f"{day.day:02d}.{day.month:02d}.{day.year}",
    ]


def time_forms(value: str) -> list[str]:
    hour, minute = (int(p) for p in value[:5].split(":"))
    twelve = hour % 12 or 12
    half = "am" if hour < 12 else "pm"
    forms = [f"{hour:02d}:{minute:02d}", f"{hour}:{minute:02d}", f"{twelve}:{minute:02d}", f"{twelve}.{minute:02d}"]
    forms += [f"{twelve}:{minute:02d}{half}", f"{twelve}:{minute:02d} {half}", f"{twelve}.{minute:02d}{half}"]
    if minute == 0:
        forms += [f"{twelve}{half}", f"{twelve} {half}", f"{twelve} o'clock"]
    # The writer states key times the way people do from round 10: "half 7", "quarter to 8".
    after = (hour + 1) % 12 or 12
    forms += {
        30: [f"half {twelve}", f"half past {twelve}"],
        15: [f"quarter past {twelve}"],
        45: [f"quarter to {after}"],
    }.get(minute, [])
    return list(dict.fromkeys(forms))


def count_forms(value: int) -> list[str]:
    forms = [str(value)]
    if 0 <= value < len(NUMBER_WORDS):
        forms.append(NUMBER_WORDS[value])
    return forms


def forms_of(value: dict[str, Any], names: dict[str, list[str]] | None = None) -> list[list[str]]:
    """Every way a ledger value may be written, one list per element (a list fact has several elements; an answer
    needs all of them). Person values are ids, written as their name or an alias."""
    kind = str(value.get("type", "text"))
    raw = value.get("v")
    items = raw if isinstance(raw, list) else [raw]
    out = []
    for item in items:
        out.append(_forms_one(kind, item, names or {}))
    return [f for f in out if f]


def _forms_one(kind: str, item: Any, names: dict[str, list[str]]) -> list[str]:
    if item is None or item == "":
        return []
    if kind == "money":
        amount: Any = item.get("amount") if isinstance(item, dict) else item
        try:
            return money_forms(float(amount))
        except (TypeError, ValueError):
            return [str(amount)]
    if kind == "date":
        try:
            return date_forms(str(item))
        except ValueError:
            return [str(item)]
    if kind == "time":
        try:
            return time_forms(str(item))
        except ValueError:
            return [str(item)]
    if kind == "count":
        try:
            return count_forms(int(item))
        except (TypeError, ValueError):
            return [str(item)]
    if kind == "person":
        return names.get(str(item)) or [str(item)]
    return [str(item)]


def weak(form: str) -> bool:
    """A bare small number or a bare day: it recurs in any real archive, so a hit is reported, not failed."""
    text = norm(form).strip()
    return (text.isdigit() and len(text) < 4) or text in NUMBER_WORDS


def holds(text: str, forms: list[str], record_stems: set[str] | None = None) -> bool:
    """A value form in the text: digits and dates as normalised text, word values by all their content stems."""
    text_norm = norm(text)
    if any(has_form(text_norm, f) for f in forms):
        return True
    have = record_stems if record_stems is not None else set(stems(text))
    for form in forms:
        if re.search(r"\d", form):
            continue
        want = set(stems(form))
        if want and want <= have:
            return True
    return False


class Bm25:
    """BM25 over content stems with postings, so a 10x corpus (≈ 28k records) answers a query in milliseconds."""

    def __init__(self, docs: dict[str, list[str]]) -> None:
        self.ids = list(docs)
        self.length = {rid: len(toks) for rid, toks in docs.items()}
        self.avg = sum(self.length.values()) / max(1, len(docs))
        self.postings: dict[str, dict[str, int]] = {}
        for rid, toks in docs.items():
            for term, count in Counter(toks).items():
                self.postings.setdefault(term, {})[rid] = count
        n = len(docs)
        self.df = {t: len(p) for t, p in self.postings.items()}
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in self.df.items()}

    def scores(self, query: list[str]) -> dict[str, float]:
        out: dict[str, float] = dict.fromkeys(self.ids, 0.0)
        for term in query:
            for rid, count in self.postings.get(term, {}).items():
                norm_len = K1 * (1 - B + B * self.length[rid] / self.avg)
                out[rid] += self.idf[term] * count * (K1 + 1) / (count + norm_len)
        return out

    def ranked(self, query: list[str], top: int) -> list[tuple[str, float]]:
        scores = self.scores(query)
        return sorted(((r, s) for r, s in scores.items() if s > 0), key=lambda x: -x[1])[:top]

    def rank(self, query: list[str], targets: list[str]) -> int | None:
        """Best rank of any target; a tie with a higher-placed record counts in the target's favour (rank = 1 +
        records scoring strictly higher), as v2's keyword gate did. None when no target scores at all."""
        scores = self.scores(query)
        best = None
        values = sorted(scores.values(), reverse=True)
        for rid in targets:
            score = scores.get(rid, 0.0)
            if score <= 0:
                continue
            higher = _count_above(values, score)
            best = higher + 1 if best is None else min(best, higher + 1)
        return best

    def share(self, term: str) -> float:
        return self.df.get(term, 0) / max(1, len(self.ids))


def _count_above(values_desc: list[float], score: float) -> int:
    lo, hi = 0, len(values_desc)
    while lo < hi:
        mid = (lo + hi) // 2
        if values_desc[mid] > score:
            lo = mid + 1
        else:
            hi = mid
    return lo

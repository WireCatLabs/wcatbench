"""UK rhythm (design §2.1): bank holidays in England, school terms, two family holidays a year, work and private hours,
and local times in Europe/London (DST included). Nothing is dated after the as-of moment."""

from __future__ import annotations

import functools
import itertools
import math
import random
from datetime import date, datetime, timedelta

from wcatbench.datasets.memory_r3 import AS_OF, LONDON, SPAN_END, SPAN_START

BANK_HOLIDAYS = {
    date(2024, 12, 25),
    date(2024, 12, 26),
    date(2025, 1, 1),
    date(2025, 4, 18),
    date(2025, 4, 21),
    date(2025, 5, 5),
    date(2025, 5, 26),
    date(2025, 8, 25),
    date(2025, 12, 25),
    date(2025, 12, 26),
    date(2026, 1, 1),
    date(2026, 4, 3),
    date(2026, 4, 6),
    date(2026, 5, 4),
    date(2026, 5, 25),
    date(2026, 8, 31),
}
SCHOOL_HOLIDAYS = [
    (date(2024, 12, 20), date(2025, 1, 5)),
    (date(2025, 2, 17), date(2025, 2, 21)),
    (date(2025, 4, 7), date(2025, 4, 21)),
    (date(2025, 5, 26), date(2025, 5, 30)),
    (date(2025, 7, 23), date(2025, 9, 2)),
    (date(2025, 10, 27), date(2025, 10, 31)),
    (date(2025, 12, 20), date(2026, 1, 4)),
    (date(2026, 2, 16), date(2026, 2, 20)),
    (date(2026, 3, 30), date(2026, 4, 10)),
    (date(2026, 5, 25), date(2026, 5, 29)),
    (date(2026, 7, 22), date(2026, 9, 2)),
    (date(2026, 10, 26), date(2026, 10, 30)),
]
VACATIONS = [
    (date(2025, 4, 12), date(2025, 4, 19)),
    (date(2025, 8, 2), date(2025, 8, 16)),
    (date(2026, 4, 4), date(2026, 4, 11)),
    (date(2026, 8, 8), date(2026, 8, 22)),
]

WORK_HOURS = [0, 0, 0, 0, 0, 0, 0.2, 1.2, 4, 7, 8, 7.5, 5, 6.5, 7.5, 7, 6, 3.5, 1.2, 0.6, 0.5, 0.4, 0.2, 0]
PRIVATE_HOURS = [0.1, 0, 0, 0, 0, 0, 0.4, 2.5, 3, 2, 2, 2.5, 3.5, 2.5, 2, 2.5, 3, 4, 5, 6, 6.5, 5.5, 3.5, 1]


def days() -> list[date]:
    return [SPAN_START + timedelta(days=i) for i in range((SPAN_END - SPAN_START).days + 1)]


def in_ranges(day: date, ranges: list[tuple[date, date]]) -> bool:
    return any(a <= day <= b for a, b in ranges)


def school_day(day: date) -> bool:
    return day.weekday() < 5 and day not in BANK_HOLIDAYS and not in_ranges(day, SCHOOL_HOLIDAYS)


def day_weight(day: date, domain: str) -> float:
    """Relative activity on a day. Work stops on weekends, bank holidays and the family's holidays."""
    off = day in BANK_HOLIDAYS or in_ranges(day, VACATIONS)
    if domain == "work":
        if day.weekday() >= 5 or off:
            return 0.04
        return 0.8 if in_ranges(day, SCHOOL_HOLIDAYS) else 1.0
    if domain == "school":
        return 1.0 if school_day(day) else 0.1
    return 1.3 if day.weekday() >= 5 or off else 1.0


@functools.cache
def _span(domain: str, start: date, end: date) -> tuple[list[date], list[float]]:
    span = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    weights = list(itertools.accumulate(day_weight(d, domain) for d in span))
    return span, weights


def pick_day(draw: random.Random, domain: str, start: date = SPAN_START, end: date = SPAN_END) -> date:
    span, cum = _span(domain, start, end)
    return draw.choices(span, cum_weights=cum)[0]


def local(day: date, minutes: int) -> datetime:
    """A wall-clock time on `day` in London. Minutes past midnight; times in the spring-forward gap move one hour on."""
    naive = datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
    aware = naive.replace(tzinfo=LONDON)
    back = aware.astimezone(LONDON)
    if back.replace(tzinfo=None) != naive:
        aware = (naive + timedelta(hours=1)).replace(tzinfo=LONDON)
    return aware


def start_minute(draw: random.Random, domain: str, quarter: bool = False) -> int:
    hours = WORK_HOURS if domain == "work" else PRIVATE_HOURS
    hour = draw.choices(range(24), weights=hours)[0]
    if quarter:
        return hour * 60 + draw.choice((0, 0, 15, 30, 30, 45))
    return hour * 60 + draw.randint(0, 59)


def clamp(moment: datetime) -> datetime:
    return min(moment, AS_OF)


def iso(moment: datetime) -> str:
    return moment.astimezone(LONDON).isoformat(timespec="seconds")


def lognormal_len(draw: random.Random, median: float, p75: float, low: int = 2, high: int = 1500) -> int:
    sigma = math.log(p75 / median) / 0.6745
    return max(low, min(high, int(draw.lognormvariate(math.log(median), sigma))))

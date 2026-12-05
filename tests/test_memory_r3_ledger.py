from __future__ import annotations

import random
from datetime import date

import pytest

from wcatbench.datasets.memory_r3.ledger import bank_holiday_date, round_count, round_money


@pytest.mark.parametrize(
    ("near", "words", "want"),
    [
        (date(2025, 5, 10), "may bank holiday monday cover shift", date(2025, 5, 5)),
        (date(2026, 5, 10), "the friday before the bank holiday", date(2026, 5, 1)),
        (date(2025, 5, 22), "the tuesday after the may bank holiday", date(2025, 5, 27)),
        (date(2025, 4, 16), "the bank holiday", date(2025, 4, 21)),
        (date(2026, 12, 20), "boxing day bank holiday", date(2026, 12, 28)),
        (date(2025, 4, 15), "easter monday bank holiday cover", date(2025, 4, 21)),
        (date(2025, 4, 25), "good friday bank holiday", date(2025, 4, 18)),
        (date(2025, 4, 10), "the thursday before the easter monday bank holiday", date(2025, 4, 17)),
        (date(2025, 8, 20), "saturday of the bank holiday weekend", date(2025, 8, 23)),
    ],
)
def test_bank_holidays_are_real_days(near: date, words: str, want: date) -> None:
    assert bank_holiday_date(near, words) == want


def test_values_are_rounded_the_way_people_say_them() -> None:
    assert round_money(452.63, 100, 900, False, "fee for writing it up") == 455
    assert round_money(25.43, 5, 60, False, "school trip add-on") == 25.5
    assert round_money(25.43, 5, 60, False, "receipt for the shop") == 25.43
    draw = random.Random(1)  # noqa: S311  # nosec B311  # test data
    assert round_count(303, 100, 2000, "word cap for the guide", draw) == 300
    assert round_count(1031, 100, 2000, "word limit", draw) == 1000
    assert round_count(7, 1, 12, "people", draw) == 7

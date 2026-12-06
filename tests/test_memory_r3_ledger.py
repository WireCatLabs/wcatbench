from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from wcatbench.datasets.memory_r3 import AS_OF
from wcatbench.datasets.memory_r3.ledger import (
    UK_BANK_HOLIDAYS,
    Ledger,
    background_shape,
    bank_holiday_date,
    by_bank,
    expand_rrule,
    implied_gaps,
    key_shape_rates,
    qa_abouts,
    qa_core,
    round_count,
    round_money,
    series_title,
    shared_lists,
)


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


GOV_UK = Path("/home/leemour/.cache/wcat-bench2/data/v3-lists/raw/uk-bank-holidays/bank-holidays-2026-12-04.json")


@pytest.mark.skipif(not GOV_UK.exists(), reason="gov.uk bank-holidays.json fetched 2026-12-04 is not on this machine")
def test_bank_holiday_table_matches_gov_uk() -> None:
    events = json.loads(GOV_UK.read_text())["england-and-wales"]["events"]
    official = {date.fromisoformat(e["date"]) for e in events if "2024-01-01" <= e["date"] <= "2027-01-01"}
    assert set(UK_BANK_HOLIDAYS) == official


def test_values_are_rounded_the_way_people_say_them() -> None:
    assert round_money(452.63, 100, 900, False, "fee for writing it up") == 455
    assert round_money(25.43, 5, 60, False, "school trip add-on") == 25
    assert round_money(25.43, 5, 60, False, "receipt for the shop") == 25.43
    assert round_money(452.63, 100, 900, False, "fee", mix=0.1) == 452.63
    assert round_money(452.63, 100, 900, False, "fee", mix=0.4) == 453
    draw = random.Random(1)  # noqa: S311  # nosec B311  # test data
    assert round_count(303, 100, 2000, "word cap for the guide", draw) == 300
    assert round_count(1031, 100, 2000, "word limit", draw) == 1000
    assert round_count(7, 1, 12, "people", draw) == 7


def stub_ledger(people: list[dict[str, Any]]) -> Ledger:
    led = Ledger.__new__(Ledger)
    led.draw = random.Random(3)  # noqa: S311  # nosec B311  # test data
    led.units = [{"unit": "u-calendar-7", "kind": "calendar"}]
    led.by_bucket = defaultdict(list)
    led.people = {p["id"]: p for p in people}
    return led


def test_a_routine_gets_its_own_series_on_its_weekday_and_time() -> None:
    led = stub_ledger([{"id": "p1", "relation": "colleague"}])
    about = "Time of the weekly Tuesday evening physio session, moved once"
    fact = {"value": {"type": "time", "v": "19:15", "weekday": "Tuesday"}, "about": about}
    arc = {"id": "a1", "domain": "work", "people": ["p1"], "title": "Physio"}
    found = led.own_series({"plan": "a1-p1", "about": about}, {"fact": fact}, arc, date(2026, 3, 5))
    assert found is not None
    unit, slot = found
    assert unit["unit"] == "u-calendar-8"
    assert unit["title"] == "Physio session"
    assert unit["own_plan"] == "a1-p1"
    assert "BYDAY=TU" in unit["rrule"]
    start = datetime.fromisoformat(slot["time"])
    assert (start.weekday(), start.strftime("%H:%M")) == (1, "19:15")
    assert slot["attendees"] == ["p1"]
    assert expand_rrule(unit["rrule"], start, AS_OF)[0] == start
    assert led.by_bucket["calendar"] == [unit]


@pytest.mark.parametrize(
    ("about", "want"),
    [
        ("Weekly Wednesday evening pre-race committee call, moved once", "Pre-race committee call"),
        ("A Monday-morning review of pilot progress; moved once.", "Review of pilot progress"),
        ("Start time of Heather's Sunday trail group run, every Sunday", "Heather's trail group run"),
        ("Monday to Thursday shift start time, moved once", "Shift"),
    ],
)
def test_series_titles_name_the_routine(about: str, want: str) -> None:
    assert series_title(about) == want


def test_qa_about_names_the_people_who_really_ask_and_answer() -> None:
    assert qa_core("Total articles in the audit; Jackie asks, Sarah answers", "x") == "Total articles in the audit"
    assert qa_core("Jackie asks which charity gets the donation and gets the answer.", "x") == (
        "Which charity gets the donation"
    )
    assert qa_core("Amount of service credit Brindle asks for", "x") == "Amount of service credit Brindle asks for"
    units = [{"unit": "u1", "slots": [{"author": "p2"}, {"author": "owner"}]}]
    world = {"people": [{"id": "owner", "name": "Jackie Drummond"}, {"id": "p2", "name": "Byron Schofield"}]}
    world |= {"mail_senders": [], "orgs": [], "arcs": [], "subjects": [], "projects": []}
    fact = {
        "shape": "qa",
        "attribute": "articles",
        "about": "Total articles in the audit; Jackie asks, Sarah answers",
        "statements": [
            {"unit": "u1", "slot": 0, "role": "asks", "speaker": "owner"},
            {"unit": "u1", "slot": 1, "role": "answers", "speaker": "p9"},
        ],
    }
    qa_abouts([fact], units, world)
    assert fact["about"] == "Total articles in the audit; Byron asks, Jackie answers"
    assert [st["speaker"] for st in fact["statements"]] == ["p2", "owner"]


def test_big_sums_and_rent_go_by_bank() -> None:
    plans = {"p1": {"attribute": "agreed_rent", "about": "Agreed rent"}, "p2": {"attribute": "fee", "about": "Fee"}}
    assert by_bank({"plan": "p1", "value": {"type": "money", "v": 900.0}}, plans)
    assert by_bank({"plan": "p2", "value": {"type": "money", "v": 4890.0}}, plans)
    assert not by_bank({"plan": "p2", "value": {"type": "money", "v": 45.0}}, plans)


def test_lists_sharing_people_across_matters_name_their_matter() -> None:
    def panel(fid: str, arc: str, people: list[str]) -> dict[str, Any]:
        value = {"type": "person", "v": people}
        return {
            "fact": fid,
            "arc": arc,
            "shape": "list",
            "key_eligible": True,
            "about": "People on the panel.",
            "value": value,
        }

    facts = [panel("f1", "a1", ["p1", "p2", "p3"]), panel("f2", "a2", ["p2", "p3", "p4"]), panel("f3", "a3", ["p9"])]
    arcs = {"a1": {"title": "CSM hiring"}, "a2": {"title": "Backfill hiring"}, "a3": {"title": "Talk"}}
    assert shared_lists(facts, arcs) == ["f1", "f2"]
    assert [f["about"] for f in facts] == [
        "People on the panel (CSM hiring)",
        "People on the panel (Backfill hiring)",
        "People on the panel.",
    ]


def test_an_implied_date_hint_is_posted_within_six_days() -> None:
    units = {
        "m1": {"kind": "message", "slots": [{"time": "2026-06-05T10:00:00+01:00"}]},
        "m2": {"kind": "message", "slots": [{"time": "2026-08-25T10:00:00+01:00"}]},
    }

    def fact(unit: str) -> dict[str, Any]:
        statement = {"unit": unit, "slot": 0, "role": "implies"}
        return {
            "fact": unit,
            "shape": "implied",
            "value": {"type": "date", "v": "2026-08-27"},
            "statements": [statement],
        }

    assert implied_gaps([fact("m1"), fact("m2")], units) == ["m1 implied 83 days before 2026-08-27"]


def test_background_takes_key_shapes_at_key_rates() -> None:
    shapes = [background_shape(f"u{n}", "money") for n in range(4000)]
    assert 0.17 < shapes.count("correction") / 4000 < 0.23
    assert 0.06 < shapes.count("qa") / 4000 < 0.09
    assert 0.12 < shapes.count("confirm") / 4000 < 0.18
    assert "correction" not in {background_shape(f"u{n}", "text") for n in range(400)}


def test_background_shapes_follow_key_roles_per_kind() -> None:
    units = [{"unit": "m", "kind": "mail", "mail_type": "human"}, {"unit": "c", "kind": "message"}]
    roles = ["states"] * 14 + ["corrects"] * 4 + ["confirms"] * 2
    facts = [{"shape": "direct", "statements": [{"unit": "m", "role": r} for r in roles]}]
    rates = dict(key_shape_rates(facts, units)["mail:human"])
    assert rates == {"correction": 0.2, "confirm": 0.1}
    assert "message" not in key_shape_rates(facts, units)

"""memory-r3 G2 calendar series checked against dateutil's RRULE, not against the generator's own expander (BUG-2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from dateutil.rrule import rrulestr

from tests.test_memory_r3_gen import SEED, arcs, orgs, roles, roster
from wcatbench.datasets.memory_r3 import AS_OF, LONDON, ledger
from wcatbench.datasets.memory_r3 import specs as specs_mod
from wcatbench.datasets.memory_r3 import world as world_mod


def wall(value: str) -> datetime:
    # dateutil compares naive wall times; the series repeat at the same London wall time across DST.
    return datetime.fromisoformat(value).astimezone(LONDON).replace(tzinfo=None)


@pytest.fixture(scope="module")
def calendar() -> list[dict[str, Any]]:
    drawn = roster()
    people = world_mod.merge_people(drawn["people"], roles())
    projects = world_mod.mark_lookalikes(orgs()["projects"])
    slots = [
        {"id": a, "matter": m, "domain": d, "start": "2025-04-01", "end": "2025-09-30"}
        for a, m, d in (("a001", "prj-mig", "work"), ("a002", "prj-kit", "private"), ("a003", "misc", "private"))
    ]
    world = world_mod.merge(drawn, orgs(), people, projects, [{"arcs": arcs()}], slots, SEED)
    return [u for u in specs_mod.Builder(world, SEED).build() if u["kind"] == "calendar"]


def instances(spec: dict[str, Any]) -> list[datetime]:
    start = wall(spec["slots"][0]["time"])
    return list(rrulestr(spec["rrule"], dtstart=start).between(start, AS_OF.replace(tzinfo=None), inc=True))


def test_series_dtstart_exdates_and_overrides_are_instances_of_the_rule(calendar: list[dict[str, Any]]) -> None:
    series = [u for u in calendar if u.get("series")]
    assert series
    for spec in series:
        head, *overrides = spec["slots"]
        expanded = set(instances(spec))
        assert wall(head["time"]) in expanded, spec["title"]
        exdates = [wall(e) for e in head["native"]["exdate"]]
        assert len(exdates) == len(set(exdates)), spec["title"]
        assert set(exdates) <= expanded, spec["title"]
        ids = [wall(s["recurrence_id"]) for s in overrides]
        assert len(ids) == len(set(ids)), spec["title"]
        assert set(ids) <= expanded - set(exdates), spec["title"]
        assert all(s["native"]["recurrence_id"] == s["recurrence_id"] for s in overrides)
        # G3 places facts and answers "busy" with its own expander, so it must agree with dateutil too.
        ours = ledger.expand_rrule(spec["rrule"], datetime.fromisoformat(head["time"]), AS_OF)
        assert [o.replace(tzinfo=None) for o in ours] == instances(spec), spec["title"]


def test_about_half_of_1x_calendar_records_come_from_series_at_g2(calendar: list[dict[str, Any]]) -> None:
    repeats = oneoffs = 0
    for spec in calendar:
        if "1x" not in spec["sizes"]:
            continue
        if spec.get("series"):
            repeats += len(instances(spec)) - len(spec["slots"][0]["native"]["exdate"])
        else:
            oneoffs += len(spec["slots"])
    assert 0.35 <= repeats / (repeats + oneoffs) <= 0.65

"""memory-r3 G2 plan realism (second pilot review): meeting invitees (RISK-8), folders and calendars that follow the
domain (RISK-5), ICS CREATED before the start (DEBT-3)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from tests.test_memory_r3_gen import SEED, arcs, orgs, roles, roster
from wcatbench.datasets.memory_r3 import specs as specs_mod
from wcatbench.datasets.memory_r3 import world as world_mod


@pytest.fixture(scope="module")
def built() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    drawn = roster()
    people = world_mod.merge_people(drawn["people"], roles())
    projects = world_mod.mark_lookalikes(orgs()["projects"])
    slots = [
        {"id": a, "matter": m, "domain": d, "start": "2025-04-01", "end": "2025-09-30"}
        for a, m, d in (("a001", "prj-mig", "work"), ("a002", "prj-kit", "private"), ("a003", "misc", "private"))
    ]
    world = world_mod.merge(drawn, orgs(), people, projects, [{"arcs": arcs()}], slots, SEED)
    return world, specs_mod.Builder(world, SEED).build()


def test_work_meetings_invite_people_with_a_work_address(built: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    world, units = built
    people = {p["id"]: p for p in world["people"]}
    meetings = [
        s for u in units if u["kind"] == "calendar" and u["sub"] == "work" for s in u["slots"] if s["meeting"] != "solo"
    ]
    assert meetings
    for slot in meetings:
        assert slot["attendees"]
        assert all(people[p]["accounts"]["email"].get("work") for p in slot["attendees"])
        if slot["meeting"] == "one_to_one":
            assert len(slot["attendees"]) == 1


def test_a_document_keeps_one_folder_of_its_domain(built: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    _, units = built
    for unit in (u for u in units if u["kind"] == "document"):
        folders = {s["native"]["folder"] for s in unit["slots"]}
        assert len(folders) == 1
        assert folders <= set(specs_mod.FOLDERS[(unit["account"], unit["domain"])])


def test_events_are_created_days_before_they_start(built: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    _, units = built
    for unit in (u for u in units if u["kind"] == "calendar"):
        head = datetime.fromisoformat(unit["slots"][0]["time"])
        for slot in unit["slots"]:
            created = datetime.fromisoformat(slot["native"]["created"])
            assert created < min(head, datetime.fromisoformat(slot["time"]))


def test_after_g3_a_matter_moves_its_event_and_document_to_its_domain() -> None:
    world = {
        "people": [
            {"id": "owner", "relation": "self"},
            {"id": "p1", "relation": "client"},
            {"id": "p2", "relation": "report"},
            {"id": "p3", "relation": "friend"},
        ],
        "arcs": [
            {"id": "a1", "domain": "work", "people": ["p1", "p3"]},
            {"id": "a2", "domain": "private", "people": ["p3"]},
        ],
        "fact_plans": [{"plan": "pl1", "arc": "a1"}],
    }
    event = {
        "unit": "u-calendar-9",
        "kind": "calendar",
        "sub": "family",
        "account": "calendar-family",
        "container": "cal-family",
        "domain": "private",
        "arc": "a1",
        "slots": [
            {
                "slot": 0,
                "time": "2025-05-06T10:00:00+01:00",
                "attendees": [],
                "meeting": "solo",
                "facts": [{"fact": "f1", "role": "states", "plan": "pl1"}],
                "native": {"calendar_name": "Family"},
            }
        ],
    }
    doc = {
        "unit": "u-document-3",
        "kind": "document",
        "account": "drive",
        "domain": "work",
        "arc": "a2",
        "slots": [{"slot": i, "native": {"folder": "Shared/Finance"}} for i in range(3)],
    }
    for seed in range(20):
        unit = {**event, "slots": [dict(event["slots"][0], native=dict(event["slots"][0]["native"]))]}
        specs_mod.finish([unit], world, seed)
        assert (unit["sub"], unit["slots"][0]["native"]["calendar_name"]) == ("work", "Work")
        slot = unit["slots"][0]
        if slot["meeting"] != "solo":
            assert slot["attendees"][0] == "p1"
    specs_mod.finish([doc], world, SEED)
    assert doc["domain"] == "private"
    assert len({s["native"]["folder"] for s in doc["slots"]}) == 1
    assert doc["slots"][0]["native"]["folder"] in specs_mod.FOLDERS[("drive", "private")]

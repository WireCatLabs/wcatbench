"""British surnames at merge time (ASK-1): a seeded old -> new surname map, applied as whole words to the G1 text."""

from __future__ import annotations

from typing import Any

from wcatbench.datasets.memory_r3 import world

UK = ["Ward", "Hughes", "Price", "Bennett", "Lloyd", "Fletcher", "Barker", "Holmes", "Marsh", "Pearce"]
POOL: dict[str, Any] = {"first": ["Hannah", "Ella", "Ray", "Carter", "Joan"], "surnames_uk": UK}


def people() -> list[dict[str, Any]]:
    names = [
        "Hannah Torrez",
        "Ella Torrez",
        "Ray Guidry",
        "Carter Resendiz",
        "Joan Zepeda",
        "Hannah Boudreaux",
        "Ella Hughes",
    ]
    return [{"id": f"p{i}", "name": n, "aliases": []} for i, n in enumerate(names)]


def mapping(seed: int = 7) -> dict[str, str]:
    crowd = people()
    return world.surname_map(crowd, POOL, world.given_names(crowd, POOL), seed)


def test_map_is_deterministic_and_keeps_shared_surnames_shared() -> None:
    first = mapping()
    assert first == mapping()
    assert "Hughes" not in first
    assert set(first.values()) <= set(UK)
    assert len(set(first.values())) == len(first)
    assert not set(first.values()) & {"Hughes", "Torrez", "Guidry", "Resendiz", "Zepeda", "Boudreaux"}
    rename = world.surname_sub(first, world.given_names(people(), POOL))
    renamed = [rename(p["name"]) for p in people()]
    if "Torrez" in first:
        assert renamed[0].split()[1] == renamed[1].split()[1] == first["Torrez"]
    assert [n.split()[0] for n in renamed] == [p["name"].split()[0] for p in people()]


def test_whole_words_only_and_no_chaining() -> None:
    rename = world.surname_sub({"Ward": "Price", "Price": "Lloyd"}, {"Hannah"})
    assert rename("Hannah Ward left the Wardrobe with Price; Seward stays") == (
        "Hannah Price left the Wardrobe with Lloyd; Seward stays"
    )


def test_surname_that_is_a_word_or_given_name_needs_context() -> None:
    given = {"Linda", "Carter", "Sam"}
    rename = world.surname_sub({"Her": "Ward", "Carter": "Price"}, given, "her mum")
    assert rename("Linda Her said Her mum called") == "Linda Ward said Her mum called"
    assert rename("Carter Benedict met Sam Carter and Mrs Carter") == "Carter Benedict met Sam Price and Mrs Price"
    assert rename("the Carter family") == "the Price family"


def test_one_word_subject_aliases_are_dropped_but_one_alias_stays() -> None:
    assert world.subject_aliases("the trip money", ["the trip", "the school trip fund"]) == ["the school trip fund"]
    assert world.subject_aliases("the slide deck", ["the slides", "the deck"]) == ["slide deck"]
    assert world.subject_aliases("ticket backlog", ["the queue"]) == ["the ticket backlog"]

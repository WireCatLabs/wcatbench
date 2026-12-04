from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from wcatbench.datasets.memory_r3 import textcheck
from wcatbench.datasets.memory_r3 import write as write_mod


class FakeCtx:
    def name(self, pid: str) -> str:
        return {"p1": "Rowan Hale"}.get(pid, pid)


CTX: Any = FakeCtx()


@pytest.mark.parametrize(
    "text",
    [
        "The trip is down for Tuesday 21 October 2025.",
        "Sunday 5 October 2025",
        "see you on 3rd March 2026 then",
        "booked for October 21, 2025",
        "Tue 21 Oct 2025",
    ],
)
def test_full_form_dates_are_found(text: str) -> None:
    assert textcheck.full_dates(text)


@pytest.mark.parametrize("text", ["the 21st works", "Tue 21/10?", "21 Oct", "next Tuesday", "Rev 2025 October"])
def test_loose_dates_pass(text: str) -> None:
    assert not textcheck.full_dates(text)


@pytest.mark.parametrize("text", ["Sunday 5 October 2025", "the 21st.", "8:30", "half 8", "£215.70", "on Tue"])
def test_only_value_turns_are_flagged(text: str) -> None:
    assert textcheck.only_value(text)


@pytest.mark.parametrize("text", ["the 21st, school shut that day", "ok", "£215.70 for the re-measure, ouch"])
def test_turns_with_words_pass(text: str) -> None:
    assert not textcheck.only_value(text)


def test_transcript_slips() -> None:
    assert textcheck.transcript_slips(["morning all", "um yeah"], 15)
    assert textcheck.transcript_slips(["hi can you hear me", "yep"], 10)
    assert textcheck.transcript_slips(["right lol 😂"], 10)
    assert not textcheck.transcript_slips(["afternoon, um, shall we start"], 15)
    assert not textcheck.transcript_slips(["so I spoke to them this morning about it"], 15)


def test_spoken_forms_follow_the_slot_time() -> None:
    date = {"type": "date", "v": "2025-10-21"}
    live = write_mod.spoken_forms(date, CTX, "2025-10-20T09:00:00+01:00")
    assert {"the 21st", "21/10"} <= set(live)
    assert "tomorrow" not in live
    fixed = write_mod.spoken_forms(date, CTX, "2025-10-20T09:00:00+01:00", fixed=True)
    assert "tomorrow" not in fixed
    week_on = write_mod.spoken_forms(date, CTX, "2025-10-14T09:00:00+01:00")
    assert not {"Tuesday", "next Tuesday", "Tuesday week"} & set(week_on)
    assert write_mod.doc_form(date, CTX) == "21 Oct"
    assert not any(textcheck.full_dates(f) for f in live + fixed)
    assert write_mod.spoken_forms(date, CTX, background=True)[0] == "late-October"
    assert "half 8" in write_mod.spoken_forms({"type": "time", "v": "20:30"}, CTX)
    assert write_mod.spoken_forms({"type": "money", "v": 812.4}, CTX, background=True)[0] == "around £800"
    assert not write_mod.has_value("see you tomorrow then", date, CTX, "2025-10-20T09:00:00+01:00")
    assert write_mod.has_value("see you tomorrow then, the 21st", date, CTX, "2025-10-20T09:00:00+01:00")
    assert write_mod.has_value("half 8 at the pool", {"type": "time", "v": "20:30", "weekday": "Tuesday"}, CTX)


def test_text_problems_flag_full_dates_bare_values_and_formulas() -> None:
    spec = {
        "unit": "u1",
        "kind": "message",
        "slots": [
            {"slot": 0, "facts": [], "time": "2025-10-20T09:00:00+01:00"},
            {"slot": 1, "facts": [{"fact": "f1", "role": "states"}], "time": "2025-10-20T09:01:00+01:00"},
            {"slot": 2, "facts": [{"fact": "f2", "role": "corrects"}], "time": "2025-10-20T09:02:00+01:00"},
        ],
    }
    reply = {
        "units": [
            {
                "unit": "u1",
                "messages": [
                    {"slot": 0, "text": "It's the 21st now, not the 20th"},
                    {"slot": 1, "text": "Tuesday 21 October 2025"},
                    {"slot": 2, "text": "£40 now, not £35"},
                ],
            }
        ]
    }
    problems = write_mod.text_problems(reply, [spec])
    assert any("full-form date" in p for p in problems)
    assert any("only a value" in p for p in problems)
    assert any("now, not" in p for p in problems)


def test_full_date_rates_split_roles(tmp_path: Path) -> None:
    records = [
        {"id": "a", "kind": "message", "writer": "codex", "text": "on Sunday 5 October 2025"},
        {"id": "b", "kind": "message", "writer": "codex", "text": "ok"},
        {"id": "c", "kind": "message", "writer": "codex", "text": "mid-October"},
        {"id": "d", "kind": "mail", "writer": "script", "text": "Friday 13 December 2024"},
    ]
    tags = [{"record": "a", "fact": "f1", "role": "states"}, {"record": "c", "fact": "f2", "role": "background"}]
    (tmp_path / "r.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (tmp_path / "t.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tags))
    rates = textcheck.full_date_rates(tmp_path / "r.jsonl", tmp_path / "t.jsonl")
    assert rates["message"] == {
        "background": {"records": 1, "full_date": 0},
        "evidence": {"records": 1, "full_date": 1},
        "noise": {"records": 1, "full_date": 0},
    }
    assert "mail" not in rates

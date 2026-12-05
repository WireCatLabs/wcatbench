"""memory-r3 Codex rivals: the env each server gets and per-record provenance from each store's items. No server,
model or proxy runs here."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r3_codex as codex_

UNITS = [
    {"id": "u1", "records": ["r1", "r2"], "timestamp": 1_758_268_800, "metadata": {"kind": "note"}, "messages": []},
    {"id": "u2", "records": ["r3"], "timestamp": 1_758_355_200, "metadata": {"kind": "mail"}, "messages": []},
]


def test_hindsight_runs_its_english_defaults_on_the_codex_provider(tmp_path: Path) -> None:
    env = codex_.hs_env(tmp_path)
    assert env["HINDSIGHT_API_LLM_PROVIDER"] == "openai-codex"
    for key in codex_.HS_DROPPED:
        assert key not in env
    assert env["HINDSIGHT_API_LLM_MAX_CONCURRENT"] == "5"
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["PATH"].startswith(str(codex_.HS_HOME / "venv" / "bin"))


def test_a_unit_with_nothing_stored_misses_in_its_own_records() -> None:
    held = {"u1": ["Boiler service at 09:30"], "u2": []}
    assert codex_.per_record(UNITS, held) == {
        "r1": ["Boiler service at 09:30"],
        "r2": ["Boiler service at 09:30"],
        "r3": [""],
    }


def test_graphiti_items_go_to_the_units_that_named_them(tmp_path: Path, monkeypatch: Any) -> None:
    lines = [
        {"text": "episode one", "units": ["u1"], "kind": "episode"},
        {"text": "Ann pays rent", "units": ["u1", "u2"], "kind": "fact"},
        {"text": "Ann: a tenant", "units": ["u2"], "kind": "entity"},
        {"text": "orphan node", "units": [], "kind": "entity"},
    ]
    out = "\n".join(json.dumps(line) for line in lines)
    monkeypatch.setattr(
        codex_, "graphiti_run", lambda root, *args: subprocess.CompletedProcess(args, 0, out + "\n", "")
    )
    held, extracted, _ = codex_.graphiti_held(tmp_path, UNITS)
    assert held == {"u1": ["episode one", "Ann pays rent"], "u2": ["Ann pays rent", "Ann: a tenant"]}
    assert extracted == {"u1": ["Ann pays rent"], "u2": ["Ann pays rent"]}


def test_a_resumed_graphiti_build_sums_the_calls_of_every_run(tmp_path: Path, monkeypatch: Any) -> None:
    replies = iter(
        [
            (75, {"units": 2, "llm": {"calls": 7}, "seconds": 30, "stopped": "Codex limit: 429"}),
            (0, {"units": 2, "llm": {"calls": 5}, "seconds": 20}),
        ]
    )

    def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        code, reply = next(replies)
        return subprocess.CompletedProcess(args, code, "episodes\n" + json.dumps(reply, indent=1) + "\n", "")

    monkeypatch.setattr(codex_, "graphiti_run", run)
    with pytest.raises(PermanentError, match="rerun to resume"):
        codex_.graphiti_build(tmp_path, codex_.hs_items([dict(u) for u in UNITS]))
    result = codex_.graphiti_build(tmp_path, codex_.hs_items([dict(u) for u in UNITS]))
    assert (result["llm"], result["seconds"], result["runs"]) == ({"calls": 12}, 50, 2)


def test_a_failed_hindsight_retain_is_never_marked_built(tmp_path: Path, monkeypatch: Any) -> None:
    class Client:
        def request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {}

        def close(self) -> None:
            pass

    monkeypatch.setattr(codex_, "hs_start", lambda root: None)
    monkeypatch.setattr(codex_.hindsight_, "api", Client)
    monkeypatch.setattr(codex_.hindsight_, "settle", lambda client, wait, started: {"failed_operations": 2})
    units = codex_.hs_items([dict(unit) for unit in UNITS])
    with pytest.raises(PermanentError, match="2 retain operations failed"):
        codex_.hs_build(tmp_path, units)


def test_a_stopped_graphiti_build_is_never_marked_built(tmp_path: Path, monkeypatch: Any) -> None:
    stopped = json.dumps({"units": 2, "stopped": "Codex limit: 429"}, indent=1)
    monkeypatch.setattr(
        codex_, "graphiti_run", lambda root, *args: subprocess.CompletedProcess(args, 75, stopped + "\n", "")
    )
    with pytest.raises(PermanentError, match="rerun to resume"):
        codex_.graphiti_build(tmp_path, UNITS)
    assert not (tmp_path / "build.json").exists()

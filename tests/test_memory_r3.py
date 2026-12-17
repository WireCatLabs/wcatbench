"""memory-r3 harness on a tiny native export: the export views, session pruning, v3 counts, SG-store and a dry
stage with a mocked agent and judge. No CLI, network or model runs here."""

from __future__ import annotations

import csv
import dataclasses
import email.message
import gzip
import hashlib
import importlib.util
import json
import mailbox
import os
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from wcatbench.core.errors import PermanentError, TransientError
from wcatbench.core.jail import Jail
from wcatbench.core.relay import Relay
from wcatbench.core.types import Outcome, Usage
from wcatbench.datasets.memory_r3 import runner as runner_
from wcatbench.pipeline import memory_r2, memory_r2_calls, memory_r2_canary
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_calls as calls3
from wcatbench.pipeline import memory_r3_count as count_
from wcatbench.pipeline import memory_r3_report as report3
from wcatbench.pipeline import memory_r3_rivals as rivals
from wcatbench.pipeline import memory_r3_stores as stores_
from wcatbench.pipeline import setup_gates as setup_
from wcatbench.stores.mem0 import Mem0Store

REPO = Path(__file__).resolve().parents[1]
# Round 2's counting hash covers this file byte for byte (memory_r2_provenance.counting_sha); v3 must not move it.
R2_CALLS_SHA256 = "eb20cb973a6eb5ef5f0f651338b381f5ea48b2fb66cb10666d965f6f6a79ca07"

RECORDS = [
    (
        "a1b2c3d4e5",
        "alpha",
        "Ruth Okafor",
        "The boiler service is booked with Pellow Heating on Copperfield Lane for "
        "Thursday morning, the engineer brings the replacement valve and the bill comes to ninety six pounds",
    ),
    (
        "b2c3d4e5f6",
        "alpha",
        "Ruth Okafor",
        "Pellow Heating moved the visit, the engineer now comes to the Copperfield "
        "Lane flat on Friday instead because the valve was late from the depot",
    ),
    (
        "c3d4e5f6a7",
        "beta",
        "Tom Harlow",
        "Rowing club fees for the winter squad went up, the treasurer says the new "
        "annual membership is four hundred and twenty pounds from January with the boathouse levy",
    ),
    (
        "d4e5f6a7b8",
        "gamma",
        "Mina Castell",
        "Mina picked the Larchmont primary for the open morning, the head teacher "
        "showed the new library and the forest school garden behind the sports hall",
    ),
    (
        "e5f6a7b8c9",
        None,
        "Ruth Okafor",
        "Remember to water the tomatoes on the balcony and buy more compost, the bag "
        "in the shed is nearly empty and the seedlings look dry again this week",
    ),
    (
        "f6a7b8c9d0",
        None,
        "Tom Harlow",
        "Lunch with the design team ran long, we sketched the onboarding screens on the "
        "whiteboard and agreed to test them with five people next sprint",
    ),
]
PAYMENT = ("0a1b2c3d4e", "Payment to Pellow Heating, reference boiler valve, ninety six pounds paid by card")
SLACK = ("9f8e7d6c5b", "Tom Harlow", "the sprint review moved to Wednesday afternoon in the north meeting room")


def record(rid: str, author: str, text: str, kind: str = "note", unit: str = "") -> dict[str, Any]:
    return {
        "id": rid,
        "unit": unit or f"u-{kind}-{rid}",
        "kind": kind,
        "sub": "",
        "account": "local",
        "timestamp": "2026-11-02T09:15:00+00:00",
        "text": text,
        "author": author,
        "source": "Notes",
        "thread": "",
        "metadata": {},
    }


def write_world(root: Path) -> dict[str, Path]:
    """data/v3 as the other agents lay it out: corpus, a dev question set, a native export with imports.json."""
    data = root / "data"
    corpus = [record(rid, author, text) for rid, _, author, text in RECORDS]
    corpus.append(record(PAYMENT[0], "Bank", PAYMENT[1], "payment"))
    corpus.append(record(SLACK[0], SLACK[1], SLACK[2], "message"))
    (data / "corpus" / "1x").mkdir(parents=True)
    (data / "corpus" / "1x" / "corpus.jsonl").write_text("".join(json.dumps(r) + "\n" for r in corpus))
    dev = data / "questions" / "dev"
    dev.mkdir(parents=True)
    keys = [
        {
            "id": "k1",
            "type": "update",
            "arc": "alpha",
            "answer": "Friday",
            "value_forms": ["Friday"],
            "evidence": ["b2c3d4e5f6"],
            "traps": ["a1b2c3d4e5"],
        },
        {
            "id": "k2",
            "type": "fact",
            "arc": "beta",
            "answer": "four hundred and twenty pounds",
            "value_forms": ["four hundred and twenty pounds"],
            "evidence": ["c3d4e5f6a7"],
            "traps": [],
        },
        {
            "id": "k3",
            "type": "fact",
            "arc": "gamma",
            "answer": "Larchmont",
            "value_forms": ["Larchmont"],
            "evidence": ["d4e5f6a7b8"],
            "traps": [],
        },
        {
            "id": "k4",
            "type": "unanswerable",
            "arc": "alpha",
            "answer": "no data",
            "evidence": [],
            "traps": ["a1b2c3d4e5"],
        },
    ]
    (dev / "keys.json").write_text(json.dumps(keys))
    (dev / "key.json").write_text(
        json.dumps(
            [
                {"question_id": k["id"], "answers": [k["answer"]], "sources": k["evidence"], "stale_answers": []}
                for k in keys
            ]
        )
    )
    asked = {
        "k1": "when does the boiler engineer come now",
        "k2": "how much is the rowing club membership",
        "k3": "which school did Mina pick for the open morning",
        "k4": "what did the boiler valve cost to ship",
    }
    (dev / "questions.json").write_text(json.dumps([{"id": q, "text": t} for q, t in asked.items()]))
    native = data / "native" / "1x"
    vault = native / "notes" / "vault"
    vault.mkdir(parents=True)
    for n, (_, _, author, text) in enumerate(RECORDS):
        note = vault / f"note {n}.md"
        note.write_text(f"---\nauthor: {author}\n---\n{text}\n")
        os.utime(note, (1_762_000_000, 1_762_000_000))
    bank = native / "bank" / "current"
    (bank / "statements").mkdir(parents=True)
    (bank / "transactions").mkdir(parents=True)
    (bank / "statements" / "current_2026-11-02.csv").write_text(
        f"Date,Description,Paid out\n02/11/2026,{PAYMENT[1]},96.00\n"
    )
    (bank / "transactions" / "2026-11-02.csv").write_text(f"date,amount,description\n2026-11-02,-96.00,{PAYMENT[1]}\n")
    slack = native / "slack" / "work"
    slack.mkdir(parents=True)
    (slack / "seed.json").write_text(json.dumps({"synthetic": True, "messages": [{"text": SLACK[2]}]}))
    with zipfile.ZipFile(slack / "export.zip", "w") as zipped:
        zipped.writestr("general/2026-11-02.json", json.dumps([{"user_name": SLACK[1], "text": SLACK[2]}]))
    imports = [
        {
            "kind": "note",
            "account": "local",
            "profile": None,
            "path": "notes/vault",
            "records": [r[0] for r in RECORDS],
            "command": ["files", "folders", "add", "{path}", "--format", "obsidian"],
        },
        {
            "kind": "note",
            "account": "local",
            "profile": None,
            "path": None,
            "records": [],
            "command": ["files", "sync"],
        },
        {
            "kind": "payment",
            "account": "bank",
            "profile": None,
            "path": "bank/current/transactions/2026-11-02.csv",
            "records": [PAYMENT[0]],
            "command": ["wcat", "records", "import", "{path}", "--type", "transaction"],
        },
        {
            "kind": "bank-statement",
            "account": "bank",
            "profile": None,
            "path": "bank/current/statements/current_2026-11-02.csv",
            "records": [PAYMENT[0]],
            "command": None,
        },
        {
            "kind": "slack",
            "account": "work",
            "profile": "work",
            "path": "slack/work/seed.json",
            "records": [SLACK[0]],
            "command": ["slk", "{profile}", "store", "import", "{path}"],
        },
        {
            "kind": "slack-export",
            "account": "work",
            "profile": None,
            "path": "slack/work/export.zip",
            "records": [SLACK[0]],
            "command": None,
        },
    ]
    (native / "imports.json").write_text(json.dumps(imports))
    return {"data": data, "native": native, "dev": dev, "corpus": data / "corpus" / "1x" / "corpus.jsonl"}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    paths = write_world(tmp_path)
    monkeypatch.setattr(r3, "DATA", paths["data"])
    monkeypatch.setattr(r3, "STORES", tmp_path / "stores")
    monkeypatch.setattr(r3, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(r3, "RIVAL_BIN", tmp_path / "tools" / "rival-bin")
    pyx = tmp_path / "tools" / "pyx"
    (pyx / "bin").mkdir(parents=True)
    (pyx / "bin" / "python3").write_text("")
    (pyx / "bin" / "python").write_text("#!/bin/sh\necho 'Python 3.14.2'\n")
    (pyx / "bin" / "python").chmod(0o755)
    monkeypatch.setattr(r3, "PYX", pyx)
    file_tools = {"rg": pyx / "bin" / "rg", "jq": pyx / "bin" / "jq"}
    (file_tools["rg"]).write_text("#!/bin/sh\necho 'ripgrep 14.1.1'\n")
    (file_tools["jq"]).write_text("#!/bin/sh\necho 'jq-1.7.1'\n")
    for tool in file_tools.values():
        tool.chmod(0o755)
    monkeypatch.setattr(r3, "FILE_TOOLS", file_tools)
    monkeypatch.setattr(r3, "LAUNCHER", tmp_path / "tools" / "launcher")
    monkeypatch.setattr(r3, "WCAT_BIN", tmp_path / "tools" / "bin")
    monkeypatch.setattr(r3.R3Round, "SHIM_DIR", tmp_path / "tools" / "shim")
    monkeypatch.setattr(r3.R3Round, "PREFIX", tmp_path / "tools" / "wcat")
    monkeypatch.setattr(memory_r2, "guard_disk", lambda: None)
    monkeypatch.setattr(memory_r2, "guard_spend", lambda: None)
    return paths


def describe_v2_untouched():
    def it_keeps_round_2s_counting_module_byte_for_byte():
        assert hashlib.sha256(Path(memory_r2_calls.__file__).read_bytes()).hexdigest() == R2_CALLS_SHA256

    def it_reads_the_round_config_with_its_preregistration():
        import yaml

        config = yaml.safe_load((REPO / "configs" / "rounds" / "memory-r3.yml").read_text())
        assert config["preregistration"]["primary"]["comparison"].startswith("wcat-b against mem0-default")
        assert set(config["preregistration"]["batches"]) >= {"batch_1", "batch_2", "spare", "scheduling"}
        assert set(config["rows"]) >= {"wcat-b", "mem0-default", "memory-bank-src", "openviking-b", "ceiling"}


def describe_prompt_variants():
    def it_adds_the_dig_line_to_prompt_b_and_leaves_a_b_and_quick_as_recorded():
        assert r3.DIG_LINE == (
            "Search thoroughly. Keep trying different queries, people, dates and record types until you find a record "
            "that states the answer, and answer only from it. If a thorough search finds nothing that states it, say "
            "it is not found."
        )
        assert r3.prompt_template(variant="dig") == "{as_of}\n\n{tool}\n\n{question}\n\n" + r3.DIG_LINE
        assert r3.prompt_hash(variant="dig") == "4548a50742fdd0a60f34e62f86a8b8fc19aa22aef3a4224582a01a4aaf1e0ba5"
        assert r3.prompt_hash(variant="b") == "ba85d187730438f96b111018e41b7ad231e778b3f8ec142472ae25cbca25f4bf"
        assert r3.prompt_hash() == "ca5c607d94a95f7a2ad84cd0b22ab3d98fd39faab8202597adf682068c21dcfd"
        assert r3.prompt_hash(True) == "a976a0a8063764af0b49765d8d29d5f5b5148bfe1524108d24848b8d95724182"
        assert "memory tool calls" not in r3.prompt_template(variant="dig")


def describe_secondary_tables():
    def it_reports_reliability_per_row_on_answerable_questions():
        means = {("wcat-b", "q1"): 1.0, ("wcat-b", "q2"): 2 / 3, ("wcat-b", "q3"): 0.0, ("wcat-b", "u1"): 1.0}
        out = report3.reliability(means, ["wcat-b"], {"q1", "q2", "q3"})
        assert out["wcat-b"] == {"n": 3, "mean": 0.556, "pass_all": 0.333, "flaky": 0.333}

    def it_counts_stale_answers_and_the_planted_controls_per_judge():
        verdicts = {
            "claude": {
                ("wcat-b", "q1"): {"verdict": "stale"},
                ("planted-1", "q1"): {"verdict": "wrong"},
                ("planted-2", "q1"): {"verdict": "correct"},
            },
            "gpt": {("wcat-b", "q1"): {"verdict": "wrong"}, ("planted-1", "q1"): {"verdict": "no_data"}},
        }
        assert report3.stale_given(verdicts, ["wcat-b"]) == {"wcat-b": {"claude": 1, "gpt": 0}}
        assert report3.planted_pass(verdicts) == {"claude": {"n": 2, "passed": 1}, "gpt": {"n": 1, "passed": 1}}

    def it_buckets_accuracy_by_the_evidence_bm25_rank():
        scored = {("wcat-b", q): q in ("q1", "q4") for q in ("q1", "q2", "q3", "q4")}
        buckets = {"q1": "1", "q2": "2-5", "q3": "6-30", "q4": "31+ or not found", "q5": None}
        out = report3.by_overlap(scored, buckets, ["wcat-b"], {"q1", "q2", "q3", "q4", "q5"})
        assert out["wcat-b"] == {
            "1": {"n": 1, "right": 1},
            "2-5": {"n": 1, "right": 0},
            "6-30": {"n": 1, "right": 0},
            "31+ or not found": {"n": 1, "right": 1},
        }

    def it_plants_wrong_answers_that_never_repeat_the_key(world: dict[str, Path], tmp_path: Path):
        from wcatbench.pipeline import memory_r3_judge as judge3

        bank = judge3.R3Bank(r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view"))
        for qid in bank.keys:
            planted = bank.planted(qid, "s")
            assert len(planted) == 2
            key = str((bank.keys[qid].get("answers") or [""])[0]).lower()
            assert all(not p.lower().startswith(key + ".") for p in planted if key)
        assert bank.planted("k1", "s") == bank.planted("k1", "s")

    def it_reads_a_later_key_version_in_its_own_view(world: dict[str, Path], tmp_path: Path):
        for name in ("key", "keys"):
            (world["dev"] / f"{name}-latest.json").write_text((world["dev"] / f"{name}.json").read_text())
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "latest", "latest")
        assert (view / "key.json").resolve() == (world["dev"] / "key-latest.json").resolve()
        assert (view / "keys.json").resolve() == (world["dev"] / "keys-latest.json").resolve()
        args = round_script().argparse.Namespace(size="1x", set="heldout-1", keys="latest")
        assert round_script().view_of(args).name == "1x-heldout-1-keys-latest"

    def it_shows_the_latest_key_its_tied_alternates_and_their_sources(world: dict[str, Path], tmp_path: Path):
        from wcatbench.pipeline import memory_r3_judge as judge3

        bank = judge3.R3Bank(r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view"))
        qid = next(q for q in bank.keys if bank.keys[q].get("answers"))
        other = next(r for r in bank.records if r not in bank.keys[qid].get("sources", []))
        bank.keys[qid] |= {
            "answers": [bank.keys[qid]["answers"][0], "the tied value"],
            "alternates": [{"value": "the tied value", "records": [other]}],
            "stale_answers": ["the old value"],
        }
        sheet = bank.sheet(qid, [("A001", "the tied value")])
        assert sheet["alternates"] == ["the tied value"]
        assert sheet["stale_values"] == ["the old value"]
        assert len(sheet["key_sources"]) == len(bank.keys[qid].get("sources", [])) + 1
        assert "the tied value" not in [p.split(".")[0] for p in bank.planted(qid, "s")]
        text = judge3.JUDGE_TEXT.read_text()
        assert "`alternates`" in text
        assert "ends with the key's value" in text
        assert "even when it cites a record that states that older value" in text
        stale = {"claude": {("r", qid): {"verdict": "stale"}}, "gpt": {("r", qid): {"verdict": "stale"}}}
        assert report3.run_outcome(stale, ("r", qid)) is False
        named = {"claude": {("r", qid): {"verdict": "correct"}}, "gpt": {("r", qid): {"verdict": "correct"}}}
        assert report3.run_outcome(named, ("r", qid)) is True

    def it_runs_qmd_as_shipped_over_a_session_copy_of_its_index(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        prefix = tmp_path / "qmd-2.9.0"
        skill = prefix / "node_modules" / "@tobilu" / "qmd" / "skills" / "qmd"
        (skill / "references").mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: qmd\n---\n")
        monkeypatch.setattr(r3, "QMD_PREFIX", prefix)
        monkeypatch.setattr(r3, "QMD_SKILL", skill)
        monkeypatch.setattr(r3, "QMD_MODELS", tmp_path / "qmd-cache")
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None, run=tmp_path / "run")
        built = round_.stores / "qmd-md"
        (built / "raw").mkdir(parents=True)
        (built / "raw" / "u1.md").write_text("unit")
        (built / "home" / ".config" / "qmd").mkdir(parents=True)
        (built / "home" / ".config" / "qmd" / "index.yml").write_text(f"collections:\n  a:\n    path: {built}/raw\n")
        db = sqlite3.connect(built / "index.sqlite")
        db.execute("CREATE TABLE store_collections (name TEXT, path TEXT)")
        db.execute("INSERT INTO store_collections VALUES ('a', ?)", (str(built / "raw"),))
        db.commit()
        db.close()
        row = r3.ROWS["qmd-md"]
        tools = round_.tools(row, tmp_path / "run" / "trials" / "qmd-md" / "q1")
        session = round_.stores / "qmd-md-session"
        assert (session / "raw" / "u1.md").stat().st_nlink == 2
        copy = sqlite3.connect(session / "index.sqlite")
        assert copy.execute("SELECT path FROM store_collections").fetchall() == [("/opt/qmd-store/raw",)]
        copy.close()
        assert "/opt/qmd-store/raw" in (session / "home" / ".config" / "qmd" / "index.yml").read_text()
        original = sqlite3.connect(built / "index.sqlite")
        assert original.execute("SELECT path FROM store_collections").fetchone() == (str(built / "raw"),)
        original.close()
        assert (session, "/opt/qmd-store") in tools.overlays
        assert (prefix, "/opt/qmd") in tools.read_only_at
        assert tools.env["INDEX_PATH"] == "/opt/qmd-store/index.sqlite"
        assert tools.env["ORT_DISABLE_TELEMETRY"] == "1"
        assert "/opt/node/bin" in tools.env["PATH"]
        assert (
            tmp_path / "run" / "trials" / "qmd-md" / "q1" / "home" / ".agents" / "skills" / "qmd" / "SKILL.md"
        ).exists()
        assert (
            round_.tool_sentence(row)
            == "My chats, mail, calls, calendar, documents, notes, payments and tasks are in QMD (command `qmd`)."
        )
        assert "qmd" in r3.install_shims(tmp_path / "shims", "/opt/x", {})
        assert r3.own_skill(row) == "qmd"
        assert tools.devices == ("/dev/dri",)
        assert "/sys/devices" in tools.device_info
        ceiling = round_.tools(r3.ROWS["ceiling"], tmp_path / "run" / "trials" / "ceiling" / "q1")
        assert ceiling.devices == ("/dev/dri",)
        jail = Jail(devices=tools.devices, device_info=tools.device_info).command(["true"])
        assert jail[jail.index("--dev-bind-try") :][:3] == ["--dev-bind-try", "/dev/dri", "/dev/dri"]
        assert "--dev-bind-try" not in Jail().command(["true"])
        for each in r3.ROWS.values():
            assert isinstance(r3.own_skill(each), str)
            assert bool(r3.own_skill(each)) == each.skill
        assert r3.prompt_hash(variant="b") == "ba85d187730438f96b111018e41b7ad231e778b3f8ec142472ae25cbca25f4bf"

    def it_runs_basic_memory_and_mempalace_by_their_cli_over_an_overlay_of_their_store(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        skills = tmp_path / "skills"
        (skills / "memory-continue").mkdir(parents=True)
        (skills / "memory-continue" / "SKILL.md").write_text("---\nname: memory-continue\n---\nbody")
        (tmp_path / "search.md").write_text("# MemPalace Search\n")
        bm = dataclasses.replace(r3.LOCAL_RIVALS["bm"], skills=(skills / "memory-continue",))
        mp = dataclasses.replace(r3.LOCAL_RIVALS["mempalace"], skills=(tmp_path / "search.md",))
        monkeypatch.setattr(r3, "RIVAL_OF_KIND", {bm.kind: bm, mp.kind: mp})
        monkeypatch.setattr(r3, "RIVAL_BIN", tmp_path / "rival-bin")
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        launcher = (r3.RIVAL_BIN / "1x" / "bm").read_text()
        assert "HOME=/data/basic-memory-md/home " in launcher
        assert str(r3.STORES) not in launcher
        assert "ORT_DISABLE_TELEMETRY=1" in launcher
        assert launcher.endswith(f'exec {bm.venv}/bin/bm "$@"\n')
        row = r3.ROWS["mempalace-md"]
        tools = round_.tools(row, tmp_path / "run" / "trials" / "mempalace-md" / "q1")
        store = r3.STORES / "1x" / "mempalace-md"
        assert (store / "home", "/data/mempalace-md/home") in tools.overlays
        assert (store / "raw", "/data/mempalace-md/raw") in tools.overlays
        assert not [inside for _, inside in tools.overlays if inside == "/data/mempalace-md"]
        assert r3.VIEWS["mp-md"].roots[0] == "/data/mempalace-md"
        assert (mp.venv, str(mp.venv)) in tools.read_only_at
        assert (round_.rival_bin(), r3.RIVAL_BIN_INSIDE) in tools.read_only_at
        assert tools.env["ORT_DISABLE_TELEMETRY"] == "1"
        written = tmp_path / "run" / "trials" / "mempalace-md" / "q1" / "home" / ".agents" / "skills" / "mempalace"
        assert (written / "SKILL.md").read_text() == r3.MP_SKILL_FRONT + "# MemPalace Search\n"
        assert r3.own_skill(row) == "mempalace"
        assert r3.own_skill(r3.ROWS["basic-memory-md"]) == "memory-continue"
        assert round_.tool_sentence(r3.ROWS["basic-memory-md"]).endswith("are in Basic Memory (command `bm`).")
        found = round_script().rival_preflight(["basic-memory-md", "ceiling"])
        assert list(found) == ["basic-memory-md"]
        assert list(found["basic-memory-md"]["skill_files"]) == ["memory-continue/SKILL.md"]
        assert "MCP-native" in found["basic-memory-md"]["label"]

    def it_gives_the_empty_store_row_wcat_bs_home_over_a_store_with_no_database(world: dict[str, Path], tmp_path: Path):
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        source = round_.wcat_root / "home" / ".local/share/WireCat"
        (source / "models" / "text").mkdir(parents=True)
        (source / "models" / "text" / "m.onnx").write_text("m")
        (source / "wirecat.db").write_text("db")
        folder = round_.empty_store()
        assert (folder / "models" / "text" / "m.onnx").stat().st_nlink == 2
        assert not (folder / "wirecat.db").exists()
        assert r3.idk_result(r3.ROWS["trivial-idk"], "k1")["answer"] == r3.IDK_ANSWER
        assert not r3.ROWS["empty-store"].ranked
        assert not r3.ROWS["trivial-idk"].ranked

    def it_gives_each_wcat_row_its_own_binary_store_and_home(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setattr(r3, "WCAT_NEW_VERSION", "")
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        old, new, skill = (r3.ROWS[n] for n in ("wcat-b", "wcat-b-new", "wcat-b-newskill"))
        assert round_.wcat_setup(old) == round_.wcat_setup(r3.ROWS["empty-store"]) == round_.wcat_setup()
        assert round_.wcat_mounts(old) == ((round_.PREFIX, "/opt/wcat"), (r3.WCAT_BIN, "/opt/wcat/node_modules/.bin"))
        assert round_.wcat_database(old) == round_.wcat_root / "home" / ".local/share/WireCat"
        store = r3.STORES / "1x" / "wcat-b-new" / "store"
        (store / "home" / ".local/share/WireCat").mkdir(parents=True)
        (store / "home" / ".local/share/WireCat" / "wirecat.db").write_text("db")
        (store / "home" / ".config").mkdir()
        (store / "home" / ".config" / "profiles.json").write_text("{}")
        with pytest.raises(PermanentError, match="wcat-b-new: wcat \\(no version\\) is not installed"):
            round_.wcat_home(new)
        home = round_.wcat_home(skill)
        assert (home / ".config" / "profiles.json").exists()
        assert round_.skill_sha256(skill) == r3.placeholder_skill_sha256()
        assert round_script().skill_version(home) == ""
        (home / ".agents/skills/wcat/SKILL.md").write_text('---\nmetadata:\n  version: "3.10.29"\n---\n')
        assert round_script().skill_version(home) == "3.10.29"
        (home / ".agents/skills/wcat/SKILL.md").write_text(r3.PLACEHOLDER_SKILL)
        with pytest.raises(PermanentError, match="wcat-b-newskill: its skill is the placeholder"):
            round_script().wcat_preflight(round_, ["gate-key", "wcat-b-newskill"])
        tools = round_.tools(skill, tmp_path / "run" / "trials" / "wcat-b-newskill" / "q1")
        assert (store / "home" / ".local/share/WireCat", memory_r2.DB_INSIDE) in tools.read_only_stores
        assert not tools.overlays
        assert (round_.PREFIX, "/opt/wcat") in tools.read_only_at

        monkeypatch.setattr(r3, "WCAT_NEW_VERSION", "3.10.40")
        prefix, wrappers = r3.wcat_tools("3.10.40")
        (prefix / "node_modules/@wirecat/wirecat").mkdir(parents=True)
        (prefix / "node_modules/@wirecat/wirecat/package.json").write_text('{"version": "3.10.40"}')

        def install_skill(into: Path, row: Any = None) -> dict[str, Any]:
            for folder in r3.WCAT_SKILL_FOLDERS:
                (into / folder).mkdir(parents=True)
                (into / folder / "SKILL.md").write_text(f"skill of {round_.wcat_setup(row).version}")
            return {}

        monkeypatch.setattr(round_, "install_skill", install_skill)
        assert round_.wcat_mounts(new) == ((prefix, "/opt/wcat"), (wrappers, "/opt/wcat/node_modules/.bin"))
        assert round_.wcat_home(skill) == home
        assert list(home.parent.glob("wcat-b-newskill.old-*"))
        assert round_.skill_sha256(skill) == round_.skill_sha256(new) != r3.placeholder_skill_sha256()
        assert (home / ".claude/skills/wcat/SKILL.md").read_text() == "skill of 3.10.40"
        assert round_.wcat_setup(skill).prefix == round_.PREFIX

        source = tmp_path / "commit" / "skills" / "wcat"
        (source / "topics").mkdir(parents=True)
        (source / "SKILL.md").write_text("---\nname: wcat\nmetadata:\n  openclaw:\n    x: 1\n---\nbody\n")
        (source / "topics" / "search.md").write_text("search")
        monkeypatch.setattr(r3, "WCAT_NEWSKILL_SOURCE", str(source))
        assert round_.wcat_home(skill) == home
        written = (home / ".agents/skills/wcat/SKILL.md").read_text()
        assert written == '---\nname: wcat\nmetadata:\n  version: "3.10.40"\n  openclaw:\n    x: 1\n---\nbody\n'
        assert (home / ".claude/skills/wcat/topics/search.md").read_text() == "search"
        with pytest.raises(PermanentError, match="is not wcat-b-new's"):
            round_script().wcat_preflight(round_, ["wcat-b-newskill", "wcat-b-new"])
        for folder in r3.WCAT_SKILL_FOLDERS:
            shutil.rmtree(round_.wcat_home(new) / folder)
            shutil.copytree(home / folder, round_.wcat_home(new) / folder)
        found = round_script().wcat_preflight(round_, ["wcat-b-newskill", "wcat-b-new"])
        assert found["wcat-b-newskill"]["skill_source_sha256"] == memory_r2.folder_digest(source)
        assert found["wcat-b-newskill"]["skill_written_by"] == "3.10.40"

    def it_runs_the_fixed_arm_on_its_own_build_store_and_skill(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setattr(r3, "WCAT_NEW_VERSION", "3.10.40")
        monkeypatch.setattr(r3, "WCAT_FIXED_VERSION", "")
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        fixed, new = r3.ROWS["wcat-b-fixed"], r3.ROWS["wcat-b-new"]
        new_before = round_.wcat_setup(new)
        store = r3.STORES / "1x" / "wcat-b-fixed" / "store"
        (store / "home" / ".local/share/WireCat").mkdir(parents=True)
        (store / "home" / ".local/share/WireCat" / "wirecat.db").write_text("db")
        assert round_.wcat_setup(fixed).store == store
        with pytest.raises(PermanentError, match="wcat-b-fixed: wcat \\(no version\\) is not installed"):
            round_.wcat_home(fixed)

        monkeypatch.setattr(r3, "WCAT_FIXED_VERSION", "main-fixed")
        prefix, wrappers = r3.wcat_tools("main-fixed")
        (prefix / "node_modules/@wirecat/wirecat").mkdir(parents=True)
        (prefix / "node_modules/@wirecat/wirecat/package.json").write_text('{"version": "3.10.41"}')

        def install_skill(into: Path, row: Any = None) -> dict[str, Any]:
            for folder in r3.WCAT_SKILL_FOLDERS:
                (into / folder).mkdir(parents=True)
                (into / folder / "SKILL.md").write_text(f"skill of {round_.wcat_setup(row).prefix.name}")
            return {}

        monkeypatch.setattr(round_, "install_skill", install_skill)
        setup = round_.wcat_setup(fixed)
        assert (setup.version, setup.prefix, setup.bin) == ("3.10.41", prefix, wrappers)
        assert round_.wcat_mounts(fixed) == ((prefix, "/opt/wcat"), (wrappers, "/opt/wcat/node_modules/.bin"))
        home = round_.wcat_home(fixed)
        assert home == store.parent / "homes" / "wcat-b-fixed"
        assert (home / ".agents/skills/wcat/SKILL.md").read_text() == "skill of wcat-main-fixed"
        tools = round_.tools(fixed, tmp_path / "run" / "trials" / "wcat-b-fixed" / "q1")
        assert (store / "home" / ".local/share/WireCat", memory_r2.DB_INSIDE) in tools.read_only_stores
        assert tools.runtime_dir == "/run/user/1000"
        command = Jail(runtime_dir=tools.runtime_dir).command(["true"])
        at = command.index("/run/user/1000")
        assert command[at - 3 : at] == ["--perms", "0700", "--tmpfs"]
        assert command[command.index("XDG_RUNTIME_DIR") + 1] == "/run/user/1000"
        assert round_.tools(r3.ROWS["ceiling"], tmp_path / "run" / "trials" / "ceiling" / "q1").runtime_dir == ""
        assert "XDG_RUNTIME_DIR" not in Jail().command(["true"])
        assert round_.wcat_setup(new) == new_before

        other = tmp_path / "elsewhere" / "store"
        monkeypatch.setattr(r3, "WCAT_FIXED_STORE", str(other))
        assert round_.wcat_setup(fixed).store == other
        assert round_.wcat_setup(fixed).home == other.parent / "homes" / "wcat-b-fixed"

    def it_runs_the_code_only_arm_on_the_fixed_build_with_the_previous_skill(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setattr(r3, "WCAT_NEW_VERSION", "")
        monkeypatch.setattr(r3, "WCAT_FIXED_VERSION", "main-fixed")
        skill = tmp_path / "frozen" / "wcat"
        (skill / "topics").mkdir(parents=True)
        (skill / "SKILL.md").write_text('---\nname: wcat\nmetadata:\n  version: "3.10.32"\n---\nbody\n')
        (skill / "topics" / "search.md").write_text("search")
        monkeypatch.setattr(r3, "WCAT_CODEONLY_SKILL", skill)
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        fixed, codeonly = r3.ROWS["wcat-b-fixed"], r3.ROWS["wcat-b-fixed-codeonly"]
        store = r3.STORES / "1x" / "wcat-b-fixed" / "store"
        (store / "home" / ".local/share/WireCat").mkdir(parents=True)
        (store / "home" / ".local/share/WireCat" / "wirecat.db").write_text("db")
        prefix, wrappers = r3.wcat_tools("main-fixed")
        (prefix / "node_modules/@wirecat/wirecat").mkdir(parents=True)
        (prefix / "node_modules/@wirecat/wirecat/package.json").write_text('{"version": "3.10.41"}')
        (prefix / "pins.json").write_text('{"label": "wcat main fixed"}')

        setup, same = round_.wcat_setup(codeonly), round_.wcat_setup(fixed)
        assert (setup.prefix, setup.bin, setup.store) == (same.prefix, same.bin, same.store)
        assert (setup.prefix, setup.bin, setup.store) == (prefix, wrappers, store)
        assert setup.home == store.parent / "homes" / "wcat-b-fixed-codeonly" != same.home
        assert setup.label == "wcat main fixed, previous skill (441e251), code-only"
        assert round_.tools(codeonly, tmp_path / "run" / "trials" / "c" / "q1").runtime_dir == "/run/user/1000"
        home = round_.wcat_home(codeonly)
        for folder in r3.WCAT_SKILL_FOLDERS:
            assert memory_r2.folder_digest(home / folder) == memory_r2.folder_digest(skill)

        reference = tmp_path / "batch-3-b-wcat-b-new" / "stage-preflight.json"
        monkeypatch.setattr(r3, "CODEONLY_SKILL_REFERENCE", reference)
        with pytest.raises(PermanentError, match="no reference skill sha256"):
            round_script().wcat_preflight(round_, ["wcat-b-fixed-codeonly"])
        reference.parent.mkdir(parents=True)
        reference.write_text(json.dumps({"wcat_rows": {"wcat-b-new": {"skill_sha256": "0" * 64}}}))
        with pytest.raises(PermanentError, match="is not the one newskill and main ran"):
            round_script().wcat_preflight(round_, ["wcat-b-fixed-codeonly"])
        digest = memory_r2.folder_digest(skill)
        reference.write_text(json.dumps({"wcat_rows": {"wcat-b-new": {"skill_sha256": digest}}}))
        found = round_script().wcat_preflight(round_, ["wcat-b-fixed-codeonly"])
        assert found["wcat-b-fixed-codeonly"]["skill_sha256"] == digest

    def it_sets_every_core_arm_up_as_code_only_on_its_own_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        round_ = r3.R3Round.__new__(r3.R3Round)
        round_.stores = tmp_path / "stores"
        codeonly = round_.wcat_setup(r3.ROWS["wcat-b-fixed-codeonly"])
        assert set(r3.CORE_ARMS) == {"wcat-b-3779", "wcat-b-3794slim"}
        prefixes = set()
        for name, (version, note) in r3.CORE_ARMS.items():
            setup = round_.wcat_setup(r3.ROWS[name])
            assert (setup.store, setup.skill_from, setup.skill_verbatim) == (
                codeonly.store,
                codeonly.skill_from,
                True,
            )
            assert setup.prefix == r3.wcat_tools(version)[0] != codeonly.prefix
            assert setup.note == note
            assert r3.RUNTIME_DIR_ROWS[name] == "/run/user/1000"
            prefixes.add(setup.prefix)
        assert len(prefixes) == len(r3.CORE_ARMS)

    def it_runs_the_3779_arm_as_code_only_with_only_its_core_pack_resolved(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setattr(r3, "WCAT_FIXED_VERSION", "main-fixed")
        monkeypatch.setitem(r3.CORE_ARMS, "wcat-b-3779", ("main-fixed-core3779", "previous skill (441e251)"))
        skill = tmp_path / "frozen" / "wcat"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text('---\nname: wcat\nmetadata:\n  version: "3.10.32"\n---\nbody\n')
        monkeypatch.setattr(r3, "WCAT_CODEONLY_SKILL", skill)
        reference = tmp_path / "batch-3-b-wcat-b-new" / "stage-preflight.json"
        reference.parent.mkdir(parents=True)
        digest = memory_r2.folder_digest(skill)
        reference.write_text(json.dumps({"wcat_rows": {"wcat-b-new": {"skill_sha256": digest}}}))
        monkeypatch.setattr(r3, "CODEONLY_SKILL_REFERENCE", reference)
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        arm, codeonly = r3.ROWS["wcat-b-3779"], r3.ROWS["wcat-b-fixed-codeonly"]
        store = r3.STORES / "1x" / "wcat-b-fixed" / "store"
        (store / "home" / ".local/share/WireCat").mkdir(parents=True)
        (store / "home" / ".local/share/WireCat" / "wirecat.db").write_text("db")
        pack = tmp_path / "packs-core3779" / "wirecat-cli-core-3.15.2-f87c938ce.tgz"
        pack.parent.mkdir()
        pack.write_bytes(b"core")
        prefix, wrappers = r3.wcat_tools("main-fixed-core3779")
        (prefix / "node_modules/@wirecat/wirecat").mkdir(parents=True)
        (prefix / "node_modules/@wirecat/wirecat/package.json").write_text('{"version": "3.10.41"}')
        pnpm = prefix / "node_modules" / ".pnpm"
        (pnpm / "@wirecat+cli-core@file+..+packs-core3779+wirecat-cli-core-3.15.2-f87c938c_a1").mkdir(parents=True)
        pins = {
            "label": "wcat code-only + cli-core #3779 fix",
            "cli_core": {"sha": "f87c938ce", "package_version": "3.15.2", "pack": str(pack)},
        }

        def preflight(sha: str) -> dict[str, Any]:
            (prefix / "pins.json").write_text(json.dumps(pins | {"cli_core": pins["cli_core"] | {"pack_sha256": sha}}))
            return dict(round_script().wcat_preflight(round_, ["wcat-b-3779"]))

        setup, same = round_.wcat_setup(arm), round_.wcat_setup(codeonly)
        assert (setup.prefix, setup.bin, setup.store) == (prefix, wrappers, same.store)
        assert setup.prefix != same.prefix
        assert setup.home == store.parent / "homes" / "wcat-b-3779" != same.home
        assert round_.tools(arm, tmp_path / "run" / "trials" / "a" / "q1").runtime_dir == "/run/user/1000"
        with pytest.raises(PermanentError, match="not the pinned sha256"):
            preflight("0" * 64)
        good = hashlib.sha256(b"core").hexdigest()
        found = preflight(good)["wcat-b-3779"]
        assert found["label"] == "wcat code-only + cli-core #3779 fix, previous skill (441e251)"
        assert found["skill_sha256"] == memory_r2.folder_digest(skill)
        assert found["cli_core"] == {"sha": "f87c938ce", "package_version": "3.15.2", "pack": pack.name}
        (pnpm / "@wirecat+cli-core@file+..+packs-coredefbe76953+wirecat-cli-core-3.15.0.tgz_b2").mkdir()
        with pytest.raises(PermanentError, match="not only the pinned pack"):
            preflight(good)

    def it_runs_the_skill_arm_on_its_own_build_copy_with_the_fixed_store(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setattr(r3, "WCAT_FIXED_VERSION", "main-fixed")
        name = "wcat-b-fixed-skill441plus"
        view = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = r3.R3Round(dataset=view, size="1x", agent=None)
        arm, fixed = r3.ROWS[name], r3.ROWS["wcat-b-fixed"]
        monkeypatch.setitem(r3.SKILL_ARMS, name, ("", "note"))
        with pytest.raises(PermanentError, match="no build pinned"):
            round_.wcat_setup(arm)
        monkeypatch.setitem(r3.SKILL_ARMS, name, ("main-fixed-skill", "skill 441e251+, revised after reading h3"))
        database = r3.STORES / "1x" / "wcat-b-fixed" / "store" / "home" / ".local/share/WireCat" / "wirecat.db"
        database.parent.mkdir(parents=True)
        database.write_text("db")
        prefix, wrappers = r3.wcat_tools("main-fixed-skill")
        skills = prefix / "node_modules/@wirecat/wirecat/skills/wcat"
        (skills / "topics").mkdir(parents=True)
        (skills / "SKILL.md").write_text("near record")
        (skills / "topics" / "search.md").write_text("search")
        (skills.parent.parent / "package.json").write_text('{"version": "3.10.33"}')
        sha = {rel: hashlib.sha256((skills / rel).read_bytes()).hexdigest() for rel in ("SKILL.md", "topics/search.md")}
        pins = {"label": "wcat fixed + skill", "skill_arm": {f"{k}_sha256_prefix": v[:16] for k, v in sha.items()}}
        (prefix / "pins.json").write_text(json.dumps(pins))

        setup, same = round_.wcat_setup(arm), round_.wcat_setup(fixed)
        assert (setup.prefix, setup.bin) == (prefix, wrappers) != (same.prefix, same.bin)
        assert setup.store == same.store == r3.STORES / "1x" / "wcat-b-fixed" / "store"
        assert setup.home == setup.store.parent / "homes" / name != same.home
        assert setup.label == "wcat fixed + skill, skill 441e251+, revised after reading h3"
        assert r3.RUNTIME_DIR_ROWS[name] == r3.RUNTIME_DIR_ROWS["wcat-b-fixed"]

        row = {"skill_sha256": "1" * 64}
        round_script().skill_arm_check(round_, name, row)
        assert row["skill_file_SKILL.md_sha256"] == sha["SKILL.md"]
        with pytest.raises(PermanentError, match="is wcat-b-fixed's"):
            round_script().skill_arm_check(round_, name, {"skill_sha256": r3.FIXED_SKILL_SHA256})
        (skills / "topics" / "search.md").write_text("old search")
        with pytest.raises(PermanentError, match="is not the pinned"):
            round_script().skill_arm_check(round_, name, {"skill_sha256": "1" * 64})

    def it_labels_the_441e251_plus_arm_as_revised_after_the_h3_failure_analysis():
        note = r3.SKILL_ARMS["wcat-b-fixed-skill441plus"][1]
        assert "skill revised after the h3 failure analysis (general rules, no question-specific tuning)" in note
        assert note.endswith("whole set rerun")
        assert r3.SKILL_ARMS["wcat-b-fixed-skilld12"][0] == r3.WCAT_SKILLD12_VERSION

    @pytest.mark.parametrize("name", ["wcat-b-fix3", "wcat-b-fix3b", "wcat-b-fix3c"])
    def it_runs_fix3_on_its_own_build_and_skill_over_a_copy_of_the_code_only_store(
        name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setitem(r3.SKILL_ARMS, name, (f"fixed-{name}", r3.SKILL_ARMS[name][1]))
        round_ = r3.R3Round.__new__(r3.R3Round)
        round_.stores = tmp_path / "stores"
        prefix = r3.wcat_tools(f"fixed-{name}")[0]
        prefix.mkdir(parents=True)
        (prefix / "pins.json").write_text(json.dumps({"label": "wcat code-only + fix3 (local build, not on npm)"}))
        setup, codeonly = round_.wcat_setup(r3.ROWS[name]), round_.wcat_setup(r3.ROWS["wcat-b-fixed-codeonly"])
        assert setup.store == round_.stores / r3.ARM_STORES[name] / "store" != codeonly.store
        assert setup.home == setup.store.parent / "homes" / name
        assert setup.prefix == prefix != codeonly.prefix
        assert (setup.skill_from, setup.skill_verbatim) == ("", False)
        assert setup.label == (
            "wcat code-only + fix3 (local build, not on npm), general behaviour fixes from the failure analysis of all "
            "sets, no question tuning; whole sets rerun"
        )
        assert r3.RUNTIME_DIR_ROWS[name] == "/run/user/1000"

    def it_runs_fix3c_on_fix3bs_store_copy():
        assert r3.ARM_STORES["wcat-b-fix3c"] == r3.ARM_STORES["wcat-b-fix3b"] == "wcat-b-fix3b"

    def it_runs_the_code_only_control_as_code_only_on_its_own_store_copy(tmp_path: Path):
        round_ = r3.R3Round.__new__(r3.R3Round)
        round_.stores = tmp_path / "stores"
        codeonly = round_.wcat_setup(r3.ROWS["wcat-b-fixed-codeonly"])
        control = round_.wcat_setup(r3.ROWS["wcat-b-codeonly-ctl"])
        assert (control.prefix, control.skill_from, control.skill_verbatim, control.note) == (
            codeonly.prefix,
            codeonly.skill_from,
            True,
            codeonly.note,
        )
        assert control.store == round_.stores / "wcat-b-codeonly-ctl" / "store" != codeonly.store
        assert r3.RUNTIME_DIR_ROWS["wcat-b-codeonly-ctl"] == "/run/user/1000"

    @pytest.mark.parametrize("name", ["wcat-b-d1", "wcat-b-d2", "wcat-b-d3"])
    def it_runs_the_d_arms_on_their_own_build_and_store_copy(
        name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setitem(r3.SKILL_ARMS, name, (f"{name}-build", r3.SKILL_ARMS[name][1]))
        round_ = r3.R3Round.__new__(r3.R3Round)
        round_.stores = tmp_path / "stores"
        prefix = r3.wcat_tools(f"{name}-build")[0]
        prefix.mkdir(parents=True)
        (prefix / "pins.json").write_text(json.dumps({"label": "wcat 3.10.38"}))
        setup = round_.wcat_setup(r3.ROWS[name])
        assert setup.store == round_.stores / name / "store"
        assert setup.prefix == prefix
        assert setup.label.startswith("wcat 3.10.38, ")
        assert setup.label.endswith("heldout-3 only")
        assert r3.RUNTIME_DIR_ROWS[name] == "/run/user/1000"

    def it_runs_the_pilot4_arm_on_its_own_build_and_store_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(r3, "TOOLS", tmp_path / "tools")
        monkeypatch.setitem(r3.SKILL_ARMS, "wcat-b-pilot4", ("pilot4-build", r3.SKILL_ARMS["wcat-b-pilot4"][1]))
        round_ = r3.R3Round.__new__(r3.R3Round)
        round_.stores = tmp_path / "stores"
        prefix = r3.wcat_tools("pilot4-build")[0]
        prefix.mkdir(parents=True)
        (prefix / "pins.json").write_text(json.dumps({"label": "wcat pilot r4"}))
        setup = round_.wcat_setup(r3.ROWS["wcat-b-pilot4"])
        assert setup.store == round_.stores / "wcat-b-pilot4" / "store"
        assert setup.label.endswith("questions not held out")
        assert setup.skill_from == ""
        assert r3.RUNTIME_DIR_ROWS["wcat-b-pilot4"] == "/run/user/1000"

    def it_checks_a_whole_build_arms_wirecat_pack_like_its_core_pack(tmp_path: Path):
        pack = tmp_path / "packs-wirecatabc123" / "wirecat-wirecat-3.10.40.tgz"
        pack.parent.mkdir()
        pack.write_bytes(b"wirecat")
        prefix = tmp_path / "build"
        pnpm = prefix / "node_modules" / ".pnpm"
        (pnpm / "@wirecat+wirecat@file+..+packs-wirecatabc123+wirecat-wirecat-3.10.40.tgz_a1").mkdir(parents=True)
        (pnpm / "@wirecat+wirecat-other@3.0.0").mkdir()
        block = {"sha": "abc123", "package_version": "3.10.40", "pack": str(pack)}
        (prefix / "pins.json").write_text(json.dumps({"wirecat": block | {"pack_sha256": "0" * 64}}))
        check = round_script().pack_check
        with pytest.raises(PermanentError, match=r"wirecat pack .* not the pinned sha256"):
            check(prefix, "wcat-b-fix3", "wirecat", "wirecat")
        good = block | {"pack_sha256": hashlib.sha256(b"wirecat").hexdigest()}
        (prefix / "pins.json").write_text(json.dumps({"wirecat": good}))
        assert check(prefix, "wcat-b-fix3", "wirecat", "wirecat") == {
            "sha": "abc123",
            "package_version": "3.10.40",
            "pack": pack.name,
        }
        (pnpm / "@wirecat+wirecat@3.10.33").mkdir()
        with pytest.raises(PermanentError, match="wirecat resolves to"):
            check(prefix, "wcat-b-fix3", "wirecat", "wirecat")


def describe_human_agreement():
    def it_draws_a_blind_stratified_sample_and_scores_each_judge(tmp_path: Path):
        stage = tmp_path / "run-1"
        (stage / "verdicts" / "claude").mkdir(parents=True)
        (stage / "verdicts" / "gpt").mkdir(parents=True)
        sheets, mapping = [], {}
        for n in range(12):
            q = f"q{n}"
            sheets.append(
                {
                    "question": q,
                    "asked": f"ask {n}",
                    "key": "k",
                    "answers": [{"letter": "A", "text": "a"}, {"letter": "B", "text": "b"}],
                }
            )
            mapping[q] = {"A": "wcat-b", "B": "mem0-default"}
            for judge, said in (("claude", "correct" if n % 2 else "wrong"), ("gpt", "correct" if n % 3 else "wrong")):
                verdicts = [{"letter": "A", "verdict": said}, {"letter": "B", "verdict": "wrong"}]
                (stage / "verdicts" / judge / f"{q}.json").write_text(json.dumps({"verdicts": verdicts}))
        (stage / "sheets.json").write_text(json.dumps(sheets))
        (stage / "blind-map.json").write_text(json.dumps(mapping))
        sheet, key = report3.owner_sample([stage], seed="s")
        assert len(sheet) == 10
        assert set(sheet[0]) == {"id", "asked", "key", "source", "answer"}
        pairs = [tuple(k["verdicts"].values()) for k in key.values()]
        # Six judge splits exist (q2, q3, q4, q8, q9, q10): all are in, then right and wrong in turn.
        assert sum(len(set(p)) > 1 for p in pairs) == 6
        assert pairs.count(("correct", "correct")) == 2
        assert pairs.count(("wrong", "wrong")) == 2
        grades = {i: k["verdicts"]["claude"] for i, k in key.items()}
        agreement = report3.judge_agreement(key, grades)
        assert agreement["claude"]["text"] == "10 of 10"
        assert agreement["gpt"]["text"] == "4 of 10"
        assert "small check" in agreement["label"]

    def it_grades_with_one_key_writes_each_grade_at_once_and_resumes(tmp_path: Path):
        spec = importlib.util.spec_from_file_location("grader", REPO / "scripts" / "memory-r3" / "grade-judges.py")
        assert spec
        assert spec.loader
        grader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(grader)
        items = tmp_path / "sheet.jsonl"
        items.write_text(
            "".join(
                json.dumps({"id": f"H0{n}", "asked": "q?", "key": "k", "source": "mail", "answer": "a"}) + "\n"
                for n in (1, 2, 3)
            )
        )
        grades = tmp_path / "grades.csv"
        shown: list[str] = []
        keys = iter(["\r", "x", "\x1b", "\x03"])
        assert grader.run(items, grades, lambda: next(keys), shown.append) == 1
        assert [r.split(",")[:2] for r in grades.read_text().splitlines()] == [
            ["id", "grade"],
            ["H01", "correct"],
            ["H02", "wrong"],
        ]
        assert any("Press Enter (correct) or Esc (wrong)." in s for s in shown)
        assert not any("wcat-b" in s or "verdict" in s for s in shown)
        shown.clear()
        assert grader.run(items, grades, lambda: "\n", shown.append) == 0
        assert sum("Item " in s for s in shown) == 1
        assert grades.read_text().splitlines()[-1].startswith("H03,correct,")

    def it_reports_mean_correctness_beside_the_majority():
        run = {"claude": {("r", "q"): {"verdict": "correct"}}, "gpt": {("r", "q"): {"verdict": "correct"}}}
        wrong = {"claude": {("r", "q"): {"verdict": "wrong"}}, "gpt": {("r", "q"): {"verdict": "wrong"}}}
        assert report3.mean_correct([run, wrong, run]) == {("r", "q"): pytest.approx(2 / 3)}


def describe_import_entries():
    entry = {"command": ["wcat", "import", "{profile}", "{path}"], "profile": "work", "path": "mail/work.mbox"}

    def it_fills_the_placeholders_and_keeps_the_cli_name():
        assert runner_.filled(entry) == ["wcat", "import", "work", "/native/mail/work.mbox"]
        assert stores_.dispatched(runner_.filled(entry)) == ["import", "work", "/native/mail/work.mbox"]
        assert stores_.dispatched(["tg", "x"]) == ["tg", "x"]

    def it_repeats_until_the_reply_says_done_or_the_limit():
        replies = iter([{"item": {"left": 2}}, {"item": {"left": 0}}])
        until = {**entry, "repeat_until": {"left": 0}}
        assert runner_.repeated(until, lambda _c: (0, next(replies)))[2:] == (2, True)
        assert runner_.repeated({**until, "max_runs": 3}, lambda _c: (0, {"item": {"left": 1}}))[2:] == (3, False)
        assert runner_.repeated(until, lambda _c: (1, {}))[2:] == (1, True)
        assert runner_.repeated(entry, lambda _c: (0, {"item": "text"}))[2:] == (1, True)

    def it_runs_an_export_profile_entry_in_its_jail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        seen: list[list[str]] = []

        def fake(argv: list[str], **_: Any) -> Any:
            seen.append(argv)
            left = 0 if len(seen) > 1 else 1
            return SimpleNamespace(stdout=f'progress\n{{"item": {{"left": {left}}}}}', stderr="", returncode=0)

        monkeypatch.setattr(runner_.subprocess, "run", fake)
        profile = runner_.Profile(tmp_path / "p", tmp_path, engines=tmp_path)
        calls = profile.entry({**entry, "repeat_until": {"left": 0}})
        assert [c.reply for c in calls] == [{"item": {"left": 1}}, {"item": {"left": 0}}]
        assert seen[0][-5:] == ["--wcat-dispatch", "import", "work", "/native/mail/work.mbox", "--json"]
        assert profile.query("select 1") == []
        with pytest.raises(ValueError, match="not a WireCat CLI"):
            profile.argv(["rm", "-r"])
        monkeypatch.setattr(
            runner_.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout="{}", stderr="", returncode=0)
        )
        with pytest.raises(RuntimeError, match="still not done after 2 runs"):
            profile.entry({**entry, "repeat_until": {"left": 0}, "max_runs": 2})

    def it_reports_a_build_entry_that_never_finishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        build = stores_.R3WcatBuild(tmp_path, tmp_path, tmp_path, tmp_path)
        monkeypatch.setattr(build, "run", lambda _n, _a: (0, {"item": {"left": 1}}, 0.5))
        row = build.entry(tmp_path, {**entry, "repeat_until": {"left": 0}, "max_runs": 2})
        assert row == {"exit": 0, "runs": 2, "seconds": 1.0, "error": "repeat_until not met"}


def describe_sealed_sets():
    def it_unpacks_the_gate_dropped_file_and_refuses_other_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        source = tmp_path / "sealed" / "gate-dropped" / "heldout.json"
        source.parent.mkdir(parents=True)
        source.write_text(json.dumps({"questions": [{"id": "g1"}], "keys": [], "key": []}))
        monkeypatch.setattr(r3, "DATA", tmp_path)
        round_py = round_script()
        folder = round_py.questions_of("gate-dropped")
        assert json.loads((folder / "questions.json").read_text()) == [{"id": "g1"}]
        assert round_py.sealed("heldout-2")
        assert not round_py.sealed("dev")
        assert "gate-key" not in round_py.GATE_DROPPED_ROWS


def describe_pilot_counts():
    def it_gives_the_pilot_gate_v3_counts_with_the_stop_recomputed():
        round_py = round_script()
        result = {"calls": {"memory": 9, "orientation": 6, "over_stop": True}, "r3": {"memory": 3, "orientation": 6}}
        assert round_py.v3_calls(result, r3.GUARD)["calls"] == {"memory": 3, "orientation": 6, "over_stop": False}
        assert round_py.v3_calls({"calls": {"memory": 1}}, r3.GUARD) == {"calls": {"memory": 1}}

    def it_holds_the_pilot_to_the_stages_own_stop_not_round_2s():
        round_py = round_script()

        def over(memory: int, stop: int) -> bool:
            result = {"calls": {"over_stop": True}, "r3": {"memory": memory, "orientation": 1}}
            return bool(round_py.v3_calls(result, stop)["calls"]["over_stop"])

        assert r3.GUARD == 30
        assert not over(12, r3.GUARD)
        assert not over(30, r3.GUARD)
        assert over(31, r3.GUARD)
        assert over(6, r3.QUICK_STOP)

    def it_carries_the_wcat_stores_per_kind_check_into_the_tables(tmp_path: Path):
        round_py = round_script()
        store = tmp_path / "wcat-b-fix" / "store"
        store.mkdir(parents=True)
        round_ = SimpleNamespace(wcat_setup=lambda row: SimpleNamespace(store=store))
        assert round_py.wcat_reachable(round_) is None
        check = {"kinds": {"event": {"rows": 2, "without": 1}}, "gaps": {"cancelled_events": 1}, "records": []}
        (store.parent / "store-check.json").write_text(json.dumps(check))
        assert round_py.wcat_reachable(round_, "wcat-b-new") == {
            "kinds": {"event": {"rows": 2, "without": 1}},
            "gaps": {"cancelled_events": 1},
        }

    def it_lets_each_row_answer_to_its_own_newest_pilot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        round_py = round_script()
        dev = tmp_path / "dev"
        for name, rows, when in (("pilot-2", ["bank", "ceiling"], 1), ("qmd-pilot", ["qmd-md"], 2)):
            folder = dev / name
            folder.mkdir(parents=True)
            run = f"{name}@x"
            pilot = {"run": run, "dataset": str(tmp_path), "rows": {r: {"passed": True} for r in rows}}
            (folder / "pilot.json").write_text(json.dumps(pilot))
            verdicts = "\n".join(f"- {r}: GO" for r in rows)
            (folder / "PILOT-REVIEW.md").write_text(f"reviewer: lead\nrun: {run}\n{verdicts}\n")
            os.utime(folder / "pilot.json", (when, when))
        monkeypatch.setattr(round_py.setup_.GateConfig, "load", lambda _: SimpleNamespace(pilot_questions=2))
        args = SimpleNamespace(set="heldout-1")
        assert round_py.pilot_gate(args, tmp_path / "heldout-1", ["bank", "ceiling", "qmd-md"], ["a", "b", "c"]) == []
        (dev / "qmd-pilot" / "PILOT-REVIEW.md").write_text("reviewer: lead\nrun: qmd-pilot@x\n- qmd-md: NO-GO\n")
        problems = round_py.pilot_gate(args, tmp_path / "heldout-1", ["bank", "qmd-md"], ["a", "b", "c"])
        assert problems == ["qmd-md: the pilot review says NO-GO, not GO"]


def describe_export_view():
    def it_leaves_out_the_import_list_and_wirecat_formats_made_from_a_user_export(world: dict[str, Path]):
        assert r3.wcat_only(world["native"]) == {
            "imports.json",
            "slack/work/seed.json",
            "bank/current/transactions/2026-11-02.csv",
        }

    def it_links_the_rest_with_their_mtimes_and_rebuilds_only_on_change(world: dict[str, Path], tmp_path: Path):
        into = tmp_path / "view" / "archive"
        counts = r3.link_view(world["native"], into)
        assert counts == {"files": 10, "skipped": 1, "bytes": counts["bytes"]}
        note = into / "notes" / "vault" / "note 0.md"
        assert note.stat().st_mtime == 1_762_000_000
        assert note.stat().st_ino == (world["native"] / "notes" / "vault" / "note 0.md").stat().st_ino
        assert not (into / "imports.json").exists()
        assert (into / "bank" / "current" / "statements" / "current_2026-11-02.csv").exists()
        assert r3.link_view(world["native"], into) == counts

    def it_gives_the_ceiling_every_file_wcat_imports(world: dict[str, Path], tmp_path: Path):
        into = tmp_path / "view" / "archive"
        r3.link_view(world["native"], into)
        wcat_reads = {str(entry["path"]) for entry in r3.imports_of(world["native"]) if entry.get("path")}
        held = {str(p.relative_to(into)) for p in into.rglob("*")}
        assert wcat_reads
        assert wcat_reads <= held | {"-"}

    def it_reads_office_and_pdf_text_for_the_ceiling_check(tmp_path: Path):
        sheet = tmp_path / "Boiler service.xlsx"
        with zipfile.ZipFile(sheet, "w") as book:
            book.writestr("xl/sharedStrings.xml", "<sst><si><t>Gas &amp; boiler check</t></si></sst>")
            book.writestr("xl/worksheets/sheet1.xml", "<sheetData><c><v>1450</v></c></sheetData>")
        box = mailbox.mbox(tmp_path / "All mail.mbox")
        mail = email.message.EmailMessage()
        mail["Subject"] = "Tenancy renewal"
        mail.set_content("Monthly rent: £1,400 at Maple Mews", cte="base64")
        box.add(mail)
        box.close()
        assert "Maple Mews" in r3.file_text(tmp_path / "All mail.mbox")
        text = r3.file_text(sheet)
        assert "Boiler service" in text
        assert "Gas & boiler check" in text
        assert "1450" in text


def describe_prune():
    def it_keeps_the_result_prompts_outputs_and_a_compressed_transcript(tmp_path: Path):
        trial = tmp_path / "trial"
        (trial / "out" / "skills-created").mkdir(parents=True)
        (trial / "home" / ".hermes").mkdir(parents=True)
        (trial / "workspace").mkdir()
        memory_r2_canary.write_state(trial / "hermes-home-after" / "state.db", [turn(["ls"])])
        for name in r3.KEEP[:-1]:
            (trial / name).write_text("x")
        for name in r3.KEEP_OUT:
            (trial / "out" / name).write_text("x")
        (trial / "out" / "stray.txt").write_text("x" * 1000)
        (trial / "home" / ".hermes" / "skill.md").write_text("x" * 5000)
        sizes = r3.prune(trial)
        assert sorted(p.name for p in trial.iterdir()) == sorted([*r3.KEEP, "out"])
        assert sorted(p.name for p in (trial / "out").iterdir()) == sorted(r3.KEEP_OUT)
        assert sizes["after"] < sizes["before"]
        with r3.transcript(trial) as home:
            assert r3.tool_outputs(home / "state.db") == [json.dumps({"output": "ok", "command": "ls"})]
        with gzip.open(trial / "transcript.db.gz") as packed:
            assert packed.read(16).startswith(b"SQLite format 3")

    def it_recounts_a_cached_session_left_with_a_hot_journal_as_its_pruned_twin(tmp_path: Path):
        live = tmp_path / "live" / "state.db"
        commands = ["rg boiler archive/", "cat archive/notes.md"]
        memory_r2_canary.write_state(live, [turn(commands)])
        db = sqlite3.connect(live)
        db.execute("PRAGMA cache_size=1")
        db.execute("BEGIN")
        db.execute("UPDATE messages SET content = 'y', tool_calls = '[]'")
        trials = []
        for name in ("cached", "pruned"):
            trial = tmp_path / name
            (trial / "hermes-home-after").mkdir(parents=True)
            (trial / "out").mkdir()
            for suffix in ("", "-journal"):
                shutil.copyfile(f"{live}{suffix}", trial / "hermes-home-after" / f"state.db{suffix}")
            trials.append(trial)
        db.rollback()
        db.close()
        r3.prune(trials[1])
        # Round 2's recount opens state.db read-only, which fails while a hot journal waits (h1, 2026-12-06).
        round_ = r3.R3Round.__new__(r3.R3Round)
        row = round_.ROW_SET["ceiling"]

        counted = [round_.recount({"calls": {}}, row, trial)["calls"] for trial in trials]

        assert counted[0] == counted[1]
        assert counted[0]["memory"] == 2
        assert r3.tool_outputs(trials[0] / "hermes-home-after" / "state.db") == [
            json.dumps({"output": "ok", "command": c}) for c in commands
        ]

    def it_writes_a_pilot_bundle_from_the_saved_transcript(tmp_path: Path):
        trial = tmp_path / "sessions" / "trials" / "ceiling" / "k1"
        trial.mkdir(parents=True)
        (trial / "prompt.txt").write_text("exact prompt\n")
        memory_r2_canary.write_state(trial / "hermes-home-after" / "state.db", [turn(["rg boiler archive/"])])
        round_ = SimpleNamespace(stores=tmp_path / "stores", trial=lambda _row, _question: trial)
        result = {"row": "ceiling", "question": "k1", "answer": "Friday", "provider": "fake", "model": "fake"}
        path = r3.session_bundle(tmp_path / "run", round_, result)
        bundle = json.loads(path.read_text())
        assert bundle["prompt"] == "exact prompt\n"
        assert bundle["tool_calls"] == {"count": 1, "calls": [{"tool": "terminal", "command": "rg boiler archive/"}]}
        assert bundle["answer"] == "Friday"


def turn(commands: list[str], outputs: list[str] | None = None) -> dict[str, Any]:
    return {
        "started": 1.0,
        "finished": 2.0,
        "calls": [{"command": c} for c in commands],
        "results": [json.dumps({"output": o}) for o in (outputs or ["ok"] * len(commands))],
    }


def describe_counts():
    def it_installs_stopping_shims_for_slk_and_zm_with_the_english_stop(tmp_path: Path):
        names = calls3.install_shims(tmp_path, "/opt/wcat/node_modules/.bin", {})
        assert {"slk", "zm", "wcat-slk", "wcat"} <= set(names)
        text = (tmp_path / "slk").read_text()
        assert calls3.STOP_MESSAGE in text
        assert "HARD_STOP = 30" in text
        assert "(30)" in calls3.STOP_MESSAGE
        assert "'slk'" in text
        assert "'awk'" in text

    def it_counts_a_heredoc_script_on_a_pipe_and_still_runs_it(tmp_path: Path):
        shims, raw, out = tmp_path / "shim", tmp_path / "raw", tmp_path / "out"
        raw.mkdir()
        out.mkdir()
        (raw / "a.txt").write_text("valve\n")
        calls3.install_shims(shims, "/nonexistent", {"python3": sys.executable})
        text = (shims / "python3").read_text().replace('"/out/', f'"{out}/')
        (shims / "python3").write_text(text)
        script = f"{shims}/python3 - <<'PY'\nprint(open('{raw}/a.txt').read().strip())\nPY\n"
        env = {"PATH": "/usr/bin:/bin", "WCATBENCH_MEMORY_ROOTS": str(raw)}
        done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True)
        assert done.stdout.strip() == "valve"
        assert json.loads((out / "shim-state.json").read_text())["memory"] == 1

    def it_scores_the_budget_from_the_transcript_where_the_shim_misses_a_stdin_script():
        # CALLS-1: `python3 - <<PY` reading memory files is free to the shim but a counted call in the transcript.
        round_py = round_script()
        result = {"calls": {"memory": 4, "over_stop": False}, "r3": {"memory": 11, "orientation": 0}}
        scored = round_py.v3_calls(result, r3.QUICK_STOP)
        assert scored["calls"]["memory"] == 11
        assert scored["calls"]["over_stop"] is True

    def it_counts_a_guide_read_by_any_reader_as_orientation_without_pages(tmp_path: Path):
        view = r3.VIEWS["memory-bank-src"]
        long = "word " * 4000
        state = tmp_path / "state.db"
        memory_r2_canary.write_state(state, [turn(["awk 1 AGENTS.md /work/memory-bank/README.md"], [long])])
        per_call = [
            {
                "tool": "terminal",
                "command": "awk 1 AGENTS.md /work/memory-bank/README.md",
                "memory": 1,
                "orientation": 0,
            }
        ]
        out = count_.session_counts(state, per_call, ["Friday"], [], view)
        assert (out["memory"], out["orientation"], out["counted_big_tokens"]) == (0, 1, 0)
        assert out["tokens_received"] > count_.BIG_TOKENS

    def it_charges_a_relay_refusal_nothing_and_finds_the_first_call_that_shows_the_evidence(tmp_path: Path):
        state = tmp_path / "state.db"
        evidence = RECORDS[1][3]
        outputs = [f"{setup_.REFUSAL}: zepctl user threads", "nothing here", f"#general Ruth: {evidence}"]
        memory_r2_canary.write_state(
            state, [turn(["mem0 a", "slk work search all valve", "slk work search Friday"], outputs)]
        )
        per_call = [{"tool": "terminal", "command": c, "memory": 1, "orientation": 0} for c in ("a", "b", "c")]
        out = count_.session_counts(state, per_call, ["Friday"], [evidence], r3.VIEWS["wcat"])
        assert (out["refusals"], out["memory"], out["counted"], out["evidence_seen_at"]) == (1, 2, 2, 2)

    def it_reads_the_skill_of_each_row():
        assert r3.own_skill(r3.ROWS["wcat-b"]) == "wcat"
        assert r3.own_skill(r3.ROWS["mem0-default"]) == "mem0-cli"
        assert r3.own_skill(r3.ROWS["memory-bank-src"]) == ""
        problems = r3.skill_problems(
            [
                {"row": "mem0-default", "question": "k1", "skill_in_index": False, "skills_index": ["wcat"]},
                {"row": "ceiling", "question": "k1", "skills_index": ["wcat"]},
                {"row": "wcat-b", "question": "k1", "skill_in_index": True, "skills_index": ["wcat"]},
            ]
        )
        assert len(problems) == 2


def round_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("r3_round", REPO / "scripts" / "memory-r3" / "round.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def describe_openviking_sign_in():
    def it_allows_only_the_store_s_own_600_copy_and_removes_it_by_name(tmp_path: Path):
        from wcatbench.pipeline import memory_r2_openviking as viking

        root = tmp_path / "openviking-b-small"
        allowed = viking.paths(root)["auth"]
        allowed.parent.mkdir(parents=True)
        allowed.write_text("{}")
        allowed.chmod(0o600)
        viking.check_auth_copies(root)
        allowed.chmod(0o644)
        with pytest.raises(PermanentError, match="readable by others"):
            viking.check_auth_copies(root)
        allowed.chmod(0o600)
        (root / "home" / ".codex").mkdir(parents=True)
        (root / "home" / ".codex" / "auth.json").write_text("{}")
        with pytest.raises(PermanentError, match="sign-in copies outside"):
            viking.check_auth_copies(root)
        assert viking.remove_auth_copy(root) == allowed
        assert not allowed.exists()
        assert viking.remove_auth_copy(root) is None

    def it_refuses_a_full_build_until_the_owner_placed_the_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(rivals, "corpus_target", lambda *_: {"md5": "0" * 32})
        monkeypatch.setattr(rivals, "openviking_root", lambda _size: tmp_path / "openviking")
        monkeypatch.setattr(rivals.viking, "build", lambda *_: pytest.fail("built without a sign-in"))
        with pytest.raises(PermanentError, match="the owner places it first"):
            rivals.openviking_build(tmp_path, "1x")

    def it_leaves_no_build_record_when_the_add_was_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        root = tmp_path / "openviking"
        monkeypatch.setattr(rivals, "corpus_target", lambda *_: {"md5": "0" * 32})
        monkeypatch.setattr(rivals, "openviking_root", lambda _size: root)
        monkeypatch.setattr(rivals.viking, "check_auth_copies", lambda _root: None)
        monkeypatch.setattr(rivals.viking, "paths", lambda _root: {"auth": tmp_path})
        monkeypatch.setattr(rivals.viking, "stop", lambda _root: None)
        root.mkdir()
        (root / "build.json").write_text("{}")
        monkeypatch.setattr(rivals.viking, "build", lambda *_: {"exit": 1})
        with pytest.raises(PermanentError, match="add exited 1"):
            rivals.openviking_build(tmp_path, "1x")
        assert not (root / "build.json").exists()
        assert json.loads((root / "build-failed.json").read_text())["exit"] == 1

    def it_runs_the_full_build_without_a_passing_pilot_only_under_the_named_waiver(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        round_py = round_script()
        built: list[str] = []
        monkeypatch.setattr(round_py, "CONFIGS", tmp_path)
        monkeypatch.setattr(round_py, "round_of", lambda _args: SimpleNamespace(dataset=tmp_path))
        monkeypatch.setattr(round_py.rivals, "openviking_root", lambda size: tmp_path / size)
        monkeypatch.setattr(round_py.rivals, "openviking_build", lambda _d, size: built.append(size) or {})
        (tmp_path / "memory-r3.yml").write_text("deviations: []\n")
        assert round_py.main(["openviking-build", "--size", "1x"]) == 2
        assert built == []
        (tmp_path / "memory-r3.yml").write_text(
            f"deviations:\n  - id: DEV-OV\n    what: {round_py.OPENVIKING_WAIVER}\n"
        )
        assert round_py.main(["openviking-build", "--size", "1x"]) == 0
        assert built == ["1x"]
        real = (Path(__file__).parents[1] / "configs" / "rounds" / "memory-r3.yml").read_text()
        assert round_py.OPENVIKING_WAIVER in " ".join(real.split())

    @pytest.mark.parametrize(
        ("script", "store"), [("openviking-signin", "openviking-b-small"), ("openviking-signin-1x", "openviking-b")]
    )
    def it_copies_a_sign_in_at_mode_600_and_prints_only_the_path(
        script: str, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ):
        from importlib.machinery import SourceFileLoader

        path = Path(__file__).resolve().parents[1] / "bin" / script
        loader = SourceFileLoader("openviking_signin", str(path))
        spec = importlib.util.spec_from_loader("openviking_signin", loader)
        assert spec
        signin = importlib.util.module_from_spec(spec)
        loader.exec_module(signin)
        assert r3.STORES.parent / "v3" / "1x" / store / "conf" / "codex_auth.json" == signin.DESTINATION
        source = tmp_path / "codex" / "auth.json"
        source.parent.mkdir()
        source.write_text('{"tokens": "fake-secret-value"}')
        destination = tmp_path / "openviking-b-small" / "conf" / "codex_auth.json"
        monkeypatch.setattr(signin, "SOURCE", source)
        monkeypatch.setattr(signin, "DESTINATION", destination)
        assert signin.main() == 0
        assert destination.read_bytes() == source.read_bytes()
        assert destination.stat().st_mode & 0o777 == 0o600
        out = capsys.readouterr().out
        assert out == f"{destination} mode 0o600\n"
        assert "fake-secret-value" not in out


def describe_sg_store():
    def it_finds_a_message_whose_line_breaks_a_json_export_keeps_as_escapes():
        text = "Sat 28th for cutover\n\nKeep the old desk read-only"
        exported = json.dumps({"text": text})
        assert stores_.record_found(text, stores_.words(exported))

    def it_feeds_every_text_store_the_shared_context_rendering(world: dict[str, Path], tmp_path: Path):
        from wcatbench.pipeline import memory_r2_openviking as viking

        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        records = rivals.archive.load(dataset)
        units = r3.units(records)
        messages = {
            rid: message["content"]
            for unit in units
            for rid, message in zip(unit["records"], unit["messages"], strict=True)
        }
        written = tmp_path / "openviking"
        written.mkdir()
        viking.write_files(dataset, written, r3.units)
        files = "\n".join(path.read_text() for path in written.iterdir())
        keys = json.loads((dataset / "key.json").read_text())
        keys.append({"question_id": "all-context", "sources": [record["id"] for record in records]})
        (dataset / "key.json").write_text(json.dumps(keys))
        context = r3.key_context(dataset, "all-context")
        for item in records:
            text = r3.context_text(item)
            assert messages[item["id"]] == text
            assert text in files
            assert text in context
            assert item["timestamp"][:10] in text

    def it_passes_the_ceiling_and_fails_an_empty_store(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = SimpleNamespace(dataset=dataset, size="1x", ceiling_root=lambda: tmp_path / "ceiling")
        r3.link_view(world["native"], tmp_path / "ceiling")
        config = setup_.GateConfig.load(REPO / "configs" / "rounds" / "memory-r3-setup-gates.json")
        empty = setup_.Exported([], "nothing")
        searches = {"openviking-b": lambda query: ""}
        result = stores_.sg_store(round_, ["ceiling", "gate-key"], config, tmp_path / "sg", False, searches)
        assert result["rows"]["ceiling"]["passed"], json.loads((tmp_path / "sg" / "ceiling.json").read_text())
        assert result["rows"]["gate-key"]["passed"]
        ceiling = json.loads((tmp_path / "sg" / "ceiling.json").read_text())
        assert ceiling["records"]["evidence_found"] == 3
        assert ceiling["oracle"]["hits"] == 3
        held = stores_.Held(empty)
        corpus = {r["id"]: r for r in map(json.loads, world["corpus"].read_text().splitlines())}
        plan = {k["id"]: k for k in json.loads((world["dev"] / "keys.json").read_text())}
        assert not stores_.record_coverage(held, corpus, plan, {})["ok"]

    def it_passes_an_unanswerable_only_set_on_volume_and_trap_records(world: dict[str, Path], tmp_path: Path):
        only = tmp_path / "unans"
        shutil.copytree(world["dev"], only)
        slots = json.loads((only / "keys.json").read_text())
        for slot in slots:
            slot |= {"type": "unanswerable", "evidence": [], "value_forms": []}
        (only / "keys.json").write_text(json.dumps(slots))
        (only / "key.json").write_text(
            json.dumps([{"question_id": s["id"], "answers": [], "sources": []} for s in slots])
        )
        dataset = r3.dataset_view(world["corpus"], only, tmp_path / "view")
        round_ = SimpleNamespace(dataset=dataset, size="1x", ceiling_root=lambda: tmp_path / "ceiling")
        r3.link_view(world["native"], tmp_path / "ceiling")
        config = setup_.GateConfig.load(REPO / "configs" / "rounds" / "memory-r3-setup-gates.json")
        result = stores_.sg_store(round_, ["ceiling"], config, tmp_path / "sg", True)
        assert result["rows"]["ceiling"]["passed"]
        assert result["rows"]["ceiling"]["gates"]["coverage"]["not_applicable"]

    def it_finds_a_sheet_by_its_cells_and_sets_a_textless_record_apart():
        sheet = "# Plan\n\n## Dates\n\n| Item | When |\n|---|---|\n| Book the hall | late August |\n"
        sheet += "| Order shirts | mid June |"
        corpus = {
            "s1": {"id": "s1", "text": sheet, "metadata": {"format": "xlsx"}},
            "c1": {"id": "c1", "text": "", "metadata": {"direction": "missed"}},
        }
        plan = {"q1": {"evidence": ["s1", "c1"]}}
        stored = "sheet1 row 2 book the hall b late august row 3 order shirts b mid june"
        found = stores_.record_coverage(stores_.Held(setup_.Exported([stored], "rows")), corpus, plan, {})
        assert found["ok"]
        assert found["no_text"] == ["c1"]
        assert found["evidence_found"] == 1

    def it_checks_a_key_written_as_a_spoken_date_an_amount_or_in_a_native_field():
        corpus = {
            "m1": {"id": "m1", "kind": "message", "text": "Pager pilot moves to Sat 3rd, see you there"},
            "m2": {"id": "m2", "kind": "mail", "text": "The cover budget is £12,550 for now."},
            "p1": {"id": "p1", "kind": "payment", "text": "CARD PAYMENT", "metadata": {"amount": "58.84"}},
            "c1": {"id": "c1", "kind": "message", "text": "Paid."},
        }
        plan = stores_.widened(
            {
                "q1": {"type": "single", "evidence": ["m1"], "value_forms": ["2026-01-03"]},
                "q2": {"type": "single", "evidence": ["m2"], "value_forms": ["12550"]},
                "q3": {"type": "single", "evidence": ["p1"], "value_forms": ["58.84"]},
                "q4": {"type": "single", "evidence": ["c1"], "value_forms": ["46.21"]},
            }
        )
        texts = {rid: setup_.normalise(stores_.readable(r)) for rid, r in corpus.items()}
        found = setup_.needles(plan, texts)
        assert [n.checkable for n in found] == [True, True, True, False]
        assert list(stores_.unchecked(found, plan, corpus).values()) == [1]
        store = setup_.Exported(["sat 3rd", "12,550", "58.84"], "rows")
        assert all(k["hit"] for k in setup_.coverage(found, store) if k["checkable"])

    def it_matches_a_mem0_store_per_unit_from_its_export(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        records = rivals.archive.load(dataset)
        memories = [
            {"memory": r3.context_text(r), "metadata": {"rid": stores_.unit_ids(records)[str(r["id"])]}}
            for r in records
        ]
        monkeypatch.setattr(stores_, "mem0_memories", lambda user, account, *_: memories)
        round_ = SimpleNamespace(dataset=dataset, size="1x", stores=tmp_path / "stores")
        (tmp_path / "stores" / "mem0-default").mkdir(parents=True)
        (tmp_path / "stores" / "mem0-default" / "build.json").write_text(json.dumps({"user": "u", "complete": True}))
        config = setup_.GateConfig.load(REPO / "configs" / "rounds" / "memory-r3-setup-gates.json")
        stores_.sg_store(round_, ["mem0-default"], config, tmp_path / "sg", False, user_of=lambda row: ("u", "a"))
        written = json.loads((tmp_path / "sg" / "mem0-default.json").read_text())
        assert "matched per evidence unit" in written["gates"]["coverage"]["detail"]
        assert written["gates"]["coverage"]["ok"]
        assert (tmp_path / "stores" / "mem0-default" / stores_.MEM0_EXPORT).exists()

    def it_reports_what_the_curated_bank_holds_without_its_sources(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        (tmp_path / "bank" / "memory-bank").mkdir(parents=True)
        (tmp_path / "bank" / "memory-bank" / "README.md").write_text("# Memory Bank\n")
        round_ = SimpleNamespace(
            dataset=dataset,
            size="1x",
            ceiling_root=lambda: tmp_path / "ceiling",
            bank_root=lambda: tmp_path / "bank",
        )
        r3.link_view(world["native"], tmp_path / "ceiling")
        config = setup_.GateConfig.load(REPO / "configs" / "rounds" / "memory-r3-setup-gates.json")
        stores_.sg_store(round_, ["memory-bank-src"], config, tmp_path / "sg", False)
        written = json.loads((tmp_path / "sg" / "memory-bank-src.json").read_text())
        assert written["bank_alone"]["stored"] == 0
        assert written["bank_alone"]["checkable"] > 0

    def it_keeps_totals_only_for_a_held_out_set(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        round_ = SimpleNamespace(dataset=dataset, size="1x", ceiling_root=lambda: tmp_path / "ceiling")
        r3.link_view(world["native"], tmp_path / "ceiling")
        config = setup_.GateConfig.load(REPO / "configs" / "rounds" / "memory-r3-setup-gates.json")
        stores_.sg_store(round_, ["ceiling"], config, tmp_path / "sg", True)
        written = json.loads((tmp_path / "sg" / "ceiling.json").read_text())
        assert "per_key" not in written
        assert "missing" not in written["records"]
        assert "queries" not in written["oracle"]


class FakeAgent:
    """Answers from the evidence for every row but gate-none, through one memory call in the transcript."""

    provider = "openai-codex"
    model = "fake"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def session(self, prompt: str, workspace: Path, trial: Path, tools: Any) -> Any:
        self.prompts.append(prompt)
        assert tools.env["TZ"] == "Europe/London"
        found = "Friday" if "boiler engineer" in prompt else "I did not find it."
        if "no memory" in prompt:
            found = "I did not find it."
        memory_r2_canary.write_state(
            trial / "hermes-home-after" / "state.db", [turn(["rg -i boiler archive/"], [RECORDS[1][3]])]
        )
        return SimpleNamespace(
            stdout=found,
            stderr="",
            transcript="",
            outcome=Outcome.COMPLETED,
            details={"exit": 0},
            seconds=1.0,
            usage=Usage(input_tokens=10),
        )

    def secrets(self) -> list[str]:
        return []


def fake_judge(sheets: list[dict[str, Any]], into: Path) -> dict[str, list[dict[str, Any]]]:
    verdicts = []
    for sheet in sheets:
        for answer in sheet["answers"]:
            right = sheet["key"].lower() in answer["text"].lower()
            verdicts.append(
                {
                    "question": sheet["question"],
                    "letter": answer["letter"],
                    "verdict": "correct" if right else "no_data",
                }
            )
    return {"claude": verdicts, "gpt": verdicts}


def describe_strict_seen():
    record = {
        "id": "3a9459f3a2",
        "timestamp": "2026-08-02T10:15:00Z",
        "text": "the intake moved to the new hall after the board agreed on tuesday",
        "metadata": {"filename": "Intake plan.docx"},
    }

    def it_ignores_values_and_dates_alone():
        texts = ["Row 6 at 20:23", "coverage 2026-07-28", "Fee: 186.08 GBP"]
        assert count_.evidence_seen_strict(texts, [1, 1, 1], [record]) is None

    def it_counts_the_record_named_or_quoted():
        assert count_.evidence_seen_strict(["x", "file:///d/Intake%20plan.docx"], [1, 1], [record]) == 2
        assert count_.evidence_seen_strict(["x", "see Intake plan.docx"], [1, 1], [record]) == 2
        assert count_.evidence_seen_strict(["at 2026-08-02 10:15 in"], [1], [record]) == 1
        quoted = ["the board agreed on tuesday, after the intake moved to the new hall"]
        assert count_.evidence_seen_strict(quoted, [1], [record]) == 1

    def it_ignores_a_run_or_minute_another_record_holds_too():
        template = {
            "id": "77b0c1d2e3",
            "timestamp": "2026-08-02T10:15:00Z",
            "text": "after the intake moved to the new",
        }
        other = {"id": "1f2e3d4c5b", "timestamp": "2026-01-01T09:00:00Z", "text": "board agreed on tuesday so"}
        shared = count_.Shared.of([record, template, other])
        texts = ["at 2026-08-02 10:15: after the intake moved to the new", "x"]
        assert count_.evidence_seen_strict(texts, [1, 1], [record], shared) is None
        quoted = [texts[0], "the new hall after the board agreed"]
        assert count_.evidence_seen_strict(quoted, [1, 1], [record], shared) == 2


def describe_oracle_names():
    long_text = " ".join(f"word{i}" for i in range(400))
    doc = {
        "id": "44a89c870d",
        "kind": "document",
        "text": long_text,
        "metadata": {"filename": "Renewal v0.2.pdf", "title": "Renewal"},
    }
    note = {"id": "3a9459f3a2", "kind": "note", "text": long_text, "metadata": {"title": "Half-term plans"}}
    plan = {
        "q1": {"evidence": ["44a89c870d"], "answer": "x"},
        "q2": {"evidence": ["3a9459f3a2"], "answer": "y"},
        "q3": {"evidence": ["0000000000"], "answer": "z"},
    }
    corpus = {
        "44a89c870d": doc,
        "3a9459f3a2": note,
        "0000000000": {
            "id": "0000000000",
            "kind": "document",
            "text": long_text,
            "metadata": {"filename": "Other.pdf", "title": "Renewal"},
        },
    }

    def it_counts_an_output_that_names_the_record_by_file_name_or_note_title():
        output = (
            '{"items": [{"url": "file:///native/documents/Renewal%20v0.2.pdf", "excerpt": "word9 word10"},'
            ' {"kind": "note", "title": "Half-term plans"}]}'
        )
        checked = stores_.oracle(lambda _q: output, plan, corpus, "seed")
        assert {r["question"]: r["hit"] for r in checked["queries"]} == {"q1": True, "q2": True, "q3": False}

    def it_does_not_count_a_shared_document_title_or_a_short_name():
        assert not stores_.names_record("Renewal", [corpus["0000000000"]])
        assert stores_.record_names({"id": "abc", "kind": "note", "metadata": {"title": "Easter"}}) == []


class GatewayDownAgent(FakeAgent):
    """The gateway never starts for any question but the boiler one: no reply, outcome error."""

    def session(self, prompt: str, workspace: Path, trial: Path, tools: Any) -> Any:
        reply = super().session(prompt, workspace, trial, tools)
        if "boiler engineer" in prompt:
            return reply
        return SimpleNamespace(**{**vars(reply), "stdout": "", "outcome": Outcome.ERROR, "details": {"exit": 1}})


def describe_dry_stage():
    def it_lists_an_invalid_session_apart_and_leaves_it_out_of_every_score(world: dict[str, Path]):
        round_py = round_script()
        r3.link_view(world["native"], r3.STORES / "1x" / "ceiling" / "archive")
        args = round_py.argparse.Namespace(
            size="1x", set="dev", pilot=False, rows="ceiling", questions="k1,k4", name="gateway"
        )
        assert round_py.stage(args, GatewayDownAgent(), fake_judge) == 0
        folder = r3.RUNS / "1x" / "dev" / "gateway"
        tables = json.loads((folder / "tables.json").read_text())
        assert tables["invalid"] == ["ceiling|k4"]
        assert tables["scored"] == {"ceiling|k1": True}
        assert "ceiling" not in json.loads((folder / "blind-map.json").read_text())["k4"].values()
        assert tables["splits"]["ceiling"]["answerable"] == {"n": 1, "right": 1}
        assert tables["splits"]["ceiling"]["unanswerable"]["n"] == 0
        assert tables["intervals"]["all"]["rows"]["ceiling"]["n"] == 1
        assert tables["intervals"]["all"]["rows"]["ceiling"]["right"] == 1
        assert tables["stage_table"]["ceiling"]["answerable"] == 1

    def it_does_not_ask_a_question_the_key_line_dropped(world: dict[str, Path]):
        round_py = round_script()
        r3.link_view(world["native"], r3.STORES / "1x" / "ceiling" / "archive")
        dev = r3.DATA / "questions" / "dev"
        for name in ("key", "keys"):
            entries = json.loads((dev / f"{name}.json").read_text())
            field = "question_id" if name == "key" else "id"
            (dev / f"{name}-reviewed.json").write_text(json.dumps([e for e in entries if e[field] != "k4"]))
        agent = FakeAgent()
        args = round_py.argparse.Namespace(
            size="1x", set="dev", pilot=False, rows="ceiling", questions="k1,k4", name="reviewed", keys="reviewed"
        )
        assert round_py.stage(args, agent, fake_judge) == 0
        assert len(agent.prompts) == 1

    def it_runs_a_pilot_with_the_as_of_line_and_writes_its_tables(
        world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
    ):
        round_py = round_script()
        r3.link_view(world["native"], r3.STORES / "1x" / "ceiling" / "archive")
        agent = FakeAgent()
        args = round_py.argparse.Namespace(
            size="1x",
            set="dev",
            pilot=False,
            rows="ceiling,gate-key,gate-none,trivial-idk",
            questions="k1,k4",
            name="pilot",
        )
        quick = round_py.argparse.Namespace(**{**vars(args), "name": "quick", "no_judge": True, "mode": "quick"})
        assert round_py.stage(quick, agent, lambda *_: pytest.fail("judged")) == 0
        assert all("\n\nYou can make at most 5 memory tool calls.\n\n" in p for p in agent.prompts)
        assert len(agent.prompts) == 6
        quick_round = round_py.round_of(quick, agent)
        assert quick_round.stop == 5
        assert quick_round.SHIM_DIR != r3.R3Round.SHIM_DIR
        assert "HARD_STOP = 5" in (quick_round.SHIM_DIR / "rg").read_text()
        assert "limit is reached (5)" in (quick_round.SHIM_DIR / "rg").read_text()
        assert r3.prompt_hash(True) != r3.prompt_hash()
        agent.prompts.clear()
        judged_with: list[bool] = []

        def value_judge(sheets: list[dict[str, Any]], into: Path, value_only: bool = False) -> Any:
            judged_with.append(value_only)
            return fake_judge(sheets, into)

        monkeypatch.setattr(round_py.judge3, "judge_all", value_judge)
        plain = round_py.argparse.Namespace(**{**vars(args), "name": "b", "prompt": "b", "judge_mode": "value"})
        assert round_py.stage(plain, agent) == 0
        assert judged_with == [True]
        assert all("name the source" not in p and "You can make" not in p for p in agent.prompts)
        assert json.loads((r3.RUNS / "1x" / "dev" / "b" / "tables.json").read_text())["mode"]["judge"] == "value"
        assert round_py.judge3.frozen_text(round_py.judge3.VALUE_TEXT, key="text_value_sha256")
        assert "the value only: a missing or wrong source never changes" in round_py.judge3.VALUE_TEXT.read_text()
        monkeypatch.setenv("WCATBENCH_R3_WCAT_STORE", str(world["corpus"].parent / "shipped"))
        assert round_py.round_of(plain, agent).wcat_root == world["corpus"].parent / "shipped"
        monkeypatch.delenv("WCATBENCH_R3_WCAT_STORE")
        agent.prompts.clear()
        unjudged = round_py.argparse.Namespace(**{**vars(args), "name": "unjudged", "no_judge": True})
        assert round_py.stage(unjudged, agent, lambda *_: pytest.fail("judged under --no-judge")) == 0
        assert not (r3.RUNS / "1x" / "dev" / "unjudged" / "sheets.json").exists()
        agent.prompts.clear()
        assert round_py.stage(args, agent, fake_judge) == 0
        folder = r3.RUNS / "1x" / "dev" / "pilot"
        tables = json.loads((folder / "tables.json").read_text())
        assert all(p.startswith(r3.AS_OF) for p in agent.prompts)
        assert not any(r3.QUICK_LINE in p for p in agent.prompts)
        assert "HARD_STOP = 30" in (r3.R3Round.SHIM_DIR / "rg").read_text()
        assert tables["mode"]["stop"] == 30
        # trivial-idk runs no session; every sheet carries two planted wrong answers.
        assert len(agent.prompts) == 6
        assert tables["splits"]["trivial-idk"]["answerable"] == {"n": 1, "right": 0}
        assert tables["planted"]["claude"] == {"n": 4, "passed": 4}
        assert "load_start_1m" in tables["metrics"]["rows"]["ceiling"]
        assert tables["width"] == {"workers": 5, "backoffs": []}
        monkeypatch.setenv("WCATBENCH_R3_WORKERS", "8")
        assert round_py.round_of(args, agent).workers == 8
        mapping = json.loads((folder / "blind-map.json").read_text())
        assert {r for letters in mapping.values() for r in letters.values()} >= {"planted-1", "planted-2"}
        assert set(tables["by_overlap"]["ceiling"]) == set(report3.OVERLAP_BUCKETS)
        assert tables["splits"]["ceiling"]["answerable"] == {"n": 1, "right": 1}
        assert tables["splits"]["ceiling"]["unanswerable"]["n"] == 1
        assert tables["splits"]["ceiling"]["evidence_seen_by_call_5"] == 1
        pilot = json.loads((folder / "pilot.json").read_text())
        assert pilot["rows"]["ceiling"]["passed"], pilot["rows"]["ceiling"]
        trial = folder / "sessions" / "trials" / "ceiling" / "k1"
        assert (trial / "transcript.db.gz").exists()
        assert not (trial / "hermes-home-after").exists()
        result = json.loads((trial / "result.json").read_text())
        assert result["r3"]["evidence_seen_at"] == 1
        assert result["prompt_version"] == r3.PROMPT_VERSION
        preflight = json.loads((folder / "stage-preflight.json").read_text())
        assert preflight["judge_text_sha256"]
        assert preflight["corpus_md5"] == hashlib.md5(world["corpus"].read_bytes(), usedforsecurity=False).hexdigest()
        assert set(preflight["prompt_sha256"]) == {"ceiling", "gate-key", "gate-none"}

    def it_refuses_prompt_drift_and_records_local_tool_versions(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        round_py = round_script()
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "preflight-view")
        round_ = SimpleNamespace(
            dataset=dataset,
            prompt=lambda row, question: f"fixed\n{row.name}\n{question}\n{'drift' if row.name == 'gate-key' else ''}",
            tool_sentence=lambda row: row.name,
        )
        monkeypatch.setattr(round_py.judge3, "frozen_text", lambda: "judge-sha")
        with pytest.raises(PermanentError, match="outside their tool line"):
            round_py.stage_preflight(round_, ["ceiling", "gate-key"], ["k1"], FakeAgent())
        round_.prompt = lambda row, question: f"fixed\n{round_.tool_sentence(row)}\n{question}"
        found = round_py.stage_preflight(round_, ["ceiling", "gate-key"], ["k1"], FakeAgent())
        assert list(found["tool_versions"]) == ["ceiling"]
        assert found["tool_versions"]["ceiling"].endswith("Python 3.14.2")
        assert found["tool_versions"]["ceiling"].startswith("ripgrep")
        round_.bank_root = lambda: tmp_path
        (tmp_path / "AGENTS.md").write_text("guide")
        bank = round_py.stage_preflight(round_, ["memory-bank-src"], ["k1"], FakeAgent())
        assert "AGENTS.md sha256" in bank["tool_versions"]["memory-bank-src"]
        assert found["judge_text_sha256"] == "judge-sha"

    def it_runs_a_tools_first_time_setup_in_the_same_throwaway_home_before_its_version(tmp_path: Path):
        round_py = round_script()
        tool = tmp_path / "ov"
        tool.write_text(
            '#!/bin/sh\nif [ "$1" = language ]; then echo "$2" > "$HOME/lang"; exit 0; fi\n'
            '[ -f "$HOME/lang" ] || { echo "needs a display language" >&2; exit 2; }\necho "ov 0.5.6"\n'
        )
        tool.chmod(0o755)
        with pytest.raises(PermanentError, match="needs a display language"):
            round_py.local_tool_version(tool)
        assert round_py.local_tool_version(tool, first=("language", "en")) == "ov 0.5.6"

    def it_checks_wcat_s_version_inside_the_session_jail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        round_py = round_script()
        ran: list[list[str]] = []

        def jail(home: Path, row: Any = None) -> Any:
            return SimpleNamespace(command=lambda argv: ran.append(argv) or ["sh", "-c", f"echo '{reply['out']}'"])

        pins = {"wcat-b": r3.WCAT_VERSION, "wcat-b-new": "3.10.40"}
        reply = {"out": f"wcat 3.2.8 (@wirecat/cli-base, run by wcat-wirecat {r3.WCAT_VERSION})"}
        round_ = SimpleNamespace(wcat_jail=jail, wcat_setup=lambda row: SimpleNamespace(version=pins[row.name]))
        assert r3.WCAT_VERSION in round_py.session_wcat_version(round_)
        assert ran == [[f"{round_py.r2.LAUNCHER_INSIDE}/wcat", "--version"]]
        with pytest.raises(PermanentError, match=r"wcat-b-new: .*pin 3\.10\.40"):
            round_py.session_wcat_version(round_, "wcat-b-new")
        reply["out"] = "wcat 3.2.8 (@wirecat/cli-base, run by wcat-wirecat 3.10.24)"
        with pytest.raises(PermanentError, match="session jail"):
            round_py.session_wcat_version(round_)

    def it_labels_a_main_build_by_its_pinned_commits(tmp_path: Path):
        setup = r3.WcatSetup("3.10.32", tmp_path, tmp_path / "bin", tmp_path / "store", tmp_path / "home")
        assert setup.label == "wcat 3.10.32"
        (tmp_path / "pins.json").write_text(json.dumps({"label": "wcat main 269beff4eb + cli-core 325c136f97"}))
        assert setup.label == "wcat main 269beff4eb + cli-core 325c136f97"

    def it_blocks_a_stage_over_the_pilot_size_without_a_reviewed_pilot(world: dict[str, Path]):
        round_py = round_script()
        r3.link_view(world["native"], r3.STORES / "1x" / "ceiling" / "archive")
        args = round_py.argparse.Namespace(
            size="1x", set="dev", pilot=False, rows="ceiling", questions="k1,k2,k3", name="full"
        )
        assert round_py.stage(args, FakeAgent(), fake_judge) == 2
        assert "SG-pilot" in (r3.RUNS / "1x" / "dev" / "full" / "BLOCKED.md").read_text()


def describe_scoring():
    def it_builds_the_stage_table_from_the_store_gate_the_transcripts_and_the_verdicts():
        results = [
            {"row": "a", "question": "q1", "r3": {"evidence_seen_at": 2}},
            {"row": "a", "question": "q2", "r3": {"evidence_seen_at": None}},
            {"row": "a", "question": "q3", "r3": {"evidence_seen_at": 7}},
            {"row": "a", "question": "q4", "r3": {"evidence_seen_at": 1}},
        ]
        scored = {("a", "q1"): True, ("a", "q2"): True, ("a", "q3"): False, ("a", "q4"): True}
        listing = {
            "q1": {"value": True, "records": True, "in_store": True},
            "q2": {"value": None, "records": True, "in_store": True},
            "q3": {"value": False, "records": True, "in_store": False},
        }
        stored = {"rows": {}, "per_question": {"a": listing}}
        table = report3.stage_table(results, scored, {"q1", "q2", "q3"}, ["a"], stored)["a"]
        assert table == {
            "answerable": 3,
            "in_store": 2,
            "in_store_by_records": 1,
            "in_store_seen": 1,
            "in_store_seen_right": 1,
            "off_path": {"seen_not_in_store": 1, "right_not_in_store": 0, "right_not_seen": 1},
        }

    def it_lists_per_question_whether_the_value_or_else_its_records_are_in_the_store():
        plan = {
            "q1": {"type": "single", "evidence": ["r1"]},
            "q2": {"type": "single", "evidence": ["r2"]},
            "q3": {"type": "single", "evidence": ["r3"]},
            "q4": {"type": "unanswerable"},
        }
        per_key = [
            {"id": "q1", "checkable": True, "hit": True},
            {"id": "q2", "checkable": False, "hit": False},
            {"id": "q3", "checkable": True, "hit": False},
        ]
        out = stores_.in_store(plan, per_key, {"missing": ["r3"]}, read=True)
        assert out == {
            "q1": {"value": True, "records": True, "in_store": True},
            "q2": {"value": None, "records": True, "in_store": True},
            "q3": {"value": False, "records": False, "in_store": False},
        }

    def it_pools_judged_stages_into_one_table():
        def table(qs: list[str], right: dict[str, bool]) -> dict[str, Any]:
            return {
                "questions": qs,
                "answerable": qs,
                "scored": {f"a|{q}": right[q] for q in qs},
                "splits": {"a": {"answerable": {"n": len(qs), "right": sum(right.values())}}},
                "stage_table": {"a": {"answerable": len(qs), "off_path": {"right_not_seen": 1}}},
                "planted": {"claude": {"n": 2, "passed": 2}},
                "judge_splits": 1,
            }

        first = table(["q1", "q2"], {"q1": True, "q2": False})
        second = table(["q3"], {"q3": True})
        results = [{"row": "a", "question": q, "seconds": 10} for q in ("q1", "q2", "q3")]
        out = report3.pooled([first, second], [results[:2], results[2:]], ["s1", "s2"])
        assert out["intervals"]["answerable"]["rows"]["a"]["right"] == 2
        assert out["intervals"]["answerable"]["rows"]["a"]["n"] == 3
        assert out["splits"]["a"]["answerable"] == {"n": 3, "right": 2}
        assert out["stage_table"]["a"] == {"answerable": 3, "off_path": {"right_not_seen": 2}}
        assert out["planted"] == {"claude": {"n": 4, "passed": 4}}
        assert out["judge_splits"] == 2
        assert out["metrics"]["rows"]["a"]["wall_seconds"]["median"] == 10
        with pytest.raises(ValueError, match="owns no session"):
            report3.pooled([first, first], [results[:2], results[:2]], ["s1", "s1"])

    def it_keeps_each_sessions_first_verdict_and_reports_the_rejudge_as_stability():
        first = {
            "questions": ["q1", "q2"],
            "answerable": ["q1", "q2"],
            "scored": {"a|q1": True, "a|q2": False},
            "splits": {"a": {"answerable": {"n": 2, "right": 1}}},
        }
        joint = {
            "questions": ["q1", "q2"],
            "answerable": ["q1", "q2"],
            "scored": {"a|q1": False, "a|q2": False, "b|q1": True, "b|q2": True},
            "splits": {"a": {"answerable": {"n": 2, "right": 0}}, "b": {"answerable": {"n": 2, "right": 2}}},
        }
        sessions = [{"row": r, "question": q, "seconds": 5} for r in ("a", "b") for q in ("q1", "q2")]
        out = report3.pooled([first, joint], [sessions[:2], sessions], ["first", "joint"])
        assert out["intervals"]["answerable"]["rows"]["a"]["right"] == 1
        assert out["intervals"]["answerable"]["rows"]["b"]["right"] == 2
        assert out["splits"]["a"]["answerable"] == {"n": 2, "right": 1}
        assert out["judge_stability"] == {"a": {"sessions": 2, "changed": 1, "share_changed": 0.5}}
        assert [s["owns"] for s in out["pooled_from"]] == [["a"], ["b"]]
        assert len(out["metrics"]["sessions"]["a"]) == 2

    def it_reports_wilson_intervals_and_a_paired_bootstrap_difference():
        scored = {("a", f"q{i}"): i < 6 for i in range(10)} | {("b", f"q{i}"): i < 3 or i == 9 for i in range(10)}
        out = report3.intervals(scored, [f"q{i}" for i in range(10)], ["a", "b"], resamples=2000)
        assert out["rows"]["a"]["share"] == 0.6
        low, high = out["rows"]["a"]["wilson_95"]
        assert 0.31 < low < 0.32
        assert 0.83 < high < 0.84
        pair = out["pairs"]["a - b"]
        assert pair["difference"] == 0.2
        assert pair["only_a_right"] == 3
        assert pair["only_b_right"] == 1
        assert pair["bootstrap_95"][0] < 0.2 < pair["bootstrap_95"][1]
        assert report3.intervals(scored, [f"q{i}" for i in range(10)], ["a", "b"], resamples=2000) == out

    def it_reports_per_session_metrics_with_row_mean_and_median():
        def session(question: str, seconds: float, memory: int) -> dict[str, Any]:
            return {
                "row": "ceiling",
                "question": question,
                "seconds": seconds,
                "r3": {"counted": memory},
                "usage": {"input_tokens": 100, "cache_read_tokens": 60, "output_tokens": 10},
                "per_call": [
                    {"memory": 1, "chars": 500, "seconds": 0.5},
                    {"memory": 0, "orientation": 1, "chars": 900, "seconds": 9.0},
                ],
            }

        loaded = {**session("q2", 80.0, 11), "load": {"start": [12.0, 9.0, 8.0], "end": [14.0, 10.0, 8.0]}}
        results = [session("q1", 40.0, 3), loaded, {**session("q1", 1.0, 1), "row": "gate-none"}]
        out = report3.session_metrics(results, ["ceiling"])
        assert out["sessions"]["ceiling"]["q2"]["load_start_1m"] == 12.0
        assert "load_start_1m" not in out["rows"]["ceiling"]
        both = report3.session_metrics([{**session("q1", 40.0, 3), "load": loaded["load"]}, loaded], ["ceiling"])
        assert both["rows"]["ceiling"]["load_end_1m"] == {"mean": 14.0, "median": 14.0}
        assert set(out["rows"]) == {"ceiling"}
        assert out["rows"]["ceiling"]["wall_seconds"] == {"mean": 60.0, "median": 60.0}
        assert out["sessions"]["ceiling"]["q2"]["memory_calls"] == 11
        assert out["sessions"]["ceiling"]["q1"]["tool_calls"] == 2
        assert out["sessions"]["ceiling"]["q1"]["memory_chars"] == 500
        assert out["sessions"]["ceiling"]["q1"]["memory_seconds"] == 0.5
        assert out["sessions"]["ceiling"]["q1"]["cached_input_tokens"] == 60

    def it_needs_two_of_three_runs_but_one_of_one():
        right = {
            "claude": {("wcat-b", "k1"): {"verdict": "correct"}},
            "gpt": {("wcat-b", "k1"): {"verdict": "correct"}},
        }
        wrong = {"claude": {("wcat-b", "k1"): {"verdict": "wrong"}}, "gpt": {("wcat-b", "k1"): {"verdict": "wrong"}}}
        assert report3.outcomes([right])[("wcat-b", "k1")]
        assert not report3.outcomes([right, wrong, wrong])[("wcat-b", "k1")]
        assert report3.outcomes([right, wrong, right])[("wcat-b", "k1")]


def describe_judges():
    def it_sends_round_3s_frozen_judge_text_to_both_judges(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        from wcatbench.pipeline import memory_r2_judge
        from wcatbench.pipeline import memory_r3_judge as judge3

        monkeypatch.setattr(memory_r2_judge, "EMPTY_ROOT", tmp_path / "empty")
        texts: list[str] = []

        def run(argv: list[str], **given: Any) -> Any:
            if "-o" in argv:
                texts.append(str(given["input"]))
                Path(argv[argv.index("-o") + 1]).write_text('{"question": "k1", "verdicts": []}')
                return SimpleNamespace(stdout='{"type": "turn.completed", "usage": {}}\n', stderr="", returncode=0)
            texts.append(argv[argv.index("--system-prompt") + 1])
            models.append(argv[argv.index("--model") + 1])
            reply = {"result": '{"question": "k1", "verdicts": []}', "usage": {}}
            return SimpleNamespace(stdout=json.dumps(reply), stderr="", returncode=0)

        models: list[str] = []
        monkeypatch.setattr(memory_r2_judge.subprocess, "run", run)
        judge3.judge_all([{"question": "k1", "answers": []}], tmp_path / "verdicts")
        frozen = judge3.JUDGE_TEXT.read_text()
        assert len(texts) == 2
        assert all(t.startswith(frozen) for t in texts)
        assert models == ["haiku"]
        # A judge text changed after the freeze refuses to run.
        changed = tmp_path / "judge.md"
        changed.write_text(frozen + "\nOne more rule.\n")
        with pytest.raises(PermanentError, match="froze"):
            judge3.frozen_text(changed)


class FakeCli:
    """`wcat-wirecat --wcat-dispatch …` as the build runs it: an import reports its count, embedding is done at once."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_: Any) -> Any:
        args = argv[argv.index("--wcat-dispatch") + 1 : -1]
        self.calls.append(args)
        if args[:1] == ["sync"] or "embed" in args:
            reply: dict[str, Any] = {"item": {"left": 0}}
        elif args[:2] == ["models", "download"]:
            reply = {"item": {"model": args[2]}}
        else:
            reply = {"item": {"imported": 1}}
        return SimpleNamespace(stdout=json.dumps(reply), stderr="", returncode=0)


def describe_wcat_build():
    def it_runs_every_import_in_order_then_embeds_and_rebuilds_a_crashed_store_only_fresh(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        fake = FakeCli()
        monkeypatch.setattr(stores_.subprocess, "run", fake)
        engines = tmp_path / "engines" / "unpdf"
        engines.mkdir(parents=True)
        build = stores_.R3WcatBuild(
            tmp_path / "store", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node", engines.parent
        )
        corpus = {"corpus": "/final/corpus.jsonl", "md5": "0" * 32, "sha256": "1" * 64}
        built = build.build(world["native"], corpus)
        assert fake.calls[0] == ["models", "download", "embeddinggemma"]
        assert fake.calls[1] == ["files", "folders", "add", "/native/notes/vault", "--format", "obsidian"]
        assert ["slk", "work", "store", "import", "/native/slack/work/seed.json"] in fake.calls
        assert fake.calls[-2:] == [["slk", "work", "conversations", "rebuild"], ["sync", "--timeout", "30m"]]
        assert built["entries"] == 4
        assert built["records_expected"] == 8
        assert built["corpus"] == corpus
        assert built["settings"]["embedding_model"] == "embeddinggemma"
        assert (tmp_path / "store" / "home" / ".local/share/WireCat/engines/unpdf").is_dir()
        assert (tmp_path / "store" / "status.csv").read_text().count(",done,") == 4
        (tmp_path / "store" / "built.json").unlink()
        fake.calls.clear()
        with pytest.raises(stores_.PermanentError, match="partly built"):
            build.build(world["native"])
        assert not fake.calls
        build.build(world["native"], fresh=True)
        assert len([c for c in fake.calls if "import" in c or "folders" in c]) == 3

    def it_runs_a_rebuild_again_after_the_cli_timed_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        replies = [(9, {"error": {"code": "timeout", "reason": "command.timed-out"}}), (0, {"item": {"built": []}})]
        calls: list[list[str]] = []

        def run(argv: list[str], **_: Any) -> Any:
            args = argv[argv.index("--wcat-dispatch") + 1 : -1]
            calls.append(args)
            code, reply = replies.pop(0) if "rebuild" in args else (0, {"item": {"left": 0}})
            return SimpleNamespace(stdout=json.dumps(reply), stderr="", returncode=code)

        monkeypatch.setattr(stores_.subprocess, "run", run)
        build = stores_.R3WcatBuild(tmp_path / "store", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node")
        steps = build.embed(tmp_path, [{"command": ["slk", "store", "import"], "profile": "work"}])
        assert steps[0]["step"] == "slk work conversations rebuild"
        assert steps[0]["runs"] == 2
        assert calls.count(["slk", "work", "conversations", "rebuild"]) == 2

    def it_runs_a_rebuild_again_while_its_reply_says_messages_are_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        # slk 0.8.4 on wcat-b-fixed: exit 0 and meta.complete true, with only messages.left showing the work left.
        def reply(built: list[str], left: list[str], messages_left: int) -> dict[str, Any]:
            item = {"built": built, "left": left, "messages": {"embedded": 1, "left": messages_left}}
            return {"item": item, "meta": {"complete": True}}

        replies = [reply(["D1", "D2"], [], 944), reply(["D3"], ["D4"], 0), reply([], [], 0)]
        calls: list[list[str]] = []

        def run(argv: list[str], **_: Any) -> Any:
            args = argv[argv.index("--wcat-dispatch") + 1 : -1]
            calls.append(args)
            out = replies.pop(0) if "rebuild" in args else {"item": {"left": 0}}
            return SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)

        monkeypatch.setattr(stores_.subprocess, "run", run)
        build = stores_.R3WcatBuild(tmp_path / "store", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node")
        steps = build.embed(tmp_path, [{"command": ["slk", "store", "import"], "profile": "work"}])
        assert steps[0]["runs"] == 3
        assert calls.count(["slk", "work", "conversations", "rebuild"]) == 3
        assert not replies

    def it_keeps_a_rebuild_that_finished_with_handles_left_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        lingering = "tg: finished, but PipeWrap, Immediate stayed open — exiting anyway"

        def run(argv: list[str], **_: Any) -> Any:
            args = argv[argv.index("--wcat-dispatch") + 1 : -1]
            code, reply = (9, {"error": lingering}) if "rebuild" in args else (0, {"item": {"left": 0}})
            return SimpleNamespace(stdout=json.dumps(reply), stderr="", returncode=code)

        monkeypatch.setattr(stores_.subprocess, "run", run)
        build = stores_.R3WcatBuild(tmp_path / "store", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node")
        steps = build.embed(tmp_path, [{"command": ["tg", "import"], "profile": "tg"}])
        assert steps[0]["known"] == lingering

    def it_stops_on_a_failed_import(world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        def failing(argv: list[str], **_: Any) -> Any:
            if "records" in argv:
                return SimpleNamespace(stdout="", stderr="no such template", returncode=2)
            return FakeCli()(argv)

        monkeypatch.setattr(stores_.subprocess, "run", failing)
        build = stores_.R3WcatBuild(tmp_path / "store", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node")
        with pytest.raises(stores_.PermanentError, match="no such template"):
            build.build(world["native"])
        assert ",failed," in (tmp_path / "store" / "status.csv").read_text()
        monkeypatch.setattr(stores_.subprocess, "run", FakeCli())
        with pytest.raises(stores_.PermanentError, match="--fresh"):
            build.build(world["native"])
        assert build.build(world["native"], fresh=True)
        assert ",failed," not in (tmp_path / "store" / "status.csv").read_text()

    def it_keeps_a_notes_tag_review_exit_as_a_finding_and_nothing_else(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        def tagged(reasons: list[str]) -> Any:
            def run(argv: list[str], **_: Any) -> Any:
                if "folders" in argv:
                    item = {"imported": 3, "failed": [{"reason_id": r} for r in reasons]}
                    return SimpleNamespace(stdout=json.dumps({"item": item}), stderr="", returncode=1)
                return FakeCli()(argv)

            return run

        monkeypatch.setattr(stores_.subprocess, "run", tagged(["tag-review.required"]))
        build = stores_.R3WcatBuild(tmp_path / "store", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node")
        built = build.build(world["native"])
        assert list(built["findings"]) == ["notes-tag-review"]
        assert len(built["findings"]["notes-tag-review"]["steps"]) == 1
        monkeypatch.setattr(stores_.subprocess, "run", tagged(["tag-review.required", "parse.failed"]))
        other = stores_.R3WcatBuild(tmp_path / "other", tmp_path / "wcat", tmp_path / "bin", tmp_path / "node")
        with pytest.raises(stores_.PermanentError):
            other.build(world["native"])


def describe_oracle_search():
    def it_gives_the_search_its_own_time_limit_and_logs_a_failed_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        commands: list[list[str]] = []

        def timed_out(command: list[str], **_: Any) -> SimpleNamespace:
            commands.append(command)
            return SimpleNamespace(stdout="", stderr='{"error":{"reason":"command.timed-out"}}', returncode=9)

        monkeypatch.setattr(stores_.subprocess, "run", timed_out)
        logged: list[str] = []
        monkeypatch.setattr(stores_.logger, "info", lambda text, *args: logged.append(text.format(*args)))
        jail = SimpleNamespace(command=lambda argv: argv)
        round_ = SimpleNamespace(wcat_home=lambda row: tmp_path, wcat_jail=lambda home, row: jail)
        out = stores_.wcat_search(round_, SimpleNamespace(name="wcat-b-pilot4"))("hosting failover test")
        assert out == ""
        assert commands[0][-2:] == ["--timeout", "5m"]
        assert "wcat-b-pilot4: exit 9" in logged[0]
        assert "command.timed-out" in logged[0]


def describe_store_reading():
    def it_reads_office_files_mail_zips_and_transcripts_as_text(tmp_path: Path):
        docx = tmp_path / "Budget v2.docx"
        with zipfile.ZipFile(docx, "w") as zipped:
            zipped.writestr(
                "word/document.xml", "<w:document><w:t>Budget &amp; plan</w:t><w:t>for Q1</w:t></w:document>"
            )
        assert stores_.file_items(docx) == ["Budget & plan for Q1"]
        vtt = tmp_path / "call.vtt"
        vtt.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nRuth: the valve is late\n")
        assert "00:00" not in stores_.file_items(vtt)[0]
        numbered = tmp_path / "numbered.vtt"
        numbered.write_text(
            "WEBVTT\n\n1\n00:00:01.000 --> 00:00:04.000\nRuth: the valve is late\n\n"
            "2\n00:00:05.000 --> 00:00:08.000\nTom: and the pump came early\n"
        )
        haystack = stores_.words(stores_.file_items(numbered)[0])
        assert stores_.record_found("Ruth: the valve is late\nTom: and the pump came early", haystack)
        ics = tmp_path / "work.ics"
        ics.write_text("BEGIN:VEVENT\r\nSUMMARY:Boiler\r\n  visit\\, Friday\r\nEND:VEVENT\r\n")
        assert "Boiler visit, Friday" in stores_.file_items(ics)[0]
        box = mailbox.mbox(str(tmp_path / "all.mbox"))
        message = email.message.EmailMessage()
        message["From"], message["Subject"] = "ruth@example.com", "Valve"
        message.set_content("<p>The valve <b>arrived</b></p>", subtype="html")
        box.add(message)
        box.close()
        assert "The valve  arrived" in stores_.file_items(tmp_path / "all.mbox")[0]
        with zipfile.ZipFile(tmp_path / "export.zip", "w") as zipped:
            zipped.writestr("a/1.json", '{"text": "hello"}')
            zipped.writestr("b/", "")
        assert stores_.file_items(tmp_path / "export.zip") == ['{"text": "hello"}']
        (tmp_path / "blob.bin").write_bytes(b"\0\1\2")
        assert stores_.file_items(tmp_path / "blob.bin") == []

    def it_finds_mem0_units_by_the_add_they_came_from():
        held = stores_.Held(setup_.Exported(["a memory"], "list"), {"u1"})
        corpus = {"r1": {"text": "x"}, "r2": {"text": "y"}}
        plan = {"k1": {"evidence": ["r1"], "traps": ["r2"]}}
        found = stores_.record_coverage(held, corpus, plan, {"r1": "u1", "r2": "u2"})
        assert (found["evidence_found"], found["traps_found"], found["ok"]) == (1, 0, False)
        assert stores_.rids('[{"rid": "u1"}, {"rid": ""}]') == {"u1"}
        assert stores_.rids("not json") == set()

    def it_exports_mem0_in_one_page_windows_and_fails_when_ids_and_count_differ():
        from datetime import UTC, datetime, timedelta

        # 2,400 memories, 20 per add, every add stamped with its unit's date over the two-year archive.
        start = datetime(2024, 12, 1, 9, tzinfo=UTC)
        memories = [
            {"id": f"m{n}", "created_at": (start + timedelta(hours=6 * (n // 20))).isoformat()} for n in range(2400)
        ]
        calls: list[int] = []

        def request(page: int, body: dict[str, Any]) -> dict[str, Any]:
            calls.append(page)
            when = [f["created_at"] for f in body["filters"]["AND"] if "created_at" in f]
            inside = [
                m
                for m in memories
                if not when or when[0]["gte"] <= datetime.fromisoformat(m["created_at"]).isoformat() < when[0]["lt"]
            ]
            start = (page - 1) * stores_.MEM0_PAGE
            return {
                "count": len(inside),
                "results": inside[start : start + stores_.MEM0_PAGE],
                "next": start + stores_.MEM0_PAGE < len(inside),
            }

        assert len(stores_.windowed(request, "u")) == 2400
        # The retrieval cost of one SG-store export (round config mem0_budget.reads_1x).
        assert len(calls) <= 120, len(calls)

        def short(page: int, body: dict[str, Any]) -> dict[str, Any]:
            return request(page, body) | ({"count": 2401} if len(body["filters"]["AND"]) == 1 else {})

        with pytest.raises(stores_.PermanentError, match="2400 distinct memories, Mem0 counts 2401"):
            stores_.windowed(short, "u")
        stats: dict[str, Any] = {}
        assert len(stores_.windowed(short, "u", accept_missing=1, stats=stats)) == 2400
        assert stats["mem0_count"] == 2401
        assert stats["distinct"] == 2400
        assert 0 < stats["retrievals"] <= 121


def describe_rivals():
    def it_checks_each_small_store_record_against_the_text_and_fields_it_was_given():
        item = record("p1", "Bank", "CARD PAYMENT", "payment") | {
            "timestamp": "2026-03-02T09:00:00+00:00",
            "metadata": {"counterparty": "Dunmore Parts", "amount": "58.84", "currency": "GBP", "direction": "out"},
        }
        checked = r3.store_check([item], [r3.context_text(item)])
        assert checked["records_given"] == checked["records_found"] == 1
        assert not checked["records"][0]["missing"]
        assert not r3.store_check([item], ["CARD PAYMENT"])["records"][0]["found"]

    def it_checks_small_store_values_without_requiring_the_harness_rendering():
        payment = record("payment", "Bank", "Fernley paid the rent from the household account.", "payment") | {
            "timestamp": "2024-12-10T09:00:00+00:00",
            "metadata": {
                "amount": "1450.00",
                "currency": "GBP",
                "counterparty": "Fernley & Co Lettings",
                "reference": "RENT-12",
            },
        }
        event = record("event", "Calendar", "The team will discuss the budget before the meeting.", "calendar") | {
            "timestamp": "2024-12-10T10:00:00+00:00",
            "metadata": {
                "title": "Budget review",
                "location": "Meeting Room",
                "attendees": ["Ada Lovelace"],
                "duration_min": 30,
                "status": "CONFIRMED",
            },
        }
        document = record("document", "Files", "The proposal explains the revised schedule in detail.", "document") | {
            "timestamp": "2024-12-10T11:00:00+00:00",
            "metadata": {"title": "Revised schedule"},
        }
        message = record("message", "Ada", "Please bring the printed agenda for our review tomorrow.", "message") | {
            "timestamp": "2024-12-10T12:00:00+00:00"
        }
        stored = [
            "On 10 December 2024, Fernley & Co Lettings received GBP 1,450.00, ref RENT-12. "
            "Fernley paid the rent from the household account.",
            "Budget review is confirmed for 10/12/2024 in Meeting Room with Ada Lovelace. It lasts 30 minutes. "
            "The team will discuss the budget before the meeting.",
            "Revised schedule, dated Dec 10. The proposal explains the revised schedule in detail.",
            "2024-12-10T12:00:00Z: Please bring the printed agenda for our review tomorrow.",
        ]
        checked = r3.store_check([payment, event, document, message], stored)
        assert checked["records_found"] == 4
        assert all(row["text_share"] == 1.0 for row in checked["records"])
        missing = r3.store_check([payment], [stored[0].replace("RENT-12", "")])["records"][0]
        assert missing["found"] is False
        assert {value["type"] for value in missing["missing"]} == {"reference"}

    def it_accepts_text_a_store_reflowed_and_a_status_it_respelled(tmp_path: Path):
        task = {
            "id": "t1",
            "kind": "task",
            "text": "Book the August intake offers call. Check the list of places before Friday.",
            "metadata": {"title": "August intake offers", "status": "todo"},
        }
        reflowed = (
            "August intake offers\nstatus: To Do\nBook the August intake\n"
            "offers call -- Check the list of places before Friday"
        )
        assert r3.store_check([task], [reflowed])["records"][0]["found"]
        sheet = {"id": "s1", "kind": "document", "text": "| Item | Due |\n|---|---|\n| Boiler service | March |"}
        assert r3.store_check([sheet], ["Item Due Boiler service March"])["records"][0]["found"]
        assert not r3.store_check([sheet], ["Item Due March"])["records"][0]["found"]
        db = tmp_path / "store" / "home" / "wirecat.db"
        db.parent.mkdir(parents=True)
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE messages (body TEXT, at INTEGER)")
        conn.execute("INSERT INTO messages VALUES ('Is the lift still on?', 1739560740000)")
        conn.commit()
        conn.close()
        assert r3.wcat_rows(tmp_path / "store") == ["Is the lift still on? 2025-02-14"]
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE meeting_transcript_rows (meeting_transcript_id INTEGER, position INTEGER, "
            "speaker_name TEXT, text TEXT)"
        )
        conn.execute("INSERT INTO meeting_transcript_rows VALUES (1, 2, 'Tom', 'and the pump came early')")
        conn.execute("INSERT INTO meeting_transcript_rows VALUES (1, 1, 'Ruth', 'the valve is late')")
        conn.commit()
        conn.close()
        haystack = stores_.words("\n".join(r3.wcat_rows(tmp_path / "store")))
        assert stores_.record_found("Ruth: the valve is late\nTom: and the pump came early", haystack)

    def it_prefers_dev_evidence_in_the_frozen_small_slice(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        monkeypatch.setattr(r3, "STORES", tmp_path / "stores")
        monkeypatch.setattr(rivals, "FINAL_DATA", tmp_path / "data")
        digest = hashlib.md5(world["corpus"].read_bytes(), usedforsecurity=False).hexdigest()
        (tmp_path / "data" / "READY.json").write_text(json.dumps({"md5": {"corpus/1x/corpus.jsonl": digest}}))
        units, records, frozen = r3.small_slice(dataset, "1x")
        preferred = {rid for slot in stores_.widened(stores_.load_plan(dataset)).values() for rid in slot["evidence"]}
        assert {rid for unit in units for rid in unit["records"]} & preferred
        assert frozen["dev_keys_all_evidence"] > 0
        assert r3.units_from_small_slice(dataset, "1x", rivals.archive.load(dataset)) == units
        assert {record["id"] for record in records} == set(frozen["records"])

    def it_labels_a_small_coverage_miss_as_a_loader_failure_when_all_evidence_is_selected(
        world: dict[str, Path], tmp_path: Path
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        records = [next(r for r in rivals.archive.load(dataset) if r["id"] == "b2c3d4e5f6")]
        rows = r3.small_coverage(dataset, records, [""])["coverage"]
        assert rows
        assert all(row["cause"] == "loader-failure" for row in rows if not row["hit"])
        assert all(row["given"] for row in rows if not row["hit"])
        given = r3.small_coverage(dataset, records, [r3.context_text(records[0])])["coverage"]
        assert all(row["hit"] for row in given)
        assert all(row["scope"].startswith("store-wide fallback") for row in given)

    def it_counts_a_value_only_inside_its_own_evidence_records_when_the_store_has_provenance(
        world: dict[str, Path], tmp_path: Path
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        records = [next(r for r in rivals.archive.load(dataset) if r["id"] == "b2c3d4e5f6")]
        text = r3.context_text(records[0])
        elsewhere = r3.small_coverage(dataset, records, [text], {"b2c3d4e5f6": [""], "other": [text]})["coverage"]
        assert elsewhere
        assert not any(row["hit"] for row in elsewhere)
        assert all(row["scope"] == "evidence records" for row in elsewhere)
        own = r3.small_coverage(dataset, records, [text], {"b2c3d4e5f6": [text]})["coverage"]
        assert all(row["hit"] for row in own)

    def it_writes_a_small_input_bundle_with_one_unit_per_kind(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        units, records = r3.small_records(dataset)
        native = tmp_path / "wcat-b-small" / "native"
        entries = r3.small_native(world["native"], native, {record["id"] for record in records})
        bundle = r3.small_inspection(tmp_path / "wcat-b-small", units, records, {"complete": True}, entries)
        written = json.loads(bundle.read_text())
        assert {unit["kind"] for unit in written["units"]} == {"note", "payment", "message"}
        assert all(unit["text"] for unit in written["units"])
        assert (native / "imports.json").exists()

    def it_keeps_the_setup_of_every_account_a_small_load_imports(tmp_path: Path):
        native = tmp_path / "native"
        native.mkdir()
        every = [
            {"kind": "setup", "account": "telegram", "path": None, "records": [], "command": ["tg", "config"]},
            {"kind": "telegram", "account": "telegram", "path": None, "records": ["r1"], "command": ["tg", "import"]},
            {"kind": "setup", "account": "zoom", "path": None, "records": [], "command": ["zm", "config"]},
            {"kind": "transcript", "account": "zoom", "path": None, "records": ["r2"], "command": ["zm", "import"]},
        ]
        (native / "imports.json").write_text(json.dumps(every))
        kept = r3.small_native(native, tmp_path / "small", {"r1"})
        assert [e["command"] for e in kept] == [["tg", "config"], ["tg", "import"]]

    def it_shares_one_mem0_store_between_the_dev_and_held_out_views(world: dict[str, Path], tmp_path: Path):
        dev = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "1x-dev")
        other = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "1x-heldout")
        assert rivals.mem0_user(dev, "mem0-default") == rivals.mem0_user(other, "mem0-default")
        assert rivals.mem0_user(dev, "mem0-default").startswith("r3-1x-")

    def it_plans_mem0_adds_per_kind_with_their_sizes_and_builds_each_mode(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        plan = rivals.mem0_plan(dataset)
        assert plan["adds"] == 8
        assert sum(k["adds"] for k in plan["by_kind"].values()) == 8
        assert plan["metadata_over_2000"] == 0
        assert plan["largest_add_chars"] >= plan["largest_message_chars"] > 0
        assert plan["fits_adds"]
        default = rivals.mem0_build(dataset, tmp_path / "m", "mem0-default")
        raw = rivals.mem0_build(dataset, tmp_path / "m", "mem0-raw")
        assert default.infer
        assert not raw.infer
        assert default.user.endswith("-default")
        assert default.account == rivals.MEM0_ACCOUNT

    def it_words_the_bank_prompt_with_the_owner_from_the_world(world: dict[str, Path], tmp_path: Path):
        (world["data"] / "world").mkdir()
        (world["data"] / "world" / "world.json").write_text(
            json.dumps({"owner": {"name": "Ruth Okafor", "gender": "f"}})
        )
        text = rivals.bank_prompt(tmp_path)
        assert "Ruth Okafor" in text
        assert "her life" in text
        with pytest.raises(FileNotFoundError):
            rivals.owner(tmp_path)
        by_id = {"owner": "owner", "people": [{"id": "owner", "name": "Ruth Okafor", "gender": "m"}]}
        (tmp_path / "world.json").write_text(json.dumps(by_id))
        assert rivals.owner(tmp_path) == ("Ruth Okafor", "his")

    def it_runs_openviking_only_when_the_timed_pilot_extrapolates_under_the_rule(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from wcatbench.pipeline import memory_r2_openviking as viking

        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        monkeypatch.setattr(rivals, "openviking_root", lambda size: tmp_path / "ov" / size)
        monkeypatch.setattr(
            viking, "build", lambda *_a: (tmp_path / "ov" / "pilot-1x").mkdir(parents=True) or {"exit": 0}
        )
        monkeypatch.setattr(viking, "stop", lambda root: None)
        out = rivals.openviking_pilot(dataset, "1x", units=2)
        assert out["units"] == 8
        assert out["runs"]
        assert json.loads((tmp_path / "ov" / "pilot-1x" / "pilot-estimate.json").read_text())["runs"]


@pytest.fixture(autouse=True)
def no_real_spend_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads the owner's OpenRouter key: the spend reader is a constant and its polls do not wait."""
    monkeypatch.setattr(rivals, "openrouter_usage", lambda: 0.0)
    monkeypatch.setattr(rivals, "USAGE_POLL", 0.0)
    monkeypatch.setattr(rivals, "SLOW_WAIT", 0.0)


class FakeMem0:
    """Mem0's add, event feed and memory list, with an extraction that finishes at once and reports its tokens.
    `status` FAILED is round 2's out-of-credits extraction; `raw` keeps the text as sent."""

    def __init__(
        self, status: str = "SUCCEEDED", raw: bool = False, model: str = "", fail_once: frozenset[str] = frozenset()
    ) -> None:
        self.adds: list[dict[str, Any]] = []
        self.states: dict[int, str] = {}
        self.sent = 0
        self.api = self
        self.status, self.raw, self.model, self.fail_once = status, raw, model, fail_once
        self.refuse = False
        # An accepted add shows in the event feed only after this many feed reads (Mem0 queues it first).
        self.lag = 0
        self.reads = 0
        self.visible: dict[int, int] = {}

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if path == "/v3/memories/add/" and self.refuse:
            self.sent += 1
            raise TransientError("POST /v3/memories/add/ -> HTTP 429")
        if path == "/v3/memories/add/":
            rid = (body or {})["metadata"]["rid"]
            first = all(a["metadata"]["rid"] != rid for a in self.adds)
            added = body or {}
            self.adds.append(added)
            self.states[id(added)] = "FAILED" if rid in self.fail_once and first else self.status
            self.visible[id(added)] = self.reads + self.lag
            self.sent += 1
            return {"status": "PENDING"}
        if path == "/v1/ping/":
            return {"org_id": rivals.MEM0_ORG, "project_id": rivals.MEM0_PROJECT}
        if path.startswith("/v3/memories/"):
            filters = (body or {})["filters"]
            user = filters.get("user_id") or next(f["user_id"] for f in filters["AND"] if "user_id" in f)
            found = [
                {
                    "id": f"m-{n}",
                    "memory": a["messages"][0]["content"] if self.raw else f"Fact {n} drawn from the add",
                    "metadata": a["metadata"],
                }
                for n, a in enumerate(self.adds)
                if a["user_id"] == user and self.status == "SUCCEEDED"
            ]
            return {"count": len(found), "results": found, "next": None}
        now = datetime.now(UTC)
        quota = "The configured LLM provider account is out of quota or credits."
        events = [
            {
                "event_type": "ADD",
                "status": state,
                "created_at": now.isoformat(),
                "updated_at": (now + timedelta(seconds=4)).isoformat(),
                "payload": {"user_id": a["user_id"], "metadata": a["metadata"]},
                "metadata": {"usage": {"prompt_tokens": 900, "completion_tokens": 120}},
                "results": [{"event": "ADD", "model": self.model}] if self.model else [{"event": "ADD"}],
                "error": ("upstream timeout" if self.status != "FAILED" else quota) if state == "FAILED" else "",
            }
            for a in self.adds
            for state in [self.states.get(id(a), self.status)]
            if self.reads >= self.visible.get(id(a), 0)
        ]
        self.reads += 1
        return {"results": events, "next": None}

    def close(self) -> None:
        pass


def describe_mem0_cost_pilot():
    def it_prices_two_models_on_the_same_adds_and_gates_the_build_on_the_cheaper(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        root = tmp_path / "cost"
        stores = {"luna": FakeMem0(model="model luna"), "dsflash": FakeMem0(model="model dsflash")}
        # The key's spend: 0.002 USD per add any model extracted so far.
        monkeypatch.setattr(rivals, "openrouter_usage", lambda: 0.002 * sum(s.sent for s in stores.values()))
        for slug, store in stores.items():
            if slug == "dsflash":
                with pytest.raises(PermanentError, match="wait"):
                    rivals.cost_smoke(dataset, root, slug, f"model {slug}", store=store, poll=0)
                monkeypatch.setattr(rivals, "COST_GAP_SECONDS", 0)
            with pytest.raises(PermanentError):
                rivals.cost_pilot(dataset, root, slug, f"model {slug}", store=store, poll=0)
            smoke = rivals.cost_smoke(dataset, root, slug, f"model {slug}", store=store, poll=0)
            assert smoke["user"] == f"r3-cost-{slug}-smoke1"
            assert (smoke["adds"], smoke["succeeded"], smoke["memories"], smoke["raw_copies"]) == (2, 2, 2, 0)
            assert smoke["event_types"] == {"ADD": 2}
            assert smoke["example"]["memories"]
            store.adds.clear()
            plan = stores_.load_plan(dataset)
            out = rivals.cost_pilot(dataset, root, slug, f"model {slug}", store=store, poll=0, plan=plan)
            assert out["user"] == f"r3-cost-{slug}"
            assert out["states"] == {"succeeded": 8}
            assert out["coverage"]["checkable"] > 0
            assert out["coverage"]["stored"] == 0
        spends = list(csv.DictReader((root / rivals.SPEND_LOG).read_text().splitlines()))
        assert [(r["slug"], r["step"], r["outcome"]) for r in spends] == [
            ("luna", "smoke", "sent"),
            ("luna", "pilot", "sent"),
            ("dsflash", "smoke", "sent"),
            ("dsflash", "pilot", "sent"),
        ]
        assert all(r["start"] <= r["end"] for r in spends)
        assert [round(float(r["provider_usd"]), 6) for r in spends] == [0.004, 0.016, 0.004, 0.016]
        shares = [r["provider_usd"] for r in csv.DictReader((root / "luna" / "cost.csv").read_text().splitlines())]
        assert shares == ["0.002000"] * 8
        assert rivals.cost_estimate(root, "luna", 0, {"1x": dataset})["pilot_usd"] == pytest.approx(0.016)
        assert [a["metadata"]["rid"] for a in stores["luna"].adds] == [
            a["metadata"]["rid"] for a in stores["dsflash"].adds
        ]
        assert {a["infer"] for a in stores["luna"].adds} == {True}
        row = next(csv.DictReader((root / "luna" / "cost.csv").read_text().splitlines()))
        assert (row["latency_s"], row["input_tokens"], row["output_tokens"], row["provider_usd"]) == (
            "4.0",
            "900",
            "120",
            "0.002000",
        )
        with pytest.raises(PermanentError):
            rivals.cost_pilot(dataset, root, "luna", "model luna", store=FakeMem0(), poll=0)
        rivals.cost_estimate(root, "luna", 0.08, {"1x": dataset})
        cheap = rivals.cost_estimate(root, "dsflash", 0.02, {"1x": dataset})
        assert cheap["usd_per_add"] == 0.0025
        assert cheap["1x"]["adds"] == 8
        with pytest.raises(PermanentError):
            rivals.cost_gate(root, "1x")
        waiting = rivals.cost_choice(root, "amendments: none yet")
        assert waiting["chosen"] == "dsflash"
        assert waiting["decision_1x"].startswith("write the amendment")
        with pytest.raises(PermanentError):
            rivals.cost_gate(root, "1x")
        assert rivals.cost_choice(root, "AM-30: Mem0 with model dsflash")["decision_1x"] == "go"
        rivals.cost_gate(root, "1x")
        with pytest.raises(PermanentError):
            rivals.cost_gate(root, "10x")

    def it_stops_on_a_failed_extraction_raw_copies_or_another_model(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        for n, store in enumerate(
            [
                FakeMem0(status="FAILED", model="gpt-6-luna"),
                FakeMem0(raw=True, model="gpt-6-luna"),
                FakeMem0(model="deepseek/deepseek-v4.1-flash"),
            ]
        ):
            with pytest.raises(PermanentError):
                rivals.cost_smoke(dataset, tmp_path / f"c{n}", "luna", "openai/gpt-6-luna", store=store, poll=0)
            assert not json.loads((tmp_path / f"c{n}" / "luna" / "smoke.json").read_text())["ok"]
        failed = json.loads((tmp_path / "c0" / "luna" / "smoke.json").read_text())
        assert "out of quota" in failed["problems"][0]
        good = FakeMem0(model="gpt-6-luna")
        assert rivals.cost_smoke(dataset, tmp_path / "c9", "luna", "openai/gpt-6-luna", store=good, poll=0)["ok"]
        unnamed = rivals.cost_smoke(dataset, tmp_path / "c8", "luna", "openai/gpt-6-luna", store=FakeMem0(), poll=0)
        assert unnamed["ok"]
        assert unnamed["model_proof"].startswith("none from Mem0")

    def it_reads_a_limited_memory_list_again_and_rechecks_without_sending(world: dict[str, Path], tmp_path: Path):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        root = tmp_path / "cost"
        limited = FakeMem0(model="gpt-6-luna")
        lists = limited.request

        def answer(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
            if path.startswith("/v3/memories/?"):
                raise TransientError(f"{method} {path} -> HTTP 429")
            return lists(method, path, body)

        limited.request = answer  # type: ignore[method-assign]
        with pytest.raises(TransientError):
            rivals.cost_smoke(dataset, root, "luna", "openai/gpt-6-luna", store=limited, poll=0)
        assert limited.sent == 2
        limited.request = lists  # type: ignore[method-assign]
        checked = rivals.cost_smoke(dataset, root, "luna", "openai/gpt-6-luna", store=limited, poll=0, recheck=1)
        assert checked["ok"]
        assert checked["user"].endswith("smoke1")
        assert limited.sent == 2
        again = FakeMem0(model="gpt-6-luna")
        assert rivals.cost_smoke(dataset, root, "luna", "openai/gpt-6-luna", store=again, poll=0)["user"].endswith(
            "smoke2"
        )
        with pytest.raises(PermanentError, match="never used twice"):
            rivals.cost_smoke(
                dataset, root, "luna", "openai/gpt-6-luna", store=again, poll=0, user="r3-cost-luna-smoke1"
            )
        named = rivals.cost_smoke(
            dataset, root, "luna", "openai/gpt-6-luna", store=again, poll=0, user="r3-cost-x-smoke4"
        )
        assert named["user"] == "r3-cost-x-smoke4"

    def it_brakes_a_paid_build_before_the_cap(world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        units = r3.units(rivals.archive.load(dataset))[:6]
        chars = [rivals.add_chars(u) for u in units]
        root = tmp_path / "cost"
        (root / "ds").mkdir(parents=True)
        (root / "choice.json").write_text(json.dumps({"chosen": "ds"}))
        (root / "ds" / "estimate.json").write_text(json.dumps({"pilot_usd": 1.0, "pilot_chars": 1000}))
        with pytest.raises(PermanentError, match="over the"):
            rivals.build_preflight(root, dataset, units, cap=sum(chars) / 1000 - 0.001)
        per_char = rivals.build_preflight(root, dataset, units, cap=100.0)
        monkeypatch.setattr(rivals, "SPEND_STEP", 2)
        fake = FakeMem0(model="model ds")
        build = paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6)
        spend = {"usd": 0.0}
        # The key's spend is read after each processed batch: two batches fit under the cap, the third does not.
        build.guard = rivals.SpendGuard(10.0, per_char, tmp_path / "m", read=lambda: spend["usd"], poll=0)
        real_send = build.send

        def send(store: Any, batch: list[dict[str, Any]]) -> int:
            spend["usd"] += 5.0
            return real_send(store, batch)

        build.send = send  # type: ignore[method-assign]
        with pytest.raises(PermanentError, match="cap"):
            build.build()
        assert fake.sent == 4
        rows = list(csv.DictReader((tmp_path / "m" / rivals.SPEND_GUARD_LOG).read_text().splitlines()))
        assert [r["go"] for r in rows] == ["True", "True", "False"]
        # A resume keeps the first start: the spend so far still counts, so it stops again at once.
        again = rivals.SpendGuard(10.0, per_char, tmp_path / "m", read=lambda: spend["usd"], poll=0)
        assert again.start == 0.0
        with pytest.raises(PermanentError, match="cap"):
            again.check(units[:1])
        # The braked store is partial and never read as done; a resume with a raised cap sends only the rest.
        with pytest.raises(PermanentError):
            stores_.mem0_finished(tmp_path / "m", build.user)
        build.guard = rivals.SpendGuard(100.0, per_char, tmp_path / "m", read=lambda: spend["usd"], poll=0)
        assert build.build()["complete"]
        assert fake.sent == 6
        assert stores_.mem0_finished(tmp_path / "m", build.user)["complete"]
        # A spend read that lags (still 0): the estimate for the adds sent is the floor.
        monkeypatch.setattr(rivals, "SPEND_STEP", 1)
        lagging = FakeMem0()
        slow_read = paid_build(dataset, tmp_path / "lag", lagging, monkeypatch, limit=6)
        cap = (sum(chars[:3]) + chars[3] / 2) * per_char
        slow_read.guard = rivals.SpendGuard(cap, per_char, tmp_path / "lag", read=lambda: 0.0, poll=0)
        with pytest.raises(PermanentError, match="cap"):
            slow_read.build()
        assert lagging.sent == 3

    def it_never_resends_an_add_accepted_just_before_a_crash(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        fake = FakeMem0()
        fake.lag = 40
        crashing = paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6)
        real_send = crashing.send

        def send(store: Any, batch: list[dict[str, Any]]) -> int:
            real_send(store, batch)
            raise RuntimeError("killed right after the POST")

        crashing.send = send  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            crashing.build()
        built = paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6).build()
        assert built["states"] == {"done": 6}
        assert fake.sent == 6

    def it_checks_the_pinned_cli_and_the_key_headroom(tmp_path: Path):
        cli = tmp_path / "mem0"
        cli.write_text("#!/bin/sh\necho '  Mem0 CLI v0.2.13'\n")
        cli.chmod(0o755)
        assert rivals.mem0_cli_version(cli) == "0.2.13"
        cli.write_text("#!/bin/sh\necho '  Mem0 CLI v0.3.0'\n")
        with pytest.raises(PermanentError, match="pinned"):
            rivals.mem0_cli_version(cli)
        with pytest.raises(PermanentError, match="not installed"):
            rivals.mem0_cli_version(tmp_path / "none")
        key = {"limit": 250, "limit_remaining": 60.0, "usage": 190.0}
        assert rivals.headroom(40.0, tmp_path, lambda: key)["needed_usd"] == 48.0
        with pytest.raises(PermanentError, match="top up"):
            rivals.headroom(55.0, tmp_path, lambda: key)
        assert json.loads((tmp_path / "quota-snapshot.json").read_text())["key_limit_remaining_usd"] == 60.0

    def it_loads_a_small_store_of_every_kind_and_writes_its_bundle(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        units = r3.units(rivals.archive.load(dataset))
        assert len(rivals.small_units(units * 10)) == rivals.SMALL_UNITS == 15
        picked = rivals.small_units(units, n=3)
        kinds = {u["metadata"]["kind"] for u in units}
        assert len({u["metadata"]["kind"] for u in picked}) == min(3, len(kinds))
        fake = FakeMem0()
        build = paid_build(dataset, tmp_path / "small", fake, monkeypatch, limit=0, small=True)
        assert build.user.endswith(rivals.SMALL_SUFFIX)
        build.build()
        monkeypatch.setattr(
            stores_,
            "mem0_memories",
            lambda user, account, *_: fake.request("POST", "/v3/memories/", {"filters": {"user_id": user}})["results"],
        )
        bundle = json.loads(rivals.small_inspection(build).read_text())
        assert bundle["build"]["complete"]
        assert len(bundle["units"]) == len(rivals.small_units(units))
        first = bundle["units"][0]
        assert first["upload"]
        assert first["memories"]

    def it_masks_a_key_an_error_body_echoes(tmp_path: Path):
        import httpx

        from wcatbench.core.http import JsonApi

        secret = "m0-" + "s3cr3t" * 6
        echo = httpx.MockTransport(lambda request: httpx.Response(400, text=f"bad key {secret} for this org"))
        api = JsonApi("https://example.invalid", f"Token {secret}", echo)
        with pytest.raises(PermanentError) as caught:
            api.request("POST", "/v3/memories/add/", {})
        assert secret[:8] not in str(caught.value)
        assert "***" in str(caught.value)

    def it_stops_when_mem0_refuses_adds_at_once(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        monkeypatch.setattr(rivals, "SPEND_STEP", 2)
        fake = FakeMem0()
        fake.refuse = True
        with pytest.raises(PermanentError, match="refused"):
            paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6).build()
        assert fake.sent == 2

    def it_waits_for_every_add_retries_failed_ones_and_resumes_only_what_is_missing(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        units = r3.units(rivals.archive.load(dataset))[:6]
        monkeypatch.setattr(rivals, "MEM0_FAIL_SHARE", 0.5)
        fake = FakeMem0(fail_once=frozenset({units[1]["id"]}))
        built = paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6).build()
        assert built["complete"]
        assert built["retried"] == 1
        assert built["states"] == {"done": 6}
        assert fake.sent == 7
        # Run again: the feed holds every unit, so nothing is sent twice.
        paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6).build()
        assert fake.sent == 7
        # Another user's build refuses the folder.
        other = paid_build(dataset, tmp_path / "m", fake, monkeypatch, limit=6)
        other.user = "r3-someone-else"
        with pytest.raises(PermanentError, match="belongs to"):
            other.build()

    def it_stops_on_a_quota_failure_and_never_marks_a_partial_store_finished(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        with pytest.raises(PermanentError, match="quota"):
            paid_build(dataset, tmp_path / "m", FakeMem0(status="FAILED"), monkeypatch, limit=3).build()
        user = rivals.mem0_user(dataset, "mem0-default")
        with pytest.raises(PermanentError, match="build the store first"):
            stores_.mem0_finished(tmp_path / "m", user)
        (tmp_path / "m" / "build.json").write_text(json.dumps({"user": user, "complete": False, "states": {}}))
        with pytest.raises(PermanentError, match="not finished"):
            stores_.mem0_finished(tmp_path / "m", user)
        with pytest.raises(PermanentError, match="not finished"):
            rivals.mem0_relay(dataset, "mem0-default", tmp_path / "m")

    def it_refuses_a_build_off_the_final_corpus_or_in_another_project(
        world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        dataset = r3.dataset_view(world["corpus"], world["dev"], tmp_path / "view")
        good = {"org_id": rivals.MEM0_ORG, "project_id": rivals.MEM0_PROJECT}
        monkeypatch.setattr(rivals, "FINAL_DATA", tmp_path / "final")
        with pytest.raises(PermanentError, match="not the final corpus"):
            rivals.mem0_target(dataset, "1x", lambda: good)
        with pytest.raises(PermanentError, match="not the final corpus"):
            rivals.full_build_target(dataset, "1x")
        final = tmp_path / "final" / "corpus" / "1x"
        final.mkdir(parents=True)
        (final / "corpus.jsonl").write_bytes((dataset / "corpus.jsonl").read_bytes())
        with pytest.raises(PermanentError, match=r"READY\.json"):
            rivals.mem0_target(final, "1x", lambda: good)
        ready = tmp_path / "final" / "READY.json"
        ready.write_text(json.dumps({"md5": {"corpus/1x/corpus.jsonl": "0" * 32}}))
        with pytest.raises(PermanentError, match="froze"):
            rivals.mem0_target(final, "1x", lambda: good)
        md5 = hashlib.md5((final / "corpus.jsonl").read_bytes(), usedforsecurity=False).hexdigest()
        ready.write_text(json.dumps({"md5": {"corpus/1x/corpus.jsonl": md5}}))
        with pytest.raises(PermanentError, match="not org"):
            rivals.mem0_target(final, "1x", lambda: good | {"project_id": "proj_other"})
        assert rivals.mem0_target(final, "1x", lambda: good)["md5"] == md5
        assert rivals.full_build_target(final, "1x") == {
            "corpus": str((final / "corpus.jsonl").resolve()),
            "md5": md5,
            "sha256": hashlib.sha256((final / "corpus.jsonl").read_bytes()).hexdigest(),
        }
        assert rivals.full_build_target(dataset, "1x", small=True) is None

    def it_pins_the_user_inside_every_filter_the_agent_sends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        rewrite = rivals.pin_filter("r3-1x-abc")
        out = rewrite("search", ["search", "tea", "--filter", '{"created_at": {"gte": "2026-01-01"}}'])
        sent = json.loads(out[out.index("--filter") + 1])
        assert sent == {"AND": [{"user_id": "r3-1x-abc"}, {"created_at": {"gte": "2026-01-01"}}]}
        # An agent's own OR, or its own user, stays inside the AND with ours.
        out = rewrite("search", ["search", "x", '--filter={"OR": [{"user_id": "other"}]}'])
        assert json.loads(out[-1])["AND"][0] == {"user_id": "r3-1x-abc"}
        for bad in (["--filter", "[1]"], ["--filter", "nope"], ["--filter"]):
            with pytest.raises(ValueError, match="filter"):
                rewrite("search", ["search", "x", *bad])
        # Through the relay: the CLI the agent runs gets the pinned filter, and a bad one never reaches it.
        cli = tmp_path / "mem0"
        cli.write_text(
            "#!/bin/sh\n[ \"$1\" = --version ] && echo 'Mem0 CLI v0.2.13' && exit 0\nprintf '%s\\n' \"$@\"\n"
        )
        cli.chmod(0o755)
        monkeypatch.setattr(rivals, "MEM0_CLI", cli)
        monkeypatch.setattr(rivals.mem0_, "service_key", lambda *a: "k" * 40)
        monkeypatch.setattr(rivals, "mem0_user", lambda dataset, row: "r3-1x-abc")
        relay = Relay({"mem0": rivals.mem0_relay(tmp_path, "mem0-default")})
        done = relay.run("mem0", ["search", "tea", "--filter", '{"categories": {"in": ["work"]}}'])
        assert done["code"] == 0
        assert json.loads(str(done["stdout"]).splitlines()[-1])["AND"][0] == {"user_id": "r3-1x-abc"}
        assert relay.run("mem0", ["search", "tea", "--filter", "[]"])["code"] == 2
        assert relay.run("mem0", ["search", "tea", "--user-id", "other"])["code"] == 2
        for made in (relay.folder, relay.tools["mem0"].cwd):
            shutil.rmtree(str(made), ignore_errors=True)

    def it_exports_a_finished_store_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        listed = {"calls": 0}

        def memories(
            user: str, account: str, accept_missing: int = 0, stats: dict[str, Any] | None = None
        ) -> list[dict[str, Any]]:
            listed["calls"] += 1
            listed["accept"] = accept_missing
            if stats is not None:
                stats |= {"mem0_count": 2, "distinct": 1, "retrievals": 3}
            return [{"memory": "Fact", "metadata": {"rid": "u1"}}]

        monkeypatch.setattr(stores_, "mem0_memories", memories)
        (tmp_path / "build.json").write_text(json.dumps({"user": "r3-u", "complete": True}))
        assert stores_.mem0_export(tmp_path, "r3-u", "acct") == stores_.mem0_export(tmp_path, "r3-u", "acct")
        assert listed["calls"] == 1
        assert listed["accept"] == 0

        (tmp_path / stores_.MEM0_EXPORT).unlink()
        accepted = {"missing": 1, "count": 2, "caveat": "1 of 2 memories not exportable"}
        (tmp_path / "build.json").write_text(
            json.dumps({"user": "r3-u", "complete": True, "export_shortfall_accepted": accepted})
        )
        stores_.mem0_export(tmp_path, "r3-u", "acct")
        head = json.loads((tmp_path / stores_.MEM0_EXPORT).read_text().splitlines()[0])
        assert listed["accept"] == 1
        assert head["caveat"] == "1 of 2 memories not exportable"
        assert head["retrievals"] == 3


def describe_one_rendering():
    kinds = [
        {
            "id": "p1",
            "kind": "payment",
            "timestamp": "2026-03-02T09:00:00+00:00",
            "text": "CARD PAYMENT",
            "metadata": {"counterparty": "Dunmore Parts", "amount": "58.84", "currency": "GBP", "direction": "out"},
        },
        {
            "id": "c1",
            "kind": "call",
            "timestamp": "2026-03-02T10:00:00+00:00",
            "text": "",
            "metadata": {"counterparty": "Priya", "duration_s": 754, "direction": "in"},
        },
        {
            "id": "t1",
            "kind": "task",
            "timestamp": "2026-03-02T11:00:00+00:00",
            "text": "",
            "metadata": {
                "title": "Order the brake pads",
                "status": "open",
                "comments": [{"author": "Sam", "at": "2026-03-02T12:00:00+00:00", "text": "Dunmore parts are ordered"}],
            },
        },
    ]

    def it_gives_every_row_the_fields_wcat_and_the_checker_see():
        for record in kinds:
            text = r3.context_text(record)
            assert stores_.readable(record) == text
            assert r3.units([record])[0]["messages"][0]["content"] == text
        joined = "\n".join(stores_.readable(r) for r in kinds)
        for value in ("58.84", "Dunmore Parts", "12 min 34 s", "Order the brake pads", "Dunmore parts are ordered"):
            assert value in joined

    def it_matches_a_key_only_against_the_memories_of_its_own_unit():
        record = kinds[0] | {"text": "The parts meeting is 2026-09-11 at 18:30."}
        corpus = [record]
        plan = stores_.widened(
            {
                "q1": {"type": "single", "evidence": ["p1"], "value_forms": ["2026-09-11"]},
                "q2": {"type": "single", "evidence": ["p1"], "value_forms": ["18:30"]},
            }
        )
        rendered = {"p1": setup_.normalise(stores_.readable(record))}
        found = setup_.needles(plan, rendered)
        unit = stores_.unit_ids(corpus)["p1"]
        held = {unit: ["Meeting on Friday, September 11, 2026", "It starts at 6:30 pm"], "other": ["58.84"]}
        rows = stores_.unit_coverage(found, plan, rendered, stores_.unit_ids(corpus), held)
        assert [r["hit"] for r in rows] == [True, True]
        # The same words under another unit do not count.
        moved = {"other": held[unit]}
        assert not any(r["hit"] for r in stores_.unit_coverage(found, plan, rendered, stores_.unit_ids(corpus), moved))


def paid_build(
    dataset: Path, folder: Path, fake: FakeMem0, monkeypatch: pytest.MonkeyPatch, limit: int, small: bool = False
) -> rivals.R3Mem0Build:
    """An extraction build on the fake account, polling with no wait."""
    build = rivals.mem0_build(dataset, folder, "mem0-default", small=small)
    build.poll = 0.0

    def store() -> Mem0Store:
        opened = Mem0Store(api_key="test", infer=True)
        opened._api = fake  # type: ignore[assignment]
        opened.user, opened.started = build.user, datetime(2026, 12, 1, tzinfo=UTC)
        return opened

    build.store = store  # type: ignore[method-assign]
    real = build.build
    build.build = lambda pilot_only=False, limit_=limit: real(limit=limit_)  # type: ignore[method-assign,misc]
    return build


def describe_tests_of_the_preregistration():
    def it_runs_the_primary_first_and_holm_only_after_it_rejects():
        questions = [f"q{n}" for n in range(12)]
        scored = {("wcat-b", q): True for q in questions}
        scored |= {("mem0-default", q): False for q in questions} | {
            ("openviking-b", q): q in ("q0", "q1") for q in questions
        }
        arcs = {q: f"arc{n // 3}" for n, q in enumerate(questions)}
        out = report3.compare("wcat-b", ["mem0-default", "openviking-b"], scored, questions, arcs)
        assert out["primary_rejects"]
        assert out["rows"]["mem0-default"]["discordant"] == [12, 0]
        assert out["rows"]["openviking-b"]["tested"]
        assert out["rows"]["openviking-b"]["rejected"]
        behind = report3.compare(
            "wcat-b", ["mem0-default", "openviking-b"], dict.fromkeys(scored, True), questions, arcs
        )
        assert not behind["primary_rejects"]
        assert not behind["rows"]["openviking-b"]["tested"]

    def it_computes_exact_mcnemar_and_holm():
        assert report3.mcnemar(0, 5) == pytest.approx(0.0625)
        assert report3.mcnemar(0, 0) == 1.0
        assert report3.holm({"a": 0.01, "b": 0.2}) == {"a": True, "b": False}

    def it_finds_rows_missing_from_a_joint_sheet_and_reads_third_reads(tmp_path: Path):
        problems = report3.joint_problems([{"k1": {"A001": "wcat-b"}}], ["wcat-b", "mem0-default"])
        assert problems == ["run 1, k1: mem0-default not on the joint sheet"]
        third = tmp_path / "third-reads.jsonl"
        third.write_text(
            json.dumps({"row": "wcat-b", "question": "k1", "verdict": "correct", "reader": "owner"}) + "\n"
        )
        reads = report3.third_reads(third)
        split = {"claude": {("wcat-b", "k1"): {"verdict": "correct"}}, "gpt": {("wcat-b", "k1"): {"verdict": "wrong"}}}
        assert report3.splits(split) == [("wcat-b", "k1")]
        assert report3.run_outcome(split, ("wcat-b", "k1")) is None
        assert report3.run_outcome(split, ("wcat-b", "k1"), reads)

    def it_routes_a_partial_against_wrong_split_to_the_third_reader():
        key = ("wcat-b", "k1")
        split = {"claude": {key: {"verdict": "partial"}}, "gpt": {key: {"verdict": "wrong"}}}
        agreed = {"claude": {key: {"verdict": "partial"}}, "gpt": {key: {"verdict": "partial"}}}
        assert report3.splits(split) == [key]
        assert report3.splits(agreed) == []
        assert report3.run_outcome(split, key) is False
        assert report3.run_outcome(split, key, {key: "correct"}) is True
        assert report3.run_outcome(split, key, {key: "partial"}) is False
        assert report3.run_outcome(agreed, key, {key: "correct"}) is False

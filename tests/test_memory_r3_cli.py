"""memory-r3 command lines end to end on a pilot-shaped folder: check_all as a process, the questions CLI with stubs in
place of the models, and N1's second opinion feeding back into the N1 check."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.r3_fixture import RECORD_SENTINEL, append_record, make_round
from tests.r3_fixture import world as fixture_world
from tests.test_memory_r3_questions import ADDED, Stub, cards
from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3.questions import __main__ as questions_cli
from wcatbench.datasets.memory_r3.questions import n1_audit, writer

CHECK_ALL = Path(__file__).resolve().parents[1] / "scripts" / "memory-r3" / "check_all.py"
PAIR = re.compile(r'"pair": "([^"]+)"')


def check_all(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK_ALL), *args], capture_output=True, text=True, check=False, timeout=600
    )


class Auditor:
    """Says yes to every pair; refuses as blocked for the families listed."""

    def __init__(self, blocked: tuple[str, ...] = ()) -> None:
        self.blocked = blocked
        self.families: list[str] = []

    def __call__(self, family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool) -> str:
        if family in self.blocked:
            raise llm.BlockedError(family)
        self.families.append(family)
        return json.dumps({"verdicts": [{"pair": p, "states": True, "reason": "stub"} for p in PAIR.findall(prompt)]})


@pytest.fixture
def pilot(tmp_path: Path) -> Path:
    make_round(tmp_path / "pilot", size="10x")
    for n, subject in enumerate(fixture_world()["subjects"]):
        body = f"the {subject['name']} cost total date venue came up again {RECORD_SENTINEL}"
        append_record(tmp_path / "pilot" / "corpus" / "10x", {**ADDED, "id": f"{n:010x}", "text": body})
    return tmp_path


def describe_check_all_cli() -> None:
    def it_reads_root_and_pilot_and_exits_1_on_a_blocking_failure(pilot: Path) -> None:
        rid = json.loads((pilot / "pilot" / "corpus" / "1x" / "corpus.jsonl").read_text().splitlines()[0])["id"]
        (pilot / "pilot" / "native" / "1x").mkdir(parents=True)
        (pilot / "pilot" / "native" / "1x" / "mail.json").write_text(json.dumps({"records": [rid]}))
        done = check_all("--root", str(pilot), "--pilot", "--size", "1x", "--no-embed")
        assert done.returncode == 1
        assert re.search(r"BLOCKING: \d+ checked, [1-9]\d* failing: .*T2", done.stdout), done.stdout[-600:]
        assert "REPORT-ONLY note GV-1: measured" in done.stdout
        assert "0.77 / 0.91" in done.stdout
        assert (pilot / "pilot" / "checks" / "1x" / "summary.json").exists()

    def it_exits_0_when_the_checks_it_runs_pass(pilot: Path) -> None:
        done = check_all("--root", str(pilot), "--pilot", "--only", "A4,A5,N3,T2")
        assert done.returncode == 0, done.stdout


def describe_questions_cli() -> None:
    def it_runs_every_step_on_the_pilot_folder(pilot: Path, monkeypatch: Any, capsys: Any) -> None:
        stub = Stub()
        monkeypatch.setattr(writer, "call", stub)
        base = ["--root", str(pilot), "--pilot"]
        cards(pilot / "pilot")
        questions_cli.main(["pick", *base])
        for part in ("dev", "heldout-1"):
            for step in ("write", "errors", "leak", "gate", "audit", "finalize"):
                questions_cli.main([step, "--set", part, *base])
        questions_cli.main(["seal", *base])
        assert '"sha256"' in capsys.readouterr().out
        assert (pilot / "pilot" / "questions" / "heldout-seal.json").exists()
        assert (pilot / "pilot" / "sealed" / "heldout-2" / "plan.json").exists()
        assert (pilot / "pilot" / "questions" / "dev" / "keys.json").exists()
        assert {c["family"] for c in stub.calls} == {"codex", "claude"}

    def it_refuses_to_write_without_approved_style_cards(pilot: Path) -> None:
        questions_cli.main(["pick", "--root", str(pilot), "--pilot"])
        with pytest.raises(SystemExit, match="style cards"):
            questions_cli.main(["write", "--root", str(pilot), "--pilot"])


def describe_n1_second_opinion() -> None:
    def it_writes_sealed_verdicts_and_n1_fails_on_a_confirmed_break(pilot: Path, monkeypatch: Any) -> None:
        assert check_all("--root", str(pilot), "--pilot", "--size", "10x", "--only", "N1", "--no-embed").returncode == 0
        auditor = Auditor()
        monkeypatch.setattr(n1_audit, "call", auditor)
        questions_cli.main(["n1-audit", "--size", "10x", "--root", str(pilot), "--pilot"])
        verdicts = pilot / "pilot" / "sealed" / "checks" / "10x" / "N1-audit.json"
        assert json.loads(verdicts.read_text())
        assert oct(verdicts.stat().st_mode)[-3:] == "600"
        assert auditor.families == ["claude"] * len(auditor.families)
        again = check_all("--root", str(pilot), "--pilot", "--size", "10x", "--only", "N1", "--no-embed")
        assert again.returncode == 1

    def it_falls_back_to_the_other_family_when_one_is_blocked(pilot: Path) -> None:
        check_all("--root", str(pilot), "--pilot", "--size", "10x", "--only", "N1", "--no-embed")
        auditor = Auditor(blocked=("claude",))
        out = n1_audit.audit(pilot / "pilot", "10x", auditor)
        assert out["breaks"] > 0
        assert set(auditor.families) == {"codex"}

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from wcatbench.pipeline import memory_r2, memory_r2_archive, memory_r2_canary, memory_r2_judge, memory_r2_report
from wcatbench.pipeline.memory_r2_calls import (
    MemoryView,
    classify_piece,
    count_session,
    shim_text,
    split_top,
)

FIXTURE = Path(__file__).parent / "fixtures" / "memory_r2_tiny"
WCAT = memory_r2.VIEWS["wcat"]
ARCHIVE = memory_r2.VIEWS["archive"]


def state(path: Path, calls: list[tuple[str, str, int, float, float]]) -> Path:
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_calls TEXT, "
        "tool_call_id TEXT, timestamp REAL)"
    )
    for n, (tool, command, chars, started, finished) in enumerate(calls):
        item = {"id": f"c{n}", "function": {"name": tool, "arguments": json.dumps({"command": command})}}
        db.execute(
            "INSERT INTO messages (role, tool_calls, timestamp) VALUES ('assistant', ?, ?)",
            (json.dumps([item]), started),
        )
        db.execute(
            "INSERT INTO messages (role, content, tool_call_id, timestamp) VALUES ('tool', ?, ?, ?)",
            (json.dumps({"output": "x" * chars}), f"c{n}", finished),
        )
    db.commit()
    db.close()
    return path


def describe_split_top():
    def it_splits_outside_quotes_and_substitutions():
        assert split_top("rg a archive | head; echo 'x;y' && cat $(ls a|b)") == [
            "rg a archive",
            "head",
            "echo 'x;y'",
            "cat $(ls a|b)",
        ]


def describe_classify_piece():
    @pytest.mark.parametrize(
        ("piece", "view", "kind"),
        [
            ("wcat search all x --compact", WCAT, "memory"),
            ("wcat --help", WCAT, "orientation"),
            ("wcat skill show", WCAT, "orientation"),
            ("/opt/wcat/node_modules/.bin/wcat-wirecat --wcat-dispatch search all x", WCAT, "memory"),
            ("head -3", WCAT, "free"),
            ("grep foo", ARCHIVE, "free"),
            ('x="$(< /home/agent/.local/share/WireCat/wirecat.db)"', WCAT, "memory"),
            ("rg foo", ARCHIVE, "memory"),
            ("rg foo .", ARCHIVE, "memory"),
            ("ls archive", ARCHIVE, "orientation"),
            ("cat archive/bank/statement.csv", ARCHIVE, "memory"),
            ("bash -c 'rg -c x archive'", ARCHIVE, "memory"),
            ("timeout 5 rg x archive", ARCHIVE, "memory"),
            ("echo hi", ARCHIVE, "free"),
            ("rg foo", WCAT, "free"),
            ("cat /etc/hostname", MemoryView(), "free"),
        ],
    )
    def it_follows_the_rule(piece: str, view: MemoryView, kind: str):
        assert classify_piece(piece, view) == kind


def describe_count_session():
    def it_takes_the_larger_of_the_transcript_and_the_shim(tmp_path: Path):
        db = state(
            tmp_path / "state.db",
            [
                ("terminal", "for q in a b c; do wcat search all $q; done", 100, 10.0, 20.0),
                ("skill_view", "", 2000, 21.0, 22.0),
                ("terminal", "wcat search all x | head", 30_000, 23.0, 30.0),
            ],
        )
        log = tmp_path / "calls.jsonl"
        rows = [{"tool": "wcat", "kind": "memory", "started": 11.0 + n} for n in range(3)]
        rows.append({"tool": "wcat-wirecat", "kind": "child", "started": 12.5})
        rows.append({"tool": "wcat", "kind": "memory", "started": 24.0})
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        count = count_session(db, log, WCAT)
        assert (count.memory, count.orientation, count.counted) == (4, 1, 4)
        assert count.counted_big == 3 + 3
        assert not count.over_stop

    def it_flags_a_session_over_the_stop(tmp_path: Path):
        calls = [("terminal", f"wcat search all q{n}", 10, float(n), n + 0.5) for n in range(11)]
        count = count_session(state(tmp_path / "s.db", calls), tmp_path / "none.jsonl", WCAT)
        assert count.counted == 11
        assert count.over_stop


def describe_shim():
    def it_compiles_for_every_name():
        for name in ("wcat", "rg", "python3", "node"):
            compile(shim_text(name, f"/usr/bin/{name}"), name, "exec")


def describe_archive():
    def it_writes_each_kind_in_its_format(tmp_path: Path):
        written = memory_r2_archive.export_archive(FIXTURE, tmp_path / "archive")
        assert written["message"] == 6
        assert written["payment"] == 2
        assert "412 000,00" in (tmp_path / "archive" / "bank" / "statement.csv").read_text()
        assert "BEGIN:VEVENT" in (tmp_path / "archive" / "calendar" / "calendar.ics").read_text()
        telegram = json.loads(next((tmp_path / "archive" / "telegram").glob("*/result.json")).read_text())
        assert all("·" not in m["text"].split("\n")[0] for m in telegram["messages"])
        text = "".join(p.read_text() for p in (tmp_path / "archive").rglob("*") if p.is_file())
        assert not any(r["id"] in text for r in memory_r2_archive.load(FIXTURE))

    def it_finds_the_owner():
        assert memory_r2_archive.owner_of(FIXTURE, memory_r2_archive.load(FIXTURE)) == (
            "Олег Петрович Тестов",
            "oleg.testov@lodka.example",
        )

    def it_gives_the_key_file_only_the_evidence():
        context = memory_r2_archive.key_context(FIXTURE, "q2")
        assert "412 000" in context
        assert "Ира Ветрова" not in context


def describe_prompts():
    def it_is_the_frozen_text():
        prompt = memory_r2.prompt_for(memory_r2.ROWS["wcat-b"], "вопрос?")
        assert prompt.startswith("Мои чаты, почта")
        assert prompt.count("\n") == 4
        assert memory_r2.prompt_for(memory_r2.ROWS["wcat-a"], "q") == memory_r2.prompt_for(
            memory_r2.ROWS["wcat-b"], "q"
        )

    def it_reads_the_skill_index():
        prompt = "<available_skills>\n  tools:\n    - wcat: Search the owner's chats\n  misc [names only]: a, b\n"
        assert memory_r2.skill_index([prompt + "</available_skills>"]) == ["a", "b", "wcat"]


def describe_judge():
    def it_masks_tools_refs_and_paths():
        text = "wcat нашёл в msg:telegram/1001/22/33 и archive/bank/statement.csv, rg тоже; Europe/Moscow"
        out = memory_r2_judge.masked(text)
        assert "wcat" not in out
        assert "msg:" not in out
        assert "statement.csv" not in out
        assert "rg " not in out
        assert "Europe/Moscow" in out

    def it_names_who_counts_as_a_source():
        records = {r["id"]: r for r in memory_r2_archive.load(FIXTURE)}
        assert memory_r2_judge.who(records["p01"]) == ["ООО «Стеллаж-Про»"]
        assert memory_r2_judge.who(records["e01"]) == ["Сергей Котов"]
        assert set(memory_r2_judge.who(records["t01"])) == {"Олег Петрович Тестов", "Ира Ветрова"}

    def it_plants_calibration_items_and_scores_them():
        bank = memory_r2_judge.Bank(FIXTURE)
        items = memory_r2_judge.calibration_items(bank, ["q1"])
        kinds = {i["kind"] for i in items}
        assert {"correct", "wrong_source", "vague", "stale_0"} <= kinds
        _sheets, mapping = memory_r2_judge.calibration_sheets(bank, items)
        good = [
            {
                "question": "q1",
                "letter": letter,
                "verdict": row["expect"],
                "source_ok": row["expect_source"] is not False,
            }
            for letter, row in mapping["q1"].items()
        ]
        assert memory_r2_judge.calibration_result(good, mapping)["passed"]
        bad = [dict(v, verdict="correct") for v in good]
        assert not memory_r2_judge.calibration_result(bad, mapping)["passed"]

    def it_parses_a_fenced_reply():
        assert memory_r2_judge.parse_reply('```json\n{"question": "q1", "verdicts": []}\n```')["question"] == "q1"


def describe_report():
    def it_scores_by_budget_and_source():
        result = {
            "row": "wcat-b",
            "question": "q1",
            "valid": True,
            "calls": {"counted": 3, "counted_big": 6, "over_stop": False},
        }
        verdict = {"verdict": "correct", "source_ok": True}
        assert memory_r2_report.passes(result, verdict, 5, False, True)
        assert not memory_r2_report.passes(result, verdict, 2, False, True)
        assert not memory_r2_report.passes(result, verdict, 5, True, True)
        assert memory_r2_report.limit_of("wcat search all x --limit 50") == 50


def result_row(row: str, question: str, counted: int, chars: list[int], **extra: object) -> dict[str, object]:
    command = "wcat search all x --limit 50" if row.startswith("wcat") else "rg x archive"
    return {
        "row": row,
        "question": question,
        "outcome": "completed",
        "valid": True,
        "leaks": [],
        "calls_log": True,
        "answer": "16 секций",
        "provider": "openai-codex",
        "seconds": 12.0,
        "memory_seconds": [0.5],
        "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_tokens": 0},
        "calls": {
            "counted": counted,
            "counted_big": counted,
            "orientation": 1,
            "chars": chars,
            "over_stop": False,
            "stopped": False,
        },
        "per_call": [{"memory": True, "command": command}],
        **extra,
    }


def describe_stage_report():
    def it_builds_tables_and_gates():
        rows = ["wcat-a", "wcat-b", "ceiling", "gate-key", "gate-none"]
        results = [result_row(r, "q1", 2, [500]) for r in rows]
        results[1]["skill_in_index"] = True
        right = {"verdict": "correct", "source_ok": True}
        verdicts = {
            "claude": {(r, "q1"): right for r in rows[:4]} | {("gate-none", "q1"): {"verdict": "no_data"}},
            "gpt": {(r, "q1"): right for r in rows[:4]} | {("gate-none", "q1"): {"verdict": "no_data"}},
        }
        stats = memory_r2_report.behaviour(results, rows)
        assert stats["wcat-a"]["search_limit_over_20_share"] == 1.0
        score = memory_r2_report.scores(results, verdicts, rows)
        assert score["wcat-b"]["claude Pass@5 right+source"] == 1
        assert score["gate-none"]["gpt Pass@5 right"] == 0
        gates = memory_r2_report.gates(results, verdicts, stats, set(), "16 секций", {"ok": True})
        assert gates["G1 mechanics"]["ok"]
        assert gates["G2 leaks"]["ok"]
        assert gates["G5 gates and data"]["ok"]
        assert gates["G6 setup health"]["ok"]
        assert not gates["G4 behaviour"]["ok"]
        text = memory_r2_report.render(1, "1x", ["q1"], score, stats, gates, ["note"])
        assert "| G4 behaviour | FAIL |" in text
        assert "## Scores, judge gpt" in text

    def it_catches_a_wrong_gate_and_a_missing_skill():
        results = [result_row("gate-key", "q1", 1, [10]), result_row("wcat-b", "q1", 1, [10])]
        verdicts = {"claude": {("gate-key", "q1"): {"verdict": "wrong"}, ("wcat-b", "q1"): {"verdict": "wrong"}}}
        stats = memory_r2_report.behaviour(results, ["gate-key", "wcat-b"])
        gates = memory_r2_report.gates(results, verdicts, stats, set(), "wcat сказал", {"ok": True})
        assert not gates["G5 gates and data"]["ok"]
        assert not gates["G6 setup health"]["ok"]
        assert not gates["G2 leaks"]["ok"]
        assert not gates["G7 judges"]["ok"]


def describe_judge_bank():
    def it_writes_a_sheet_and_runs_each_judge_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        bank = memory_r2_judge.Bank(FIXTURE)
        sheet = bank.sheet("q1", [("A001", "wcat: 16 секций, Ира в чате 3 марта")])
        assert sheet["key"]
        assert sheet["key_sources"]
        assert "wcat" not in json.dumps(sheet, ensure_ascii=False)
        seen: list[str] = []

        def fake(given: dict[str, object]) -> dict[str, object]:
            seen.append(str(given["question"]))
            return {"question": given["question"], "verdicts": [{"letter": "A001", "verdict": "correct"}]}

        monkeypatch.setitem(memory_r2_judge.JUDGES, "claude", fake)
        for _ in range(2):
            out = memory_r2_judge.judge_all([sheet], tmp_path, judges=("claude",))
        assert seen == ["q1"]
        assert out["claude"][0]["verdict"] == "correct"


def describe_wcat_records():
    def it_maps_each_kind_to_a_record():
        records = {r["id"]: memory_r2_archive.R2WcatBuild.record(r) for r in memory_r2_archive.load(FIXTURE)}
        assert records["m03"].kind == "message"
        assert "·" not in records["m03"].text.split("\n")[0]
        assert records["p01"].kind == "payment"


def describe_session_helpers():
    def it_reads_memory_seconds_and_caps(tmp_path: Path):
        log = tmp_path / "calls.jsonl"
        log.write_text('{"kind": "memory", "seconds": 1.5}\nnot json\n{"kind": "free", "seconds": 9}\n')
        assert memory_r2.memory_seconds(log) == [1.5]
        assert memory_r2.memory_seconds(tmp_path / "none") == []
        assert memory_r2.turns_capped("", memory_r2.MAX_TURNS)
        assert not memory_r2.turns_capped("done", 3)

    def it_spots_a_quota_refusal(tmp_path: Path):
        (tmp_path / "result.json").write_text(json.dumps({"outcome": "error"}))
        (tmp_path / "stderr.txt").write_text("HTTP 429 Too Many Requests")
        assert memory_r2.quota_refused(tmp_path)

    def it_digests_a_folder(tmp_path: Path):
        (tmp_path / "a").write_text("1")
        before = memory_r2.folder_digest(tmp_path)
        (tmp_path / "a").write_text("2")
        assert memory_r2.folder_digest(tmp_path) != before


def describe_canary_probes():
    def it_has_probes_for_each_row():
        for kind in ("wcat", "archive", "key"):
            assert any(p.memory for p in memory_r2_canary.probes(kind))
            assert memory_r2_canary.stop_probe(kind) is not None
        assert memory_r2_canary.stop_probe("none") is None

    def it_writes_a_state_db_the_counter_reads(tmp_path: Path):
        memory_r2_canary.write_state(
            tmp_path / "state.db",
            [{"command": "wcat search all x", "output": "y" * 10, "exit": 0, "started": 1.0, "finished": 2.0}],
        )
        count = count_session(tmp_path / "state.db", tmp_path / "none.jsonl", WCAT)
        assert count.memory == 1


class Ran:
    def __init__(self, stdout: str, stderr: str = "", code: int = 0) -> None:
        self.stdout, self.stderr, self.returncode = stdout, stderr, code


def describe_judge_calls():
    def it_reads_claudes_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setattr(memory_r2_judge, "EMPTY_ROOT", tmp_path)
        reply = {"result": '{"question": "q1", "verdicts": []}', "usage": {"input_tokens": 5}}
        monkeypatch.setattr(memory_r2_judge.subprocess, "run", lambda *_a, **_k: Ran(json.dumps(reply)))
        assert memory_r2_judge.claude_judge({"question": "q1"})["_usage"]["input"] == 5

    def it_stops_on_a_claude_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setattr(memory_r2_judge, "EMPTY_ROOT", tmp_path)
        said = "You've hit your limit · resets 7am"
        monkeypatch.setattr(memory_r2_judge.subprocess, "run", lambda *_a, **_k: Ran(said, code=1))
        with pytest.raises(memory_r2_judge.Blocked):
            memory_r2_judge.claude_judge({"question": "q1"})

    def it_reads_codexs_last_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setattr(memory_r2_judge, "EMPTY_ROOT", tmp_path)

        def run(argv: list[str], **_: object) -> Ran:
            Path(argv[argv.index("-o") + 1]).write_text('{"question": "q1", "verdicts": [{"letter": "A001"}]}')
            return Ran('{"type": "turn.completed", "usage": {"input_tokens": 9}}\n')

        monkeypatch.setattr(memory_r2_judge.subprocess, "run", run)
        assert memory_r2_judge.gpt_judge({"question": "q1"})["_usage"]["input"] == 9

    def it_fails_loudly_when_codex_says_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setattr(memory_r2_judge, "EMPTY_ROOT", tmp_path)
        monkeypatch.setattr(memory_r2_judge.subprocess, "run", lambda *_a, **_k: Ran("", "boom"))
        with pytest.raises(RuntimeError):
            memory_r2_judge.gpt_judge({"question": "q1"})


class FakeAgent:
    provider = "openai-codex"
    model = "fake"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def session(self, prompt: str, workspace: Path, trial: Path, tools: object) -> object:
        from types import SimpleNamespace

        from wcatbench.core.types import Outcome, Usage

        self.prompts.append(prompt)
        assert (workspace / "memory" / "context.md").exists() == ("memory/context.md" in prompt)
        memory_r2_canary.write_state(
            trial / "hermes-home-after" / "state.db",
            [{"command": "cat memory/context.md", "output": "412 000", "exit": 0, "started": 1.0, "finished": 2.0}],
        )
        return SimpleNamespace(
            stdout="412 000 ₽, выписка банка",
            stderr="",
            transcript="",
            outcome=Outcome.COMPLETED,
            details={"exit": 0},
            seconds=3.0,
            usage=Usage(input_tokens=10),
        )

    def secrets(self) -> list[str]:
        return []


def describe_round():
    def it_runs_the_gate_rows_and_writes_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(memory_r2, "install_tools", list)
        monkeypatch.setattr(memory_r2, "RUNS", tmp_path / "runs")
        monkeypatch.setattr(memory_r2, "STORES", tmp_path / "stores")
        monkeypatch.setattr(memory_r2, "guard_disk", lambda: None)
        monkeypatch.setattr(memory_r2, "guard_spend", lambda: None)
        agent = FakeAgent()
        round_ = memory_r2.R2Round(dataset=FIXTURE, size="fixture", agent=agent)
        results = round_.go(["gate-key", "gate-none"], ["q2"])
        assert [r["row"] for r in results] == ["gate-key", "gate-none"]
        assert results[0]["calls"]["counted"] == 1
        assert results[0]["valid"]
        assert "done" in (tmp_path / "runs" / "fixture" / "status.csv").read_text()
        assert round_.go(["gate-key"], ["q2"])[0]["finished"] == results[0]["finished"]
        assert len(agent.prompts) == 2


def describe_wcat_build():
    def it_builds_the_store_in_the_jail_with_session_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from tests.test_wcat_store import FakeWcat
        from wcatbench.stores import wcat

        fake = FakeWcat()
        argvs: list[list[str]] = []

        def run(argv: list[str], **kwargs: object) -> object:
            argvs.append(argv)
            return fake(argv[argv.index("--wcat-dispatch") :], **kwargs)

        monkeypatch.setattr(memory_r2_archive.subprocess, "run", run)
        monkeypatch.setattr(wcat.WcatStore, "map_notes", lambda self: None)
        builder = memory_r2_archive.R2WcatBuild(
            tmp_path / "store", tmp_path / "prefix", tmp_path / "node", "Олег Петрович Тестов", "o@lodka.example"
        )
        built = builder.build(FIXTURE, [{"name": "Склад"}])
        assert built["records"] == len(memory_r2_archive.load(FIXTURE))
        assert argvs[0][0].endswith("bwrap")
        assert not any(str(tmp_path) in a for argv in argvs for a in argv[argv.index("--wcat-dispatch") :])
        notes = list((tmp_path / "store").rglob("*.md"))
        assert any(n.read_text().startswith("---\ndate:") for n in notes)
        assert builder.build(FIXTURE, []) == built


def describe_install_shims():
    def it_points_each_reader_at_the_real_program(tmp_path: Path):
        from wcatbench.pipeline.memory_r2_calls import install_shims

        names = install_shims(tmp_path / "shim", "/opt/wcat-bin", real={"wcat": "/opt/wcat-bin/wcat"})
        assert "wcat" in names
        assert "cat" in names
        assert "/opt/wcat-bin/wcat" in (tmp_path / "shim" / "wcat").read_text()
        assert (tmp_path / "shim" / "cat").stat().st_mode & 0o111


class PlainJail:
    def command(self, argv: list[str]) -> list[str]:
        return argv

    def environ(self) -> dict[str, str]:
        return {}


def describe_canary_runner():
    def it_runs_each_probe_and_records_a_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(memory_r2, "install_tools", list)
        monkeypatch.setattr(memory_r2, "RUNS", tmp_path / "runs")
        monkeypatch.setattr(memory_r2, "STORES", tmp_path / "stores")
        monkeypatch.setattr(memory_r2_canary.time, "sleep", lambda _s: None)
        agent = FakeAgent()
        agent.jail = lambda *_a: PlainJail()  # type: ignore[attr-defined]
        round_ = memory_r2.R2Round(dataset=FIXTURE, size="fixture", agent=agent)
        rows = memory_r2_canary.run_commands(
            round_, memory_r2.ROWS["gate-key"], tmp_path / "trial", ["echo hi", "exit 3"], fresh_each=True
        )
        assert [r["exit"] for r in rows] == [0, 3]
        assert (tmp_path / "trial" / "workspace" / "memory" / "context.md").exists()
        assert (tmp_path / "trial" / "hermes-home-after" / "state.db").exists()


def describe_behaviour_gate():
    def it_flags_heavy_sessions():
        heavy = [result_row("ceiling", f"q{n}", 9, [20_000]) for n in range(3)]
        for row in heavy:
            row["calls"]["orientation"] = 6  # type: ignore[index]
        stats = memory_r2_report.behaviour(heavy, ["ceiling"])
        gates = memory_r2_report.gates(heavy, {}, stats, set(), "", {"ok": True})
        detail = " ".join(gates["G4 behaviour"]["detail"])
        for words in ("median memory calls", "P90", "orientation", "12,000"):
            assert words in detail
        assert memory_r2_report.p90([]) is None
        assert memory_r2_report.limit_of("wcat search all x --limit=30") == 30


def describe_calibration_bank():
    def it_plants_items_for_every_fixture_question():
        bank = memory_r2_judge.Bank(FIXTURE)
        records = memory_r2_archive.load(FIXTURE)
        assert all(memory_r2_judge.who(r) for r in records)
        assert all(memory_r2_judge.dates_of(r) for r in records)
        items = memory_r2_judge.calibration_items(bank, ["q1", "q2"])
        assert {i["question"] for i in items} == {"q1", "q2"}

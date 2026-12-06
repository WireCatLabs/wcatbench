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
HINDSIGHT = memory_r2.VIEWS["hindsight"]
BANK = memory_r2.VIEWS["memory-bank"]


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
            ("hindsight memory recall me смета", HINDSIGHT, "memory"),
            ("hindsight memory --help", HINDSIGHT, "orientation"),
            ("mempalace --version", HINDSIGHT, "orientation"),
            ("mempalace instructions search", HINDSIGHT, "orientation"),
            ("bm project --help", HINDSIGHT, "orientation"),
            ("bm tool project list --json", HINDSIGHT, "orientation"),
            ("bm tool project recent --since 30d", HINDSIGHT, "memory"),
            ("bm tool search смета --project main", HINDSIGHT, "memory"),
            ("mempalace search смета", HINDSIGHT, "memory"),
            ("rg смета", HINDSIGHT, "free"),
            ("rg смета memory-bank", BANK, "memory"),
            ("cat /work/memory-bank/decisions/ADR-001.md", BANK, "memory"),
            ("ls memory-bank", BANK, "orientation"),
            ("sed -n '1,220p' AGENTS.md", BANK, "orientation"),
            ("cat memory-bank/README.md /work/memory-bank/dna/README.md", BANK, "orientation"),
            ("head -n 50 memory-bank/flows/routing.md", BANK, "orientation"),
            ("cat AGENTS.md memory-bank/adr/README.md", BANK, "memory"),
            ("rg смета AGENTS.md", BANK, "memory"),
            ("cat memory/README.md", WCAT, "free"),
            ("rg смета", BANK, "memory"),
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

    def it_adds_no_output_pages_for_a_hermes_skill_page(tmp_path: Path):
        db = state(
            tmp_path / "state.db",
            [("skill_view", "hermes-agent", 18_172, 1.0, 2.0), ("terminal", "wcat search all x", 100, 3.0, 4.0)],
        )
        count = count_session(db, tmp_path / "none.jsonl", WCAT)
        assert (count.orientation, count.counted, count.counted_big) == (1, 1, 1)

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

    def it_names_the_organizer_of_a_calendar_record():
        record = {r["id"]: r for r in memory_r2_archive.load(FIXTURE)}["c01"]
        lines = memory_r2_archive.context_text(record).split("\n")
        assert lines[1] == "Организатор: Олег Петрович Тестов"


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

    def it_writes_the_judged_source_as_a_note_author():
        rows = {r["id"]: r for r in memory_r2_archive.load(FIXTURE)}
        authors = {
            rid: memory_r2_archive.note_author(memory_r2_archive.R2WcatBuild.record(rows[rid]))
            for rid in ("p01", "k01")
        }
        assert authors == {"p01": "ООО «Стеллаж-Про»", "k01": "Сергей Котов"}

    def it_names_who_counts_as_a_source():
        records = {r["id"]: r for r in memory_r2_archive.load(FIXTURE)}
        assert memory_r2_judge.who(records["p01"]) == ["ООО «Стеллаж-Про»"]
        assert memory_r2_judge.who(records["e01"]) == ["Сергей Котов"]
        assert set(memory_r2_judge.who(records["t01"])) == {"Олег Петрович Тестов", "Ира Ветрова"}

    def it_requires_only_the_parts_the_question_asks(tmp_path: Path):
        import shutil

        data = tmp_path / "data"
        shutil.copytree(FIXTURE, data)
        plan = [
            {"id": "q1", "type": "update", "answer": "16 секций: ...", "value_forms": ["16 секций", "16"]},
            {"id": "q2", "type": "aggregation", "answer": "5 900 ₽ за 2026 год (2 платежа: ...)", "value_forms": []},
            {
                "id": "q3",
                "type": "multisource",
                "answer": "A решили X. + B написал Y.",
                "components": [{"forms": ["X"]}, {"forms": ["Y", "y"]}],
            },
            {"id": "q4", "type": "temporal", "answer": "7 дн.: ...", "components": [{"forms": ["context"]}]},
            {"id": "q5", "type": "cancel", "answer": "отменили: ..."},
            {"id": "q6", "type": "unanswerable", "answer": "нет данных; ..."},
        ]
        (data / "keys.json").write_text(json.dumps(plan, ensure_ascii=False))
        bank = memory_r2_judge.Bank(data)
        assert [bank.required(q) for q in ("q1", "q2", "q3", "q4", "q5", "q6")] == [
            ["16 секций"],
            ["5 900 ₽"],
            ["X", "Y"],
            ["7 дн."],
            ["отменили"],
            [],
        ]
        assert bank.sheet("q1", [])["required"] == ["16 секций"]
        kinds = {i["kind"] for i in memory_r2_judge.calibration_items(bank, ["q1"])}
        assert "required_only" in kinds

    def it_counts_the_writer_a_document_names_as_a_source():
        text = "2026-02-08 · документ «План» · Игорь Рябов\n\nУчастники: Василий Киселёв\nправки вносит Василий"
        assert memory_r2_judge.writers(text) == ["Василий Киселёв"]
        assert memory_r2_judge.writers("Решили. Ольга Титова записала итог.") == ["Ольга Титова"]
        assert memory_r2_judge.writers("План работ.\n\nАлександр Пчёлкин, электрик") == ["Александр Пчёлкин"]

    def it_flags_a_left_out_message_and_applies_the_key_fix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        import shutil

        data = tmp_path / "1x"
        shutil.copytree(FIXTURE, data)
        late = {
            "id": "m07",
            "kind": "message",
            "timestamp": "2025-04-01T09:01:00+03:00",
            "text": "2025-04-01 · Telegram, чат «Лодка | склад»\nСергей Котов (09:01): крепим анкерами",
            "source": "Лодка | склад",
            "thread": "wg1",
            "author": "Сергей Котов",
            "metadata": {"app": "telegram", "chat_type": "group", "chat": "Лодка | склад"},
        }
        with (data / "corpus.jsonl").open("a") as out:
            out.write(json.dumps(late, ensure_ascii=False) + "\n")
        plan = [
            {
                "id": "q1",
                "type": "multisource",
                "answer": "16 секций",
                "components": [{"forms": ["16 секций"]}, {"forms": ["анкерами"]}],
            }
        ]
        (data / "keys.json").write_text(json.dumps(plan, ensure_ascii=False))
        fixes = tmp_path / "fixes.json"
        fixes.write_text("{}")
        monkeypatch.setattr(memory_r2_archive, "KEY_FIXES", fixes)
        flagged = memory_r2_judge.split_evidence(memory_r2_judge.Bank(data))
        assert [(f["neighbour"], f["parts"]) for f in flagged if f["carries"]] == [("m07", ["анкерами"])]
        fixes.write_text(json.dumps({"1x": {"q1": {"add_sources": ["m07"], "answer": "16 секций, на анкерах"}}}))
        bank = memory_r2_judge.Bank(data)
        assert bank.keys["q1"]["sources"][-1] == "m07"
        assert bank.keys["q1"]["answers"][0] == "16 секций, на анкерах"
        assert "анкерами" in memory_r2_archive.key_context(data, "q1")
        fixes.write_text(json.dumps({"1x": {"q1": {"ask": "сколько секций поставили 1 апреля"}}}))
        assert memory_r2_judge.Bank(data).questions["q1"]["text"] == "сколько секций поставили 1 апреля"
        fixes.write_text(json.dumps({"1x": {"q1": {"stale_answers": ["12 секций"], "required": ["16 или 18 секций"]}}}))
        rekeyed = memory_r2_judge.Bank(data)
        assert rekeyed.keys["q1"]["stale_answers"] == ["12 секций"]
        assert rekeyed.required("q1") == ["16 или 18 секций"]
        fixes.write_text(json.dumps({"1x": {"q1": {"traps": ["m07"], "trap_kinds": ["stale"]}}}))
        assert memory_r2_judge.Bank(data).slot("q1")["traps"] == ["m07"]
        fixes.write_text(json.dumps({"1x": {"q1": {"type": "unanswerable"}}}))
        assert memory_r2_judge.Bank(data).slot("q1")["type"] == "unanswerable"
        assert not [f for f in memory_r2_judge.split_evidence(bank) if f["carries"]]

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
        assert "## Scores, judge gpt, big-output form, the headline" in text
        assert text.index("big-output form, the headline") < text.index("## Scores, judge claude, plain form")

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

    def it_judges_a_sheet_again_when_its_answer_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        seen: list[str] = []

        def fake(given: dict[str, object]) -> dict[str, object]:
            answer = given["answers"][0]["text"]  # type: ignore[index]
            seen.append(answer)
            return {"verdicts": [{"letter": "A001", "verdict": "correct" if answer else "wrong"}]}

        monkeypatch.setitem(memory_r2_judge.JUDGES, "claude", fake)
        empty = {"question": "q1", "answers": [{"letter": "A001", "text": ""}]}
        rerun = {"question": "q1", "answers": [{"letter": "A001", "text": "51 hours"}]}
        memory_r2_judge.judge_all([empty], tmp_path, judges=("claude",))
        out = memory_r2_judge.judge_all([rerun], tmp_path, judges=("claude",))
        memory_r2_judge.judge_all([rerun], tmp_path, judges=("claude",))
        assert seen == ["", "51 hours"]
        assert out["claude"][0]["verdict"] == "correct"

    def it_keeps_a_verdict_from_before_the_sheet_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        (tmp_path / "claude").mkdir()
        (tmp_path / "claude" / "q1.json").write_text(json.dumps({"verdicts": [{"letter": "A001", "verdict": "wrong"}]}))
        monkeypatch.setitem(memory_r2_judge.JUDGES, "claude", lambda _s: pytest.fail("judged again"))
        sheet = {"question": "q1", "answers": [{"letter": "A001", "text": "x"}]}
        assert memory_r2_judge.judge_all([sheet], tmp_path, judges=("claude",))["claude"][0]["verdict"] == "wrong"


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

    def it_settles_a_transcript_left_with_a_hot_rollback_journal(tmp_path: Path):
        import gzip
        import shutil
        from contextlib import closing

        from wcatbench.agents.hermes import settle_state, transcript_text
        from wcatbench.pipeline import memory_r3

        live, trial = tmp_path / "live", tmp_path / "trial"
        after = trial / "hermes-home-after"
        live.mkdir()
        after.mkdir(parents=True)
        db = sqlite3.connect(live / "state.db")
        db.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_calls TEXT, "
            "tool_call_id TEXT, timestamp REAL)"
        )
        db.executemany("INSERT INTO messages (role, content) VALUES ('tool', ?)", [("x" * 500,)] * 200)
        db.commit()
        # A small cache makes the update spill into the db file, so the copy needs the journal rolled back.
        db.execute("PRAGMA cache_size=1")
        db.execute("BEGIN")
        db.execute("UPDATE messages SET content = 'y'")
        for name in ("state.db", "state.db-journal"):
            shutil.copyfile(live / name, after / name)
        db.rollback()
        db.close()
        with (
            closing(sqlite3.connect(f"file:{after / 'state.db'}?mode=ro", uri=True)) as before,
            pytest.raises(sqlite3.OperationalError, match="readonly"),
        ):
            before.execute("SELECT 1 FROM messages").fetchall()

        settle_state(after / "state.db")
        text = transcript_text(after)

        assert text.count("x" * 500) == 200
        assert "y" not in text
        assert memory_r3.tool_outputs(after / "state.db") == ["x" * 500] * 200
        assert count_session(after / "state.db", tmp_path / "none.jsonl", WCAT).tool_calls == 0

        memory_r3.prune(trial)

        packed = tmp_path / "packed.db"
        packed.write_bytes(gzip.decompress((trial / "transcript.db.gz").read_bytes()))
        with closing(sqlite3.connect(f"file:{packed}?mode=ro", uri=True)) as unpacked:
            assert unpacked.execute("SELECT content FROM messages").fetchall() == [("x" * 500,)] * 200

    def it_digests_a_folder(tmp_path: Path):
        (tmp_path / "a").write_text("1")
        before = memory_r2.folder_digest(tmp_path)
        (tmp_path / "a").write_text("2")
        assert memory_r2.folder_digest(tmp_path) != before


def describe_canary_probes():
    def it_has_probes_for_each_row():
        for kind in ("wcat", "archive", "key"):
            assert any(p.memory for p in memory_r2_canary.probes(kind))
            assert len(memory_r2_canary.stop_probes(kind)) == 2
        assert memory_r2_canary.stop_probes("none") == []

    def it_writes_a_state_db_the_counter_reads(tmp_path: Path):
        memory_r2_canary.write_state(tmp_path / "state.db", [turn(["wcat search all x", "wcat search all y"])])
        count = count_session(tmp_path / "state.db", tmp_path / "none.jsonl", WCAT)
        assert count.memory == 2
        assert count.tool_calls == 2


def turn(commands: list[str], started: float = 1.0) -> dict[str, object]:
    return {
        "started": started,
        "finished": started + 1,
        "calls": [{"command": c} for c in commands],
        "results": [json.dumps({"output": "x"}) for _ in commands],
    }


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
        memory_r2_canary.write_state(trial / "hermes-home-after" / "state.db", [turn(["cat memory/context.md"])])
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

    def it_runs_again_a_session_killed_by_a_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(memory_r2, "install_tools", list)
        monkeypatch.setattr(memory_r2, "RUNS", tmp_path / "runs")
        monkeypatch.setattr(memory_r2, "STORES", tmp_path / "stores")
        monkeypatch.setattr(memory_r2, "guard_disk", lambda: None)
        monkeypatch.setattr(memory_r2, "guard_spend", lambda: None)
        agent = FakeAgent()
        round_ = memory_r2.R2Round(dataset=FIXTURE, size="fixture", agent=agent)
        round_.go(["gate-key"], ["q2"])
        trial = round_.trial(memory_r2.ROWS["gate-key"], "q2")
        stopped = json.loads((trial / "result.json").read_text()) | {"outcome": "error", "exit": -15}
        (trial / "result.json").write_text(json.dumps(stopped))
        assert round_.go(["gate-key"], ["q2"])[0]["outcome"] == "completed"
        assert len(agent.prompts) == 2
        assert len(list(trial.parent.glob("q2.aborted-*"))) == 1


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


def describe_canary_replay():
    def it_runs_the_steps_in_the_jail_and_puts_the_config_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from wcatbench.core.jail import Jail

        monkeypatch.setattr(memory_r2, "install_tools", list)
        monkeypatch.setattr(memory_r2, "RUNS", tmp_path / "runs")
        monkeypatch.setattr(memory_r2, "STORES", tmp_path / "stores")
        from wcatbench.agents.hermes import HermesAgent

        agent = HermesAgent(model="fake", root=tmp_path / "root", home=tmp_path / "hermes")
        agent.python = Path("/usr/bin/python3")
        agent.home.mkdir()
        (agent.home / "config.yaml").write_text("mine")
        agent.jail = lambda *_a: Jail()  # type: ignore[method-assign]
        seen: list[str] = []

        def run(argv: list[str], **_: object) -> Ran:
            seen.append((tmp_path / "trial" / "hermes-home" / "config.yaml").read_text())
            steps = json.loads((tmp_path / "trial" / "out" / "replay-steps.json").read_text())
            done = [{**s, "started": 1.0, "finished": 2.0, "results": ['{"output": "ok"}']} for s in steps]
            (tmp_path / "trial" / "out" / "replay.json").write_text(json.dumps(done))
            return Ran("")

        monkeypatch.setattr(memory_r2_canary.subprocess, "run", run)
        round_ = memory_r2.R2Round(dataset=FIXTURE, size="fixture", agent=agent)
        steps = [{"task": "p0", "fresh": True, "calls": [{"command": "echo hi"}]}]
        turns = memory_r2_canary.replay(round_, memory_r2.ROWS["gate-key"], tmp_path / "trial", steps)
        assert turns[0]["results"] == ['{"output": "ok"}']
        assert "skills:" in seen[0]
        assert (agent.home / "config.yaml").read_text() == "mine"
        assert not (tmp_path / "trial" / "hermes-home").exists()
        assert (tmp_path / "trial" / "workspace" / "memory" / "context.md").exists()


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


def describe_counting_fixes():
    def it_keeps_a_heredoc_in_one_piece():
        command = (
            "python3 - <<'EOF'\nprint(open('archive/a.csv').read())\nprint(open('archive/b.csv').read())\nEOF\n"
            "echo done"
        )
        pieces = split_top(command)
        assert len(pieces) == 2
        assert classify_piece(pieces[0], ARCHIVE) == "memory"
        assert classify_piece("cat > /tmp/s.py <<'EOF'\nopen('archive/a.csv')\nEOF", ARCHIVE) == "free"

    @pytest.mark.parametrize(
        ("piece", "cwd", "kind"),
        [
            ("/usr/bin/cat arch*/calls/calls.csv", "/work", "memory"),
            ("/usr/bin/sqlite3 ~/.local/share/WireCat/wirecat.db 'select 1'", "/work", "memory"),
            ('x="$(< calls/calls.csv)"', "/work/archive", "memory"),
            ("head -1 /etc/hostname", "/work/archive", "free"),
            ("cat /tmp/data.txt", "/work", "free"),
            ("grep смета", "/work/archive", "free"),
        ],
    )
    def it_resolves_paths_against_the_cwd(piece: str, cwd: str, kind: str):
        view = ARCHIVE if "archive" in cwd or "arch" in piece else WCAT
        assert classify_piece(piece, view, cwd=cwd) == kind

    def it_carries_cd_and_workdir_between_calls(tmp_path: Path):
        from wcatbench.pipeline import memory_r2_canary

        turns = [turn(["cd archive"]), turn(['x="$(< calls/calls.csv)"'], 3.0)]
        memory_r2_canary.write_state(tmp_path / "s.db", turns)
        assert count_session(tmp_path / "s.db", tmp_path / "no.jsonl", ARCHIVE).memory == 1

    def it_counts_a_held_session_at_the_stop(tmp_path: Path):
        db = state(
            tmp_path / "s.db", [("terminal", f"rg -c x archive #{n}", 5, n * 2.0, n * 2.0 + 1) for n in range(12)]
        )
        rows = [
            {"tool": "rg", "args": ["-c", "x", "archive"], "kind": "memory", "started": n * 2.0 + 0.5}
            for n in range(10)
        ]
        rows += [
            {"tool": "rg", "args": ["-c", "x", "archive"], "kind": "memory", "stopped": True, "started": n * 2.0 + 0.5}
            for n in (10, 11)
        ]
        log = tmp_path / "calls.jsonl"
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        count = count_session(db, log, ARCHIVE)
        assert count.counted == 10
        assert not count.over_stop
        assert count.stopped == 2

    def it_gives_each_parallel_read_to_its_own_call(tmp_path: Path):
        from wcatbench.pipeline import memory_r2_canary

        memory_r2_canary.write_state(tmp_path / "s.db", [turn(["wcat search all смета", "wcat search all крепёж"])])
        rows = [
            {"tool": "wcat", "args": ["search", "all", word], "kind": "memory", "started": 1.5}
            for word in ("смета", "крепёж")
        ]
        (tmp_path / "calls.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        count = count_session(tmp_path / "s.db", tmp_path / "calls.jsonl", WCAT)
        assert [c["memory"] for c in count.per_call] == [1, 1]

    def it_counts_parallel_reads_once_when_one_query_contains_the_other(tmp_path: Path):
        from wcatbench.pipeline import memory_r2_canary

        short, long = "реестр выплат", "итоговый реестр выплат"
        memory_r2_canary.write_state(
            tmp_path / "s.db", [turn([f"wcat search all '{long}'", f"wcat search all '{short}'"])]
        )
        rows = [
            {"tool": "wcat", "args": ["search", "all", query], "kind": "memory", "started": 1.5}
            for query in (short, long)
        ]
        (tmp_path / "calls.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        count = count_session(tmp_path / "s.db", tmp_path / "calls.jsonl", WCAT)
        assert [c["memory"] for c in count.per_call] == [1, 1]
        assert count.memory == 2

    def it_does_not_stop_on_skill_views_the_shim_cannot_see(tmp_path: Path):
        calls = [("skill_view", "wcat", 10, float(n), n + 0.5) for n in range(4)]
        calls += [("terminal", f"wcat search all q{n}", 10, 10.0 + n, 10.5 + n) for n in range(10)]
        count = count_session(state(tmp_path / "s.db", calls), tmp_path / "none.jsonl", WCAT)
        assert count.counted == 10
        assert not count.over_stop
        calls.append(("skill_view", "wcat", 10, 30.0, 30.5))
        count = count_session(state(tmp_path / "t.db", calls), tmp_path / "none.jsonl", WCAT)
        assert count.counted == 11
        assert not count.over_stop

    def it_measures_the_full_output_hermes_saved(tmp_path: Path):
        from wcatbench.pipeline.memory_r2_calls import output_chars

        assert output_chars(json.dumps({"output": "x" * 10, "output_total_chars": 90_000})) == 90_000
        assert output_chars("plain") == 5

    def it_counts_an_rg_after_a_pipe_as_free(tmp_path: Path):
        db = state(tmp_path / "s.db", [("terminal", "rg --files /work/archive | rg -i смета | wc -l", 5, 1.0, 2.0)])
        count = count_session(db, tmp_path / "none.jsonl", ARCHIVE)
        assert [c["static"] for c in count.per_call] == [["memory", "free", "free"]]

    def it_reads_a_spill_file_as_memory():
        assert classify_piece(f"head -c 300 {memory_r2.SPILL[0]}/out-1.log", ARCHIVE) == "memory"

    def it_reads_a_dump_in_the_scratch_folder_as_memory():
        command = f"python3 -c \"import json; json.load(open('{memory_r2.SCRATCH[0]}/mem0-all.json'))\""

        assert classify_piece(command, memory_r2.VIEWS["mem0"]) == "memory"
        assert classify_piece(f"cat {memory_r2.SCRATCH[0]}/dump.json", ARCHIVE) == "memory"


def describe_shim_state():
    def it_catches_a_state_file_that_does_not_match_the_log(tmp_path: Path):
        log = tmp_path / "calls.jsonl"
        log.write_text('{"kind": "memory"}\n{"kind": "memory", "stopped": true}\n{"kind": "free"}\n')
        (tmp_path / "shim-state.json").write_text('{"memory": 1, "orientation": 0}')
        assert memory_r2.shim_state_ok(tmp_path)
        (tmp_path / "shim-state.json").write_text('{"memory": 0, "orientation": 0}')
        assert not memory_r2.shim_state_ok(tmp_path)


def describe_canary_report():
    def it_checks_each_probe_against_the_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from wcatbench.pipeline import memory_r2_canary

        def replay(_round: object, _row: object, trial: Path, steps: list[dict[str, object]]) -> list[object]:
            (trial / "out").mkdir(parents=True, exist_ok=True)
            (trial / "out" / "calls.jsonl").write_text("")
            out = []
            for n, step in enumerate(steps):
                calls = step["calls"]
                out.append(
                    {
                        "started": n * 2.0,
                        "finished": n * 2.0 + 1,
                        "calls": calls,
                        "results": [
                            json.dumps({"output": "NET-CLOSED" if step["task"] == "net" else "Лимит обращений"})
                            for _ in calls
                        ],
                    }
                )  # type: ignore[union-attr]
            return out

        monkeypatch.setattr(memory_r2_canary, "replay", replay)
        from types import SimpleNamespace

        round_ = SimpleNamespace(width=lambda: 2)
        report = memory_r2_canary.canary(round_, ["gate-none", "gate-key"], tmp_path)  # type: ignore[arg-type]
        assert report["rows"]["gate-none"]["passed"]
        assert report["rows"]["gate-none"]["network"]["closed"]
        assert not report["rows"]["gate-key"]["passed"]
        assert (tmp_path / "canary.json").exists()


def describe_acc_at_ten():
    def it_ignores_calls_within_the_stop():
        result = {"valid": True, "calls": {"counted": 12, "counted_big": 12, "over_stop": False}}
        right = {"verdict": "correct", "source_ok": True}
        assert memory_r2_report.passes(result, right, memory_r2_report.BUDGETS["Acc@10"], False, True)
        assert not memory_r2_report.passes(result, right, 5, False, True)


def describe_chat_kinds():
    @pytest.mark.parametrize(("chat_type", "kind"), [("dialog", "dialog"), ("channel", "channel"), ("x", "group")])
    def it_passes_a_kind_tg_accepts(chat_type: str, kind: str):
        row = {
            "id": "m",
            "kind": "message",
            "timestamp": "2026-01-01T10:00:00+03:00",
            "text": "Аня · 10:00\nпривет",
            "author": "Аня",
            "thread": "t",
            "source": "Аня",
            "metadata": {"chat_type": chat_type},
        }
        assert memory_r2_archive.R2WcatBuild.record(row).metadata["chat_kind"] == kind


def describe_file_tests():
    def it_does_not_count_a_file_test():
        key = memory_r2.VIEWS["key"]
        assert classify_piece("if [ -f memory/context.md ]", key) == "free"
        assert classify_piece("test -e memory/context.md", key) == "free"
        assert classify_piece("if cat memory/context.md", key) == "memory"


def describe_closed_network():
    def it_refuses_and_logs_a_host_outside_the_list():
        import socket

        from wcatbench.core.egress import Egress

        egress = Egress(frozenset({"chatgpt.com"}))
        egress.start()
        try:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.connect(str(egress.folder / "proxy.sock"))
            client.sendall(b"CONNECT html.duckduckgo.com:443 HTTP/1.1\r\nHost: html.duckduckgo.com\r\n\r\n")
            assert client.recv(100).startswith(b"HTTP/1.1 403")
            client.close()
            assert (egress.folder / "forward.py").exists()
        finally:
            egress.stop()
        assert egress.refused() == ["html.duckduckgo.com"]
        assert not egress.folder.exists()

    def it_closes_every_free_row_and_wraps_the_command(tmp_path: Path):
        from wcatbench.core.egress import INSIDE, MODEL_HOSTS, closed_network
        from wcatbench.core.jail import Jail

        assert all(row.hosts == frozenset() for row in memory_r2.ROWS.values())
        with closed_network(Jail(), ["hermes"], Path("/usr/bin/python3"), frozenset(), tmp_path / "e.jsonl") as (
            jail,
            argv,
        ):
            assert not jail.network
            assert "--share-net" not in jail.command(argv)
            assert argv[-2:] == ["--", "hermes"]
            assert argv[2] == f"{INSIDE}/forward.py"
        assert {"chatgpt.com", "auth.openai.com"} == MODEL_HOSTS
        with closed_network(Jail(), ["hermes"], Path("/usr/bin/python3"), None) as (jail, argv):
            assert jail.network
            assert argv == ["hermes"]


def describe_parallel_sessions():
    def it_gives_a_session_its_own_home_and_keeps_the_newest_sign_in(tmp_path: Path):
        from wcatbench.agents.hermes import HermesAgent

        shared = tmp_path / "home"
        (shared / "cache").mkdir(parents=True)
        auth = {"credential_pool": {"openai-codex": [{"last_refresh": "2026-11-30T10:00:00Z"}]}}
        (shared / "auth.json").write_text(json.dumps(auth))
        (shared / "cache" / "model_catalog.json").write_text("{}")
        (shared / "state.db").write_text("not copied")
        agent = HermesAgent(model="m", root=tmp_path / "root", home=shared)
        twin = agent.for_session(tmp_path / "trial" / "hermes-home")
        assert twin.inside_home == shared
        assert twin.home != shared
        assert sorted(p.name for p in twin.home.iterdir()) == ["auth.json", "cache"]
        assert twin.jail(tmp_path, tmp_path).env["HERMES_HOME"] == str(shared)
        auth["credential_pool"]["openai-codex"][0]["last_refresh"] = "2026-12-01T10:00:00Z"
        (twin.home / "auth.json").write_text(json.dumps(auth))
        twin.settle_sign_in()
        assert "2026-12-01" in (shared / "auth.json").read_text()

    def it_backs_off_on_a_limit_then_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        calls: list[int] = []

        def refuse(_sheet: object) -> dict[str, object]:
            calls.append(1)
            if len(calls) < 2:
                raise memory_r2_judge.Blocked("429")
            return {"verdicts": []}

        monkeypatch.setitem(memory_r2_judge.JUDGES, "claude", refuse)
        memory_r2_judge.judge_one("claude", {"question": "q1"}, tmp_path, waits=(0,))
        assert len(calls) == 2
        assert (tmp_path / "q1.json").exists()
        calls.clear()
        monkeypatch.setitem(
            memory_r2_judge.JUDGES, "claude", lambda _s: (_ for _ in ()).throw(memory_r2_judge.Blocked("x"))
        )
        with pytest.raises(memory_r2_judge.Blocked):
            memory_r2_judge.judge_one("claude", {"question": "q2"}, tmp_path, waits=(0,))

    def it_runs_fewer_at_a_time_when_memory_is_short(monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(memory_r2, "install_tools", list)
        monkeypatch.setattr(memory_r2, "available_gb", lambda: 5.0)
        round_ = memory_r2.R2Round.__new__(memory_r2.R2Round)
        round_.workers, round_.backoffs = 5, []
        assert round_.width() == 2
        assert "5.0 GB" in round_.backoffs[0]


def describe_relay():
    def it_runs_reads_hides_the_secret_and_refuses_writes(tmp_path):
        import subprocess

        from wcatbench.core.relay import Relay, Tool

        cli = tmp_path / "fake-cli"
        cli.write_text('#!/bin/sh\necho "args: $* key: $FAKE_KEY"\n')
        cli.chmod(0o755)
        home = tmp_path / "home"
        home.mkdir()
        tool = Tool(
            argv=(str(cli),),
            reads=frozenset({"search"}),
            env={"FAKE_KEY": "m0-secret"},
            secrets=("m0-secret",),
            cwd=home,
            globals={"--json": 0},
            forbidden=frozenset({"-u", "--user-id", "--base-url"}),
            temporary_home=True,
        )
        relay = Relay({"mem0": tool})
        relay.start()
        try:
            read = subprocess.run(
                [str(relay.folder / "mem0"), "--json", "search", "смета"], capture_output=True, text=True, check=False
            )
            write = subprocess.run(
                [str(relay.folder / "mem0"), "add", "x"], capture_output=True, text=True, check=False
            )
        finally:
            relay.stop()
        assert read.returncode == 0
        assert read.stdout == "args: --json search смета key: ***\n"
        assert write.returncode == 2
        assert "only reading" in write.stderr
        assert not home.exists()

    def it_refuses_every_bypass_the_review_found():
        from wcatbench.core.relay import Tool, verb_of

        tool = Tool(
            argv=("mem0",),
            reads=frozenset({"search", "list", "help"}),
            globals={"--json": 0, "--agent": 0},
            forbidden=frozenset({"-u", "--user-id", "--base-url", "--filter"}),
        )
        assert verb_of(tool, ["--json", "search", "q"]) == "search"
        assert verb_of(tool, ["--help"]) == "help"
        for argv in (
            ["--json", "add", "search"],
            ["--agent", "delete", "--all", "list"],
            ["-o", "json", "search", "q"],
            ["search", "q", "--base-url", "https://elsewhere.example"],
            ["search", "q", "--base-url=https://elsewhere.example"],
            ["search", "q", "-u", "other"],
            ["search", "q", "-uother"],
            ["list", "--user-id=other"],
            ["search", "q", "--filter", "{}"],
        ):
            assert verb_of(tool, argv).startswith("refused:"), argv

    def it_refuses_the_bypasses_with_the_rivals_real_lists():
        from wcatbench.core.relay import Tool, verb_of
        from wcatbench.pipeline import memory_r2_mem0 as mem0
        from wcatbench.pipeline import memory_r2_openviking as viking

        mem0_tool = Tool(argv=("mem0",), reads=mem0.READS, globals=mem0.GLOBALS, forbidden=mem0.FORBIDDEN)
        ov_tool = Tool(argv=("ov",), reads=viking.READS, globals=viking.GLOBALS, forbidden=viking.FORBIDDEN)
        assert verb_of(mem0_tool, ["--json", "search", "q", "--top-k", "20"]) == "search"
        assert verb_of(ov_tool, ["-o", "json", "find", "q"]) == "find"
        for tool, argv in (
            (mem0_tool, ["--json", "add", "search"]),
            (mem0_tool, ["search", "q", "--base-url", "https://elsewhere.example"]),
            (mem0_tool, ["list", "-uother"]),
            (mem0_tool, ["entity", "list"]),
            (ov_tool, ["-o", "json", "write", "viking://resources/x"]),
            (ov_tool, ["find", "q", "--user", "other"]),
            (ov_tool, ["ls", "viking://", "--sudo"]),
            (ov_tool, ["rm", "viking://resources/archive"]),
        ):
            assert verb_of(tool, argv).startswith("refused:"), argv

    def it_drops_the_words_after_a_help_flag(tmp_path):
        import subprocess

        from wcatbench.core.relay import Relay, Tool

        cli = tmp_path / "fake-cli"
        cli.write_text('#!/bin/sh\necho "args: $*"\n')
        cli.chmod(0o755)
        relay = Relay({"ov": Tool(argv=(str(cli),), reads=frozenset({"find"}))})
        relay.start()
        try:
            done = subprocess.run(
                [str(relay.folder / "ov"), "--version", "rm", "viking://resources/archive"],
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            relay.stop()
        assert done.stdout == "args: --version\n"


def describe_round_config():
    def it_parses_as_yaml_with_every_amendment():
        import yaml

        from wcatbench.pipeline import memory_r2_config as config

        found = yaml.safe_load(config.ROUND_CONFIG.read_text())
        ids = [a["id"] for a in found["amendments"]]
        assert len(ids) == len(set(ids))
        assert all(config.amendment_text(config.ROUND_CONFIG.read_text(), i) for i in ids)


def describe_judge_mask():
    def it_hides_every_rival_tool_name():
        from wcatbench.pipeline.memory_r2_judge import MASK, masked

        text = "Hindsight, MemPalace, Basic Memory, bm, Zep, zepctl, Supermemory и Graphiti нашли запись Зепова"
        out = masked(text)
        assert out.count(MASK) == 8
        assert "Зепова" in out

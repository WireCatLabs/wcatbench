import json

from wcatbench.pipeline import setup_gates as gates

CORPUS = {
    "r1": "2025-12-25 · Telegram, чат «Выплаты авторам»\nЕлизавета Громова: итоговый реестр уйдёт в банк в 9:40",
    "r2": "Илья: смета на новый облачный кластер для основного сервиса выросла до 22 000 ₽",
    "r3": "Александр Пчёлкин: штробление отменили, проводку проложат поверх стены в кабель-канале",
    "r4": "Ольга Титова: кто-нибудь сверьте остатки на счёте эквайринга",
    "r5": "Встреча в 9:40 у входа",
    "r6": "Созвон в 9:40, повестка позже",
    "r7": "Обед в 9:40",
    "r8": "Планёрка в 9.40",
}
PLAN = {
    "k01": {"type": "single", "value_forms": ["9:40", "9.40"], "evidence": ["r1"]},
    "k02": {"type": "update", "value_forms": ["22 000", "22000"], "evidence": ["r2"]},
    "k03": {
        "type": "cancel",
        "evidence": ["r3"],
        "evidence_specs": [{"states": "Александр Пчёлкин указал, что штробление отменили и проводку проложат поверх"}],
    },
    "k04": {"type": "single", "value_forms": ["счёт эквайринга"], "evidence": ["r4"]},
    "k05": {"type": "unanswerable", "evidence": []},
}
TEMPLATE = "# Memory Bank\n\nEvidence rules: messages, mail and transcripts remain source-only.\n"


def needles():
    return gates.needles(PLAN, gates.corpus_texts({"id": k, "text": v} for k, v in CORPUS.items()))


def judged(items, config=None, row="rival"):
    exported = gates.Exported(items, "test") if items is not None else None
    return gates.judge_store(row, needles(), exported, sum(map(len, CORPUS.values())), config or gates.GateConfig())


def describe_normalise():
    def it_folds_case_yo_spaces_thousands_and_times():
        assert gates.normalise("Счёт 22 000 в 9.40") == "счет 22000 в 9:40"

    def it_keeps_a_time_apart_from_the_next_number():
        assert gates.normalise("в 9:40\n2025-12-25") == "в 9:40 2025-12-25"


def describe_needles():
    def it_skips_unanswerable_keys():
        assert [n.id for n in needles()] == ["k01", "k02", "k03", "k04"]

    def it_matches_a_form_the_record_words_its_own_way():
        assert gates.Form.of("счёт эквайринга").spots(gates.normalise("остатки на счёте эквайринга"))

    def it_needs_an_anchor_for_a_form_common_in_the_corpus():
        k01 = next(n for n in needles() if n.id == "k01")
        assert k01.components[0].anchors
        assert not k01.held([gates.normalise("Совещание в 9:40")])[0]
        assert k01.held([gates.normalise("Громова: реестр уйдёт в банк в 9:40")])[0]

    def it_proves_a_cancellation_by_its_record_words_not_by_the_verb():
        k03 = next(n for n in needles() if n.id == "k03")
        assert k03.needed == 2
        assert not k03.held([gates.normalise("Релиз отменили")])[0]
        assert k03.held([gates.normalise(CORPUS["r3"])])[0]


def describe_store_gate():
    def it_passes_the_raw_corpus_the_positive_control():
        result = judged(list(CORPUS.values()))
        assert result["hits"] == 4
        assert result["passed"]

    def it_blocks_a_store_with_zero_coverage():
        result = judged([TEMPLATE * 3])
        assert result["hits"] == 0
        assert not result["gates"]["coverage"]["ok"]
        assert result["gates"]["volume"]["ok"]
        assert not result["passed"]

    def it_blocks_an_empty_store_on_volume():
        result = judged([])
        assert not result["gates"]["volume"]["ok"]
        assert not result["passed"]

    def it_fails_closed_when_the_store_cannot_be_read():
        result = gates.judge_store("x", needles(), None, 100, gates.GateConfig(), "no exporter")
        assert not result["passed"]
        assert "no exporter" in result["gates"]["coverage"]["detail"]

    def it_lets_a_reasoned_waiver_pass_and_keeps_its_reason():
        config = gates.GateConfig(waivers={"gate-none": {"all": "control row: no memory by design"}})
        result = judged(None, config, row="gate-none")
        assert result["passed"]
        assert result["gates"]["coverage"]["waived"] == "control row: no memory by design"
        assert "waived: control row" in gates.summary(result)

    def it_ignores_a_waiver_without_a_reason():
        config = gates.GateConfig(waivers={"rival": {"coverage": " "}})
        assert not judged([TEMPLATE], config)["passed"]

    def it_writes_totals_only_for_a_heldout_set(tmp_path):
        result = judged(list(CORPUS.values()))
        gates.write_coverage(result, tmp_path / "open.json", heldout=False)
        gates.write_coverage(result, tmp_path / "held.json", heldout=True)
        assert "per_key" in json.loads((tmp_path / "open.json").read_text())
        held = json.loads((tmp_path / "held.json").read_text())
        assert "per_key" not in held
        assert "k01" not in (tmp_path / "held.json").read_text()

    def it_reads_volume_ranges_and_waivers_from_the_round_file(tmp_path):
        path = tmp_path / "gates.json"
        path.write_text(
            json.dumps(
                {
                    "coverage_min": 0.8,
                    "volume": {"default": [0.1, 2], "big": [1, 9]},
                    "waivers": {"gate-none": {"all": "control"}},
                    "pilot": {
                        "max_questions": 3,
                        "waived_families": {"retest-": "AM-21"},
                        "bounds": {"refusals_max": 1},
                    },
                }
            )
        )
        config = gates.GateConfig.load(path)
        assert config.volume == {"big": (1.0, 9.0)}
        assert config.volume_default == (0.1, 2)
        assert config.pilot_waiver("retest-3.10.20") == "AM-21"
        assert config.pilot_waiver("rivals-2") == ""
        assert config.bounds.refusals_max == 1


def session(question, answer, memory=3, orientation=1, chars=2000, stopped=0, over=False):
    calls = [{"memory": 1, "orientation": 0, "chars": chars} for _ in range(memory)]
    return {
        "question": question,
        "answer": answer,
        "calls": {"memory": memory, "orientation": orientation, "stopped": stopped, "over_stop": over},
        "per_call": [{"memory": 0, "orientation": orientation, "chars": 1900}, *calls],
    }


def reply(output, code=0, error=None, command=None):
    """A terminal reply as Hermes stores it, with the command `tool_outputs` attaches."""
    wrapped = {"output": output, "exit_code": code, "error": error}
    return json.dumps(wrapped | ({"command": command} if command else {})) + "\n"


ZEP_ERROR = reply("Error: --limit is not supported with scope auto", 1)
REFUSED = reply("zepctl observation list: this benchmark allows only reading memory", 2)


def failing(checks):
    return {c["name"] for c in checks if not c["ok"]}


def describe_pilot_checks():
    bounds = gates.PilotBounds()

    def it_passes_a_healthy_pilot():
        sessions = [session("k02", "22 000 ₽, Илья в чате"), session("k08", "Рустам Гаджиев")]
        checks = gates.pilot_checks(sessions, {"k02": "", "k08": ""}, {"k02": True}, {"k02", "k08"}, bounds)
        assert failing(checks) == set()

    def it_fails_an_empty_store_where_every_answer_is_not_found():
        # memory-bank-b: "not found" in all 93 sessions, 0 right (HAR-2).
        sessions = [session("k01", "Не нашёл. В memory-bank/ нет записей"), session("k02", "Не нашёл.")]
        checks = gates.pilot_checks(sessions, {}, {}, {"k01", "k02"}, bounds)
        assert {
            "not every answerable question answered «not found»",
            "at least one answerable question judged right",
        } <= failing(checks)

    def it_fails_a_pilot_of_unanswerable_questions_only():
        sessions = [session("k17", "Не нашёл"), session("k18", "Не нашёл")]
        assert "the pilot asks an answerable question" in failing(gates.pilot_checks(sessions, {}, {}, set(), bounds))

    def it_fails_help_reads_refusals_and_a_repeated_error():
        # zep-a k02: 12 orientation calls, 2 searches printing 47 characters, the same error and refusals (HAR-1).
        sessions = [
            session("k01", "Не нашёл: лимит исчерпан", memory=2, orientation=12, chars=47, stopped=1),
            session("k02", "Не нашёл", memory=4, orientation=11, chars=47, stopped=3, over=True),
        ]
        replies = {"k01": ZEP_ERROR * 4 + REFUSED * 3, "k02": ZEP_ERROR * 2}
        assert {
            "relay refusals within the bound",
            "no error repeated within a session",
            "tool errors in few sessions",
            "sessions within the call stop",
            "memory calls, not orientation, carry the session",
            "memory calls return output",
        } <= failing(gates.pilot_checks(sessions, replies, {}, {"k01", "k02"}, bounds))

    def it_folds_numbers_and_quotes_so_one_error_counts_once():
        lines = gates.error_lines(
            reply("Error: timeout after 120 s for 'a'", 1) + reply("Error: timeout after 95 s for 'b'", 1)
        )
        assert list(lines.values()) == [2]

    def it_counts_only_failed_calls_not_the_word_error_in_a_memory():
        replies = reply("Смета: ошибка в расчёте, error margin 5%") + reply("Usage: bm tool [OPTIONS]")
        assert gates.error_lines(replies) == {}
        loop = "[Tool loop warning: same_tool_failure_warning; count=3; terminal has failed 3 times]\n"
        assert list(gates.error_lines(loop + reply("", 0, "timeout")).values()) == [1, 1]

    def it_takes_a_search_with_no_match_for_an_empty_result_not_an_error():
        # ceiling pilot on v3-lb10: rg exits 1 with no output when nothing matches
        empty = (
            reply("", 1, command="rg -n 'caffrin' archive")
            + reply("/work", 1, command="pwd; rg -l x archive | grep -v y")
            + reply("/work", 1, command='pwd && rg -n -i "change freeze|phase 2.*freeze" archive')
        )
        assert gates.error_lines(empty) == {}
        assert list(gates.error_lines(reply("rg: regex parse error", 2, command="rg '('")).values()) == [1]

    def it_still_counts_a_memory_cli_exit_1_after_a_search():
        assert gates.error_lines(reply("Usage: bm grep [OPTIONS]", 1, command="rg x archive; bm grep")) != {}
        assert gates.error_lines(reply("profile required", 1, command="wcat search all x")) != {}
        assert gates.error_lines(reply("", 1)) != {}


def pilot_folder(tmp_path, passed=True):
    folder = tmp_path / "stage-1-rivals"
    folder.mkdir()
    (folder / "results.jsonl").write_text('{"row": "rival"}\n')
    run = gates.run_id(folder)
    rows = {"rival": {"passed": passed, "checks": []}, "wcat-b": {"passed": True, "checks": []}}
    (folder / "pilot.json").write_text(json.dumps({"run": run, "dataset": "/data/1x", "rows": rows}))
    return folder, run


def describe_pilot_review():
    def it_blocks_a_full_stage_with_no_pilot(tmp_path):
        problems, _ = gates.pilot_problems(tmp_path / "none" / "pilot.json", ["rival"], "/data/1x")
        assert len(problems) == 1
        assert "no pilot" in problems[0]

    def it_blocks_when_the_review_is_missing(tmp_path):
        folder, _ = pilot_folder(tmp_path)
        problems, _ = gates.pilot_problems(folder / "pilot.json", ["rival"], "/data/1x")
        assert any("no pilot review" in p for p in problems)

    def it_blocks_a_review_of_another_run_or_without_go(tmp_path):
        folder, _ = pilot_folder(tmp_path)
        (folder / "PILOT-REVIEW.md").write_text("reviewer: fresh agent\nrun: stage-1@000000000000\n- rival: NO-GO\n")
        problems, _ = gates.pilot_problems(folder / "pilot.json", ["rival"], "/data/1x")
        assert any("does not cite the pilot run" in p for p in problems)
        assert any("not GO" in p for p in problems)

    def it_passes_a_named_review_that_says_go_per_row(tmp_path):
        folder, run = pilot_folder(tmp_path)
        (folder / "PILOT-REVIEW.md").write_text(f"reviewer: fresh agent\nrun: {run}\n- rival: GO\n- wcat-b: GO\n")
        assert gates.pilot_problems(folder / "pilot.json", ["rival", "wcat-b"], "/data/1x") == ([], {})

    def it_needs_a_reasoned_exception_when_automatic_checks_failed(tmp_path):
        folder, run = pilot_folder(tmp_path, passed=False)
        review = folder / "PILOT-REVIEW.md"
        review.write_text(f"reviewer: fresh agent\nrun: {run}\n- rival: GO\n")
        problems, _ = gates.pilot_problems(folder / "pilot.json", ["rival"], "/data/1x")
        assert any("no `GO exception" in p for p in problems)
        review.write_text(f"reviewer: fresh agent\nrun: {run}\n- rival: GO exception: both pilot keys are hard\n")
        problems, exceptions = gates.pilot_problems(folder / "pilot.json", ["rival"], "/data/1x")
        assert problems == []
        assert exceptions == {"rival": "exception: both pilot keys are hard"}

    def it_blocks_a_pilot_on_other_data_or_without_the_row(tmp_path):
        folder, run = pilot_folder(tmp_path)
        (folder / "PILOT-REVIEW.md").write_text(f"reviewer: x\nrun: {run}\n- rival: GO\n")
        problems, _ = gates.pilot_problems(folder / "pilot.json", ["rival", "mem0-b"], "/data/10x")
        assert any("not /data/10x" in p for p in problems)
        assert any("rows missing from the pilot" in p for p in problems)

    def it_records_per_row_checks_and_the_run_id(tmp_path):
        folder = tmp_path / "stage-1"
        folder.mkdir()
        (folder / "results.jsonl").write_text("{}\n")
        results = [
            {"row": "rival", **session("k01", "Не нашёл")},
            {"row": "rival", **session("k02", "Не нашёл")},
        ]
        verdicts = {"claude": {("rival", "k01"): {"verdict": "wrong"}}, "gpt": {}}
        pilot = gates.pilot_record(folder, "/data/1x", results, verdicts, {}, {"k01", "k02"}, gates.PilotBounds())
        assert pilot["run"].startswith("stage-1@")
        assert not pilot["rows"]["rival"]["passed"]
        waived = gates.pilot_record(
            folder, "/data/1x", results, verdicts, {}, {"k01"}, gates.PilotBounds(), {"rival": "control: no memory"}
        )
        assert waived["rows"]["rival"] == {**waived["rows"]["rival"], "passed": True, "waived": "control: no memory"}

    def it_never_passes_a_row_with_an_invalid_session_not_even_by_waiver_or_exception(tmp_path):
        folder = tmp_path / "rivals-pilot"
        folder.mkdir()
        (folder / "results.jsonl").write_text("{}\n")
        results = [
            {"row": "rival", **session("k01", "15 March"), "valid": True},
            {"row": "rival", **session("k02", "15 March"), "valid": False},
        ]
        verdicts = {"claude": {("rival", "k01"): {"verdict": "correct"}, ("rival", "k02"): {"verdict": "correct"}}}
        pilot = gates.pilot_record(
            folder, "/data/1x", results, verdicts, {}, {"k01", "k02"}, gates.PilotBounds(), {"rival": "control"}
        )
        assert pilot["rows"]["rival"]["passed"] is False
        assert pilot["rows"]["rival"]["invalid"] == ["k02"]
        (folder / "pilot.json").write_text(json.dumps(pilot))
        (folder / "PILOT-REVIEW.md").write_text(f"reviewer: x\nrun: {pilot['run']}\n- rival: GO exception: fine\n")
        problems, _ = gates.pilot_problems(folder / "pilot.json", ["rival"], "/data/1x")
        assert any("invalid pilot sessions k02" in p for p in problems)

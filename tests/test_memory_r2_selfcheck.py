import json
import sys
from pathlib import Path

import pytest

from wcatbench.core import watchdog
from wcatbench.pipeline import memory_r2_config as config
from wcatbench.pipeline import memory_r2_expect as expect
from wcatbench.pipeline import memory_r2_provenance as provenance
from wcatbench.pipeline import memory_r2_report as report

EMBEDDER_DOWN = '{"ok":false,"error":{"code":"UNAVAILABLE","message":"Upstream model service unavailable"}}'
FIXTURE = Path(__file__).parent / "fixtures" / "memory_r2_tiny"
TYPES = {"q1": "single", "q2": "single", "q3": "unanswerable"}


def call(command, chars=3000, memory=1):
    return {"tool": "terminal", "command": command, "memory": memory, "chars": chars}


def result(row, question, calls, counted=None, seconds=30.0, tokens=30_000, web=()):
    return {
        "row": row,
        "question": question,
        "outcome": "completed",
        "valid": True,
        "seconds": seconds,
        "usage": {"input_tokens": tokens},
        "calls": {"counted": len(calls) if counted is None else counted, "counted_big": 0, "over_stop": False},
        "per_call": calls,
        "web": list(web),
    }


def ov_session(question, broken=False):
    if broken:
        return result("ov-b", question, [call("ov find 'x'", 300), call("ov grep 'x'", 9000), call("ov grep 'y'")])
    return result("ov-b", question, [call("ov -o json find 'x'", 30_000), call("ov read viking://a", 1500)])


def run(name, broken=False, flip_gate=False, flip_row=False, gate_none_q1=False, web=False):
    """Twelve questions so the command mix is compared; q3 is unanswerable."""
    questions = [f"q{n}" for n in range(1, 13)]
    results, verdicts = [], {}
    for q in questions:
        results.append(ov_session(q, broken))
        results.append(result("gate-key", q, [call("sed -n 1,40p memory/context.md", 800)]))
        results.append(result("gate-none", q, [], web=["google.com"] if web and q == "q2" else ()))
        right_none = q == "q3" or (gate_none_q1 and q == "q1")
        verdicts[("ov-b", q)] = {"verdict": "wrong" if flip_row and q == "q1" else "correct", "source_ok": True}
        verdicts[("gate-key", q)] = {"verdict": "wrong" if flip_gate and q == "q2" else "correct", "source_ok": True}
        verdicts[("gate-none", q)] = {"verdict": "correct" if right_none else "no_data", "source_ok": False}
    replies = {("ov-b", q): EMBEDDER_DOWN if broken else "ok" for q in questions}
    types = {q: TYPES.get(q, "single") for q in questions}
    return expect.Run(name, results, {"claude": verdicts, "gpt": verdicts}, replies, types)


@pytest.fixture
def reference():
    return expect.derive([run("r1"), run("r2"), run("r3")])


def kinds(found):
    return sorted({d["kind"] for d in found})


class DescribeVerbs:
    def it_names_a_cli_by_its_subcommand_past_global_flags(self):
        assert expect.verbs("ov -o json find 'смета' && wcat search all x | head -5") == ["ov find", "wcat search"]

    def it_counts_a_heredoc_script_once_and_skips_shell_words(self):
        command = "cd /work && python3 - <<'PY'\nimport json\nprint(1)\nPY\nrg -n x archive"
        assert expect.verbs(command) == ["python3", "rg"]

    def it_skips_variable_assignments(self):
        assert expect.verbs("LC_ALL=C grep -r x archive") == ["grep"]


class DescribeExpectations:
    def it_finds_nothing_in_the_runs_it_was_derived_from(self, reference):
        found = expect.check(reference, run("r1"))
        assert found["ok"] is True
        assert found["counts"] == {"halt": 0, "report": 0}

    def it_halts_on_a_silent_fallback_by_output_size_and_error_replies(self, reference):
        found = expect.check(reference, run("broken", broken=True))
        assert found["ok"] is False
        assert {"verb output", "tool errors", "verb mix"} <= set(kinds(found["halt"]))

    def it_halts_on_the_output_size_alone_when_the_error_wording_is_new(self, reference):
        broken = run("broken", broken=True)
        broken.replies = dict.fromkeys(broken.replies, "something new went wrong")
        found = expect.check(reference, broken)
        assert "verb output" in kinds(found["halt"])
        assert "tool errors" not in kinds(found["halt"])

    def it_halts_when_a_gate_row_flips(self, reference):
        found = expect.check(reference, run("r4", flip_gate=True))
        assert kinds(found["halt"]) == ["gate cell", "gate score"]

    def it_notes_a_reused_gate_slip_without_halting(self, reference):
        found = expect.check(reference, run("r4", flip_gate=True), fresh={("ov-b", "q2")})
        assert found["ok"] is True
        assert {d.get("rule", "")[:9] for d in found["report"] if d["kind"].startswith("gate")} == {"GATE-SLIP"}

    def it_still_halts_on_a_gate_session_the_stage_ran(self, reference):
        assert not expect.check(reference, run("r4", flip_gate=True), fresh={("gate-key", "q2")})["ok"]

    def it_only_reports_a_scored_row_that_flips(self, reference):
        found = expect.check(reference, run("r4", flip_row=True))
        assert found["ok"] is True
        assert kinds(found["report"]) == ["cell"]

    def it_halts_when_a_row_that_never_went_online_does(self, reference):
        ref = json.loads(json.dumps(reference))
        found = expect.check(ref, run("r4", web=True))
        assert [d["where"] for d in found["halt"]] == ["gate-none"]

    def it_checks_only_the_questions_a_stage_asked(self, reference):
        subset = run("stage-1")
        subset.results = [r for r in subset.results if r["question"] in ("q1", "q2")]
        assert "sessions" not in kinds(expect.check(reference, subset)["halt"])
        subset.results = [r for r in subset.results if not (r["row"] == "ov-b" and r["question"] == "q2")]
        assert "sessions" in kinds(expect.check(reference, subset)["halt"])

    def it_carries_over_by_type_with_exact_gates_and_no_ids(self, reference):
        other = run("10x", gate_none_q1=True)
        other.types = dict.fromkeys(other.types, "single") | {"q1": "unanswerable", "q3": "unanswerable"}
        assert expect.check(reference, other, "type")["ok"] is True
        other.types["q1"] = "single"
        found = expect.check(reference, other, "type")
        assert [d["where"] for d in found["halt"]] == ["gate-none/q1"]

    def it_lists_what_to_inspect_for_every_deviation(self, reference):
        text = expect.render(expect.check(reference, run("broken", broken=True)))
        assert "inspect:" in text
        assert "preflight" in text


class DescribeKnownToolErrors:
    def it_tolerates_a_pattern_the_reference_showed_up_to_its_share(self):
        replies = [("wcat-a", f"q{n}", 'no session for profile "bench"' if n < 2 else "ok") for n in range(10)]
        assert report.tool_error_gate(report.tool_errors(replies))["ok"] is False
        known = {"wcat-a": {"sign-in missing": 0.25}}
        assert report.tool_error_gate(report.tool_errors(replies, known))["ok"] is True

    def it_counts_the_known_pattern_again_above_its_share(self):
        replies = [("wcat-a", f"q{n}", 'no session for profile "bench"' if n < 5 else "ok") for n in range(10)]
        known = {"wcat-a": {"sign-in missing": 0.25}}
        assert report.tool_error_gate(report.tool_errors(replies, known))["ok"] is False

    def it_derives_the_known_patterns_from_the_reference(self):
        broken = run("b", broken=True)
        ref = expect.derive([broken, broken])
        assert expect.known_errors(ref)["ov-b"] == {"model service down": pytest.approx(1.05)}


def write_report(folder, results, verdicts):
    folder.mkdir(parents=True)
    (folder / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in results))
    letters = {}
    for n, r in enumerate(results):
        letters.setdefault(r["question"], {})[f"A{n:03d}"] = r["row"]
    (folder / "blind-map.json").write_text(json.dumps(letters))
    for judge in ("claude", "gpt"):
        (folder / "verdicts" / judge).mkdir(parents=True)
        for q, rows in letters.items():
            sheet = {"question": q, "verdicts": [{"letter": k, **verdicts[(row, q)]} for k, row in rows.items()]}
            (folder / "verdicts" / judge / f"{q}.json").write_text(json.dumps(sheet))


class DescribeProvenance:
    @pytest.fixture
    def folder(self, tmp_path):
        source = run("r1")
        folder = tmp_path / "runs" / "1x" / "stage-3"
        write_report(folder, source.results, source.verdicts["claude"])
        rows = list(dict.fromkeys(r["row"] for r in source.results))
        score = report.scores(source.results, expect.load_verdicts(folder), rows)
        stamp = provenance.stamp(folder, tmp_path)
        stamp["harness_dirty"] = False
        (folder / "tables.json").write_text(json.dumps({"scores": score, "provenance": stamp}))
        return folder

    def it_passes_tables_that_follow_from_their_sessions(self, folder):
        assert provenance.check(folder) == []

    def it_flags_sessions_changed_after_the_tables(self, folder):
        lines = (folder / "results.jsonl").read_text().splitlines()
        (folder / "results.jsonl").write_text("\n".join(lines[3:]) + "\n")
        problems = provenance.check(folder)
        assert "results.jsonl changed after the tables were written" in problems
        assert any("recomputed" in p for p in problems)

    def it_accepts_a_post_whose_stamp_matches_and_refuses_a_stale_one(self, folder, tmp_path):
        good = f"<!-- numbers: runs/1x/stage-3 sha256:{provenance.tables_sha(folder)[:12]} -->"
        assert provenance.check_doc(f"Pass@5 is 9.\n{good}\n", tmp_path) == []
        assert (
            "changed since the stamp"
            in provenance.check_doc("<!-- numbers: runs/1x/stage-3 sha256:000000000000 -->", tmp_path)[0]
        )
        assert "no `<!-- numbers" in provenance.check_doc("Pass@5 is 9.", tmp_path)[0]


class DescribeConfiguration:
    def it_reads_the_declared_values_from_the_round_config(self):
        found = config.declared(config.ROUND_CONFIG.read_text())
        assert found["wcat.version"] == "3.10.11"
        assert found["wcat.tools.tg-cli"] == "0.144.2"
        assert found["mem0.infer"] == "false"
        assert found["openviking.embedding"] == "qwen3-embedding:0.6b"

    def it_matches_the_prompt_and_judge_text_the_code_uses(self):
        found = config.declared(config.ROUND_CONFIG.read_text())
        assert found["prompt.sha256"] == config.prompt_hash()
        assert found["judges.text_sha256"] == config.hashlib.sha256(config.JUDGE_TEXT.read_bytes()).hexdigest()
        assert found["tz"] == config.SESSION_TZ

    def it_blocks_a_value_that_differs_and_one_that_is_missing(self):
        want = {"wcat.version": "3.4.0", "agent.commit": "8fc03744", "tz": "UTC"}
        now = {"rows": ["wcat-a"], "wcat": {"version": "3.5.0"}, "agent": {"commit": "8fc0374"}}
        assert config.compare(want, now, []) == [
            "wcat.version: round config says 3.4.0, the stage has 3.5.0",
            "tz: declared UTC, not found in the stage",
        ]

    def it_checks_a_rival_value_only_when_the_rival_runs(self):
        want = {"mem0.infer": "false"}
        assert config.compare(want, {"rows": ["wcat-a"]}, []) == []
        assert config.compare(want, {"rows": ["mem0-b"], "mem0": {"infer": True}}, []) == [
            "mem0.infer: round config says false, the stage has true"
        ]

    def it_reads_the_new_rivals_values_the_way_the_round_config_declares_them(self, tmp_path, monkeypatch):
        root = tmp_path / "hindsight"
        root.mkdir()
        (root / "build.json").write_text(json.dumps({"version": {"api_version": "1.3.0"}, "documents": 773}))
        (root / "server.log").write_text(
            "LLM: provider=openai-codex, model=gpt-5.6-luna\n"
            "Embeddings: initializing local provider with model BAAI/bge-m3\n"
            "Reranker: initializing local provider with model BAAI/bge-reranker-v2-m3\n"
        )
        language = {"HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE": "russian"}
        monkeypatch.setattr(config.hindsight_, "root_for", lambda size: root)
        monkeypatch.setattr(config.hindsight_, "running_env", lambda _: language)
        monkeypatch.setattr(config, "STORES", tmp_path)
        (tmp_path / "1x" / "memory-bank").mkdir(parents=True)
        curated = {"agent": "codex @openai/codex@0.172.0", "model": "gpt-5.6-terra", "files": 40}
        (tmp_path / "1x" / "memory-bank" / "build.json").write_text(json.dumps(curated))
        rows = ["hindsight-b", "memory-bank-b"]
        now = {"rows": rows} | {
            k: v for k, v in config.effective(rows, FIXTURE, "1x", {}).items() if k in ("hindsight", "memory_bank")
        }
        want = {
            k: v
            for k, v in config.declared(config.ROUND_CONFIG.read_text()).items()
            if k.startswith(("hindsight.", "memory_bank.")) and k != "memory_bank.sha256"
        }
        assert len(want) == 7
        assert config.compare(want, now, []) == []

    def it_compares_each_value_with_the_newest_stage_that_recorded_it(self):
        now = {"rows": ["openviking-b"], "openviking": {"embedding": "qwen3-embedding:8b"}, "tz": "UTC"}
        free_rows_stage = {"tz": "UTC"}
        rivals_stage = {"openviking": {"embedding": "qwen3-embedding:0.6b"}, "tz": "UTC"}
        problems = config.compare({}, now, [free_rows_stage, rivals_stage])
        assert problems == [
            "the round config has no g0 block: nothing to compare",
            "openviking.embedding changed since the previous stage: qwen3-embedding:0.6b -> qwen3-embedding:8b",
        ]

    def it_never_takes_a_blocked_or_set_aside_stage_as_the_baseline(self, tmp_path):
        for name, values in (("stage-1", {"tz": "UTC"}), ("stage-2", {"tz": "X", "blocked": ["tz"]})):
            (tmp_path / name).mkdir()
            (tmp_path / name / "config.json").write_text(json.dumps(values))
        (tmp_path / "aside-old").mkdir()
        (tmp_path / "aside-old" / "config.json").write_text(json.dumps({"tz": "Y"}))
        assert config.previous_configs(tmp_path, tmp_path / "stage-3") == [{"tz": "UTC"}]

    def it_compares_a_retest_set_only_with_earlier_runs_of_that_set(self, tmp_path):
        for name, bank in (("dev-run-1", "a"), ("set2-run-1", "b")):
            (tmp_path / name).mkdir()
            (tmp_path / name / "config.json").write_text(json.dumps({"bank_sha256": bank}))
        assert config.previous_configs(tmp_path, tmp_path / "set2-run-2", "set2-run-") == [{"bank_sha256": "b"}]

    def it_accepts_only_the_changes_an_amendment_names(self):
        text = (
            "amendments:\n  - id: AM-8\n    what: bank_sha256 changed by the k22 overlay\n  - id: AM-9\n    what: x\n"
        )
        problems = [
            "bank_sha256 changed since the previous stage: a -> b",
            "tz changed since the previous stage: a -> b",
        ]
        rest, named = config.accepted(problems, "AM-8", text)
        assert named == [problems[0]]
        assert rest == [problems[1]]


class DescribeWatchdog:
    def it_stops_a_silent_step_and_writes_what_it_printed(self, tmp_path):
        code = "import time; print('started', flush=True); time.sleep(60)"
        report_file = tmp_path / "STALLED.md"
        status = watchdog.watch([sys.executable, "-c", code], 1.0, [], report_file, poll_seconds=0.2)
        assert status == watchdog.STALLED
        assert "started" in report_file.read_text()

    def it_keeps_a_step_that_writes_progress_files(self, tmp_path):
        code = (
            "import time, pathlib\n"
            f"p = pathlib.Path({str(tmp_path / 'progress')!r})\n"
            "for n in range(8):\n    p.write_text(str(n)); time.sleep(0.3)\n"
        )
        status = watchdog.watch(
            [sys.executable, "-c", code], 1.0, [tmp_path], tmp_path / "STALLED.md", poll_seconds=0.2
        )
        assert status == 0
        assert not (tmp_path / "STALLED.md").exists()

    def it_returns_the_step_own_exit_code(self, tmp_path):
        assert watchdog.watch([sys.executable, "-c", "raise SystemExit(3)"], 5.0, [], tmp_path / "S.md", 0.1) == 3


class DescribeKeyLint:
    @pytest.fixture
    def bank(self):
        from types import SimpleNamespace

        def make(text, kind, sources, required=("x",)):
            return SimpleNamespace(
                keys={"k1": {"sources": list(sources)}},
                questions={"k1": {"text": text}},
                records={"r1": {}},
                slot=lambda _q: {"type": kind},
                required=lambda _q: list(required),
            )

        return make

    def it_flags_a_question_that_needs_the_session_date(self, bank):
        from wcatbench.pipeline.memory_r2_judge import key_lint

        assert "«сегодня»" in key_lint(bank("Кто сегодня забирает Алису?", "single", ["r1"]))[0]
        assert key_lint(bank("что решили на прошлой неделе", "single", ["r1"]))
        assert key_lint(bank("Какая сейчас смета?", "single", ["r1"])) == []

    def it_flags_a_multi_part_key_without_required_parts_and_evidence_faults(self, bank):
        from wcatbench.pipeline.memory_r2_judge import key_lint

        assert "required parts" in key_lint(bank("Сколько всего?", "aggregation", ["r1"], required=()))[0]
        assert "unanswerable, yet" in key_lint(bank("Сколько?", "unanswerable", ["r1"]))[0]
        assert "no evidence record" in key_lint(bank("Сколько?", "single", []))[0]
        assert "not in the data" in key_lint(bank("Сколько?", "single", ["r9"]))[0]
        assert key_lint(bank("Во сколько реестр?", "single", ["r1"])) == []


class DescribeAllRowsFail:
    def it_sends_a_question_no_row_answers_to_a_key_audit(self, reference):
        other = run("r4")
        other.results.append(result("ceiling", "q5", [call("rg x archive")]))
        for row in ("ov-b", "ceiling"):
            other.verdicts["claude"][(row, "q5")] = {"verdict": "wrong", "source_ok": False}
        found = expect.check(reference, other)
        assert [d["where"] for d in found["report"] if d["kind"] == "all rows fail"] == ["q5"]
        assert found["ok"] is True


def test_a_blank_line_in_the_g0_block_keeps_the_keys_after_it():
    text = "g0:\n  tz: UTC\n\n  mem0.infer: false\namendments:\n  - id: AM-1\n"
    assert config.declared(text) == {"tz": "UTC", "mem0.infer": "false"}

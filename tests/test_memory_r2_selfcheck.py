import json
import sys

import pytest

from wcatbench.core import watchdog
from wcatbench.pipeline import memory_r2_config as config
from wcatbench.pipeline import memory_r2_expect as expect
from wcatbench.pipeline import memory_r2_provenance as provenance
from wcatbench.pipeline import memory_r2_report as report

EMBEDDER_DOWN = '{"ok":false,"error":{"code":"UNAVAILABLE","message":"Upstream model service unavailable"}}'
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
        assert found["wcat.version"] == "3.4.0"
        assert found["agent.model"] == "gpt-5.6-terra"
        assert found["prompt.version"] == "r2-1"
        assert found["wcat.tools"]["tg-cli"] == "0.144.0"

    def it_matches_the_prompt_the_code_sends(self):
        assert config.declared(config.ROUND_CONFIG.read_text())["prompt.sha256"] == config.prompt_hash()

    def it_blocks_a_value_that_differs_from_the_round_config(self):
        declared = {"wcat.version": "3.4.0", "agent.commit": "8fc03744", "wcat.tools": {"tg-cli": "0.144.0"}}
        now = {"wcat.version": "3.5.0", "agent.commit": "8fc0374", "wcat.tools": {"tg-cli": "0.144.0", "x": "1"}}
        assert config.compare(declared, now, None) == ["wcat.version: round config says 3.4.0, the stage has 3.5.0"]

    def it_blocks_a_rival_without_its_embedder_or_a_silent_change_since_the_last_stage(self):
        now = {"openviking": {"embedding": "qwen3-embedding:0.6b", "embedder_answers": False}, "tz": "UTC"}
        previous = {"openviking": {"embedding": "qwen3-embedding:8b", "embedder_answers": True}, "tz": "UTC"}
        problems = config.compare({}, now, previous)
        assert any("does not answer" in p for p in problems)
        assert any(p.startswith("openviking changed since the previous stage") for p in problems)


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

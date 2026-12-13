import json
import sqlite3
from contextlib import closing
from pathlib import Path

from wcatbench.agents.cli_agents import OpencodeAgent, Step, unwrapped, widened, write_steps


def describe_unwrapped():
    def it_reads_both_quote_forms_of_codex_login_shell():
        assert unwrapped("/bin/bash -lc 'wcat search all x'") == "wcat search all x"
        assert unwrapped("/bin/bash -lc \"sqlite3 db 'select 1'\"") == "sqlite3 db 'select 1'"
        assert unwrapped("wcat show a") == "wcat show a"


def describe_widened():
    def it_starts_a_chain_of_touching_calls_at_its_first_start():
        steps = [
            Step("call", "a", "1", 10.0),
            Step("result", "", "1", 11.0),
            Step("call", "b", "2", 11.0),
            Step("result", "", "2", 12.0),
            Step("call", "c", "3", 20.0),
            Step("result", "", "3", 21.0),
        ]
        starts = {s.call_id: s.at for s in widened(steps) if s.kind == "call"}
        assert starts == {"1": 10.0, "2": 10.0, "3": 20.0}

    def it_keeps_the_written_order_of_messages(tmp_path: Path):
        steps = [Step("call", "a", "1", 10.0), Step("call", "b", "2", 10.5), Step("result", "", "1", 11.0)]
        write_steps(steps, "prompt", tmp_path / "state.db")
        with closing(sqlite3.connect(tmp_path / "state.db")) as db:
            rows = list(db.execute("SELECT role, timestamp FROM messages ORDER BY id"))
        assert rows == [("assistant", 10.0), ("assistant", 10.0), ("tool", 11.0)]


def describe_opencode_parse():
    def it_names_the_skill_from_its_id_and_counts_cache_once():
        events = [
            {
                "type": "tool_use",
                "timestamp": 2000,
                "part": {
                    "id": "t1",
                    "tool": "skill",
                    "state": {
                        "input": {"id": "wcat"},
                        "output": '<skill_content name="wcat">',
                        "time": {"start": 1000, "end": 1500},
                    },
                },
            },
            {"type": "text", "timestamp": 3000, "part": {"messageID": "m1", "text": "The answer."}},
            {
                "type": "step_finish",
                "part": {"tokens": {"input": 200, "output": 30, "reasoning": 10, "cache": {"read": 6000, "write": 0}}},
            },
        ]
        stdout = "".join(json.dumps(e) + "\n" for e in events)
        steps, answer, system, usage, _ = OpencodeAgent(model="k3").parse(stdout, Path("/nonexistent"))
        assert [s.text for s in steps if s.kind == "skill"] == ["wcat"]
        assert answer == "The answer."
        assert "- wcat" in system
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens) == (6200, 40, 6000)

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from wcatbench.agents.cli_agents import AgyAgent, OpencodeAgent, Step, unwrapped, widened, write_steps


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


def describe_agy_parse():
    def it_counts_the_shell_and_cache_once_and_writes_other_tools_as_calls():
        def tool(index: int, state: str, name: str, parameters: dict, output: str = "") -> dict:
            info = {"name": name, "parameters": parameters} | ({"output": output} if output else {})
            update = {"step_index": index, "state": state, "step_type": "tool", "tool_name": name, "tool_info": info}
            return {"event": "step_update", "step_update": update}

        skill = {"Path": "/home/agent/.agents/skills/wcat/SKILL.md"}
        spill = {"Path": "/home/agent/.gemini/antigravity-cli/brain/c1/.system_generated/steps/2/output.txt"}
        events = [
            (1.0, tool(1, "ACTIVE", "read_file", skill)),
            (1.5, tool(1, "DONE", "read_file", skill, "# wcat")),
            (2.0, tool(2, "ACTIVE", "run_command", {"CommandLine": "wcat search all plumber"})),
            (3.0, tool(2, "DONE", "run_command", {"CommandLine": "wcat search all plumber"}, "1 result")),
            (3.5, tool(4, "DONE", "read_file", spill, "the rest")),
            (4.0, tool(3, "DONE", "search_web", {"query": "plumber"})),
            (
                5.0,
                {
                    "event": "result",
                    "result": {
                        "status": "SUCCESS",
                        "response": "The answer.\n",
                        "usage": {
                            "input_tokens": 2149,
                            "output_tokens": 19,
                            "thinking_tokens": 17,
                            "cache_read_tokens": 7734,
                        },
                    },
                },
            ),
        ]
        agent = AgyAgent(model="gemini-4-hydrogen-high")
        agent.timed = [(at, json.dumps(e) + "\n") for at, e in events]
        steps, answer, _, usage, details = agent.parse("", Path("/nonexistent"))
        assert [(s.kind, s.text) for s in steps if s.kind in ("call", "skill")] == [
            ("skill", "wcat"),
            ("call", "wcat search all plumber"),
            ("call", f"cat {spill['Path']}"),
            ("call", '[search_web] {"query": "plumber"}'),
        ]
        assert next(s.at for s in steps if s.text == "wcat search all plumber") == 2.0
        assert answer == "The answer.\n"
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens) == (9883, 36, 7734)
        assert details["tools"] == {"read_file": 2, "run_command": 1, "search_web": 1}

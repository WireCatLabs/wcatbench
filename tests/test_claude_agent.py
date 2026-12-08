"""Claude Code as the memory-r3 agent: its stream-json counted by the Hermes rules, its quota stop, its jail. No
Claude Code, network or model runs here."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wcatbench.agents import claude
from wcatbench.agents.hermes import Tools
from wcatbench.pipeline import memory_r2
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_count as count_
from wcatbench.pipeline.full_use import system_prompts
from wcatbench.pipeline.memory_r2_calls import count_session
from wcatbench.pipeline.setup_gates import REFUSAL

AGENT = claude.ClaudeAgent(config_dir="/home/agent/.claude", setting_sources="user", tools="Bash,Skill")
SPILL = "/home/agent/.claude/projects/-work/tool-results/b1.txt"


def at(second: int) -> str:
    return f"2026-12-07T19:00:{second:02d}.000Z"


def call(n: int, name: str, given: dict[str, Any], output: str) -> list[dict[str, Any]]:
    use = {"type": "tool_use", "id": f"t{n}", "name": name, "input": given}
    reply = {"type": "tool_result", "tool_use_id": f"t{n}", "content": output}
    return [
        {"type": "assistant", "timestamp": at(2 * n), "message": {"content": [use]}},
        {"type": "user", "timestamp": at(2 * n + 1), "message": {"content": [reply]}},
    ]


def transcript(*calls: tuple[str, dict[str, Any], str]) -> list[dict[str, Any]]:
    init = {
        "type": "system",
        "subtype": "init",
        "session_id": "s-1",
        "uuid": "u-1",
        "skills": ["wcat", "debug"],
        "tools": ["Bash", "Skill"],
        "mcp_servers": [],
    }
    events: list[dict[str, Any]] = [init]
    for n, (name, given, output) in enumerate(calls):
        events += call(n, name, given, output)
    answer = {"type": "assistant", "timestamp": at(59), "message": {"content": [{"type": "text", "text": "Friday."}]}}
    return [*events, answer, {"type": "result", "result": "Friday.", "is_error": False}]


def view() -> Any:
    return memory_r2.R2Round.view(SimpleNamespace(VIEW_SET=r3.VIEWS, agent=AGENT), r3.ROWS["wcat-b"])


def describe_claude_transcript():
    def it_counts_bash_and_skill_calls_by_the_hermes_rules(tmp_path: Path):
        events = transcript(
            ("Skill", {"skill": "wcat"}, "Launching skill: wcat"),
            ("Bash", {"command": "wcat --help", "description": "help"}, "usage: wcat"),
            ("Bash", {"command": "wcat search 'boiler' --json | head -5"}, '{"hits": []}'),
            ("Bash", {"command": f"cat {SPILL}"}, "the saved output"),
            ("Bash", {"command": "echo done"}, "done"),
        )
        state = tmp_path / "hermes-home-after" / "state.db"
        claude.write_state(events, state)
        count = count_session(state, tmp_path / "calls.jsonl", view())
        assert [c["tool"] for c in count.per_call] == ["skill_view", *["terminal"] * 4]
        assert count.memory == 2
        assert count.orientation == 2
        assert count.counted == 2
        assert not count.over_stop
        assert count.per_call[1]["seconds"] == 1.0

    def it_lists_the_session_skills_where_the_skill_check_reads_them(tmp_path: Path):
        state = tmp_path / "hermes-home-after" / "state.db"
        claude.write_state(transcript(), state)
        prompts = system_prompts(state.parent)
        assert memory_r2.skill_index(prompts) == ["debug", "wcat"]
        assert "s-1" not in prompts[0]
        assert '"mcp_servers": []' in prompts[0]

    def it_costs_a_refused_read_nothing_and_counts_tokens_of_the_reply(tmp_path: Path):
        events = transcript(
            ("Bash", {"command": "wcat search boiler"}, "the boiler engineer comes on Friday"),
            ("Bash", {"command": "wcat note add x"}, f"error: {REFUSAL}"),
        )
        state = tmp_path / "state.db"
        claude.write_state(events, state)
        per_call = count_session(state, tmp_path / "calls.jsonl", view()).per_call
        counts = count_.session_counts(state, per_call, ["Friday"], [], r3.VIEWS["wcat"])
        assert counts["memory"] == 1
        assert counts["refusals"] == 1
        assert counts["evidence_seen_at"] == 1
        assert counts["tokens_per_call"][0] > 0

    def it_puts_a_session_over_the_round_3_stop_after_30_reads(tmp_path: Path):
        events = transcript(*[("Bash", {"command": f"wcat search q{n}"}, "-") for n in range(31)])
        state = tmp_path / "state.db"
        claude.write_state(events, state)
        count = count_session(state, tmp_path / "calls.jsonl", view())
        assert count.memory == 31
        assert count.memory > r3.GUARD


def describe_claude_quota():
    def it_stops_the_stage_on_any_claude_limit(tmp_path: Path):
        (tmp_path / "result.json").write_text(json.dumps({"outcome": "error"}))
        for text in ("You've hit your weekly limit · resets Dec 9", "You've hit your limit · resets 3pm"):
            (tmp_path / "stdout.txt").write_text(text)
            assert memory_r2.quota_refused(tmp_path)
        (tmp_path / "stdout.txt").write_text("Not logged in · Please run /login")
        assert not memory_r2.quota_refused(tmp_path)


def describe_claude_jail():
    def it_reads_skills_from_the_session_home_with_only_bash_and_skill(tmp_path: Path):
        argv = AGENT.argv("q")
        assert argv[argv.index("--setting-sources") + 1] == "user"
        assert argv[argv.index("--tools") + 1] == "Bash,Skill"
        assert "--strict-mcp-config" in argv
        assert argv[0] == claude.BINARY_INSIDE
        tools = Tools(overlays=((tmp_path, "/db"),), env={"PATH": "/opt/shim:/usr/bin", "ANTHROPIC_API_KEY": "x"})
        jail = AGENT.jail(tmp_path, tmp_path / "out", tools)
        assert jail.env["CLAUDE_CONFIG_DIR"] == "/home/agent/.claude"
        assert jail.env["PATH"] == "/opt/shim:/usr/bin"
        assert "ANTHROPIC_API_KEY" not in jail.env
        assert jail.overlays == ((tmp_path, "/db"),)
        assert (AGENT.binary, claude.BINARY_INSIDE) in jail.read_only_at

    def it_adds_its_spill_folder_to_the_memory_roots():
        assert "/home/agent/.claude/projects" in view().roots
        hermes = memory_r2.R2Round.view(SimpleNamespace(VIEW_SET=r3.VIEWS, agent=object()), r3.ROWS["wcat-b"])
        assert hermes == r3.VIEWS["wcat"]

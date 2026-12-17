"""Claude Code headless (`claude -p`) in the same bubblewrap jail as Hermes, on the owner's subscription token.

The token is a long-lived subscription token the owner made with `claude setup-token` and stored in the keyring
(service claude, account benchmark). It is read in-process here and handed to the jail's environment only; it is
never printed, and a transcript that carries it is redacted before it is written. Inside the jail HOME is empty and
the config folder is a fresh one per session, so Claude Code sees no CLAUDE.md, no settings, no MCP server and no
memory of the owner's; `--strict-mcp-config` and `--setting-sources` say the same on the command line.

A memory round gives the session its own HOME (with the row's skill in `.claude/skills`) and points the config
folder there with `--setting-sources user`: Claude Code reads user skills from the config folder only (checked on
2.1.337 with no token, 2026-12-07: HOME/.claude/skills alone was not listed). The session's stream-json is written
again as a Hermes state.db (`write_state`), so round 2 and 3 count calls, outputs and skills with their own code.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess  # nosec B404
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from wcatbench.agents.hermes import SessionResult, Tools
from wcatbench.core.egress import closed_network
from wcatbench.core.errors import PermanentError
from wcatbench.core.jail import Jail
from wcatbench.core.types import Outcome, Usage

VERSION = "2.1.337"
BINARY = Path(os.environ.get("WCATBENCH_CLAUDE_BIN", str(Path.home() / ".local/share/claude/versions" / VERSION)))
# Mounted away from the owner's home, so no path the session can print names it (a leak marker).
BINARY_INSIDE = "/opt/claude/claude"
KEYRING = ("service", "claude", "account", "benchmark")
MODEL_HOSTS = frozenset({"api.anthropic.com"})
PYTHON = Path("/usr/bin/python3")
# Where the memory rounds read a session's transcript (memory_r2.R2Round.session), whichever agent ran it.
STATE_FOLDER = "hermes-home-after"
# Claude Code's tools under the names the round-2 count knows: a Bash call is a terminal call, a Skill call is a skill
# view (orientation), as Hermes' `terminal` and `skill_view` are.
HERMES_NAMES = {"Bash": "terminal", "Skill": "skill_view"}
# Init fields that differ in every session; the rest is the same for every session of a row.
VOLATILE = ("session_id", "uuid", "written_at", "messaging_socket_path")


def token() -> str:
    # A stage launcher disables D-Bus for every CLI it runs (DBUS_SESSION_BUS_ADDRESS=disabled:); it keeps the real
    # address here so this one lookup still reaches the keyring.
    env = dict(os.environ)
    if bus := os.environ.get("WCATBENCH_KEYRING_BUS"):
        env["DBUS_SESSION_BUS_ADDRESS"] = bus
    done = subprocess.run(  # noqa: S603  # nosec B603
        ["/usr/bin/secret-tool", "lookup", *KEYRING], capture_output=True, text=True, check=False, env=env
    )
    value = done.stdout.strip()
    if not value:
        raise PermanentError("no Claude token in the keyring under service claude, account benchmark")
    return value


def activity(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_tool: dict[str, int] = {}
    outputs: list[str] = []
    for event in events:
        for block in (event.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if event.get("type") == "assistant" and block.get("type") == "tool_use":
                by_tool[str(block.get("name"))] = by_tool.get(str(block.get("name")), 0) + 1
            if event.get("type") == "user" and block.get("type") == "tool_result":
                outputs.append(result_text(block.get("content")))
    return {"tool_calls": sum(by_tool.values()), "by_tool": by_tool, "outputs": "\n".join(outputs)}


def result_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def stamp(event: dict[str, Any], last: float) -> float:
    raw = event.get("timestamp") or event.get("written_at")
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return last


def hermes_call(block: dict[str, Any]) -> dict[str, Any]:
    name = str(block.get("name"))
    given = block.get("input") or {}
    if name == "Bash":
        arguments: Any = {"command": str(given.get("command") or "")}
    elif name == "Skill":
        arguments = {"name": str(given.get("skill") or "")}
    else:
        arguments = given
    function = {"name": HERMES_NAMES.get(name, name), "arguments": json.dumps(arguments, ensure_ascii=False)}
    return {"id": str(block.get("id")), "function": function}


def skills_prompt(init: dict[str, Any]) -> str:
    """Claude Code does not print its system prompt; its init event is the nearest record of what the session was
    given. The skills go in Hermes' `<available_skills>` form, so the skill-index check and the prompt digest (which
    drops that block) work unchanged."""
    listed = "".join(f"- {name}\n" for name in init.get("skills") or [])
    kept = {key: value for key, value in init.items() if key not in VOLATILE}
    return f"<available_skills>\n{listed}</available_skills>\n{json.dumps(kept, ensure_ascii=False, sort_keys=True)}"


def write_state(events: list[dict[str, Any]], database: Path) -> None:
    """The session as Hermes' state.db holds it: `messages` (role, content, tool_calls, tool_call_id, timestamp)
    and `system_prompts`. A terminal reply is Hermes' {"output": ...} JSON, so its size and text read the same."""
    database.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(database)
    try:
        db.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_calls TEXT, "
            "tool_call_id TEXT, timestamp REAL)"
        )
        db.execute("CREATE TABLE system_prompts (hash TEXT, prompt TEXT)")
        insert = "INSERT INTO messages (role, content, tool_calls, tool_call_id, timestamp) VALUES (?, ?, ?, ?, ?)"
        names: dict[str, str] = {}
        when = 0.0
        for event in events:
            when = stamp(event, when)
            if event.get("subtype") == "init":
                prompt = skills_prompt(event)
                db.execute(
                    "INSERT INTO system_prompts VALUES (?, ?)", (hashlib.sha256(prompt.encode()).hexdigest(), prompt)
                )
            role = event.get("type")
            if role not in ("assistant", "user"):
                continue
            blocks = (event.get("message") or {}).get("content") or []
            if isinstance(blocks, str):
                blocks = [{"type": "text", "text": blocks}]
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "text":
                    db.execute(insert, (role, str(block.get("text") or ""), "", "", when))
                elif role == "assistant" and kind == "tool_use":
                    names[str(block.get("id"))] = str(block.get("name"))
                    db.execute(insert, (role, "", json.dumps([hermes_call(block)], ensure_ascii=False), "", when))
                elif role == "user" and kind == "tool_result":
                    call_id = str(block.get("tool_use_id"))
                    text = result_text(block.get("content"))
                    if names.get(call_id) == "Bash":
                        text = json.dumps({"output": text}, ensure_ascii=False)
                    db.execute(insert, ("tool", text, "", call_id, when))
        db.commit()
    finally:
        db.close()


class ClaudeAgent:
    name = "claude"
    provider = "claude-subscription"

    def __init__(
        self,
        model: str = "opus",
        timeout: int = 900,
        binary: Path = BINARY,
        config_dir: str = "/out/claude-config",
        setting_sources: str = "",
        tools: str = "",
        effort: str = "",
    ) -> None:
        self.model, self.timeout, self.binary = model, timeout, binary
        self.config_dir, self.setting_sources, self.tools = config_dir, setting_sources, tools
        self.effort = effort

    def version(self) -> str:
        return f"claude-code {self.binary.name}"

    @property
    def spill_roots(self) -> tuple[str, ...]:
        """Claude Code saves a long tool output under the config folder and tells the model to read the file there:
        reading it is reading what the memory tool printed, as Hermes' terminal-output cache is."""
        return (f"{self.config_dir}/projects",)

    def secrets(self) -> list[str]:
        return [token()]

    def jail(self, workspace: Path, out: Path, tools: Tools | None = None, secret: str = "") -> Jail:  # nosec B107
        tools = tools or Tools()
        if self.config_dir.startswith("/out/"):
            (out / self.config_dir.removeprefix("/out/")).mkdir(parents=True, exist_ok=True)
        env = {
            "HOME": "/home/agent",
            "CLAUDE_CONFIG_DIR": self.config_dir,
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_TELEMETRY": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            # With SHELL cleared Claude Code picks zsh, which rejects the skill's unquoted `date:[A TO B]` ("bad
            # pattern"); Codex runs bash. One shell for every CLI (provider-tier pilot review, 2026-12-13).
            "SHELL": "/bin/bash",
            **tools.env,
        }
        # The jail clears the environment; this drops an API key a tool's env might carry, so nothing bills the API.
        env = {key: value for key, value in env.items() if not key.startswith("ANTHROPIC_")}
        return Jail(
            read_only=tools.read_only,
            writable=((workspace, "/work"), (out, "/out"), *tools.writable),
            read_only_at=((self.binary, BINARY_INSIDE), *tools.read_only_at),
            overlays=tools.overlays,
            read_only_stores=tools.read_only_stores,
            env=env,
            secret_env={"CLAUDE_CODE_OAUTH_TOKEN": secret} if secret else {},
            devices=tools.devices,
            device_info=tools.device_info,
            runtime_dir=tools.runtime_dir,
        )

    def argv(self, prompt: str) -> list[str]:
        return [
            BINARY_INSIDE,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            self.model,
            "--strict-mcp-config",
            "--setting-sources",
            self.setting_sources,
            *(["--tools", self.tools] if self.tools else []),
            # Claude Code does not print its effort; the provider-tier round passes the documented default.
            *(["--effort", self.effort] if self.effort else []),
            "--dangerously-skip-permissions",
            "--no-session-persistence",
        ]

    def session(self, prompt: str, workspace: Path, trial: Path, tools: Tools | None = None) -> SessionResult:
        out = trial / "out"
        out.mkdir(parents=True, exist_ok=True)
        secret = token()
        started = time.perf_counter()
        outcome = Outcome.COMPLETED
        hosts = tools.egress if tools else None
        try:
            jail = self.jail(workspace, out, tools, secret)
            with closed_network(
                jail, self.argv(prompt), PYTHON, hosts, out / "egress.jsonl", model_hosts=MODEL_HOSTS
            ) as (jail, command):
                done = subprocess.run(  # noqa: S603  # nosec B603
                    jail.command(command),
                    env=jail.environ() or None,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False,
                )
            stdout, stderr, code = done.stdout, done.stderr, done.returncode
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout.decode() if isinstance(error.stdout, bytes) else (error.stdout or "")
            stderr, code, outcome = f"timeout after {self.timeout}s", None, Outcome.TIMEOUT
        seconds = time.perf_counter() - started
        stdout, stderr = stdout.replace(secret, "<token>"), stderr.replace(secret, "<token>")
        events: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        (trial / "events.jsonl").write_text(stdout)
        write_state(events, trial / STATE_FOLDER / "state.db")
        result: dict[str, Any] = next((event for event in reversed(events) if event.get("type") == "result"), {})
        if outcome is Outcome.COMPLETED and (code != 0 or result.get("is_error") or not result):
            outcome = Outcome.ERROR
        usage = result.get("usage") or {}
        tools_used = activity(events)
        init = next((event for event in events if event.get("subtype") == "init"), {})
        return SessionResult(
            outcome=outcome,
            seconds=seconds,
            usage=Usage(
                input_tokens=int(usage.get("input_tokens") or 0)
                + int(usage.get("cache_creation_input_tokens") or 0)
                + int(usage.get("cache_read_input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
                source="agent-files" if usage else "none",
            ),
            stdout=str(result.get("result") or ""),
            stderr=stderr,
            transcript=stdout,
            details={
                "exit": code,
                "tools": tools_used,
                "init": init,
                "model": init.get("model"),
                "cost_usd": result.get("total_cost_usd"),
                "turns": result.get("num_turns"),
            },
        )

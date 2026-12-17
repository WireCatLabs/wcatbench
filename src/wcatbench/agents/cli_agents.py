"""Codex CLI and opencode headless in the same bubblewrap jail as Claude Code, each on its own subscription.

The provider-tier round (cli-testing performance/agents/provider-tier) runs one agent CLI per provider with that
provider's models. Each CLI is a frozen binary mounted at /opt/<cli>, its HOME is the session's fresh home (the row's
wcat skill in it), and the network is closed but for the model's hosts. Each CLI's own event stream is written again
as a Hermes state.db (`write_steps`), so the round counts calls, outputs and skills with its own code, as
`claude.write_state` does for Claude Code.

Sign-ins never pass through a command line or a log: Codex gets a copy of the owner's ChatGPT sign-in file in the
session's CODEX_HOME, removed when the session ends; opencode gets the Kimi plan key in its environment only. Every
secret is listed in `secrets()`, so the round redacts it from every file the session leaves.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess  # nosec B404
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wcatbench.agents.hermes import SessionResult, Tools
from wcatbench.core.egress import closed_network
from wcatbench.core.errors import PermanentError
from wcatbench.core.jail import INSIDE_HOME, Jail
from wcatbench.core.types import Outcome, Usage

PYTHON = Path("/usr/bin/python3")
STATE_FOLDER = "hermes-home-after"
TOOLS = Path(os.environ.get("WCATBENCH_PT_TOOLS", "/home/leemour/.cache/wcat-provider-tier/tools"))


@dataclass
class Step:
    """One entry of a session in the order it happened: the model's text, a shell call, a skill load, or a result."""

    kind: str  # "text", "call", "skill", "result"
    text: str = ""
    call_id: str = ""
    # Wall-clock seconds: the round matches the wcat shim's log to calls by time, so a loop's or a launcher's
    # several wcat runs land on the call that made them.
    at: float = 0.0


def write_steps(steps: list[Step], prompt: str, database: Path) -> None:
    """The session as Hermes' state.db holds it (see claude.write_state): a shell call is a `terminal` call with its
    command, its result is Hermes' {"output": ...} JSON, a skill load is a `skill_view`."""
    database.parent.mkdir(parents=True, exist_ok=True)
    if database.exists():
        database.unlink()
    db = sqlite3.connect(database)
    try:
        db.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_calls TEXT, "
            "tool_call_id TEXT, timestamp REAL)"
        )
        db.execute("CREATE TABLE system_prompts (hash TEXT, prompt TEXT)")
        db.execute("INSERT INTO system_prompts VALUES (?, ?)", (hashlib.sha256(prompt.encode()).hexdigest(), prompt))
        insert = "INSERT INTO messages (role, content, tool_calls, tool_call_id, timestamp) VALUES (?, ?, ?, ?, ?)"
        last = 0.0
        for step in widened(steps):
            n = step.at or last
            last = max(last, n)
            if step.kind == "text":
                db.execute(insert, ("assistant", step.text, "", "", float(n)))
            elif step.kind in ("call", "skill"):
                name = "terminal" if step.kind == "call" else "skill_view"
                arguments = {"command": step.text} if step.kind == "call" else {"name": step.text}
                function = {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}
                calls = json.dumps([{"id": step.call_id, "function": function}], ensure_ascii=False)
                db.execute(insert, ("assistant", "", calls, "", float(n)))
            elif step.kind == "result":
                body = json.dumps({"output": step.text}, ensure_ascii=False)
                db.execute(insert, ("tool", body, "", step.call_id, float(n)))
        db.commit()
    finally:
        db.close()


def widened(steps: list[Step]) -> list[Step]:
    """Calls that ran at the same time all start at the batch's first start. A CLI may report a parallel call's start
    after its command already ran, so its wcat run fell into the first call's window only and was counted on top of
    that call's own (provider-tier pilot review BUG-2: 11 counted against 10 typed). Round 2's counter, which must stay
    byte for byte, then shares the runs among the calls of the batch."""
    ends = {s.call_id: s.at for s in steps if s.kind == "result"}
    windows = {s.call_id: (s.at, ends.get(s.call_id, s.at)) for s in steps if s.kind in ("call", "skill") and s.at}
    # opencode reports a batch's calls one after another, each starting where the last ended (pilot oc-k31pro
    # q0348a024: four starts 1 s apart, all four wcat runs at the first): a batch is a chain of touching windows.
    first: dict[str, float] = {}
    batch_start, batch_end = 0.0, -1.0
    for call_id, (start, end) in sorted(windows.items(), key=lambda item: item[1]):
        if start > batch_end:
            batch_start = start
        batch_end = max(batch_end, end)
        first[call_id] = batch_start
    return [
        dataclasses.replace(s, at=first[s.call_id]) if s.kind in ("call", "skill") and s.call_id in first else s
        for s in steps
    ]


def skills_block(names: list[str], rest: str) -> str:
    """The skill names in Hermes' `<available_skills>` form, so the round's skill-index check reads them."""
    listed = "".join(f"- {name}\n" for name in names)
    return f"<available_skills>\n{listed}</available_skills>\n{rest}"


def events_of(stdout: str) -> list[dict[str, Any]]:
    out = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


SHELL_WRAP = re.compile(r"^\S*/(?:ba|z|da)?sh -l?c '(.*)'$", re.S)
SHELL_WRAP_DOUBLE = re.compile(r'^\S*/(?:ba|z|da)?sh -l?c "(.*)"$', re.S)


def unwrapped(command: str) -> str:
    """Codex prints a command as its login-shell wrapper (`/bin/bash -lc '<command>'`, or in double quotes when the
    command holds a single quote); the count reads the inner one."""
    command = command.strip()
    if found := SHELL_WRAP.match(command):
        return found.group(1).replace("'\\''", "'")
    if found := SHELL_WRAP_DOUBLE.match(command):
        return re.sub(r'\\([\\"$`])', r"\1", found.group(1))
    return command


@dataclass
class JailedCli:
    """What the CLIs share: the jail, the closed network, the run, and the result. A subclass names its binary,
    argv, sign-in and event parser."""

    model: str
    effort: str = ""
    timeout: int = 1200
    name: str = "cli"
    provider: str = "unknown"
    folder: Path = TOOLS
    inside: str = "/opt/cli"
    model_hosts: frozenset[str] = field(default_factory=frozenset)
    _secrets: list[str] = field(default_factory=list)
    timed: list[tuple[float, str]] = field(default_factory=list)

    def version(self) -> str:
        return self.name

    def for_session(self, _own: Path) -> JailedCli:
        """A copy per session: a stage runs sessions in threads, and a session keeps its stream and sign-in here."""
        return dataclasses.replace(self, _secrets=list(self._secrets), timed=[])

    def settle_sign_in(self) -> None:
        """Nothing to settle: the sign-in copy is removed by `cleanup` (the round calls this for Hermes)."""

    @property
    def spill_roots(self) -> tuple[str, ...]:
        return ()

    def secrets(self) -> list[str]:
        return list(self._secrets)

    def prepare(self, home: Path) -> dict[str, str]:
        """Write the CLI's config into the session's home; return the secret environment."""
        return {}

    def argv(self, prompt: str) -> list[str]:
        raise NotImplementedError

    def env(self) -> dict[str, str]:
        return {}

    def parse(self, stdout: str, home: Path) -> tuple[list[Step], str, str, Usage, dict[str, Any]]:
        """steps, answer, system prompt record, usage, details."""
        raise NotImplementedError

    def cleanup(self, home: Path) -> None:
        """Remove every sign-in file the session's home got."""

    @staticmethod
    def home_of(tools: Tools) -> Path:
        for outside, inside in tools.writable:
            if inside == INSIDE_HOME:
                return Path(outside)
        raise PermanentError("the session has no home folder to write the CLI's config into")

    def jail(self, workspace: Path, out: Path, tools: Tools, secret_env: dict[str, str]) -> Jail:
        env = {
            "HOME": INSIDE_HOME,
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "SHELL": "/bin/bash",
            **tools.env,
            **self.env(),
        }
        # The jail clears the environment; this drops any API key a tool's env might carry, so nothing bills an API.
        env = {k: v for k, v in env.items() if not k.endswith("_API_KEY") and not k.startswith("ANTHROPIC_")}
        return Jail(
            read_only=tools.read_only,
            writable=((workspace, "/work"), (out, "/out"), *tools.writable),
            read_only_at=((self.folder, self.inside), *tools.read_only_at),
            overlays=tools.overlays,
            read_only_stores=tools.read_only_stores,
            env=env,
            secret_env=secret_env,
            devices=tools.devices,
            device_info=tools.device_info,
            runtime_dir=tools.runtime_dir,
        )

    def streamed(self, jail: Jail, command: list[str]) -> tuple[str, str, int | None]:
        """Run the CLI and stamp each stdout line on arrival (`self.timed`); exit None on the time limit."""
        self.timed = []
        process = subprocess.Popen(  # noqa: S603  # nosec B603
            jail.command(command),
            env=jail.environ() or None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        errors: list[str] = []

        def read_out() -> None:
            for line in process.stdout:  # type: ignore[union-attr]
                self.timed.append((time.time(), line))

        def read_err() -> None:
            errors.append(process.stderr.read())  # type: ignore[union-attr]

        readers = [threading.Thread(target=read_out, daemon=True), threading.Thread(target=read_err, daemon=True)]
        for reader in readers:
            reader.start()
        try:
            code: int | None = process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            code = None
        for reader in readers:
            reader.join(timeout=30)
        return "".join(line for _, line in self.timed), "".join(errors), code

    def session(self, prompt: str, workspace: Path, trial: Path, tools: Tools | None = None) -> SessionResult:
        tools = tools or Tools()
        out = trial / "out"
        out.mkdir(parents=True, exist_ok=True)
        home = self.home_of(tools)
        started = time.perf_counter()
        outcome = Outcome.COMPLETED
        secret_env = self.prepare(home)
        try:
            jail = self.jail(workspace, out, tools, secret_env)
            with closed_network(
                jail, self.argv(prompt), PYTHON, tools.egress, out / "egress.jsonl", model_hosts=self.model_hosts
            ) as (jail, command):
                stdout, stderr, code = self.streamed(jail, command)
            if code is None:
                stderr, outcome = f"timeout after {self.timeout}s\n{stderr}", Outcome.TIMEOUT
        except OSError as error:
            stdout, stderr, code, outcome = "", f"could not start: {error}", None, Outcome.ERROR
        seconds = time.perf_counter() - started
        for secret in self.secrets():
            stdout, stderr = stdout.replace(secret, "[redacted]"), stderr.replace(secret, "[redacted]")
        (trial / "events.jsonl").write_text(stdout)
        try:
            steps, answer, system, usage, details = self.parse(stdout, home)
        finally:
            self.cleanup(home)
        write_steps(steps, system, trial / STATE_FOLDER / "state.db")
        if outcome is Outcome.COMPLETED and (code != 0 or not answer.strip()):
            outcome = Outcome.ERROR
        calls = sum(1 for s in steps if s.kind == "call")
        return SessionResult(
            outcome=outcome,
            seconds=seconds,
            usage=usage,
            stdout=answer,
            stderr=stderr,
            transcript=stdout,
            details={"exit": code, "model": self.model, "effort": self.effort or "default", "shell_calls": calls}
            | details,
        )


# ---- Codex CLI -------------------------------------------------------------------------------------------------

CODEX_AUTH = Path(os.environ.get("WCATBENCH_CODEX_AUTH", str(Path.home() / ".codex" / "auth.json")))


@dataclass
class CodexAgent(JailedCli):
    name: str = "codex"
    provider: str = "chatgpt-subscription"
    folder: Path = TOOLS / "codex-0.177.4"
    inside: str = "/opt/codex"
    model_hosts: frozenset[str] = frozenset({"chatgpt.com", "auth.openai.com"})
    auth_sha256: str = ""

    def version(self) -> str:
        package = json.loads((self.folder / "codex-package.json").read_text())
        return f"codex-cli {package['version']}"

    def prepare(self, home: Path) -> dict[str, str]:
        codex = home / ".codex"
        codex.mkdir(parents=True, exist_ok=True)
        data = CODEX_AUTH.read_bytes()
        self.auth_sha256 = hashlib.sha256(data).hexdigest()
        target = codex / "auth.json"
        target.write_bytes(data)
        target.chmod(0o600)
        return {}

    def secrets(self) -> list[str]:
        """The sign-in's tokens, read in-process, so the round redacts any that a session's files hold."""
        tokens = json.loads(CODEX_AUTH.read_bytes()).get("tokens") or {}
        return [str(v) for k, v in tokens.items() if k != "account_id" and v]

    def env(self) -> dict[str, str]:
        return {"CODEX_HOME": f"{INSIDE_HOME}/.codex"}

    def argv(self, prompt: str) -> list[str]:
        effort = ["-c", f'model_reasoning_effort="{self.effort}"'] if self.effort else []
        return [
            f"{self.inside}/bin/codex",
            "exec",
            "--json",
            "--skip-git-repo-check",
            # The bench jail is the sandbox: Codex's own (bubblewrap) cannot start inside another user namespace.
            "--dangerously-bypass-approvals-and-sandbox",
            "-c",
            'web_search="disabled"',
            "-m",
            self.model,
            *effort,
            "-C",
            "/work",
            prompt,
        ]

    def cleanup(self, home: Path) -> None:
        auth = home / ".codex" / "auth.json"
        if auth.exists():
            # A refreshed sign-in inside the jail would leave the owner's copy stale: record it, never copy back.
            changed = hashlib.sha256(auth.read_bytes()).hexdigest() != self.auth_sha256
            with (TOOLS.parent / "codex-auth-changes.log").open("a") as log:
                log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {home.parent} changed={'yes' if changed else 'no'}\n")
            auth.unlink()

    def parse(self, stdout: str, home: Path) -> tuple[list[Step], str, str, Usage, dict[str, Any]]:
        steps: list[Step] = []
        answer = ""
        usage_raw: dict[str, Any] = {}
        started: dict[str, float] = {}
        for at, line in self.timed:
            events = events_of(line)
            if not events:
                continue
            event = events[0]
            item = event.get("item") or {}
            if event.get("type") == "item.started" and item.get("type") == "command_execution":
                started[str(item.get("id"))] = at
            if event.get("type") == "item.completed" and item.get("type") == "command_execution":
                call_id = str(item.get("id"))
                command = unwrapped(str(item.get("command") or ""))
                steps.append(Step("call", command, call_id, started.get(call_id, at)))
                steps.append(Step("result", str(item.get("aggregated_output") or ""), call_id, at))
            elif event.get("type") == "item.completed" and item.get("type") == "agent_message":
                text = str(item.get("text") or "")
                steps.append(Step("text", text, at=at))
                if item.get("phase") in ("final_answer", None):
                    answer = text
            elif event.get("type") == "turn.completed":
                usage_raw = event.get("usage") or {}
        system, details = self.rollout(home)
        # turn.completed sums every model call of the turn; cached_input_tokens is part of input_tokens (canary
        # 2026-12-13: input 19310 = 9617 + 9693 over two calls, total_tokens = input + output).
        usage = Usage(
            input_tokens=int(usage_raw.get("input_tokens") or 0),
            output_tokens=int(usage_raw.get("output_tokens") or 0),
            cache_read_tokens=int(usage_raw.get("cached_input_tokens") or 0),
            cache_write_tokens=int(usage_raw.get("cache_write_input_tokens") or 0),
            source="agent-files" if usage_raw else "none",
        )
        details["reasoning_output_tokens"] = int(usage_raw.get("reasoning_output_tokens") or 0)
        return steps, answer, system, usage, details

    def rollout(self, home: Path) -> tuple[str, dict[str, Any]]:
        """The developer messages and skill list Codex sent, and the model and effort it ran, from its rollout."""
        files = sorted((home / ".codex" / "sessions").rglob("rollout-*.jsonl"))
        if not files:
            return skills_block([], "no rollout"), {"rollout": False}
        developer, skills, context = [], [], {}
        for line in files[-1].read_text().splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload = event.get("payload") or {}
            if event.get("type") == "turn_context":
                context = {k: payload.get(k) for k in ("model", "effort", "reasoning_effort", "summary")}
            if payload.get("type") == "message" and payload.get("role") == "developer":
                for part in payload.get("content") or []:
                    text = str(part.get("text") or "")
                    developer.append(text)
                    if "<skills_instructions>" in text:
                        skills += re.findall(r"^\s*-\s+([\w.-]+):", text, re.M)
        rest = json.dumps(
            {"turn_context": context, "developer_sha256": [hashlib.sha256(t.encode()).hexdigest() for t in developer]}
        )
        return skills_block(sorted(set(skills)), rest), {"rollout": True, "turn_context": context}


# ---- opencode with the Kimi plan ----------------------------------------------------------------------------------

KIMI_PROVIDER = "kimi-code-plan-global"
# opencode 2.4.3 does not list k3 for the plan, though models.dev does; declaring it makes it reachable (canary
# 2026-12-13: "Model unavailable" without, a normal session with).
KIMI_MODELS = {"k3": {"name": "Kimi K3"}}
# The design's tool set: the shell and the skill tool. Web tools run on the provider's side, outside the egress gate;
# opencode's own read, glob and grep would read files beside the shell's count, and Claude Code gets Bash and Skill.
OPENCODE_DENY = ("websearch", "webfetch", "read", "glob", "grep", "edit", "subagent")


@functools.cache
def kimi_key() -> str:
    """The Kimi plan key from opencode's own credential store, read in-process and never printed."""
    done = subprocess.run(  # nosec B603 B607
        ["opencode", "auth", "export"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "DBUS_SESSION_BUS_ADDRESS": "disabled:"},
        timeout=60,
    )
    try:
        entries = json.loads(done.stdout)
    except json.JSONDecodeError as error:
        raise PermanentError("opencode auth export gave no JSON") from error
    for entry in entries:
        if entry.get("integrationID") == KIMI_PROVIDER and (entry.get("value") or {}).get("key"):
            return str(entry["value"]["key"])
    raise PermanentError(f"no {KIMI_PROVIDER} key in opencode's credentials")


@dataclass
class OpencodeAgent(JailedCli):
    name: str = "opencode"
    provider: str = "kimi-subscription"
    folder: Path = TOOLS / "bin"
    inside: str = "/opt/opencode"
    binary: str = "opencode-2.4.3"
    model_hosts: frozenset[str] = frozenset({"api.kimi.ai"})

    def version(self) -> str:
        return f"opencode {self.binary.removeprefix('opencode-')}"

    def prepare(self, home: Path) -> dict[str, str]:
        config = home / ".config" / "opencode"
        config.mkdir(parents=True, exist_ok=True)
        settings = {
            "$schema": "https://opencode.ai/config.json",
            "autoupdate": False,
            "share": "disabled",
            "provider": {KIMI_PROVIDER: {"models": KIMI_MODELS}},
            "permissions": [{"action": a, "resource": "*", "effect": "deny"} for a in OPENCODE_DENY],
        }
        (config / "opencode.json").write_text(json.dumps(settings, indent=1))
        # opencode reads both ~/.claude/skills and ~/.agents/skills: one copy, or wcat is listed twice.
        claude_skills = home / ".claude" / "skills"
        if claude_skills.exists():
            shutil.rmtree(claude_skills)
        return {"KIMI_API_KEY": kimi_key()}

    def secrets(self) -> list[str]:
        return [kimi_key()]

    def env(self) -> dict[str, str]:
        return {"OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_MODELS_FETCH": "1"}

    def argv(self, prompt: str) -> list[str]:
        model = f"{KIMI_PROVIDER}/{self.model}" + (f"#{self.effort}" if self.effort else "")
        return [
            f"{self.inside}/{self.binary}",
            "run",
            # Without it `opencode run` talks to a background service, which would run tools outside the jail.
            "--standalone",
            "--format",
            "json",
            "--auto",
            "-m",
            model,
            prompt,
        ]

    def parse(self, stdout: str, home: Path) -> tuple[list[Step], str, str, Usage, dict[str, Any]]:
        steps: list[Step] = []
        texts: list[str] = []
        last_text_message = ""
        tokens = {"input": 0, "output": 0, "reasoning": 0, "read": 0, "write": 0}
        tool_names: dict[str, int] = {}
        errors = []
        for event in events_of(stdout):
            part = event.get("part") or {}
            kind = event.get("type")
            if kind == "tool_use":
                tool = str(part.get("tool"))
                tool_names[tool] = tool_names.get(tool, 0) + 1
                state = part.get("state") or {}
                given = state.get("input") or {}
                call_id = str(part.get("id"))
                times = state.get("time") or {}
                begin = float(times.get("start") or event.get("timestamp") or 0) / 1000
                end = float(times.get("end") or event.get("timestamp") or 0) / 1000
                if tool in ("shell", "bash"):
                    steps.append(Step("call", str(given.get("command") or ""), call_id, begin))
                elif tool == "skill":
                    # opencode 2.4.3 names the skill in `id` (pilot review, 2026-12-13).
                    skill = given.get("id") or given.get("name") or given.get("skill") or ""
                    steps.append(Step("skill", str(skill), call_id, begin))
                else:
                    steps.append(Step("call", f"[{tool}] {json.dumps(given, ensure_ascii=False)}", call_id, begin))
                steps.append(Step("result", str(state.get("output") or state.get("error") or ""), call_id, end))
            elif kind == "text":
                text = str(part.get("text") or "")
                steps.append(Step("text", text, at=float(event.get("timestamp") or 0) / 1000))
                texts.append(text)
                last_text_message = str(part.get("messageID") or "")
            elif kind == "step_finish":
                used = part.get("tokens") or {}
                cache = used.get("cache") or {}
                tokens["input"] += int(used.get("input") or 0)
                tokens["output"] += int(used.get("output") or 0)
                tokens["reasoning"] += int(used.get("reasoning") or 0)
                tokens["read"] += int(cache.get("read") or 0)
                tokens["write"] += int(cache.get("write") or 0)
            elif kind == "error":
                errors.append(event.get("error"))
        # The answer is the text of the last message that had text.
        answer = "\n".join(
            str(e["part"].get("text") or "")
            for e in events_of(stdout)
            if e.get("type") == "text" and str((e.get("part") or {}).get("messageID") or "") == last_text_message
        )
        # opencode's step tokens keep the cache apart from `input` (canary 2026-12-13: 220 input beside 6020 read), and
        # reasoning apart from `output`: the session total adds them, each once.
        usage = Usage(
            input_tokens=tokens["input"] + tokens["read"] + tokens["write"],
            output_tokens=tokens["output"] + tokens["reasoning"],
            cache_read_tokens=tokens["read"],
            cache_write_tokens=tokens["write"],
            source="agent-files" if any(tokens.values()) else "none",
        )
        skills = sorted({s.text for s in steps if s.kind == "skill"})
        system = skills_block(skills, json.dumps({"loaded_skills": skills, "tools": tool_names}))
        return steps, answer, system, usage, {"tools": tool_names, "errors": errors, "tokens": tokens}


# ---- Antigravity CLI (agy) with a Google account ----------------------------------------------------------------

AGY_SIGNIN = Path(
    os.environ.get(
        "WCATBENCH_AGY_SIGNIN",
        str(TOOLS.parent / "signin" / "agy-home" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"),
    )
)
# agy 1.5.29's permission actions are command, read_file, write_file, read_url, mcp, execute_url, download_url and
# unsandboxed; a denied action drops its tools from the session. Its search_web has no action and stays: the gate
# counts every call to it (probe, 2026-12-13).
AGY_DENY = ("read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)", "write_file(*)")
SKILL_FILE = re.compile(r"/skills/([\w.-]+)/SKILL\.md$")
AGY_SPILL = f"{INSIDE_HOME}/.gemini/antigravity-cli/brain"


@dataclass
class AgyAgent(JailedCli):
    name: str = "agy"
    provider: str = "google-account"
    folder: Path = TOOLS / "bin"
    inside: str = "/opt/agy"
    binary: str = "agy-1.5.29"
    # www.googleapis.com serves the sign-in's eligibility check (`/oauth2/v2/userinfo`); without it no session starts
    # (canary 2026-12-13). aicode and play.googleapis.com are refused and the sessions run.
    model_hosts: frozenset[str] = frozenset(
        {"daily-cloudcode-pa.googleapis.com", "oauth2.googleapis.com", "www.googleapis.com"}
    )
    signin_sha256: str = ""

    def version(self) -> str:
        return f"agy {self.binary.removeprefix('agy-')}"

    @property
    def spill_roots(self) -> tuple[str, ...]:
        return (AGY_SPILL,)

    def prepare(self, home: Path) -> dict[str, str]:
        folder = home / ".gemini" / "antigravity-cli"
        folder.mkdir(parents=True, exist_ok=True)
        data = AGY_SIGNIN.read_bytes()
        self.signin_sha256 = hashlib.sha256(data).hexdigest()
        target = folder / AGY_SIGNIN.name
        target.write_bytes(data)
        target.chmod(0o600)
        config = home / ".gemini" / "config"
        config.mkdir(parents=True, exist_ok=True)
        # The swarm plugin runs subagents beside the counted shell.
        (config / "config.json").write_text(json.dumps({"plugins": {"swarm": {"enabled": False}}}))
        # agy reads ~/.agents/skills and ~/.gemini/skills, not ~/.claude/skills: the round's .agents copy is the one.
        return {}

    def secrets(self) -> list[str]:
        """The sign-in's tokens and account address, read in-process, so the round redacts any that a file holds."""
        data = json.loads(AGY_SIGNIN.read_bytes())
        token = data.get("token") or {}
        values = [token.get("access_token"), token.get("refresh_token"), data.get("id_token_email")]
        return [str(v) for v in values if v]

    def argv(self, prompt: str) -> list[str]:
        effort = ["--effort", self.effort] if self.effort else []
        return [
            f"{self.inside}/{self.binary}",
            "--print",
            prompt,
            "--output-format",
            "stream-json",
            # The bench jail is the sandbox.
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--model",
            self.model,
            *effort,
            "--settings",
            json.dumps({"permissions": {"deny": list(AGY_DENY)}}),
        ]

    def cleanup(self, home: Path) -> None:
        signin = home / ".gemini" / "antigravity-cli" / AGY_SIGNIN.name
        if signin.exists():
            changed = hashlib.sha256(signin.read_bytes()).hexdigest() != self.signin_sha256
            with (TOOLS.parent / "agy-signin-changes.log").open("a") as log:
                log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {home.parent} changed={'yes' if changed else 'no'}\n")
            signin.unlink()

    def parse(self, stdout: str, home: Path) -> tuple[list[Step], str, str, Usage, dict[str, Any]]:
        steps: list[Step] = []
        answer = ""
        started: dict[str, float] = {}
        tool_names: dict[str, int] = {}
        usage_raw: dict[str, Any] = {}
        status = ""
        for at, line in self.timed:
            events = events_of(line)
            if not events:
                continue
            event = events[0]
            if event.get("event") == "result":
                result = event.get("result") or {}
                answer = str(result.get("response") or "")
                usage_raw = result.get("usage") or {}
                status = str(result.get("status") or "")
                continue
            update = event.get("step_update") or {}
            if update.get("step_type") != "tool":
                continue
            call_id = str(update.get("step_index"))
            if update.get("state") == "ACTIVE":
                started.setdefault(call_id, at)
                continue
            if update.get("state") != "DONE":
                continue
            tool = str(update.get("tool_name") or "")
            info = update.get("tool_info") or {}
            given = info.get("parameters") or {}
            tool_names[tool] = tool_names.get(tool, 0) + 1
            begin = started.get(call_id, at)
            path = str(given.get("AbsolutePath") or given.get("Path") or given.get("path") or "")
            if tool == "run_command":
                steps.append(Step("call", str(given.get("CommandLine") or ""), call_id, begin))
            elif tool in ("read_file", "view_file") and (skill := SKILL_FILE.search(path)):
                steps.append(Step("skill", skill.group(1), call_id, begin))
            elif tool in ("read_file", "view_file") and path.startswith(f"{AGY_SPILL}/"):
                # agy saves a long shell output under its brain folder and the model reads the rest there: reading it
                # is reading what the counted call printed, as Claude Code's spill file is (pilot, 2026-12-13).
                steps.append(Step("call", f"cat {shlex.quote(path)}", call_id, begin))
            else:
                steps.append(Step("call", f"[{tool}] {json.dumps(given, ensure_ascii=False)}", call_id, begin))
            steps.append(Step("result", str(info.get("output") or ""), call_id, at))
        # agy's input_tokens leave the cache out (probe: a step of 2,149 input beside 7,734 cache reads, total_tokens =
        # input + output), and thinking apart from output: the session total adds each once.
        cache = int(usage_raw.get("cache_read_tokens") or 0)
        usage = Usage(
            input_tokens=int(usage_raw.get("input_tokens") or 0) + cache,
            output_tokens=int(usage_raw.get("output_tokens") or 0) + int(usage_raw.get("thinking_tokens") or 0),
            cache_read_tokens=cache,
            cache_write_tokens=0,
            source="agent-files" if usage_raw else "none",
        )
        label = self.model_label(home)
        skills = sorted({s.text for s in steps if s.kind == "skill"})
        system = skills_block(skills, json.dumps({"loaded_skills": skills, "tools": tool_names, "model_label": label}))
        return steps, answer, system, usage, {"tools": tool_names, "status": status, "model_label": label}

    @staticmethod
    def model_label(home: Path) -> str:
        """The model and effort agy says it ran, from its own log ("Gemini 4 Hydrogen (High)")."""
        labels = []
        for log in sorted((home / ".gemini" / "antigravity-cli" / "log").glob("cli-*.log")):
            labels += re.findall(
                r'selected model override to backend: label="([^"]+)"', log.read_text(errors="replace")
            )
        return labels[-1] if labels else ""

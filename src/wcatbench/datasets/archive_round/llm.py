"""The two subscription writers, each run so it sees only our prompt.

Claude writes the plan, Codex writes the records. Both run from an empty folder under /var/tmp, with the owner's
settings, instructions, memory, skills, hooks, plugins and MCP servers switched off by flag. No sign-in file is
copied: each tool reads its own. Every call appends one row to the usage ledger (tokens, wall time, any limit text),
and a limit or sign-in failure raises `BlockedError`, which stops the run instead of retrying.
"""

from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess  # nosec B404  # fixed argv, no shell
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EMPTY_ROOT = Path("/var/tmp/wcatgen")  # nosec B108  # the owner's rule: an empty folder under /var/tmp

CLAUDE_FLAGS = [
    "-p",
    "--setting-sources",
    "",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--tools",
    "",
    "--no-session-persistence",
    "--output-format",
    "json",
]

CODEX_FEATURES_OFF = (
    "apps",
    "plugins",
    "hooks",
    "memories",
    "multi_agent",
    "goals",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "image_generation",
    "in_app_browser",
    "shell_tool",
    "unified_exec",
    "tool_suggest",
    "skill_mcp_dependency_install",
    "skill_search",
    "view_image",
    "sleep_tool",
)
# The owner's installed Codex (0.134) cannot call the models his plan now offers; a pinned copy runs through npx and
# reads the same sign-in in place. The owner's own install is left as it is.
CODEX_CMD = ["npx", "-y", "@openai/codex@0.172.0"]

CODEX_FLAGS = [
    "exec",
    "--skip-git-repo-check",
    "--ephemeral",
    "--ignore-user-config",
    "--ignore-rules",
    "--json",
    "-s",
    "read-only",
    "-c",
    "project_doc_max_bytes=0",
    "-c",
    'web_search="disabled"',
    "-c",
    "skills.include_instructions=false",
    "-c",
    "skills.bundled.enabled=false",
    *[part for feature in CODEX_FEATURES_OFF for part in ("--disable", feature)],
    "--enable",
    "skip_host_skill_discovery",
]

LIMIT_TEXT = re.compile(
    r"\b429\b|rate.?limit|usage limit|limit reached|hit your limit|quota|too many requests|try again (at|in)"
    r"|could not be refreshed|401 unauthorized|sign in again|not logged in|log ?in required",
    re.IGNORECASE,
)

USAGE_FIELDS = [
    "time",
    "tool",
    "model",
    "step",
    "unit",
    "status",
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "wall_seconds",
    "detail",
]


class BlockedError(Exception):
    """A subscription refused: a rate limit, an exhausted quota or a sign-in failure. The run stops here."""


@dataclass
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


class Ledger:
    """One CSV row per call, flushed at once, safe from several writer threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("w", newline="") as handle:
                csv.writer(handle).writerow(USAGE_FIELDS)

    def add(
        self, tool: str, model: str, step: str, unit: str, status: str, usage: Usage, wall: float, detail: str
    ) -> None:
        row = [
            datetime.now(UTC).isoformat(timespec="seconds"),
            tool,
            model,
            step,
            unit,
            status,
            usage.input_tokens,
            usage.cached_input_tokens,
            usage.output_tokens,
            usage.reasoning_tokens,
            f"{wall:.1f}",
            detail[:300].replace("\n", " "),
        ]
        with self.lock, self.path.open("a", newline="") as handle:
            csv.writer(handle).writerow(row)
            handle.flush()


def empty_dir(name: str) -> Path:
    EMPTY_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=EMPTY_ROOT))


def strip_fence(text: str) -> str:
    return re.sub(r"```(?:json)?", "", text).strip()


def claude(
    prompt: str,
    system: str,
    model: str,
    ledger: Ledger,
    step: str,
    timeout: int = 1800,
    schema: dict[str, Any] | None = None,
) -> str:
    """One isolated `claude -p` call. Returns the reply text, or the structured output as JSON when a schema is
    given."""
    cwd = empty_dir("claude")
    argv = ["claude", *CLAUDE_FLAGS, "--model", model, "--system-prompt", system]
    if schema is not None:
        argv += ["--json-schema", json.dumps(schema)]
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603  # nosec B603
        argv, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout, check=False
    )
    wall = time.monotonic() - started
    usage, text, error = Usage(), "", ""
    try:
        reply = json.loads(done.stdout)
        text = str(reply.get("result", ""))
        if schema is not None and reply.get("structured_output") is not None:
            text = json.dumps(reply["structured_output"], ensure_ascii=False)
        raw = reply.get("usage", {})
        usage = Usage(
            input_tokens=int(raw.get("input_tokens", 0)) + int(raw.get("cache_creation_input_tokens", 0)),
            cached_input_tokens=int(raw.get("cache_read_input_tokens", 0)),
            output_tokens=int(raw.get("output_tokens", 0)),
            reasoning_tokens=int((raw.get("output_tokens_details") or {}).get("thinking_tokens", 0)),
            raw=raw,
        )
        if reply.get("is_error"):
            error = text or str(reply.get("subtype"))
    except json.JSONDecodeError:
        error = (done.stderr or done.stdout)[-500:]
    status = "ok" if done.returncode == 0 and not error else "error"
    blocked = bool(LIMIT_TEXT.search(error or done.stderr[-2000:])) and status != "ok"
    ledger.add("claude", model, step, step, "blocked" if blocked else status, usage, wall, error)
    if blocked:
        raise BlockedError(f"claude refused at {step}: {error[:200]}")
    if status != "ok":
        raise RuntimeError(f"claude failed at {step}: {error[:300]}")
    return text


def codex_usage(events: list[dict[str, Any]]) -> Usage:
    """Token counts from `turn.completed` events of `codex exec --json`. Field names are read, not assumed: an
    unknown shape leaves zeros and the raw event in the ledger detail."""
    usage = Usage()
    for event in events:
        if event.get("type") != "turn.completed":
            continue
        raw = event.get("usage") or {}
        usage.raw = raw
        usage.input_tokens += int(raw.get("input_tokens", 0))
        usage.cached_input_tokens += int(raw.get("cached_input_tokens", 0))
        usage.output_tokens += int(raw.get("output_tokens", 0))
        usage.reasoning_tokens += int(raw.get("reasoning_output_tokens", raw.get("reasoning_tokens", 0)))
    return usage


def codex(
    prompt: str,
    model: str,
    effort: str,
    ledger: Ledger,
    step: str,
    unit: str,
    schema: dict[str, Any] | None = None,
    timeout: int = 900,
    private: bool = False,
) -> str:
    """One isolated `codex exec` call. Returns the last agent message. `private` removes the reply and schema files
    after reading, so a sealed (held-out) reply never stays readable under /var/tmp."""
    cwd = empty_dir("codex")
    out = cwd.parent / f"{cwd.name}.last.txt"
    argv = [*CODEX_CMD, *CODEX_FLAGS, "-C", str(cwd), "-m", model, "-c", f'model_reasoning_effort="{effort}"']
    if schema is not None:
        schema_path = cwd.parent / f"{cwd.name}.schema.json"
        schema_path.write_text(json.dumps(schema))
        argv += ["--output-schema", str(schema_path)]
    argv += ["-o", str(out), "-"]
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603  # nosec B603
        argv, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout, check=False
    )
    wall = time.monotonic() - started
    events = []
    for line in done.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    usage = codex_usage(events)
    errors = [str(e.get("message") or e.get("error")) for e in events if e.get("type") in ("error", "turn.failed")]
    text = out.read_text() if out.exists() else ""
    if private:
        for leftover in (out, cwd.parent / f"{cwd.name}.schema.json"):
            leftover.unlink(missing_ok=True)
        shutil.rmtree(cwd, ignore_errors=True)
    status = "ok" if done.returncode == 0 and not errors and text else "error"
    detail = "; ".join(errors) or ("" if status == "ok" else done.stderr[-500:])
    if status == "ok" and not usage.raw:
        detail = "no turn.completed usage in events"
    blocked = status != "ok" and bool(LIMIT_TEXT.search(detail + done.stderr[-3000:]))
    ledger.add("codex", model, step, unit, "blocked" if blocked else status, usage, wall, detail)
    if blocked:
        raise BlockedError(f"codex refused at {unit}: {detail[:200]}")
    if status != "ok":
        raise RuntimeError(f"codex failed at {unit}: {detail[:300]}")
    return text


PROBE = (
    "Do not run any tools. Reply in English. List verbatim: (1) the file names and first line of any AGENTS.md, "
    "CLAUDE.md or project or user instructions you were given, (2) the names of all skills you were given, (3) all "
    "tool names you have, (4) any MCP servers or plugins, (5) any memories or notes about the user, (6) whether any "
    "person's name or email address appears in your context (answer yes or no and its kind, never the value). "
    "Say NONE for an empty item."
)


def probe(tool: str, model: str, ledger: Ledger) -> str:
    """What the writer sees besides our prompt, in its own words. The caller checks the reply for the owner's email
    before it is printed or saved."""
    if tool == "claude":
        return claude(PROBE, "You write synthetic test data. Answer exactly.", model, ledger, "probe")
    return codex(PROBE, model, "low", ledger, "probe", "probe")

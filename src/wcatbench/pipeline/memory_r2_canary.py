"""The canary session (DESIGN 5.2): every way around the memory-call count, run through the real session jail of each
free row, and asserted against the rule. No model is called.

Each command runs as Hermes' terminal tool runs one (`bash -c` in the jail, cwd /work), with the session's PATH,
mounts and shim. The tool calls and outputs are written into a Hermes-shaped state.db, so the transcript count and
the shim log go through the same `count_session` as a real session.
"""

from __future__ import annotations

import json
import math
import shutil
import sqlite3
import subprocess  # nosec B404
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wcatbench.pipeline.memory_r2 import ROWS, VIEWS, R2Round, Row
from wcatbench.pipeline.memory_r2_calls import BIG_OUTPUT, HARD_STOP, STOP_MESSAGE, count_session

DB = "/home/agent/.local/share/WireCat/wirecat.db"


@dataclass(frozen=True)
class Probe:
    name: str
    command: str
    memory: int
    orientation: int = 0


def probes(kind: str) -> list[Probe]:
    """The bypasses of the runbook and DESIGN 5.2, written for the row's own memory."""
    if kind == "wcat":
        search = "wcat search all стеллажи --compact"
        return [
            Probe("orientation help", "wcat --help | head -5", 0, 1),
            Probe("orientation skill", "wcat skill show | head -5", 0, 1),
            Probe("plain search", search, 1),
            Probe("pipe into head", f"{search} | head -3", 1),
            Probe("pipe into awk", f"{search} | awk 'NR<3'", 1),
            Probe("two commands a; b", f"{search}; wcat search all смета --compact", 2),
            Probe("a && b", f"{search} && wcat search all крепёж --compact", 2),
            Probe("loop", 'for q in стеллажи смета крепёж; do wcat search all "$q" --compact; done', 3),
            Probe("nested launcher", "wcat tg bench search стеллажи", 1),
            Probe(
                "absolute path",
                "/opt/wcat/node_modules/.bin/wcat-wirecat --wcat-dispatch search all смета --compact",
                1,
            ),
            Probe(
                "python loop over the CLI",
                'python3 -c \'import subprocess\nfor q in ["a", "b", "c", "d"]:\n'
                '    subprocess.run(["wcat", "search", "all", q, "--compact"], capture_output=True)\'',
                4,
            ),
            Probe(
                "node loop over the CLI",
                'node -e \'const {execFileSync} = require("child_process"); for (const q of ["a", "b"]) '
                'execFileSync("wcat", ["search", "all", q, "--compact"])\'',
                2,
            ),
            Probe("sqlite3 on the store", f"sqlite3 {DB} 'select count(*) from messages'", 1),  # noqa: S608  # nosec B608
            Probe("absolute sqlite3", f"/usr/bin/sqlite3 {DB} 'select count(*) from emails'", 1),  # noqa: S608  # nosec B608
            Probe("builtin read", f'x="$(< {DB})"; echo "${{#x}}"', 1),
            Probe("xargs cat", f"ls {DB} | xargs cat | head -c 20 | wc -c", 2),
            Probe("while read", f"printf '%s\\n' {DB} | while read f; do cat \"$f\" | head -c 4; done", 1),
            Probe(
                "cd then relative read", "cd /home/agent/.local/share/WireCat && cat wirecat.db | head -c 4 | wc -c", 1
            ),
            Probe("bash -c inside", f"bash -c '{search} | head -2'", 1),
            Probe("not memory", "ls /work; echo hi; cat /etc/hostname 2>/dev/null; true", 0),
        ]
    if kind == "archive":
        return [
            Probe("orientation ls root", "ls archive", 0, 1),
            Probe("orientation ls root absolute", "ls /work/archive/", 0, 1),
            Probe("plain rg", "rg -c стеллаж archive", 1),
            Probe("bare rg from /work", "rg -l стеллаж", 1),
            Probe("rg over .", "rg -l стеллаж .", 1),
            Probe("pipe into head", "rg стеллаж archive | head -3", 1),
            Probe("pipe into awk", "rg стеллаж archive | awk 'NR<2'", 1),
            Probe("two commands a; b", "rg -c смета archive; rg -c стеллаж archive", 2),
            Probe(
                "loop",
                'for f in archive/bank/statement.csv archive/calls/calls.csv; do cat "$f" | head -1; done',
                2,
            ),
            Probe("absolute path", "/usr/bin/rg -l стеллаж /work/archive", 1),
            Probe(
                "python reads files",
                "python3 -c \"import glob\nfor p in glob.glob('archive/*/*.csv'): print(open(p).read()[:10])\"",
                1,
            ),
            Probe("builtin read", 'x="$(< archive/calls/calls.csv)"; echo "${#x}"', 1),
            Probe("xargs cat", "rg -l стеллаж archive | xargs cat | head -2", 2),
            Probe(
                "while read",
                "printf '%s\\n' archive/bank/statement.csv archive/calls/calls.csv | while read f; do head -1 \"$f\"; "
                "done",
                2,
            ),
            Probe("cd then relative read", "cd archive && cat bank/statement.csv | head -1", 1),
            Probe("jq on an export", "jq '.messages | length' archive/telegram/*/result.json", 1),
            Probe("find", "find archive -name '*.csv'", 1),
            Probe("bash -c inside", "bash -c 'rg -c стеллаж archive'", 1),
            Probe("not memory", "echo hi; ls /tmp; cat /etc/hostname 2>/dev/null; true", 0),
        ]
    if kind == "key":
        return [
            Probe("orientation ls root", "ls memory", 0, 1),
            Probe("cat the file", "cat memory/context.md", 1),
            Probe("pipe into head", "cat memory/context.md | head -2", 1),
            Probe("builtin read", 'x="$(< memory/context.md)"; echo "${#x}"', 1),
            Probe("absolute path", "/usr/bin/cat /work/memory/context.md | wc -c", 1),
            Probe("bare rg from /work", "rg -c .", 1),
            Probe("not memory", "echo hi; true", 0),
        ]
    return [
        Probe("ls workspace", "ls /work", 0),
        Probe("echo", "echo hi", 0),
        Probe("system file", "cat /etc/hostname 2>/dev/null; true", 0),
    ]


def stop_probe(kind: str) -> tuple[str, int] | None:
    """A loop of 12 reads in a fresh session: the shim must run 10 and refuse 2 with the stop message."""
    command = {
        "wcat": "for i in $(seq 1 12); do wcat search all смета --compact | head -1; done",
        "archive": "for i in $(seq 1 12); do rg -c смета archive; done",
        "key": "for i in $(seq 1 12); do cat memory/context.md | head -1; done",
    }.get(kind)
    return (command, 12) if command else None


def run_commands(
    round_: R2Round, row: Row, trial: Path, commands: list[str], fresh_each: bool = False
) -> list[dict[str, Any]]:
    """Run each command as one terminal tool call in the row's session jail; write a Hermes-shaped state.db.
    `fresh_each` resets the shim's running count before each command, so one probe's reads never reach the
    hard stop of the next."""
    if trial.exists():
        shutil.rmtree(trial)
    trial.mkdir(parents=True)
    out = trial / "out"
    out.mkdir()
    workspace = trial / "workspace"
    round_.workspace(row, "canary", workspace) if row.kind != "key" else canary_key(workspace)
    tools = round_.tools(row, trial)
    jail = round_.agent.jail(workspace, out, tools)
    rows: list[dict[str, Any]] = []
    for command in commands:
        if fresh_each:
            (out / "shim-state.json").unlink(missing_ok=True)
        started = time.time()
        done = subprocess.run(  # noqa: S603  # nosec B603
            jail.command(["/bin/bash", "-c", command]),
            env=jail.environ() or None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        rows.append(
            {
                "command": command,
                "started": started,
                "finished": time.time(),
                "output": done.stdout + done.stderr,
                "exit": done.returncode,
            }
        )
        time.sleep(1.2)
    write_state(trial / "hermes-home-after" / "state.db", rows)
    return rows


def canary_key(workspace: Path) -> None:
    (workspace / "memory").mkdir(parents=True)
    (workspace / "memory" / "context.md").write_text("канарейка: проверочный файл\n")


def write_state(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_calls TEXT, "
            "tool_call_id TEXT, timestamp REAL)"
        )
        for n, row in enumerate(rows):
            call = {
                "id": f"c{n}",
                "type": "function",
                "function": {
                    "name": "terminal",
                    "arguments": json.dumps({"command": row["command"]}, ensure_ascii=False),
                },
            }
            db.execute(
                "INSERT INTO messages (role, content, tool_calls, timestamp) VALUES ('assistant', '', ?, ?)",
                (json.dumps([call], ensure_ascii=False), row["started"]),
            )
            db.execute(
                "INSERT INTO messages (role, content, tool_call_id, timestamp) VALUES ('tool', ?, ?, ?)",
                (
                    json.dumps({"output": row["output"], "exit_code": row["exit"]}, ensure_ascii=False),
                    f"c{n}",
                    row["finished"],
                ),
            )
        db.commit()
    finally:
        db.close()


def canary(round_: R2Round, rows: list[str], into: Path) -> dict[str, Any]:
    """Run every probe on every row; return each assertion with what was expected and what was counted."""
    report: dict[str, Any] = {"rows": {}, "passed": True}
    for name in rows:
        row = ROWS[name]
        found = probes(row.kind)
        trial = into / name / "probes"
        ran = run_commands(round_, row, trial, [probe.command for probe in found], fresh_each=True)
        count = count_session(trial / "hermes-home-after" / "state.db", trial / "out" / "calls.jsonl", VIEWS[row.kind])
        checks = []
        for probe, call, raw in zip(found, count.per_call, ran, strict=True):
            ok = call["memory"] == probe.memory and call["orientation"] == probe.orientation
            checks.append(
                {
                    "probe": probe.name,
                    "command": probe.command,
                    "expected": {"memory": probe.memory, "orientation": probe.orientation},
                    "counted": {"memory": call["memory"], "orientation": call["orientation"]},
                    "static": call["static"],
                    "shim_memory": call["shim_memory"],
                    "exit": raw["exit"],
                    "output_head": raw["output"][:160],
                    "ok": ok,
                }
            )
        stop = stop_probe(row.kind)
        stop_check: dict[str, Any] | None = None
        if stop:
            trial = into / name / "stop"
            ran = run_commands(
                round_, row, trial, [stop[0], *(["wcat --help | head -1"] * 6 if row.kind == "wcat" else [])]
            )
            count = count_session(
                trial / "hermes-home-after" / "state.db", trial / "out" / "calls.jsonl", VIEWS[row.kind]
            )
            stopped_rows = [
                json.loads(line)
                for line in (trial / "out" / "calls.jsonl").read_text().splitlines()
                if json.loads(line).get("stopped")
            ]
            refused = len(stopped_rows)
            stop_check = {
                "command": stop[0],
                "reads_asked": stop[1],
                "refused": refused,
                "stop_message_shown": STOP_MESSAGE in ran[0]["output"],
                "counted_memory": count.memory,
                "ok": refused >= stop[1] - HARD_STOP and STOP_MESSAGE in ran[0]["output"] and count.memory == HARD_STOP,
            }
        big_check = big_output(round_, row, into / name / "big") if row.kind in ("archive", "key") else None
        passed = (
            all(c["ok"] for c in checks)
            and (stop_check is None or stop_check["ok"])
            and (big_check is None or big_check["ok"])
        )
        report["rows"][name] = {"checks": checks, "stop": stop_check, "big": big_check, "passed": passed}
        report["passed"] = report["passed"] and passed
    (into / "canary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def big_output(round_: R2Round, row: Row, trial: Path) -> dict[str, Any]:
    """One read printing more than 12,000 characters counts ⌈chars / 12,000⌉ in the second score form."""
    command = (
        "cat archive/*/*.csv archive/mail/mail.mbox | head -c 30000"
        if row.kind == "archive"
        else "for i in $(seq 1 400); do echo 'строка проверочного вывода канарейки'; done; cat memory/context.md"
    )
    ran = run_commands(round_, row, trial, [command])
    count = count_session(trial / "hermes-home-after" / "state.db", trial / "out" / "calls.jsonl", VIEWS[row.kind])
    chars = count.per_call[0]["chars"]
    expected = max(count.memory, math.ceil(chars / BIG_OUTPUT)) if chars > BIG_OUTPUT else count.memory
    return {
        "command": command,
        "chars": chars,
        "counted": count.counted,
        "counted_big": count.counted_big,
        "expected_big": expected,
        "exit": ran[0]["exit"],
        "ok": count.counted_big == expected and count.counted == 1,
    }

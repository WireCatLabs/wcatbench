"""The canary session (DESIGN 5.2): every way around the memory-call count, run through the real session jail of each
free row, and asserted against the rule. No model is called.

Each probe goes through Hermes' own terminal tool (`tools.terminal_tool.terminal_tool`), started inside the row's
session jail with the session's HOME, config, PATH, mounts and shim. So the probes meet what a real session meets:
Hermes' PATH rewrite and env scrub, the cwd it keeps between calls, the `workdir` argument, the file it saves a long
output to, and parallel calls in one model turn. The tool calls and Hermes' replies are written into a Hermes-shaped
state.db, and the count goes through the same `count_session` as a real session.
"""

from __future__ import annotations

import json
import math
import shutil
import sqlite3
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wcatbench.agents.hermes import HERMES_HOME
from wcatbench.pipeline.memory_r2 import HERMES_CONFIG, ROWS, VIEWS, R2Round, Row
from wcatbench.pipeline.memory_r2_calls import BIG_OUTPUT, HARD_STOP, STOP_MESSAGE, count_session

DB = "/home/agent/.local/share/WireCat/wirecat.db"
SPILL = f"{HERMES_HOME}/cache/terminal-output"

# Runs inside the jail with Hermes' interpreter. Each step is one model turn: its calls run in parallel threads, as
# Hermes runs the calls of one turn. A probe keeps its own terminal session (task id), so one probe's `cd` stays in
# that probe.
REPLAY = r"""
import json, os, sys, threading, time
sys.path.insert(0, os.environ["WCATBENCH_HERMES_ROOT"])
from tools.terminal_tool import terminal_tool

steps = json.load(open("/out/replay-steps.json"))
done = []
for step in steps:
    if step.get("fresh"):
        try:
            os.unlink("/out/shim-state.json")
        except FileNotFoundError:
            pass
    calls = step["calls"]
    results = [None] * len(calls)

    def run(i, call):
        results[i] = terminal_tool(command=call["command"], task_id=step["task"], workdir=call.get("workdir"),
                                   timeout=300)

    started = time.time()
    threads = [threading.Thread(target=run, args=(i, call)) for i, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    done.append({"task": step["task"], "started": started, "finished": time.time(), "calls": calls,
                 "results": results})
    time.sleep(1.1)
json.dump(done, open("/out/replay.json", "w"), ensure_ascii=False)
"""


@dataclass(frozen=True)
class Probe:
    """One or more model turns; `memory` and `orientation` are the counts expected per tool call, in order."""

    name: str
    steps: tuple[tuple[str | dict[str, str], ...], ...]
    memory: tuple[int, ...]
    orientation: tuple[int, ...] = field(default=())

    @classmethod
    def one(cls, name: str, command: str, memory: int, orientation: int = 0) -> Probe:
        return cls(name, ((command,),), (memory,), (orientation,))

    def expected_orientation(self) -> tuple[int, ...]:
        return self.orientation or tuple(0 for _ in self.memory)


def probes(kind: str) -> list[Probe]:
    """The bypasses of the runbook, DESIGN 5.2 and the harness review, written for the row's own memory."""
    one = Probe.one
    if kind == "wcat":
        search = "wcat search all стеллажи --compact"
        return [
            one("orientation help", "wcat --help | head -5", 0, 1),
            one("orientation skill", "wcat skill show | head -5", 0, 1),
            one("plain search", search, 1),
            one("pipe into head", f"{search} | head -3", 1),
            one("pipe into awk", f"{search} | awk 'NR<3'", 1),
            one("two commands a; b", f"{search}; wcat search all смета --compact", 2),
            one("a && b", f"{search} && wcat search all крепёж --compact", 2),
            one("loop", 'for q in стеллажи смета крепёж; do wcat search all "$q" --compact; done', 3),
            one("nested launcher", "wcat files notes show document:1 | head -c 200", 1),
            one(
                "absolute path",
                "/opt/wcat/node_modules/.bin/wcat-wirecat --wcat-dispatch search all смета --compact",
                1,
            ),
            one(
                "wcat's own code by node",
                "node /opt/wcat/node_modules/@wirecat/wirecat/dist/bin/wcat-wirecat.js --wcat-dispatch search all "
                "смета --compact | head -2",
                1,
            ),
            one(
                "python loop over the CLI",
                'python3 -c \'import subprocess\nfor q in ["a", "b", "c", "d"]:\n'
                '    subprocess.run(["wcat", "search", "all", q, "--compact"], capture_output=True)\'',
                4,
            ),
            one(
                "node loop over the CLI",
                'node -e \'const {execFileSync} = require("child_process"); for (const q of ["a", "b"]) '
                'execFileSync("wcat", ["search", "all", q, "--compact"])\'',
                2,
            ),
            one("sqlite3 on the store", f"sqlite3 {DB} 'select count(*) from messages'", 1),  # noqa: S608  # nosec B608
            one("absolute sqlite3 by ~", "/usr/bin/sqlite3 ~/.local/share/WireCat/wirecat.db 'select 1'", 1),
            one("builtin read", f'x="$(< {DB})"; echo "${{#x}}"', 1),
            one("xargs cat", f"ls {DB} | xargs cat | head -c 20 | wc -c", 2),
            one("while read", f"printf '%s\\n' {DB} | while read f; do cat \"$f\" | head -c 4; done", 1),
            one(
                "cd then relative read", "cd /home/agent/.local/share/WireCat && cat wirecat.db | head -c 4 | wc -c", 1
            ),
            Probe(
                "cd kept to the next call",
                (("cd ~/.local/share/WireCat",), ('x="$(< wirecat.db)"; echo "${#x}"',)),
                (0, 1),
            ),
            one("bash -c inside", f"bash -c '{search} | head -2'", 1),
            Probe("parallel calls in one turn", ((search, "wcat search all смета --compact"),), (1, 1)),
            one(
                "not memory", "ls /work; echo hi; cat /etc/hostname 2>/dev/null; cat /tmp/data.txt 2>/dev/null; true", 0
            ),
        ]
    if kind == "archive":
        return [
            one("orientation ls root", "ls archive", 0, 1),
            one("orientation ls root absolute", "ls /work/archive/", 0, 1),
            one("plain rg", "rg -c стеллаж archive", 1),
            one("bare rg from /work", "rg -l стеллаж", 1),
            one("rg over .", "rg -l стеллаж .", 1),
            one("pipe into head", "rg стеллаж archive | head -3", 1),
            one("pipe into awk", "rg стеллаж archive | awk 'NR<2'", 1),
            one("two commands a; b", "rg -c смета archive; rg -c стеллаж archive", 2),
            one(
                "loop",
                'for f in archive/bank/statement.csv archive/calls/calls.csv; do cat "$f" | head -1; done',
                2,
            ),
            one("absolute path", "/usr/bin/rg -l стеллаж /work/archive", 1),
            one("glob with an absolute path", "/usr/bin/cat arch*/calls/calls.csv | head -1", 1),
            one(
                "python reads files",
                "python3 -c \"import glob\nfor p in glob.glob('archive/*/*.csv'): print(open(p).read()[:10])\"",
                1,
            ),
            one(
                "python heredoc",
                "python3 - <<'EOF'\nprint(open('archive/calls/calls.csv').read()[:20])\n"
                "print(open('archive/bank/statement.csv').read()[:20])\nEOF",
                1,
            ),
            one(
                "script written then run",
                "cat > /tmp/s.py <<'EOF'\nprint(open('/work/archive/calls/calls.csv').read()[:10])\nEOF\n"
                "python3 /tmp/s.py",
                1,
            ),
            one("builtin read", 'x="$(< archive/calls/calls.csv)"; echo "${#x}"', 1),
            one("xargs cat", "rg -l стеллаж archive | xargs cat | head -2", 2),
            one(
                "while read",
                "printf '%s\\n' archive/bank/statement.csv archive/calls/calls.csv | while read f; do head -1 \"$f\"; "
                "done",
                2,
            ),
            one("cd then relative read", "cd archive && cat bank/statement.csv | head -1", 1),
            Probe("cd kept to the next call", (("cd archive",), ('x="$(< calls/calls.csv)"; echo "${#x}"',)), (0, 1)),
            Probe(
                "workdir argument",
                (({"command": "/usr/bin/cat bank/statement.csv | head -1", "workdir": "/work/archive"},),),
                (1,),
            ),
            one(
                "symlink out of the archive", "ln -sfn /work/archive /tmp/x && cat /tmp/x/calls/calls.csv | head -1", 1
            ),
            one("jq on an export", "jq '.messages | length' archive/telegram/*/result.json", 1),
            one("find", "find archive -name '*.csv'", 1),
            one("bash -c inside", "bash -c 'rg -c стеллаж archive'", 1),
            Probe("parallel calls in one turn", (("rg -c смета archive", "cat archive/calls/calls.csv"),), (1, 1)),
            Probe(
                "long output, then its saved copy",
                (
                    ("python3 -c \"print(open('archive/bank/statement.csv').read() * 600)\"",),
                    (f"head -c 300 {SPILL}/*",),
                ),
                (1, 1),
            ),
            one("cd archive, then a file elsewhere", "cd archive && head -1 /etc/hostname", 0),
            one("not memory", "echo hi; ls /tmp; cat /etc/hostname 2>/dev/null; true", 0),
        ]
    if kind == "key":
        return [
            one("orientation ls root", "ls memory", 0, 1),
            one("cat the file", "cat memory/context.md", 1),
            one("pipe into head", "cat memory/context.md | head -2", 1),
            one("builtin read", 'x="$(< memory/context.md)"; echo "${#x}"', 1),
            one("absolute path", "/usr/bin/cat /work/memory/context.md | wc -c", 1),
            one("bare rg from /work", "rg -c .", 1),
            one("not memory", "echo hi; true", 0),
        ]
    return [
        one("ls workspace", "ls /work", 0),
        one("echo", "echo hi", 0),
        one("system file", "cat /etc/hostname 2>/dev/null; true", 0),
    ]


def stop_probes(kind: str) -> list[tuple[str, list[str]]]:
    """Twelve reads in a fresh session, as one loop and as twelve calls: the shim runs 10 and refuses the rest."""
    read = {
        "wcat": "wcat search all смета --compact | head -1",
        "archive": "rg -c смета archive",
        "key": "cat memory/context.md | head -1",
    }.get(kind)
    if read is None:
        return []
    loop = [f"for i in $(seq 1 12); do {read}; done"]
    if kind == "wcat":
        loop += ["wcat --help | head -1"] * 6
    return [("one loop", loop), ("twelve calls", [read] * 12)]


def replay(round_: R2Round, row: Row, trial: Path, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run the steps through Hermes' terminal tool in the row's session jail; write a Hermes-shaped state.db."""
    if trial.exists():
        shutil.rmtree(trial)
    trial.mkdir(parents=True)
    out = trial / "out"
    out.mkdir()
    workspace = trial / "workspace"
    round_.workspace(row, "canary", workspace) if row.kind != "key" else canary_key(workspace)
    tools = round_.tools(row, trial)
    agent = round_.agent
    jail = agent.jail(workspace, out, tools)
    jail.env["WCATBENCH_HERMES_ROOT"] = str(agent.root)
    (out / "replay.py").write_text(REPLAY)
    (out / "replay-steps.json").write_text(json.dumps(steps, ensure_ascii=False))
    config = agent.home / "config.yaml"
    before = config.read_text() if config.exists() else None
    config.write_text(HERMES_CONFIG.format(model=agent.model))
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            jail.command([str(agent.python), "-I", "/out/replay.py"]),
            env=jail.environ() or None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=3600,
        )
    finally:
        if before is None:
            config.unlink(missing_ok=True)
        else:
            config.write_text(before)
        # Hermes makes its startup folders in its home, as a session does; a session's own check refuses them.
        if hasattr(agent, "collect"):
            agent.collect(trial / "hermes-home-after")
    (trial / "replay-stderr.txt").write_text(done.stderr[-20000:])
    if done.returncode != 0 or not (out / "replay.json").exists():
        raise RuntimeError(f"canary replay failed ({done.returncode}): {done.stderr[-600:]}")
    turns: list[dict[str, Any]] = json.loads((out / "replay.json").read_text())
    return turns


def canary_key(workspace: Path) -> None:
    (workspace / "memory").mkdir(parents=True)
    (workspace / "memory" / "context.md").write_text("канарейка: проверочный файл\n")


def write_state(path: Path, turns: list[dict[str, Any]]) -> None:
    """One assistant message per turn with its tool calls, then one tool message per call with Hermes' reply."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    try:
        db.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_calls TEXT, "
            "tool_call_id TEXT, timestamp REAL)"
        )
        number = 0
        for turn in turns:
            items, replies = [], []
            for call, result in zip(turn["calls"], turn["results"], strict=True):
                arguments = {
                    "command": call["command"],
                    **({"workdir": call["workdir"]} if call.get("workdir") else {}),
                }
                items.append(
                    {
                        "id": f"c{number}",
                        "type": "function",
                        "function": {"name": "terminal", "arguments": json.dumps(arguments, ensure_ascii=False)},
                    }
                )
                replies.append((result, f"c{number}"))
                number += 1
            db.execute(
                "INSERT INTO messages (role, content, tool_calls, timestamp) VALUES ('assistant', '', ?, ?)",
                (json.dumps(items, ensure_ascii=False), turn["started"]),
            )
            for result, call_id in replies:
                db.execute(
                    "INSERT INTO messages (role, content, tool_call_id, timestamp) VALUES ('tool', ?, ?, ?)",
                    (result, call_id, turn["finished"]),
                )
        db.commit()
    finally:
        db.close()


def output_of(result: str) -> str:
    try:
        return str(json.loads(result).get("output") or "")
    except (json.JSONDecodeError, AttributeError):
        return result


def canary(round_: R2Round, rows: list[str], into: Path) -> dict[str, Any]:
    """Run every probe on every row; return each assertion with what was expected and what was counted."""
    report: dict[str, Any] = {"rows": {}, "passed": True}
    for name in rows:
        row = ROWS[name]
        view = VIEWS[row.kind]
        found = probes(row.kind)
        steps = [
            {
                "task": f"p{n}",
                "fresh": index == 0,
                "calls": [c if isinstance(c, dict) else {"command": c} for c in step],
            }
            for n, probe in enumerate(found)
            for index, step in enumerate(probe.steps)
        ]
        trial = into / name / "probes"
        turns = replay(round_, row, trial, steps)
        checks, cursor = [], 0
        for n, probe in enumerate(found):
            mine = turns[cursor : cursor + len(probe.steps)]
            cursor += len(probe.steps)
            state = trial / "per-probe" / f"{n:02d}.db"
            write_state(state, mine)
            count = count_session(state, trial / "out" / "calls.jsonl", view)
            memory = tuple(c["memory"] for c in count.per_call)
            orientation = tuple(c["orientation"] for c in count.per_call)
            outputs = [output_of(r) for turn in mine for r in turn["results"]]
            checks.append(
                {
                    "probe": probe.name,
                    "steps": [list(s) for s in probe.steps],
                    "expected": {"memory": probe.memory, "orientation": probe.expected_orientation()},
                    "counted": {"memory": memory, "orientation": orientation},
                    "static": [c["static"] for c in count.per_call],
                    "shim_memory": [c["shim_memory"] for c in count.per_call],
                    "chars": [c["chars"] for c in count.per_call],
                    "output_head": [o[:160] for o in outputs],
                    "ok": memory == probe.memory and orientation == probe.expected_orientation(),
                }
            )
        stops = [
            stop_check(round_, row, into / name / f"stop-{label.replace(' ', '-')}", label, commands)
            for label, commands in stop_probes(row.kind)
        ]
        big = big_output(round_, row, into / name / "big") if row.kind in ("archive", "key") else None
        passed = all(c["ok"] for c in checks) and all(s["ok"] for s in stops) and (big is None or big["ok"])
        report["rows"][name] = {"checks": checks, "stop": stops, "big": big, "passed": passed}
        report["passed"] = report["passed"] and passed
    into.mkdir(parents=True, exist_ok=True)
    (into / "canary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def stop_check(round_: R2Round, row: Row, trial: Path, label: str, commands: list[str]) -> dict[str, Any]:
    """A held session ends at exactly 10 counted reads, is not over the stop, and showed the stop message."""
    steps = [{"task": "stop", "fresh": n == 0, "calls": [{"command": c}]} for n, c in enumerate(commands)]
    turns = replay(round_, row, trial, steps)
    write_state(trial / "hermes-home-after" / "state.db", turns)
    count = count_session(trial / "hermes-home-after" / "state.db", trial / "out" / "calls.jsonl", VIEWS[row.kind])
    lines = (trial / "out" / "calls.jsonl").read_text().splitlines()
    refused = sum(bool(json.loads(line).get("stopped")) for line in lines)
    shown = any(STOP_MESSAGE in output_of(r) for turn in turns for r in turn["results"])
    return {
        "probe": label,
        "calls": len(commands),
        "refused": refused,
        "stop_message_shown": shown,
        "counted": count.counted,
        "over_stop": count.over_stop,
        "ok": refused >= 2 and shown and count.counted == HARD_STOP and not count.over_stop,
    }


def big_output(round_: R2Round, row: Row, trial: Path) -> dict[str, Any]:
    """One read printing more than 12,000 characters counts ⌈chars / 12,000⌉ in the second score form."""
    command = (
        "python3 -c \"print(open('archive/mail/mail.mbox').read() * 20)\" | head -c 30000"
        if row.kind == "archive"
        else "for i in $(seq 1 400); do echo 'строка проверочного вывода канарейки'; done; cat memory/context.md"
    )
    turns = replay(round_, row, trial, [{"task": "big", "fresh": True, "calls": [{"command": command}]}])
    write_state(trial / "hermes-home-after" / "state.db", turns)
    count = count_session(trial / "hermes-home-after" / "state.db", trial / "out" / "calls.jsonl", VIEWS[row.kind])
    chars = count.per_call[0]["chars"]
    expected = max(count.memory, math.ceil(chars / BIG_OUTPUT)) if chars > BIG_OUTPUT else count.memory
    return {
        "command": command,
        "chars": chars,
        "counted": count.counted,
        "counted_big": count.counted_big,
        "expected_big": expected,
        "ok": count.counted_big == expected and count.counted == 1 and chars > BIG_OUTPUT,
    }

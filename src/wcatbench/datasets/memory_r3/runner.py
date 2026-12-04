"""Run the pinned WireCat CLIs in a throwaway profile with no network: a bubblewrap jail whose HOME is a temp folder.

The owner's store and keyring are never reachable: the jail binds only the pinned tools, node, the native files
(read-only) and the temp HOME; D-Bus is disabled and `TZ=UTC`, so any time a store holds comes from the file's own
offset or an explicit time-zone setting, never from this machine's zone.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess  # nosec B404
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wcatbench.core.jail import Jail
from wcatbench.stores.wcat import last_json

# The wcat-b freeze pin. Earlier pins (wcat-3.10.21, wcat-3.10.23) stay installed for history: set the variable.
TOOLS = Path(os.environ.get("WCATBENCH_R3_TOOLS", "/home/leemour/.cache/wcat-bench2/tools/wcat-3.10.24"))
NODE_BIN = Path(os.environ.get("WCATBENCH_NODE_BIN", "/home/leemour/.nvm/versions/node/v24.19.0/bin"))
INSIDE_HOME = "/home/agent"
INSIDE_NATIVE = "/native"
CLIS = frozenset({"wcat", "tg", "mail", "files", "slk", "zm", "wa"})
MAX_RUNS = 1000


def filled(entry: dict[str, Any], native: str = INSIDE_NATIVE) -> list[str]:
    """An imports.json entry's command with `{profile}` and `{path}` filled, CLI name first."""
    path = f"{native}/{entry['path']}" if entry.get("path") else ""
    return [
        str(c).replace("{profile}", str(entry.get("profile") or "")).replace("{path}", path) for c in entry["command"]
    ]


def repeated(
    entry: dict[str, Any], run: Callable[[list[str]], tuple[int, dict[str, Any]]], native: str = INSIDE_NATIVE
) -> tuple[int, dict[str, Any], int, bool]:
    """Run an entry once, or until its reply's `item` matches `repeat_until` (at most `max_runs`). Returns the last
    exit code and reply, the number of runs, and whether it finished (exit non-zero also finishes)."""
    command = filled(entry, native)
    want = entry.get("repeat_until") or {}
    limit = int(entry.get("max_runs") or MAX_RUNS) if want else 1
    code, reply = 0, dict[str, Any]()
    for runs in range(1, limit + 1):
        code, reply = run(command)
        found = reply.get("item")
        item: dict[str, Any] = found if isinstance(found, dict) else {}
        if code or not want or all(item.get(k) == v for k, v in want.items()):
            return code, reply, runs, True
    return code, reply, limit, False


@dataclass
class Call:
    argv: list[str]
    code: int
    seconds: float
    reply: dict[str, Any]
    stderr: str


@dataclass
class Profile:
    """One throwaway WireCat home. `engines` is a folder of reader engines installed beforehand (unpdf), bound
    read-only where cli-core looks for them; without it a PDF read needs the network the jail does not have."""

    root: Path
    native: Path
    tools: Path = TOOLS
    engines: Path | None = None
    network: bool = False
    calls: list[Call] = field(default_factory=list)

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def database(self) -> Path:
        return self.home / ".local/share/WireCat/wirecat.db"

    def jail(self) -> Jail:
        for folder in (self.home, self.root / "tmp"):
            folder.mkdir(parents=True, exist_ok=True)
        read_only_at: tuple[tuple[Path, str], ...] = ((self.native, INSIDE_NATIVE),)
        if self.engines is not None:
            (self.home / ".local/share/WireCat/engines").mkdir(parents=True, exist_ok=True)
            read_only_at += ((self.engines, f"{INSIDE_HOME}/.local/share/WireCat/engines"),)
        return Jail(
            read_only=(self.tools, NODE_BIN),
            writable=((self.home, INSIDE_HOME), (self.root / "tmp", "/tmp")),  # noqa: S108  # nosec B108
            read_only_at=read_only_at,
            workdir=INSIDE_NATIVE,
            network=self.network,
            env={
                "PATH": f"{self.tools}/node_modules/.bin:{NODE_BIN}:/usr/bin:/bin",
                "XDG_CONFIG_HOME": f"{INSIDE_HOME}/.config",
                "XDG_STATE_HOME": f"{INSIDE_HOME}/.local/state",
                "XDG_DATA_HOME": f"{INSIDE_HOME}/.local/share",
                "XDG_CACHE_HOME": f"{INSIDE_HOME}/.cache",
                # No /run/user is bound either; this keeps any keyring lookup from even trying the bus.
                "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            },
        )

    def argv(self, command: list[str]) -> list[str]:
        """`wcat` argv as an imports.json entry writes it: the CLI name first, run through wcat's dispatcher."""
        if not command or command[0] not in CLIS:
            raise ValueError(f"not a WireCat CLI command: {command[:2]}")
        rest = command[1:] if command[0] == "wcat" else command
        return [str(self.tools / "node_modules/.bin/wcat-wirecat"), "--wcat-dispatch", *rest]

    def run(self, command: list[str], timeout: int = 1800) -> Call:
        # No `--credential-storage file`: import, config and sync verbs refuse it as an unknown option (3.10.21); no
        # run here signs in, and the jail has no session bus, so the keyring is out of reach anyway.
        args = [*command, "--json"] if "--json" not in command else command
        started = time.perf_counter()
        done = subprocess.run(  # noqa: S603  # nosec B603
            self.jail().command(self.argv(args)),
            env={},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        reply = last_json(done.stdout) or last_json(done.stderr)
        call = Call(args, done.returncode, time.perf_counter() - started, reply, done.stderr[-2000:])
        self.calls.append(call)
        return call

    def entry(self, entry: dict[str, Any]) -> list[Call]:
        """One imports.json entry, placeholders filled; a `repeat_until` entry runs until its reply says so."""
        calls: list[Call] = []

        def once(command: list[str]) -> tuple[int, dict[str, Any]]:
            calls.append(self.run(command))
            return calls[-1].code, calls[-1].reply

        if not repeated(entry, once)[3]:
            raise RuntimeError(f"{entry['path']}: still not done after {len(calls)} runs")
        return calls

    def query(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        if not self.database.exists():
            return []
        with closing(sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)) as db:
            return list(db.execute(sql, params))

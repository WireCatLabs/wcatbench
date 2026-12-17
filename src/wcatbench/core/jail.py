"""Operating-system isolation for one agent session: bubblewrap with only the named folders visible.

A throwaway HOME (core.sandbox) hides the owner's config from a polite agent. It does not stop an agent with a shell
from reading any file the user can read: in our LoCoMo round agents went after the gold answers 14 times until a
sandbox stopped them. Here the agent sees the system's programs, the folders bound below and nothing else: no home
folder, no answer key, no other session's files.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wcatbench.core.errors import PermanentError


def last_json(stdout: str) -> dict[str, Any]:
    """A CLI run in a jail prints progress lines before its reply: the reply is the last JSON object."""
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    return {}


SYSTEM_READ_ONLY = (
    "/usr",
    "/etc/ssl",
    "/etc/ca-certificates",
    "/etc/pki",
    "/etc/hosts",
    "/etc/nsswitch.conf",
    "/etc/passwd",
    "/etc/group",
    "/run/systemd/resolve",
)
SYSTEM_LINKS = (("usr/bin", "/bin"), ("usr/sbin", "/sbin"), ("usr/lib", "/lib"), ("usr/lib64", "/lib64"))
INSIDE_HOME = "/home/agent"
# A folder with a passwd and a group file naming one `agent` user: the host's name the owner (user name and real
# name), which `whoami` or `ls -l` would show a session (provider-tier design review F1, 2026-12-13).
FAKE_ETC = os.environ.get("WCATBENCH_FAKE_ETC", "")
ACCOUNT_FILES = ("/etc/passwd", "/etc/group")


DATABASE_SUFFIXES = (".db", ".sqlite", ".sqlite3")


def database_files(folder: Path) -> list[str]:
    """The SQLite databases directly in a folder and their write-ahead logs: the files a read-only store binds."""
    names = sorted(p.name for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []
    databases = [name for name in names if name.endswith(DATABASE_SUFFIXES)]
    return [name for name in names if name in databases or name.removesuffix("-wal") in databases]


@dataclass(frozen=True)
class Jail:
    read_only: tuple[Path, ...] = ()
    # (outside, inside) pairs the session may write.
    writable: tuple[tuple[Path, str], ...] = ()
    # (outside, inside) pairs mounted read-only at another path, after the writable ones, so they can sit inside a
    # writable folder (a store's database under a fresh HOME).
    read_only_at: tuple[tuple[Path, str], ...] = ()
    # (outside, inside) pairs seen through a throwaway overlay: writes land in memory and vanish with the session.
    # Never for a large SQLite database: see read_only_stores.
    overlays: tuple[tuple[Path, str], ...] = ()
    # (outside, inside) SQLite store folders a session reads but must not change (wcat's WireCat folder). A throwaway
    # overlay of the folder takes the small files written beside a database (its -shm, locks); each database and its
    # -wal are ro-bound on top. An overlay alone copies a whole database into memory as soon as one connection opens
    # it read-write, and wcat's search does so once even for a read (2026-12-18: a 213 MB store put 208 MB in the
    # tmpfs per command; a 10 GB one filled swap). SQLite falls back to a read-only open, so a write fails loudly.
    read_only_stores: tuple[tuple[Path, str], ...] = ()
    workdir: str = "/work"
    env: dict[str, str] = field(default_factory=dict)
    network: bool = True
    # A key or token: never on bwrap's command line, which every local user can read in /proc/<pid>/cmdline. It goes
    # in the environment of the bwrap process (`environ`), readable by its owner only, and bwrap passes it on.
    secret_env: dict[str, str] = field(default_factory=dict)
    # Host devices passed through (--dev-bind-try), and read-only /sys paths a GPU driver reads to find them. Empty by
    # default: round 2 and every session before memory-r3's GPU ruling ran without them.
    devices: tuple[str, ...] = ()
    device_info: tuple[str, ...] = ()
    # XDG_RUNTIME_DIR as a desktop session has it: a private tmpfs (mode 700) that vanishes with the session. Empty by
    # default: only the rows a ruling names get one (wcat's warm embedding worker starts only when it is set).
    runtime_dir: str = ""

    def environ(self) -> dict[str, str]:
        """The environment to start bwrap with: only the secrets. Without them --clearenv empties it anyway."""
        return dict(self.secret_env)

    def command(self, argv: list[str]) -> list[str]:
        tool = shutil.which("bwrap")
        if tool is None:
            raise PermanentError("bubblewrap (bwrap) is not installed; agent sessions refuse to run without it")
        args = [tool, "--die-with-parent", "--new-session", "--unshare-all"]
        if self.network:
            args.append("--share-net")
        for path in SYSTEM_READ_ONLY:
            if FAKE_ETC and path in ACCOUNT_FILES:
                args += ["--ro-bind", str(Path(FAKE_ETC) / Path(path).name), path]
            elif Path(path).exists():
                args += ["--ro-bind", path, path]
        for target, link in SYSTEM_LINKS:
            args += ["--symlink", target, link]
        args += ["--symlink", "/run/systemd/resolve/stub-resolv.conf", "/etc/resolv.conf"]
        args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", INSIDE_HOME]  # nosec B108
        if self.runtime_dir:
            args += ["--perms", "0700", "--tmpfs", self.runtime_dir]
        for device in self.devices:
            args += ["--dev-bind-try", device, device]
        for path in self.device_info:
            args += ["--ro-bind-try", path, path]
        for folder in self.read_only:
            args += ["--ro-bind", str(folder), str(folder)]
        for outside, inside in self.writable:
            args += ["--bind", str(outside), inside]
        for outside, inside in self.read_only_at:
            args += ["--ro-bind", str(outside), inside]
        # Stores before overlays, as the store's overlay came first among them before: an overlay a caller adds
        # inside the store folder (a reranker model under WireCat/models) is mounted after it and stays visible.
        for outside, inside in self.read_only_stores:
            args += ["--overlay-src", str(outside), "--tmp-overlay", inside]
            for name in database_files(outside):
                args += ["--ro-bind", str(outside / name), f"{inside}/{name}"]
        for outside, inside in self.overlays:
            args += ["--overlay-src", str(outside), "--tmp-overlay", inside]
        # With secrets, bwrap must be started with env=environ(): that environment holds only them.
        if not self.secret_env:
            args += ["--clearenv"]
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": INSIDE_HOME,
            "TMPDIR": "/tmp",  # nosec B108
            "TZ": "UTC",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            **({"XDG_RUNTIME_DIR": self.runtime_dir} if self.runtime_dir else {}),
            **self.env,
        }
        for name, value in env.items():
            args += ["--setenv", name, value]
        return [*args, "--chdir", self.workdir, "--", *argv]

"""A memory CLI whose secret or server stays on the host, for a jail without network.

The jail gets a thin command of the CLI's name. It sends its arguments over a Unix socket bound into the jail, and
the host runs the real CLI with the key or server address the agent must never see: the Mem0 key in the agent's
environment would reach the model the first time it ran `env`. Only read subcommands run; any other is refused
with a plain message, and the key never appears in what comes back.
"""

from __future__ import annotations

import json
import shutil
import socketserver
import subprocess  # nosec B404
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

INSIDE = "/run/relay"

CLIENT = """#!/usr/bin/python3 -I
import json, os, socket, sys

client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
client.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.sock"))
client.sendall(json.dumps({"tool": os.path.basename(sys.argv[0]), "argv": sys.argv[1:]}).encode() + b"\\n")
client.shutdown(socket.SHUT_WR)
reply = b""
while chunk := client.recv(65536):
    reply += chunk
done = json.loads(reply)
sys.stdout.write(done["stdout"])
sys.stderr.write(done["stderr"])
sys.exit(done["code"])
"""


@dataclass(frozen=True)
class Tool:
    """The real CLI on the host, the subcommands it may run, and the environment that carries its secret."""

    argv: tuple[str, ...]
    reads: frozenset[str]
    env: dict[str, str] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()
    cwd: Path | None = None


def subcommand(argv: list[str], known: frozenset[str] = frozenset()) -> str:
    """The first word that is not a flag or a flag's value (`-o json search` is `search`); `--help` and `--version`
    alone count as `help`."""
    for n, word in enumerate(argv):
        if word.startswith("-"):
            continue
        after_flag = n > 0 and argv[n - 1].startswith("-") and "=" not in argv[n - 1]
        if after_flag and word not in known:
            continue
        return word
    return "help" if any(a in ("-h", "--help", "--version", "-V") for a in argv) else ""


@dataclass
class Relay:
    tools: dict[str, Tool]
    folder: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="wcat-relay-", dir="/var/tmp")))  # nosec B108
    timeout: int = 180

    def run(self, name: str, argv: list[str]) -> dict[str, object]:
        tool = self.tools.get(name)
        if tool is None:
            return {"code": 127, "stdout": "", "stderr": f"{name}: command not found\n"}
        sub = subcommand(argv, tool.reads)
        if sub not in tool.reads:
            return {"code": 2, "stdout": "", "stderr": f"{name} {sub}: this benchmark allows only reading memory\n"}
        try:
            done = subprocess.run(  # noqa: S603  # nosec B603
                [*tool.argv, *argv],
                env=tool.env,
                cwd=tool.cwd,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
            out, err, code = done.stdout, done.stderr, done.returncode
        except subprocess.TimeoutExpired:
            out, err, code = "", f"{name}: no answer in {self.timeout} s\n", 124
        for secret in tool.secrets:
            out, err = out.replace(secret, "***"), err.replace(secret, "***")
        return {"code": code, "stdout": out, "stderr": err}

    def start(self) -> None:
        relay = self
        for name in self.tools:
            path = self.folder / name
            path.write_text(CLIENT)
            path.chmod(0o755)

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                asked = json.loads(self.rfile.readline(1 << 20) or b"{}")
                reply = relay.run(str(asked.get("tool", "")), [str(a) for a in asked.get("argv", [])])
                self.wfile.write(json.dumps(reply).encode())

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self._server = Server(str(self.folder / "relay.sock"), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        shutil.rmtree(self.folder, ignore_errors=True)

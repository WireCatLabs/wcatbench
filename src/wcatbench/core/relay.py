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
    """The real CLI on the host, what it may run, and the environment that carries its secret.

    `globals` are the flags allowed before the verb, each with the number of values it takes; `forbidden` are flags
    refused anywhere because they change whose memory is read, which server is called or where the key goes."""

    argv: tuple[str, ...]
    reads: frozenset[str]
    env: dict[str, str] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()
    cwd: Path | None = None
    globals: dict[str, int] = field(default_factory=dict)
    forbidden: frozenset[str] = frozenset()
    # A CLI that writes its own config (mem0-cli saves the key it was given) gets a HOME removed with the relay.
    temporary_home: bool = False
    # A CLI with command groups (`hindsight memory recall <bank> …`): the read subcommands of each group.
    subverbs: dict[str, frozenset[str]] = field(default_factory=dict)


HELP = frozenset({"-h", "--help", "-V", "--version"})


def verb_of(tool: Tool, argv: list[str]) -> str:
    """The verb a command runs, or why it is refused (a string starting with "refused:").

    Strict on purpose (stage-3 rivals review SEC-1): a looser parser read `--json add search` as `search`."""
    n = 0
    while n < len(argv) and argv[n].startswith("-"):
        flag = argv[n].split("=", 1)[0]
        if flag in HELP:
            return "help"
        if flag not in tool.globals:
            return f"refused: option {flag} before the command"
        n += 1 + (0 if "=" in argv[n] else tool.globals[flag])
    if n >= len(argv):
        return "help"
    verb = argv[n]
    if verb not in tool.reads:
        return f"refused: {verb}"
    if tool.subverbs:
        if any(w.split("=", 1)[0] in HELP for w in argv[n + 1 :]):
            return "help"
        rest, skip = [], 0
        for word in argv[n + 1 :]:
            if skip:
                skip -= 1
            elif word.startswith("-"):
                skip = 0 if "=" in word else tool.globals.get(word, 0)
            else:
                rest.append(word)
        if not rest or rest[0] == "help":
            return "help"
        if rest[0] not in tool.subverbs.get(verb, frozenset()):
            return f"refused: {verb} {rest[0]}"
        verb = f"{verb} {rest[0]}"
    for word in argv[n + 1 :]:
        flag = word.split("=", 1)[0]
        short = [f for f in tool.forbidden if len(f) == 2 and word.startswith(f) and not word.startswith("--")]
        if flag in tool.forbidden or short:
            return f"refused: option {flag}"
    return verb


@dataclass
class Relay:
    tools: dict[str, Tool]
    folder: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="wcat-relay-", dir="/var/tmp")))  # nosec B108
    timeout: int = 180

    def run(self, name: str, argv: list[str]) -> dict[str, object]:
        tool = self.tools.get(name)
        if tool is None:
            return {"code": 127, "stdout": "", "stderr": f"{name}: command not found\n"}
        verb = verb_of(tool, argv)
        help_at = next((n for n, word in enumerate(argv) if word.split("=", 1)[0] in HELP), None)
        if verb == "help" and help_at is not None:
            # Words after a help flag never reach the real CLI (review stage-3-joint SEC-1: `ov --version rm …`).
            argv = argv[: help_at + 1]
        if verb.startswith("refused:"):
            why = verb.removeprefix("refused: ")
            return {"code": 2, "stdout": "", "stderr": f"{name} {why}: this benchmark allows only reading memory\n"}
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
        for tool in self.tools.values():
            if tool.temporary_home and tool.cwd is not None:
                shutil.rmtree(tool.cwd, ignore_errors=True)

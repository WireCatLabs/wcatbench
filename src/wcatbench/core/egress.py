"""Closed network for an agent session, with an allow-list of hosts.

bwrap cannot filter by host, and a second bwrap or `unshare -n` inside the jail is refused on this machine
(kernel.apparmor_restrict_unprivileged_userns = 1). So the jail gets no network at all (`--unshare-net`), and the
hosts a session needs by design (the model's API, a hosted memory service) go through an HTTPS proxy on the host.
The proxy listens on a Unix socket bound into the jail; a forwarder inside the jail turns it into a loopback port and
sets HTTPS_PROXY for the agent. A CONNECT to any other host is refused and logged; a plain socket has no route.
"""

from __future__ import annotations

import json
import shutil
import socket
import socketserver
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from wcatbench.core.jail import Jail

INSIDE = "/run/egress"

# Hosts the openai-codex provider of Hermes calls (hermes-agent source: chatgpt.com/backend-api/codex, and
# auth.openai.com for the token refresh).
MODEL_HOSTS = frozenset({"chatgpt.com", "auth.openai.com"})

FORWARDER = '''"""Inside the jail: a loopback port in front of the egress socket, then the agent with a proxy set."""
import os
import socket
import subprocess
import sys
import threading

SOCKET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "proxy.sock")


def pipe(source, target):
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            target.sendall(data)
    except OSError:
        pass
    finally:
        try:
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def serve(listener):
    while True:
        client, _ = listener.accept()
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(SOCKET)
        except OSError:
            client.close()
            continue
        threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
        threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()


listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.bind(("127.0.0.1", 0))
listener.listen(64)
threading.Thread(target=serve, args=(listener,), daemon=True).start()
proxy = "http://127.0.0.1:%d" % listener.getsockname()[1]
env = dict(os.environ)
for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
    env[name] = proxy
env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
sys.exit(subprocess.run(sys.argv[2:] if sys.argv[1:2] == ["--"] else sys.argv[1:], env=env).returncode)
'''


def _pipe(source: socket.socket, target: socket.socket) -> None:
    with suppress(OSError):
        while data := source.recv(65536):
            target.sendall(data)
    with suppress(OSError):
        target.shutdown(socket.SHUT_WR)


@dataclass
class Egress:
    """One session's proxy: start() before the jail runs, stop() after; `log` lists every host asked for."""

    allow: frozenset[str]
    folder: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="wcat-egress-", dir="/var/tmp")))  # nosec B108
    log: list[dict[str, object]] = field(default_factory=list)

    def start(self) -> None:
        (self.folder / "forward.py").write_text(FORWARDER)
        egress = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                head = self.rfile.readline(8192).decode("latin-1").split()
                while self.rfile.readline(8192) not in (b"\r\n", b"\n", b""):
                    pass
                method, target = [*head, "", ""][:2]
                host, _, port = target.rpartition(":") if method == "CONNECT" else (target, "", "")
                allowed = method == "CONNECT" and host in egress.allow and port == "443"
                egress.log.append({"host": host or target, "method": method, "allowed": allowed, "at": time.time()})
                if not allowed:
                    self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    return
                try:
                    upstream = socket.create_connection((host, 443), timeout=30)
                except OSError:
                    self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    return
                upstream.settimeout(None)
                self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.wfile.flush()
                back = threading.Thread(target=_pipe, args=(upstream, self.connection), daemon=True)
                back.start()
                _pipe(self.connection, upstream)
                back.join()
                upstream.close()

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self._server = Server(str(self.folder / "proxy.sock"), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def refused(self) -> list[str]:
        return sorted({str(entry["host"]) for entry in self.log if not entry["allowed"]})

    def save(self, path: Path) -> None:
        path.write_text("".join(json.dumps(entry) + "\n" for entry in self.log))


@contextmanager
def closed_network(
    jail: Jail,
    argv: list[str],
    python: Path,
    hosts: frozenset[str] | None,
    log: Path | None = None,
    model_hosts: frozenset[str] = MODEL_HOSTS,
) -> Iterator[tuple[Jail, list[str]]]:
    """The jail without network and the argv behind the forwarder, while the proxy runs; `hosts` None leaves both."""
    if hosts is None:
        yield jail, argv
        return
    egress = Egress(model_hosts | hosts)
    egress.start()
    try:
        closed = replace(jail, network=False, read_only_at=(*jail.read_only_at, (egress.folder, INSIDE)))
        yield closed, [str(python), "-I", f"{INSIDE}/forward.py", "--", *argv]
    finally:
        if log is not None:
            egress.save(log)
        egress.stop()

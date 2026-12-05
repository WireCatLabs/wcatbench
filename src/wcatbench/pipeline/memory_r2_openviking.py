"""OpenViking 0.5.6 for round 2: its own server on this machine, the archive added with `ov add-resource`.

Models as its own setup wizard offers them at no API cost (read in 0.5.6's setup_wizard.py on 2026-12-01): the VLM
(the model that writes each file's summaries) is `openai-codex` with the wizard's default model, on the Codex
subscription; embeddings are the wizard's first Ollama preset, qwen3-embedding:0.6b (1024 dimensions), served by a
private Ollama. The preset for this machine's RAM tier is the 8B model, which took 270–300 s per call on this shared
CPU (round config AM-5). OpenViking's default is Volcengine for both: a named deviation.

The Codex sign-in is imported from the Codex CLI's own file as "external": OpenViking re-reads that file and never
refreshes its token (codex_auth.py), so the Codex CLI keeps its sign-in. The import lands in a 0600 file in the
store's own config folder, never in ~/.openviking.

The archive goes in as one Markdown file per conversation unit (the units Mem0 gets), under viking://resources/archive.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess  # nosec B404
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.core.relay import Tool
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline.memory_r2_mem0 import units

# Round 3 reinstalled these under ~/.cache after /var/tmp/wcat-r2-rivals was removed; the defaults are round 2's.
VENV = Path(os.environ.get("WCATBENCH_OPENVIKING_HOME", "/var/tmp/wcat-r2-rivals/openviking-0.5.6"))  # nosec B108
OV = VENV / "bin" / "ov"
PORT = 19433
OLLAMA = "http://127.0.0.1:11535"
OLLAMA_MODELS = Path(os.environ.get("WCATBENCH_OLLAMA_MODELS", "/var/tmp/wcat-r2-rivals/ollama-models"))  # nosec B108
OLLAMA_PID = Path(os.environ.get("WCATBENCH_OLLAMA_PID", "/var/tmp/wcat-r2-rivals/ollama.pid"))  # nosec B108
EMBEDDING = {"model": "qwen3-embedding:0.6b", "dimension": 1024}
VLM = {"provider": "openai-codex", "model": "gpt-5.6-terra", "api_base": "https://chatgpt.com/backend-api/codex"}
TARGET = "viking://resources/archive"
WIDTH = int(os.environ.get("WCATBENCH_OPENVIKING_WIDTH", "5"))
# /home is nearly full on this machine (under 4 GB free at times on 2026-12-01); the store lives on /var/tmp.
STORE_ROOT = Path(os.environ.get("WCATBENCH_OPENVIKING_STORES", "/var/tmp/wcat-r2-rivals/stores"))  # nosec B108


def root_for(size: str) -> Path:
    return STORE_ROOT / size / "openviking"


READS = frozenset(
    {"find", "search", "grep", "glob", "abstract", "overview", "read", "ls", "list", "tree", "stat", "attrs"}
    | {"health", "status", "version", "help"}
)
GLOBALS = {"-o": 1, "--output": 1, "-c": 1, "--compact": 1}
# Other accounts and users, the root key, and a local file sent as an image stay out of reach.
FORBIDDEN = frozenset({"--account", "--user", "--sudo", "--image", "--config", "--url", "--api-key"})


def paths(root: Path) -> dict[str, Path]:
    return {
        "conf": root / "conf" / "ov.conf",
        "cli": root / "conf" / "ovcli.conf",
        "auth": root / "conf" / "codex_auth.json",
        "home": root / "home",
        "data": root / "data",
        "files": root / "files",
        "pid": root / "server.pid",
        "log": root / "server.log",
    }


def check_auth_copies(root: Path) -> None:
    """The owner allows one copy of the Codex sign-in, conf/codex_auth.json at mode 600, for OpenViking only
    (2026-12-05). Any other *auth*.json under the store, or that one readable by others, stops the build. Checked by
    name and mode; the file is never read."""
    allowed = paths(root)["auth"]
    others = sorted(str(p) for p in root.rglob("*auth*.json") if p != allowed) if root.exists() else []
    if others:
        raise PermanentError(f"sign-in copies outside {allowed}: {', '.join(others)}")
    if allowed.exists() and allowed.stat().st_mode & 0o077:
        raise PermanentError(f"{allowed} is readable by others (mode {oct(allowed.stat().st_mode & 0o777)})")


def remove_auth_copy(root: Path) -> Path | None:
    """The named cleanup step: run when the round's OpenViking test sessions end. Returns the path it removed."""
    allowed = paths(root)["auth"]
    if not allowed.exists():
        return None
    allowed.unlink()
    return allowed


def config(root: Path) -> dict[str, Any]:
    return {
        "server": {"host": "127.0.0.1", "port": PORT},
        "storage": {"workspace": str(paths(root)["data"])},
        "embedding": {
            "dense": {"provider": "ollama", "api_base": f"{OLLAMA}/v1", "input": "text", **EMBEDDING},
        },
        # Its default of 32 VLM calls at once made Codex refuse hundreds of summaries (ModelError after 3 tries);
        # 5 is the round's own width on the subscription (owner, 2026-12-01).
        # Round 3 may widen it (WCATBENCH_OPENVIKING_WIDTH, coordinator 2026-12-05): concurrency only, same model.
        "vlm": VLM | {"max_concurrent": WIDTH},
    }


def env(root: Path) -> dict[str, str]:
    p = paths(root)
    return {
        "PATH": f"{VENV / 'bin'}:/usr/bin:/bin",
        "HOME": str(p["home"]),
        "TZ": "UTC",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "OPENVIKING_CONFIG_FILE": str(p["conf"]),
        "OPENVIKING_CLI_CONFIG_FILE": str(p["cli"]),
        "OPENVIKING_CODEX_AUTH_PATH": str(p["auth"]),
        # Round 3 has the owner place the copy himself (openviking-signin); then the server must not import again.
        **(
            {} if p["auth"].exists() else {"OPENVIKING_CODEX_BOOTSTRAP_PATH": str(Path.home() / ".codex" / "auth.json")}
        ),
    }


def live() -> bool:
    try:
        return httpx.get(f"http://127.0.0.1:{PORT}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def prepare(root: Path) -> None:
    p = paths(root)
    for folder in (p["conf"].parent, p["home"], p["data"], p["files"]):
        folder.mkdir(parents=True, exist_ok=True)
    p["conf"].parent.chmod(0o700)
    p["conf"].write_text(json.dumps(config(root), indent=2))
    p["cli"].write_text(json.dumps({"url": f"http://127.0.0.1:{PORT}", "timeout": 600.0}, indent=2))
    # The CLI refuses every command until a display language is chosen, as a user does once after install.
    subprocess.run([str(OV), "language", "en"], env=env(root), capture_output=True, check=True, timeout=60)  # noqa: S603  # nosec B603


def embeds() -> bool:
    try:
        reply = httpx.post(
            f"{OLLAMA}/v1/embeddings", json={"model": EMBEDDING["model"], "input": "проверка"}, timeout=120
        )
    except httpx.HTTPError:
        return False
    return reply.status_code == 200


def start_ollama() -> None:
    """The private Ollama that embeds OpenViking's queries. Without it `ov find` and `ov search` fail with
    UNAVAILABLE and the agent falls back to grep: full31 runs 2 and 3 lost OpenViking's semantic search that way."""
    if embeds():
        return
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(OLLAMA_MODELS.parent), "TZ": "UTC"}
    environment |= {"OLLAMA_HOST": OLLAMA.removeprefix("http://"), "OLLAMA_MODELS": str(OLLAMA_MODELS)}
    with (OLLAMA_MODELS.parent / "ollama.log").open("ab") as log:
        process = subprocess.Popen(  # nosec B603
            ["/usr/local/bin/ollama", "serve"],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    OLLAMA_PID.write_text(str(process.pid))
    for _ in range(60):
        if embeds():
            return
        time.sleep(2)
    raise PermanentError(f"Ollama does not embed with {EMBEDDING['model']}; see {OLLAMA_MODELS.parent / 'ollama.log'}")


def start(root: Path) -> None:
    start_ollama()
    if live():
        return
    p = paths(root)
    with p["log"].open("ab") as log:
        process = subprocess.Popen(  # noqa: S603  # nosec B603
            [str(VENV / "bin" / "openviking-server"), "--config", str(p["conf"])],
            env=env(root),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            cwd=p["home"],
            start_new_session=True,
        )
    p["pid"].write_text(str(process.pid))
    for _ in range(120):
        if live():
            return
        time.sleep(2)
    raise PermanentError(f"OpenViking did not start; see {p['log']}")


def stop(root: Path) -> None:
    pid_file = paths(root)["pid"]
    if pid_file.exists():
        with suppress(ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGTERM)
        pid_file.unlink()


Units = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]


def write_files(dataset: Path, folder: Path, units_of: Units = units) -> int:
    taken: set[str] = set()
    for unit in units_of(archive.load(dataset)):
        first_line = unit["messages"][0]["content"].split("\n", 1)[0]
        name = archive.safe_name(first_line, taken, ".md")
        (folder / name).write_text("\n\n".join(m["content"] for m in unit["messages"]) + "\n")
    return len(taken)


def disk(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def build(dataset: Path, root: Path, limit: int = 0, units_of: Units = units) -> dict[str, Any]:
    """Write the unit files, start the server and add the folder; `limit` adds only the first files (a pilot)."""
    prepare(root)
    p = paths(root)
    files = write_files(dataset, p["files"], units_of)
    source = p["files"]
    if limit:
        source = root / "pilot-files"
        source.mkdir(exist_ok=True)
        for f in sorted(p["files"].iterdir())[:limit]:
            (source / f.name).write_text(f.read_text())
    start(root)
    started = time.monotonic()
    target = f"{TARGET}-pilot" if limit else TARGET
    done = subprocess.run(  # noqa: S603  # nosec B603
        [str(OV), "add-resource", str(source), "--to", target, "--wait", "--no-progress", "-o", "json"],
        env=env(root),
        capture_output=True,
        text=True,
        timeout=6 * 3600,
        check=False,
    )
    seconds = round(time.monotonic() - started)
    (root / ("add-pilot.log" if limit else "add.log")).write_text(done.stdout[-20000:] + "\n" + done.stderr[-20000:])
    result = {
        "files": limit or files,
        "target": target,
        "exit": done.returncode,
        "seconds": seconds,
        "data_bytes": disk(p["data"]),
        "embedding": EMBEDDING,
        "vlm": {k: v for k, v in VLM.items() if k != "api_base"} | {"max_concurrent": WIDTH},
    }
    (root / ("build-pilot.json" if limit else "build.json")).write_text(json.dumps(result, indent=1))
    logger.info("OpenViking add: {}", result)
    return result


def relay_tool(root: Path) -> Tool:
    """`ov` on the host against the local server; it holds no secret, the jail only lacks the network."""
    start(root)
    environment = env(root)
    for name in ("OPENVIKING_CODEX_AUTH_PATH", "OPENVIKING_CODEX_BOOTSTRAP_PATH", "OPENVIKING_CONFIG_FILE"):
        environment.pop(name, None)
    environment["COLUMNS"] = "160"
    environment["NO_COLOR"] = "1"
    return Tool(
        argv=(str(OV),),
        reads=READS,
        env=environment,
        cwd=paths(root)["home"],
        globals=GLOBALS,
        forbidden=FORBIDDEN,
    )

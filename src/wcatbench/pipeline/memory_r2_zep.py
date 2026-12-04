"""Zep Cloud for round 2 (AM-16), on the owner's free plan and synthetic data only: its own CLI, zepctl 0.3.3, builds
one user graph through the Batch API with each unit's date as `reference_time`, and is the agent's tool.

The free plan has 10,000 credits a month, one per 350 bytes of an episode, rounded up (getzep.com/pricing, read
2026-12-03); retrieval costs none. The 1x units need 6,678, so a build fits once a month and is never resent: a chunk
zepctl accepted is marked sent, and a chunk that failed stops the build for a person to look at the Zep dashboard.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess  # nosec B404
import tempfile
import time
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.core.relay import Tool
from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline.memory_r2_provenance import REPO

HOME = Path(os.environ.get("WCATBENCH_ZEP_HOME", "/var/tmp/wcat-r2-rivals/zepctl-0.3.3"))  # nosec B108
CLI = HOME / "zepctl"
VERSION = "0.3.3"
KEYRING_ACCOUNT = "wirecat"
FREE_CREDITS = 10_000
CHUNK = 50
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def root_for(size: str) -> Path:
    return hindsight_.STORE_ROOT / size / "zep"


def credits_for(text: str) -> int:
    return math.ceil(len(text.encode()) / 350)


def episodes(dataset: Path) -> list[dict[str, str]]:
    return [
        {
            "id": u["id"],
            "type": "text",
            "data": "\n\n".join(m["content"] for m in u["messages"]),
            "reference_time": u["iso"],
        }
        for u in hindsight_.all_units(dataset)
    ]


def env(home: Path, key: str) -> dict[str, str]:
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "ZEP_API_KEY": key, "NO_COLOR": "1"}


def run(root: Path, key: str, *args: str) -> str:
    home = Path(tempfile.mkdtemp(prefix="wcat-zep-home-", dir="/var/tmp"))  # nosec B108
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [str(CLI), *args], env=env(home, key), capture_output=True, text=True, timeout=600, check=False
        )
    finally:
        subprocess.run(["rm", "-rf", str(home)], check=False)  # noqa: S603, S607  # nosec B603 B607
    out = (done.stdout + done.stderr).replace(key, "***")
    with (root / "build.log").open("a") as log:
        log.write(f"$ zepctl {' '.join(args)[:200]}\n{out[-2000:]}\nexit {done.returncode}\n")
    if done.returncode:
        raise PermanentError(f"zepctl {args[0]} failed ({done.returncode}); see {root / 'build.log'}")
    return out


def check(root: Path) -> dict[str, Any]:
    """One read-only call that proves the key works: the account's users, counted, never printed."""
    root.mkdir(parents=True, exist_ok=True)
    listed = run(root, service_key("zep", KEYRING_ACCOUNT), "user", "list", "-o", "json")
    return {"key": "works", "users": len(set(UUID.findall(listed)))}


def build(dataset: Path, root: Path, limit: int = 0) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    todo = episodes(dataset)[: limit or None]
    needed = sum(credits_for(e["data"]) for e in todo)
    if needed > FREE_CREDITS:
        raise PermanentError(f"{needed} credits needed, over the free plan's {FREE_CREDITS}")
    key = service_key("zep", KEYRING_ACCOUNT)
    state = root / "user.json"
    if not state.exists():
        created = run(root, key, "user", "create", "--user-id", f"wcatbench-r2-{root.parent.name}")
        found = re.search(rf"Created user ({UUID.pattern})", created)
        if not found:
            raise PermanentError(f"zepctl printed no user uuid; see {root / 'build.log'}")
        state.write_text(json.dumps({"uuid": found.group(1)}))
    user = json.loads(state.read_text())["uuid"]
    status = root / "status.csv"
    sent = {line.split(",", 1)[0] for line in status.read_text().splitlines()[1:]} if status.exists() else set()
    started = time.monotonic()
    with status.open("a") as handle:
        if not sent:
            handle.write("id,status,detail,time\n")
        rest = [e for e in todo if e["id"] not in sent]
        for n in range(0, len(rest), CHUNK):
            chunk = rest[n : n + CHUNK]
            batch = root / "batch.json"
            batch.write_text(
                json.dumps({"episodes": [{k: e[k] for k in ("type", "data", "reference_time")} for e in chunk]})
            )
            out = run(root, key, "graph", "add", "--user", user, "--batch", "--file", str(batch))
            task = UUID.search(out)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            handle.writelines(f"{e['id']},sent,{task.group(0) if task else ''},{stamp}\n" for e in chunk)
            handle.flush()
            logger.info(f"Zep episodes {n + len(chunk)}/{len(rest)} sent in {time.monotonic() - started:.0f} s")
    result = {
        "version": VERSION,
        "user": user,
        "units": len(todo),
        "credits": needed,
        "seconds": round(time.monotonic() - started),
    }
    (root / ("build-pilot.json" if limit else "build.json")).write_text(json.dumps(result, indent=1))
    return result


def user_of(root: Path) -> str:
    return str(json.loads((root / "user.json").read_text())["uuid"])


# zepctl 0.3.3's read commands; writes, deletes, config and other projects are refused, and so are `user list` (the
# account's other users, as Mem0's `entity` is) and `observation` (review rivals-hosted MIN-1, MIN-2).
READS = {
    "graph": frozenset({"search", "list"}),
    "episode": frozenset({"list", "get", "mentions"}),
    "node": frozenset({"list", "get", "edges", "episodes"}),
    "edge": frozenset({"list", "get"}),
    "user": frozenset({"get"}),
}
GLOBALS = {"-o": 1, "--output": 1, "-q": 0, "--quiet": 0}
FORBIDDEN = frozenset(
    {"--api-key", "-k", "--api-url", "--profile", "-p", "--project", "--account", "--config", "-v", "--verbose"}
)


def relay_tool(root: Path, tz: str = "UTC") -> Tool:
    key = service_key("zep", KEYRING_ACCOUNT)
    home = Path(tempfile.mkdtemp(prefix="wcat-relay-home-", dir="/var/tmp"))  # nosec B108
    return Tool(
        argv=(str(CLI),),
        reads=frozenset(READS),
        env=env(home, key) | {"TZ": tz},
        secrets=(key,),
        cwd=home,
        globals=GLOBALS,
        forbidden=FORBIDDEN,
        temporary_home=True,
        subverbs=READS,
    )


# zep-b (AM-23): Zep's agent path is its Context MCP Server with the zep-context skill, which signs a person in through
# an identity provider, so the read tools run through scripts/memory-r2/zep_store.py over zep-cloud in its own venv. The
# user graph is fixed by the store's user.json as the MCP fixes it by identity: no argument picks another user.
SDK_HOME = Path(os.environ.get("WCATBENCH_ZEP_SDK_HOME", "/var/tmp/wcat-r2-rivals/zep-cloud-4.2.0"))  # nosec B108
SDK_PYTHON = SDK_HOME / "venv" / "bin" / "python"
SDK_VERSION = "4.2.0"
SDK_SCRIPT = REPO / "scripts" / "memory-r2" / "zep_store.py"
CONTEXT_READS = frozenset({"search_graph", "get_user_summary", "get_node_neighbors", "get_subgraph", "list_episodes"})


def context_relay_tool(root: Path, tz: str = "UTC") -> Tool:
    key = service_key("zep", KEYRING_ACCOUNT)
    home = Path(tempfile.mkdtemp(prefix="wcat-relay-home-", dir="/var/tmp"))  # nosec B108
    return Tool(
        argv=(str(SDK_PYTHON), "-I", str(SDK_SCRIPT)),
        reads=CONTEXT_READS,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "TZ": tz, "ZEP_API_KEY": key, "ZEP_STORE": str(root)},
        secrets=(key,),
        cwd=home,
        temporary_home=True,
    )

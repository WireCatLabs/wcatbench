"""Supermemory (hosted) for round 2 (AM-15), on the owner's free plan and synthetic data only. The agent's tool is
Supermemory's own CLI, `supermemory` 5.1.2 (npm), telemetry off; the build calls the batch endpoint the CLI calls,
because the CLI's batch drops each document's `date`, which the docs say to set when backfilling.

The free plan is $5 of credits a month, $0.005 per 1K ingest tokens; a search costs $0.005 per 1K queries
(supermemory.ai/pricing, read 2026-12-03). The 1x units are 1.26M characters, about 0.4-0.65M tokens. A batch the API
accepted is never resent: ingest bills tokens, and its documents carry our ids.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import tempfile
import time
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.core.http import JsonApi
from wcatbench.core.relay import Tool
from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_r2_hindsight as hindsight_

HOME = Path(os.environ.get("WCATBENCH_SUPERMEMORY_HOME", "/var/tmp/wcat-r2-rivals/supermemory-5.1.2"))  # nosec B108
CLI = HOME / "pkg" / "package" / "bin" / "cli.mjs"
NODE = Path(os.environ.get("WCATBENCH_NODE", "/home/leemour/.nvm/versions/node/v24.19.0/bin/node"))
VERSION = "5.1.2"
BASE = "https://api.supermemory.ai"
KEYRING_ACCOUNT = "wirecat"
CHUNK = 100
MAX_CHARACTERS = 1_500_000


def root_for(size: str) -> Path:
    return hindsight_.STORE_ROOT / size / "supermemory"


def namespace_for(size: str) -> str:
    return f"wcatbench-r2-{size}"


def documents(dataset: Path) -> list[dict[str, Any]]:
    return [
        {
            "id": u["id"],
            "content": "\n\n".join(m["content"] for m in u["messages"]),
            "date": u["iso"],
            "metadata": {"kind": u["metadata"]["kind"]},
        }
        for u in hindsight_.all_units(dataset)
    ]


def api() -> JsonApi:
    return JsonApi(BASE, f"Bearer {service_key('supermemory', KEYRING_ACCOUNT)}")


def check(size: str) -> dict[str, Any]:
    """One read-only call that proves the key works: the namespaces, counted, never printed."""
    client = api()
    try:
        reply = client.request("GET", "/ns")
    finally:
        client.close()
    listed = reply.get("namespaces", reply) if isinstance(reply, dict) else reply
    return {"key": "works", "namespaces": len(listed or []), "ours_exists": namespace_for(size) in json.dumps(listed)}


def build(dataset: Path, root: Path, size: str, limit: int = 0) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    todo = sorted(documents(dataset), key=lambda d: d["date"])[: limit or None]
    characters = sum(len(d["content"]) for d in todo)
    if characters > MAX_CHARACTERS:
        raise PermanentError(f"{characters} characters is over this build's free-plan budget of {MAX_CHARACTERS}")
    status = root / "status.csv"
    sent = {line.split(",", 1)[0] for line in status.read_text().splitlines()[1:]} if status.exists() else set()
    rest = [d for d in todo if d["id"] not in sent]
    client = api()
    started = time.monotonic()
    try:
        with status.open("a") as handle:
            if not sent:
                handle.write("id,status,detail,time\n")
            for n in range(0, len(rest), CHUNK):
                chunk = rest[n : n + CHUNK]
                path = f"/ns/{namespace_for(size)}/document/batch"
                reply = client.request("POST", path, {"documents": chunk}, timeout=300)
                failed = int(reply.get("failed", 0))
                stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                state = "sent" if not failed else "check"
                handle.writelines(f"{d['id']},{state},{failed},{stamp}\n" for d in chunk)
                handle.flush()
                logger.info(f"Supermemory documents {n + len(chunk)}/{len(rest)} sent, {failed} failed")
                if failed:
                    (root / "failed-batch.json").write_text(json.dumps(reply, ensure_ascii=False)[:20000])
                    raise PermanentError(f"{failed} documents failed; see {root / 'failed-batch.json'}")
    finally:
        client.close()
    result = {
        "version": VERSION,
        "namespace": namespace_for(size),
        "units": len(todo),
        "characters": characters,
        "seconds": round(time.monotonic() - started),
    }
    (root / ("build-pilot.json" if limit else "build.json")).write_text(json.dumps(result, indent=1))
    return result


def cli(root: Path, size: str, *args: str) -> str:
    """The CLI as the relay runs it, for the build's read-back checks."""
    home = Path(tempfile.mkdtemp(prefix="wcat-sm-home-", dir="/var/tmp"))  # nosec B108
    key = service_key("supermemory", KEYRING_ACCOUNT)
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [str(NODE), str(CLI), *args],
            env=env(home, key, size),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        subprocess.run(["rm", "-rf", str(home)], check=False)  # noqa: S603, S607  # nosec B603 B607
    return (done.stdout + done.stderr).replace(key, "***")


def env(home: Path, key: str, size: str) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": f"{NODE.parent}:/usr/bin:/bin",
        "SUPERMEMORY_API_KEY": key,
        "SUPERMEMORY_NAMESPACE": namespace_for(size),
        "SUPERMEMORY_TELEMETRY": "off",
        "DO_NOT_TRACK": "1",
        "NO_COLOR": "1",
    }


# supermemory 5.1.2's read commands; adds, deletes, config, keys, billing and other namespaces are refused.
READS = {
    "search": frozenset(),
    "profile": frozenset(),
    "docs": frozenset({"list", "get", "chunks", "status"}),
}
GLOBALS: dict[str, int] = {"--json": 0}
FORBIDDEN = frozenset({"--namespace", "--api-key", "--api-url", "--console-url", "--scope"})


def relay_tool(root: Path, size: str, tz: str = "UTC") -> Tool:
    key = service_key("supermemory", KEYRING_ACCOUNT)
    home = Path(tempfile.mkdtemp(prefix="wcat-relay-home-", dir="/var/tmp"))  # nosec B108
    return Tool(
        argv=(str(NODE), str(CLI)),
        reads=frozenset(READS),
        env=env(home, key, size) | {"TZ": tz},
        secrets=(key,),
        cwd=home,
        globals=GLOBALS,
        forbidden=FORBIDDEN,
        temporary_home=True,
        subverbs={k: v for k, v in READS.items() if v},
    )

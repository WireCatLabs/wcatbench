"""Graphiti 0.32.1 for round 2 (AM-18): the wcatbench side of scripts/memory-r2/graphiti_store.py, which runs in
Graphiti's own venv. The units are the ones Mem0 and Hindsight get; the LLM is the Codex subscription through the
owner's local CLIProxyAPI, whose client key is read from its 600 file inside the build process and never printed."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
from pathlib import Path
from typing import Any

from wcatbench.core.errors import PermanentError
from wcatbench.core.relay import Tool
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline.memory_r2_provenance import REPO

HOME = Path(os.environ.get("WCATBENCH_GRAPHITI_HOME", "/var/tmp/wcat-r2-rivals/graphiti-0.32.1"))  # nosec B108
PYTHON = HOME / "venv" / "bin" / "python"
SCRIPT = REPO / "scripts" / "memory-r2" / "graphiti_store.py"
VERSION = "0.32.1"
MODEL = os.environ.get("WCATBENCH_GRAPHITI_MODEL", "gpt-6-luna")


def root_for(size: str) -> Path:
    return hindsight_.STORE_ROOT / size / "graphiti"


def env(root: Path, tz: str = "UTC") -> dict[str, str]:
    return {
        "PATH": f"{PYTHON.parent}:/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TZ": tz,
        "GRAPHITI_STORE": str(root),
        "GRAPHITI_TELEMETRY_ENABLED": "false",
        "SEMAPHORE_LIMIT": "3",
        "GRAPHITI_EMBEDDINGS_URL": f"{viking.OLLAMA}/v1",
    }


def write_units(dataset: Path, root: Path) -> Path:
    units = [
        {
            "id": u["id"],
            "iso": u["iso"],
            "kind": u["metadata"]["kind"],
            "content": "\n\n".join(m["content"] for m in u["messages"]),
        }
        for u in hindsight_.all_units(dataset)
    ]
    path = root / "units.json"
    path.write_text(json.dumps(units, ensure_ascii=False))
    return path


def build(dataset: Path, root: Path, limit: int = 0) -> dict[str, Any]:
    """`limit` builds only the first units, the pilot that counts LLM calls before the full build."""
    (root / "home").mkdir(parents=True, exist_ok=True)
    units = write_units(dataset, root)
    argv = [str(PYTHON), "-I", str(SCRIPT), "build", "--units", str(units), "--model", MODEL, "--limit", str(limit)]
    with (root / "build.log").open("a") as log:
        done = subprocess.run(argv, env=env(root), stdout=log, stderr=log, check=False)  # noqa: S603  # nosec B603
    if done.returncode == 75:
        raise PermanentError(f"Graphiti build stopped at a chunk (limit, disk or pause); rerun to resume: {root}")
    if done.returncode:
        raise PermanentError(f"Graphiti build failed ({done.returncode}); see {root / 'build.log'}")
    lines = (root / "build.log").read_text().rstrip().splitlines()
    start = len(lines) - 1 - lines[::-1].index("{") if "{" in lines else len(lines)
    tail = "\n".join(lines[start:]) or "{}"
    result: dict[str, Any] = json.loads(tail) | {"version": VERSION}
    (root / ("build-pilot.json" if limit else "build.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=1)
    )
    return result


READS = frozenset({"facts", "nodes", "episode"})
FORBIDDEN = frozenset({"--units", "--model"})


def relay_tool(root: Path, tz: str = "UTC") -> Tool:
    """The thin read CLI on the host: it needs the local embedder for queries and no LLM."""
    viking.start_ollama()
    (root / "home").mkdir(parents=True, exist_ok=True)
    return Tool(
        argv=(str(PYTHON), "-I", str(SCRIPT)),
        reads=READS,
        env=env(root, tz),
        cwd=root / "home",
        globals={},
        forbidden=FORBIDDEN,
    )

"""Basic Memory 1.0.0 for round 2: one note per conversation unit (the units Mem0 and Hindsight get) in its default
project, a folder per record kind, indexed with `bm project index`.

At its best for a Russian archive, from its own docs at v1.0.0 (rivals/PLAN.md in the round folder): the multilingual
MiniLM embedder its semantic-search page names for "semantic retrieval across multiple languages" (its multilingual
benchmark covers Russian; the default `bge-small-en-v1.5` is English); hybrid search, its default; the reranker off,
since the only local one it ships is English. Auto-update and analytics are off (`auto_update: false`,
BASIC_MEMORY_NO_PROMOS), the model is pre-downloaded and nothing is fetched while it runs.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import time
from pathlib import Path
from typing import Any

from wcatbench.core.errors import PermanentError
from wcatbench.core.relay import Tool
from wcatbench.pipeline import memory_r2_hindsight as hindsight_

HOME = Path(os.environ.get("WCATBENCH_BASIC_MEMORY_HOME", "/var/tmp/wcat-r2-rivals/basic-memory-1.0.0"))  # nosec B108
BIN = HOME / "venv" / "bin"
MODELS = HOME / "fastembed"
VERSION = "1.0.0"
PROJECT = "main"
SETTINGS = {
    "semantic_embedding_provider": "fastembed",
    "semantic_embedding_model": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "semantic_embedding_dimensions": "384",
    "auto_update": "false",
}


def root_for(size: str) -> Path:
    return hindsight_.STORE_ROOT / size / "basic-memory"


def env(root: Path, tz: str = "UTC") -> dict[str, str]:
    return {
        "PATH": f"{BIN}:/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TZ": tz,
        "FASTEMBED_CACHE_PATH": str(MODELS),
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "BASIC_MEMORY_NO_PROMOS": "1",
        "NO_COLOR": "1",
        "COLUMNS": "150",
    }


def notes(root: Path) -> Path:
    return root / "home" / "basic-memory"


def state(root: Path) -> list[Path]:
    """What a write would change: the notes, and the config that names the projects and the default one."""
    return [notes(root), root / "home" / ".basic-memory" / "config.json"]


def note(unit: dict[str, Any]) -> tuple[str, str]:
    """Its note format (docs/NOTE-FORMAT.md): `title`, `type` and `created` in the frontmatter, other fields kept as
    metadata it can filter on."""
    meta = unit["metadata"]
    body = "\n\n".join(m["content"] for m in unit["messages"])
    title = body.splitlines()[0][:150] if body else unit["id"]
    head = {
        "title": f"{title} [{unit['id']}]",
        "type": meta["kind"],
        "created": unit["iso"],
        "chat": meta["chat"],
        "authors": meta["authors"],
    }
    lines = ["---", *(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items()), "---"]
    return f"{meta['kind']}/{meta['date']}-{unit['id']}.md", "\n".join(lines) + f"\n\n{body}\n"


def run(root: Path, *args: str, timeout: int = 4 * 3600) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603
        [str(BIN / "bm"), *args],
        env=env(root),
        cwd=root,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    with (root / "build.log").open("a") as log:
        log.write(f"$ bm {' '.join(args)}\n{done.stdout}\n{done.stderr}\nexit {done.returncode}\n")
    if done.returncode:
        raise PermanentError(f"bm {args[0]} failed ({done.returncode}); see {root / 'build.log'}")
    return done.stdout


def build(dataset: Path, root: Path, limit: int = 0) -> dict[str, Any]:
    (root / "home").mkdir(parents=True, exist_ok=True)
    for key, value in SETTINGS.items():
        run(root, "config", "set", key, value)
    units = hindsight_.all_units(dataset)
    folder = notes(root)
    for unit in units[:limit] if limit else units:
        name, text = note(unit)
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    started = time.monotonic()
    indexed = run(root, "project", "index", PROJECT)
    status = run(root, "status")
    result = {
        "version": VERSION,
        "units": limit or len(units),
        "files": sum(1 for _ in folder.rglob("*.md")),
        "index_tail": indexed.strip().splitlines()[-6:],
        "status": status.strip().splitlines()[-10:],
        "seconds": round(time.monotonic() - started),
        "settings": SETTINGS,
        "disk_bytes": sum(f.stat().st_size for f in (root / "home").rglob("*") if f.is_file()),
    }
    (root / ("build-pilot.json" if limit else "build.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=1)
    )
    return result


# Read commands only (bm --help at 1.0.0); `tool` runs its MCP tools, of which these read.
READS = {
    "tool": frozenset({"read", "list", "find", "search", "context", "project"}),
}
# `bm tool project` also creates and deletes projects; its skill tells the agent to list projects first. `recent`
# returns notes, so the counter charges it as memory and only `list` is orientation (review stage-1-rivals-3).
PROJECT_READS = frozenset({"list", "recent"})
PLAIN_READS = frozenset({"cat", "head", "grep", "ls", "find", "tree", "man", "status"})
GLOBALS: dict[str, int] = {}
# The store has one project, `main`, so its skill's `--project`/`--all-projects` scoping reads the same notes and is
# allowed (refusing it charged calls, rivals-3 pilot 2). The cloud reads elsewhere; `man --install` writes on the host.
FORBIDDEN = frozenset({"--cloud", "--install", "--workspace"})


def relay_tool(root: Path, tz: str = "UTC") -> Tool:
    home = root / "home"
    return Tool(
        argv=(str(BIN / "bm"),),
        reads=PLAIN_READS | frozenset(READS),
        env=env(root, tz),
        cwd=home,
        globals=GLOBALS,
        forbidden=FORBIDDEN,
        subverbs=READS,
        nested={"tool project": PROJECT_READS},
    )

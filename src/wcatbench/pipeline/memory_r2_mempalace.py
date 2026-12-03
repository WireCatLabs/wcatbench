"""MemPalace 3.12.0 for round 2: the archive's conversation units (the ones Mem0 and Hindsight get) as one Markdown file
per unit, in a folder per record kind, mined in its default projects mode.

At its best for a Russian archive, from its own docs at v3.12.0 (rivals/PLAN.md in the round folder): the multilingual
`embeddinggemma` embedder ("Recommended for any non-English use"; the default `minilm` is English-only), entity
languages `ru,en`. The unit's date leads its file name and its frontmatter, which is where the projects miner reads a
drawer's `content_date` from (miner.py `_extract_content_date_with_source`). Its init-time LLM entity refinement needs
Ollama or an API key, and no local model is installed: init runs with `--no-llm`, its documented heuristic mode.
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

HOME = Path(os.environ.get("WCATBENCH_MEMPALACE_HOME", "/var/tmp/wcat-r2-rivals/mempalace-3.12.0"))  # nosec B108
CLI = HOME / "venv" / "bin" / "mempalace"
MODELS = HOME / "hf"
VERSION = "3.12.0"
SETTINGS = {"embedding_model": "embeddinggemma", "languages": "ru,en", "llm": "off", "mode": "projects"}


def root_for(size: str) -> Path:
    return hindsight_.STORE_ROOT / size / "mempalace"


def env(root: Path, tz: str = "UTC") -> dict[str, str]:
    """Its config and palace live under the store's own HOME; the model is the pre-downloaded one and nothing is
    fetched while it runs."""
    return {
        "PATH": f"{CLI.parent}:/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TZ": tz,
        "HF_HOME": str(MODELS),
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "MEMPALACE_EMBEDDING_DEVICE": "cpu",
        "NO_COLOR": "1",
    }


def unit_file(unit: dict[str, Any]) -> tuple[str, str]:
    meta = unit["metadata"]
    head = "\n".join(
        [
            "---",
            f"date: {unit['iso']}",
            f"kind: {meta['kind']}",
            f"chat: {json.dumps(meta['chat'], ensure_ascii=False)}",
            f"authors: {json.dumps(meta['authors'], ensure_ascii=False)}",
            "---",
        ]
    )
    body = "\n\n".join(m["content"] for m in unit["messages"])
    return f"{meta['kind']}/{meta['date']}-{unit['id']}.md", f"{head}\n\n{body}\n"


def write_archive(dataset: Path, into: Path, limit: int = 0) -> list[dict[str, Any]]:
    units = hindsight_.all_units(dataset)
    for unit in units[:limit] if limit else units:
        name, text = unit_file(unit)
        (into / name).parent.mkdir(parents=True, exist_ok=True)
        (into / name).write_text(text)
    return units


def run(root: Path, *args: str, timeout: int = 4 * 3600) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603
        [str(CLI), *args],
        env=env(root),
        cwd=root,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    with (root / "build.log").open("a") as log:
        log.write(f"$ mempalace {' '.join(args)}\n{done.stdout}\n{done.stderr}\nexit {done.returncode}\n")
    if done.returncode:
        raise PermanentError(f"mempalace {args[0]} failed ({done.returncode}); see {root / 'build.log'}")
    return done.stdout


def build(dataset: Path, root: Path, limit: int = 0) -> dict[str, Any]:
    """Write the files, `init` the folder once, `mine` it; a second mine files nothing new, so a rerun resumes."""
    archive = root / "archive"
    root.mkdir(parents=True, exist_ok=True)
    (root / "home").mkdir(exist_ok=True)
    units = write_archive(dataset, archive, limit)
    started = time.monotonic()
    if not (archive / "mempalace.yaml").exists():
        run(
            root,
            "init",
            "archive",
            "--yes",
            "--no-llm",
            "--lang",
            SETTINGS["languages"],
            "--embedding-model",
            SETTINGS["embedding_model"],
        )
    mined = run(root, "mine", "archive")
    status = run(root, "status")
    result = {
        "version": VERSION,
        "units": limit or len(units),
        "files": sum(1 for _ in archive.rglob("*.md")),
        "mine_tail": mined.strip().splitlines()[-12:],
        "status": status.strip().splitlines()[-15:],
        "seconds": round(time.monotonic() - started),
        "settings": SETTINGS,
        "disk_bytes": sum(f.stat().st_size for f in (root / "home").rglob("*") if f.is_file()),
    }
    (root / ("build-pilot.json" if limit else "build.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=1)
    )
    return result


# Read verbs only (mempalace --help at 3.12.0): `wings`, `rooms`, `tunnels` and `hallways` also change the palace.
# `instructions` prints its own usage guides, which its skill points to.
READS = frozenset({"search", "wake-up", "status", "instructions"})
GLOBALS: dict[str, int] = {}
# Another palace would be read from elsewhere on the host; the backend flag picks the storage the store was built with.
FORBIDDEN = frozenset({"--palace", "--backend", "--include-media"})


def relay_tool(root: Path, tz: str = "UTC") -> Tool:
    home = root / "home"
    return Tool(
        argv=(str(CLI),),
        reads=READS,
        env=env(root, tz),
        cwd=home,
        globals=GLOBALS,
        forbidden=FORBIDDEN,
    )

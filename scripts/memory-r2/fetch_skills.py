"""Fetch each rival's own agent instructions, byte for byte at a pinned commit or tag, into the round's tools folder:
uv run python scripts/memory-r2/fetch_skills.py"""

from __future__ import annotations

import base64
import json
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from wcatbench.pipeline.memory_r2 import RIVAL_SKILLS

PINS = {
    "mem0": ("mem0ai/mem0", "cae3d8cda89437863e047a311688d7f44cceef60", "skills/mem0-cli"),
    "openviking": ("volcengine/OpenViking", "v0.5.6", "agent-plugins/skills/ov-resources"),
    # v1.3.0; the repository moved from vectorize-io/hindsight.
    "hindsight": ("hindsightai/hindsight", "937886199e0e3443f41f4d8180a16b12cc95c547", "skills/hindsight-self-hosted"),
    # v3.12.0: its setup skill, which points the agent to `mempalace instructions search` for the CLI.
    "mempalace": ("MemPalace/mempalace", "4df7b830ff1398332d4118884520a24f1aab9cc1", ".claude-plugin/skills/mempalace"),
    # v1.0.0: the search skill; its skills name the MCP tools, and the CLI keeps their shapes (skills/README.md).
    "basic-memory": (
        "basicmachines-co/basic-memory",
        "c9bd187b83baba549d5cd16bacc180f8023d51c8",
        "skills/memory-continue",
    ),
    # Zep Context plugin at main 2026-10-23: the skill for its Context MCP Server's tools, which zep_store.py mirrors.
    "zep-context": (
        "getzep/zep-context-plugin",
        "e33b6d7e6262bc9fbeb83da5d7b26dee0cbe99ce",
        "plugins/zep-context/skills/zep-context",
    ),
}


def gh(path: str) -> Any:
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)  # noqa: S603, S607  # nosec
    return json.loads(done.stdout)


def fetch(repo: str, ref: str, folder: str, into: Path) -> list[str]:
    names = []
    for item in gh(f"repos/{repo}/contents/{folder}?ref={ref}"):
        if item["type"] == "dir":
            names += fetch(repo, ref, item["path"], into / item["name"])
            continue
        blob = gh(f"repos/{repo}/contents/{item['path']}?ref={ref}")
        into.mkdir(parents=True, exist_ok=True)
        (into / item["name"]).write_bytes(base64.b64decode(blob["content"]))
        names.append(item["path"])
    return names


def main() -> int:
    wanted = set(sys.argv[1:]) or set(PINS)
    for kind, (repo, ref, folder) in PINS.items():
        if kind not in wanted:
            continue
        target = RIVAL_SKILLS[kind]
        names = fetch(repo, ref, folder, target)
        (target.parent / f"{target.name}.pin.json").write_text(json.dumps({"repo": repo, "ref": ref, "files": names}))
        print(kind, ref, len(names), "files", target)
    return 0


if __name__ == "__main__":
    sys.exit(main())

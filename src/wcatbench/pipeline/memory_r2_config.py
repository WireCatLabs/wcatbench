"""Gate G0: each contestant's configuration as it really is when a stage starts, written to the stage folder and
compared with what the round config declares and with the previous stage.

Owner, 2026-12-02: several contestants ran in a configuration nobody chose (an embedder down, Mem0's extraction off,
OpenViking on a smaller embedder), and the reports said what was meant, not what ran. Here every value is read from
the installed files and the stores' own build records, never from the harness's constants alone.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline.memory_r2 import (
    HERMES_CONFIG,
    PROMPT_VERSION,
    ROWS,
    SESSION_TZ,
    STORES,
    WCAT_PREFIX,
    prompt_hash,
)
from wcatbench.pipeline.memory_r2_provenance import REPO, bank_sha, counting_sha

ROUND_CONFIG = REPO / "configs" / "rounds" / "memory-r2.yml"
# The values the round config states and a stage must match, as `yaml key path: pattern with one group`.
DECLARED = {
    "wcat.version": r'package:\s*"@wirecat/wirecat@([\w.-]+)"',
    "agent.commit": r"^\s*commit:\s*(\w+)",
    "agent.model": r"^agent:(?:\n .*)*?\n\s+model:\s*([\w.-]+)",
    "agent.provider": r"^\s*provider:\s*([\w-]+)",
    "prompt.version": r"^prompt:(?:\n .*)*?\n\s+version:\s*([\w.-]+)",
    "prompt.sha256": r"^\s*sha256:\s*([0-9a-f]{64})",
    "tz": r"^\s*tz:\s*(\w+)",
}
TOOLS_LINE = re.compile(r"^\s*tools:\s*\{([^}]*)\}", re.MULTILINE)


def declared(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, pattern in DECLARED.items():
        found = re.search(pattern, text, re.MULTILINE)
        out[key] = found.group(1) if found else None
    tools = TOOLS_LINE.search(text)
    out["wcat.tools"] = (
        dict(part.strip().split(": ", 1) for part in tools.group(1).split(",") if ": " in part) if tools else {}
    )
    return out


def package_version(name: str, prefix: Path = WCAT_PREFIX) -> str | None:
    file = prefix / "node_modules" / "@wirecat" / name / "package.json"
    return str(json.loads(file.read_text()).get("version")) if file.exists() else None


def effective(rows: list[str], dataset: Path, size: str, agent: dict[str, str]) -> dict[str, Any]:
    """What this stage will run with, read from disk and the running services."""
    kinds = {ROWS[r].kind for r in rows}
    out: dict[str, Any] = {
        "rows": rows,
        "agent.commit": agent.get("version", "").rsplit(" ", 1)[-1] or None,
        "agent.model": agent.get("model"),
        "agent.provider": agent.get("provider"),
        "agent.config_sha256": hashlib.sha256(HERMES_CONFIG.encode()).hexdigest(),
        "prompt.version": PROMPT_VERSION,
        "prompt.sha256": prompt_hash(),
        "tz": SESSION_TZ,
        "network": {r: sorted(ROWS[r].hosts) or "model host only" for r in rows},
        "round_config_sha256": hashlib.sha256(ROUND_CONFIG.read_bytes()).hexdigest(),
        "counting_sha256": counting_sha(),
        "bank_sha256": bank_sha(dataset),
    }
    if "wcat" in kinds:
        out["wcat.version"] = package_version("wirecat")
        out["wcat.tools"] = {
            name: package_version(name)
            for name in ("tg-cli", "mail-cli", "files-cli", "whatsapp-cli", "max-cli")
            if package_version(name)
        }
        built = STORES / size / "wcat" / "store" / "built.json"
        out["wcat.store"] = (
            {k: v for k, v in json.loads(built.read_text()).items() if k in ("records", "refused", "at")}
            if built.exists()
            else None
        )
    if "mem0" in kinds:
        build = STORES / size / "mem0-raw" / "build.json"
        recorded = json.loads(build.read_text()) if build.exists() else {}
        out["mem0"] = {k: recorded.get(k) for k in ("user", "infer", "memories", "refused")}
    if "openviking" in kinds:
        conf = viking.paths(viking.root_for(size))["conf"]
        written = json.loads(conf.read_text()) if conf.exists() else {}
        out["openviking"] = {
            "embedding": ((written.get("embedding") or {}).get("dense") or {}).get("model"),
            "vlm": (written.get("vlm") or {}).get("model"),
            "embedder_answers": viking.embeds(),
        }
    return out


def compare(declared_: dict[str, Any], now: dict[str, Any], previous: dict[str, Any] | None) -> list[str]:
    """Problems that block the stage: a value that differs from the round config, or from the previous stage."""
    problems = []
    for key, want in declared_.items():
        if key not in now or want in (None, {}):
            continue
        have = now[key]
        if key == "wcat.tools":
            have = {k: v for k, v in (have or {}).items() if k in want}
        if key == "agent.commit" and have and want and (str(have).startswith(want) or want.startswith(str(have))):
            continue
        if have != want:
            problems.append(f"{key}: round config says {want}, the stage has {have}")
    if (now.get("openviking") or {}).get("embedder_answers") is False:
        problems.append("openviking: the embedding endpoint does not answer (semantic search would fall back)")
    if now.get("mem0") and now["mem0"].get("infer") is None:
        problems.append("mem0: the store's build record does not say whether extraction (infer) ran")
    if previous:
        for key in sorted(set(previous) | set(now)):
            if key in ("rows", "network", "written") or key not in previous or key not in now:
                continue
            old, new = previous[key], now[key]
            if isinstance(old, dict) and isinstance(new, dict):
                old = {k: v for k, v in old.items() if k != "embedder_answers"}
                new = {k: v for k, v in new.items() if k != "embedder_answers"}
            if old != new:
                problems.append(f"{key} changed since the previous stage: {old} -> {new}")
    return problems


def previous_config(runs: Path, folder: Path) -> tuple[Path | None, dict[str, Any] | None]:
    """The newest config.json of another stage at this size."""
    found = sorted(
        (p for p in runs.glob("*/config.json") if p.parent != folder), key=lambda p: p.stat().st_mtime, reverse=True
    )
    return (found[0], json.loads(found[0].read_text())) if found else (None, None)

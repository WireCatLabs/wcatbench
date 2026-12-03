"""Gate G0: each contestant's configuration as it really is when a stage starts, written to the stage folder and
compared with what the round config declares and with the last stage that ran under the same values.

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

from wcatbench.pipeline import memory_bank
from wcatbench.pipeline import memory_r2_basic_memory as bm_
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline import memory_r2_judge as judge
from wcatbench.pipeline import memory_r2_mempalace as mempalace_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline.memory_r2 import (
    HERMES_CONFIG,
    PROMPT_VERSION,
    ROWS,
    SESSION_TZ,
    STORES,
    WCAT_LABEL,
    WCAT_PREFIX,
    folder_digest,
    prompt_hash,
)
from wcatbench.pipeline.memory_r2_provenance import REPO, bank_sha, counting_sha

ROUND_CONFIG = REPO / "configs" / "rounds" / "memory-r2.yml"
JUDGE_TEXT = REPO / "configs" / "judges" / "memory-r2.md"
G0_BLOCK = re.compile(r"^g0:\n((?:[ \t]+.*\n?|[ \t]*\n)+)", re.MULTILINE)
# What a row kind needs declared: a key of another kind's row is not checked when that row does not run.
KIND_PREFIX = {
    "wcat": "wcat.",
    "mem0": "mem0.",
    "openviking": "openviking.",
    "hindsight": "hindsight.",
    "memory-bank": "memory_bank.",
    "mempalace": "mempalace.",
    "basic-memory": "basic_memory.",
}
# Recorded but not compared: any edit of the yml changes its hash, and the `g0` block holds what matters in it.
BOOKKEEPING = ("rows", "network", "previous", "amendment", "blocked", "round_config_sha256")


def declared(text: str) -> dict[str, str]:
    """The round config's `g0` block, as dotted keys and their values as text."""
    found = G0_BLOCK.search(text)
    if not found:
        return {}
    out = {}
    for line in found.group(1).splitlines():
        key, sep, value = line.strip().partition(": ")
        if sep and not key.startswith("#"):
            out[key] = value.strip()
    return out


def flat(values: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Nested config as dotted keys with JSON text values (`false`, not `False`), as the yml block writes them."""
    out: dict[str, str] = {}
    for key, value in values.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            out |= flat(value, f"{name}.")
        elif isinstance(value, str):
            out[name] = value
        else:
            out[name] = json.dumps(value)
    return out


def package_version(name: str, prefix: Path = WCAT_PREFIX) -> str | None:
    file = prefix / "node_modules" / "@wirecat" / name / "package.json"
    return str(json.loads(file.read_text()).get("version")) if file.exists() else None


def effective(rows: list[str], dataset: Path, size: str, agent: dict[str, str]) -> dict[str, Any]:
    """What this stage will run with, read from disk and the running services."""
    kinds = {ROWS[r].kind for r in rows}
    out: dict[str, Any] = {
        "rows": rows,
        "agent": {
            "commit": agent.get("version", "").rsplit(" ", 1)[-1] or None,
            "model": agent.get("model"),
            "provider": agent.get("provider"),
            "config_sha256": hashlib.sha256(HERMES_CONFIG.encode()).hexdigest(),
        },
        "prompt": {"version": PROMPT_VERSION, "sha256": prompt_hash()},
        "tz": SESSION_TZ,
        "judges": {
            "claude_model": judge.CLAUDE_MODEL,
            "gpt_model": judge.GPT_MODEL,
            "text_sha256": hashlib.sha256(JUDGE_TEXT.read_bytes()).hexdigest(),
        },
        "network": {r: sorted(ROWS[r].hosts) or "model host only" for r in rows},
        "round_config_sha256": hashlib.sha256(ROUND_CONFIG.read_bytes()).hexdigest(),
        "counting_sha256": counting_sha(),
        "bank_sha256": bank_sha(dataset),
    }
    if "wcat" in kinds:
        built = STORES / size / WCAT_LABEL / "store" / "built.json"
        out["wcat"] = {
            "version": package_version("wirecat"),
            "tools": {
                name: package_version(name)
                for name in ("tg-cli", "mail-cli", "files-cli", "whatsapp-cli", "max-cli")
                if package_version(name)
            },
            "store": {k: v for k, v in json.loads(built.read_text()).items() if k in ("records", "refused", "at")}
            if built.exists()
            else None,
        }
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
            "root": str(viking.root_for(size)),
        }
    if "hindsight" in kinds:
        root = hindsight_.root_for(size)
        build = root / "build.json"
        recorded = json.loads(build.read_text()) if build.exists() else {}
        loaded = hindsight_.effective(hindsight_.paths(root)["log"])
        out["hindsight"] = {
            "version": (recorded.get("version") or {}).get("api_version"),
            "llm": f"{loaded.get('llm_provider')}/{loaded.get('llm_model')}",
            "embeddings": loaded.get("embeddings"),
            "reranker": loaded.get("reranker"),
            "text_search_language": hindsight_.running_env(root).get(
                "HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE"
            ),
            "documents": recorded.get("documents"),
        }
    if "memory-bank" in kinds:
        build = STORES / size / "memory-bank" / "build.json"
        recorded = json.loads(build.read_text()) if build.exists() else {}
        out["memory_bank"] = {
            "commit": memory_bank.COMMIT,
            "curated_by": f"{recorded.get('agent')} {recorded.get('model')}",
            "files": recorded.get("files"),
            # The bank's content, not only its file count: a rebuilt bank is a change to name (review MIN-3).
            "sha256": folder_digest(STORES / size / "memory-bank" / "curated"),
        }
    if "mempalace" in kinds:
        recorded = built_record(mempalace_.root_for(size))
        out["mempalace"] = {
            "version": recorded.get("version"),
            "embedding_model": (recorded.get("settings") or {}).get("embedding_model"),
            "files": recorded.get("files"),
        }
    if "basic-memory" in kinds:
        recorded = built_record(bm_.root_for(size))
        out["basic_memory"] = {
            "version": recorded.get("version"),
            "embedding_model": (recorded.get("settings") or {}).get("semantic_embedding_model"),
            "files": recorded.get("files"),
        }
    return out


def built_record(root: Path) -> dict[str, Any]:
    build = root / "build.json"
    return json.loads(build.read_text()) if build.exists() else {}


def needed(key: str, kinds: set[str]) -> bool:
    return not any(key.startswith(prefix) and kind not in kinds for kind, prefix in KIND_PREFIX.items())


def compare(want: dict[str, str], now: dict[str, Any], previous: list[dict[str, Any]]) -> list[str]:
    """Problems that block the stage: a value that differs from the round config's `g0` block or is missing on either
    side, and a value that changed since the newest earlier stage that recorded it."""
    problems = []
    if not want:
        problems.append("the round config has no g0 block: nothing to compare")
    have = flat({k: v for k, v in now.items() if k not in BOOKKEEPING})
    kinds = {ROWS[r].kind for r in now.get("rows", []) if r in ROWS}
    for key, value in want.items():
        if not needed(key, kinds):
            continue
        if key not in have:
            problems.append(f"{key}: declared {value}, not found in the stage")
        elif key == "agent.commit" and (have[key].startswith(value) or value.startswith(have[key])):
            continue
        elif have[key] != value:
            problems.append(f"{key}: round config says {value}, the stage has {have[key]}")
    for key, value in have.items():
        last = next((flat(p).get(key) for p in previous if key in flat(p)), None)
        if last is not None and last != value:
            problems.append(f"{key} changed since the previous stage: {last} -> {value}")
    return problems


def previous_configs(runs: Path, folder: Path, prefix: str = "") -> list[dict[str, Any]]:
    """Earlier stages' config.json at this size, newest first: not this folder, not a blocked one, not one moved
    aside; with a prefix, only stages whose folder name starts with it."""
    found = sorted(
        (
            p
            for p in runs.glob(f"{prefix}*/config.json")
            if p.parent != folder and not p.parent.name.startswith("aside")
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    out = []
    for path in found:
        values = json.loads(path.read_text())
        if not values.get("blocked"):
            out.append({k: v for k, v in values.items() if k not in BOOKKEEPING})
    return out


def amendment_text(text: str, amendment: str) -> str:
    """The round config's text of one amendment, from its `- id:` line to the next one."""
    found = re.search(rf"^\s*- id: {re.escape(amendment)}\n(.*?)(?=^\s*- id: |\Z)", text, re.MULTILINE | re.DOTALL)
    return found.group(1) if found else ""


def accepted(problems: list[str], amendment: str, text: str) -> tuple[list[str], list[str]]:
    """Split changes since the previous stage into those the amendment names by key and the rest."""
    body = amendment_text(text, amendment)
    named = [p for p in problems if "previous stage" in p and p.split(" ", 1)[0] in body]
    return [p for p in problems if p not in named], named

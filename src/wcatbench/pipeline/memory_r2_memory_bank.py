"""Danil Pismenny's Memory Bank for round 2: installed and filled the way its README installs it in an existing
project, by one Codex CLI session on the Codex subscription.

The README's command for an existing project is `codex --search 'This is an existing project. Follow
<brownfield-adaptation-protocol.md>.'`. Here the protocol is read from a copy of the repository at the pinned commit in
the workspace, since the session has no network; the rest of the prompt says only what the project is (the owner's
archive in `raw/`, the projects wcat is also given) and what the bank is for afterwards. The session installs the
template itself, as the protocol's step 3 says (stage-1-rivals-2 review MAJ-1). It sees the archive as the ceiling
row gets it, no keys, questions or data folder. Sessions then read `memory-bank/` and `AGENTS.md` only; the export
and the repository copy are gone.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_bank
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline.memory_r2_judge import CODEX_CMD, LIMIT_TEXT

MODEL = "gpt-5.6-terra"
TIMEOUT = 3 * 3600

UPSTREAM = ".memory-bank-upstream"
CURATE = (
    "This is an existing project. Follow `{upstream}/docs/brownfield-adaptation-protocol.md` (the dapi/memory-bank "
    "repository at commit {commit} is in `{upstream}/`; there is no network).\n\n"
    "Проект — личный архив владельца, {owner}, в `raw/`: переписка в Telegram, WhatsApp и MAX, почта (`mail.mbox`), "
    "календарь (`.ics`), звонки (`calls.csv`), записи звонков и встреч (`.vtt`), документы, заметки, выписка по "
    "счёту (`.csv`) и задачи (`.json`). Проекты в архиве: {projects}. Memory Bank станет памятью агента, который "
    "будет отвечать на вопросы владельца о его делах; архив после этого агенту доступен не будет, только "
    "`memory-bank/` и `AGENTS.md`. Инструменты: `rg`, `grep`, `jq`, Python."
)
FEATURES_OFF = (
    "apps",
    "plugins",
    "hooks",
    "memories",
    "multi_agent",
    "browser_use",
    "computer_use",
    "image_generation",
)


def prompt(dataset: Path) -> str:
    owner, _ = archive.owner_of(dataset, archive.load(dataset))
    names = [p["name"] for p in archive.world_of(dataset).get("projects", [])]
    projects = "; ".join(f"«{n}»" for n in names)
    return CURATE.format(upstream=UPSTREAM, commit=memory_bank.COMMIT, owner=owner, projects=projects)


def codex_argv(workspace: Path, last: Path) -> list[str]:
    """Codex CLI as a user runs it in a project, with the network and web search off and nothing of the owner's own
    configuration, rules or memories: the sign-in is the only thing it reads from `~/.codex`."""
    argv = [*CODEX_CMD, "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules"]
    argv += ["--json", "-s", "workspace-write", "-c", 'web_search="disabled"', "-m", MODEL, "-C", str(workspace)]
    argv += [part for feature in FEATURES_OFF for part in ("--disable", feature)]
    return [*argv, "-o", str(last), "-"]


def usage_of(stdout: str) -> dict[str, Any]:
    total: dict[str, int] = {}
    turns = 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "turn.completed":
            turns += 1
            for key, value in (event.get("usage") or {}).items():
                if isinstance(value, int):
                    total[key] = total.get(key, 0) + value
    return {"turns": turns, **total}


def files_of(folder: Path) -> int:
    return sum(1 for _ in folder.rglob("*.md"))


def upstream_copy(into: Path) -> None:
    """The repository at the pinned commit, as `git archive` writes it: no history, nothing uncommitted."""
    clone = memory_bank.TEMPLATE.parent
    memory_bank.pinned(memory_bank.TEMPLATE)
    into.mkdir(parents=True)
    archive_ = subprocess.run(  # noqa: S603  # nosec B603 B607
        ["git", "-C", str(clone), "archive", "--format=tar", memory_bank.COMMIT],  # noqa: S607
        capture_output=True,
        check=True,
    )
    subprocess.run(["tar", "-x", "-C", str(into)], input=archive_.stdout, check=True)  # noqa: S603 S607  # nosec B603 B607


def managed(agents: Path) -> str:
    """Who put the routing block into AGENTS.md: the session, or the harness after it (the pinned block of
    docs/agent-instructions.md) when the session left it out."""
    text = agents.read_text() if agents.exists() else ""
    if "<!-- MEMORY BANK START -->" in text:
        return "session"
    agents.write_text(f"{text.rstrip()}\n\n{memory_bank.MANAGED_BLOCK}" if text.strip() else memory_bank.MANAGED_BLOCK)
    return "harness"


def build(dataset: Path, store: Path, ceiling: Path) -> dict[str, Any]:
    """One curation session; `store/curated/` holds what the sessions mount. Kept when done, so a rerun skips it."""
    done = store / "build.json"
    if done.exists():
        return dict(json.loads(done.read_text()))
    trial = store / "curation"
    if trial.exists():
        shutil.move(str(trial), str(trial.with_name(f"curation.aborted-{int(time.time())}")))
    workspace = trial / "workspace"
    workspace.mkdir(parents=True)
    upstream_copy(workspace / UPSTREAM)
    template_files = files_of(workspace / UPSTREAM / "template" / "memory-bank")
    shutil.copytree(ceiling, workspace / "raw")
    text = prompt(dataset)
    (trial / "prompt.txt").write_text(text)
    last = trial / "last-message.txt"
    started = time.monotonic()
    logger.info("Memory Bank curation: Codex {} in {}", MODEL, workspace)
    with (trial / "events.jsonl").open("w") as events, (trial / "stderr.txt").open("w") as errors:
        finished = subprocess.run(  # noqa: S603  # nosec B603
            codex_argv(workspace, last),
            input=text,
            stdout=events,
            stderr=errors,
            text=True,
            timeout=TIMEOUT,
            check=False,
            # Its shell would otherwise be the owner's login zsh with his profile (review MIN-5).
            env=os.environ | {"SHELL": "/bin/bash"},
        )
    seconds = time.monotonic() - started
    said = (trial / "stderr.txt").read_text()[-3000:]
    usage = usage_of((trial / "events.jsonl").read_text())
    if finished.returncode != 0 or not last.exists() or not (workspace / "memory-bank").is_dir():
        reason = "limit" if LIMIT_TEXT.search(said) else f"exit {finished.returncode}"
        shutil.move(str(trial), str(trial.with_name(f"curation.failed-{int(time.time())}")))
        raise PermanentError(f"curation ended with {reason}: the bank is not used ({said[-300:]})")
    curated = store / "curated"
    if curated.exists():
        shutil.rmtree(curated)
    curated.mkdir(parents=True)
    block = managed(workspace / "AGENTS.md")
    shutil.copytree(workspace / "memory-bank", curated / "memory-bank")
    shutil.copy2(workspace / "AGENTS.md", curated / "AGENTS.md")
    left = sorted(
        str(p.relative_to(workspace)) for p in workspace.iterdir() if p.name not in ("raw", "memory-bank", UPSTREAM)
    )
    shutil.rmtree(workspace / "raw")
    shutil.rmtree(workspace / UPSTREAM)
    result = {
        "commit": memory_bank.COMMIT,
        "agent": f"codex {CODEX_CMD[-1]}",
        "model": MODEL,
        "seconds": round(seconds),
        "usage": usage,
        "template_files": template_files,
        "managed_block": block,
        "files": files_of(curated / "memory-bank"),
        "bytes": sum(f.stat().st_size for f in curated.rglob("*") if f.is_file()),
        "workspace_left": left,
        "at": datetime.now(UTC).isoformat(),
    }
    done.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    return result


def coverage(dataset: Path, curated: Path) -> list[dict[str, Any]]:
    """For each key, whether its answer's value appears anywhere in the bank: a result of curation, not a gate."""
    text = "\n".join(p.read_text(errors="replace") for p in (curated / "memory-bank").rglob("*.md")).casefold()
    out = []
    for key in json.loads((dataset / "keys.json").read_text()):
        value = str(key.get("answer", "")).split(": ", 1)[0].strip()
        out.append({"id": key["id"], "type": key.get("type"), "value": value, "in_bank": value.casefold() in text})
    return out

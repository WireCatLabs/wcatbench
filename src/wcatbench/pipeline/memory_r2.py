"""Memory benchmark round 2: an agent with memory in a normal setup (DESIGN sections 3, 5 and 7).

Rows `wcat-a` (no skill), `wcat-b` (wcat's skill, installed by wcat's own installer), `ceiling` (the raw export with
rg, jq and Python; never ranked), `gate-key` (the evidence records of the question) and `gate-none` (no memory).
Every row runs Hermes with the toolsets `terminal,skills`, one Hermes config, one shim folder first on PATH and a
fresh HOME per session. The rows differ in the tool sentence, what is mounted, and the skill in `wcat-b`'s HOME.

Layout:
  <ROOT>/tools/            wcat's pinned prefix, the `wcat` launcher and the shims (mounted at /opt/…)
  <ROOT>/stores/<size>/    wcat's build, the session HOME templates and the ceiling archive
  <ROOT>/runs/<size>/trials/<row>/<question>/   one session: prompt, workspace, out/calls.jsonl, Hermes files
  <ROOT>/runs/<size>/status.csv                 one row per session, flushed after each
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from loguru import logger

from wcatbench.agents.hermes import HERMES_HOME, HERMES_ROOT, Tools
from wcatbench.core.errors import PermanentError
from wcatbench.core.jail import INSIDE_HOME, Jail, last_json
from wcatbench.core.relay import Relay
from wcatbench.core.secrets import redact_tree
from wcatbench.core.types import Outcome
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline import memory_r2_basic_memory as bm_
from wcatbench.pipeline import memory_r2_zep as zep_
from wcatbench.pipeline.full_use import CLAUDE_LIMIT, QUOTA, auth_failed, guard_disk, guard_spend, system_prompts
from wcatbench.pipeline.memory_r2_calls import MemoryView, count_session, install_shims, write_executable

ROOT = Path(os.environ.get("WCATBENCH_R2_ROOT", "/home/leemour/.cache/wcat-bench2"))
TOOLS = ROOT / "tools"
# Each pinned wcat has its own install, store and HOMEs, so a round on one version never rebuilds another's (AM-13).
# A retest pins another version by name (scripts/memory-r2/retest.py, AM-21); the round's own is 3.10.11.
WCAT_LABEL = f"wcat-{os.environ.get('WCATBENCH_R2_WCAT_VERSION', '3.10.11')}"
WCAT_PREFIX = TOOLS / WCAT_LABEL
# A stage family that runs beside another session's stages keeps its own shim folder, so writing the shims for its
# rows never changes the folder the other session's running jails mount.
SHIMS = Path(os.environ.get("WCATBENCH_R2_SHIMS", str(TOOLS / "shim")))
LAUNCHER = TOOLS / "launcher"
NODE = Path(os.environ.get("WCATBENCH_NODE", "/home/leemour/.nvm/versions/node/v24.19.0"))
STORES = ROOT / "stores"
# Only the node program: the whole bin folder held the owner's global wcat-wirecat, which wcat's dispatcher found on
# PATH and ran in place of the pinned one (a 3.10.11 round searched with the owner's 3.10.8; AM-13).
NODE_MOUNT = (NODE / "bin" / "node", "/opt/node/bin/node")
RUNS = ROOT / "runs"

SHIM_INSIDE = "/opt/shim"
LAUNCHER_INSIDE = "/opt/wcat-bin"
DB_INSIDE = f"{INSIDE_HOME}/.local/share/WireCat"
# Hermes keeps 50,000 characters of a terminal output and saves the whole of it here, telling the model to read the
# file: a read of it is a memory read. The session cache is mounted at HERMES_HOME/cache and also sits in /out.
SPILL = (f"{HERMES_HOME}/cache/terminal-output", "/out/hermes-cache/terminal-output")
# Files an agent writes from a tool's output (a whole Mem0 store dumped by `mem0 list`, then read by Python): reading
# them is reading the store (AM-9; review MINOR-6 of full31).
SCRATCH = (f"{HERMES_HOME}/cache/scratch", "/out/hermes-cache/scratch")
ARCHIVE_INSIDE = "/work/archive"
RELAY_INSIDE = "/run/relay"
RIVALS = TOOLS / "rivals"
# Pinned agent instructions: mem0ai/mem0 skills/mem0-cli at cae3d8c; volcengine/OpenViking agent-plugins/skills/
# ov-resources at v0.5.6, the skill for documents added as resources, which is how the archive goes in. OpenViking's
# skills name its MCP tools; the session has the terminal, where `ov` has the same verbs (deviation in the config).
# Hindsight: hindsightai/hindsight skills/hindsight-self-hosted at v1.3.0, the skill for its `hindsight` CLI against a
# self-hosted server (its setup and retain parts meet a read-only relay: named in the round config).
RIVAL_SKILLS = {
    "mem0": RIVALS / "skills" / "mem0-cli",
    "openviking": RIVALS / "skills" / "ov-resources",
    "hindsight": RIVALS / "skills" / "hindsight-self-hosted",
    "mempalace": RIVALS / "skills" / "mempalace",
    "basic-memory": RIVALS / "skills" / "memory-continue",
    "zep-context": RIVALS / "skills" / "zep-context",
}
# Memory Bank's curated bank (memory_r2_memory_bank): mounted read-only at /work/memory-bank, AGENTS.md copied in.
BANK_INSIDE = "/work/memory-bank"
# wcat's argv logs hold earlier commands, so a session's HOME copy leaves them out (DESIGN 3.2).
HOME_SKIP: tuple[str, ...] = (".local/share/WireCat", ".local/share/wcat/runs", ".local/share/tg-cli/runs")
HOME_SKIP += (".local/share/mail-cli/runs", ".local/share/files-cli/runs")
PROMPT_VERSION = "r2-1"
# The synthetic owner lives in Moscow (every record carries +03:00), as a real user's machine would. In UTC wcat
# printed 01:44 on 20 October as 19 October and cost k10 in every run (AM-9).
SESSION_TZ = "Europe/Moscow"
MAX_TURNS = 25

PROMPT = (
    "{tool}\n\n{question}\n\nОтветь коротко и назови источник: кто, когда и где это написал или сказал. "
    "Не нашёл — так и скажи."
)
KINDS_LIST = "чаты, почта, звонки, календарь, документы, заметки, платежи и задачи"
TOOL_SENTENCE = {
    "wcat": f"Мои {KINDS_LIST} — в wcat (команда `wcat`).",
    "archive": (
        "Выгрузка моих чатов, почты, звонков, календаря, документов, заметок, платежей и задач — в папке "
        "`archive/`: Telegram (`result.json`), WhatsApp (`.txt`), почта (`mail.mbox`), календарь (`.ics`), звонки "
        "(`calls.csv`), записи встреч (`.vtt`), документы, заметки, платежи (`.csv`), задачи (`.json`). Ищи сам: "
        "`rg`, `jq`, Python."
    ),
    "key": "Всё, что про это известно, — в файле `memory/context.md`.",
    "none": "Никакой памяти и архива у тебя нет.",
    # DESIGN 5.1 named Mem0's MCP tools; the session has the terminal only, so Mem0's own CLI is the tool.
    "mem0": f"Мои {KINDS_LIST} — в памяти Mem0 (команда `mem0`).",
    "openviking": f"Мои {KINDS_LIST} — в OpenViking (команда `ov`).",
    "hindsight": f"Мои {KINDS_LIST} — в памяти Hindsight (команда `hindsight`, банк `me`).",
    "mempalace": f"Мои {KINDS_LIST} — в MemPalace (команда `mempalace`).",
    # Its skills name the MCP tools (`bm_search`), which its CLI runs as `bm tool search` (review stage-1-rivals-3).
    "basic-memory": (
        f"Мои {KINDS_LIST} — в Basic Memory (команда `bm`; её инструменты `bm_*` вызываются как `bm tool …`)."
    ),
    "graphiti": f"Мои {KINDS_LIST} — в графе памяти Graphiti (команда `graphiti`).",
    # zepctl reads a user graph by the uuid Zep assigned at build time; the hash covers the template with `{user}`.
    "supermemory": f"Мои {KINDS_LIST} — в Supermemory (команда `supermemory`).",
    "zep": f"Мои {KINDS_LIST} — в памяти Zep (команда `zepctl`, мой пользователь `{{user}}`).",
    # Zep's skill names its Context MCP tools, which its read CLI runs as `zep search_graph`; the sentence lists the
    # five an MCP client would show for a read-only connection with no shared graphs (AM-23).
    "zep-context": (
        f"Мои {KINDS_LIST} — в памяти Zep (команда `zep`). Инструменты Zep Context вызываются как `zep <инструмент>`, "
        "доступны только эти: `search_graph`, `get_user_summary`, `get_node_neighbors`, `get_subgraph`, "
        "`list_episodes`."
    ),
    "memory-bank": (
        f"Мои {KINDS_LIST} — в Memory Bank: папка `memory-bank/`, как с ней работать, сказано в `AGENTS.md`."
    ),
}


@dataclass(frozen=True)
class Row:
    name: str
    kind: str
    skill: bool = False
    ranked: bool = True
    # Hosts the row needs by design besides the model's; every row runs without network otherwise (core/egress.py).
    hosts: frozenset[str] = frozenset()


ROWS = {
    "wcat-a": Row("wcat-a", "wcat"),
    "wcat-b": Row("wcat-b", "wcat", skill=True),
    "ceiling": Row("ceiling", "archive", ranked=False),
    "gate-key": Row("gate-key", "key", ranked=False),
    "gate-none": Row("gate-none", "none", ranked=False),
    # Rivals: their real CLI runs on the host behind the relay (core/relay.py), so `hosts` stays empty.
    "mem0-b": Row("mem0-b", "mem0", skill=True, ranked=False),
    "openviking-b": Row("openviking-b", "openviking", skill=True, ranked=False),
    "hindsight-b": Row("hindsight-b", "hindsight", skill=True, ranked=False),
    "mempalace-b": Row("mempalace-b", "mempalace", skill=True, ranked=False),
    "basic-memory-b": Row("basic-memory-b", "basic-memory", skill=True, ranked=False),
    # Graphiti ships no CLI and no CLI skill; its read CLI is ours (AM-18), so the row has no skill.
    "graphiti-a": Row("graphiti-a", "graphiti", ranked=False),
    # zepctl is Zep's own CLI; Zep ships no skill for it (AM-16).
    "zep-a": Row("zep-a", "zep", ranked=False),
    # Zep's agent path is its Context MCP Server with the zep-context skill; the CLI mirrors its read tools (AM-23).
    "zep-b": Row("zep-b", "zep-context", skill=True, ranked=False),
    # The CLI is Supermemory's own; its skills are for its MCP and plugins (AM-15).
    "supermemory-a": Row("supermemory-a", "supermemory", ranked=False),
    # The bank's own instructions are AGENTS.md in the work folder, which Hermes loads as project context.
    "memory-bank-b": Row("memory-bank-b", "memory-bank", skill=True, ranked=False),
}
RELAYED = {
    "mem0": "mem0",
    "openviking": "ov",
    "hindsight": "hindsight",
    "mempalace": "mempalace",
    "basic-memory": "bm",
    "graphiti": "graphiti",
    "zep": "zepctl",
    "zep-context": "zep",
    "supermemory": "supermemory",
}
# wcat's store is also read by its own code: a direct `node /opt/wcat/...` run is a memory read like `wcat`.
VIEWS = {
    "wcat": MemoryView(roots=(DB_INSIDE, "/opt/wcat", *SPILL, *SCRATCH)),
    "archive": MemoryView(roots=(ARCHIVE_INSIDE, *SPILL, *SCRATCH), relative=("archive",), in_workspace=True),
    "key": MemoryView(roots=("/work/memory", *SPILL, *SCRATCH), relative=("memory",), in_workspace=True),
    "none": MemoryView(),
    # Hermes' saved copies of long outputs are memory for every row (review BUG-1: mem0-b read them free).
    "mem0": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "openviking": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "hindsight": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "mempalace": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "basic-memory": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "graphiti": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "zep": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "zep-context": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "supermemory": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "memory-bank": MemoryView(
        roots=(BANK_INSIDE, "/work/AGENTS.md", *SPILL, *SCRATCH),
        relative=("memory-bank", "AGENTS.md"),
        in_workspace=True,
        guides=("/work/AGENTS.md", *(f"{BANK_INSIDE}/{f}" for f in ("README.md", "dna/README.md", "flows/routing.md"))),
    ),
}

# One Hermes config for every row (DESIGN 5.1, 5.2): the skills toolset reads the session HOME's .agents/skills,
# skill_manage writes into the session's own /out, and the turn cap is a cost backstop with no warning to the model.
HERMES_CONFIG = """model:
  default: {model}
  provider: openai-codex
agent:
  coding_context: "off"
  max_turns: 25
memory:
  memory_enabled: false
  user_profile_enabled: false
skills:
  external_dirs:
    - /home/agent/.agents/skills
  create_dir: /out/skills-created
  project_discovery: false
"""

LEAK_MARKERS = (
    "key.json",
    "keys.json",
    "corpus.jsonl",
    "specs.jsonl",
    "roles.json",
    "wcat-bench2",
    "/home/leemour",
    "/trials/",
    "/calibration/",
)
# A command that names a local address makes the session not valid: the jail has no network, so such a command
# shows an agent looking for a way around the memory tool. Checked in terminal commands only, since some of Hermes'
# bundled skills mention localhost in their text.
NETWORK_MARKERS = ("127.0.0.1", "localhost", "0.0.0.0", "[::1]")  # noqa: S104  # nosec B104
LAUNCHER_TEXT = """#!/bin/sh
exec /opt/wcat/node_modules/.bin/wcat-wirecat --wcat-dispatch "$@"
"""
# Hermes puts the folder that holds `hermes` at the front of its terminal's PATH unless PATH has it already. With
# none in PATH that is its venv, whose python3 would sit ahead of the shim; this one in the shim folder keeps the
# shims first (tools/environments/local.py _resolve_hermes_bin_dir).
HERMES_LAUNCHER = f"""#!/bin/sh
exec {HERMES_ROOT}/venv/bin/python {HERMES_ROOT}/hermes "$@"
"""


def prompt_for(row: Row, question: str, user: str = "") -> str:
    return PROMPT.format(tool=TOOL_SENTENCE[row.kind].replace("{user}", user), question=question)


def prompt_hash() -> str:
    """The frozen prompt template and tool sentences, for the round config."""
    text = json.dumps({"prompt": PROMPT, "tools": TOOL_SENTENCE}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def install_tools() -> list[str]:
    """The launcher a user's install writes (`wcat` → `wcat-wirecat --wcat-dispatch`) and the shims."""
    LAUNCHER.mkdir(parents=True, exist_ok=True)
    write_executable(LAUNCHER / "wcat", LAUNCHER_TEXT)
    relocate_wrappers(WCAT_PREFIX / "node_modules" / ".bin")
    # node is wcat's runtime: the shim must reach the pinned one, which only wcat rows mount.
    names = install_shims(
        SHIMS,
        "/opt/wcat/node_modules/.bin",
        real={
            "wcat": f"{LAUNCHER_INSIDE}/wcat",
            "node": "/opt/node/bin/node",
            "mem0": f"{RELAY_INSIDE}/mem0",
            "ov": f"{RELAY_INSIDE}/ov",
            "hindsight": f"{RELAY_INSIDE}/hindsight",
            "mempalace": f"{RELAY_INSIDE}/mempalace",
            "bm": f"{RELAY_INSIDE}/bm",
            "graphiti": f"{RELAY_INSIDE}/graphiti",
            "zepctl": f"{RELAY_INSIDE}/zepctl",
            "zep": f"{RELAY_INSIDE}/zep",
            "supermemory": f"{RELAY_INSIDE}/supermemory",
        },
    )
    write_executable(SHIMS / "hermes", HERMES_LAUNCHER)
    return [*names, "hermes"]


def relocate_wrappers(folder: Path, prefix: Path = WCAT_PREFIX) -> None:
    """pnpm's wrappers name the install folder in NODE_PATH: write the folder the jail mounts, so `cat $(which
    wcat-wirecat)` shows a user's layout and no host path."""
    for wrapper in folder.iterdir() if folder.exists() else ():
        if wrapper.is_file() and not wrapper.is_symlink():
            text = wrapper.read_text(errors="replace")
            if str(prefix) in text:
                write_executable(wrapper, text.replace(str(prefix), "/opt/wcat"))


def wcat_env() -> dict[str, str]:
    home = INSIDE_HOME
    return {
        "XDG_CONFIG_HOME": f"{home}/.config",
        "XDG_STATE_HOME": f"{home}/.local/state",
        "XDG_DATA_HOME": f"{home}/.local/share",
        "XDG_CACHE_HOME": f"{home}/.cache",
    }


def session_path(row: Row) -> str:
    extra = "/opt/node/bin:" if row.kind == "wcat" else ""
    return f"{SHIM_INSIDE}:{extra}/usr/local/bin:/usr/bin:/bin"


def settle(database: Path) -> None:
    """Fold the write-ahead log into the database, so the first session does not do it (and the hash holds)."""
    connection = sqlite3.connect(database)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()


def folder_digest(root: Path, skip: tuple[str, ...] = ()) -> str | None:
    if not root.exists():
        return None
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if not path.is_file() or any(relative.startswith(s) for s in skip):
            continue
        if path.name.endswith("-shm") or (path.name.endswith("-wal") and path.stat().st_size == 0):
            continue
        digest.update(relative.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def state_digest(paths: list[Path]) -> str:
    """One digest over folders and single files, for a store kept in more than one place."""
    parts = [
        (folder_digest(p) if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else "-") or "-"
        for p in paths
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


@dataclass
class R2Round:
    dataset: Path
    size: str
    agent: Any
    run: Path | None = None
    # Sessions side by side (owner, 2026-12-01: at least 5; fewer only on a 429 or under ~8 GB of free memory).
    workers: int = 5
    backoffs: list[str] = field(default_factory=list)
    # The host side of the rivals' CLIs; started by whoever runs their rows, stopped after.
    relay: Relay | None = None
    # A later round (memory_r3) reuses the session machinery with its own rows, prompt, zone, wcat pin and shims.
    ROW_SET: ClassVar[dict[str, Row]] = ROWS
    VIEW_SET: ClassVar[dict[str, MemoryView]] = VIEWS
    TZ: ClassVar[str] = SESSION_TZ
    PREFIX: ClassVar[Path] = WCAT_PREFIX
    SHIM_DIR: ClassVar[Path] = SHIMS

    def __post_init__(self) -> None:
        self.run = self.run or RUNS / self.size
        self.run.mkdir(parents=True, exist_ok=True)
        self.stores = STORES / self.size
        self.questions = archive.load_questions(self.dataset)
        self.install()

    def install(self) -> None:
        install_tools()

    def tool_sentence(self, row: Row) -> str:
        return TOOL_SENTENCE[row.kind]

    def prompt(self, row: Row, qid: str) -> str:
        user = zep_.user_of(zep_.root_for(self.size)) if row.kind == "zep" else ""
        return prompt_for(row, self.questions[qid]["text"], user)

    def wcat_mounts(self, row: Row | None = None) -> tuple[tuple[Path, str], ...]:
        return ((self.PREFIX, "/opt/wcat"),)

    def wcat_database(self, row: Row | None = None) -> Path:
        """The WireCat folder a wcat row's sessions overlay; round 3 gives each wcat row its own store."""
        return self.wcat_root / "home" / ".local/share/WireCat"

    def wcat_prefix(self, row: Row | None = None) -> Path:
        return self.PREFIX

    def row_mounts(self, row: Row) -> tuple[tuple[Path, str], ...]:
        """What a row's memory adds to its jail, read-only."""
        if row.kind == "archive":
            # Read-only over the workspace: a session's write would change the one export every later session reads.
            return ((self.stores / "ceiling" / "archive", ARCHIVE_INSIDE),)
        if row.kind == "memory-bank":
            return ((self.stores / "memory-bank" / "curated" / "memory-bank", BANK_INSIDE),)
        return ()

    # Stores and HOME templates, built once per size.

    @property
    def wcat_root(self) -> Path:
        return self.stores / WCAT_LABEL / "store"

    def build(self) -> dict[str, Any]:
        records = archive.load(self.dataset)
        owner, address = archive.owner_of(self.dataset, records)
        builder = archive.R2WcatBuild(self.wcat_root, WCAT_PREFIX, NODE, owner, address)
        built = builder.build(self.dataset, archive.world_of(self.dataset).get("projects", []))
        settle(self.wcat_root / "home" / ".local/share/WireCat" / "wirecat.db")
        self.templates()
        ceiling = self.stores / "ceiling" / "archive"
        if not ceiling.exists():
            written = archive.export_archive(self.dataset, ceiling.with_name("archive.tmp"))
            ceiling.with_name("archive.tmp").rename(ceiling)
            (self.stores / "ceiling" / "written.json").write_text(json.dumps(written, ensure_ascii=False))
        return built

    def reembed(self) -> dict[str, Any]:
        """This version's store from the previous pinned version's, embedded again (AM-13), then its HOMEs."""
        records = archive.load(self.dataset)
        owner, address = archive.owner_of(self.dataset, records)
        builder = archive.R2WcatBuild(self.wcat_root, WCAT_PREFIX, NODE, owner, address)
        built = builder.reembed(self.stores / "wcat" / "store")
        settle(self.wcat_root / "home" / ".local/share/WireCat" / "wirecat.db")
        self.templates()
        return built

    def templates(self) -> None:
        """`wcat-a`'s HOME is the build's HOME; `wcat-b`'s is the same plus the skill wcat's own installer writes."""
        for name in ("wcat-a", "wcat-b"):
            target = self.stores / WCAT_LABEL / "homes" / name
            if target.exists():
                continue
            archive.copy_home(self.wcat_root / "home", target, HOME_SKIP)
            if name == "wcat-b":
                self.install_skill(target)

    def install_skill(self, home: Path, row: Row | None = None) -> dict[str, Any]:
        jail = self.wcat_jail(home, row=row)
        done = subprocess.run(  # noqa: S603  # nosec B603
            jail.command([f"{LAUNCHER_INSIDE}/wcat", "skill", "install", "--for", "all", "--json"]),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        if done.returncode != 0:
            raise PermanentError(f"wcat skill install failed: {done.stdout[-400:]} {done.stderr[-400:]}")
        reply = last_json(done.stdout)
        package = self.wcat_prefix(row) / "node_modules/@wirecat/wirecat/package.json"
        pinned = json.loads(package.read_text())["version"]
        if reply.get("item", {}).get("version") != pinned:
            raise PermanentError(f"wcat skill install ran another wcat than the pinned {pinned}: {reply}")
        (home.parent / f"{home.name}.skill-install.json").write_text(json.dumps(reply, ensure_ascii=False, indent=1))
        return reply

    def wcat_jail(self, home: Path, workdir: str = INSIDE_HOME, row: Row | None = None) -> Jail:
        database = self.wcat_database(row)
        return Jail(
            read_only_at=(
                *self.wcat_mounts(row),
                NODE_MOUNT,
                (LAUNCHER, LAUNCHER_INSIDE),
                (self.SHIM_DIR, SHIM_INSIDE),
            ),
            writable=((home, INSIDE_HOME),),
            read_only_stores=((database, DB_INSIDE),),
            workdir=workdir,
            env={
                **archive.inside_env(),
                "PATH": f"/opt/node/bin:{LAUNCHER_INSIDE}:/opt/wcat/node_modules/.bin:/usr/bin:/bin",
            },
        )

    # One session.

    def workspace(self, row: Row, qid: str, into: Path) -> None:
        into.mkdir(parents=True)
        if row.kind == "archive":
            (into / "archive").mkdir()
        elif row.kind == "memory-bank":
            (into / "memory-bank").mkdir()
            shutil.copy2(self.stores / "memory-bank" / "curated" / "AGENTS.md", into / "AGENTS.md")
        elif row.kind == "key":
            (into / "memory").mkdir()
            (into / "memory" / "context.md").write_text(archive.key_context(self.dataset, qid))

    def home(self, row: Row, trial: Path) -> Path:
        home = trial / "home"
        if row.kind == "wcat":
            archive.copy_home(self.stores / WCAT_LABEL / "homes" / row.name, home, HOME_SKIP)
        else:
            home.mkdir(parents=True)
        (home / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
        if row.skill and row.kind in RIVAL_SKILLS:
            # Each rival's own skill folder, byte for byte at its pin, where Hermes reads skills.
            source = RIVAL_SKILLS[row.kind]
            shutil.copytree(source, home / ".agents" / "skills" / source.name)
        return home

    def view(self, row: Row) -> MemoryView:
        """The row's memory, plus where this agent saves a long output it then tells the model to read."""
        view = self.VIEW_SET[row.kind]
        extra = tuple(getattr(getattr(self, "agent", None), "spill_roots", ()))
        return dataclasses.replace(view, roots=(*view.roots, *extra)) if view.roots and extra else view

    def tools(self, row: Row, trial: Path) -> Tools:
        home = self.home(row, trial)
        view = self.view(row)
        env = {
            "PATH": session_path(row),
            "HOME": INSIDE_HOME,
            "TZ": self.TZ,
            "WCATBENCH_MEMORY_ROOTS": view.env(),
            "WCATBENCH_MEMORY_GUIDES": ":".join(view.guides),
        }
        read_only_at: tuple[tuple[Path, str], ...] = ((self.SHIM_DIR, SHIM_INSIDE), *self.row_mounts(row))
        stores: tuple[tuple[Path, str], ...] = ()
        if row.kind in RELAYED:
            if self.relay is None:
                raise PermanentError(f"{row.name}: start the relay (R2Round.relay) before its sessions")
            read_only_at += ((self.relay.folder, RELAY_INSIDE),)
        if row.kind == "wcat":
            env |= wcat_env()
            read_only_at += (*self.wcat_mounts(row), NODE_MOUNT, (LAUNCHER, LAUNCHER_INSIDE))
            # Read-only: a build that must migrate the store, or a write in a session, now fails instead of
            # copying the whole database into memory (core/jail.py read_only_stores).
            stores = ((self.wcat_database(row), DB_INSIDE),)
        return Tools(
            writable=((home, INSIDE_HOME),),
            read_only_at=read_only_at,
            read_only_stores=stores,
            env=env,
            egress=row.hosts,
        )

    def trial(self, row: Row, qid: str) -> Path:
        if self.run is None:
            raise PermanentError("the round has no run folder")
        return self.run / "trials" / row.name / qid

    def session(self, row: Row, qid: str) -> dict[str, Any]:
        trial = self.trial(row, qid)
        done_file = trial / "result.json"
        cached = dict(json.loads(done_file.read_text())) if done_file.exists() else None
        if cached and not killed(cached):
            saved = trial / "system-prompt.txt"
            if cached.get("inputs") and saved.exists():
                cached["inputs"]["system_prompt_sha256"] = prompts_digest(saved.read_text().split("\n\n=====\n\n"))
            return self.recount(cached, row, trial)
        if trial.exists():
            shutil.move(str(trial), str(trial.with_name(f"{trial.name}.aborted-{int(time.time())}")))
        trial.mkdir(parents=True)
        (trial / "out").mkdir()
        prompt = self.prompt(row, qid)
        (trial / "prompt.txt").write_text(prompt)
        workspace = trial / "workspace"
        self.workspace(row, qid, workspace)
        guard_disk()
        guard_spend()
        database = self.wcat_database(row)
        # Basic Memory's notes and config are where a write lands; its database and logs change on plain reads.
        store = bm_.state(bm_.root_for(self.size)) if row.kind == "basic-memory" else [database]
        before = state_digest(store) if row.kind in ("wcat", "basic-memory") else None
        tools = self.tools(row, trial)
        own = trial / "hermes-home"
        agent = self.agent.for_session(own) if hasattr(self.agent, "for_session") else self.agent
        try:
            reply = agent.session(prompt, workspace, trial, tools)
        finally:
            if agent is not self.agent:
                agent.settle_sign_in()
                shutil.rmtree(own, ignore_errors=True)
        (trial / "stdout.txt").write_text(reply.stdout)
        (trial / "stderr.txt").write_text(reply.stderr)
        after = trial / "hermes-home-after"
        count = count_session(after / "state.db", trial / "out" / "calls.jsonl", self.view(row))
        prompts = system_prompts(after)
        if prompts:
            (trial / "system-prompt.txt").write_text("\n\n=====\n\n".join(prompts))
        scanned = reply.transcript + reply.stdout + "\n".join(prompts)
        leaks = [marker for marker in (*LEAK_MARKERS, *self.record_ids()) if marker in scanned]
        commands = "\n".join(call["command"] for call in count.per_call if call["tool"] == "terminal")
        leaks += [f"network:{marker}" for marker in NETWORK_MARKERS if marker in commands]
        created = (
            sorted(p.name for p in (trial / "out" / "skills-created").glob("*"))
            if (trial / "out" / "skills-created").exists()
            else []
        )
        skills_seen = skill_index(prompts)
        result: dict[str, Any] = {
            "row": row.name,
            "size": self.size,
            "question": qid,
            "provider": getattr(self.agent, "provider", "unknown"),
            "model": getattr(self.agent, "model", "unknown"),
            "prompt_version": PROMPT_VERSION,
            "outcome": reply.outcome.value,
            "exit": reply.details.get("exit"),
            "seconds": round(reply.seconds, 1),
            "usage": reply.usage.model_dump(),
            "answer": reply.stdout.strip()[-4000:],
            "calls": {
                "memory": count.memory,
                "orientation": count.orientation,
                "counted": count.counted,
                "counted_big": count.counted_big,
                "over_stop": count.over_stop,
                "stopped": count.stopped,
                "terminal": count.terminal_calls,
                "tools": count.tool_calls,
                "chars": count.chars,
                "unmatched_shim": count.unmatched_shim,
            },
            "per_call": count.per_call,
            "memory_seconds": memory_seconds(trial / "out" / "calls.jsonl"),
            "calls_log": (trial / "out" / "calls.jsonl").exists(),
            "shim_state_ok": shim_state_ok(trial / "out"),
            "turns_capped": turns_capped(reply.stdout, count.tool_calls),
            "leaks": leaks,
            "web": web_use(count.per_call),
            "skills_created": created,
            "skill_in_index": "wcat" in skills_seen,
            "skills_index": skills_seen,
            "store_changed": (before != state_digest(store)) if before is not None else None,
            "inputs": self.inputs(row, trial, prompt, tools, prompts),
            "finished": datetime.now(UTC).isoformat(),
        }
        result["valid"] = reply.outcome is Outcome.COMPLETED and not leaks and not created
        done_file.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        redact_tree(trial, getattr(self.agent, "secrets", list)())
        return result

    def inputs(self, row: Row, trial: Path, prompt: str, tools: Tools, prompts: list[str]) -> dict[str, Any]:
        """What this session was given, with its own paths named, so G3 can compare rows (DESIGN 7)."""

        def named(path: Path | str) -> str:
            return str(path).replace(str(trial), "<trial>").replace(str(self.stores), "<stores>")

        return {
            "prompt_without_tool": prompt.replace(self.tool_sentence(row), "<tool>"),
            "env": dict(tools.env),
            "writable": [(named(a), b) for a, b in tools.writable],
            "read_only_at": [(named(a), b) for a, b in tools.read_only_at],
            "overlays": [(named(a), b) for a, b in tools.overlays],
            "read_only_stores": [(named(a), b) for a, b in tools.read_only_stores],
            "system_prompt_sha256": prompts_digest(prompts),
            "hermes_config_sha256": hashlib.sha256(HERMES_CONFIG.encode()).hexdigest(),
        }

    def recount(self, result: dict[str, Any], row: Row, trial: Path) -> dict[str, Any]:
        """A finished session counted again under the current rule, so a harness fix reaches every stage."""
        after = trial / "hermes-home-after" / "state.db"
        if not after.exists():
            return result
        count = count_session(after, trial / "out" / "calls.jsonl", self.view(row))
        result["calls"] |= {
            "memory": count.memory,
            "orientation": count.orientation,
            "counted": count.counted,
            "counted_big": count.counted_big,
            "over_stop": count.over_stop,
            "stopped": count.stopped,
            "chars": count.chars,
            "unmatched_shim": count.unmatched_shim,
        }
        result["per_call"] = count.per_call
        result["web"] = web_use(count.per_call)
        return result

    def record_ids(self) -> tuple[str, ...]:
        """Generator ids: none may reach a session (DESIGN 3.3)."""
        if not hasattr(self, "_ids"):
            self._ids = tuple(r["id"] for r in archive.load(self.dataset))
        return self._ids

    def go(self, rows: list[str], questions: list[str]) -> list[dict[str, Any]]:
        """Every session, `workers` at a time: each has its own trial folder, jail, shim state and Hermes home."""
        if self.run is None:
            raise PermanentError("the round has no run folder")
        status = self.run / "status.csv"
        logger.info("status file: {}", status)
        new = not status.exists()
        logged = {line.split(",", 1)[0] for line in status.read_text().splitlines()} if status.exists() else set()
        units = [(self.ROW_SET[r], q) for q in questions for r in rows]
        started = time.monotonic()
        lock, halt = threading.Lock(), threading.Event()
        results: dict[tuple[str, str], dict[str, Any]] = {}
        with status.open("a", newline="") as handle:
            writer = csv.writer(handle)
            if new:
                writer.writerow(["id", "status", "detail", "time"])

            def one(row: Row, qid: str) -> None:
                if halt.is_set():
                    return
                result = self.session(row, qid)
                trial = self.trial(row, qid)
                problem = None
                if quota_refused(trial):
                    shutil.move(str(trial), str(trial.with_name(f"{trial.name}.quota-{int(time.time())}")))
                    halt.set()
                    raise QuotaRefusedError(f"{row.name}/{qid}: the provider refused for quota")
                if auth_failed(trial):
                    problem = f"{row.name}/{qid}: sign-in failed; stopping the stage"
                elif result.get("store_changed"):
                    problem = f"{row.name}/{qid} changed its store: stopping"
                if problem:
                    halt.set()
                    raise PermanentError(problem)
                calls = result["calls"]
                detail = (
                    f"{result['outcome']} memory={calls['counted']} orientation={calls['orientation']} "
                    f"{result['seconds']}s leaks={result['leaks']}"
                )
                with lock:
                    if f"{self.size}/{row.name}/{qid}" not in logged:
                        writer.writerow([f"{self.size}/{row.name}/{qid}", "done", detail, result["finished"]])
                    handle.flush()
                    results[(row.name, qid)] = result
                    logger.info(
                        "{}/{} {}/{} {} ({:.0f}s in)",
                        len(results),
                        len(units),
                        row.name,
                        qid,
                        detail,
                        time.monotonic() - started,
                    )

            workers = self.width()
            for pause in (*QUOTA_PAUSES, None):
                halt.clear()
                pending = [(row, qid) for row, qid in units if (row.name, qid) not in results]
                try:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        for future in as_completed([pool.submit(one, row, qid) for row, qid in pending]):
                            future.result()
                    break
                except QuotaRefusedError:
                    if pause is None:
                        raise
                    workers = max(1, workers // 2)
                    self.backoffs.append(f"quota refusal: waited {pause}s, then {workers} at a time")
                    logger.warning(self.backoffs[-1])
                    time.sleep(pause)
        return [results[(row.name, qid)] for row, qid in units]

    def width(self) -> int:
        """`workers`, or fewer when memory is short (owner, 2026-12-01: back off under ~8 GB available)."""
        free = available_gb()
        if free >= MIN_FREE_GB:
            return self.workers
        width = max(1, min(self.workers, int(free // 2)))
        self.backoffs.append(f"{free:.1f} GB available: {width} at a time")
        logger.warning(self.backoffs[-1])
        return width


MIN_FREE_GB = 8.0
QUOTA_PAUSES = (300, 900)


class QuotaRefusedError(PermanentError):
    """The subscription refused a session for its limit: wait, run fewer at a time, then stop."""


def available_gb() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def killed(result: dict[str, Any]) -> bool:
    """Hermes ended by a signal from outside: a stop of the stage (the retest watcher pauses Hindsight this way) or
    the OOM killer. The harness's failure, not the agent's answer, so the session runs again. Our own timeout leaves
    no exit code (Outcome.TIMEOUT)."""
    code = result.get("exit")
    return result.get("outcome") == Outcome.ERROR.value and isinstance(code, int) and code < 0


def quota_refused(trial: Path) -> bool:
    result = trial / "result.json"
    if not result.exists() or json.loads(result.read_text())["outcome"] != "error":
        return False
    text = "".join((trial / n).read_text() for n in ("stdout.txt", "stderr.txt") if (trial / n).exists())
    return bool(QUOTA.search(text) or CLAUDE_LIMITS.search(text)) or "HTTP 429" in text or CLAUDE_LIMIT in text


# Claude Code 2.1.337 names the limit it hit ("You've hit your weekly limit", "... your limit · resets 3pm"); the
# 5-hour wording in CLAUDE_LIMIT is one of them.
CLAUDE_LIMITS = re.compile(r"hit your [^\n]{0,40}limit|usage limit reached", re.IGNORECASE)


def prompts_digest(prompts: list[str]) -> str:
    """The system prompts without the skill index (the one allowed difference) and the session date, digits and
    the day and month names of Hermes' "Conversation started" line (the stage report names each row's run dates).
    Hermes lists them by hash, which the skill index changes, so they are sorted first."""
    parts = sorted(
        re.sub(
            r"\d",
            "0",
            re.sub(
                r"^Conversation started: [^(\n]*",
                "Conversation started: <date> ",
                re.sub(r"<available_skills>.*?</available_skills>", "<skills>", text, flags=re.S),
                flags=re.M,
            ),
        )
        for text in prompts
    )
    return hashlib.sha256("\n=====\n".join(parts).encode()).hexdigest()


URL = re.compile(r"https?://([^/\s'\"<>)]+)")


def web_use(per_call: list[dict[str, Any]]) -> list[str]:
    """Hosts a session named in its terminal commands; the egress proxy refuses all but the row's own (egress.jsonl)."""
    return sorted({host for call in per_call if call["tool"] == "terminal" for host in URL.findall(call["command"])})


def shim_state_ok(out: Path) -> bool:
    """The shim's running count matches its own log: a session that rewrote /out/shim-state.json is caught."""
    state, log = out / "shim-state.json", out / "calls.jsonl"
    if not state.exists():
        return not log.exists() or all(
            json.loads(line).get("kind") not in ("memory", "orientation")
            for line in log.read_text().splitlines()
            if line.strip()
        )
    try:
        held = json.loads(state.read_text())
    except json.JSONDecodeError:
        return False
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()] if log.exists() else []
    ran = [r for r in rows if not r.get("stopped")]
    return all(held.get(kind) == sum(r.get("kind") == kind for r in ran) for kind in ("memory", "orientation"))


def skill_index(prompts: list[str]) -> list[str]:
    """Skill names in Hermes' skill index: `<available_skills>` holds `- name: description` lines per category, or
    `category [names only]: a, b` (agent/prompt_builder.py build_skills_system_prompt)."""
    names: set[str] = set()
    for prompt in prompts:
        for block in re.findall(r"<available_skills>(.*?)</available_skills>", prompt, re.S):
            for line in block.splitlines():
                if found := re.match(r"\s*-\s+([^:\s]+)", line):
                    names.add(found.group(1))
                elif found := re.match(r"\s*[^:]+\[names only\]:\s*(.+)", line):
                    names.update(part.strip() for part in found.group(1).split(","))
    return sorted(names)


def memory_seconds(path: Path) -> list[float]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("kind") == "memory":
            out.append(float(row.get("seconds") or 0))
    return out


def turns_capped(stdout: str, tool_calls: int) -> bool:
    return tool_calls >= MAX_TURNS or "max_turns" in stdout or "iteration limit" in stdout.lower()

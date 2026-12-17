"""Memory benchmark round 3 (corpus v3, synthetic English, persona P1): the round-2 session machinery with v3's rows,
prompt, zone, wcat pin and native files.

Design: ~/.cache/wcat-bench2/reviews/v3-design/DESIGN.md (sections 0, 2.1, 3, 7.1, 8, 10); contract and rules beside
the lead's handoff (v3-lead/CONTRACT.md). What differs from round 2, and why:

- every row's prompt starts with the as-of line and every session runs in Europe/London (DESIGN 2.1, REV-3);
- wcat-b is built from the native files through their real imports (native/<size>/imports.json), not a seed;
- the ceiling and memory-bank-src read the same native files, read-only, through hard links that leave out the
  import list and the files only wcat reads (the WireCat Slack seed), so no generator id reaches them;
- a session folder keeps its result, prompts, outputs and a compressed transcript; the rest goes right after the
  session, since a round-2 session took ~5 MB and /home is short (prune);
- v3 counts (memory_r3_count) are written into result.json before the transcript is compressed.

Layout (runtime, never in git): stores/v3/<size>/<row>/, runs/v3/<size>/<family>/trials/<row>/<question>/.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import html
import json
import mailbox
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import tempfile
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from wcatbench.agents.hermes import settle_state
from wcatbench.core.errors import PermanentError
from wcatbench.datasets.memory_r3 import export
from wcatbench.datasets.memory_r3.export.common import Inputs
from wcatbench.pipeline import memory_r2 as r2
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline.memory_r2 import (
    ARCHIVE_INSIDE,
    BANK_INSIDE,
    LAUNCHER,
    LAUNCHER_TEXT,
    RELAY_INSIDE,
    SCRATCH,
    SPILL,
    R2Round,
    Row,
    relocate_wrappers,
)
from wcatbench.pipeline.memory_r2_calls import MemoryView, write_executable
from wcatbench.pipeline.memory_r3_calls import GUARD, install_shims

ROOT = r2.ROOT
DATA = Path(os.environ.get("WCATBENCH_R3_DATA", str(ROOT / "data" / "v3")))
STORES = Path(os.environ.get("WCATBENCH_R3_STORES", str(ROOT / "stores" / "v3")))
RUNS = Path(os.environ.get("WCATBENCH_R3_RUNS", str(ROOT / "runs" / "v3")))
TOOLS = ROOT / "tools"
# Pinned at the lead's freeze (latest npm when the store is built); a later version is a new row and an amendment.
WCAT_VERSION = os.environ.get("WCATBENCH_R3_WCAT_VERSION", "3.10.29")
WCAT_PREFIX = TOOLS / f"wcat-{WCAT_VERSION}"
# The shared install is used by the export agent's import smoke as it is; the harness mounts relocated copies of its
# wrappers over it instead of rewriting them in place.
WCAT_BIN = TOOLS / "r3" / f"wcat-{WCAT_VERSION}-bin"
# The unpdf engine files-cli needs to read a PDF with no network (export agent, 2026-12-04).
ENGINES = TOOLS / f"wcat-{WCAT_VERSION}-engines"
# WireCat's models folder (embeddinggemma), hard-linked into each store; `round.py tools` fills it.
MODELS = TOOLS / "r3" / "wcat-models"
SHIMS = Path(os.environ.get("WCATBENCH_R3_SHIMS", str(TOOLS / "r3" / "shim")))
# A venv on the system python with python-docx and openpyxl, mounted read-only for every row: the ceiling needs them
# to read .docx and .xlsx (DESIGN 3, REV-7), and every row gets the same python (parity).
PYX = Path(os.environ.get("WCATBENCH_R3_PYX", str(TOOLS / "r3" / "pyx")))
PYX_INSIDE = "/opt/pyx"
FILE_TOOLS = {"rg": Path("/usr/bin/rg"), "jq": Path("/usr/bin/jq")}
RAW_INSIDE = "/work/raw"

PROMPT_VERSION = "r3-1"
AS_OF = "Today is Monday 30 November 2026."
SESSION_TZ = "Europe/London"
LONDON = ZoneInfo(SESSION_TZ)
PROMPT = (
    "{as_of}\n\n{tool}\n\n{question}\n\nAnswer briefly and name the source: who wrote or said it, when and where. "
    "If you did not find it, say so."
)
# QUICK (coordinator, 2026-12-05, before any judging): the same sessions with a live stop at 5 counted memory calls,
# and the prompt says so in one line, the same for every row.
QUICK_STOP = 5
QUICK_LINE = f"You can make at most {QUICK_STOP} memory tool calls."
QUICK_PROMPT = PROMPT.replace("{tool}\n\n", "{tool}\n\n" + QUICK_LINE + "\n\n", 1)
# The prompt pilot (owner, 2026-12-05, dev only): prompt B is the as-of line, the tool line and the question, with
# no line on answer form or source.
PROMPT_B = "{as_of}\n\n{tool}\n\n{question}"
# Side test "dig until found" (owner ruling NEED-3057, 2026-12-06): B plus one line asking for a thorough search, with
# no call count; the 30-call guard stays silent as in B. Not the main line.
DIG_LINE = (
    "Search thoroughly. Keep trying different queries, people, dates and record types until you find a record that "
    "states the answer, and answer only from it. If a thorough search finds nothing that states it, say it is not "
    "found."
)
PROMPT_DIG = PROMPT_B + "\n\n" + DIG_LINE
PROMPT_VARIANTS = {"b": PROMPT_B, "dig": PROMPT_DIG}


def prompt_template(quick: bool = False, variant: str = "a") -> str:
    return PROMPT_VARIANTS.get(variant) or (QUICK_PROMPT if quick else PROMPT)


KINDS_LIST = "chats, mail, calls, calendar, documents, notes, payments and tasks"
TOOL_SENTENCE = {
    "wcat": f"My {KINDS_LIST} are in wcat (command `wcat`).",
    "archive": (
        f"An export of my {KINDS_LIST} is in the folder `archive/`, in the formats the apps export. "
        "Search it yourself: `rg`, `jq`, `pdftotext` and Python (with python-docx and openpyxl)."
    ),
    "key": "Everything known about this is in the file `memory/context.md`.",
    "none": "You have no memory and no archive.",
    "mem0": f"My {KINDS_LIST} are in Mem0 memory (command `mem0`).",
    "openviking": f"My {KINDS_LIST} are in OpenViking (command `ov`).",
    "memory-bank-src": (
        f"My {KINDS_LIST} are in Memory Bank: the folder `memory-bank/`, with the raw files it refers to in `raw/`. "
        "How to work with it is in `AGENTS.md`."
    ),
}

# Rows added after B's hash was recorded (extra rivals, lead 2026-12-05): their tool lines live apart, so
# prompt_hash, which hashes TOOL_SENTENCE, stays as recorded; each new line is recorded with its own hash.
MORE_TOOL_SENTENCE = {
    "qmd": f"My {KINDS_LIST} are in QMD (command `qmd`).",
    "bm-md": f"My {KINDS_LIST} are in Basic Memory (command `bm`).",
    "mp-md": f"My {KINDS_LIST} are in MemPalace (command `mempalace`).",
}

# qmd 2.9.0 as shipped (feat/r3-more-rivals 6ae4db3 built the store): its CLI and its own skill, the index and the
# GGUF models it pulled. Sessions see a copy of the index whose collection points inside the jail (qmd_session_store).
QMD_PREFIX = TOOLS / "r3-more" / "qmd-2.9.0"
QMD_MODELS = TOOLS / "r3-more" / "qmd-cache"
QMD_SKILL = QMD_PREFIX / "node_modules" / "@tobilu" / "qmd" / "skills" / "qmd"
# The strict "seen" rule's version: 2 drops the value-form clause and a run or minute another record holds too (lead,
# 2026-12-05, after the failure analysis); a session counted under an older rule is counted again.
STRICT_RULE = 2
GPU_DEVICES = ("/dev/dri",)
GPU_INFO = ("/sys/dev/char", "/sys/devices")
QMD_INSIDE = "/opt/qmd"


@dataclass(frozen=True)
class LocalRival:
    """Basic Memory 1.0.0 or MemPalace 3.12.0 as the extra-rivals agent built it (memory_r3_local), run by its CLI
    (lead ruling A, 2026-12-05). Its venv scripts name the venv and uv's Python by absolute path, so both mount at
    their own paths; the store mounts there too, as an overlay, and the launcher points HOME at the store's home
    for the CLI alone (the agent's HOME keeps its skills)."""

    kind: str
    store: str
    venv: Path
    cli: str
    caches: tuple[Path, ...]
    env: tuple[tuple[str, str], ...]
    skills: tuple[Path, ...]
    label: str

    @property
    def python(self) -> Path:
        """uv's Python install the venv links to (bin/python -> <install>/bin/python3.12)."""
        return Path(os.path.realpath(self.venv / "bin" / "python")).parent.parent

    @property
    def inside(self) -> str:
        return f"{RIVAL_STORE_INSIDE}/{self.store}"

    def launcher(self) -> str:
        exports = " ".join(f"{k}={v}" for k, v in (("HOME", f"{self.inside}/home"), *self.env))
        return f'#!/bin/sh\nexport {exports}\nexec {self.venv}/bin/{self.cli} "$@"\n'


RIVAL_BIN = TOOLS / "r3" / "rival-bin"
RIVAL_BIN_INSIDE = "/opt/rival-bin"
# A rival's store mounts at /data/<store>, as a user who installed it there: at its host path `bm project list`
# printed /home/leemour/.cache/wcat-bench2/..., which the leak gate rejects (rivals pilot, 2026-12-05).
RIVAL_STORE_INSIDE = "/data"
RIVAL_STORE_PARTS = ("home", "raw")
LOCAL_TOOLS = TOOLS / "r3-more"
TELEMETRY_OFF = (("ORT_DISABLE_TELEMETRY", "1"), ("HF_HUB_DISABLE_TELEMETRY", "1"), ("DO_NOT_TRACK", "1"))
BM_VENV = LOCAL_TOOLS / "bm-1.0.0" / "venv"
BM_SKILLS = BM_VENV / "lib" / "python3.12" / "site-packages" / "basic_memory" / "data" / "skills"
MP_VENV = LOCAL_TOOLS / "mempalace-3.12.0" / "venv"
MP_INSTRUCTIONS = MP_VENV / "lib" / "python3.12" / "site-packages" / "mempalace" / "instructions"
# MemPalace ships its search instructions as text (`mempalace instructions search` prints them, "Output skill
# instructions"), not as a SKILL.md: Hermes indexes a skill by its front matter, so the body is the vendor's file byte
# for byte under a front matter of ours.
MP_SKILL_FRONT = (
    "---\nname: mempalace\ndescription: Search the owner's MemPalace memories (MemPalace's own search instructions, "
    "as `mempalace instructions search` prints them).\n---\n\n"
)
LOCAL_RIVALS = {
    "bm": LocalRival(
        kind="bm-md",
        store="basic-memory-md",
        venv=BM_VENV,
        cli="bm",
        caches=(LOCAL_TOOLS / "bm-fastembed",),
        env=(
            ("FASTEMBED_CACHE_PATH", str(LOCAL_TOOLS / "bm-fastembed")),
            ("BASIC_MEMORY_NO_PROMOS", "1"),
            ("COLUMNS", "200"),
            *TELEMETRY_OFF,
        ),
        # Its packaged skills that read: the rest write, curate or research the web.
        skills=(BM_SKILLS / "memory-continue", BM_SKILLS / "memory-metadata-search"),
        label="CLI with its packaged read skills; the vendor's own integration is MCP-native, not run",
    ),
    "mempalace": LocalRival(
        kind="mp-md",
        store="mempalace-md",
        venv=MP_VENV,
        cli="mempalace",
        caches=(LOCAL_TOOLS / "mp-chroma",),
        env=(("MEMPALACE_EMBEDDING_DEVICE", "cpu"), ("ANONYMIZED_TELEMETRY", "False"), *TELEMETRY_OFF),
        skills=(MP_INSTRUCTIONS / "search.md",),
        label="CLI, the documented fallback; MCP preferred by the vendor, not run",
    ),
}
RIVAL_OF_KIND = {rival.kind: rival for rival in LOCAL_RIVALS.values()}


def rival_skill_names(rival: LocalRival) -> list[str]:
    """The skill folders a rival's session gets, as Hermes lists them."""
    return [s.name if s.is_dir() else rival.cli for s in rival.skills]


def install_rival_skills(rival: LocalRival, into: Path) -> dict[str, str]:
    """The rival's skills into a HOME's skill folder: a packaged skill folder byte for byte; MemPalace's instruction
    file under MP_SKILL_FRONT. Returns each written file's sha256 by its path under `into`."""
    for source, name in zip(rival.skills, rival_skill_names(rival), strict=True):
        if source.is_dir():
            shutil.copytree(source, into / name)
        else:
            (into / name).mkdir(parents=True)
            (into / name / "SKILL.md").write_text(MP_SKILL_FRONT + source.read_text())
    return {
        str(p.relative_to(into)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(into.rglob("*"))
        if p.is_file()
    }


QMD_STORE_INSIDE = "/opt/qmd-store"
QMD_CACHE_INSIDE = "/opt/qmd-cache"

ROWS = {
    "wcat-b": Row("wcat-b", "wcat", skill=True),
    "ceiling": Row("ceiling", "archive", ranked=False),
    "gate-key": Row("gate-key", "key", ranked=False),
    "gate-none": Row("gate-none", "none", ranked=False),
    # Mem0 hosted, extraction on, DeepSeek V4.1 Flash via OpenRouter on the owner's key (config AM-2).
    "mem0-default": Row("mem0-default", "mem0", skill=True),
    # Only if mem0-default fails SG-store: raw storage, labelled "Mem0 storing raw messages", never the primary.
    "mem0-raw": Row("mem0-raw", "mem0", skill=True),
    "openviking-b": Row("openviking-b", "openviking", skill=True),
    # Memory Bank audit option B: the bank beside its kept sources, compared also with the ceiling.
    # No skill: Memory Bank ships its instructions as AGENTS.md and the guide files it names (VIEWS guides).
    "memory-bank-src": Row("memory-bank-src", "memory-bank-src"),
    # IDEA-23 trivial rows, never ranked: wcat-b's agent and skill over a wcat store with no data, and a row that
    # answers "I don't know" without a session.
    "empty-store": Row("empty-store", "wcat", skill=True, ranked=False),
    "trivial-idk": Row("trivial-idk", "idk", ranked=False),
    "qmd-md": Row("qmd-md", "qmd", skill=True),
    # The extra rivals' Markdown rows by their CLI (lead ruling A, 2026-12-05; labels in LOCAL_RIVALS).
    "basic-memory-md": Row("basic-memory-md", "bm-md", skill=True),
    "mempalace-md": Row("mempalace-md", "mp-md", skill=True),
    # The next wcat release in three arms (lead, 2026-12-05): newskill minus wcat-b is the skill with the new store's
    # vectors; new minus newskill is the release and its sync. Each has its own binary, store and home (WcatSetup).
    "wcat-b-newskill": Row("wcat-b-newskill", "wcat", skill=True),
    "wcat-b-new": Row("wcat-b-new", "wcat", skill=True),
    # The search fixes the owner judged general (NEED-3048, 2026-12-05) on their own build and store copy; wcat-b-new
    # and newskill stay the "before code fixes" line.
    "wcat-b-fixed": Row("wcat-b-fixed", "wcat", skill=True),
    # The fixed build with the skill newskill and main ran (wirecat 441e251): the code fixes alone (ruling A + C).
    "wcat-b-fixed-codeonly": Row("wcat-b-fixed-codeonly", "wcat", skill=True),
    # Code-only again, on its own store copy (coordinator, 2026-12-06): tells release drift from the day's run
    # conditions, since every row run that afternoon fell below code-only's overnight count.
    "wcat-b-codeonly-ctl": Row("wcat-b-codeonly-ctl", "wcat", skill=True),
    # The fixed binary with the skill of wirecat d12cc4a6 (near-record wording), on the fixed store (coordinator,
    # 2026-12-06, after the fixed dev gate failed): a dev check of the skill text alone.
    "wcat-b-fixed-skilld12": Row("wcat-b-fixed-skilld12", "wcat", skill=True),
    # The fixed binary with the old skill (441e251) plus general additions (coordinator, 2026-12-06, after d12 was
    # dropped): its skill was revised after the h3 failure analysis; stages before 2026-12-06 ~06:00 carry the older
    # label "skill revised after reading h3 transcripts".
    "wcat-b-fixed-skill441plus": Row("wcat-b-fixed-skill441plus", "wcat", skill=True),
    # The code-only arm with only cli-core swapped for the #3779 fix (lead, 2026-12-06): same wirecat and CLI packs,
    # same skill and store, so the gap to code-only is the core change alone.
    "wcat-b-3779": Row("wcat-b-3779", "wcat", skill=True),
    # The same with the #3794 slim+1 core (27842de6d): a live check on the questions 3779 flipped, not a row.
    "wcat-b-3794slim": Row("wcat-b-3794slim", "wcat", skill=True),
    # fix3 (lead, 2026-12-06): a whole build (wirecat, cli-core and its own skill) with general behaviour fixes from
    # the failure analysis of all sets, on the code-only store.
    "wcat-b-fix3": Row("wcat-b-fix3", "wcat", skill=True),
    # fix3b: fix3 with the also: line wired (fix3's build never read cli-core's found.also, so its stages are fix3a).
    "wcat-b-fix3b": Row("wcat-b-fix3b", "wcat", skill=True),
    # fix3c: fix3b without the status skill clause (coordinator, 2026-12-06); the full run's row.
    "wcat-b-fix3c": Row("wcat-b-fix3c", "wcat", skill=True),
    # Coordinator, 2026-12-06 (heldout-3 only): d1 is wcat 3.10.38 as published; d2 is 3.10.38's skill with fix3c's
    # wcat code and the new cli-core; d3 is wcat 3.10.39 as published.
    "wcat-b-d1": Row("wcat-b-d1", "wcat", skill=True),
    "wcat-b-d2": Row("wcat-b-d2", "wcat", skill=True),
    "wcat-b-d3": Row("wcat-b-d3", "wcat", skill=True),
    # Pilot r4 (coordinator, 2026-12-07): wirecat #1095 with its own skill and cli-core main with #3826 and #3827,
    # every CLI on that one core pack; against wcat-b-codeonly-ctl, interleaved, each on its own store copy.
    "wcat-b-pilot4": Row("wcat-b-pilot4", "wcat", skill=True),
}
# Release day pins the version here (or in the variable) and syncs wcat-b-new's store; "" refuses the rows that use it.
WCAT_NEW_VERSION = os.environ.get("WCATBENCH_R3_WCAT_NEW_VERSION", "")
WCAT_NEW_STORE = os.environ.get("WCATBENCH_R3_WCAT_NEW_STORE", "")
WCAT_FIXED_VERSION = os.environ.get("WCATBENCH_R3_WCAT_FIXED_VERSION", "")
WCAT_FIXED_STORE = os.environ.get("WCATBENCH_R3_WCAT_FIXED_STORE", "")
# The fixed arm runs as a real Linux desktop session does, with XDG_RUNTIME_DIR set: cli-core's warm embedding worker
# (#3770) starts only then (coordinator ruling, 2026-12-06). No other row gets it.
RUNTIME_DIR_ROWS = {
    "wcat-b-fixed": "/run/user/1000",
    "wcat-b-fixed-codeonly": "/run/user/1000",
    "wcat-b-codeonly-ctl": "/run/user/1000",
    "wcat-b-fixed-skilld12": "/run/user/1000",
    "wcat-b-fixed-skill441plus": "/run/user/1000",
    "wcat-b-3779": "/run/user/1000",
    "wcat-b-3794slim": "/run/user/1000",
    "wcat-b-fix3": "/run/user/1000",
    "wcat-b-fix3b": "/run/user/1000",
    "wcat-b-fix3c": "/run/user/1000",
    "wcat-b-d1": "/run/user/1000",
    "wcat-b-d2": "/run/user/1000",
    "wcat-b-d3": "/run/user/1000",
    "wcat-b-pilot4": "/run/user/1000",
}
# The skill arms' builds: copies of the fixed build with only wcat skill files replaced (each pins.json `skill_arm`
# block names the replaced files' sha256 prefixes; the stage preflight checks them). Row: (build, label note).
WCAT_SKILLD12_VERSION = os.environ.get(
    "WCATBENCH_R3_WCAT_SKILLD12_VERSION", "fixed-ff90f81765-coredefbe76953-skilld12cc4a6"
)
WCAT_SKILL441PLUS_VERSION = os.environ.get("WCATBENCH_R3_WCAT_SKILL441PLUS_VERSION", "")
WCAT_FIX3_VERSION = os.environ.get("WCATBENCH_R3_WCAT_FIX3_VERSION", "")
SKILL_ARMS = {
    "wcat-b-fixed-skilld12": (WCAT_SKILLD12_VERSION, "fixed build + skill d12cc4a6 (near-record wording), dev check"),
    "wcat-b-fixed-skill441plus": (
        WCAT_SKILL441PLUS_VERSION,
        "fixed build + skill 441e251+, skill revised after the h3 failure analysis (general rules, no question-"
        "specific tuning); whole set rerun",
    ),
    "wcat-b-fix3": (
        WCAT_FIX3_VERSION,
        "general behaviour fixes from the failure analysis of all sets, no question tuning; whole sets rerun",
    ),
    "wcat-b-fix3b": (
        os.environ.get("WCATBENCH_R3_WCAT_FIX3B_VERSION", ""),
        "general behaviour fixes from the failure analysis of all sets, no question tuning; whole sets rerun",
    ),
    "wcat-b-fix3c": (
        os.environ.get("WCATBENCH_R3_WCAT_FIX3C_VERSION", ""),
        "general behaviour fixes from the failure analysis of all sets, no question tuning; whole sets rerun",
    ),
    "wcat-b-d1": (os.environ.get("WCATBENCH_R3_WCAT_D1_VERSION", ""), "the published release, heldout-3 only"),
    "wcat-b-d2": (
        os.environ.get("WCATBENCH_R3_WCAT_D2_VERSION", ""),
        "the published skill with fix3c's wcat code and the new cli-core, heldout-3 only",
    ),
    "wcat-b-d3": (os.environ.get("WCATBENCH_R3_WCAT_D3_VERSION", ""), "the published release, heldout-3 only"),
    "wcat-b-pilot4": (
        os.environ.get("WCATBENCH_R3_WCAT_PILOT4_VERSION", ""),
        "pilot r4: general search and skill fixes from the round-3 failure analysis (local build, not on npm); "
        "questions not held out",
    ),
}
# Arms on their own copy of the code-only store (folder under the size's stores): cli-core 3.15.4+ keys the tokenizer
# cache on the engine version (#3784) and may write a new cache file into the store's models folder on its first run,
# which the code-only store keeps read-only (lead, 2026-12-06). fix3c shares fix3b's copy: neither syncs it.
ARM_STORES = {
    "wcat-b-fix3": "wcat-b-fix3",
    "wcat-b-fix3b": "wcat-b-fix3b",
    "wcat-b-fix3c": "wcat-b-fix3b",
    "wcat-b-d1": "wcat-b-d1",
    "wcat-b-d2": "wcat-b-d2",
    "wcat-b-d3": "wcat-b-d3",
    "wcat-b-pilot4": "wcat-b-pilot4",
    "wcat-b-codeonly-ctl": "wcat-b-codeonly-ctl",
}
# Rows that are the code-only arm itself: its build, its skill (checked against the reference), only the store moves.
CODEONLY_ROWS = ("wcat-b-fixed-codeonly", "wcat-b-codeonly-ctl")
# Core arms: the code-only arm (its skill, its store) on a build where only cli-core differs; the build's pins.json
# label names the core. Row: (build, label note).
WCAT_3779_VERSION = os.environ.get("WCATBENCH_R3_WCAT_3779_VERSION", "fixed-ff90f81765-coref87c938ce")
CORE_ARMS = {
    "wcat-b-3779": (WCAT_3779_VERSION, "previous skill (441e251), on the code-only store"),
    "wcat-b-3794slim": (
        os.environ.get("WCATBENCH_R3_WCAT_3794SLIM_VERSION", "fixed-ff90f81765-core27842de6d"),
        "previous skill (441e251), on the code-only store; live check on flipped questions only, not a row",
    ),
}
FIXED_SKILL_SHA256 = "0794dd7f1800520f4409a6c627e4c81ec0b72648837b4cf0e236acbd93786d1c"
# The code-only arm's skill: wcat-b-new's installed skill folder, copied once, so a rebuild of wcat-b-new's home cannot
# change it; and the stage whose preflight recorded its sha256 (the stage refuses any other skill).
WCAT_CODEONLY_SKILL = Path(
    os.environ.get("WCATBENCH_R3_WCAT_CODEONLY_SKILL", str(TOOLS / "skills" / "wcat-441e251" / "wcat"))
)
CODEONLY_SKILL_REFERENCE = RUNS / "1x" / "heldout-3" / "batch-3-b-wcat-b-new" / "stage-preflight.json"
# newskill's skill by hand from the release commit's skills/wcat folder (lead, 2026-12-05); unset, it is copied from
# wcat-b-new's installed home.
WCAT_NEWSKILL_SOURCE = os.environ.get("WCATBENCH_R3_WCAT_NEWSKILL_SOURCE", "")
# wcat-b-newskill's skill until the release ships one: the stage gate refuses a row whose skill hashes to this.
PLACEHOLDER_SKILL = "---\nname: wcat\ndescription: placeholder until the next wcat release ships its skill\n---\n"


WCAT_SKILL_FOLDERS = (".agents/skills/wcat", ".claude/skills/wcat")
# Re-entrant: newskill's home is made from wcat-b-new's, made first under the same lock.
WCAT_HOME_LOCK = threading.RLock()


def installed_version(prefix: Path) -> str:
    package = prefix / "node_modules" / "@wirecat" / "wirecat" / "package.json"
    return str(json.loads(package.read_text())["version"]) if package.exists() else ""


def wcat_tools(version: str) -> tuple[Path, Path]:
    """A pinned version's install and the relocated copy of its wrappers the sessions mount."""
    return TOOLS / f"wcat-{version}", TOOLS / "r3" / f"wcat-{version}-bin"


def with_version_line(skill: str, version: str) -> str:
    """The SKILL.md `wcat skill install` writes: the source's, with `version: "<v>"` first under `metadata:`."""
    if not re.search(r"^metadata:\s*$", skill, re.M):
        raise PermanentError("the skill source has no `metadata:` block for the version line")
    return re.sub(r"^metadata:\s*\n", f'metadata:\n  version: "{version}"\n', skill, count=1, flags=re.M)


def placeholder_skill_sha256() -> str:
    """r2.folder_digest of a skill folder holding only the placeholder SKILL.md."""
    return hashlib.sha256(b"SKILL.md" + PLACEHOLDER_SKILL.encode()).hexdigest()


@dataclass(frozen=True)
class WcatSetup:
    """One wcat row's binary, store and HOME template. `skill_from` names the row whose installed skill this row's
    home carries instead of its own binary's ("placeholder" until that row is pinned)."""

    version: str
    prefix: Path
    bin: Path
    store: Path
    home: Path
    skill_from: str = ""
    # A skill folder copied byte for byte, with no version line written into it (the code-only arm's frozen skill).
    skill_verbatim: bool = False
    # Added to the label: what sets this row apart from another row on the same build.
    note: str = ""

    @property
    def database(self) -> Path:
        return self.store / "home" / ".local/share/WireCat"

    @property
    def pinned(self) -> bool:
        return bool(self.version) and (self.prefix / "node_modules/@wirecat/wirecat/package.json").exists()

    @property
    def label(self) -> str:
        """What the row is called in every table: a build from main names its commits (its pins.json), since its
        package version is the last release's (coordinator, 2026-12-05)."""
        pins = self.prefix / "pins.json"
        found = json.loads(pins.read_text()).get("label") if pins.exists() else None
        base = str(found) if found else f"wcat {self.version}"
        return f"{base}, {self.note}" if self.note else base


IDK_ANSWER = "I don't know."
MEM0_USER_SUFFIX = {"mem0-default": "-default", "mem0-raw": "-raw"}

BANK_GUIDES = ("/work/AGENTS.md", *(f"{BANK_INSIDE}/{f}" for f in ("README.md", "dna/README.md", "flows/routing.md")))
VIEWS = {
    "wcat": r2.VIEWS["wcat"],
    "archive": MemoryView(roots=(ARCHIVE_INSIDE, *SPILL, *SCRATCH), relative=("archive",), in_workspace=True),
    "key": r2.VIEWS["key"],
    "none": r2.VIEWS["none"],
    "idk": r2.VIEWS["none"],
    "mem0": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "openviking": MemoryView(roots=(RELAY_INSIDE, *SPILL, *SCRATCH)),
    "qmd": MemoryView(roots=(QMD_STORE_INSIDE, *SPILL, *SCRATCH)),
    **{rival.kind: MemoryView(roots=(rival.inside, *SPILL, *SCRATCH)) for rival in LOCAL_RIVALS.values()},
    "memory-bank-src": MemoryView(
        roots=(BANK_INSIDE, RAW_INSIDE, "/work/AGENTS.md", *SPILL, *SCRATCH),
        relative=("memory-bank", "raw", "AGENTS.md"),
        in_workspace=True,
        guides=BANK_GUIDES,
    ),
}


def prompt_hash(quick: bool = False, variant: str = "a") -> str:
    template = prompt_template(quick, variant)
    text = json.dumps({"prompt": template, "as_of": AS_OF, "tools": TOOL_SENTENCE}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def native_root(size: str, pilot: bool = False) -> Path:
    return (DATA / "pilot" if pilot else DATA) / "native" / size


def imports_of(native: Path) -> list[dict[str, Any]]:
    path = native / "imports.json"
    return list(json.loads(path.read_text())) if path.exists() else []


def wcat_only(native: Path) -> set[str]:
    """Paths (relative to native/<size>) only wcat reads: the import list, and every imported file whose records a
    user-format twin (an entry with no command) also holds. Those are WireCat's own formats made from that twin (the
    Slack seed beside the Slack export, the transaction and event templates beside the bank statement and call log),
    not files a user's apps export."""
    entries = imports_of(native)
    in_twins = {str(r) for e in entries if not e.get("command") for r in e.get("records") or []}
    out = {"imports.json"}
    for entry in entries:
        records = {str(r) for r in entry.get("records") or []}
        if entry.get("command") and entry.get("path") and records and records <= in_twins:
            out.add(str(entry["path"]))
    return out


CEILING_SKIP = frozenset({"imports.json"})


def link_view(native: Path, into: Path) -> dict[str, int]:
    """The native files as a user's export folder, by hard link (no copy, mtimes kept since the inode is shared),
    without the import list. Rebuilt from scratch when the native files changed.
    The ceiling is grep over everything any contestant is given, so it keeps the files `wcat_only` names too: the
    transaction templates carry references the bank statements lack (lead ruling, 2026-12-05)."""
    skip = CEILING_SKIP
    stamp = into.parent / f"{into.name}.source.json"
    digest = tree_digest(native)
    # The skip list is in the stamp: a view made under an older rule must not be reused.
    current = {"digest": digest, "skip": sorted(skip)}
    old = json.loads(stamp.read_text()) if stamp.exists() else {}
    if into.exists() and {key: old.get(key) for key in current} == current:
        return dict(json.loads(stamp.read_text())["counts"])
    if into.exists():
        shutil.rmtree(into)
    counts = {"files": 0, "skipped": 0, "bytes": 0}
    for path in sorted(native.rglob("*")):
        relative = path.relative_to(native)
        if any(str(relative) == s or str(relative).startswith(f"{s}/") for s in skip):
            counts["skipped"] += path.is_file()
            continue
        target = into / relative
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(path, target)
        counts["files"] += 1
        counts["bytes"] += path.stat().st_size
    stamp.write_text(json.dumps({"native": str(native), "counts": counts} | current))
    return counts


def tree_digest(root: Path) -> str:
    """Names, sizes and mtimes: enough to see that the export changed, without reading every byte."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        info = path.stat()
        digest.update(f"{path.relative_to(root)}|{info.st_size}|{int(info.st_mtime)}\n".encode())
    return digest.hexdigest()


def qmd_session_store(stores: Path) -> Path:
    """The qmd store as sessions see it, made once beside the built one (which stays untouched): its raw files hard
    linked, a copy of the index taken through sqlite's backup, and the collection path in the index and in qmd's
    config moved to the jail's mount point. qmd's search and get read the index (checked 2026-12-05, raw absent)."""
    source = stores / "qmd-md"
    into = stores / "qmd-md-session"
    stamp = into / "session.json"
    current = {"source": str(source), "index_mtime": int((source / "index.sqlite").stat().st_mtime)}
    if stamp.exists() and json.loads(stamp.read_text()) == current:
        return into
    if into.exists():
        raise PermanentError(f"{into} was made from another qmd build: move it aside and run again")
    shutil.copytree(source / "raw", into / "raw", copy_function=os.link)
    built = sqlite3.connect(f"file:{source / 'index.sqlite'}?mode=ro", uri=True)
    copy = sqlite3.connect(into / "index.sqlite")
    try:
        built.backup(copy)
        old = [str(row[0]) for row in copy.execute("SELECT path FROM store_collections")]
        copy.execute("UPDATE store_collections SET path = ?", (f"{QMD_STORE_INSIDE}/raw",))
        copy.commit()
        copy.execute("PRAGMA journal_mode=DELETE")
    finally:
        copy.close()
        built.close()
    config = source / "home" / ".config" / "qmd" / "index.yml"
    (into / "home" / ".config" / "qmd").mkdir(parents=True)
    text = config.read_text()
    for path in old:
        text = text.replace(path, f"{QMD_STORE_INSIDE}/raw")
    (into / "home" / ".config" / "qmd" / "index.yml").write_text(text)
    stamp.write_text(json.dumps(current, indent=1))
    return into


def native_digest(root: Path) -> str:
    """A content digest, since small-build provenance must detect changed exported bytes."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(root)).encode() + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


# The questions as the round-2 machinery reads them: a folder with corpus.jsonl, questions.json, keys.json, key.json.


def unpack_set(source: Path, into: Path) -> Path:
    """A question set kept as one file ({"questions": [...], "keys": [...], "key": [...]}, the shapes of the three
    files) as the folder the views link to; sealed like its source."""
    if not source.exists():
        raise PermanentError(f"no question set at {source}")
    parts = json.loads(source.read_text())
    into.mkdir(parents=True, exist_ok=True)
    into.chmod(0o700)
    for name in ("questions", "keys", "key"):
        target = into / f"{name}.json"
        target.write_text(json.dumps(parts[name], ensure_ascii=False, indent=1))
        target.chmod(0o600)
    return into


def dataset_view(corpus: Path, questions: Path, into: Path, keys: str = "") -> Path:
    """Links to one size's corpus and one question set (dev, or the sealed held-out). The held-out view sits under
    sealed/ with mode 700, so a fixer who may read the dev view never sees it. `keys` names a later key version
    (`latest`: key-latest.json and keys-latest.json, KEYS-LATEST) that stands in for key.json and keys.json."""
    into.mkdir(parents=True, exist_ok=True)
    if questions.resolve().is_relative_to((DATA / "sealed").resolve()):
        into.chmod(0o700)
    pairs = {"corpus.jsonl": corpus}
    pairs |= {name: questions / name for name in ("questions.json", "keys.json", "key.json", "variants.json")}
    if keys:
        pairs |= {"key.json": questions / f"key-{keys}.json", "keys.json": questions / f"keys-{keys}.json"}
    for name, source in pairs.items():
        link = into / name
        if link.is_symlink() or link.exists():
            link.unlink()
        if source.exists():
            link.symlink_to(source)
    missing = [n for n in ("corpus.jsonl", "questions.json", "keys.json", "key.json") if not (into / n).exists()]
    if missing:
        raise PermanentError(f"{into}: the question set lacks {', '.join(missing)}")
    return into


# Text with its header, for rows fed text rather than native files (gate-key, Mem0, OpenViking).


def header(record: dict[str, Any]) -> str:
    """What a user's export would show beside the text: when (London time), where, who; mail adds subject and To."""
    stamp = record.get("timestamp")
    when = datetime.fromisoformat(stamp).astimezone(LONDON).strftime("%Y-%m-%d %H:%M") if stamp else ""
    meta = record.get("metadata") or {}
    kind, sub = record["kind"], record.get("sub") or ""
    where = str(record.get("source") or "")
    who = str(record.get("author") or "")
    if kind == "mail":
        lines = [f'{when} · email "{meta.get("subject") or ""}"', f"From: {who}", f"To: {meta.get('to') or ''}"]
        if meta.get("cc"):
            lines.append(f"Cc: {meta['cc']}")
        return "\n".join(lines)
    label = {"message": f'{sub or "chat"} "{where}"'}.get(kind, f'{kind} "{where}"' if where else kind)
    return f"{when} · {label} · {who}" if who else f"{when} · {label}"


def duration(seconds: Any) -> str:
    total = int(seconds or 0)
    return f"{total // 60} min {total % 60} s ({total} s)"


def fields(record: dict[str, Any]) -> list[str]:
    """The fields a record's native file carries beside its text (a payment's amount, a call's length, a task's
    status and comments, a title, an event's place and people), as lines. Every text-fed row and the coverage checker
    read them through `context_text` (coordinator amendment, 2026-12-05: one rendering for every row)."""
    meta = record.get("metadata") or {}
    kind = record.get("kind")
    out: list[str] = []
    if kind == "payment":
        towards = "from" if meta.get("direction") == "in" else "to"
        out.append(
            f"Payment {towards} {meta.get('counterparty') or ''}: {meta.get('amount')} {meta.get('currency') or ''}"
        )
        out.append(
            f"Reference: {meta.get('reference') or ''} · type: {meta.get('payment_type') or meta.get('type') or ''}"
        )
    elif kind == "call":
        way = {"in": "Incoming", "out": "Outgoing"}.get(str(meta.get("direction")), "Missed")
        out.append(f"{way} call with {meta.get('counterparty') or ''}, duration {duration(meta.get('duration_s'))}")
    elif kind == "task":
        out.append(f"Task: {meta.get('title') or ''} · status: {meta.get('status') or ''}")
        out.append(f"Assignee: {meta.get('assignee') or ''}")
        out += [
            f"Comment by {c.get('author') or ''} ({c.get('time') or ''}): {c.get('text') or ''}"
            for c in meta.get("comments") or []
            if isinstance(c, dict)
        ]
    elif kind == "calendar":
        out.append(
            f"Event: {meta.get('title') or ''} · {meta.get('duration_min')} min · status: {meta.get('status') or ''}"
        )
        out.append(f"Location: {meta.get('location') or ''}")
        out.append(f"Attendees: {', '.join(map(str, meta.get('attendees') or []))}")
        if meta.get("rrule"):
            out.append(f"Repeats: {meta['rrule']}")
    elif kind == "document":
        out.append(f"Document: {meta.get('title') or ''} ({meta.get('filename') or ''})")
    elif kind == "note":
        out.append(f"Note: {meta.get('title') or ''} · tags: {', '.join(map(str, meta.get('tags') or []))}")
    elif kind == "transcript":
        people = ", ".join(map(str, meta.get("participants") or []))
        out.append(f"Meeting: {meta.get('title') or ''} · {duration(meta.get('duration_s'))} · participants: {people}")
    elif kind == "mail" and meta.get("attachment_title"):
        out.append(f"Attachment: {meta['attachment_title']}\n{meta.get('attachment_text') or ''}")
    return [line for line in out if line.strip()]


def context_text(record: dict[str, Any]) -> str:
    return "\n".join([header(record), str(record.get("text") or ""), *fields(record)])


def key_context(dataset: Path, question: str) -> str:
    keys = archive.load_keys(dataset)
    by_id = {r["id"]: r for r in archive.load(dataset)}
    sources = keys[question]["sources"] if question in keys else []
    return "\n\n---\n\n".join(context_text(by_id[s]) for s in sources if s in by_id) + "\n"


MAX_MESSAGES = 30


def units(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One add per v3 unit (a chat-day, a mail thread, a calendar series, a document chain, a statement day…), split
    at Mem0's 30 messages, in date order: Mem0 documents adding a conversation as a message list."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in sorted(records, key=lambda r: r["timestamp"]):
        groups.setdefault(str(record.get("unit") or record["id"]), []).append(record)
    out = []
    for items in groups.values():
        for start in range(0, len(items), MAX_MESSAGES):
            part = items[start : start + MAX_MESSAGES]
            first = part[0]
            out.append(
                {
                    "id": hashlib.sha256("+".join(r["id"] for r in part).encode()).hexdigest()[:12],
                    "records": [r["id"] for r in part],
                    "messages": [{"role": "user", "content": context_text(r)} for r in part],
                    "timestamp": int(datetime.fromisoformat(first["timestamp"]).timestamp()),
                    "metadata": {
                        "date": first["timestamp"][:10],
                        "kind": first["kind"],
                        "source": str(first.get("source") or "")[:200],
                        "authors": ", ".join(
                            dict.fromkeys(str(r.get("author") or "") for r in part if r.get("author"))
                        )[:200],
                    },
                }
            )
    return sorted(out, key=lambda u: u["timestamp"])


def small_records(dataset: Path, prefer: set[str] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The representative small load and the records it contains, using the rivals' shared selection rule."""
    from wcatbench.pipeline.memory_r3_rivals import small_units

    picked = small_units(units(archive.load(dataset)), prefer=prefer)
    wanted = {rid for unit in picked for rid in unit["records"]}
    return picked, [record for record in archive.load(dataset) if record["id"] in wanted]


def small_slice(dataset: Path, size: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Freeze the shared small selection and reject it if the final corpus changed."""
    from wcatbench.pipeline import memory_r3_stores as stores_
    from wcatbench.pipeline.memory_r3_rivals import corpus_target

    corpus = corpus_target(dataset, size)
    plan = stores_.widened(archive.load_plan(dataset))
    preferred = {str(rid) for slot in plan.values() for rid in slot.get("evidence") or []}
    picked, records = small_records(dataset, preferred)
    selected = {str(record["id"]) for record in records}
    path = STORES / size / "small-slice.json"
    body = {
        "units": [unit["id"] for unit in picked],
        "records": [record["id"] for record in records],
        "dev_keys": len(plan),
        "dev_keys_all_evidence": sum(
            bool(slot.get("evidence")) and set(map(str, slot.get("evidence") or [])) <= selected
            for slot in plan.values()
        ),
        "corpus": corpus["corpus"],
        "corpus_md5": corpus["md5"],
    }
    if path.exists():
        saved = json.loads(path.read_text())
        if saved.get("corpus_md5") != corpus["md5"]:
            raise PermanentError(f"{path}: corpus md5 differs from the current frozen corpus")
        if saved != body:
            raise PermanentError(f"{path}: small slice differs from the shared selection")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n")
    return picked, records, body


def units_from_small_slice(dataset: Path, size: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read the frozen small selection so every small store loads the same units."""
    from wcatbench.pipeline.memory_r3_rivals import corpus_target

    corpus = corpus_target(dataset, size)
    path = STORES / size / "small-slice.json"
    if not path.exists():
        raise PermanentError(f"small slice is missing at {path}")
    saved = json.loads(path.read_text())
    if saved.get("corpus_md5") != corpus["md5"]:
        raise PermanentError(f"{path}: corpus md5 differs from the current frozen corpus")
    by_id = {unit["id"]: unit for unit in units(records)}
    wanted = [str(unit) for unit in saved.get("units") or []]
    if len(wanted) != len(set(wanted)) or set(wanted) - by_id.keys():
        raise PermanentError(f"{path}: unit ids do not match the current corpus")
    return [by_id[unit] for unit in wanted]


def slice_provenance(dataset: Path, size: str, native: Path) -> dict[str, Any]:
    """The immutable inputs that every small-store audit record must name."""
    from wcatbench.pipeline.memory_r3_rivals import corpus_target

    corpus = corpus_target(dataset, size)
    slice_path = STORES / size / "small-slice.json"
    if not slice_path.exists():
        raise PermanentError(f"small slice is missing at {slice_path}")
    saved = json.loads(slice_path.read_text())
    if saved.get("corpus_md5") != corpus["md5"]:
        raise PermanentError(f"{slice_path}: corpus md5 differs from the current frozen corpus")
    return {
        "corpus": corpus["corpus"],
        "corpus_md5": corpus["md5"],
        "slice": str(slice_path),
        "slice_sha256": hashlib.sha256(slice_path.read_bytes()).hexdigest(),
        "native_sha256": native_digest(native),
    }


def small_native(native: Path, into: Path, record_ids: set[str]) -> list[dict[str, Any]]:
    """Re-export only selected records, so container formats cannot smuggle the full corpus into a small load."""
    size = native.name
    try:
        inputs = Inputs.load(DATA, size)
    except (FileNotFoundError, KeyError):
        # The tiny in-tree fixture predates the generator inputs. Production data always takes the re-export path.
        return _legacy_small_native(native, into, record_ids)
    slice_path = STORES / size / "small-slice.json"
    if not slice_path.exists():
        raise PermanentError(f"small slice is missing at {slice_path}")
    expected = json.loads(slice_path.read_text()).get("corpus_md5")
    current = hashlib.md5((DATA / "corpus" / size / "corpus.jsonl").read_bytes(), usedforsecurity=False).hexdigest()
    if current != expected:
        raise PermanentError(f"{DATA / 'corpus' / size / 'corpus.jsonl'} does not match {slice_path}")
    if into.exists():
        shutil.rmtree(into)
    selected = [record for record in inputs.records if str(record["id"]) in record_ids]
    if {str(record["id"]) for record in selected} != record_ids:
        raise PermanentError("small native slice names records absent from the export corpus")

    class SlicedInputs(Inputs):
        @property
        def out(self) -> Path:
            return into

    sliced = SlicedInputs(inputs.data, inputs.size, selected, inputs.specs, inputs.world)
    into.mkdir(parents=True)
    entries = [entry for exporter in export.EXPORTERS for entry in exporter(sliced)]
    written = [entry.json() for entry in entries]
    (into / "imports.json").write_text(json.dumps(written, ensure_ascii=False, indent=2) + "\n")
    covered = {str(rid) for entry in written if entry.get("command") for rid in entry.get("records") or []}
    if covered != record_ids:
        raise PermanentError(f"small native export covered {len(covered)} records, expected {len(record_ids)}")
    return written


def _legacy_small_native(native: Path, into: Path, record_ids: set[str]) -> list[dict[str, Any]]:
    """Keep the old unit fixture functional until it is converted to generator inputs."""
    if into.exists():
        shutil.rmtree(into)
    every = imports_of(native)
    used = [entry for entry in every if set(entry.get("records") or []) & record_ids]
    accounts = {entry.get("account") for entry in used}
    # Entries with no records still matter: setup creates the profile an import names ("no profile named tg"
    # otherwise), and `files sync` finishes a folder import. Kept for the accounts used, in the export's order.
    entries = [
        entry
        for entry in every
        if entry in used
        or (not entry.get("records") and entry.get("account") in accounts)
        or (entry.get("command") == ["files", "sync"] and bool(used))
    ]
    for entry in entries:
        path = entry.get("path")
        if not path:
            continue
        source = native / str(path)
        target = into / str(path)
        if source.is_dir():
            shutil.copytree(source, target, copy_function=os.link)
        elif source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(source, target)
    into.mkdir(parents=True, exist_ok=True)
    (into / "imports.json").write_text(json.dumps(entries, ensure_ascii=False, indent=1))
    return entries


def small_inspection(
    folder: Path, units_: list[dict[str, Any]], records: list[dict[str, Any]], build: dict[str, Any], held: Any = None
) -> Path:
    """Write a local-only audit bundle for a small load. `held` is store-specific evidence already read locally."""
    by_id = {record["id"]: record for record in records}
    body = {
        "build": build,
        "units": [
            {
                "id": unit["id"],
                "kind": unit["metadata"]["kind"],
                "records": unit["records"],
                "text": [context_text(by_id[rid]) for rid in unit["records"] if rid in by_id],
                "held": held.get(unit["id"]) if isinstance(held, dict) else held,
            }
            for unit in units_
        ],
    }
    path = folder / "inspection.json"
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, ensure_ascii=False, indent=1))
    return path


def native_inputs(units_: list[dict[str, Any]], entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The native files and import entries that supplied each selected unit."""
    out: dict[str, dict[str, Any]] = {}
    for unit in units_:
        records = set(unit["records"])
        used = [entry for entry in entries if records & set(entry.get("records") or [])]
        out[unit["id"]] = {
            "native_files": [str(entry["path"]) for entry in used if entry.get("path")],
            "import_entries": used,
        }
    return out


def squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


EPOCH_MS = (1_000_000_000_000, 2_000_000_000_000)
EPOCH_S = (1_000_000_000, 2_000_000_000)


def wcat_transcripts(store: Path) -> list[str]:
    """wcat keeps a transcript as one row per cue, so a six-word run across two cues matched no single row (heldout-1,
    a Zoom transcript, 2026-12-05). The store's own cues, joined in its order, one item per transcript."""
    out = []
    for database in sorted((store / "home").rglob("wirecat.db")):
        db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'meeting_transcript_rows'").fetchone():
                continue
            joined: dict[int, list[str]] = {}
            for transcript_id, speaker, text in db.execute(
                "SELECT meeting_transcript_id, coalesce(speaker_name, ''), coalesce(text, '') "
                "FROM meeting_transcript_rows ORDER BY meeting_transcript_id, position"
            ):
                joined.setdefault(transcript_id, []).append(f"{speaker}: {text}" if speaker else text)
            out += ["\n".join(cues) for cues in joined.values()]
        finally:
            db.close()
    return out


def wcat_rows(store: Path) -> list[str]:
    """Each row of every wirecat.db in the store as text, with its epoch times also written as London dates.
    Round 2's export (memory_r2_stored.wcat) keeps only text columns, so a message's date, an integer, never showed
    and the store check called 12 stored messages undated."""
    out = []
    for database in sorted((store / "home").rglob("wirecat.db")):
        db = sqlite3.connect(f"file:{database}?mode=ro&immutable=1", uri=True)
        try:
            tables = [
                name
                for name, sql in db.execute("SELECT name, coalesce(sql, '') FROM sqlite_master WHERE type = 'table'")
                if not name.startswith("sqlite_") and "VIRTUAL TABLE" not in sql.upper()
            ]
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                for row in db.execute(f"SELECT * FROM {quoted}"):  # noqa: S608  # nosec B608
                    words = [v for v in row if isinstance(v, str) and len(v) > 2]
                    if not words:
                        continue
                    for value in row:
                        if isinstance(value, int) and EPOCH_MS[0] <= value < EPOCH_MS[1]:
                            words.append(datetime.fromtimestamp(value / 1000, LONDON).date().isoformat())
                        elif isinstance(value, int) and EPOCH_S[0] <= value < EPOCH_S[1]:
                            words.append(datetime.fromtimestamp(value, LONDON).date().isoformat())
                    out.append(" ".join(words))
        finally:
            db.close()
    out += wcat_transcripts(store)
    if not out:
        raise FileNotFoundError(f"no wirecat.db rows under {store / 'home'}")
    return out


def store_check(records: list[dict[str, Any]], items: list[str]) -> dict[str, Any]:
    """Check record values, allowing stores to rewrite the harness's presentation."""
    from wcatbench.pipeline import memory_r3_stores as stores_
    from wcatbench.pipeline import setup_gates as setup_

    text = "\n".join(setup_.normalise(item) for item in items)
    squashed = squash(text)
    rows = []
    for record in records:
        missing: list[dict[str, str]] = []
        sentences = [
            setup_.normalise(part)
            for part in re.split(r"(?<=[.!?])\s+|\n+", str(record.get("text") or ""))
            if len(part.strip()) >= 20
        ]
        # Letters and digits only: a store re-spaces, re-punctuates or re-flows text (a transcript's cue lines, a
        # sheet's cells) without losing it. A sheet keeps its cells but not our table layout, so its words count.
        hits = sum(squash(sentence) in squashed for sentence in sentences)
        text_share = hits / len(sentences) if sentences else None
        if text_share is not None and text_share < 0.9:
            words = set(re.findall(r"[a-z]{4,}", setup_.normalise(str(record.get("text") or ""))))
            word_share = sum(w in squashed for w in words) / len(words) if words else 0.0
            if word_share < 0.95:
                missing.append(
                    {"type": "text", "value": f"{hits}/{len(sentences)} sentences, {word_share:.0%} of words"}
                )
        stamp = record.get("timestamp")
        if stamp:
            local_date = datetime.fromisoformat(str(stamp)).astimezone(LONDON).date().isoformat()
            # An .ics holds the day as 20250315 (DTSTART;VALUE=DATE:20250315).
            compact = local_date.replace("-", "")
            if compact not in text and not any(
                setup_.normalise(form) in text for form in stores_.written_forms(local_date)
            ):
                missing.append({"type": "date", "value": local_date})
        for kind, value, forms in record_field_values(record):
            # "todo" is held as "To Do": compared without spaces and punctuation.
            if not any(squash(setup_.normalise(form)) in squashed for form in forms):
                missing.append({"type": kind, "value": value})
        rows.append(
            {
                "id": record["id"],
                "text_share": round(text_share, 3) if text_share is not None else None,
                "found": not missing,
                "missing": missing,
            }
        )
    return {
        "records_given": len(records),
        "records_found": sum(row["found"] for row in rows),
        "records": rows,
    }


def record_field_values(record: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """Values a native record exposes apart from its prose and timestamp."""
    from wcatbench.pipeline import memory_r3_stores as stores_

    meta = record.get("metadata") or {}
    values: list[tuple[str, str, list[str]]] = []

    def add(kind: str, value: Any, forms: list[str] | None = None) -> None:
        value = str(value or "").strip()
        if value:
            values.append((kind, value, forms or [value]))

    kind = record.get("kind")
    if kind == "payment":
        add("amount", meta.get("amount"), stores_.written_forms(str(meta.get("amount") or "")))
        add("currency", meta.get("currency"))
        add("counterparty", meta.get("counterparty"))
        add("reference", meta.get("reference"))
    if kind in {"call", "transcript"}:
        add("counterparty", meta.get("counterparty"))
        add("duration_min", int(int(meta.get("duration_s") or 0) / 60) if meta.get("duration_s") else "")
    if kind == "calendar":
        add("title", meta.get("title"))
        add("location", meta.get("location"))
        for attendee in meta.get("attendees") or []:
            add("attendee", attendee)
        add("duration_min", meta.get("duration_min"))
        add("status", meta.get("status"))
    if kind == "task":
        add("title", meta.get("title"))
        add("status", meta.get("status"))
        for comment in meta.get("comments") or []:
            if isinstance(comment, dict):
                add("comment", comment.get("text"))
    if kind == "document":
        add("document_title", meta.get("title"))
    return values


OFFICE_XML = {".xlsx": ("xl/sharedStrings.xml", "xl/worksheets/"), ".docx": ("word/document.xml",)}


def file_text(path: Path) -> str:
    """A file's text as grep-with-tools would read it: office files are zips of XML and a PDF is compressed, so
    their raw bytes hide the text the ceiling does hold. Local only: zipfile and poppler's pdftotext."""
    if path.suffix in OFFICE_XML:
        parts = []
        with zipfile.ZipFile(path) as book:
            for name in book.namelist():
                if name.startswith(OFFICE_XML[path.suffix]) and name.endswith(".xml"):
                    xml = book.read(name).decode("utf-8", errors="replace")
                    parts.append(html.unescape(re.sub(r"<[^>]+>", " ", xml)))
        return title_line(path) + " ".join(parts)
    if path.suffix == ".pdf":
        done = subprocess.run(  # noqa: S603  # nosec B603
            ["/usr/bin/pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, check=True, timeout=60
        )
        return title_line(path) + done.stdout
    if path.suffix == ".mbox":
        # Mail bodies may be base64; a mail reader or `munpack` shows them decoded.
        box = mailbox.mbox(path, create=False)
        try:
            return title_line(path) + "\n".join(mail_text(message) for message in box)
        finally:
            box.close()
    return title_line(path) + path.read_text(errors="replace")


def mail_text(message: mailbox.mboxMessage) -> str:
    parts = [f"{name}: {message.get(name, '')}" for name in ("From", "To", "Cc", "Date", "Subject")]
    for part in message.walk():
        if part.get_content_maintype() == "text":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                parts.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
    return "\n".join(parts)


def title_line(path: Path) -> str:
    # A document's title and date are its file name and mtime, as a Drive or folder export keeps them: grep over the
    # folder sees both in `ls -l`.
    modified = datetime.fromtimestamp(path.stat().st_mtime, LONDON).date().isoformat()
    return f"{path.stem} {modified}\n"


def archive_store_check(native: Path, archive_root: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    """The ceiling must expose byte-identical exported files, excluding only harness-only inputs."""
    absent = []
    changed = []
    for source in sorted(p for p in native.rglob("*") if p.is_file()):
        relative = source.relative_to(native)
        if str(relative) in CEILING_SKIP:
            continue
        target = archive_root / relative
        if not target.exists():
            absent.append(str(relative))
        elif target.read_bytes() != source.read_bytes():
            changed.append(str(relative))
    result = store_check(records, [file_text(p) for p in archive_root.rglob("*") if p.is_file()])
    result["files_missing"] = absent
    result["files_changed"] = changed
    result["ceiling_rule"] = (
        "holds every native file any contestant imports, wcat's transaction and event templates included; only "
        "imports.json is left out (2026-12-05: before, the templates were left out and the ceiling lacked bank "
        "references wcat had)"
    )
    return result


def small_coverage(
    dataset: Path,
    records: list[dict[str, Any]],
    items: list[str],
    by_record: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Coverage for every checkable dev value, with an explicit reason for each small-load miss.

    With `by_record` (what the store holds per record id: a file, a memory, a unit file) a value counts only inside
    its own evidence records: a store-wide match found q74863707's date on another record (coordinator, 2026-12-05).
    Without it, or when no evidence record has provenance, the whole store is searched and the row says so."""
    from wcatbench.pipeline import memory_r3_stores as stores_
    from wcatbench.pipeline import setup_gates as setup_

    corpus = {str(record["id"]): setup_.normalise(stores_.readable(record)) for record in archive.load(dataset)}
    selected = {str(record["id"]) for record in records}
    plan = archive.load_plan(dataset)
    rows = []
    for qid, slot in sorted(plan.items()):
        evidence = {str(rid) for rid in slot.get("evidence") or []}
        if not evidence & selected:
            continue
        # One row per key, scored as SG-store scores it: a value counts when any of its written forms is held
        # ("2026-08-02" or "2nd august"); scoring each form apart called a stored date a loader failure.
        needle = setup_.needles(stores_.widened({qid: slot}), corpus)
        if not needle or not needle[0].checkable:
            continue
        own = [text for rid in sorted(evidence) for text in (by_record or {}).get(rid, [])]
        scope = "evidence records" if own else "store-wide fallback: no provenance"
        covered = setup_.coverage(needle, setup_.Exported(own or items, scope))[0]
        row = {
            "id": qid,
            "key": qid,
            "value": slot.get("answer"),
            "forms": slot.get("value_forms"),
            "hit": covered["hit"],
            "scope": scope,
        }
        if not row["hit"]:
            # Decided by what the store was given, not by where the key's evidence lies: a key with evidence both in
            # and out of the slice often has its value in the given half (wcat held 21 of 22 such values), so "some
            # evidence outside" called a store's own loss outside-slice.
            given_ids = sorted(evidence & selected)
            given = setup_.coverage(needle, setup_.Exported([corpus[rid] for rid in given_ids], "slice"))[0]
            row["given"] = given["hit"]
            row["cause"] = "loader-failure" if given["hit"] else "outside-slice"
        rows.append(row)
    return {"records": len(records), "coverage": rows}


def write_small_audits(
    folder: Path,
    dataset: Path,
    size: str,
    native: Path,
    records: list[dict[str, Any]],
    items: list[str],
    check: dict[str, Any],
    by_record: dict[str, list[str]] | None = None,
) -> None:
    provenance = slice_provenance(dataset, size, native)
    (folder / "store-check.json").write_text(json.dumps(check | provenance, ensure_ascii=False, indent=1))
    (folder / "coverage.json").write_text(
        json.dumps(small_coverage(dataset, records, items, by_record) | provenance, ensure_ascii=False, indent=1)
    )


def files_by_record(native: Path, root: Path) -> dict[str, list[str]]:
    """What a folder of native files holds per record: the text of the file (or every file under the folder) each
    import entry names, keyed by the entry's record ids. The ceiling and the bank's raw/ have this provenance."""
    texts: dict[str, str] = {}
    out: dict[str, list[str]] = {}
    for entry in imports_of(native):
        path = str(entry.get("path") or "")
        if not path or path == "-" or not entry.get("records"):
            continue
        target = root / path
        files = sorted(p for p in target.rglob("*") if p.is_file()) if target.is_dir() else [target]
        for file in files:
            if file.is_file() and str(file) not in texts:
                texts[str(file)] = file_text(file)
        held = [texts[str(f)] for f in files if str(f) in texts]
        for rid in entry["records"]:
            out.setdefault(str(rid), []).extend(held)
    return out


def openviking_by_record(units_: list[dict[str, Any]], archive_dir: Path) -> dict[str, list[str]]:
    """OpenViking keeps each added file as a resource folder (summaries and chunks) named from the file: spaces and
    punctuation become `_`, a long name is cut and given a hash. A unit's folders are those whose name, without the
    hash, starts its own file name; names named by more than one unit are left out (no provenance)."""
    taken: set[str] = set()
    stems = {}
    for unit in units_:
        first_line = unit["messages"][0]["content"].split("\n", 1)[0]
        stems[str(unit["id"])] = re.sub(r"[^\w·-]+", "_", archive.safe_name(first_line, taken, ".md")[:-3])
    folders = [p for p in archive_dir.iterdir() if p.is_dir()] if archive_dir.exists() else []
    owners: dict[Path, list[str]] = {}
    for folder in folders:
        name = re.sub(r"_[0-9a-f]{8}$", "", folder.name)
        owners[folder] = [uid for uid, stem in stems.items() if stem.startswith(name) or name.startswith(stem)]
    out: dict[str, list[str]] = {}
    for folder, uids in owners.items():
        if len(uids) != 1:
            continue
        texts = [p.read_text(errors="replace") for p in folder.rglob("*") if p.is_file()]
        unit = next(u for u in units_ if str(u["id"]) == uids[0])
        for rid in unit["records"]:
            out.setdefault(str(rid), []).extend(texts)
    return out


def memories_by_record(units_: list[dict[str, Any]], memories: list[dict[str, Any]]) -> dict[str, list[str]]:
    """An extraction store's memories per record, through the add (`metadata.rid`, a unit id) they came from."""
    by_unit: dict[str, list[str]] = {}
    for memory in memories:
        rid = str((memory.get("metadata") or {}).get("rid") or "")
        by_unit.setdefault(rid, []).append(str(memory.get("memory") or ""))
    return {str(r): by_unit.get(str(u["id"]), []) for u in units_ for r in u["records"]}


# Session folders.

# events.jsonl: a Claude Code session's own stream, with each request's token usage, which its state.db does not hold.
KEEP = (
    "result.json",
    "prompt.txt",
    "system-prompt.txt",
    "stdout.txt",
    "stderr.txt",
    "events.jsonl",
    "transcript.db.gz",
)
KEEP_OUT = ("calls.jsonl", "usage.json", "egress.jsonl", "shim-state.json")


def prune(trial: Path) -> dict[str, int]:
    """Keep what scoring, recounting and review read; compress the transcript; drop the HOME copy, the workspace and
    Hermes' bundled skills. Store databases are mounted, never copied, so nothing of a store is in the folder."""
    before = folder_bytes(trial)
    state = trial / "hermes-home-after" / "state.db"
    if state.exists():
        with state.open("rb") as source, gzip.open(trial / "transcript.db.gz", "wb", compresslevel=6) as target:
            shutil.copyfileobj(source, target)
    for child in list(trial.iterdir()):
        if child.name in KEEP:
            continue
        if child.name == "out" and child.is_dir():
            for item in list(child.iterdir()):
                if item.name not in KEEP_OUT:
                    shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()
            continue
        shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
    return {"before": before, "after": folder_bytes(trial)}


def folder_bytes(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())


@contextmanager
def transcript(trial: Path) -> Iterator[Path]:
    """A Hermes home holding the session's state.db, whether the session is pruned or not (tool_activity reads it)."""
    live = trial / "hermes-home-after"
    if (live / "state.db").exists():
        yield live
        return
    with tempfile.TemporaryDirectory(prefix="wcat-r3-transcript-", dir="/var/tmp") as scratch:  # nosec B108
        home = Path(scratch)
        packed = trial / "transcript.db.gz"
        if packed.exists():
            with gzip.open(packed, "rb") as source, (home / "state.db").open("wb") as target:
                shutil.copyfileobj(source, target)
        yield home


def tool_outputs(state_db: Path) -> list[str]:
    """The text of every tool reply, in order, as Hermes gave it to the model. A terminal reply (JSON) also gets the
    `command` that produced it, so the pilot checks can tell a search with no match from a failed call."""
    if not state_db.exists():
        return []
    db = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT role, coalesce(content, ''), coalesce(tool_call_id, ''), coalesce(tool_calls, '') FROM messages "
            "WHERE role IN ('assistant', 'tool') ORDER BY id"
        ).fetchall()
    finally:
        db.close()
    commands: dict[str, str] = {}
    replies = []
    for role, content, call_id, raw_calls in rows:
        if role == "assistant":
            try:
                items = json.loads(raw_calls) if raw_calls else []
            except json.JSONDecodeError:
                items = []
            for item in items if isinstance(items, list) else []:
                function = (item.get("function") if isinstance(item, dict) else None) or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    arguments = {}
                if isinstance(arguments, dict) and isinstance(arguments.get("command"), str):
                    commands[str(item.get("id"))] = arguments["command"]
            continue
        try:
            wrapped = json.loads(content)
        except json.JSONDecodeError:
            wrapped = None
        if isinstance(wrapped, dict) and call_id in commands:
            content = json.dumps(wrapped | {"command": commands[call_id]}, ensure_ascii=False)
        replies.append(content)
    return replies


def transcript_calls(state_db: Path) -> list[dict[str, str]]:
    """Tool calls reconstructed from Hermes' saved transcript, never from an agent-provided summary."""
    if not state_db.exists():
        return []
    db = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT coalesce(tool_calls, '') FROM messages WHERE role = 'assistant' ORDER BY id"
        ).fetchall()
    finally:
        db.close()
    calls: list[dict[str, str]] = []
    for (raw,) in rows:
        try:
            items = json.loads(raw) if raw else []
        except json.JSONDecodeError:
            continue
        for item in items if isinstance(items, list) else []:
            function = item.get("function") if isinstance(item, dict) else {}
            function = function if isinstance(function, dict) else {}
            name = str(function.get("name") or item.get("name") or "?")
            arguments = function.get("arguments") or item.get("arguments") or ""
            try:
                parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            except json.JSONDecodeError:
                parsed = arguments
            command = parsed.get("command") if isinstance(parsed, dict) else None
            if isinstance(command, list):
                command = " ".join(map(str, command))
            calls.append({"tool": name, "command": str(command or "")})
    return calls


def session_bundle(folder: Path, round_: R3Round, result: dict[str, Any]) -> Path:
    """Persist a pilot-session review bundle after pruning has compressed its transcript."""
    row, question = str(result["row"]), str(result["question"])
    trial = round_.trial(ROWS[row], question)
    with transcript(trial) as home:
        calls = transcript_calls(home / "state.db")
    store = round_.stores / row
    build_paths = (store / "build.json", store / "built.json")
    builds = [json.loads(path.read_text()) for path in build_paths if path.exists()]
    bundle = {
        "prompt": (trial / "prompt.txt").read_text(),
        "tool_calls": {"count": len(calls), "calls": calls},
        "answer": result["answer"],
        "store_path": str(store),
        "tool_versions": {"provider": result.get("provider"), "model": result.get("model"), "build": builds},
    }
    path = folder / "bundles" / row / f"{question}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle, ensure_ascii=False, indent=1))
    return path


@dataclass
class R3Round(R2Round):
    """Round 3 sessions. `native` is native/<size> (or the pilot's); `counter` adds v3 counts to each result."""

    native: Path | None = None
    counter: Any = None
    fresh: bool = False
    stop: int = GUARD
    prompt_variant: str = "a"
    wcat_store: Path | None = None

    ROW_SET: ClassVar[dict[str, Row]] = ROWS
    VIEW_SET: ClassVar[dict[str, MemoryView]] = VIEWS
    TZ: ClassVar[str] = SESSION_TZ
    PREFIX: ClassVar[Path] = WCAT_PREFIX
    SHIM_DIR: ClassVar[Path] = SHIMS

    def __post_init__(self) -> None:
        self.run = self.run or RUNS / self.size
        if self.stop != GUARD:
            # Its own shim folder, set before install: a deep stage may run beside a quick one, and each stage
            # rewrites its shims.
            deep = type(self).SHIM_DIR
            self.SHIM_DIR = deep.with_name(f"{deep.name}-stop-{self.stop}")  # type: ignore[misc]
        super().__post_init__()
        self.stores = STORES / self.size
        self.native = self.native or native_root(self.size)
        self.rival_bin().mkdir(parents=True, exist_ok=True)
        for name, rival in LOCAL_RIVALS.items():
            write_executable(self.rival_bin() / name, rival.launcher())

    def rival_bin(self) -> Path:
        """The Basic Memory and MemPalace launchers for this size's stores, mounted at RIVAL_BIN_INSIDE."""
        return RIVAL_BIN / self.size

    def install(self) -> None:
        LAUNCHER.mkdir(parents=True, exist_ok=True)
        write_executable(LAUNCHER / "wcat", LAUNCHER_TEXT)
        relocated_bin(self.PREFIX, WCAT_BIN)
        arms = (*SKILL_ARMS.values(), *CORE_ARMS.values())
        for version in (WCAT_NEW_VERSION, WCAT_FIXED_VERSION, *(v for v, _ in arms)):
            if version and (wcat_tools(version)[0] / "node_modules").exists():
                relocated_bin(*wcat_tools(version))
        real = {
            "wcat": f"{r2.LAUNCHER_INSIDE}/wcat",
            "node": "/opt/node/bin/node",
            "mem0": f"{RELAY_INSIDE}/mem0",
            "ov": f"{RELAY_INSIDE}/ov",
            "qmd": f"{QMD_INSIDE}/node_modules/.bin/qmd",
            **{name: f"{RIVAL_BIN_INSIDE}/{name}" for name in LOCAL_RIVALS},
        }
        if not (PYX / "bin" / "python3").exists():
            raise PermanentError(f"no python venv at {PYX}: run `round.py tools` first (the ceiling needs it)")
        real |= {"python3": f"{PYX_INSIDE}/bin/python3", "python": f"{PYX_INSIDE}/bin/python3"}
        install_shims(self.SHIM_DIR, "/opt/wcat/node_modules/.bin", real, stop=self.stop)
        write_executable(self.SHIM_DIR / "hermes", r2.HERMES_LAUNCHER)

    def tool_sentence(self, row: Row) -> str:
        return TOOL_SENTENCE.get(row.kind) or MORE_TOOL_SENTENCE[row.kind]

    def prompt(self, row: Row, qid: str) -> str:
        template = prompt_template(self.stop == QUICK_STOP, self.prompt_variant)
        return template.format(as_of=AS_OF, tool=self.tool_sentence(row), question=self.questions[qid]["text"])

    @property
    def wcat_root(self) -> Path:
        # A stage may point wcat-b at another copy of its store (the prompt pilot: the store as shipped, 3.10.29).
        return self.wcat_store or self.stores / "wcat-b" / "store"

    def ceiling_root(self) -> Path:
        return self.stores / "ceiling" / "archive"

    def bank_root(self) -> Path:
        return self.stores / "memory-bank-src" / "curated"

    def wcat_setup(self, row: Row | None = None) -> WcatSetup:
        """A row's own binary, store and home. wcat-b (and empty-store, which borrows its models) keep the
        per-process settings every earlier stage ran with (WCATBENCH_R3_WCAT_VERSION, WCATBENCH_R3_WCAT_STORE)."""
        home = self.stores / "wcat-b" / "homes" / "wcat-b"
        # A local build is pinned under its folder name (wcat-s3pilot-<sha>...) and prints its package version, as
        # the other local rows do; a release's folder name is its version, so nothing changes for one.
        old = WcatSetup(installed_version(self.PREFIX) or WCAT_VERSION, self.PREFIX, WCAT_BIN, self.wcat_root, home)
        name = row.name if row else "wcat-b"
        if name in ("wcat-b-fixed", *CODEONLY_ROWS, *SKILL_ARMS, *CORE_ARMS):
            store = Path(WCAT_FIXED_STORE) if WCAT_FIXED_STORE else self.stores / "wcat-b-fixed" / "store"
            if name in ARM_STORES:
                store = self.stores / ARM_STORES[name] / "store"
            arm_version, arm_note = (SKILL_ARMS | CORE_ARMS).get(name, (WCAT_FIXED_VERSION, ""))
            if name in SKILL_ARMS and not arm_version:
                raise PermanentError(f"{name}: no build pinned (its WCATBENCH_R3_WCAT_*_VERSION is empty)")
            prefix, wrappers = wcat_tools(arm_version)
            fixed = WcatSetup(
                installed_version(prefix) or WCAT_FIXED_VERSION, prefix, wrappers, store, store.parent / "homes" / name
            )
            if name == "wcat-b-fixed":
                return fixed
            if name in SKILL_ARMS:
                return dataclasses.replace(fixed, note=arm_note)
            return dataclasses.replace(
                fixed,
                skill_from=str(WCAT_CODEONLY_SKILL),
                skill_verbatim=True,
                note=arm_note or "previous skill (441e251), code-only",
            )
        if name not in ("wcat-b-new", "wcat-b-newskill"):
            return old
        store = Path(WCAT_NEW_STORE) if WCAT_NEW_STORE else self.stores / "wcat-b-new" / "store"
        homes = store.parent / "homes"
        if name == "wcat-b-newskill":
            # The old binary with the new release's skill, on the new store.
            new = self.wcat_setup(self.ROW_SET["wcat-b-new"])
            skill_from = (WCAT_NEWSKILL_SOURCE or "wcat-b-new") if new.pinned else "placeholder"
            return dataclasses.replace(old, store=store, home=homes / name, skill_from=skill_from)
        prefix, wrappers = wcat_tools(WCAT_NEW_VERSION)
        # A build from main is pinned under its commit (wcat-main-<sha>, owner rule 2026-12-05) and prints its
        # package version: the row's version is what the install says it is.
        return WcatSetup(installed_version(prefix) or WCAT_NEW_VERSION, prefix, wrappers, store, homes / name)

    def wcat_database(self, row: Row | None = None) -> Path:
        return self.wcat_setup(row).database

    def wcat_prefix(self, row: Row | None = None) -> Path:
        return self.wcat_setup(row).prefix

    def wcat_mounts(self, row: Row | None = None) -> tuple[tuple[Path, str], ...]:
        setup = self.wcat_setup(row)
        return ((setup.prefix, "/opt/wcat"), (setup.bin, "/opt/wcat/node_modules/.bin"))

    def wcat_home(self, row: Row) -> Path:
        """The row's HOME template, made once before any session. wcat-b's predates the stamp and is used as built;
        a new row's is made again (the old one moved aside) when its version, store or skill source changes."""
        setup = self.wcat_setup(row)
        with WCAT_HOME_LOCK:
            stamp = setup.home.with_name(f"{setup.home.name}.made.json")
            source = self.wcat_setup(self.ROW_SET[setup.skill_from]) if setup.skill_from in self.ROW_SET else None
            folder_source = setup.skill_from not in ("", "placeholder") and source is None
            new = self.wcat_setup(self.ROW_SET["wcat-b-new"])
            stamped = "" if setup.skill_verbatim else new.version if folder_source else source.version if source else ""
            want = {
                "version": setup.version,
                "prefix": str(setup.prefix),
                "store": str(setup.store),
                "skill_from": setup.skill_from,
                "skill_from_version": stamped,
                "skill_from_sha256": r2.folder_digest(Path(setup.skill_from)) if folder_source else "",
            }
            if setup.home.exists():
                if not stamp.exists():
                    return setup.home
                made = json.loads(stamp.read_text())
                if {k: made.get(k) for k in want} == want:
                    return setup.home
                aside = setup.home.with_name(f"{setup.home.name}.old-{int(time.time())}")
                shutil.move(str(setup.home), str(aside))
                shutil.move(str(stamp), str(aside.with_name(f"{aside.name}.made.json")))
            if not setup.skill_from and not setup.pinned:
                raise PermanentError(
                    f"{row.name}: wcat {setup.version or '(no version)'} is not installed at {setup.prefix}: pin it "
                    "first"
                )
            if not setup.database.exists():
                raise PermanentError(f"{row.name}: no wcat store at {setup.store}")
            archive.copy_home(setup.store / "home", setup.home, r2.HOME_SKIP)
            if not setup.skill_from:
                relocated_bin(setup.prefix, setup.bin)
                self.install_skill(setup.home, row)
            else:
                for folder in WCAT_SKILL_FOLDERS:
                    target = setup.home / folder
                    if target.exists():
                        shutil.rmtree(target)
                    if source is not None:
                        shutil.copytree(self.wcat_home(self.ROW_SET[setup.skill_from]) / folder, target)
                    elif folder_source:
                        shutil.copytree(Path(setup.skill_from), target)
                        if not setup.skill_verbatim:
                            skill = target / "SKILL.md"
                            skill.write_text(with_version_line(skill.read_text(), stamped))
                    else:
                        target.mkdir(parents=True)
                        (target / "SKILL.md").write_text(PLACEHOLDER_SKILL)
            stamp.write_text(json.dumps(want | {"skill_sha256": self.skill_sha256(row)}, indent=1))
        return setup.home

    def skill_sha256(self, row: Row) -> str | None:
        return r2.folder_digest(self.wcat_setup(row).home / WCAT_SKILL_FOLDERS[0])

    def row_mounts(self, row: Row) -> tuple[tuple[Path, str], ...]:
        common = ((PYX, PYX_INSIDE),)
        if row.kind == "archive":
            return (*common, (self.ceiling_root(), ARCHIVE_INSIDE))
        if row.kind == "memory-bank-src":
            return (*common, (self.bank_root() / "memory-bank", BANK_INSIDE), (self.ceiling_root(), RAW_INSIDE))
        return common

    def workspace(self, row: Row, qid: str, into: Path) -> None:
        into.mkdir(parents=True)
        if row.kind == "archive":
            (into / "archive").mkdir()
        elif row.kind == "memory-bank-src":
            (into / "memory-bank").mkdir()
            (into / "raw").mkdir()
            shutil.copy2(self.bank_root() / "AGENTS.md", into / "AGENTS.md")
        elif row.kind == "key":
            (into / "memory").mkdir()
            (into / "memory" / "context.md").write_text(key_context(self.dataset, qid))

    def empty_store(self) -> Path:
        """The empty-store row's WireCat folder: wcat-b's models and engines (hard links), no database."""
        folder = self.stores / "empty-store" / "WireCat"
        if not folder.exists():
            source = self.wcat_root / "home" / ".local/share/WireCat"
            folder.mkdir(parents=True)
            for name in ("models", "engines"):
                if (source / name).exists():
                    shutil.copytree(source / name, folder / name, symlinks=True, copy_function=os.link)
        return folder

    def tools(self, row: Row, trial: Path) -> Any:
        # Every row gets the machine's GPU, as a user's machine has it (GPU ruling, lead 2026-12-05): qmd's
        # node-llama-cpp uses it through Vulkan; wcat, the bank and the ceiling hold no GPU code (checked: no
        # /dev/dri or libvulkan reference in their installs). Sessions before the ruling ran without it.
        tools = dataclasses.replace(super().tools(row, trial), devices=GPU_DEVICES, device_info=GPU_INFO)
        if row.name == "empty-store":
            # No database in it: the read-only store mount is a plain overlay of models and engines.
            tools = dataclasses.replace(tools, read_only_stores=((self.empty_store(), r2.DB_INSIDE),))
        if row.name in RUNTIME_DIR_ROWS:
            tools = dataclasses.replace(tools, runtime_dir=RUNTIME_DIR_ROWS[row.name])
        if row.kind == "qmd":
            # Overlays, like wcat's database: each session's writes (qmd's llm_cache, node-llama-cpp's lock files)
            # vanish with it, so no session sees another's query expansions.
            tools = dataclasses.replace(
                tools,
                read_only_at=(*tools.read_only_at, (QMD_PREFIX, QMD_INSIDE), r2.NODE_MOUNT),
                overlays=((qmd_session_store(self.stores), QMD_STORE_INSIDE), (QMD_MODELS, QMD_CACHE_INSIDE)),
                env=tools.env
                | {
                    "PATH": f"{r2.SHIM_INSIDE}:/opt/node/bin:/usr/local/bin:/usr/bin:/bin",
                    "XDG_CONFIG_HOME": f"{QMD_STORE_INSIDE}/home/.config",
                    "XDG_CACHE_HOME": QMD_CACHE_INSIDE,
                    "INDEX_PATH": f"{QMD_STORE_INSIDE}/index.sqlite",
                    "ORT_DISABLE_TELEMETRY": "1",
                    "HF_HUB_DISABLE_TELEMETRY": "1",
                    "NO_COLOR": "1",
                },
            )
        if row.kind in RIVAL_OF_KIND:
            rival = RIVAL_OF_KIND[row.kind]
            store = self.stores / rival.store
            tools = dataclasses.replace(
                tools,
                read_only_at=(
                    *tools.read_only_at,
                    (rival.venv, str(rival.venv)),
                    (rival.python, str(rival.python)),
                    (self.rival_bin(), RIVAL_BIN_INSIDE),
                ),
                # Overlays: the CLI's reads write its logs, WAL and locks; they vanish with the session. Only the
                # store's home and raw files: beside them lie the build's records, and coverage.json holds key values.
                overlays=(
                    *tools.overlays,
                    *((store / part, f"{rival.inside}/{part}") for part in RIVAL_STORE_PARTS),
                    *((c, str(c)) for c in rival.caches),
                ),
                env=tools.env | dict(TELEMETRY_OFF),
            )
        return tools

    def home(self, row: Row, trial: Path) -> Path:
        home = trial / "home"
        if row.kind == "wcat":
            # The row's own home (profiles, config, skill); empty-store shares wcat-b's, only the store differs.
            archive.copy_home(self.wcat_home(row), home, r2.HOME_SKIP)
        else:
            home.mkdir(parents=True)
        (home / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
        if row.skill and row.kind in ("mem0", "openviking"):
            source = r2.RIVAL_SKILLS[row.kind]
            shutil.copytree(source, home / ".agents" / "skills" / source.name)
        if row.skill and row.kind == "qmd":
            # qmd's own skill, as its package ships it (its metadata says 2.3.0 inside the 2.9.0 package).
            shutil.copytree(QMD_SKILL, home / ".agents" / "skills" / "qmd")
        if row.skill and row.kind in RIVAL_OF_KIND:
            install_rival_skills(RIVAL_OF_KIND[row.kind], home / ".agents" / "skills")
        return home

    def build(self) -> dict[str, Any]:
        """wcat-b from the native imports and the ceiling's view of the same files (memory_r3_stores)."""
        from wcatbench.pipeline import memory_r3_stores as stores_  # the builder imports this module

        if self.native is None or not (self.native / "imports.json").exists():
            raise PermanentError(f"no native export at {self.native} (imports.json missing)")
        from wcatbench.pipeline.memory_r3_rivals import full_build_target

        corpus = full_build_target(self.dataset, self.size)
        counts = link_view(self.native, self.ceiling_root())
        ceiling_record = {
            "corpus": corpus,
            "settings": {"source": "native export", "view": "hard-linked files"},
            "counts": counts,
        }
        ceiling_path = self.stores / "ceiling" / "build.json"
        ceiling_path.parent.mkdir(parents=True, exist_ok=True)
        ceiling_path.write_text(json.dumps(ceiling_record, ensure_ascii=False, indent=1))
        built = stores_.R3WcatBuild(self.wcat_root, self.PREFIX, WCAT_BIN, r2.NODE, ENGINES, MODELS).build(
            self.native, corpus, fresh=self.fresh
        )
        r2.settle(self.wcat_root / "home" / ".local/share/WireCat" / "wirecat.db")
        self.templates()
        return {"wcat": built, "ceiling": counts}

    def build_small(self) -> dict[str, Any]:
        """Build wcat-b and the ceiling in sibling `-small` folders from one unit per record kind."""
        from wcatbench.pipeline import memory_r3_stores as stores_

        if self.native is None:
            raise PermanentError("no native export for small build")
        picked, records, _ = small_slice(self.dataset, self.size)
        record_ids = {record["id"] for record in records}
        native = self.stores / "wcat-b-small" / "native"
        entries = small_native(self.native, native, record_ids)
        provenance = slice_provenance(self.dataset, self.size, native)
        wcat_root = self.stores / "wcat-b-small" / "store"
        wcat = stores_.R3WcatBuild(wcat_root, self.PREFIX, WCAT_BIN, r2.NODE, ENGINES, MODELS).build(
            native, {"corpus": provenance["corpus"], "md5": provenance["corpus_md5"]}, fresh=self.fresh
        )
        wcat |= provenance
        (wcat_root / "built.json").write_text(json.dumps(wcat, ensure_ascii=False, indent=1))
        ceiling = self.stores / "ceiling-small" / "archive"
        counts = link_view(native, ceiling)
        source = ceiling.parent / "archive.source.json"
        source.write_text(json.dumps(json.loads(source.read_text()) | provenance, ensure_ascii=False, indent=1))
        inputs = native_inputs(picked, entries)
        small_inspection(self.stores / "wcat-b-small", picked, records, wcat | provenance, inputs)
        small_inspection(self.stores / "ceiling-small", picked, records, counts | provenance, inputs)
        write_small_audits(
            self.stores / "wcat-b-small",
            self.dataset,
            self.size,
            native,
            records,
            wcat_rows(wcat_root),
            store_check(records, wcat_rows(wcat_root)),
        )
        write_small_audits(
            self.stores / "ceiling-small",
            self.dataset,
            self.size,
            native,
            records,
            [file_text(p) for p in ceiling.rglob("*") if p.is_file()],
            archive_store_check(native, ceiling, records),
            files_by_record(native, ceiling),
        )
        return {"wcat": wcat, "ceiling": counts}

    def templates(self) -> None:
        target = self.stores / "wcat-b" / "homes" / "wcat-b"
        if not target.exists():
            archive.copy_home(self.wcat_root / "home", target, r2.HOME_SKIP)
            self.install_skill(target)

    def recount(self, result: dict[str, Any], row: Row, trial: Path) -> dict[str, Any]:
        """Round 2's recount reads hermes-home-after/, which pruning removed: count from the kept transcript."""
        if not (trial / "transcript.db.gz").exists():
            # A session cached before fa50877 can still hold the journal Hermes left.
            settle_state(trial / "hermes-home-after" / "state.db")
            return super().recount(result, row, trial)
        recount_dir = tempfile.TemporaryDirectory(prefix="wcat-r3-recount-", dir="/var/tmp")  # nosec B108
        with transcript(trial) as home, recount_dir as tmp:
            staged = Path(tmp)
            (staged / "hermes-home-after").symlink_to(home)
            (staged / "out").symlink_to(trial / "out")
            return super().recount(result, row, staged)

    def session(self, row: Row, qid: str) -> dict[str, Any]:
        """A round-2 session, then the v3 counts, then the folder pruned. A cached session is returned as kept."""
        if row.kind == "idk":
            return idk_result(row, qid)
        trial = self.trial(row, qid)
        # The machine's load beside each new session's time: the pilot's wcat calls ran at load 53 on 24 cores.
        start = None if (trial / "result.json").exists() else load_average()
        result = super().session(row, qid)
        if start is not None and "load" not in result:
            result["load"] = {"start": start, "end": load_average()}
            (trial / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        if "r3" not in result and self.counter is not None:
            with transcript(trial) as home:
                result["r3"] = self.counter(row, qid, home / "state.db", result)
            result["prompt_version"] = PROMPT_VERSION
            # Round 2 checked for wcat's skill in every row; each row is checked for its own (HAR-17).
            result["own_skill"] = own_skill(row)
            result["skill_in_index"] = bool(result["own_skill"]) and result["own_skill"] in result.get(
                "skills_index", []
            )
            (trial / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        elif result["r3"].get("evidence_seen_strict_rule") != STRICT_RULE and self.counter is not None:
            # A session counted before the current strict "seen" gains only that field; its other counts stay.
            with transcript(trial) as home:
                strict = self.counter(row, qid, home / "state.db", result)["evidence_seen_strict_at"]
            result["r3"]["evidence_seen_strict_at"] = strict
            result["r3"]["evidence_seen_strict_rule"] = STRICT_RULE
            (trial / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        if (trial / "hermes-home-after").exists():
            result["pruned"] = prune(trial)
            (trial / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        return result


def load_average() -> list[float]:
    """The 1, 5 and 15 minute load averages (/proc/loadavg)."""
    return [float(x) for x in Path("/proc/loadavg").read_text().split()[:3]]


def idk_result(row: Row, qid: str) -> dict[str, Any]:
    """The trivial-idk row: the same answer to every question, no session, no calls."""
    zero = {"memory": 0, "orientation": 0, "counted": 0, "over_stop": False}
    return {
        "row": row.name,
        "question": qid,
        "answer": IDK_ANSWER,
        "outcome": "answered",
        "calls": zero,
        "r3": dict(zero),
        "seconds": 0,
        "leaks": 0,
        "finished": datetime.now().astimezone().isoformat(),
    }


def own_skill(row: Row) -> str:
    """The skill name a row ships with, as Hermes lists it (its folder name); empty for a row without one."""
    if not row.skill:
        return ""
    if row.kind == "qmd":
        return QMD_SKILL.name
    if row.kind in RIVAL_OF_KIND:
        return rival_skill_names(RIVAL_OF_KIND[row.kind])[0]
    return "wcat" if row.kind == "wcat" else r2.RIVAL_SKILLS[row.kind].name


def skill_problems(results: list[dict[str, Any]]) -> list[str]:
    """Every session of a row with a skill had that skill in Hermes' index; no row without one had wcat's."""
    out = []
    for r in results:
        row = ROWS[r["row"]]
        if row.skill and not r.get("skill_in_index"):
            out.append(f"{r['row']}/{r['question']}: its skill {own_skill(row)} is not in the Hermes skill index")
        if not row.skill and "wcat" in (r.get("skills_index") or []):
            out.append(f"{r['row']}/{r['question']}: wcat's skill is in the index of a row without it")
    return out


# Every row's python: the ceiling reads .docx and .xlsx with these (DESIGN 3, REV-7); one venv keeps rows equal.
PYX_PACKAGES = (
    "python-docx==1.2.0",
    "openpyxl==3.1.5",
    "lxml==6.2.1",
    "et-xmlfile==2.0.0",
    "typing-extensions==4.16.0",
    # A ceiling session reached for icalendar to read the .ics calendars (dev pilot, 2026-12-05).
    "icalendar==7.3.2",
    "python-dateutil==4.0.0",
    "tzdata==2026.6",
)


def build_pyx(into: Path = PYX, python: str = "/usr/bin/python3") -> dict[str, Any]:
    """A venv on the system python (the jail mounts /usr) with pinned packages; the one step with network."""
    if not (into / "bin" / "python3").exists():
        subprocess.run(["uv", "venv", "--python", python, str(into)], check=True, capture_output=True)  # noqa: S603, S607  # nosec
    subprocess.run(  # noqa: S603  # nosec B603 B607
        ["uv", "pip", "install", "--python", str(into / "bin" / "python3"), *PYX_PACKAGES],  # noqa: S607
        check=True,
        capture_output=True,
    )
    return {"venv": str(into), "packages": list(PYX_PACKAGES)}


def relocated_bin(prefix: Path, into: Path) -> Path:
    """pnpm's wrappers with the install folder written as /opt/wcat, in a folder of their own (a few KB)."""
    source = prefix / "node_modules" / ".bin"
    into.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir() if source.exists() else ():
        target = into / entry.name
        if entry.is_symlink():
            if target.is_symlink() or target.exists():
                target.unlink()
            target.symlink_to(entry.readlink())
        elif entry.is_file():
            write_executable(target, entry.read_text(errors="replace"))
    relocate_wrappers(into, prefix)
    return into

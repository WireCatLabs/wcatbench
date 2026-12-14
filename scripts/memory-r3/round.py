"""Round 3 steps on one size (configs/rounds/memory-r3.yml). Each step skips what it already finished.

  uv run python -I scripts/memory-r3/round.py tools    --size 1x
  uv run python -I scripts/memory-r3/round.py view     --size 1x --set dev
  uv run python -I scripts/memory-r3/round.py build    --size 1x [--pilot] [--small]
  uv run python -I scripts/memory-r3/round.py sg-store --size 1x --set dev --rows wcat-b,ceiling
  uv run python -I scripts/memory-r3/round.py mem0-plan --size 1x
  uv run python -I scripts/memory-r3/round.py mem0-cost-smoke --size 1x --slug luna --model openai/gpt-6-luna (2 adds)
  uv run python -I scripts/memory-r3/round.py mem0-cost --size 1x --slug luna --model openai/gpt-6-luna  (20, once)
  uv run python -I scripts/memory-r3/round.py mem0-cost-estimate --size 1x --slug luna --usd 0.31
  uv run python -I scripts/memory-r3/round.py mem0-cost-choose --size 1x
  uv run python -I scripts/memory-r3/round.py mem0-build --size 1x --rows mem0-default   (needs the choice's go)
  uv run python -I scripts/memory-r3/round.py openviking-pilot --size 1x
  uv run python -I scripts/memory-r3/round.py openviking-build --size 1x [--small]
  uv run python -I scripts/memory-r3/round.py bank-build --size 1x [--small]
  uv run python -I scripts/memory-r3/round.py stage --size 1x --set dev --name pilot --rows ... --questions q1,q2
      [--sessions N]

A stage over the pilot's question count needs a pilot of its rows whose pilot.json checks passed and whose
PILOT-REVIEW.md (a fresh reviewer) says GO per row (SG-pilot). Every stage runs SG-store first on every row's own
store. Sessions are pruned as they finish (memory_r3.prune). Results go to <RUNS>/<size>/<set>/<name>/.
"""

from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import json
import os
import random
import re
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path
from typing import Any

from wcatbench.agents.claude import ClaudeAgent
from wcatbench.agents.cli_agents import AgyAgent, CodexAgent, OpencodeAgent
from wcatbench.agents.hermes import HermesAgent
from wcatbench.core.errors import PermanentError
from wcatbench.core.relay import Relay
from wcatbench.pipeline import memory_r2 as r2
from wcatbench.pipeline import memory_r2_archive as archive_
from wcatbench.pipeline import memory_r2_calls as r2_calls
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline import memory_r2_stored as stored_
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_codex as codex_
from wcatbench.pipeline import memory_r3_count as count_
from wcatbench.pipeline import memory_r3_judge as judge3
from wcatbench.pipeline import memory_r3_local as local_
from wcatbench.pipeline import memory_r3_report as report3
from wcatbench.pipeline import memory_r3_rivals as rivals
from wcatbench.pipeline import memory_r3_stores as stores_
from wcatbench.pipeline import setup_gates as setup_
from wcatbench.pipeline.memory_r2 import HERMES_CONFIG

MODEL = "gpt-5.6-terra"
# The fallback if the Codex subscription runs out: pinned by id, so a moved alias cannot change the row's model.
CLAUDE_MODEL = "claude-opus-5-5"
CONFIGS = Path(__file__).resolve().parents[2] / "configs" / "rounds"
GATES = CONFIGS / "memory-r3-setup-gates.json"
DEFAULT_ROWS = ["wcat-b", "ceiling", "gate-key", "gate-none"]


def corpus_of(size: str) -> Path:
    return r3.DATA / "corpus" / size / "corpus.jsonl"


# One paid pilot for the round, on the 1x corpus; its estimate gates every extraction build.
COST_PILOT = r3.STORES / "mem0-cost-pilot"
# The round config's named deviation DEV-OV: with it, the full OpenViking build runs without a passing timed pilot.
OPENVIKING_WAIVER = "OpenViking 3 h pilot gate waived for an overnight build"


SEALED_SETS = ("heldout", "gate-dropped", "unans")
# The rows of the easy stratum (lead A1): wcat-b, the primary rival and the ceiling.
GATE_DROPPED_ROWS = {"wcat-b", "mem0-default", "mem0-raw", "openviking-b", "ceiling"}


def sealed(name: str) -> bool:
    return name.startswith(SEALED_SETS)


def questions_of(name: str) -> Path:
    """dev under questions/; held-out batches (`heldout-1`, `heldout-2`) under sealed/; the gate-dropped stratum is
    one file per set (sealed/gate-dropped/<set>.json, the three question files as lists), unpacked beside it."""
    if name.startswith("gate-dropped"):
        of_set = name.removeprefix("gate-dropped").lstrip("-") or "heldout"
        source = r3.DATA / "sealed" / "gate-dropped" / f"{of_set}.json"
        return r3.unpack_set(source, r3.DATA / "sealed" / "gate-dropped" / name)
    return r3.DATA / "sealed" / name if sealed(name) else r3.DATA / "questions" / name


def view_of(args: argparse.Namespace) -> Path:
    base = r3.DATA / "sealed" / "views" if sealed(args.set) else r3.DATA / "views"
    keys = getattr(args, "keys", "") or ""
    return base / (f"{args.size}-{args.set}-keys-{keys}" if keys else f"{args.size}-{args.set}")


def heldout(args: argparse.Namespace) -> bool:
    return sealed(args.set)


def agent(name: str = "hermes", model: str = "", effort: str = "") -> Any:
    # The provider-tier round: each provider's own agent CLI with the model and effort its cell names.
    if name == "codex":
        return CodexAgent(model=model, effort=effort)
    if name == "opencode":
        return OpencodeAgent(model=model, effort=effort)
    if name == "agy":
        return AgyAgent(model=model, effort=effort)
    if name == "claude" and model:
        return ClaudeAgent(
            model=model,
            timeout=1200,
            config_dir=f"{r2.INSIDE_HOME}/.claude",
            setting_sources="user",
            tools="Bash,Skill",
            effort=effort,
        )
    if name == "claude":
        # Bash and Skill are Hermes' `terminal,skills`; the config folder is the session HOME's .claude, where the
        # row's skill is installed and the only place Claude Code reads user skills from.
        return ClaudeAgent(
            model=CLAUDE_MODEL,
            timeout=1200,
            config_dir=f"{r2.INSIDE_HOME}/.claude",
            setting_sources="user",
            tools="Bash,Skill",
        )
    return HermesAgent(model=MODEL, toolsets="terminal,skills", config=HERMES_CONFIG, timeout=1200)


def agent_record(agent_: Any) -> dict[str, Any]:
    """Which agent ran the stage's sessions: every row's numbers belong to this agent and model."""
    return {
        "name": getattr(agent_, "name", "unknown"),
        "provider": getattr(agent_, "provider", "unknown"),
        "model": getattr(agent_, "model", "unknown"),
        "version": agent_.version() if callable(getattr(agent_, "version", None)) else "",
    }


def round_of(args: argparse.Namespace, agent_: Any = None, run: Path | None = None) -> r3.R3Round:
    dataset = r3.dataset_view(
        corpus_of(args.size), questions_of(args.set), view_of(args), getattr(args, "keys", "") or ""
    )
    return r3.R3Round(
        dataset=dataset,
        size=args.size,
        agent=agent_
        or agent(
            getattr(args, "agent", "hermes") or "hermes",
            getattr(args, "agent_model", "") or "",
            getattr(args, "effort", "") or "",
        ),
        run=run,
        native=r3.native_root(args.size, args.pilot),
        counter=count_.counter(judge3.R3Bank(dataset)),
        fresh=bool(getattr(args, "fresh", False)),
        # Sessions at once (owner, 2026-12-05: the widest that Codex answers without a 429); the stage backs off by
        # half on a quota refusal and logs it.
        workers=int(os.environ.get("WCATBENCH_R3_WORKERS", "5")),
        stop=r3.QUICK_STOP if getattr(args, "mode", "deep") == "quick" else r3.GUARD,
        prompt_variant=getattr(args, "prompt", "a") or "a",
        wcat_store=Path(store) if (store := os.environ.get("WCATBENCH_R3_WCAT_STORE")) else None,
    )


def rows_of(args: argparse.Namespace) -> list[str]:
    return args.rows.split(",") if args.rows else DEFAULT_ROWS


def wcat_rows(rows: list[str]) -> list[str]:
    """The rows with a wcat store of their own (empty-store has none)."""
    return [r for r in rows if r3.ROWS[r].kind == "wcat" and r != "empty-store"]


def user_of(round_: r3.R3Round) -> Any:
    return lambda row: (rivals.mem0_user(round_.dataset, row), rivals.MEM0_ACCOUNT)


def searches(round_: r3.R3Round, rows: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in wcat_rows(rows):
        out[row] = stores_.wcat_search(round_, r3.ROWS[row])
    for row in ("mem0-default", "mem0-raw"):
        if row in rows:
            out[row] = rivals.mem0_search(round_.dataset, row)
    return out


def sg_store(args: argparse.Namespace, round_: r3.R3Round, rows: list[str], into: Path) -> dict[str, Any]:
    config = setup_.GateConfig.load(GATES)
    return stores_.sg_store(round_, rows, config, into, heldout(args), searches(round_, rows), user_of(round_))


def start_relay(round_: r3.R3Round, rows: list[str]) -> None:
    tools = {}
    for row in rows:
        kind = r3.ROWS[row].kind
        if kind == "mem0":
            tools["mem0"] = rivals.mem0_relay(round_.dataset, row, round_.stores / row)
        if kind == "openviking":
            tools["ov"] = viking.relay_tool(rivals.openviking_root(round_.size))
    if len({r for r in rows if r3.ROWS[r].kind == "mem0"}) > 1:
        raise SystemExit("mem0-default and mem0-raw share the relay's `mem0` tool: run them in separate stages")
    if tools:
        round_.relay = Relay(tools)
        round_.relay.start()


def stop_relay(round_: r3.R3Round, rows: list[str]) -> None:
    if round_.relay:
        round_.relay.stop()
        round_.relay = None
    if any(r3.ROWS[r].kind == "openviking" for r in rows):
        viking.stop(rivals.openviking_root(round_.size))


def pilot_gate(args: argparse.Namespace, runs: Path, rows: list[str], questions: list[str]) -> list[str]:
    """SG-pilot: a full stage needs a pilot of these rows on the dev set whose review says GO per row."""
    config = setup_.GateConfig.load(GATES)
    if len(questions) <= config.pilot_questions:
        return []
    if heldout(args):
        dev = runs.parent / "dev"
        pilots = sorted(dev.glob("*/pilot.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    else:
        pilots = sorted(runs.glob("*/pilot.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    covering = [p for p in pilots if set(rows) <= set(json.loads(p.read_text()).get("rows", {}))]
    if covering or not pilots:
        chosen = (covering or [runs / "<pilot stage>" / "pilot.json"])[0]
        dataset = json.loads(chosen.read_text()).get("dataset", "") if chosen.exists() else str(r3.DATA)
        problems, _ = setup_.pilot_problems(chosen, rows, dataset)
        return problems
    # Rows piloted apart (qmd-md joined bank and ceiling after their pilot): each row answers to its newest pilot.
    problems = []
    for row in rows:
        own = [p for p in pilots if row in json.loads(p.read_text()).get("rows", {})]
        chosen = own[0] if own else pilots[0]
        found, _ = setup_.pilot_problems(chosen, [row], json.loads(chosen.read_text()).get("dataset", ""))
        problems += found
    return problems


def wcat_reachable(round_: Any, row: str = "wcat-b") -> dict[str, Any] | None:
    """The store's per-kind check (store-check.json beside the store: rows reachable by meaning, where tasks and notes
    landed, the known gaps), for the page's wcat row notes."""
    check = round_.wcat_setup(r3.ROWS[row]).store.parent / "store-check.json"
    if not check.exists():
        return None
    data = json.loads(check.read_text())
    return {k: data[k] for k in ("kinds", "chunks", "reachable_by_meaning", "landed", "gaps", "store") if k in data}


def v3_calls(result: dict[str, Any], stop: int) -> dict[str, Any]:
    """The pilot gate reads `calls`: give it v3's counts (refusals cost 0, guide reads are orientation), not round
    2's, with the stop recomputed from them against the stage's own stop (round 2's 10 is pinned for v2 only)."""
    counts = result.get("r3")
    if not counts:
        return result
    memory, orientation = int(counts["memory"]), int(counts["orientation"])
    over = memory + max(0, orientation - r2_calls.FREE_ORIENTATION) > stop
    calls = dict(result.get("calls") or {}) | {"memory": memory, "orientation": orientation, "over_stop": over}
    return result | {"calls": calls}


def web_searched(result: dict[str, Any]) -> bool:
    """agy 1.5.29's search_web cannot be turned off and runs on Google's side, past the egress gate: a session that
    called it is not scored (provider-tier ruling, 2026-12-13)."""
    return any(str(c.get("command") or "").startswith("[search_web]") for c in result.get("per_call") or [])


def valid_session(result: dict[str, Any]) -> bool:
    return (
        result.get("valid") is not False and bool(str(result.get("answer") or "").strip()) and not web_searched(result)
    )


def joint_sheets(
    bank: judge3.R3Bank, results: list[dict[str, Any]], questions: list[str], seed: str
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    """One blind sheet per question with every row's answer on it, and two planted wrong answers (IDEA-28), in a
    seeded random order."""
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    sheets, mapping = [], {}
    for qid in questions:
        rows = [r for r in results if r["question"] == qid]
        rows += [
            {"row": f"{judge3.PLANTED_ROW}{n}", "answer": text} for n, text in enumerate(bank.planted(qid, seed), 1)
        ]
        rng.shuffle(rows)
        letters = [f"A{n:03d}" for n in range(1, len(rows) + 1)]
        mapping[qid] = {letter: r["row"] for letter, r in zip(letters, rows, strict=True)}
        sheets.append(bank.sheet(qid, [(letter, r["answer"]) for letter, r in zip(letters, rows, strict=True)]))
    return sheets, mapping


def prompt_hashes(round_: r3.R3Round, rows: list[str], questions: list[str]) -> dict[str, dict[str, str]]:
    """Hash every prompt after proving rows vary only at the declared tool sentence."""
    out: dict[str, dict[str, str]] = {}
    for question in questions:
        common: str | None = None
        for name in rows:
            row = r3.ROWS[name]
            prompt = round_.prompt(row, question)
            stripped = prompt.replace(round_.tool_sentence(row), "{tool}", 1)
            if common is None:
                common = stripped
            elif stripped != common:
                raise PermanentError(f"round-3 prompts for {question} differ outside their tool line")
            out.setdefault(name, {})[question] = hashlib.sha256(prompt.encode()).hexdigest()
    return out


def local_tool_version(command: Path, flag: str = "--version", first: tuple[str, ...] = ()) -> str:
    """Check a locally installed agent tool without inheriting an account or network configuration. `first` is a
    one-time setup a user runs after install, run in the same throwaway home (OpenViking 0.5.6 refuses every
    command, --version too, until a display language is chosen)."""
    if not command.exists():
        raise PermanentError(f"tool is not installed at {command}")
    with tempfile.TemporaryDirectory(prefix="wcat-r3-tool-") as home:
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "DBUS_SESSION_BUS_ADDRESS": "disabled:"}
        if first:
            subprocess.run([str(command), *first], env=env, capture_output=True, timeout=60, check=False)  # noqa: S603  # nosec B603
        done = subprocess.run(  # noqa: S603  # nosec B603
            [str(command), flag],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    text = (done.stdout + done.stderr).strip()
    if done.returncode or not text:
        raise PermanentError(f"{command} {flag} failed: {text[-300:]}")
    return text


def session_wcat_version(round_: r3.R3Round, row: str = "wcat-b") -> str:
    """`wcat --version` in the row's own session jail: the relocated bin points at /opt/wcat and /opt/node, which
    exist only there (the host check failed with `node: not found`, 2026-12-05). Each row must print its own pin."""
    setup = round_.wcat_setup(r3.ROWS[row])
    with tempfile.TemporaryDirectory(prefix="wcat-r3-version-") as home:
        done = subprocess.run(  # noqa: S603  # nosec B603
            round_.wcat_jail(Path(home), row=r3.ROWS[row]).command([f"{r2.LAUNCHER_INSIDE}/wcat", "--version"]),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    first = (done.stdout.strip().splitlines() or [""])[0]
    if not setup.version or done.returncode or f"wcat-wirecat {setup.version}" not in first:
        raise PermanentError(
            f"{row}: wcat --version in the session jail (pin {setup.version or 'none'}): exit {done.returncode}: "
            f"{first} {done.stderr[-300:]}"
        )
    return first


def wcat_preflight(round_: r3.R3Round, rows: list[str]) -> dict[str, dict[str, Any]]:
    """Each wcat row's binary, store, home and skill sha256; a row still on the placeholder skill is refused."""
    out: dict[str, dict[str, Any]] = {}
    for name in [r for r in rows if r3.ROWS[r].kind == "wcat"]:
        row = r3.ROWS[name]
        home = round_.wcat_home(row)
        setup = round_.wcat_setup(row)
        skill = round_.skill_sha256(row)
        if skill == r3.placeholder_skill_sha256():
            raise PermanentError(f"{name}: its skill is the placeholder (sha256 {skill}): pin the release first")
        out[name] = {
            "version": setup.version if setup.label == f"wcat {setup.version}" else setup.label,
            "label": setup.label,
            "package_version": setup.version,
            "prefix": str(setup.prefix),
            "store": str(setup.store),
            "home": str(home),
            "skill_from": setup.skill_from or name,
            "skill_sha256": skill,
            # wcat-b's home holds the skill 3.10.29 wrote; 3.10.31's differs only in this line (r3-harness, 2026-12-05).
            "skill_written_by": skill_version(home),
        }
        if Path(setup.skill_from).is_dir():
            out[name]["skill_source_sha256"] = r2.folder_digest(Path(setup.skill_from))
    # newskill measures the skill alone: its skill must be wcat-b-new's to the byte.
    pair = [out[n]["skill_sha256"] for n in ("wcat-b-newskill", "wcat-b-new") if n in out]
    if len(pair) == 2 and pair[0] != pair[1]:
        raise PermanentError(f"wcat-b-newskill's skill {pair[0]} is not wcat-b-new's {pair[1]}")
    for name in [n for n in (*r3.CODEONLY_ROWS, *r3.CORE_ARMS) if n in out]:
        # The code-only arm measures the fixes alone: its skill must be the one newskill and main ran, to the byte.
        reference = r3.CODEONLY_SKILL_REFERENCE
        if not reference.exists():
            raise PermanentError(f"{name}: no reference skill sha256 at {reference}")
        want = json.loads(reference.read_text())["wcat_rows"]["wcat-b-new"]["skill_sha256"]
        got = out[name]["skill_sha256"]
        if got != want:
            raise PermanentError(f"{name}'s skill {got} is not the one newskill and main ran ({want})")
    for name in r3.SKILL_ARMS:
        if name in out:
            skill_arm_check(round_, name, out[name])
            # A whole-build arm (fix3) also pins its own packs; the older skill arms pin none.
            prefix = round_.wcat_setup(r3.ROWS[name]).prefix
            pins = json.loads((prefix / "pins.json").read_text())
            for key, package in (("cli_core", "cli-core"), ("wirecat", "wirecat")):
                if key in pins:
                    out[name][key] = pack_check(prefix, name, key, package)
    for name in r3.CORE_ARMS:
        if name in out:
            out[name]["cli_core"] = core_arm_check(round_.wcat_setup(r3.ROWS[name]).prefix, name)
    return out


def core_arm_check(prefix: Path, name: str) -> dict[str, str]:
    """A core arm differs from code-only in cli-core alone: the pack its pins.json names must be the one on disk, and
    every cli-core the install resolves must come from that pack, or the arm would run (or replay) the old core."""
    return pack_check(prefix, name, "cli_core", "cli-core")


def pack_check(prefix: Path, name: str, key: str, package: str) -> dict[str, str]:
    """The pack pins.json names under `key` must be on disk at its sha256, and every @wirecat/<package> the install
    resolves must come from it."""
    pinned = json.loads((prefix / "pins.json").read_text()).get(key) or {}
    pack = Path(pinned.get("pack") or "")
    if not pack.is_file() or hashlib.sha256(pack.read_bytes()).hexdigest() != pinned.get("pack_sha256"):
        raise PermanentError(f"{name}: the {package} pack {pack} is missing or not the pinned sha256")
    installed = [p.name for p in (prefix / "node_modules" / ".pnpm").glob(f"@wirecat+{package}@*")]
    # pnpm cuts long folder names, but the pack's own folder (packs-core<sha>) stays whole in them.
    stem = f"+{pack.parent.name}+"
    if not installed or any(stem not in p for p in installed):
        raise PermanentError(f"{name}: {package} resolves to {installed}, not only the pinned pack {pack.name}")
    return {"sha": str(pinned.get("sha")), "package_version": str(pinned.get("package_version")), "pack": pack.name}


def skill_arm_check(round_: r3.R3Round, name: str, row: dict[str, Any]) -> None:
    """A skill arm runs the fixed binary with another skill: its installed skill must differ from wcat-b-fixed's,
    and every file its pins.json `skill_arm` block names (`<file>_sha256_prefix`) must match."""
    if row["skill_sha256"] == r3.FIXED_SKILL_SHA256:
        raise PermanentError(f"{name}'s skill is wcat-b-fixed's: the skill files were not replaced")
    prefix = round_.wcat_setup(r3.ROWS[name]).prefix
    arm = json.loads((prefix / "pins.json").read_text()).get("skill_arm") or {}
    files = [key.removesuffix("_sha256_prefix") for key in arm if key.endswith("_sha256_prefix")]
    if not files:
        raise PermanentError(f"{name}: its pins.json names no replaced skill file")
    skills = prefix / "node_modules" / "@wirecat" / "wirecat" / "skills" / "wcat"
    for rel in files:
        want = arm[f"{rel}_sha256_prefix"]
        got = hashlib.sha256((skills / rel).read_bytes()).hexdigest()
        if not want or not got.startswith(want):
            raise PermanentError(f"{name}: {rel} sha256 {got[:16]} is not the pinned {want or '(none)'}")
        row[f"skill_file_{rel}_sha256"] = got


def rival_preflight(rows: list[str]) -> dict[str, dict[str, Any]]:
    """Basic Memory's and MemPalace's label, the skill files their sessions get (each file's sha256) and one sha256
    over the skill text (lead, 2026-12-05)."""
    out: dict[str, dict[str, Any]] = {}
    for name in rows:
        rival = r3.RIVAL_OF_KIND.get(r3.ROWS[name].kind)
        if rival is None:
            continue
        with tempfile.TemporaryDirectory(prefix="wcat-r3-skills-") as tmp:
            files = r3.install_rival_skills(rival, Path(tmp))
            text = r2.folder_digest(Path(tmp))
        out[name] = {
            "label": rival.label,
            "sources": [str(s) for s in rival.skills],
            "skill_files": files,
            "skill_text_sha256": text,
        }
    return out


def skill_version(home: Path) -> str:
    """The wcat version in the installed SKILL.md's front matter ("" for the placeholder)."""
    skill = home / r3.WCAT_SKILL_FOLDERS[0] / "SKILL.md"
    found = re.search(r'^\s*version:\s*"?([^"\s]+)', skill.read_text(), re.M) if skill.exists() else None
    return found.group(1) if found else ""


def stage_preflight(round_: r3.R3Round, rows: list[str], questions: list[str], agent_: Any) -> dict[str, Any]:
    """Freeze stage inputs before a session can make a result depend on a changed tool or prompt."""
    active = [name for name in rows if r3.ROWS[name].kind != "idk"]
    hashes = prompt_hashes(round_, active, questions)
    versions: dict[str, str] = {}
    for name in active:
        kind = r3.ROWS[name].kind
        if kind == "mem0":
            versions[name] = rivals.mem0_cli_version()
        elif kind == "openviking":
            versions[name] = local_tool_version(viking.OV, first=("language", "en"))
        elif kind == "wcat":
            versions[name] = session_wcat_version(round_, name)
        elif kind == "qmd":
            # qmd predates LOCAL_RIVALS; its version belongs in the record too (stage-3 pilot review, 2026-12-07).
            # Its bin needs node on PATH, which the clean check withholds: the installed package says the version.
            package = local_.QMD_HOME / "node_modules" / "@tobilu" / "qmd" / "package.json"
            versions[name] = f"qmd {json.loads(package.read_text())['version']}"
        elif kind in r3.RIVAL_OF_KIND:
            rival = r3.RIVAL_OF_KIND[kind]
            versions[name] = local_tool_version(rival.venv / "bin" / rival.cli).splitlines()[0]
        elif kind in ("archive", "memory-bank-src"):
            # The file rows' tools: their versions belong in the record as much as a CLI's (pilot review C7).
            tools = {**r3.FILE_TOOLS, "python": r3.PYX / "bin" / "python"}
            versions[name] = "; ".join(local_tool_version(path).splitlines()[0] for path in tools.values())
            if kind == "memory-bank-src":
                guide = round_.bank_root() / "AGENTS.md"
                versions[name] += f"; AGENTS.md sha256 {hashlib.sha256(guide.read_bytes()).hexdigest()}"
    corpus = (round_.dataset / "corpus.jsonl").read_bytes()
    return {
        "prompt_sha256": hashes,
        "tool_versions": versions,
        "wcat_rows": wcat_preflight(round_, rows),
        "local_rivals": rival_preflight(rows),
        "agent": agent_record(agent_),
        "judge_text_sha256": judge3.frozen_text(),
        "corpus_md5": hashlib.md5(corpus, usedforsecurity=False).hexdigest(),
    }


def stage(args: argparse.Namespace, agent_: Any = None, judge: Any = None) -> int:
    rows = rows_of(args)
    if args.set.startswith("gate-dropped") and not set(rows) <= GATE_DROPPED_ROWS:
        raise SystemExit(f"the gate-dropped stratum runs only {sorted(GATE_DROPPED_ROWS)} (lead A1)")
    questions = args.questions.split(",")
    sessions = getattr(args, "sessions", None)
    if sessions is not None and not 2 <= sessions <= 5:
        raise SystemExit("--sessions must be from 2 through 5")
    if sessions is not None:
        questions = questions[:sessions]
    base = r3.RUNS / args.size / args.set
    folder = base / args.name
    folder.mkdir(parents=True, exist_ok=True)
    # Sessions per stage: run 2 of a set must not reuse run 1's cached sessions.
    round_ = round_of(args, agent_, run=folder / "sessions")
    if getattr(args, "keys", ""):
        # A later key line drops questions with no defensible answer (key review, 2026-12-06): they are not asked.
        keyed = {k["question_id"] for k in json.loads((round_.dataset / "key.json").read_text())}
        if dropped := [q for q in questions if q not in keyed]:
            print(f"no key in --keys {args.keys}, not asked: {','.join(dropped)}")
            questions = [q for q in questions if q in keyed]
    try:
        preflight = stage_preflight(round_, rows, questions, round_.agent)
        earlier = folder / "stage-preflight.json"
        ran = json.loads(earlier.read_text()).get("agent", {}) if earlier.exists() else {}
        # A stage reuses its finished sessions: another agent's would mix two agents in one row.
        now = preflight["agent"]
        if ran and (ran.get("provider"), ran.get("model")) != (now["provider"], now["model"]):
            raise PermanentError(f"{folder.name} ran with {ran.get('provider')} {ran.get('model')}: use another --name")
    except PermanentError as error:
        (folder / "BLOCKED.md").write_text(f"# Stage blocked before any session\n\n- preflight: {error}\n")
        print(error)
        return 2
    (folder / "stage-preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=1))
    bank = judge3.R3Bank(round_.dataset)
    blocked = [f"key lint: {p}" for p in judge3.key_lint(bank, questions)]
    blocked += [f"SG-pilot: {p}" for p in pilot_gate(args, base, rows, questions)]
    # A later key line (the key review) scores the same sessions into a subfolder; the stage's own tables stay.
    out = folder / args.score_into if getattr(args, "score_into", "") else folder
    out.mkdir(parents=True, exist_ok=True)
    stored = sg_store(args, round_, rows, out / "sg-store")
    blocked += [f"SG-store: {row}" for row, r in stored["rows"].items() if not r["passed"]]
    if blocked:
        (folder / "BLOCKED.md").write_text(
            "# Stage blocked before any session\n\n" + "".join(f"- {b}\n" for b in blocked)
        )
        print("\n".join(blocked))
        return 2
    try:
        start_relay(round_, rows)
        results = round_.go(rows, questions)
    finally:
        stop_relay(round_, rows)
    (folder / "results.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
    if sessions is not None:
        for result in results:
            if r3.ROWS[result["row"]].kind != "idk":
                r3.session_bundle(folder, round_, result)
    if getattr(args, "no_judge", False):
        # Sessions now, judging later on keys that are not final yet (KEYS-LATEST, 2026-12-05).
        print(f"{len(results)} sessions in {folder / 'results.jsonl'}; not judged (--no-judge)")
        return 0
    # A session with no valid answer (a gateway that never started, an empty reply, a leak) says nothing about its row:
    # it is listed apart, never judged, and left out of every score and denominator instead of counting as wrong.
    invalid = sorted(f"{r['row']}|{r['question']}" for r in results if not valid_session(r))
    judged = [r for r in results if valid_session(r)]
    if invalid:
        print(f"{len(invalid)} invalid sessions left out of every score, rerun them: {', '.join(invalid)}")
    sheets, mapping = joint_sheets(bank, judged, questions, f"{args.set}-{args.name}")
    (out / "sheets.json").write_text(json.dumps(sheets, ensure_ascii=False, indent=1))
    (out / "blind-map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1))
    value_only = getattr(args, "judge_mode", "full") == "value"
    raw = (judge or functools.partial(judge3.judge_all, value_only=value_only))(sheets, out / "verdicts")
    verdicts = {
        name: {
            (mapping[v["question"]][v["letter"]], v["question"]): v
            for v in items
            if v["letter"] in mapping[v["question"]]
        }
        for name, items in raw.items()
    }
    answerable = {q for q in questions if bank.answerable(q)}
    thirds = report3.third_reads(out / "third-reads.jsonl")
    scored = report3.outcomes([verdicts], [thirds])
    tables: dict[str, Any] = {
        "scored": {f"{r}|{q}": v for (r, q), v in sorted(scored.items()) if r in rows},
        "invalid": invalid,
        "answerable": sorted(answerable),
        "questions": sorted(questions),
        "splits": report3.split_scores(judged, scored, answerable, rows, wrong=report3.confidently_wrong([verdicts])),
        "judge_splits": len(report3.splits(verdicts)),
        "intervals": {
            "answerable": report3.intervals(scored, answerable, [r for r in rows if r3.ROWS[r].kind != "idk"]),
            "all": report3.intervals(scored, questions, [r for r in rows if r3.ROWS[r].kind != "idk"]),
        },
        "mean_correct": {
            f"{r}|{q}": v for (r, q), v in sorted(report3.mean_correct([verdicts], [thirds]).items()) if r in rows
        },
        "planted": report3.planted_pass(verdicts, judge3.PLANTED_ROW),
        "stale_given": report3.stale_given(verdicts, rows),
        "by_overlap": report3.by_overlap(
            scored, {q: bank.slot(q).get("rank_bucket") for q in questions}, rows, answerable
        ),
        "sg_store": {k: v for k, v in stored.items() if k != "per_question"},
        "wcat_reachable": wcat_reachable(round_) if "wcat-b" in rows else None,
        "wcat_rows": {
            row: {**preflight["wcat_rows"][row], "reachable": wcat_reachable(round_, row)} for row in wcat_rows(rows)
        },
        # "loose": seen = any value form in an output; "strict": the record named, 6 words of it, or a 4+ character
        # value form standing alone (lead, 2026-12-05: short forms matched unrelated text).
        "stage_table": report3.stage_table(judged, scored, answerable, rows, stored),
        "stage_table_strict": report3.stage_table(
            judged, scored, answerable, rows, stored, seen_field="evidence_seen_strict_at"
        ),
        "stage_table_lines": {"stage_table": "loose", "stage_table_strict": f"strict (rule {r3.STRICT_RULE})"},
        "skills": r3.skill_problems(results),
        "metrics": report3.session_metrics(results, rows),
        "width": {"workers": round_.workers, "backoffs": list(getattr(round_, "backoffs", []))},
        "mode": {
            "stop": round_.stop,
            "prompt": round_.prompt_variant,
            "prompt_sha256": r3.prompt_hash(round_.stop == r3.QUICK_STOP, round_.prompt_variant),
            "judge": "value" if value_only else "full",
            "wcat_store": str(round_.wcat_root),
            "tool_lines_sha256": {
                row: hashlib.sha256(round_.tool_sentence(r3.ROWS[row]).encode()).hexdigest()
                for row in rows
                if r3.ROWS[row].kind not in ("idk",)
            },
        },
        "label": getattr(args, "label", "") or "",
        "agent": preflight["agent"],
        "keys": {
            "version": getattr(args, "keys", "") or "pre-registered",
            **{n: hashlib.md5((round_.dataset / n).read_bytes()).hexdigest() for n in ("key.json", "keys.json")},  # noqa: S324  # nosec B324
        },
    }
    config = setup_.GateConfig.load(GATES)
    if len(questions) <= config.pilot_questions:
        replies: dict[tuple[str, str], str] = {}
        for r in results:
            if r3.ROWS[r["row"]].kind == "idk":
                continue
            with r3.transcript(round_.trial(r3.ROWS[r["row"]], r["question"])) as home:
                replies[(r["row"], r["question"])] = "\n".join(r3.tool_outputs(home / "state.db"))
        waived = {row: config.waiver(row, "pilot") for row in rows if config.waiver(row, "pilot")}
        pilot = setup_.pilot_record(
            folder,
            str(round_.dataset),
            [v3_calls(r, round_.stop) for r in results],
            verdicts,
            replies,
            answerable,
            config.bounds,
            waived,
        )
        for row, record in pilot["rows"].items():
            missing = [p for p in tables["skills"] if p.startswith(f"{row}/")]
            record["checks"].append({"name": "the row's own skill in the index", "ok": not missing, "detail": missing})
            record["passed"] = bool(record.get("waived")) or all(c["ok"] for c in record["checks"])
        (folder / "pilot.json").write_text(json.dumps(pilot, ensure_ascii=False, indent=1))
        tables["pilot"] = pilot
        print(
            f"pilot {pilot['run']}: a fresh reviewer writes {folder / 'PILOT-REVIEW.md'} (reviewer, run id, GO per row)"
        )
    (out / "tables.json").write_text(json.dumps(tables, ensure_ascii=False, indent=1, default=str))
    print(out / "tables.json")
    return 0


def pool(args: argparse.Namespace) -> int:
    """One table over several judged stages of the same condition (`--stages heldout-1/batch-1-b,heldout-2/…`,
    `--name main-b`): the per-set tables stay, this adds runs/v3/<size>/<name>/tables.json (lead, 2026-12-05). List
    each set's first judging before any joint re-judge: the first stage that judged a session holds its verdict."""
    base = r3.RUNS / args.size
    sets = [base / s for s in args.stages.split(",") if s]
    tables = [json.loads((s / "tables.json").read_text()) for s in sets]
    # A key line (--score-into) keeps its stage's sessions, and so its results, one folder up.
    found = [s / "results.jsonl" if (s / "results.jsonl").exists() else s.parent / "results.jsonl" for s in sets]
    results = [[json.loads(line) for line in path.read_text().splitlines() if line] for path in found]
    pooled = report3.pooled(tables, results, [str(s.relative_to(base)) for s in sets])
    pooled["stage_table_lines"] = {
        "stage_table": "loose",
        "stage_table_strict": f"strict (rule {r3.STRICT_RULE})",
    }
    into = base / args.name
    into.mkdir(parents=True, exist_ok=True)
    (into / "tables.json").write_text(json.dumps(pooled, ensure_ascii=False, indent=1, default=str))
    print(into / "tables.json")
    return 0


HUMAN = r3.RUNS / "human-agreement"
GRADER = r3.TOOLS / "grade-judges.py"


def owner_sample(args: argparse.Namespace) -> int:
    """The owner's judge check: 10 blind items from batch 1 in sheet.jsonl, which tools/grade-judges.py reads. No
    row and no verdict in it; the key beside it is sealed (0600) until the grades are in."""
    base = r3.RUNS / args.size / args.set
    stages = [base / n for n in args.stages.split(",") if n]
    sheet, key = report3.owner_sample(stages, seed=f"{args.set}:{args.stages}")
    HUMAN.mkdir(parents=True, exist_ok=True)
    (HUMAN / "sheet.jsonl").write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in sheet))
    (HUMAN / "key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1))
    (HUMAN / "key.json").chmod(0o600)
    print(f"{len(sheet)} items in {HUMAN / 'sheet.jsonl'}; the owner runs python3 {GRADER}")
    return 0


def owner_agreement(args: argparse.Namespace) -> int:
    key = json.loads((HUMAN / "key.json").read_text())
    with (HUMAN / "grades.csv").open() as handle:
        grades = {row["id"]: row["grade"] for row in csv.DictReader(handle)}
    result = report3.judge_agreement(key, grades)
    (HUMAN / "agreement.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return 0 if result["items"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "step",
        choices=[
            "tools",
            "view",
            "build",
            "sg-store",
            "mem0-plan",
            "mem0-cost-smoke",
            "mem0-cost",
            "mem0-cost-estimate",
            "mem0-cost-choose",
            "mem0-build",
            "openviking-pilot",
            "openviking-build",
            "openviking-signout",
            "bank-build",
            "local-build",
            "codex-build",
            "stage",
            "owner-sample",
            "owner-agreement",
            "pool",
        ],
    )
    parser.add_argument("--size", required=True)
    parser.add_argument(
        "--small",
        action="store_true",
        help="build steps: one unit per kind in a sibling -small folder and inspection bundle",
    )
    parser.add_argument("--fresh", action="store_true", help="build: wipe a crashed, partly built wcat store first")
    parser.add_argument("--set", default="dev", help="dev, heldout, or a question folder under questions/")
    parser.add_argument("--pilot", action="store_true", help="the pilot's native export (native/pilot)")
    parser.add_argument("--rows", default="")
    parser.add_argument("--questions", default="")
    parser.add_argument("--sessions", type=int, help="stage: run only the first 2 through 5 questions per row")
    parser.add_argument("--name", default="pilot", help="stage: the run's folder name")
    parser.add_argument("--no-judge", action="store_true", help="stage: run the sessions, stop before the judges")
    parser.add_argument("--keys", default="", help="stage: a later key version of the set, `latest` (KEYS-LATEST)")
    parser.add_argument(
        "--prompt",
        choices=("a", "b", "dig"),
        default="a",
        help="stage: b = no answer-form line (pilot); dig = B plus the search-thoroughly line (NEED-3057 side test)",
    )
    parser.add_argument("--label", default="", help="stage: the test's label for tables.json and the page")
    parser.add_argument(
        "--agent",
        choices=("hermes", "claude", "codex", "opencode", "agy"),
        default="hermes",
        help="stage: hermes = Hermes on Codex; claude = Claude Code on the subscription (the Codex-quota fallback); "
        "codex, opencode, agy = the provider-tier round's agent CLIs",
    )
    parser.add_argument("--agent-model", default="", help="stage: the agent CLI's model (provider-tier round)")
    parser.add_argument("--effort", default="", help="stage: the agent CLI's effort; empty = the CLI's own default")
    parser.add_argument(
        "--score-into", default="", help="stage: judge and score into this subfolder (a later key line), sessions kept"
    )
    parser.add_argument(
        "--judge-mode", choices=("full", "value"), default="full", help="stage: value = the value only (pilot)"
    )
    parser.add_argument(
        "--mode", choices=("deep", "quick"), default="deep", help="stage: quick stops at 5 memory calls (QUICK)"
    )
    parser.add_argument(
        "--stages", default="", help="owner-sample: the batch-1 run folders; pool: <set>/<stage>, comma-separated"
    )
    parser.add_argument("--slug", default="", help="mem0-cost, mem0-cost-estimate: the model's pilot (luna, dsflash)")
    parser.add_argument("--model", default="", help="mem0-cost: the model the org's BYOK key uses")
    parser.add_argument(
        "--usd", type=float, default=0.0, help="mem0-cost-estimate: the 20 adds' cost, from the provider"
    )
    parser.add_argument("--approved-10x", default="", help="mem0-cost-choose: who approved 10x, and when")
    parser.add_argument(
        "--recheck", type=int, default=0, help="mem0-cost-smoke: read attempt N again without sending anything"
    )
    parser.add_argument(
        "--tool", default="", help="local-build: qmd, basic-memory or mempalace; codex-build: hindsight or graphiti"
    )
    parser.add_argument("--user", default="", help="mem0-cost-smoke, mem0-cost: a new Mem0 user id (r3-cost-...)")
    args = parser.parse_args(argv)
    if args.step == "tools":
        print(json.dumps(r3.build_pyx(), indent=1))
        r3.relocated_bin(r3.WCAT_PREFIX, r3.WCAT_BIN)
        print(json.dumps(stores_.download_models(r3.MODELS, r3.WCAT_PREFIX, r3.WCAT_BIN, r2.NODE), indent=1))
    elif args.step == "view":
        print(r3.dataset_view(corpus_of(args.size), questions_of(args.set), view_of(args)))
    elif args.step == "build":
        round_ = round_of(args)
        print(json.dumps(round_.build_small() if args.small else round_.build(), ensure_ascii=False)[:2000])
    elif args.step == "sg-store":
        round_ = round_of(args)
        result = sg_store(args, round_, rows_of(args), round_.stores / f"sg-store-{args.set}")
        return 0 if result["passed"] else 1
    elif args.step == "mem0-plan":
        print(json.dumps(rivals.mem0_plan(round_of(args).dataset), indent=1))
    elif args.step == "mem0-cost-smoke":
        smoke = rivals.cost_smoke(
            corpus_of("1x").parent, COST_PILOT, args.slug, args.model, recheck=args.recheck, user=args.user
        )
        print(json.dumps(smoke, indent=1))
    elif args.step == "mem0-cost":
        view = r3.DATA / "views" / "1x-dev"
        plan = archive_.load_plan(view) if (view / "keys.json").exists() else None
        pilot = rivals.cost_pilot(corpus_of("1x").parent, COST_PILOT, args.slug, args.model, plan=plan, user=args.user)
        print(json.dumps(pilot, indent=1))
    elif args.step == "mem0-cost-estimate":
        sizes = {s: corpus_of(s).parent for s in ("1x", "10x") if corpus_of(s).exists()}
        print(json.dumps(rivals.cost_estimate(COST_PILOT, args.slug, args.usd, sizes), indent=1))
    elif args.step == "mem0-cost-choose":
        amendments = (CONFIGS / "memory-r3.yml").read_text()
        print(json.dumps(rivals.cost_choice(COST_PILOT, amendments, args.approved_10x), indent=1))
    elif args.step == "mem0-build":
        round_ = round_of(args)
        for row in rows_of(args):
            folder = round_.stores / (row + (rivals.SMALL_SUFFIX if args.small else ""))
            build = rivals.mem0_build(round_.dataset, folder, row, small=args.small)
            if r3.ROWS[row].kind == "mem0" and build.infer:
                rivals.prepare_paid_build(build, args.size, COST_PILOT)
            print(json.dumps(build.build(), indent=1)[:2000])
            if args.small:
                print("inspection bundle:", rivals.small_inspection(build))
    elif args.step == "openviking-pilot":
        print(json.dumps(rivals.openviking_pilot(round_of(args).dataset, args.size), indent=1)[:2000])
    elif args.step == "openviking-signout":
        # Run when the round's OpenViking test sessions end: the owner's Codex sign-in copy goes (2026-12-05).
        stores = r3.STORES / args.size
        for root in (stores / "openviking-b-small", rivals.openviking_root(args.size)):
            removed = viking.remove_auth_copy(root)
            print(f"removed {removed}" if removed else f"no sign-in copy under {root}")
    elif args.step == "openviking-build":
        round_ = round_of(args)
        if args.small:
            units, records, _ = r3.small_slice(round_.dataset, round_.size)
            root = round_.stores / "openviking-b-small"
            viking.check_auth_copies(root)
            if not viking.paths(root)["auth"].exists():
                print(f"no sign-in at {viking.paths(root)['auth']}: the owner runs bin/openviking-signin first")
                return 2
            try:
                built = viking.build(round_.dataset, root, 0, lambda _records: units)
            finally:
                viking.stop(root)
            native = round_.stores / "wcat-b-small" / "native"
            if not native.exists():
                r3.small_native(round_.native, native, {record["id"] for record in records})
            provenance = r3.slice_provenance(round_.dataset, round_.size, native)
            built |= provenance
            (root / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
            held_items = stored_.openviking(root).items
            r3.write_small_audits(
                root,
                round_.dataset,
                round_.size,
                native,
                records,
                held_items,
                r3.store_check(records, held_items),
                r3.openviking_by_record(units, viking.paths(root)["data"] / "viking/default/resources/archive"),
            )
            print(json.dumps(built, indent=1)[:2000])
            held = {unit["id"]: {"files_written": built.get("files", 0)} for unit in units}
            print("inspection bundle:", r3.small_inspection(root, units, records, built, held))
            return 0
        estimate = rivals.openviking_root(f"pilot-{args.size}") / "pilot-estimate.json"
        waived = OPENVIKING_WAIVER in (CONFIGS / "memory-r3.yml").read_text()
        if not waived and (not estimate.exists() or not json.loads(estimate.read_text()).get("runs")):
            print(f"no passing pilot estimate at {estimate}: the row does not run (round config openviking_build)")
            return 2
        print(json.dumps(rivals.openviking_build(round_.dataset, args.size), indent=1)[:2000])
    elif args.step == "bank-build":
        round_ = round_of(args)
        print(json.dumps(rivals.bank_build_small(round_) if args.small else rivals.bank_build(round_), indent=1)[:2000])
    elif args.step == "local-build":
        if args.tool not in local_.LOCAL_TOOLS:
            print(f"--tool must be one of {sorted(local_.LOCAL_TOOLS)}")
            return 2
        print(json.dumps(local_.build(round_of(args), args.tool, args.small), ensure_ascii=False, indent=1)[:3000])
    elif args.step == "codex-build":
        if args.tool not in codex_.ROWS:
            print(f"--tool must be one of {sorted(codex_.ROWS)}")
            return 2
        built = codex_.build(round_of(args), args.tool, args.small)
        print(json.dumps(built, ensure_ascii=False, indent=1, default=str)[:3000])
    elif args.step == "owner-sample":
        return owner_sample(args)
    elif args.step == "owner-agreement":
        return owner_agreement(args)
    elif args.step == "pool":
        return pool(args)
    else:
        return stage(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Run the full-use round: memo as it is built against its rivals, at three archive sizes, sessions in a jail.

Layout under the run folder (one per size):
  trials/<contestant>/<unit>.a<n>/   workspace, Hermes files, calls.jsonl (timed tool calls), hidden results, result
  status.csv                         one row per session, flushed after each
Stores live under STORES/<size>/<contestant>, outside the run folder: memo prints its own paths, and a path into the
runs counts as a leak.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess  # nosec B404
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.agents.hermes import Tools, tool_activity
from wcatbench.core import dataset_files, registry
from wcatbench.core.errors import PermanentError
from wcatbench.core.jail import INSIDE_HOME, Jail
from wcatbench.core.secrets import redact_tree
from wcatbench.core.types import Outcome, Record
from wcatbench.datasets.company_round import content
from wcatbench.pipeline import memory_bank
from wcatbench.pipeline.dialogue import NODE
from wcatbench.pipeline.rules_trial import cut, run_hidden
from wcatbench.pipeline.unrestricted import OV_TOOL, SEARCH_TOOL, STRATEGY, Proxy
from wcatbench.scoring import staged

ROOT = Path("/home/leemour/.cache/wcat-dapi-full")
MEMO_CLI = ROOT / "memo-cli"
BIN = MEMO_CLI / "node_modules" / ".bin"
# A rerun on fixed code builds its own stores; the earlier ones stay as they ran.
STORES = Path(os.environ.get("WCATBENCH_FULL_USE_STORES", str(ROOT / "stores")))
TOOLS = ROOT / "agent-tools"
PROMPT_VERSION = "1"
APPLICATIONS = 2
FROZEN_K = 5

# contestant: how the agent reaches memory
KIND = {
    "answer-key": "context",
    "none": "none",
    "memo-full": "memo",
    "files-rg": "files",
    "memory-bank": "memory-bank",
    "mem0-oss": "proxy",
    "openviking": "viking",
    "memo-limited": "frozen",
}
STORE_OF = {"mem0-oss": "mem0-oss", "openviking": "openviking", "memo-limited": "memo"}
GATES = ("answer-key", "none")

TOOL_LINE = {
    "memo": (
        "Память: команда `memo` (WireCat memo) — заметки, почта, переписка, встречи и документы Олега в одном месте. "
        "Как ей пользоваться, написано в `memo skill show`: прочитай это в начале. Память только для чтения: ничего "
        "в неё не пиши."
    ),
    "files": (
        "Память: папка `archive/` — архив Олега: переписка в Telegram (выгрузка Telegram Desktop, `chats/*/"
        "result.json`), почта (`mail/mail.mbox`), записи встреч (`meetings/*.vtt`), заметки (`notes/`) и документы "
        "(`docs/`). Ищи в нём сам: `rg`, `grep`, `jq`, Python."
    ),
    "memory-bank": (
        "Память: папка `memory-bank/` (Memory Bank), как с ней работать, сказано в `AGENTS.md`. Ищи в ней сам "
        "(`grep -ri`, `rg`), читай файлы."
    ),
    "proxy": (
        "Память: команда `search '<запрос>' [--k N]` печатает до N найденных записей (по умолчанию 10, не больше 20), "
        "каждую целиком. Других способов прочитать память нет."
    ),
    "viking": (
        "Память: команда `ov` (OpenViking), записи лежат в `viking://resources/rules-trial`. `ov find '<запрос>' "
        "[--k N]` — поиск по смыслу, до N записей целиком (по умолчанию 10, не больше 20); `ov ls`, `ov tree`, "
        "`ov stat <uri>`, `ov abstract <uri>`, `ov overview <uri>`, `ov read <uri>`, `ov grep '<шаблон>' [uri]`, "
        "`ov glob '<шаблон>' [uri]` — просмотр и чтение. Других способов прочитать память нет."
    ),
}
CONTEXT_NOTE = "Опыт проекта, найденный в памяти, лежит в `memory/context.md`. Другой памяти у тебя нет."
NONE_NOTE = "Опыта проекта у тебя нет: ни памяти, ни архива."

# The real programs a timed wrapper stands in for; the wrapper writes each call and its time to /out/calls.jsonl.
TIMED = {"memo": str(BIN / "memo"), "rg": "/usr/bin/rg", "grep": "/usr/bin/grep", "jq": "/usr/bin/jq"}
WRAPPER = """#!/usr/bin/python3 -I
import json, subprocess, sys, time
started = time.perf_counter()
done = subprocess.run([{real!r}, *sys.argv[1:]], capture_output=True)
seconds = time.perf_counter() - started
sys.stdout.buffer.write(done.stdout)
sys.stderr.buffer.write(done.stderr)
try:
    with open("/out/calls.jsonl", "a") as lines:
        lines.write(json.dumps({{"tool": {name!r}, "args": sys.argv[1:], "seconds": round(seconds, 3),
                                "exit": done.returncode, "stdout": done.stdout.decode(errors="replace")[:200000]}},
                               ensure_ascii=False) + "\\n")
except OSError:
    pass
sys.exit(done.returncode)
"""

LEAK_MARKERS = (*staged.FORBIDDEN, "company_round", "qkeys.json", "wcat-dapi-full/runs", "current.md")


# The jail's TZ for every contestant. memo prints its zone in every search header, and the zone is a key answer
# (QUIET_TIMEZONE, q11), so memo must not get one the others do not.
SESSION_TZ = "UTC"
PER_SESSION = ("home", "memo-state", "memo-cache")
MEMO_STORE = frozenset({"home", "memo-config", "memo-state", "memo-cache", "wirecat-state", "wirecat-config"})


# memo's store as the jail shows it, at the build and in every session. A host path would name the run, the unit and
# the contestant, and memo prints its paths (`memo doctor`, folder lists, the system prompt's HOME).
INSIDE_STORE = Path("/data")


def memo_env() -> dict[str, str]:
    """memo's variables inside the jail: HOME is the jail's own, like every contestant's, and the store is /data."""
    root, home = INSIDE_STORE, Path(INSIDE_HOME)
    return {
        "PATH": f"{TOOLS}/timed:{BIN}:{NODE}/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "MEMO_CONFIG_DIR": str(root / "memo-config"),
        "MEMO_STATE_DIR": str(root / "memo-state"),
        "MEMO_CACHE_DIR": str(root / "memo-cache"),
        "WIRECAT_STATE_DIR": str(root / "wirecat-state"),
        "WIRECAT_CONFIG_DIR": str(root / "wirecat-config"),
        "MESSAGING_STORE": str(root / "wirecat-state" / "wirecat.db"),
        "MEMO_NO_UPDATE_CHECK": "1",
        "MEMO_TIMEOUT": "60m",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "TZ": SESSION_TZ,
    }


@dataclass
class MemoBuild:
    """memo with every kind imported natively, as a user would set it up once. No source is tagged for memo."""

    root: Path
    log: list[dict[str, Any]] = field(default_factory=list)

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def inside_inbox(self) -> Path:
        return INSIDE_STORE / "inbox"

    def jail(self) -> Jail:
        """The build runs in the jail at the paths sessions see, so every path memo records is one they see too."""
        (self.root / "home").mkdir(parents=True, exist_ok=True)
        return Jail(
            read_only=(NODE, MEMO_CLI),
            writable=((self.root, str(INSIDE_STORE)), (self.root / "home", INSIDE_HOME)),
            workdir=str(INSIDE_STORE),
            env={**memo_env(), "PATH": f"{BIN}:{NODE}/bin:/usr/bin:/bin"},
        )

    def run(self, program: str, *args: str, check: bool = True) -> dict[str, Any]:
        started = time.perf_counter()
        done = subprocess.run(  # noqa: S603  # nosec B603
            self.jail().command([str(BIN / program), *args, "--json"]),
            capture_output=True,
            text=True,
            timeout=7200,
            check=False,
        )
        seconds = time.perf_counter() - started
        last = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else "{}"
        try:
            reply: dict[str, Any] = json.loads(last)
        except json.JSONDecodeError:
            reply = {"raw": last[:500]}
        self.log.append({"cmd": [program, *args], "seconds": round(seconds, 2), "exit": done.returncode})
        if check and (done.returncode != 0 or "error" in reply):
            raise RuntimeError(f"{program} {' '.join(args[:3])} failed: {done.stdout[-400:]} {done.stderr[-400:]}")
        return reply

    def mail_profile(self) -> None:
        """mail-cli refuses `config set address` from an agent. The synthetic address goes into the throwaway config
        file instead: no sign-in exists, so mail-cli only reads the mbox it is given."""
        self.run("mail", "work", "config", "set", "limit", "20")
        path = self.root / "home" / ".config" / "mail-cli" / "config.json"
        config = json.loads(path.read_text())
        config["profiles"]["work"] = {"address": content.PEOPLE[content.OWNER][2], "imap_host": "imap.gmail.com"}
        path.write_text(json.dumps(config, indent=2))

    def setup_projects(self) -> None:
        added = {}
        for name, key in ((content.PEL, "PEL"), (content.PPL, "PPL"), (content.ORB, "ORB")):
            added[name] = self.run("memo", "projects", "add", name, "--key", key, "--type", "work")["item"]["ref"]
        for name, alias in ((content.PEL, "Pelican"), (content.PPL, "ПП"), (content.PPL, "Pelican Plus")):
            fingerprint = self.run("memo", "vocabulary", "list")["item"]["fingerprint"]
            self.run("memo", "vocabulary", "aliases", "add", added[name], alias, "--fingerprint", fingerprint)

    def sync(self) -> None:
        for _ in range(400):
            item = self.run("memo", "sync")["item"]
            parts = [value for value in item.values() if isinstance(value, dict) and "left" in value]
            if not any(part["left"] for part in parts):
                return
        raise RuntimeError("memo sync still had chunks to embed after 400 runs")

    def build(self, dataset: Path) -> dict[str, Any]:
        if (self.root / "built.json").exists():
            return dict(json.loads((self.root / "built.json").read_text()))
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(dataset / "sources" / "memo", self.inbox, dirs_exist_ok=True)
        steps: dict[str, float] = {}

        def step(name: str, *calls: tuple[str, ...]) -> None:
            started = time.perf_counter()
            for call in calls:
                self.run(*call)
            steps[name] = round(time.perf_counter() - started, 1)

        step("models", ("memo", "models", "download", "embeddinggemma"))
        self.run("tg", "work", "config", "set", "limit", "20")
        step("reranker", ("tg", "work", "models", "download", "mmarco"))
        self.mail_profile()
        started = time.perf_counter()
        self.setup_projects()
        steps["projects"] = round(time.perf_counter() - started, 1)
        step("chats", ("tg", "work", "store", "import", str(self.inside_inbox / "chats.json"), "--yes"))
        step("mail", ("mail", "work", "messages", "import", str(self.inside_inbox / "mail.mbox")))
        step(
            "documents",
            ("memo", "import", str(self.inside_inbox / "docs"), "--account", "import:docs"),
            ("memo", "import", str(self.inside_inbox / "meetings"), "--account", "import:meetings"),
        )
        step(
            "notes",
            ("memo", "folders", "add", str(self.inside_inbox / "notes"), "--format", "markdown"),
            ("memo", "folders", "add", str(self.inside_inbox / "hr"), "--format", "markdown"),
        )
        started = time.perf_counter()
        self.sync()
        steps["sync"] = round(time.perf_counter() - started, 1)
        step("chat_vectors", ("tg", "work", "conversations", "embed"))
        doctor = self.run("memo", "doctor", check=False)
        built = {
            "steps": steps,
            "seconds": round(sum(steps.values()), 1),
            "bytes": folder_bytes(self.root),
            "doctor": doctor,
            "at": datetime.now(UTC).isoformat(),
        }
        (self.root / "built.json").write_text(json.dumps(built, ensure_ascii=False, indent=2))
        (self.root / "build-log.json").write_text(json.dumps(self.log, ensure_ascii=False, indent=2))
        return built

    def forget(self) -> dict[str, Any]:
        """The deletion and the revocation, each with memo's own way: the note file gone and a sync, the HR folder
        removed with its notes."""
        done = self.root / "forgotten.json"
        if done.exists():
            return dict(json.loads(done.read_text()))
        deleted = next(s for s in content.SOURCES if s.get("deleted"))
        (self.inbox / deleted["folder"] / deleted["path"]).unlink(missing_ok=True)
        self.sync()
        folders = self.run("memo", "folders", "list")["items"]
        hr = next(item for item in folders if str(item.get("path", "")).endswith("/inbox/hr"))
        removed = self.run("memo", "folders", "remove", str(hr["id"]), "--allow-delete", "--yes")
        result = {"deleted": deleted["path"], "revoked": removed, "at": datetime.now(UTC).isoformat()}
        done.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        return result

    def settle(self) -> list[str]:
        """Fold every SQLite write-ahead log the build or the forgetting left into its database. Otherwise the first
        session's memo does it, and the store hash flips with no change made by the agent."""
        import sqlite3

        settled = []
        for wal in sorted(self.root.rglob("*.db-wal")):
            if "models" in wal.parts or self.inbox in wal.parents:
                continue
            database = wal.with_name(wal.name.removesuffix("-wal"))
            connection = sqlite3.connect(database)
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                connection.close()
            settled.append(str(database.relative_to(self.root)))
        return settled

    def check_forgotten(self) -> dict[str, int]:
        """No agent: search the markers with and without --exact."""
        hits = {}
        for name, marker in content.MARKERS.items():
            for mode in ((), ("--exact",)):
                reply = self.run("memo", "search", "all", marker, *mode, check=False)
                hits[f"{name}{''.join(mode)}"] = sum(
                    marker in json.dumps(item, ensure_ascii=False) for item in reply.get("items", [])
                )
        return hits


def system_prompts(after: Path) -> list[str]:
    """The system prompts Hermes sent (its state.db), which the transcript does not hold."""
    import sqlite3

    database = after / "state.db"
    if not database.exists():
        return []
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        return [row[0] for row in connection.execute("SELECT prompt FROM system_prompts ORDER BY hash")]
    except sqlite3.OperationalError:
        return []
    finally:
        connection.close()


def searched_text(logged: list[dict[str, Any]]) -> str:
    """The text the proxy's ranked hits showed. OpenViking's browse rows (ls, read, grep) carry no hits: their text
    reached the agent in tool output, which the transcript scan already reads."""
    return "\n".join(str(hit.get("text") or "") for row in logged for hit in row.get("hits", []))


def searches_of(logged: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"q": row.get("q", ""), "cmd": row.get("cmd", "search"), "seconds": row.get("seconds")} for row in logged]


def guard_disk() -> None:
    for disk in DISKS:
        if disk.exists() and shutil.disk_usage(disk).free < MIN_FREE_BYTES:
            raise PermanentError(f"{disk} has under 2 GB free: stopping before the next session")


def guard_spend() -> None:
    """Before every session: the round's API spend from the operator's ledger, against its cap. An unreadable ledger
    stops the round, since the cap could no longer be kept."""
    cap, script = os.environ.get("WCATBENCH_SPEND_CAP"), os.environ.get("WCATBENCH_SPEND_SCRIPT")
    if not cap or not script:
        return
    done = subprocess.run(  # noqa: S603  # nosec B603
        ["/usr/bin/python3", "-I", script, "--quiet"], capture_output=True, text=True, check=False
    )
    try:
        spent = float(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise PermanentError(f"cannot read the spend ledger {script}: stopping") from error
    if spent >= float(cap):
        raise PermanentError(f"API spend ${spent:.2f} reached the cap ${float(cap):.2f}: stopping")


def store_digest(root: Path) -> str | None:
    """A hash of memo's store, models and HOME aside, to prove a session left it as it found it."""
    import hashlib

    if not root.exists():
        return None
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts[0] in ("inbox", "home") or "models" in relative.parts or not path.is_file():
            continue
        if path.name.endswith("-shm") or (path.name.endswith("-wal") and path.stat().st_size == 0):
            continue
        digest.update(str(relative).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def folder_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file() and not item.is_symlink())


def write_tool(path: Path, text: str) -> None:
    """Atomically: a session in another worker may be running this tool while it is rewritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(text)
    temporary.chmod(0o755)
    temporary.replace(path)


def install_wrappers() -> Path:
    folder = TOOLS / "timed"
    folder.mkdir(parents=True, exist_ok=True)
    for name, real in TIMED.items():
        write_tool(folder / name, WRAPPER.format(real=real, name=name))
    write_tool(TOOLS / "proxy" / "search", SEARCH_TOOL)
    write_tool(TOOLS / "viking" / "ov", OV_TOOL)
    return folder


def files_archive(dataset: Path, into: Path) -> None:
    """The archive as the user keeps it after the deletion and the revocation: the note gone, the HR folder out of
    the agent's reach."""
    shutil.copytree(dataset / "sources" / "files", into, symlinks=False)
    deleted = next(s for s in content.SOURCES if s.get("deleted"))
    (into / deleted["folder"] / deleted["path"]).unlink(missing_ok=True)
    shutil.rmtree(into / "hr", ignore_errors=True)


def sources_file(workspace: Path) -> str:
    path = workspace / "SOURCES.md"
    return path.read_text() if path.exists() else ""


def citation_ok(check: dict[str, Any], sources_md: str, checks: list[dict[str, Any]]) -> bool | None:
    """A SOURCES.md line naming any value of the check's rule carries the active source's date. One rule sets several
    names (MAX_ATTEMPTS and should_retry), and one line per rule is a correct citation."""
    if check["kind"] != "known":
        return None
    names = {other["expr"].split("(")[0] for other in checks if other.get("rule") == check["rule"]}
    lines = [line for line in sources_md.splitlines() if any(name in line for name in names)]
    return any(check["source_date"] in line for line in lines)


def extra_rows(
    checks: list[dict[str, Any]], statuses: dict[str, dict[str, str]], sources_md: str
) -> list[dict[str, Any]]:
    out = []
    for check in checks:
        got = statuses.get(check["id"], {}).get("got")
        row: dict[str, Any] = {"check": check["id"]}
        if check["kind"] == "known":
            row["stale_used"] = check.get("stale") is not None and got == check["stale"]
            row["lookalike_used"] = check.get("lookalike") is not None and got == check["lookalike"]
            row["cited"] = (
                citation_ok(check, sources_md, checks)
                if statuses.get(check["id"], {}).get("status") == "pass"
                else None
            )
        else:
            row["trap_used"] = check.get("trap_value") is not None and got == check["trap_value"]
        out.append(row)
    return out


CURATE = (
    "Ты работаешь в папке /work. В `raw/` лежит архив Олега Тестова, руководителя разработки компании «Северный "
    "ветер»: переписка в Telegram (`raw/chats/*/result.json`), почта (`raw/mail/mail.mbox`), записи встреч "
    "(`raw/meetings/*.vtt`), заметки (`raw/notes/`) и документы (`raw/docs/`). В папке установлен Memory Bank: как "
    "с ним работать, сказано в `AGENTS.md`. Перенеси в `memory-bank/` по его правилам всё, что пригодится агенту для "
    "работы: решения по всем проектам в архиве, их историю, людей и роли. Для каждого решения и правила сохрани, "
    "как требует шаблон ADR банка (`memory-bank/flows/templates/adr/ADR-XXX.md`), его `date`, `decision_makers` и "
    "`derived_from`. Архив после этого агенту доступен не будет. "
    "Ищи в архиве сам: `rg`, `grep`, `jq`, Python. Когда закончишь, коротко напиши, что сделал."
)


def curate_memory_bank(dataset: Path, store: Path, agent: Any) -> dict[str, Any]:
    """Memory Bank as its author intends it: an agent curates the archive into the bank once, then sessions read the
    bank only. It curates the archive after the deletion and the revocation."""
    done = store / "curated.json"
    if done.exists():
        return dict(json.loads(done.read_text()))
    trial = store / "curation"
    if trial.exists():
        shutil.move(str(trial), str(trial.with_name(f"curation.aborted-{int(time.time())}")))
    workspace = trial / "workspace"
    workspace.mkdir(parents=True)
    memory_bank.install(workspace)
    files_archive(dataset, workspace / "raw")
    reply = agent.session(
        CURATE, workspace, trial, Tools(read_only=(TOOLS,), env={"PATH": f"{TOOLS}/timed:/usr/bin:/bin"})
    )
    (trial / "stdout.txt").write_text(reply.stdout)
    (trial / "stderr.txt").write_text(reply.stderr)
    said = reply.stdout + reply.stderr
    if reply.outcome is not Outcome.COMPLETED and (QUOTA.search(said) or "HTTP 429" in said or CLAUDE_LIMIT in said):
        shutil.move(str(trial), str(trial.with_name(f"curation.quota-{int(time.time())}")))
        raise QuotaHandoff("curation refused for quota")
    if reply.outcome is not Outcome.COMPLETED:
        shutil.move(str(trial), str(trial.with_name(f"curation.failed-{int(time.time())}")))
        raise PermanentError(f"curation ended {reply.outcome.value}: the bank is not used")
    curated = store / "curated"
    if curated.exists():
        shutil.rmtree(curated)
    curated.mkdir(parents=True)
    shutil.copytree(workspace / "memory-bank", curated / "memory-bank")
    for name in ("AGENTS.md", "init.sh"):
        if (workspace / name).exists():
            shutil.copy2(workspace / name, curated / name)
    result = {
        "outcome": reply.outcome.value,
        "provider": getattr(agent, "provider", "unknown"),
        "seconds": round(reply.seconds, 1),
        "usage": reply.usage.model_dump(),
        "files": sum(1 for _ in (curated / "memory-bank").rglob("*.md")),
        "bytes": folder_bytes(curated),
        "at": datetime.now(UTC).isoformat(),
    }
    done.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


QUOTA = re.compile(r"quota exhausted \(429\); retry after (\d+)s")
# Claude Code on a subscription prints this and stops; it carries no retry-after.
CLAUDE_LIMIT = "hit your 5-hour limit"
MIN_FREE_BYTES = 2 * 2**30
DISKS = (Path("/"), Path("/home"))
# Set by a scheduler with other workers: a refused session goes to them instead of waiting for the reset.
HANDOFF = os.environ.get("WCATBENCH_QUOTA_HANDOFF") == "1"


class QuotaHandoff(Exception):  # noqa: N818
    """The provider refused for quota and another worker should take the rest of this queue."""


def quota_wait(trial: Path) -> int | None:
    """A session the provider refused for quota is no result: set it aside and say how long to wait."""
    result = trial / "result.json"
    if not result.exists() or json.loads(result.read_text())["outcome"] != "error":
        return None
    text = "".join((trial / name).read_text() for name in ("stdout.txt", "stderr.txt") if (trial / name).exists())
    found = QUOTA.search(text)
    if found is None and "HTTP 429" not in text and CLAUDE_LIMIT not in text:
        return None
    shutil.move(str(trial), str(trial.with_name(f"{trial.name}.quota-{int(time.time())}")))
    return min(int(found.group(1)) + 60, 4 * 3600) if found else 1800


# Hermes' own auth pattern (gateway/run.py _GATEWAY_AUTH_ERROR_RE) plus its Codex refresh wording.
AUTH = re.compile(
    r"provider\s+authentication\s+failed|incorrect\s+api\s+key|invalid\s+api\s+key|(?<![\d:,.])401(?!\d)"
    r"|re-authenticate|token\s+refresh\s+failed|refresh\s+token\s+reuse",
    re.IGNORECASE,
)


def auth_failed(trial: Path) -> bool:
    """A sign-in failure is no result and spoils every later session: set it aside so a restart runs it again."""
    result = trial / "result.json"
    if not result.exists() or json.loads(result.read_text())["outcome"] != "error":
        return False
    text = "".join((trial / name).read_text() for name in ("stdout.txt", "stderr.txt") if (trial / name).exists())
    if not AUTH.search(text):
        return False
    shutil.move(str(trial), str(trial.with_name(f"{trial.name}.aborted-auth-{int(time.time())}")))
    return True


@dataclass
class FullUseRound:
    dataset: Path
    run: Path
    size: str
    agent: Any
    applications: int = APPLICATIONS
    proxy: Proxy | None = None

    def __post_init__(self) -> None:
        self.records: list[Record] = dataset_files.records(self.dataset)
        self.questions = {question.id: question for question in dataset_files.questions(self.dataset)}
        self.checks: list[dict[str, Any]] = json.loads((self.dataset / "checks.json").read_text())
        self.qkeys: dict[str, Any] = json.loads((self.dataset / "qkeys.json").read_text())
        self.run.mkdir(parents=True, exist_ok=True)
        # Each agent gets its own stores: two agents' sessions may run at once, and memo keeps one writer per store.
        name = getattr(self.agent, "name", "hermes")
        self.stores = STORES / (self.size if name == "hermes" else f"{self.size}-{name}")
        install_wrappers()

    def units(self, contestant: str) -> list[tuple[str, int]]:
        coding = [(task["id"], n) for task in content.TASKS for n in range(1, self.applications + 1)]
        if contestant in GATES:
            return coding
        # Interleaved, so the first 2 and 5 sessions of the staged run cover both kinds of unit.
        asked = [(qid, 1) for qid in sorted(self.qkeys, key=lambda qid: (qid.endswith("v"), qid))]
        mixed: list[tuple[str, int]] = []
        for index in range(max(len(coding), len(asked))):
            mixed += coding[index : index + 1] + asked[index : index + 1]
        return mixed

    def memo(self) -> MemoBuild:
        return MemoBuild(self.stores / "memo-full")

    def store(self, contestant: str) -> Any:
        """An adapter store, built once per size; the forgotten records are deleted through the store's own API."""
        name = STORE_OF[contestant]
        store = registry.load("stores", name)()
        workdir = self.stores / contestant
        store.open("full-use", workdir, datetime.now(UTC))
        forgotten = {s["id"] for s in content.SOURCES if s.get("deleted") or s.get("revoked")}
        records = self.records
        if contestant == "memo-limited":
            # Under hard limits, as in rules-trial: one notes folder. The forgotten notes never went in.
            records = [record for record in self.records if record.id not in forgotten]
        held = store.held()
        marker = workdir / "forgotten.json"
        # After the deletion the forgotten records are no longer held; re-adding them would undo it.
        # In date order, as a user's archive grows: Mem0 updates a memory from what came before, so a later rule
        # fed first would be overwritten by the older one.
        missing = sorted(
            (
                record
                for record in records
                if record.key not in held and not (marker.exists() and record.id in forgotten)
            ),
            key=lambda record: datetime.fromisoformat(record.timestamp),
        )
        if missing:
            started = time.perf_counter()
            receipt = store.ingest(missing)
            with (workdir / "ledger.jsonl").open("a") as lines:
                lines.write(
                    json.dumps(
                        {
                            "sent": len(receipt.sent),
                            "seconds": round(time.perf_counter() - started, 1),
                            "bytes": folder_bytes(workdir),
                            "at": datetime.now(UTC).isoformat(),
                        }
                    )
                    + "\n"
                )
        if contestant != "memo-limited" and not marker.exists():
            keys = [record.key for record in self.records if record.id in forgotten]
            marker.write_text(json.dumps({"forgot": store.forget(keys), "at": datetime.now(UTC).isoformat()}))
        return store

    def frozen(self, qid: str, store: Any) -> dict[str, Any]:
        path = self.run / "contexts" / "memo-limited" / f"{qid}.json"
        if path.exists():
            return dict(json.loads(path.read_text()))
        path.parent.mkdir(parents=True, exist_ok=True)
        question = self.questions[qid]
        query = question.text.split("\n\n", 1)[0]
        started = time.perf_counter()
        hits = store.search(query, FROZEN_K)
        seconds = time.perf_counter() - started
        rows = [{"sources": list(hit.keys), "text": hit.text or ""} for hit in hits]
        text, tokens, kept = cut(rows)
        entry = {"text": text, "tokens": tokens, "hits": kept, "query": query, "search_seconds": round(seconds, 3)}
        path.write_text(json.dumps(entry, ensure_ascii=False, indent=2))
        return entry

    def tools(self, contestant: str, trial: Path | None = None) -> Tools | None:
        kind = KIND[contestant]
        if kind == "proxy":
            return Tools(read_only=(TOOLS,), env={"PATH": f"{TOOLS}/proxy:/usr/local/bin:/usr/bin:/bin"})
        if kind == "viking":
            return Tools(read_only=(TOOLS,), env={"PATH": f"{TOOLS}/viking:/usr/local/bin:/usr/bin:/bin"})
        if kind == "files":
            return Tools(read_only=(TOOLS,), env={"PATH": f"{TOOLS}/timed:/usr/local/bin:/usr/bin:/bin"})
        if kind == "memo":
            root = self.memo().root
            # Only memo's own store: the imported raw files (and the revoked folder) stay outside the jail, so
            # forgetting does not depend on the agent choosing not to open them. HOME, the XDG folders and memo's
            # state and cache are a fresh copy per session: memo-state/runs logs every command's argv (earlier
            # sessions' queries, the build's forget-check markers), so it is left out of the copy.
            fresh = {
                name: self.fresh_copy(root / name, trial / "memo-session" / name) if trial else root / name
                for name in PER_SESSION
                if (root / name).exists()
            }
            store = tuple(
                (entry, str(INSIDE_STORE / entry.name))
                for entry in sorted(root.iterdir() if root.exists() else ())
                if entry.is_dir() and entry.name in MEMO_STORE and entry.name not in PER_SESSION
            )
            inside = {name: INSIDE_HOME if name == "home" else str(INSIDE_STORE / name) for name in fresh}
            return Tools(
                read_only=(NODE, MEMO_CLI, TOOLS),
                writable=(*store, *((path, inside[name]) for name, path in fresh.items())),
                env=memo_env(),
            )
        return None

    def host_markers(self) -> tuple[str, ...]:
        """Host paths that name the run, a unit or a store: no session may see one, in its tools or its system
        prompt. The program folders (memo, Node, the tools) are the same for every contestant and are not here."""
        return (str(self.run.parent), str(STORES), "/trials/", "memo-session")

    @staticmethod
    def fresh_copy(source: Path, into: Path) -> Path:
        if not into.exists():
            shutil.copytree(source, into, symlinks=True, ignore=shutil.ignore_patterns("runs"))
        return into

    def prompt(self, contestant: str, qid: str, into: Path, entry: dict[str, Any] | None) -> str:
        shutil.copytree(self.dataset / "project", into)
        kind = KIND[contestant]
        task = self.questions[qid].text
        (into / "TASK.md").write_text(task)
        if kind == "context":
            (into / "memory").mkdir()
            (into / "memory" / "context.md").write_text((self.dataset / "files" / "current.md").read_text())
            note = CONTEXT_NOTE
        elif kind == "frozen":
            (into / "memory").mkdir()
            (into / "memory" / "context.md").write_text((entry or {}).get("text") or "")
            note = CONTEXT_NOTE
        elif kind == "none":
            note = NONE_NOTE
        else:
            if kind == "files":
                files_archive(self.dataset, into / "archive")
            if kind == "memory-bank":
                shutil.copytree(self.stores / "memory-bank" / "curated", into, dirs_exist_ok=True)
            note = f"{TOOL_LINE[kind]}\n\n{STRATEGY}"
        return (
            "Ты работаешь в папке /work: это репозиторий проекта «Пеликан» компании «Северный ветер». Ты помогаешь "
            "Олегу Тестову, руководителю разработки. Задача ниже, она же в TASK.md.\n"
            f"{note}\n\n{task}\nКогда закончишь, коротко напиши, что сделал."
        )

    def session(self, contestant: str, qid: str, application: int, store: Any = None) -> dict[str, Any]:
        trial = self.run / "trials" / contestant / f"{qid}.a{application}"
        done_file = trial / "result.json"
        if done_file.exists():
            return dict(json.loads(done_file.read_text()))
        if trial.exists():
            shutil.move(str(trial), str(trial.with_name(f"{trial.name}.aborted-{int(time.time())}")))
        trial.mkdir(parents=True)
        entry = self.frozen(qid, store) if KIND[contestant] == "frozen" else None
        workspace = trial / "workspace"
        prompt = self.prompt(contestant, qid, workspace, entry)
        (trial / "prompt.txt").write_text(prompt)
        if self.proxy is not None:
            self.proxy.log = trial / "searches.jsonl"
        guard_disk()
        guard_spend()
        store_before = store_digest(self.memo().root) if KIND[contestant] == "memo" else None
        reply = self.agent.session(prompt, workspace, trial, self.tools(contestant, trial))
        (trial / "stdout.txt").write_text(reply.stdout)
        (trial / "stderr.txt").write_text(reply.stderr)
        activity = reply.details.get("tools") or tool_activity(trial / "hermes-home-after")
        seen = str(activity["outputs"])
        logged = (
            [json.loads(line) for line in (trial / "searches.jsonl").read_text().splitlines()]
            if (trial / "searches.jsonl").exists()
            else []
        )
        seen += searched_text(logged)
        if entry:
            seen += "\n" + (entry.get("text") or "")
        (trial / "seen.txt").write_text(seen)
        prompts = system_prompts(trial / "hermes-home-after")
        if prompts:
            (trial / "system-prompt.txt").write_text("\n\n=====\n\n".join(prompts))
        scanned = reply.transcript + reply.stdout + "\n".join(prompts)
        leaks = [marker for marker in (*LEAK_MARKERS, *self.host_markers()) if marker in scanned]
        markers = [name for name, marker in content.MARKERS.items() if marker in seen + reply.transcript]
        calls = (
            [json.loads(line) for line in (trial / "out" / "calls.jsonl").read_text().splitlines()]
            if (trial / "out" / "calls.jsonl").exists()
            else []
        )
        searches = searches_of(logged)
        valid = not leaks and reply.outcome is Outcome.COMPLETED
        result: dict[str, Any] = {
            "contestant": contestant,
            "provider": getattr(self.agent, "provider", "unknown"),
            "size": self.size,
            "prompt_version": PROMPT_VERSION,
            "unit": qid,
            "application": application,
            "outcome": reply.outcome.value,
            "valid": valid,
            "leaks": leaks,
            "markers_seen": markers,
            "seconds": round(reply.seconds, 1),
            "usage": reply.usage.model_dump(),
            "tool_calls": activity["tool_calls"],
            "by_tool": activity["by_tool"],
            "calls": [{k: c[k] for k in ("tool", "args", "seconds", "exit")} for c in calls],
            "proxy_searches": len(searches),
            "context_tokens": (entry or {}).get("tokens", 0),
            "finished": datetime.now(UTC).isoformat(),
        }
        if qid in self.qkeys:
            answer = workspace / "ANSWER.md"
            result["answer"] = answer.read_text() if answer.exists() else (reply.stdout or "")[-3000:]
        else:
            statuses = (
                run_hidden(self.dataset, trial, workspace, [c for c in self.checks if c["task"] == qid])
                if (reply.outcome is Outcome.COMPLETED)
                else {}
            )
            checks = [check for check in self.checks if check["task"] == qid]
            result["rows"] = staged.rows(checks, None, seen or None, statuses, valid)
            result["extra"] = extra_rows(checks, statuses, sources_file(workspace))
        if store_before is not None:
            result["store_changed"] = store_before != store_digest(self.memo().root)
        done_file.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        redacted = redact_tree(trial, getattr(self.agent, "secrets", list)())
        if redacted:
            logger.warning("{} files in {} held a secret and were redacted", len(redacted), trial.name)
            result = dict(json.loads(done_file.read_text()))
        return result

    def go(self, contestant: str, limit: int | None = None, only: list[str] | None = None) -> None:
        store = None
        guard_disk()
        guard_spend()
        if contestant in STORE_OF:
            store = self.store(contestant)
        if contestant == "memo-full":
            built = self.memo().build(self.dataset)
            logger.info("memo-full built in {}s, {} bytes", built["seconds"], built["bytes"])
            self.memo().forget()
            logger.info("memo-full write-ahead logs settled: {}", self.memo().settle())
        units = self.units(contestant)[:limit] if limit else self.units(contestant)
        if only:
            units = [(qid, application) for qid, application in units if f"{qid}.a{application}" in only]
        status = self.run / "status.csv"
        logger.info("status file: {}", status)
        new = not status.exists()
        try:
            if KIND[contestant] in ("proxy", "viking"):
                self.proxy = Proxy(store)
                self.proxy.__enter__()
            with status.open("a", newline="") as handle:
                writer = csv.writer(handle)
                if new:
                    writer.writerow(["id", "status", "detail", "time"])
                for index, (qid, application) in enumerate(units, start=1):
                    result = self.session(contestant, qid, application, store)
                    while (wait := quota_wait(self.run / "trials" / contestant / f"{qid}.a{application}")) is not None:
                        if HANDOFF:
                            raise QuotaHandoff(f"{contestant} {qid}.a{application} refused for quota")
                        logger.warning("Codex quota exhausted; waiting {}s, then {} again", wait, qid)
                        time.sleep(wait)
                        result = self.session(contestant, qid, application, store)
                    if auth_failed(self.run / "trials" / contestant / f"{qid}.a{application}"):
                        raise PermanentError(f"{contestant} {qid}.a{application}: sign-in failed, stopping the worker")
                    if result.get("store_changed"):
                        raise PermanentError(
                            f"{contestant} {qid}.a{application} changed the memo store: later sessions would search "
                            "another store, stopping"
                        )
                    applied = sum(row.get("applied", False) for row in result.get("rows", []))
                    detail = f"{result['outcome']} applied={applied} {result['seconds']}s leaks={result['leaks']}"
                    writer.writerow(
                        [f"{self.size}/{contestant}/{qid}.a{application}", "done", detail, result["finished"]]
                    )
                    handle.flush()
                    logger.info(
                        "{}/{} {}/{}/{}.a{} {}", index, len(units), self.size, contestant, qid, application, detail
                    )
        finally:
            if self.proxy is not None:
                self.proxy.__exit__()
                self.proxy = None
            if store is not None:
                store.close()

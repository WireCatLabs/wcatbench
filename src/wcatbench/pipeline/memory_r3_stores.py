"""memory-r3 stores: wcat-b built from the native files, each contestant's store read as stored, and SG-store.

SG-store (runbook "Setup gates", DESIGN 8 C1) for every row before any session, from the store itself:

- coverage: the answerable keys' values in what the store holds (setup_gates, the round-2 rule, bar 90%);
- volume: the stored text against the corpus, in the row's range;
- records (C1): every evidence and trap record of the set found in the store, by its text (a shingle match, so a
  format that wraps or escapes text still matches) or, for an extraction store, by the unit it was added in;
- oracle (C1): 3 questions, the store searched with the evidence record's own words through the row's real search,
  must return the evidence for at least 2.

A held-out set writes totals only. A store that cannot be read fails closed.
"""

from __future__ import annotations

import csv
import functools
import html
import json
import mailbox
import os
import random
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import time
import urllib.parse
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.core.jail import INSIDE_HOME, Jail, last_json
from wcatbench.datasets.memory_r3 import runner
from wcatbench.datasets.memory_r3.questions import text as text_
from wcatbench.pipeline import memory_r2 as r2
from wcatbench.pipeline import memory_r2_stored as stored_
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import setup_gates as setup_
from wcatbench.pipeline.memory_r2_archive import inside_env, load, load_plan

NATIVE_INSIDE = "/native"
WCAT_INSIDE = "/opt/wcat"
NODE_INSIDE = "/opt/node"
# The export agent's rule: every CLI run in a moved HOME, no D-Bus, UTC (time comes from the files' own offsets).
BUILD_ENV = inside_env() | {"TZ": "UTC"}
EMBED_RUNS = 500
PROGRESS = '"event":"progress"'
MODEL_DATA = "text/embeddinggemma/onnx/model_q4.onnx_data"


@dataclass
class R3WcatBuild:
    """wcat as a user sets it up from exports: each `imports.json` entry run as written, in order, through the pinned
    `wcat-wirecat --wcat-dispatch`, then embedded until nothing is left. A status CSV per entry (exit, seconds, the
    count the CLI reported), so a restart skips what is done."""

    root: Path
    prefix: Path
    bin: Path
    node: Path
    engines: Path | None = None
    models: Path | None = None

    @property
    def home(self) -> Path:
        return self.root / "home"

    def jail(self, native: Path, network: bool = False) -> Jail:
        return Jail(
            read_only_at=(
                (self.prefix, WCAT_INSIDE),
                (self.bin, f"{WCAT_INSIDE}/node_modules/.bin"),
                (self.node, NODE_INSIDE),
                (native, NATIVE_INSIDE),
            ),
            writable=((self.home, INSIDE_HOME),),
            workdir=NATIVE_INSIDE,
            env=BUILD_ENV,
            network=network,
        )

    def run(
        self, native: Path, args: list[str], network: bool = False, timeout: int = 7200
    ) -> tuple[int, dict[str, Any], float]:
        argv = [f"{WCAT_INSIDE}/node_modules/.bin/wcat-wirecat", "--wcat-dispatch", *args, "--json"]
        started = time.perf_counter()
        done = subprocess.run(  # noqa: S603  # nosec B603
            self.jail(native, network).command(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        reply = last_json(done.stdout)
        if done.returncode and not reply:
            # A download prints a progress line per chunk; the reason is the last line that is not one.
            lines = [ln for ln in (done.stderr + "\n" + done.stdout).splitlines() if ln.strip() and PROGRESS not in ln]
            reply = {"error": (lines[-1] if lines else "")[-400:]}
        return done.returncode, reply, round(time.perf_counter() - started, 1)

    def build(self, native: Path, corpus: dict[str, str] | None = None, fresh: bool = False) -> dict[str, Any]:
        done = self.root / "built.json"
        # A crashed build is wiped and rebuilt, never resumed: an import cut mid-way can hold half its records, and a
        # rerun of that entry duplicates them (coordinator gate small-wcat-ceiling-2).
        if not done.exists() and self.root.exists() and any(self.root.iterdir()):
            if not fresh:
                raise PermanentError(f"{self.root} holds a partly built store; rerun with --fresh to wipe and rebuild")
            shutil.rmtree(self.root)
        if done.exists():
            built = dict(json.loads(done.read_text()))
            if corpus is not None and built.get("corpus") != corpus:
                built["corpus"] = corpus
                built.setdefault(
                    "settings",
                    {
                        "wcat_bin": str(self.bin / "wcat-wirecat"),
                        "node": str(self.node),
                        "embedding_model": "embeddinggemma",
                    },
                )
                done.write_text(json.dumps(built, ensure_ascii=False, indent=1))
            return built
        self.home.mkdir(parents=True, exist_ok=True)
        # files-cli reads PDFs offline only with the unpdf engine in place; it lands in the store's WireCat folder,
        # which every session sees through its overlay.
        engines = self.home / ".local/share/WireCat/engines"
        if self.engines and self.engines.exists() and not engines.exists():
            shutil.copytree(self.engines, engines, symlinks=True)
        # The embedding model from a shared folder by hard link (237 MB per store otherwise); the download below then
        # only checks it. A 2026-12-04 build lost its network mid-download (8.6 of 219 MB).
        models = self.home / ".local/share/WireCat/models"
        if self.models and self.models.exists() and not (models / MODEL_DATA).exists():
            # A folder left by an interrupted download holds only `.part` files; the shared copy replaces it.
            shutil.rmtree(models, ignore_errors=True)
            shutil.copytree(self.models, models, symlinks=True, copy_function=os.link)
        status = self.root / "status.csv"
        logger.info("wcat-b build status file: {}", status)
        finished = done_entries(status)
        started = time.perf_counter()
        entries = [e for e in imports(native) if e.get("command")]
        steps: list[dict[str, Any]] = []
        # The embedding model wcat ships with; the only step with network, before any data is in the store.
        code, reply, seconds = self.run(native, ["models", "download", "embeddinggemma"], network=True)
        steps.append({"step": "models download embeddinggemma", "exit": code, "seconds": seconds})
        if code:
            raise PermanentError(f"wcat models download failed: {json.dumps(reply)[:300]}")
        with status.open("a", newline="") as handle:
            writer = csv.writer(handle)
            if not finished:
                writer.writerow(["id", "status", "detail", "time"])
            for n, entry in enumerate(entries, 1):
                ident = entry_id(n, entry)
                if ident in finished:
                    continue
                row = self.entry(native, entry)
                steps.append({"id": ident, **row})
                ok = (row["exit"] == 0 or bool(row.get("known"))) and not row.get("error")
                if row.get("known"):
                    logger.warning("wcat-b import {}: {} ({})", ident, row["known"], KNOWN[row["known"]])
                writer.writerow(
                    [ident, "done" if ok else "failed", json.dumps(row)[:500], datetime.now(UTC).isoformat()]
                )
                handle.flush()
                if n % 10 == 0 or n == len(entries):
                    logger.info("wcat-b imports {}/{} in {:.0f} s", n, len(entries), time.perf_counter() - started)
                if not ok:
                    raise PermanentError(f"wcat-b import {ident} failed: {json.dumps(row)[:400]}")
        steps += self.embed(native, entries)
        built = {
            "entries": len(entries),
            "records_expected": sum(len(e.get("records") or []) for e in entries),
            "steps": steps,
            "seconds": round(time.perf_counter() - started, 1),
            "findings": {
                name: {
                    "why": KNOWN[name],
                    "steps": [s.get("id") or s.get("step") for s in steps if s.get("known") == name],
                }
                for name in sorted({str(s["known"]) for s in steps if s.get("known")})
            },
            "bytes": sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file() and not p.is_symlink()),
            "at": datetime.now(UTC).isoformat(),
            # The frozen install's own record of every CLI version (r3-export's pins.json), kept with the store.
            "pins": json.loads((self.prefix / "pins.json").read_text())
            if (self.prefix / "pins.json").exists()
            else None,
            "settings": {
                "wcat_bin": str(self.bin / "wcat-wirecat"),
                "node": str(self.node),
                "embedding_model": "embeddinggemma",
            },
        }
        if corpus is not None:
            built["corpus"] = corpus
        done.write_text(json.dumps(built, ensure_ascii=False, indent=1))
        return built

    def entry(self, native: Path, entry: dict[str, Any]) -> dict[str, Any]:
        spent: list[float] = []

        def once(command: list[str]) -> tuple[int, dict[str, Any]]:
            code, reply, seconds = self.run(native, dispatched(command))
            spent.append(seconds)
            return code, reply

        code, reply, runs, finished = runner.repeated(entry, once, NATIVE_INSIDE)
        total = sum(spent)
        if not finished:
            return {"exit": code, "runs": runs, "seconds": round(total, 1), "error": "repeat_until not met"}
        known = known_condition(code, reply)
        return {
            "exit": code,
            "runs": runs,
            "seconds": round(total, 1),
            "kind": entry.get("kind"),
            "records": len(entry.get("records") or []),
            "reported": reported_count(reply),
            "error": str(reply.get("error") or "")[:300] if code and not known else "",
            **({"known": known} if known else {}),
        }

    def embed(self, native: Path, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Each embed run does a bounded share and says what is left (stores/wcat.py sync), per tg profile, then
        `wcat sync` for the rest. An import builds no conversations: a messenger CLI builds them only through
        `conversations rebuild` (export agent, 2026-12-04), so each tg and slk profile rebuilds first."""
        out = []
        chats = sorted(
            {
                (str(e["command"][0]), str(e["profile"]))
                for e in entries
                if (e.get("command") or [""])[0] in ("tg", "slk") and e.get("profile")
            }
        )
        for cli, profile in chats:
            # The CLI stops a long rebuild at its own time limit and keeps what it did; the next run goes on (round
            # 10 pilot, slk: timed out once, then finished in 2 s). It can also stop early with exit 0 and work left
            # (wcat-b-fixed, 2026-12-06: slk-work left 1472 message chunks unbuilt), so the reply's left decides.
            runs = 0
            while True:
                runs += 1
                code, reply, seconds = self.run(native, [cli, profile, "conversations", "rebuild"])
                timed_out = code and "timed-out" in json.dumps(reply)
                if (not timed_out and (code or not rebuild_left(reply))) or runs == EMBED_RUNS:
                    break
            # tg 2026-12-05: the rebuild completes, then exits 9 because handles stay open ("finished, but … stayed
            # open — exiting anyway"). The work is done; the step keeps the message so the build record shows it.
            lingering = code and str(reply.get("error") or "").startswith(f"{cli}: finished, but")
            if code and not lingering:
                raise PermanentError(f"{cli} {profile} conversations rebuild exited {code}: {json.dumps(reply)[:300]}")
            step = {"step": f"{cli} {profile} conversations rebuild", "runs": runs, "last_seconds": seconds}
            # Accepted only with the whole reply kept; a small load's store-check then proves its records are held.
            out.append(
                step | ({"known": str(reply.get("error"))[:200], "exit": code, "reply": reply} if lingering else {})
            )
        commands = [["tg", p, "conversations", "embed", "--timeout", "30m"] for cli, p in chats if cli == "tg"]
        commands.append(["sync", "--timeout", "30m"])
        for command in commands:
            for runs in range(1, EMBED_RUNS + 1):
                code, reply, seconds = self.run(native, command)
                item = item_of(reply)
                parts: list[dict[str, Any]] = [item, *(v for v in item.values() if isinstance(v, dict))]
                left = sum(int(p["left"]) for p in parts if isinstance(p.get("left"), int | float))
                known = known_condition(code, reply)
                if code and not known:
                    raise PermanentError(f"wcat {' '.join(command[:3])} exited {code}: {json.dumps(reply)[:300]}")
                if not left:
                    step = {"step": " ".join(command[:-2]), "runs": runs, "last_seconds": seconds}
                    out.append(step | ({"exit": code, "known": known} if known else {}))
                    break
            else:
                raise PermanentError(f"wcat {' '.join(command[:3])} still had work left after {EMBED_RUNS} runs")
        return out


def download_models(into: Path, prefix: Path, bin_: Path, node: Path, tries: int = 3) -> dict[str, Any]:
    """`wcat models download embeddinggemma` once, in a throwaway HOME with network, kept at `into` for every
    store build. Tried again on a failure: one run lost its network mid-download."""
    if (into / MODEL_DATA).exists():
        return {"models": str(into), "downloaded": False}
    scratch = into.parent / f".{into.name}.download"
    empty = into.parent / f".{into.name}.empty"
    empty.mkdir(parents=True, exist_ok=True)
    try:
        build = R3WcatBuild(scratch, prefix, bin_, node)
        build.home.mkdir(parents=True, exist_ok=True)
        for attempt in range(1, tries + 1):
            code, reply, seconds = build.run(empty, ["models", "download", "embeddinggemma"], network=True)
            if code == 0:
                shutil.move(str(build.home / ".local/share/WireCat/models"), str(into))
                return {"models": str(into), "downloaded": True, "attempts": attempt, "seconds": seconds}
        raise PermanentError(f"wcat models download failed {tries} times: {json.dumps(reply)[:300]}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        empty.rmdir()


def item_of(reply: dict[str, Any]) -> dict[str, Any]:
    value = reply.get("item")
    return value if isinstance(value, dict) else {}


def rebuild_left(reply: dict[str, Any]) -> bool:
    """A `conversations rebuild` reply that still has chats or messages left to build."""
    item = item_of(reply)
    messages = item.get("messages")
    return bool(item.get("left")) or bool(isinstance(messages, dict) and messages.get("left"))


def imports(native: Path) -> list[dict[str, Any]]:
    return list(json.loads((native / "imports.json").read_text()))


def dispatched(command: list[str]) -> list[str]:
    """`wcat …` loses its first word (the dispatcher is wcat), the other CLIs keep it."""
    return command[1:] if command and command[0] == "wcat" else command


def entry_id(n: int, entry: dict[str, Any]) -> str:
    return f"{n:04d}:{entry.get('kind')}:{entry.get('account')}:{entry.get('path') or '-'}"


def done_entries(status: Path) -> set[str]:
    if not status.exists():
        return set()
    with status.open() as handle:
        return {row["id"] for row in csv.DictReader(handle) if row.get("status") == "done"}


COUNT_KEYS = ("imported", "added", "records", "messages", "created", "count", "total", "inserted")

# Non-zero exits of the contestant as shipped that leave the store complete. Each is a WireCat finding, kept in
# built.json and never fixed by hand; every other non-zero exit stays fatal.
TAG_REVIEW = "tag-review.required"
KNOWN = {
    "notes-tag-review": "WireCat finding (files-cli 0.6.8): `files sync` exits 1 with tag-review.required when vault "
    "tags differ only by case or form (Easter/easter, repair/repairs); the notes are stored, the tags wait for "
    "review (r3-export 2f93ccb)",
}


def known_condition(code: int, reply: dict[str, Any]) -> str:
    """The KNOWN name of a non-zero exit whose only failure reasons are a known condition, else ""."""
    found = reply.get("item")
    item: dict[str, Any] = found if isinstance(found, dict) else {}
    failed = {str(f.get("reason_id") or f.get("code")) for f in item.get("failed") or [] if isinstance(f, dict)}
    return "notes-tag-review" if code and failed and failed <= {TAG_REVIEW} else ""


def reported_count(reply: dict[str, Any]) -> int | None:
    """The record count a CLI reports, wherever its reply keeps it (tg, mail, files and wcat records differ)."""
    item = reply.get("item") if isinstance(reply.get("item"), dict) else reply
    for key in COUNT_KEYS:
        value = item.get(key) if isinstance(item, dict) else None
        if isinstance(value, int):
            return value
        if isinstance(value, dict):
            nested = [v for v in value.values() if isinstance(v, int)]
            if nested:
                return sum(nested)
    return None


# Reading what a store holds.

WORDS = re.compile(r"[0-9a-z]+")
JSON_ESCAPE = re.compile(r"\\[nrt]")
TAGS = re.compile(r"<[^>]+>")
# A cue's identifier line goes with its timing line: a number left between two cues splits a six-word run across
# them (heldout-1, 2026-12-05: three transcripts missed).
VTT_TIME = re.compile(r"^(?:[^\n]+\n)?\d\d:\d\d(:\d\d)?\.\d{3} --> .*$", re.M)
XML_TEXT = re.compile(r"<(?:w:t|a:t|t)(?:\s[^>]*)?>([^<]*)</(?:w:t|a:t|t)>")


def words(text: str) -> str:
    """Lower-case words joined by one space: wrapping, escapes and punctuation stop mattering. A JSON export keeps a
    message's line breaks as `\\n`, which read as the letter n glued to the next word (the Slack seed, 2026-12-05)."""
    return " ".join(WORDS.findall(JSON_ESCAPE.sub(" ", html.unescape(text)).casefold()))


def ooxml_text(data: bytes, member_prefix: str) -> str:
    """Text runs of a .docx (word/), .xlsx (xl/) or .pptx (ppt/) without python-docx: the parts are XML in a zip."""
    import io

    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in sorted(archive.namelist()):
            if name.startswith(member_prefix) and name.endswith(".xml"):
                out += XML_TEXT.findall(archive.read(name).decode(errors="replace"))
    return " ".join(html.unescape(t) for t in out)


def pdf_text(path: Path) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603
        ["/usr/bin/pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=120, check=False
    )
    return done.stdout


def mail_text(message: Message) -> str:
    parts = [f"{k}: {v}" for k, v in message.items() if k.lower() in ("from", "to", "cc", "subject", "date")]
    for part in message.walk():
        if part.get_content_maintype() == "text":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                parts.append(TAGS.sub(" ", text) if part.get_content_subtype() == "html" else text)
    return "\n".join(parts)


def file_items(path: Path, data: bytes | None = None, name: str = "") -> list[str]:
    """One file's text as a user's tool would read it: mail per message, documents through their XML or pdftotext,
    zips member by member, everything else as text."""
    name = name or path.name
    suffix = Path(name).suffix.lower()
    data = path.read_bytes() if data is None else data
    if suffix == ".docx":
        return [ooxml_text(data, "word/")]
    if suffix == ".xlsx":
        return [ooxml_text(data, "xl/")]
    if suffix == ".pptx":
        return [ooxml_text(data, "ppt/")]
    if suffix == ".pdf":
        return [pdf_text(path)] if path.exists() else []
    if suffix == ".zip":
        import io

        out: list[str] = []
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                if not member.endswith("/"):
                    out += file_items(path, archive.read(member), member)
        return out
    if suffix == ".mbox":
        if not path.exists():
            return []
        box = mailbox.mbox(str(path), create=False)
        try:
            return [mail_text(m) for m in box]
        finally:
            box.close()
    if b"\0" in data[:4096]:
        return []
    text = data.decode(errors="replace")
    if suffix == ".vtt":
        text = VTT_TIME.sub(" ", text)
    if suffix == ".ics":
        text = text.replace("\r\n ", "").replace("\n ", "").replace("\\n", "\n").replace("\\,", ",")
    return [text]


def tree_items(root: Path) -> list[str]:
    return [item for path in sorted(p for p in root.rglob("*") if p.is_file()) for item in file_items(path)]


MEM0_PAGE = 100
# Mem0 stamps a memory's created_at with its add's `timestamp`, the unit's own date (mem0-missing-records.md), so
# the export spans the archive (from 2024-12-01), not the build.
MEM0_EARLIEST = datetime(2024, 1, 1, tzinfo=UTC)


def mem0_memories(
    user: str, account: str, accept_missing: int = 0, stats: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Every memory of the user with its metadata (the unit id each add carried), through Mem0's list call."""
    from wcatbench.core.secrets import service_key
    from wcatbench.stores.mem0 import Mem0Store

    store = Mem0Store(api_key=service_key("mem0", account), infer=False)
    store.open(user, Path("/var/tmp"), datetime.now(UTC))  # noqa: S108  # nosec B108
    try:
        return windowed(
            lambda page, body: store.api.request("POST", f"/v3/memories/?page={page}&page_size={MEM0_PAGE}", body),
            user,
            accept_missing,
            stats,
        )
    finally:
        store.close()


MEM0_EXPORT = "export.jsonl"


def mem0_finished(folder: Path, user: str) -> dict[str, Any]:
    """The build record of a finished Mem0 store, or an error: a store with any add still pending, or built for
    another user, is never read as if it were whole (review FIND-3)."""
    path = folder / "build.json"
    if not path.exists():
        raise PermanentError(f"no Mem0 build record at {path}: build the store first")
    built: dict[str, Any] = json.loads(path.read_text())
    if built.get("user") != user:
        raise PermanentError(f"{path} is for Mem0 user {built.get('user')}, not {user}")
    if not built.get("complete"):
        raise PermanentError(f"the Mem0 store at {folder} is not finished: {built.get('states')}")
    return built


def mem0_export(folder: Path, user: str, account: str) -> list[dict[str, Any]]:
    """Every memory, listed once after the build and kept in `folder/export.jsonl`: the store no longer changes, and
    each list page is one of the month's 10,000 retrievals (review FIND-8). Later stages read the file."""
    mem0_finished(folder, user)
    path = folder / MEM0_EXPORT
    if path.exists():
        lines = path.read_text().splitlines()
        head = json.loads(lines[0])
        if head.get("user") == user:
            return [json.loads(line) for line in lines[1:]]
    # A shortfall the lead accepted in build.json (`export_shortfall_accepted`: missing, count, caveat) lets the
    # listing keep what it got; the stage notes carry the caveat (coordinator ruling B, 2026-12-06).
    accepted = dict(mem0_finished(folder, user).get("export_shortfall_accepted") or {})
    stats: dict[str, Any] = {}
    memories = mem0_memories(user, account, int(accepted.get("missing") or 0), stats)
    head = {"user": user, "memories": len(memories), "at": datetime.now(UTC).isoformat(), **stats}
    if accepted:
        head["caveat"] = accepted.get("caveat", "")
    path.write_text("".join(json.dumps(x, ensure_ascii=False, default=str) + "\n" for x in [head, *memories]))
    return memories


def windowed(
    request: Callable[[int, dict[str, Any]], dict[str, Any]],
    user: str,
    accept_missing: int = 0,
    stats: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Mem0's offset pages repeat and skip memories that share one created_at across a page boundary (lead,
    reviews/mem0-missing-records.md). So: created_at windows split until each fits one page, distinct ids, and a
    fail when their number differs from Mem0's own count."""

    def body(start: datetime | None = None, end: datetime | None = None) -> dict[str, Any]:
        when = [{"created_at": {"gte": start.isoformat(), "lt": end.isoformat()}}] if start and end else []
        return {"filters": {"AND": [{"user_id": user}, *when]}, "show_expired": True}

    def window(start: datetime, end: datetime) -> list[dict[str, Any]]:
        reply = counted(1, body(start, end))
        if int(reply.get("count") or 0) > MEM0_PAGE and end - start > timedelta(seconds=1):
            middle = start + (end - start) / 2
            return window(start, middle) + window(middle, end)
        out, page = list(reply.get("results") or []), 1
        while reply.get("next"):
            page += 1
            reply = counted(page, body(start, end))
            out += list(reply.get("results") or [])
        return out

    calls = 0

    def counted(page: int, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return request(page, payload)

    total = int(counted(1, body()).get("count") or 0)
    # A narrow span keeps the halving short (each split costs a retrieval); a memory outside it shows as a count
    # mismatch, never as a silent miss.
    span = (MEM0_EARLIEST, datetime.now(UTC) + timedelta(days=1))
    found = {str(m.get("id")): m for m in window(*span)}
    if stats is not None:
        stats |= {"mem0_count": total, "distinct": len(found), "retrievals": calls}
    if not 0 <= total - len(found) <= accept_missing:
        raise PermanentError(f"Mem0 export gave {len(found)} distinct memories, Mem0 counts {total}")
    return list(found.values())


@dataclass
class Held:
    """What one contestant stores: text items (for coverage and volume) and, for an extraction store, the units
    that kept at least one memory (for C1)."""

    exported: setup_.Exported
    units_kept: set[str] | None = None
    # An extraction store's memories by the add (`rid`) they came from: coverage is matched per evidence unit.
    by_unit: dict[str, list[str]] | None = None


def exporters(round_: Any, user_of: Callable[[str], tuple[str, str]]) -> dict[str, Callable[[], Held]]:
    """By row name. gate-key and gate-none have no store (waived by the gate file). `user_of(row)` gives a Mem0
    row's user and the keyring account of its organisation."""

    def mem0(row: str) -> Held:
        user, account = user_of(row)
        memories = mem0_export(round_.stores / row, user, account)
        by_unit: dict[str, list[str]] = {}
        for memory in memories:
            rid = str((memory.get("metadata") or {}).get("rid") or "")
            by_unit.setdefault(rid, []).append(str(memory.get("memory") or ""))
        return Held(
            setup_.Exported([str(m.get("memory") or "") for m in memories], "memories through its list call"),
            set(by_unit) - {""},
            by_unit if row == "mem0-default" else None,
        )

    def openviking() -> Held:

        return Held(stored_.openviking(round_.stores / "openviking-b"))

    def wcat(row: str) -> Held:
        store = round_.wcat_setup(r3.ROWS[row]).store
        return Held(
            setup_.Exported(
                stored_.wcat(store).items + r3.wcat_transcripts(store),
                "sqlite rows of wirecat.db, and each transcript's cues joined in order",
            )
        )

    def local(row: str) -> Held:
        """Basic Memory's notes or MemPalace's drawers, read from the store the way its build's audit reads them."""
        from wcatbench.pipeline import memory_r3_local as local_

        tool = next(t for t in local_.LOCAL_TOOLS.values() if t.row == row)
        root = round_.stores / row
        held = tool.export(root, root / local_.VIEW)
        return Held(setup_.Exported([t for t in held.values() if t], f"{tool.name}'s indexed text, from its store"))

    return {
        **{
            name: functools.partial(wcat, name)
            for name in (
                "wcat-b",
                "wcat-b-newskill",
                "wcat-b-new",
                "wcat-b-fixed",
                "wcat-b-fixed-codeonly",
                "wcat-b-codeonly-ctl",
                "wcat-b-fixed-skilld12",
                "wcat-b-fixed-skill441plus",
                "wcat-b-3779",
                "wcat-b-3794slim",
                "wcat-b-fix3",
                "wcat-b-fix3b",
                "wcat-b-fix3c",
                "wcat-b-d1",
                "wcat-b-d2",
                "wcat-b-d3",
                "wcat-b-pilot4",
            )
        },
        **{name: functools.partial(local, name) for name in ("basic-memory-md", "mempalace-md")},
        "ceiling": lambda: Held(setup_.Exported(tree_items(round_.ceiling_root()), "files of the export, as read")),
        "memory-bank-src": lambda: Held(
            setup_.Exported(
                tree_items(round_.bank_root()) + tree_items(round_.ceiling_root()),
                "files of the bank, AGENTS.md and the raw files it refers to",
            )
        ),
        "mem0-default": lambda: mem0("mem0-default"),
        "mem0-raw": lambda: mem0("mem0-raw"),
        "openviking-b": openviking,
        "qmd-md": lambda: Held(
            setup_.Exported(
                [
                    str(row[0])
                    for row in sqlite_rows(
                        r3.qmd_session_store(round_.stores) / "index.sqlite",
                        "SELECT c.doc FROM documents d JOIN content c ON c.hash = d.hash WHERE d.active = 1",
                    )
                ],
                "qmd's indexed documents (its content table), as its sessions see them",
            )
        ),
    }


def sqlite_rows(database: Path, sql: str) -> list[tuple[Any, ...]]:
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        return list(db.execute(sql))
    finally:
        db.close()


# C1: records.

SHINGLE = 6


def shingles(text: str, n: int = 3) -> list[str]:
    """Up to `n` runs of six words from the start, middle and end of a record; a short record is one run."""
    found = text.split()
    if len(found) <= SHINGLE:
        return [" ".join(found)] if found else []
    starts = sorted({0, (len(found) - SHINGLE) // 2, len(found) - SHINGLE})[:n]
    return [" ".join(found[s : s + SHINGLE]) for s in starts]


def record_found(record: str, haystack: str) -> bool:
    runs = shingles(words(record))
    return bool(runs) and sum(r in haystack for r in runs) >= min(2, len(runs))


TABLE_RULE = re.compile(r"[|\s:-]+")


def table_cells(record: str) -> list[str]:
    """The multi-word cells of a record's Markdown table rows."""
    cells = []
    for line in record.splitlines():
        line = line.strip()
        if line.startswith("|") and not TABLE_RULE.fullmatch(line):
            cells += [words(c) for c in line.strip("|").split("|")]
    return [c for c in cells if len(c.split()) >= 2]


def sheet_found(record: str, haystack: str) -> bool:
    """A spreadsheet record: the corpus holds it as a Markdown table under headings a sheet does not have, and wcat
    stores each row with column letters between the cells, so six-word runs miss it (pilot, 2026-12-04). It counts
    when two thirds of its multi-word cells are in the store."""
    cells = table_cells(record)
    return bool(cells) and sum(c in haystack for c in cells) >= len(cells) * 2 / 3


def records_of(plan: dict[str, dict[str, Any]]) -> tuple[set[str], set[str]]:
    evidence = {str(r) for slot in plan.values() for r in slot.get("evidence") or []}
    traps = {str(r) for slot in plan.values() for r in slot.get("traps") or []}
    return evidence, traps


def record_coverage(
    held: Held, corpus: dict[str, dict[str, Any]], plan: dict[str, dict[str, Any]], unit_of: dict[str, str]
) -> dict[str, Any]:
    """C1: each evidence and trap record of the set in the store. An extraction store (Mem0 at its default) cannot
    hold a record's words; there a record counts when its add kept a memory."""
    evidence, traps = records_of(plan)
    wanted = sorted(evidence | traps)
    if held.units_kept is not None:
        found = {r for r in wanted if unit_of.get(r) in held.units_kept}
        method = "the record's add kept at least one memory"
    else:
        haystack = "\n".join(words(i) for i in held.exported.items)

        def present(rid: str) -> bool:
            text = str(corpus[rid].get("text") or "")
            if (corpus[rid].get("metadata") or {}).get("format") == "xlsx":
                return sheet_found(text, haystack)
            return record_found(text, haystack)

        found = {r for r in wanted if r in corpus and present(r)}
        method = (
            "three six-word runs of the record's text, two of them in the store; a spreadsheet by two thirds of "
            "its multi-word cells"
        )
    # A record with no words (a missed call is metadata only) cannot be found by text: reported apart, not missing.
    textless = {r for r in wanted if r in corpus and not words(str(corpus[r].get("text") or ""))}
    if held.units_kept is not None:
        textless = set()
    missing = set(wanted) - found - textless
    return {
        "method": method,
        "evidence": len(evidence),
        "evidence_found": len(evidence & found),
        "traps": len(traps),
        "traps_found": len(traps & found),
        "no_text": sorted(textless),
        "missing": sorted(missing),
        "ok": not missing and bool(wanted),
    }


# C1: oracle queries.

STOP_WORDS = frozenset(
    "the a an and or of to in on at for with is are was were be been it this that i you we they he she my our your "  # noqa: SIM905
    "me us them his her their its as by from not no yes so but if then than there here what when who how can will "
    "just ok okay do did does have has had".split()
)


def oracle_query(record: str, size: int = 8) -> str:
    """The evidence record's own words: its first `size` content words, as a user would paste a phrase."""
    return " ".join([w for w in words(record).split() if w not in STOP_WORDS][:size])


def pick_oracles(plan: dict[str, dict[str, Any]], seed: str, n: int = 3) -> list[str]:
    """Answerable keys from different arcs, by seed."""
    answerable = sorted(q for q, s in plan.items() if s.get("type") != "unanswerable" and s.get("evidence"))
    random.Random(seed).shuffle(answerable)  # noqa: S311  # nosec B311
    out, arcs = [], set()
    for qid in answerable:
        arc = plan[qid].get("arc")
        if arc in arcs and arc is not None:
            continue
        out.append(qid)
        arcs.add(arc)
        if len(out) == n:
            break
    return out


def grep_files(items: list[str], query: str) -> str:
    """A keyword search over files, as `rg -i` with every word would find: the items holding all query words."""
    needed = query.split()
    return "\n".join(i for i in (words(x) for x in items) if all(f" {w} " in f" {i} " for w in needed))


MIN_NAME = 8


def record_names(record: dict[str, Any]) -> list[str]:
    """What names one record and no other: its id, its file name, its mail thread or message id, and for a note its
    title (an Obsidian note's title is its file name). A document title is left out: versions share it."""
    meta = record.get("metadata") or {}
    native = meta.get("native") or {}
    names = [record.get("id"), meta.get("filename"), native.get("thrid"), native.get("message_id")]
    if record.get("kind") == "note":
        names.append(meta.get("title"))
    return [str(n).lower() for n in names if n and len(str(n)) >= MIN_NAME]


def names_record(output: str, records: list[dict[str, Any]]) -> bool:
    text = urllib.parse.unquote(output).lower()
    return any(name in text for r in records for name in record_names(r))


def oracle(
    search: Callable[[str], str],
    plan: dict[str, dict[str, Any]],
    corpus: dict[str, dict[str, Any]],
    seed: str,
    held_units: Callable[[str], set[str]] | None = None,
    unit_of: dict[str, str] | None = None,
) -> dict[str, Any]:
    """3 queries; a query passes when its search output holds any of its key's evidence records (by text, or for an
    extraction store by unit id). Passes at 2 of 3."""
    rows: list[dict[str, Any]] = []
    for qid in pick_oracles(plan, seed):
        records = [corpus[r] for r in plan[qid]["evidence"] if r in corpus]
        if not records:
            continue
        query = oracle_query(str(records[0].get("text") or ""))
        output = search(query)
        if held_units is not None and unit_of is not None:
            units = held_units(output)
            hit = any(unit_of.get(r["id"]) in units for r in records)
        else:
            # wcat search shows a cut excerpt, so only the record's opening run can be there (pilot, 2026-12-04).
            haystack = words(output)
            hit = any(run in haystack for r in records for run in shingles(words(str(r.get("text") or ""))))
            # A cut excerpt can hold no 6-word run of a long record that the output still names (wcat-b-fix,
            # heldout-1, 2026-12-05: a document by its file name, a note by its title); the same for every row.
            hit = hit or names_record(output, records)
        rows.append({"question": qid, "query_words": len(query.split()), "hit": hit, "output_chars": len(output)})
    hits = sum(r["hit"] for r in rows)
    return {"queries": rows, "hits": hits, "ok": len(rows) >= 3 and hits >= 2}


def rids(output: str) -> set[str]:
    """The unit ids in a Mem0 search's JSON (memory_r3_rivals.mem0_search)."""
    try:
        return {str(item.get("rid")) for item in json.loads(output) if item.get("rid")}
    except (json.JSONDecodeError, AttributeError, TypeError):
        return set()


def wcat_search(round_: Any, row: Any = None) -> Callable[[str], str]:
    """`wcat search` in the row's session jail (its binary and store), on its HOME, as the agent runs it."""

    def search(query: str) -> str:
        home = round_.wcat_home(row) if row is not None else round_.stores / "wcat-b" / "homes" / "wcat-b"
        jail = round_.wcat_jail(home, row=row)
        began = time.perf_counter()
        done = subprocess.run(  # noqa: S603  # nosec B603
            # wcat 3.10.21 refuses a bare `wcat search <q>` ("search has all, messages, …"): `search all` is the verb.
            # wcat ends a command at 60 s (`command.timed-out`, exit 9, no stdout); a first cold search under load
            # took 84 s, so the gate read a busy machine as a store miss (pilot r4, heldout-2 run 2, 2026-12-08). The
            # gate asks what the store holds, not what an agent gets in time.
            jail.command([f"{r2.LAUNCHER_INSIDE}/wcat", "search", "all", query, "--limit", "10", "--timeout", "5m"]),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        # The oracle scores stdout alone; a failed or cut search would read as a miss with nothing on record
        # (pilot r4, heldout-2 run 2 blocked three times, 2026-12-08).
        logger.info(
            "oracle search {}: exit {} in {:.1f}s, {} chars out, stderr: {}",
            getattr(row, "name", "wcat-b"),
            done.returncode,
            time.perf_counter() - began,
            len(done.stdout),
            done.stderr[-600:].replace("\n", " | ") or "(none)",
        )
        return done.stdout

    return search


def sg_store(
    round_: Any,
    rows: list[str],
    config: setup_.GateConfig,
    into: Path,
    heldout: bool,
    searches: dict[str, Callable[[str], str]] | None = None,
    user_of: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """SG-store for each row: coverage and volume (setup_gates), records and oracle (C1). Writes one file per row
    and `sg-store.json`; a held-out set keeps totals only."""
    dataset = round_.dataset
    corpus_rows = load(dataset)
    corpus = {str(r["id"]): r for r in corpus_rows}
    texts = setup_.corpus_texts(corpus_rows)
    plan = widened(load_plan(dataset))
    rendered = {rid: setup_.normalise(readable(r)) for rid, r in corpus.items()}
    found_needles = setup_.needles(plan, rendered)
    left_out = unchecked(found_needles, plan, corpus)
    characters = sum(len(t) for t in texts.values())
    unit_of = unit_ids(corpus_rows)
    readers = exporters(round_, user_of or (lambda row: (row, "")))
    into.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {}
    per_question: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        held, why = None, ""
        if row in readers:
            try:
                held = readers[row]()
            except Exception as error:  # noqa: BLE001  # an unreadable store fails its gate, it does not crash
                why = f"{type(error).__name__}: {error}"[:300]
        result = setup_.judge_store(row, found_needles, held.exported if held else None, characters, config, why)
        if held is not None and held.by_unit is not None:
            per_unit = unit_coverage(found_needles, plan, rendered, unit_of, held.by_unit)
            result = rescored(result, per_unit, config)
        records = record_coverage(held, corpus, plan, unit_of) if held else {"ok": False, "missing": [], "method": why}
        per_question[row] = in_store(plan, result.get("per_key") or [], records, held is not None)
        search = (searches or {}).get(row)
        if search is None and held is not None and held.units_kept is None:
            items = held.exported.items

            def search(query: str, items: list[str] = items) -> str:
                return grep_files(items, query)

        by_unit = (rids, unit_of) if held is not None and held.units_kept is not None else (None, None)
        seed = f"{dataset.name}-{row}"
        checked: dict[str, Any] = (
            oracle(search, plan, corpus, seed, *by_unit) if search and held else {"ok": False, "queries": []}
        )
        gates = result["gates"]
        gates["records"] = {
            "ok": bool(records["ok"]),
            "detail": f"{records.get('evidence_found', 0)} of {records.get('evidence', 0)} evidence and "
            f"{records.get('traps_found', 0)} of {records.get('traps', 0)} trap records ({records['method']})",
        }
        gates["oracle"] = {
            "ok": bool(checked["ok"]),
            "detail": f"{checked.get('hits', 0)} of {len(checked['queries'])} oracle queries returned the evidence",
        }
        for name in ("records", "oracle"):
            reason = config.waiver(row, name)
            if not gates[name]["ok"] and reason:
                gates[name] |= {"ok": True, "waived": reason}
        if held is not None and not any(s.get("type") != "unanswerable" for s in plan.values()):
            # An unanswerable-only set (unans-1) has no value to find: the store is checked by volume and by its
            # trap records, which the questions' lures must be in.
            for name in ("coverage", "oracle"):
                gates[name] |= {"ok": True, "not_applicable": "no answerable key in the set"}
        result["passed"] = all(g["ok"] for g in gates.values())
        result["unchecked"] = left_out
        if row == "memory-bank-src" and held is not None:
            # The row passes on the raw files beside the bank; this says how much the curated bank holds itself.
            alone = setup_.coverage(found_needles, setup_.Exported(tree_items(round_.bank_root()), "the bank alone"))
            checkable = [k for k in alone if k["checkable"]]
            stored = sum(k["hit"] for k in checkable)
            result["bank_alone"] = {
                "stored": stored,
                "checkable": len(checkable),
                "share": round(stored / len(checkable), 3) if checkable else 0.0,
            }
            logger.info("memory-bank-src: the bank alone holds {} of {} checkable keys", stored, len(checkable))
        result["records"] = {k: v for k, v in records.items() if not (heldout and k == "missing")}
        result["oracle"] = {k: v for k, v in checked.items() if not (heldout and k == "queries")}
        setup_.write_coverage(result, into / f"{row}.json", heldout)
        out[row] = {k: v for k, v in result.items() if k not in ("per_key", "records", "oracle")}
        logger.info("{}", setup_.summary(result))
    summary = {"gate": "SG-store", "rows": out, "passed": all(r["passed"] for r in out.values()), "heldout": heldout}
    (into / "sg-store.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    # Kept apart from the gate files, which a held-out set keeps to totals: the stage table joins it per question,
    # as tables.json already does for the verdicts.
    listing = into / "per-question.json"
    listing.write_text(json.dumps(per_question, ensure_ascii=False, indent=1))
    listing.chmod(0o600)
    return summary | {"per_question": per_question}


def in_store(
    plan: dict[str, dict[str, Any]], per_key: list[dict[str, Any]], records: dict[str, Any], read: bool
) -> dict[str, dict[str, Any]]:
    """Per answerable question: the key's value found in the store (None when no form of it can be matched), its
    evidence records found, and in_store = the value when it can be matched, else the records (lead, 2026-12-05)."""
    keys = {str(k["id"]): k for k in per_key}
    missing = set(records.get("missing") or [])
    out = {}
    for qid, slot in plan.items():
        if slot.get("type") == "unanswerable":
            continue
        key = keys.get(str(qid))
        value = bool(key["hit"]) if key and key["checkable"] else None
        evidence = [str(r) for r in slot.get("evidence") or []]
        found = read and bool(evidence) and not (set(evidence) & missing)
        out[str(qid)] = {"value": value, "records": found, "in_store": value if value is not None else found}
    return out


ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
CLOCK_TIME = re.compile(r"\d{1,2}:\d{2}")
AMOUNT = re.compile(r"[£$€]?\s?(\d[\d,]*(?:\.\d+)?)")
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def spoken(kind: str, value: str) -> list[str]:
    """How people say a date or time beside a message's own date ("Sat 3rd", "quarter to 1"), as r3-checks'
    answers.py says it. Only a key's evidence records are searched for it, so it names nothing on its own."""
    if kind == "date":
        day = datetime.fromisoformat(value)
        suffix = "th" if 10 <= day.day <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
        ordinal = f"{day.day}{suffix}"
        weekday = WEEKDAYS[day.weekday()]
        return [f"{weekday[:3]} {ordinal}", f"{weekday} {ordinal}", f"{weekday} the {ordinal}"]
    hour, minute = (int(p) for p in value.split(":"))
    twelve, after = hour % 12 or 12, (hour + 1) % 12 or 12
    said = {30: [f"half {twelve}", f"half past {twelve}"], 15: [f"quarter past {twelve}"], 45: [f"quarter to {after}"]}
    return said.get(minute, [])


def written_forms(form: str) -> list[str]:
    """Every way a record may write one key form: a date, time, amount or count in each of its written and spoken
    forms (r3-checks' text.py), anything else as it is."""
    form = form.strip()
    try:
        if ISO_DATE.fullmatch(form):
            return [*text_.date_forms(form), *spoken("date", form)]
        if CLOCK_TIME.fullmatch(form):
            return [*text_.time_forms(form), *spoken("time", form)]
        amount = AMOUNT.fullmatch(form)
        if amount:
            number = float(amount.group(1).replace(",", ""))
            out = [form, *text_.money_forms(number)]
            # money_forms leaves out "12,550", and setup_gates.normalise joins only space-grouped thousands.
            return [*out, f"{int(number):,}", *text_.count_forms(int(number))] if number == int(number) else out
    except ValueError:
        pass
    return [form]


def widened(plan: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The key slots with each value form in all its written forms, so coverage can check a key whose record says
    "Sat 3rd" or "£4.2k" for 2026-01-03 or 4200. The v2 matching (setup_gates) is unchanged."""
    out = {}
    for qid, slot in plan.items():
        forms = [w for f in slot.get("value_forms") or [] for w in written_forms(str(f))]
        out[qid] = {**slot, "value_forms": list(dict.fromkeys(forms))} if forms else dict(slot)
    return out


def readable(record: dict[str, Any]) -> str:
    """What a contestant can read of a record: the same rendering every text-fed row gets (header, text and the
    native file's fields, memory_r3.context_text), so the checker never looks for a value a row was not sent."""
    return r3.context_text(record) if record else ""


def unchecked(
    found: list[setup_.Needle], plan: dict[str, dict[str, Any]], corpus: dict[str, dict[str, Any]]
) -> dict[str, int]:
    """Why each answerable key coverage cannot check is left out, by count."""
    reasons: dict[str, int] = {}
    for needle in found:
        if needle.checkable:
            continue
        slot = plan[needle.id]
        texts = [readable(corpus.get(str(r), {})) for r in slot.get("evidence") or []]
        if not slot.get("value_forms"):
            reason = "the key has no value form"
        elif not any(t.strip() for t in texts):
            reason = "no evidence record has text"
        else:
            reason = "no evidence record writes the value in any known form (a reply that only confirms it: 'Paid.')"
        reasons[reason] = reasons.get(reason, 0) + 1
    return reasons


def unit_coverage(
    found: list[setup_.Needle],
    plan: dict[str, dict[str, Any]],
    records: dict[str, str],
    unit_of: dict[str, str],
    by_unit: dict[str, list[str]],
) -> list[dict[str, Any]]:
    """Coverage for an extraction store (coordinator amendment, 2026-12-05, review FIND-2): each key is matched only
    against the memories of its own evidence units (their `rid`), with every form of each component, not only the
    forms the record spells literally, and no anchor. Mem0 rewrites "18:30" as "6:30" and splits a note into several
    memories; a store-wide match of short forms ("55", "6:30") would hit unrelated memories instead. Every component
    must still be held. `records` is the normalised rendering by record id, used to keep the same checkable
    components as the store-wide needles."""
    rows = []
    for needle in found:
        hits: list[bool] = []
        if needle.checkable:
            slot = plan[needle.id]
            evidence = [str(r) for r in slot.get("evidence") or []]
            units = {unit_of[r] for r in evidence if r in unit_of}
            text = setup_.normalise(" \n ".join(m for u in sorted(units) for m in by_unit.get(u, [])))
            if needle.components:
                groups = [list(slot["value_forms"])] if slot.get("value_forms") else []
                groups = groups or [list(c.get("forms") or []) for c in slot.get("components") or [] if c.get("forms")]
                held_by = [records.get(r, "") for r in evidence]
                for group in groups:
                    forms = [setup_.Form.of(f) for f in group]
                    if any(f.spots(r) for f in forms for r in held_by):
                        hits.append(any(f.spots(text) for f in forms))
            else:
                hits = needle.held([text])
        rows.append(
            {
                "id": needle.id,
                "type": needle.type,
                "components": len(hits),
                "unchecked_components": needle.dropped,
                "checkable": needle.checkable,
                "hit": all(hits) and bool(hits),
            }
        )
    return rows


def rescored(result: dict[str, Any], per_key: list[dict[str, Any]], config: setup_.GateConfig) -> dict[str, Any]:
    """judge_store's result with its coverage gate taken from `per_key` (the per-unit match)."""
    checkable = [k for k in per_key if k["checkable"]]
    hits = sum(k["hit"] for k in checkable)
    share = hits / len(checkable) if checkable else 0.0
    gate = {
        "ok": bool(checkable) and share >= config.coverage_min,
        "detail": f"{hits} of {len(checkable)} answerable keys stored ({share:.0%}, bar {config.coverage_min:.0%}), "
        "matched per evidence unit",
    }
    reason = config.waiver(result["row"], "coverage")
    if not gate["ok"] and reason:
        gate |= {"ok": True, "waived": reason}
    result["gates"]["coverage"] = gate
    result |= {"hits": hits, "share": round(share, 3), "per_key": per_key}
    result["passed"] = all(g["ok"] for g in result["gates"].values())
    return result


def unit_ids(corpus: list[dict[str, Any]]) -> dict[str, str]:
    """Record id to the id of the add it went in with (memory_r3.units, the `rid` each Mem0 add carries)."""
    return {r: u["id"] for u in r3.units(corpus) for r in u["records"]}

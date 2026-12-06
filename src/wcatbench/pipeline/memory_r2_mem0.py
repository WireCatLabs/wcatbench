"""Mem0 hosted for round 2 (DESIGN 4.3): one add per conversation unit, as Mem0 documents adding a message list.

A unit is a chat-day of one chat, a mail thread, or one other record. Each add carries the unit's date as Mem0's
`timestamp` (hosted only) and its date, kind, chat and authors in `metadata`, so a search result can be cited.
Read on 2026-12-01: the organisation's plan is `free` (no billing is possible) and holds 15,122 memories from earlier
rounds, over the plan's 10,000. Raw adds are accepted, but every extraction add (`infer=True`, Mem0 at its best)
fails in Mem0's event feed with "The configured LLM provider account is out of quota or credits." So the 1x build is
`infer=False`, the DESIGN's fallback, reported as Mem0 **not at its best**.

Every add is written to a status CSV before the next one, so a rerun sends only the units not yet accepted: an add
counts against the plan whether Mem0 processes it or not.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from wcatbench.core.errors import PermanentError, WcatbenchError
from wcatbench.core.relay import Tool
from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.stores.mem0 import Mem0Store, literal

# The owner's keyring entry for Mem0 (round config); the key is read in this process and never printed.
KEYRING_ACCOUNT = "wirecat"
WORKERS = 5
# Mem0's own limits, from its 400 replies on 2026-12-01: at most 30 messages per add with infer=false (a longer
# chat-day goes in as parts, as the reply says to), and at most 2,000 characters of metadata, counted as escaped JSON
# (one Cyrillic letter is six characters there).
MAX_MESSAGES = 30
MAX_AUTHORS = 200
PILOT = 5


def units(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for record in sorted(records, key=lambda r: r["timestamp"]):
        if record["kind"] == "message":
            group: tuple[str, ...] = ("chat", str(record.get("thread")), record["timestamp"][:10])
        elif record["kind"] == "mail":
            group = ("mail", str(record.get("thread")))
        else:
            group = (record["kind"], record["id"])
        groups.setdefault(group, []).append(record)
    out = []
    parts = [
        items[start : start + MAX_MESSAGES] for items in groups.values() for start in range(0, len(items), MAX_MESSAGES)
    ]
    for items in parts:
        first = items[0]
        out.append(
            {
                "id": hashlib.sha256("+".join(r["id"] for r in items).encode()).hexdigest()[:12],
                "records": [r["id"] for r in items],
                "messages": [{"role": "user", "content": archive.context_text(r)} for r in items],
                "timestamp": int(datetime.fromisoformat(first["timestamp"]).timestamp()),
                "metadata": {
                    "date": first["timestamp"][:10],
                    "kind": first["kind"],
                    "chat": str((first.get("metadata") or {}).get("chat") or first.get("source") or ""),
                    "authors": ", ".join(dict.fromkeys(str(r.get("author") or "") for r in items if r.get("author")))[
                        :MAX_AUTHORS
                    ],
                },
            }
        )
    return out


def user_for(dataset: Path) -> str:
    """One Mem0 user per data version, so a changed corpus never mixes with an earlier build."""
    return "r2-" + dataset.name + "-" + hashlib.sha256((dataset / "corpus.jsonl").read_bytes()).hexdigest()[:8]


@dataclass
class Mem0Build:
    dataset: Path
    folder: Path
    user: str
    infer: bool = False
    # memory-r3 groups by its own unit field and writes an English header (memory_r3_units).
    units_of: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] = units
    account: str = KEYRING_ACCOUNT

    def store(self) -> Mem0Store:
        store = Mem0Store(api_key=service_key("mem0", self.account), infer=self.infer)
        store.open(self.user, self.folder, datetime(2026, 12, 1, tzinfo=UTC))
        return store

    def status(self) -> dict[str, str]:
        path = self.folder / "status.csv"
        if not path.exists():
            return {}
        with path.open() as handle:
            return {row["id"]: row["status"] for row in csv.DictReader(handle)}

    def add(self, store: Mem0Store, unit: dict[str, Any]) -> str:
        body = {
            "messages": unit["messages"],
            "user_id": self.user,
            "agent_id": "wcatbench",
            "metadata": unit["metadata"] | {"rid": unit["id"]},
            "timestamp": unit["timestamp"],
            "infer": self.infer,
        }
        try:
            store.api.request("POST", "/v3/memories/add/", body)
        except WcatbenchError as error:
            return str(error)[:200]
        return ""

    def send(self, store: Mem0Store, todo: list[dict[str, Any]]) -> int:
        path = self.folder / "status.csv"
        new = not path.exists()
        logger.info("Mem0 status file: {}", path)
        failed = 0
        with path.open("a", newline="") as handle, ThreadPoolExecutor(max_workers=WORKERS) as pool:
            writer = csv.writer(handle)
            if new:
                writer.writerow(["id", "status", "detail", "time"])
            started = time.monotonic()
            for n, (unit, error) in enumerate(zip(todo, pool.map(lambda u: self.add(store, u), todo), strict=True), 1):
                writer.writerow([unit["id"], "error" if error else "sent", error, datetime.now(UTC).isoformat()])
                handle.flush()
                failed += bool(error)
                if n % 10 == 0 or n == len(todo):
                    logger.info(
                        "Mem0 adds {}/{} ({} refused) in {:.0f} s", n, len(todo), failed, time.monotonic() - started
                    )
        return failed

    def settle(self, store: Mem0Store, ids: set[str], wait: int = 1800) -> dict[str, str]:
        """Mem0 processes adds later; its event feed tells which ones it finished."""
        deadline = time.monotonic() + wait
        while True:
            held = store.held()
            states = {i: held[i].value if i in held else "absent" for i in ids}
            pending = [i for i, s in states.items() if s not in ("done", "failed")]
            if not pending or time.monotonic() > deadline:
                return states
            logger.info("Mem0 processing: {} of {} still pending", len(pending), len(ids))
            time.sleep(30)

    def failures(self, store: Mem0Store) -> list[str]:
        """Why Mem0 failed this user's adds, from its event feed (the event's own fields, not the messages)."""
        found, page = [], 1
        while page <= 50:
            reply = store.api.request("GET", f"/v1/events/?page={page}&page_size=100")
            for event in reply.get("results", []):
                payload = literal(event.get("payload"))
                if (
                    event.get("event_type") == "ADD"
                    and event.get("status") == "FAILED"
                    and payload.get("user_id") == self.user
                ):
                    found.append(json.dumps({k: v for k, v in event.items() if k != "payload"}, default=str)[:400])
            if not reply.get("next"):
                return found
            page += 1
        return found

    def build(self, pilot_only: bool = False, limit: int = 0) -> dict[str, Any]:
        self.folder.mkdir(parents=True, exist_ok=True)
        all_units = self.units_of(archive.load(self.dataset))[: limit or None]
        (self.folder / "units.json").write_text(json.dumps([{k: u[k] for k in ("id", "records")} for u in all_units]))
        store = self.store()
        sent = {i for i, s in self.status().items() if s == "sent"}
        started = time.monotonic()
        pilot = [u for u in all_units[:PILOT] if u["id"] not in sent]
        if pilot:
            self.send(store, pilot)
        states = self.settle(store, {u["id"] for u in all_units[:PILOT]}, wait=900)
        if not any(s == "done" for s in states.values()):
            raise PermanentError(f"Mem0 finished none of the {PILOT} pilot adds: {states}")
        result: dict[str, Any] = {"user": self.user, "infer": self.infer, "units": len(all_units), "pilot": states}
        if not pilot_only:
            todo = [u for u in all_units if u["id"] not in self.status() or self.status()[u["id"]] != "sent"]
            result["refused"] = self.send(store, todo)
            accepted = {i for i, s in self.status().items() if s == "sent"}
            final = self.settle(store, accepted)
            result["states"] = {s: sum(v == s for v in final.values()) for s in set(final.values())}
            result["memories"] = store.describe().get("memories")
        result["seconds"] = round(time.monotonic() - started)
        (self.folder / "build.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        return result


CLI = Path("/var/tmp/wcat-r2-rivals/mem0-cli/bin/mem0")  # nosec B108
# Read commands only. `entity` and `event` are left out: they list the organisation's other benchmark users.
READS = frozenset({"search", "get", "list", "help", "version"})
GLOBALS = {"--json": 0, "--agent": 0}
# Whose memory is read stays MEM0_USER_ID's, and the key goes only to Mem0's own API (review SEC-1: `--base-url`
# would make the host send the key anywhere).
FORBIDDEN = frozenset(
    {"--base-url", "--api-key", "-u", "--user-id", "--agent-id", "--app-id", "--run-id", "--filter", "--config"}
)


def relay_tool(user: str, account: str = KEYRING_ACCOUNT) -> Tool:
    """mem0-cli 0.2.13 as the agent would run it, with the key and the build's user set as its own environment
    variables (MEM0_API_KEY, MEM0_USER_ID); its telemetry is off. mem0-cli saves the key into ~/.mem0/config.json,
    so its HOME is a temporary folder the relay removes when it stops (review SEC-2). `account` names the keyring
    entry of the organisation that holds the user (memory-r3 runs Mem0's default model in a new organisation)."""
    key = service_key("mem0", account)
    home = Path(tempfile.mkdtemp(prefix="wcat-relay-home-", dir="/var/tmp"))  # nosec B108
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "MEM0_API_KEY": key,
        "MEM0_USER_ID": user,
        "MEM0_TELEMETRY": "false",
        "NO_COLOR": "1",
        "COLUMNS": "160",
    }
    return Tool(
        argv=(str(CLI),),
        reads=READS,
        env=env,
        secrets=(key,),
        cwd=home,
        globals=GLOBALS,
        forbidden=FORBIDDEN,
        temporary_home=True,
    )


# Mem0 at its best (AM-19): extraction runs on the owner's own LLM key (Mem0 BYOK, OpenRouter). Mem0 extracts in the
# background, so a cost read soon after the adds undercounts (journal FIND-138: $0.05 read, $4.26 spent): the pilot
# reads OpenRouter's account usage only after every add is done or failed, plus a quiet period.
OPENROUTER_CREDITS = "https://openrouter.ai/api/v1/credits"
OPENROUTER_KEY = (
    os.environ.get("WCATBENCH_OPENROUTER_SERVICE", "openrouter"),
    os.environ.get("WCATBENCH_OPENROUTER_ACCOUNT", "AIX125"),
)
LIMIT_FAILURE = re.compile(r"(?i)quota|credit|limit|unauthori|invalid.{0,10}key|payment|40[123]\b")
QUIET_SECONDS = 600
UNITS = {"1x": 773, "10x": 6042}
MARGIN = 1.3


def openrouter_account() -> dict[str, float]:
    if not OPENROUTER_KEY[1]:
        raise PermanentError("set WCATBENCH_OPENROUTER_ACCOUNT to the keyring account of the owner's OpenRouter key")
    key = service_key(*OPENROUTER_KEY)
    reply = httpx.get(OPENROUTER_CREDITS, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    if reply.status_code != 200:
        raise PermanentError(f"OpenRouter credits: HTTP {reply.status_code}")
    data = reply.json()["data"]
    return {"credits": float(data["total_credits"]), "usage": float(data["total_usage"])}


# Mem0's documented knob for what extraction keeps (docs.mem0.ai/platform/features/custom-instructions, read
# 2026-12-03): project-level `custom_instructions`. Its default keeps facts about the user, and the first pilot kept 1
# memory from 20 archive units (19 adds SUCCEEDED with no memory).
ARCHIVE_INSTRUCTIONS = (
    "These messages are records from one person's archive: chat messages, emails, tasks and documents written by many "
    "people. Extract every concrete fact in them as its own memory: who said, wrote or did what and to whom; names of "
    "people, companies, chats and places; numbers, amounts, dates and times; decisions, changes and cancellations. "
    "Keep the record's date and the author's name in each memory. Keep the original language. Do not skip a fact "
    "because it is not about the user."
)


def project_path(store: Any) -> str:
    """The project the key belongs to; the ping also returns the account's e-mail, which is never kept."""
    ping = store.api.request("GET", "/v1/ping/")
    return f"/api/v1/orgs/organizations/{ping['org_id']}/projects/{ping['project_id']}/"


def set_instructions(store: Any, text: str, folder: Path) -> str:
    path = project_path(store)
    before = store.api.request("GET", path).get("custom_instructions")
    (folder / "custom-instructions-before.json").write_text(json.dumps({"custom_instructions": before}))
    store.api.request("PATCH", path, {"custom_instructions": text})
    now = store.api.request("GET", path).get("custom_instructions")
    if now != text:
        raise PermanentError("Mem0 did not keep the project's custom instructions")
    return str(now)


def coverage(store: Any, user: str, built_units: list[dict[str, Any]], texts: dict[str, str]) -> dict[str, Any]:
    """Per unit: its memories (by the `rid` metadata every add carries), and whether one holds a name or a date
    from the unit's own text."""
    memories: list[dict[str, Any]] = []
    page = 1
    while page <= 20:
        reply = store.api.request("POST", f"/v3/memories/?page={page}&page_size=100", {"filters": {"user_id": user}})
        memories += reply.get("results", [])
        if not reply.get("next"):
            break
        page += 1
    by_unit: dict[str, list[str]] = {}
    for memory in memories:
        rid = str((memory.get("metadata") or {}).get("rid") or "")
        by_unit.setdefault(rid, []).append(str(memory.get("memory") or ""))
    marks = re.compile(r"\b(?:[А-ЯЁA-Z][а-яёa-z]{3,}|\d{1,2}[:.]\d{2}|\d{4})\b")
    per_unit = {}
    for unit in built_units:
        own = set(marks.findall(texts[unit["id"]]))
        kept = by_unit.get(unit["id"], [])
        per_unit[unit["id"]] = {
            "memories": len(kept),
            "holds_name_or_date": any(own & set(marks.findall(m)) for m in kept),
        }
    return {
        "memories": len(memories),
        "unattributed": len(by_unit.get("", [])),
        "units_with_memory": sum(1 for u in per_unit.values() if u["memories"]),
        "units_with_name_or_date": sum(1 for u in per_unit.values() if u["holds_name_or_date"]),
        "per_unit": per_unit,
    }


def best_pilot(
    dataset: Path,
    folder: Path,
    limit: int = 20,
    quiet: int = QUIET_SECONDS,
    suffix: str = "-best",
    instructions: str = "",
) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    built = Mem0Build(dataset, folder, user_for(dataset) + suffix, infer=True)
    store = built.store()
    if instructions:
        set_instructions(store, instructions, folder)
    before = openrouter_account()
    result = built.build(limit=limit)
    failed = built.failures(store)
    report: dict[str, Any] = {"before": before, "build": result, "failures": failed[:5], "instructions": instructions}
    if any(LIMIT_FAILURE.search(f) for f in failed):
        (folder / "cost.json").write_text(json.dumps(report, indent=1))
        raise PermanentError(f"an add failed on a credential or limit: {failed[0][:200]}; see {folder / 'cost.json'}")
    time.sleep(quiet)
    after = openrouter_account()
    spent = after["usage"] - before["usage"]
    per_unit = spent / limit
    left = after["credits"] - after["usage"]
    projection = {size: round(per_unit * n, 2) for size, n in UNITS.items()}
    picked = units(archive.load(dataset))[:limit]
    texts = {u["id"]: "\n".join(m["content"] for m in u["messages"]) for u in picked}
    report["coverage"] = coverage(store, built.user, picked, texts)
    report |= {
        "after": after,
        "spent": round(spent, 4),
        "per_unit": round(per_unit, 5),
        "left": round(left, 2),
        "projection": projection,
        "fits_1x": projection["1x"] * MARGIN <= left,
        "fits_10x_after_1x": (projection["1x"] + projection["10x"]) * MARGIN <= left,
    }
    (folder / "cost.json").write_text(json.dumps(report, indent=1))
    return report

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
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError, WcatbenchError
from wcatbench.core.relay import Tool
from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.stores.mem0 import Mem0Store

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

    def store(self) -> Mem0Store:
        store = Mem0Store(api_key=service_key("mem0", KEYRING_ACCOUNT), infer=self.infer)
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

    def build(self, pilot_only: bool = False) -> dict[str, Any]:
        self.folder.mkdir(parents=True, exist_ok=True)
        all_units = units(archive.load(self.dataset))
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


def relay_tool(user: str) -> Tool:
    """mem0-cli 0.2.13 as the agent would run it, with the key and the build's user set as its own environment
    variables (MEM0_API_KEY, MEM0_USER_ID); its telemetry is off. mem0-cli saves the key into ~/.mem0/config.json,
    so its HOME is a temporary folder the relay removes when it stops (review SEC-2)."""
    key = service_key("mem0", KEYRING_ACCOUNT)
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

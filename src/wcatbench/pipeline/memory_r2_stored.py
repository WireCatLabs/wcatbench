"""What each memory-r2 contestant stores, read from the store itself (setup_gates coverage and volume).

Never what the build sent: units.json, status.csv and openviking/files are inputs, and reading them would pass a
store whose extraction kept nothing (Mem0 at its best kept 1 and then 4 of 20 units). Local stores are read
read-only (sqlite `immutable=1`, Graphiti's graph from a copy); hosted ones through their list calls, with the key
resolved in-process and nothing from a reply printed. A kind with no exporter fails the gate (fail closed).
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_r2_basic_memory as bm_
from wcatbench.pipeline import memory_r2_graphiti as graphiti_
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline import memory_r2_mem0 as mem0_
from wcatbench.pipeline import memory_r2_mempalace as mempalace_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline import memory_r2_supermemory as sm_
from wcatbench.pipeline import memory_r2_zep as zep_
from wcatbench.pipeline.setup_gates import Exported
from wcatbench.stores.mem0 import Mem0Store

# FTS shadow tables repeat the content table's text; counting both would double the volume.
SHADOW = ("_data", "_idx", "_docsize", "_config", "_content", "_segments", "_segdir", "_stat")
WORKERS = 6
# Supermemory's free plan answered "API key rate limit exceeded" at 6 calls at a time (2026-12-04).
HOSTED_WORKERS = 2
MEM0_DEPTH = 2000
LIMITED = re.compile(r"(?i)rate limit|too many requests|\b429\b")


def files(root: Path, suffixes: tuple[str, ...] = ()) -> list[str]:
    """Every text file (no NUL byte in its head), or only these suffixes."""
    out = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if suffixes and path.suffix.lower() not in suffixes:
            continue
        data = path.read_bytes()
        if b"\0" not in data[:4096]:
            out.append(data.decode(errors="replace"))
    return out


def sqlite_rows(database: Path) -> list[str]:
    """Each row's text columns joined: a message, a memory, a chunk. `immutable=1` writes no -wal or -shm, so the
    folder digests preflight and G0 compare stay as they were."""
    db = sqlite3.connect(f"file:{database}?mode=ro&immutable=1", uri=True)
    try:
        tables = [
            name
            for name, sql in db.execute("SELECT name, coalesce(sql, '') FROM sqlite_master WHERE type = 'table'")
            if not name.startswith("sqlite_") and "VIRTUAL TABLE" not in sql.upper() and not name.endswith(SHADOW)
        ]
        out = []
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            for row in db.execute(f"SELECT * FROM {quoted}"):  # noqa: S608  # nosec B608
                text = " ".join(v for v in row if isinstance(v, str) and len(v) > 2)
                if text:
                    out.append(text)
        return out
    finally:
        db.close()


def wcat(store: Path) -> Exported:
    databases = sorted((store / "home").rglob("wirecat.db"))
    if not databases:
        raise FileNotFoundError(f"no wirecat.db under {store / 'home'}")
    return Exported([r for d in databases for r in sqlite_rows(d)], "sqlite rows of wirecat.db")


def ceiling(store: Path) -> Exported:
    return Exported(files(store / "archive"), "files of the export")


def memory_bank(store: Path) -> Exported:
    return Exported(files(store / "curated"), "files of the curated bank and AGENTS.md")


def mempalace(root: Path) -> Exported:
    palace = sorted((root / "home").rglob("chroma.sqlite3"))
    if not palace:
        raise FileNotFoundError(f"no chroma.sqlite3 under {root / 'home'}")
    return Exported([r for d in palace for r in sqlite_rows(d)], "sqlite rows of the palace")


def basic_memory(root: Path) -> Exported:
    return Exported(files(root / "home" / "basic-memory", (".md",)), "notes of the project")


def openviking(root: Path) -> Exported:
    # data/viking holds the resources as the server stores and serves them; files/ is what the build added.
    return Exported(files(root / "data" / "viking"), "resources of the server's data folder")


def graphiti(root: Path) -> Exported:
    """From a copy: the embedded FalkorDB rewrites graph.db when it closes."""
    with tempfile.TemporaryDirectory(prefix="wcat-graphiti-export-", dir="/var/tmp") as scratch:  # nosec B108
        shutil.copy2(root / "graph.db", Path(scratch) / "graph.db")
        done = subprocess.run(  # noqa: S603  # nosec B603
            [str(graphiti_.PYTHON), "-I", str(graphiti_.SCRIPT), "export"],
            env=graphiti_.env(Path(scratch)) | {"HOME": scratch},
            cwd=scratch,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
    if done.returncode:
        raise RuntimeError(f"graphiti export failed ({done.returncode}): {done.stderr[-300:]}")
    items = [str(json.loads(line)["text"]) for line in done.stdout.splitlines() if line.startswith("{")]
    return Exported(items, "episodes, facts and node summaries of the graph")


def hindsight(root: Path) -> Exported:
    """Memories and the stored chunks of every document, as recall shows them. Starts the server if it is down and
    stops it after."""
    started = not hindsight_.live()
    hindsight_.start(root)
    client = hindsight_.api()
    try:
        items: list[str] = []
        offset = 0
        while True:
            page = client.request("GET", hindsight_.bank_path(f"/memories/list?limit=1000&offset={offset}"))
            rows = page.get("items") or page.get("memories") or []
            items += [str(r.get("text") or "") for r in rows]
            offset += len(rows)
            if not rows or offset >= int(page.get("total") or 0):
                break
        documents: list[str] = []
        offset = 0
        while True:
            page = client.request("GET", hindsight_.bank_path(f"/documents?limit=1000&offset={offset}"))
            rows = page.get("items") or page.get("documents") or []
            documents += [str(r["id"]) for r in rows]
            offset += len(rows)
            if not rows or offset >= int(page.get("total") or 0):
                break

        def chunks(document: str) -> list[str]:
            reply = client.request("GET", hindsight_.bank_path(f"/documents/{document}/chunks"))
            listed = reply.get("items") or reply.get("chunks") or [] if isinstance(reply, dict) else reply
            return [str(c.get("text") or c.get("chunk_text") or "") for c in listed]

        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for found in pool.map(chunks, documents):
                items += found
    finally:
        client.close()
        if started:
            hindsight_.stop(root)
    return Exported([i for i in items if i], "memories and document chunks through its API", len(documents))


def mem0(user: str) -> Exported:
    store = Mem0Store(api_key=service_key("mem0", mem0_.KEYRING_ACCOUNT), infer=False)
    store.open(user, Path(tempfile.gettempdir()), datetime.now(UTC))

    def window(start: datetime, end: datetime) -> list[str]:
        """Mem0 pages no deeper than 2,000 memories (HTTP 400 at 10x, 2026-12-04): a fuller window is split in two
        by created_at (docs.mem0.ai, get memories, v3 filters)."""
        when = {"created_at": {"gte": start.isoformat(), "lt": end.isoformat()}}
        body = {"filters": {"AND": [{"user_id": user}, when]}, "show_expired": True}
        out: list[str] = []
        page = 1
        while True:
            reply = store.api.request("POST", f"/v3/memories/?page={page}&page_size=100", body)
            if page == 1 and int(reply.get("count") or 0) > MEM0_DEPTH and end - start > timedelta(seconds=1):
                middle = start + (end - start) / 2
                return window(start, middle) + window(middle, end)
            out += [str(m.get("memory") or "") for m in reply.get("results", [])]
            if not reply.get("next"):
                return out
            page += 1

    try:
        items = window(datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC))
    finally:
        store.close()
    return Exported(items, "memories through its list call")


def cli_json(argv: list[str], env: dict[str, str], key: str) -> Any:
    for wait in (5, 15, 30, 60, 0):
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=300, check=False)  # noqa: S603  # nosec B603
        if not done.returncode or not LIMITED.search(done.stdout + done.stderr) or not wait:
            break
        time.sleep(wait)
    if done.returncode:
        raise RuntimeError(f"{Path(argv[-1]).name} exited {done.returncode}: {done.stderr.replace(key, '***')[-200:]}")
    out = done.stdout
    start = min((i for i in (out.find("{"), out.find("[")) if i >= 0), default=-1)
    return json.loads(out[start:]) if start >= 0 else None


def strings(value: Any, keys: tuple[str, ...]) -> list[str]:
    """Every text under these field names, at any depth of a CLI's JSON."""
    if isinstance(value, dict):
        own = [str(value[k]) for k in keys if isinstance(value.get(k), str) and value[k]]
        return own + [s for k, v in value.items() if k not in keys for s in strings(v, keys)]
    if isinstance(value, list):
        return [s for v in value for s in strings(v, keys)]
    return []


def listed(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        for name in ("documents", "items", "results", "data", "episodes", "edges", "nodes", "memories"):
            if isinstance(value.get(name), list):
                return [v for v in value[name] if isinstance(v, dict)]
    return []


def supermemory(root: Path, size: str) -> Exported:
    key = service_key("supermemory", sm_.KEYRING_ACCOUNT)
    with tempfile.TemporaryDirectory(prefix="wcat-sm-export-", dir="/var/tmp") as home:  # nosec B108
        env = sm_.env(Path(home), key, size)
        base = [str(sm_.NODE), str(sm_.CLI)]
        documents: list[dict[str, Any]] = []
        page = 1
        while True:
            found = listed(cli_json([*base, "docs", "list", "--limit", "100", "--page", str(page), "--json"], env, key))
            documents += found
            if len(found) < 100:
                break
            page += 1
        ids = [str(d.get("id") or d.get("customId") or "") for d in documents]

        def chunks(document: str) -> list[str]:
            reply = cli_json([*base, "docs", "chunks", document, "--json"], env, key)
            return strings(reply, ("content", "text", "chunk"))

        items = strings(documents, ("content", "summary", "memory", "text"))
        if documents and all(isinstance(d.get("content"), str) and d["content"] for d in documents):
            return Exported(items, "documents with their content through its CLI", len(documents))
        with ThreadPoolExecutor(max_workers=HOSTED_WORKERS) as pool:
            for found_chunks in pool.map(chunks, [i for i in ids if i]):
                items += found_chunks
    return Exported(items, "documents and their chunks through its CLI", len(documents))


def zep(root: Path) -> Exported:
    key = service_key("zep", zep_.KEYRING_ACCOUNT)
    user = zep_.user_of(root)
    items: list[str] = []
    with tempfile.TemporaryDirectory(prefix="wcat-zep-export-", dir="/var/tmp") as home:  # nosec B108
        env = zep_.env(Path(home), key)
        for noun, fields in (("episode", ("content",)), ("edge", ("fact",)), ("node", ("summary", "name"))):
            cursor = ""
            for _ in range(1000):
                argv = [str(zep_.CLI), noun, "list", "--user", user, "--limit", "100", "-o", "json"]
                reply = cli_json([*argv, *(["--cursor", cursor] if cursor else [])], env, key)
                found = listed(reply)
                items += strings(found, fields)
                cursor = (
                    str((reply or {}).get("next_cursor") or (reply or {}).get("cursor") or "")
                    if isinstance(reply, dict)
                    else ""
                )
                if not found or not cursor:
                    break
    return Exported(items, "episodes, edges and nodes through zepctl")


def exporters(stores: Path, size: str, dataset: Path, wcat_store: Path) -> dict[str, Callable[[], Exported]]:
    """By row kind. `gate-key` and `gate-none` are controls with no store; the round config exempts them."""
    return {
        "wcat": lambda: wcat(wcat_store),
        "archive": lambda: ceiling(stores / "ceiling"),
        "memory-bank": lambda: memory_bank(stores / "memory-bank"),
        "mempalace": lambda: mempalace(mempalace_.root_for(size)),
        "basic-memory": lambda: basic_memory(bm_.root_for(size)),
        "openviking": lambda: openviking(viking.root_for(size)),
        "graphiti": lambda: graphiti(graphiti_.root_for(size)),
        "hindsight": lambda: hindsight(hindsight_.root_for(size)),
        "mem0": lambda: mem0(mem0_.user_for(dataset) + "-raw"),
        "supermemory": lambda: supermemory(sm_.root_for(size), size),
        "zep": lambda: zep(zep_.root_for(size)),
        # zep-b reads the store zep-a built (AM-23).
        "zep-context": lambda: zep(zep_.root_for(size)),
    }

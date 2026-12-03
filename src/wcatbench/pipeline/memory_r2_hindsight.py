"""Hindsight 1.3.0 for round 2: its own server on this machine, the archive retained as the conversation units Mem0
and OpenViking get, one item per unit with its date as Hindsight's `timestamp`.

At its best for a Russian archive, from its own docs (read 2026-12-02; rivals/PLAN.md in the round folder): the LLM
is the `openai-codex` provider with that provider's default model, on the Codex subscription; embeddings and the
reranker are the multilingual models the multilingual page recommends, since the defaults do not cover Russian; the
keyword index uses PostgreSQL's Russian dictionary. Extraction mode, observations and the embedded Postgres stay at
their defaults; the decision model stays off, as in open-source Hindsight by default.

The Codex sign-in is the owner's own file, read in place and never copied: Hindsight re-reads it under a file lock
before a refresh and writes a refreshed token back atomically (providers/codex_auth.py), so no second copy of the
refresh token exists.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess  # nosec B404
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.core.http import JsonApi
from wcatbench.core.relay import Tool
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline.memory_r2_mem0 import units

HOME = Path(os.environ.get("WCATBENCH_HINDSIGHT_HOME", "/var/tmp/wcat-r2-rivals/hindsight-1.3.0"))  # nosec B108
VENV = HOME / "venv"
CLI = HOME / "hindsight-linux-amd64"
MODELS = HOME / "hf"
VERSION = "1.3.0"
PORT = 18910
URL = f"http://127.0.0.1:{PORT}"
BANK = "me"
WIDTH = 5
SETTINGS = {
    "llm_provider": "openai-codex",
    "llm_model": "gpt-5.6-luna",
    "embeddings": "BAAI/bge-m3",
    "reranker": "BAAI/bge-reranker-v2-m3",
    "text_search": "native",
    "text_search_language": "russian",
}
STORE_ROOT = Path(os.environ.get("WCATBENCH_HINDSIGHT_STORES", "/var/tmp/wcat-r2-rivals/stores"))  # nosec B108
CODEX_HOME = Path.home() / ".codex"
BATCH = 10


def root_for(size: str) -> Path:
    return STORE_ROOT / size / "hindsight"


def paths(root: Path) -> dict[str, Path]:
    names = {"pid": "server.pid", "log": "server.log", "status": "status.csv"}
    return {"home": root / "home"} | {key: root / name for key, name in names.items()}


def server_env(root: Path) -> dict[str, str]:
    return {
        "PATH": f"{VENV / 'bin'}:/usr/bin:/bin",
        "HOME": str(paths(root)["home"]),
        "TZ": "UTC",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "HF_HOME": str(MODELS),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HINDSIGHT_API_HOST": "127.0.0.1",
        "HINDSIGHT_API_PORT": str(PORT),
        "HINDSIGHT_API_LLM_PROVIDER": SETTINGS["llm_provider"],
        "HINDSIGHT_API_LLM_MODEL": SETTINGS["llm_model"],
        "HINDSIGHT_API_LLM_CODEX_HOME": str(CODEX_HOME),
        # Its default of 32 calls at once is what made Codex refuse OpenViking's summaries (round config AM-6).
        "HINDSIGHT_API_LLM_MAX_CONCURRENT": str(WIDTH),
        "HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT": str(WIDTH),
        "HINDSIGHT_API_CONSOLIDATION_LLM_MAX_CONCURRENT": str(WIDTH),
        "HINDSIGHT_API_REFLECT_LLM_MAX_CONCURRENT": str(WIDTH),
        "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "local",
        "HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL": SETTINGS["embeddings"],
        "HINDSIGHT_API_RERANKER_PROVIDER": "local",
        "HINDSIGHT_API_RERANKER_LOCAL_MODEL": SETTINGS["reranker"],
        # The same results in the same order, 57 s a recall instead of 99 s on this CPU (AM-11 addendum).
        "HINDSIGHT_API_RERANKER_LOCAL_BUCKET_BATCHING": "true",
        "HINDSIGHT_API_TEXT_SEARCH_EXTENSION": SETTINGS["text_search"],
        "HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE": SETTINGS["text_search_language"],
    }


def live() -> bool:
    try:
        return httpx.get(f"{URL}/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def start(root: Path) -> None:
    if live():
        return
    p = paths(root)
    p["home"].mkdir(parents=True, exist_ok=True)
    with p["log"].open("ab") as log:
        process = subprocess.Popen(  # noqa: S603  # nosec B603
            [str(VENV / "bin" / "hindsight-api"), "--no-access-log"],
            env=server_env(root),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            cwd=p["home"],
            start_new_session=True,
        )
    p["pid"].write_text(str(process.pid))
    for _ in range(300):
        if live():
            return
        if process.poll() is not None:
            break
        time.sleep(2)
    raise PermanentError(f"Hindsight did not start; see {p['log']}")


def stop(root: Path) -> None:
    pid_file = paths(root)["pid"]
    if pid_file.exists():
        with suppress(ProcessLookupError):
            os.killpg(int(pid_file.read_text()), signal.SIGTERM)
        pid_file.unlink()


def api() -> JsonApi:
    return JsonApi(URL, "Bearer none")


def bank_path(tail: str = "") -> str:
    return f"/v1/default/banks/{BANK}{tail}"


def item(unit: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": "\n\n".join(m["content"] for m in unit["messages"]),
        "timestamp": unit["iso"],
        "context": unit["metadata"]["kind"],
        "document_id": unit["id"],
        "metadata": {k: str(v) for k, v in unit["metadata"].items()},
    }


def all_units(dataset: Path) -> list[dict[str, Any]]:
    out = []
    by_id = {r["id"]: r for r in archive.load(dataset)}
    for unit in units(list(by_id.values())):
        unit["iso"] = by_id[unit["records"][0]]["timestamp"]
        out.append(unit)
    return out


def sent(root: Path) -> set[str]:
    path = paths(root)["status"]
    if not path.exists():
        return set()
    return {line.split(",", 1)[0] for line in path.read_text().splitlines()[1:] if ",sent," in line}


def first_sent(root: Path) -> str | None:
    path = paths(root)["status"]
    rows = path.read_text().splitlines()[1:2] if path.exists() else []
    return rows[0].rsplit(",", 1)[-1] if rows else None


def stats(client: JsonApi) -> dict[str, Any]:
    return dict(client.request("GET", bank_path("/stats")))


def settle(client: JsonApi, wait: int, started: float) -> dict[str, Any]:
    """Retain and consolidation both run after the request returns; the bank is ready when both queues are empty."""
    deadline = time.monotonic() + wait
    while True:
        now = stats(client)
        pending = (now.get("pending_operations") or 0) + (now.get("pending_consolidation") or 0)
        if not pending:
            return now
        if time.monotonic() > deadline:
            raise PermanentError(f"Hindsight still busy after {wait} s: {now}")
        logger.info(
            "Hindsight: {} documents, {} operations and {} consolidations pending, {:.0f} s",
            now.get("total_documents"),
            now.get("pending_operations"),
            now.get("pending_consolidation"),
            time.monotonic() - started,
        )
        time.sleep(30)


def llm_usage(client: JsonApi) -> dict[str, Any]:
    reply = client.request("GET", bank_path("/llm-requests/stats?period=30d"))
    buckets = reply.get("buckets") or []
    out: dict[str, Any] = {"requests": sum(int(b.get("total") or 0) for b in buckets)}
    for b in buckets:
        for key, value in (b.get("tokens") or {}).items():
            if isinstance(value, int | float):
                out[key] = out.get(key, 0) + value
    return out


def build(dataset: Path, root: Path, limit: int = 0, wait: int = 4 * 3600) -> dict[str, Any]:
    """Retain the units in date order, BATCH at a time, async; `limit` retains only the first units (a pilot)."""
    root.mkdir(parents=True, exist_ok=True)
    todo_all = all_units(dataset)
    (root / "units.json").write_text(json.dumps([{k: u[k] for k in ("id", "records")} for u in todo_all]))
    start(root)
    client = api()
    client.request("PUT", bank_path(), {})
    done = sent(root)
    todo = [u for u in (todo_all[:limit] if limit else todo_all) if u["id"] not in done]
    status = paths(root)["status"]
    new = not status.exists()
    started = time.monotonic()
    logger.info("Hindsight status file: {}", status)
    with status.open("a") as handle:
        if new:
            handle.write("id,status,detail,time\n")
        for n in range(0, len(todo), BATCH):
            batch = todo[n : n + BATCH]
            client.request("POST", bank_path("/memories"), {"items": [item(u) for u in batch], "async": True}, 300)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            handle.writelines(f"{u['id']},sent,,{stamp}\n" for u in batch)
            handle.flush()
            logger.info("Hindsight retain sent {}/{} units", n + len(batch), len(todo))
    final = settle(client, wait, started)
    result = {
        "version": client.request("GET", "/version"),
        "bank": BANK,
        "units": limit or len(todo_all),
        "documents": final.get("total_documents"),
        "facts": final.get("nodes_by_fact_type"),
        "observations": final.get("total_observations"),
        "failed_operations": final.get("failed_operations"),
        "llm": llm_usage(client),
        "seconds": round(time.monotonic() - started),
        # A resumed build's `seconds` covers its own leg only; this runs from the first unit sent.
        "first_sent": first_sent(root),
        "settings": SETTINGS,
        "disk_bytes": sum(f.stat().st_size for f in paths(root)["home"].rglob("*") if f.is_file()),
    }
    client.close()
    record = root / ("build-pilot.json" if limit else "build.json")
    record.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    logger.info("Hindsight build: {}", result)
    return result


# What the server logs when it loads its models (hindsight_api/engine/embeddings.py, cross_encoder.py).
LOADED = re.compile(r"(Embeddings|Reranker): initializing local provider with model (\S+)")
LLM_LINE = re.compile(r"LLM: provider=(\S+), model=(\S+)")


def effective(log: Path) -> dict[str, str]:
    """The models the running server says it loaded, from its own log: the last start wins."""
    text = log.read_text(errors="replace") if log.exists() else ""
    found = {kind.lower(): model for kind, model in LOADED.findall(text)}
    llm = LLM_LINE.findall(text)
    if llm:
        found["llm_provider"], found["llm_model"] = llm[-1]
    return found


def running_env(root: Path) -> dict[str, str]:
    """The environment of the running server, as the kernel holds it: what it was started with, not our constants."""
    pid = paths(root)["pid"]
    try:
        raw = Path(f"/proc/{int(pid.read_text())}/environ").read_bytes()
    except (OSError, ValueError):
        return {}
    pairs = (item.split(b"=", 1) for item in raw.split(b"\0") if b"=" in item)
    return {k.decode(): v.decode() for k, v in pairs if k.startswith(b"HINDSIGHT_API_")}


# Read subcommands per command group. The server holds one bank, so naming another finds nothing.
READS = {
    "memory": frozenset({"recall", "reflect", "list", "get", "history", "observation-tree"}),
    "document": frozenset({"list", "get"}),
    "entity": frozenset({"list", "get"}),
    "bank": frozenset({"stats", "profile"}),
}
GLOBALS = {"-o": 1, "--output": 1, "-v": 0, "--verbose": 0}
# Another server or profile would take the call elsewhere; a file output would write on the host.
FORBIDDEN = frozenset({"-p", "--profile", "--api-url", "--api-key", "--out", "--schema"})
# reflect's schema is a host path the server would read (review stage-1-rivals-hindsight, BLOCKER-1).
VERB_FORBIDDEN = {"memory reflect": frozenset({"-s", "--schema"})}


def relay_tool(root: Path) -> Tool:
    """`hindsight` on the host against the local server: it holds no secret, the jail only lacks the network."""
    start(root)
    home = paths(root)["home"] / "cli"
    home.mkdir(parents=True, exist_ok=True)
    return Tool(
        argv=(str(CLI),),
        reads=frozenset(READS),
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), "HINDSIGHT_API_URL": URL, "NO_COLOR": "1", "TZ": "UTC"},
        cwd=home,
        globals=GLOBALS,
        forbidden=FORBIDDEN,
        subverbs=READS,
        verb_forbidden=VERB_FORBIDDEN,
    )

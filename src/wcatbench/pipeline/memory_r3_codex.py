"""memory-r3 Codex rivals: Hindsight 1.3.1 and Graphiti 0.32.1 on the v3 units, small slice first.

Both get the units Mem0 gets (memory_r3.units, the shared rendering of AM-4), one item or episode per unit with its
date, oldest first, as round 2 fed them (AM-11, AM-18). Both build on the Codex subscription, as in round 2:
- Hindsight: its own server (embedded Postgres) with the `openai-codex` provider and that provider's default model,
  the owner's Codex sign-in read in place and never copied. v3 is English, so its English defaults stay (embedder,
  reranker, text search); round 2's multilingual choices are dropped. LLM width 5 as in round 2 (AM-6).
- Graphiti: graphiti_store.py in its own venv, the LLM through the owner's local CLIProxyAPI (its own Codex login,
  started by the owner), and a local embedder on Ollama named in GRAPHITI_SETTINGS.

A small load reads the frozen slice (memory_r3_local.frozen_small) and writes the same bundle as every other row:
inspection.json, store-check.json and coverage.json, a value counted only inside its own evidence records (the
store's items per unit: Hindsight's memories and chunks of the unit's document, Graphiti's items naming the unit's
episode). A rerun resumes: sent units are in status.csv and never resent.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess  # nosec B404
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_local as local_
from wcatbench.pipeline.memory_r2_provenance import REPO

HS_HOME = local_.TOOLS / "hindsight-1.3.1"
HS_VERSION = "1.3.1"
HS_SETTINGS = {
    "llm_provider": "openai-codex (Codex subscription, sign-in read in place)",
    "llm_model": "gpt-5.6-luna (the provider's default in 1.3.1 config.py)",
    "embeddings": "BAAI/bge-small-en-v1.5 (default)",
    "reranker": "hindsight-ai/hs-rerank-1 (default)",
    "text_search": "native, english (default)",
    "llm_width": f"{hindsight_.WIDTH} (round 2 AM-6: its default 32 made Codex refuse calls)",
    "torch": "CPU wheels (the default wheel pulls CUDA; this machine has no GPU)",
    "onnx_telemetry": local_.ONNX_TELEMETRY,
    "reranker_bucket_batching": "on (default off): same results in the same order, 57 s a recall instead of 99 s here "
    "(round 2 AM-11 addendum)",
    "zero_fact_units": "kept as shipped: a unit with no extracted fact keeps no chunk, so recall cannot find it; "
    "build.json counts them (review r3-more-small-codex FIND-3)",
}
# Round 2's multilingual choices; v3 runs Hindsight's English defaults.
HS_DROPPED = (
    "HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL",
    "HINDSIGHT_API_RERANKER_LOCAL_MODEL",
    "HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE",
    "HINDSIGHT_API_LLM_MODEL",
)


def hs_env(root: Path) -> dict[str, str]:
    env = {key: value for key, value in hindsight_.server_env(root).items() if key not in HS_DROPPED}
    return env | {
        "PATH": f"{HS_HOME / 'venv' / 'bin'}:/usr/bin:/bin",
        "HF_HOME": str(HS_HOME / "hf"),
        "ORT_DISABLE_TELEMETRY": "1",
    }


def hs_start(root: Path) -> None:
    """Round 2's start with this install and env; refuses to reuse a server it did not start."""
    if hindsight_.live():
        pid = hindsight_.paths(root)["pid"]
        if pid.exists():
            return
        raise PermanentError(f"a Hindsight server it did not start answers on {hindsight_.URL}")
    p = hindsight_.paths(root)
    p["home"].mkdir(parents=True, exist_ok=True)
    with p["log"].open("ab") as log:
        process = subprocess.Popen(  # noqa: S603  # nosec B603
            [str(HS_HOME / "venv" / "bin" / "hindsight-api"), "--no-access-log"],
            env=hs_env(root),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            cwd=p["home"],
            start_new_session=True,
        )
    p["pid"].write_text(str(process.pid))
    for _ in range(300):
        if hindsight_.live():
            return
        if process.poll() is not None:
            break
        time.sleep(2)
    raise PermanentError(f"Hindsight did not start; see {p['log']}")


def hs_items(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for unit in units:
        unit["iso"] = datetime.fromtimestamp(unit["timestamp"], UTC).isoformat()
    return units


def hs_build(root: Path, units: list[dict[str, Any]], wait: int = 12 * 3600) -> dict[str, Any]:
    """Round 2's retain loop over the v3 units: BATCH at a time, async, status.csv per unit, then wait until retain
    and consolidation are both empty. A partly settled bank raises and is never marked built."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "units.json").write_text(json.dumps([{k: u[k] for k in ("id", "records")} for u in units]))
    hs_start(root)
    client = hindsight_.api()
    try:
        client.request("PUT", hindsight_.bank_path(), {})
        done = hindsight_.sent(root)
        todo = [u for u in units if u["id"] not in done]
        status = hindsight_.paths(root)["status"]
        new = not status.exists()
        started = time.monotonic()
        with status.open("a") as handle:
            if new:
                handle.write("id,status,detail,time\n")
            for n in range(0, len(todo), hindsight_.BATCH):
                batch = todo[n : n + hindsight_.BATCH]
                body = {"items": [hindsight_.item(u) for u in batch], "async": True}
                client.request("POST", hindsight_.bank_path("/memories"), body, 300)
                stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                handle.writelines(f"{u['id']},sent,,{stamp}\n" for u in batch)
                handle.flush()
                logger.info("Hindsight retain sent {}/{} units", n + len(batch), len(todo))
        final = hindsight_.settle(client, wait, started)
        if final.get("failed_operations"):
            # Units are marked sent when posted, so a failed retain would never be resent (review FIND-1). Remove
            # their rows from status.csv and rerun; the same document id replaces the document.
            raise PermanentError(
                f"Hindsight: {final['failed_operations']} retain operations failed; not marked built: {root}"
            )
        return {
            "version": client.request("GET", "/version"),
            "units": len(units),
            "documents": final.get("total_documents"),
            "facts": final.get("nodes_by_fact_type"),
            "observations": final.get("total_observations"),
            "failed_operations": final.get("failed_operations"),
            "llm": hindsight_.llm_usage(client),
            "seconds": round(time.monotonic() - started),
            "first_sent": hindsight_.first_sent(root),
            "effective": hindsight_.effective(hindsight_.paths(root)["log"]),
        }
    finally:
        client.close()


def hs_held(root: Path, units: list[dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[str]], int]:
    """Per unit: everything stored for its document (memories and chunks), the memories alone, and how many chunk
    reads failed. Chunks are raw text Hindsight keeps beside what it extracted (review FIND-5)."""
    client = hindsight_.api()
    out: dict[str, list[str]] = {}
    extracted: dict[str, list[str]] = {}
    failed = 0
    try:
        for unit in units:
            uid = str(unit["id"])
            texts: list[str] = []
            offset = 0
            while True:
                page = client.request(
                    "GET", hindsight_.bank_path(f"/memories/list?document_id={uid}&limit=1000&offset={offset}")
                )
                rows = page.get("items") or page.get("memories") or []
                texts += [str(r.get("text") or "") for r in rows]
                offset += len(rows)
                if not rows or offset >= int(page.get("total") or 0):
                    break
            extracted[uid] = [text for text in texts if text]
            try:
                reply = client.request("GET", hindsight_.bank_path(f"/documents/{uid}/chunks"))
            except Exception as error:  # noqa: BLE001
                failed += 1
                logger.warning("Hindsight chunks of {} not read: {}", uid, type(error).__name__)
            else:
                listed = (reply.get("items") or reply.get("chunks") or []) if isinstance(reply, dict) else reply
                texts += [str(c.get("text") or c.get("chunk_text") or "") for c in listed]
            out[uid] = [text for text in texts if text]
    finally:
        client.close()
    return out, extracted, failed


GRAPHITI_HOME = local_.TOOLS / "graphiti-0.32.1"
GRAPHITI_VERSION = "0.32.1"
GRAPHITI_SCRIPT = REPO / "scripts" / "memory-r2" / "graphiti_store.py"
GRAPHITI_MODEL = os.environ.get("WCATBENCH_R3_GRAPHITI_MODEL", "gpt-6-luna")
# Graphiti ships no local embedder; its documented default is OpenAI's API (paid). The free choice is a local model on
# Ollama: qwen3-embedding 0.6b is the only one pulled here, on the round's private Ollama, which OpenViking's build also
# uses. Both are named settings for the lead to confirm before the small load.
GRAPHITI_EMBEDDINGS = os.environ.get("WCATBENCH_R3_GRAPHITI_EMBEDDINGS_URL", "http://127.0.0.1:11535/v1")
GRAPHITI_EMBEDDING = os.environ.get("WCATBENCH_R3_GRAPHITI_EMBEDDING", "qwen3-embedding:0.6b")
GRAPHITI_DIM = os.environ.get("WCATBENCH_R3_GRAPHITI_EMBEDDING_DIM", "1024")
GRAPHITI_PAUSE = r3.ROOT / "rivals" / "PAUSE-graphiti-r3"
GRAPHITI_SETTINGS = {
    "llm": f"{GRAPHITI_MODEL} (Graphiti's default) through the owner's CLIProxyAPI on the Codex subscription",
    "client": "OpenAIClient (Responses API, strict schemas; round 2 AM-18)",
    "embedder": (
        f"{GRAPHITI_EMBEDDING} ({GRAPHITI_DIM}) at {GRAPHITI_EMBEDDINGS}: the round's private Ollama, shared with "
        "OpenViking (coordinator ruling A, 2026-12-05; Graphiti's own default is OpenAI's paid API)"
    ),
    "search": "hybrid RRF, no cross-encoder (default recipe)",
    "graph": "embedded FalkorDB Lite",
    "ingest": "add_episode_bulk, one episode per unit, reference_time = unit date, 10 per chunk",
    "concurrency": "3 (SEMAPHORE_LIMIT and max_coroutines; default 20): the proxy answered 'overloaded' above it in "
    "round 2",
    "resume": "a redone chunk first removes its episodes left by a failed run (review r3-more-small-codex FIND-2)",
    "telemetry": "off",
}


def graphiti_env(root: Path) -> dict[str, str]:
    return {
        "PATH": f"{GRAPHITI_HOME / 'venv' / 'bin'}:/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TZ": "UTC",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        "GRAPHITI_STORE": str(root),
        "GRAPHITI_TELEMETRY_ENABLED": "false",
        "SEMAPHORE_LIMIT": "3",
        "GRAPHITI_EMBEDDINGS_URL": GRAPHITI_EMBEDDINGS,
        "GRAPHITI_EMBEDDING_MODEL": GRAPHITI_EMBEDDING,
        "GRAPHITI_EMBEDDING_DIM": GRAPHITI_DIM,
        # Round 2's pause file (rivals/PAUSE-graphiti, night-only, another agent's) stopped the first v3 small load.
        "GRAPHITI_PAUSE_FILE": str(GRAPHITI_PAUSE),
    }


def graphiti_run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    argv = [str(GRAPHITI_HOME / "venv" / "bin" / "python"), "-I", str(GRAPHITI_SCRIPT), *args]
    return subprocess.run(  # noqa: S603  # nosec B603
        argv, env=graphiti_env(root), cwd=root, capture_output=True, text=True, check=False
    )


def graphiti_build(root: Path, units: list[dict[str, Any]]) -> dict[str, Any]:
    """graphiti_store.py build: stops at a chunk boundary on a Codex limit, low disk or the pause file (exit 75); a
    rerun redoes only the units not done."""
    (root / "home").mkdir(parents=True, exist_ok=True)
    feed = [
        {
            "id": u["id"],
            "iso": datetime.fromtimestamp(u["timestamp"], UTC).isoformat(),
            "kind": u["metadata"]["kind"],
            "content": "\n\n".join(str(m["content"]) for m in u["messages"]),
        }
        for u in units
    ]
    path = root / "units.json"
    path.write_text(json.dumps(feed, ensure_ascii=False))
    done = graphiti_run(root, "build", "--units", str(path), "--model", GRAPHITI_MODEL)
    with (root / "build.log").open("a") as log:
        log.write(done.stdout + done.stderr)
    tail = done.stdout[done.stdout.rfind("\n{") + 1 :] if "\n{" in done.stdout else done.stdout
    with suppress(json.JSONDecodeError):
        run = json.loads(tail.strip() or "{}")
        with (root / "runs.jsonl").open("a") as ledger:
            ledger.write(json.dumps(run | {"exit": done.returncode, "at": datetime.now(UTC).isoformat()}) + "\n")
    if done.returncode == 75:
        raise PermanentError(f"Graphiti stopped at a chunk (limit, disk or pause); rerun to resume: {root}")
    if done.returncode:
        raise PermanentError(f"Graphiti build failed ({done.returncode}); see {root / 'build.log'}")
    result: dict[str, Any] = json.loads(tail.strip() or "{}")
    if result.get("stopped"):
        raise PermanentError(f"Graphiti stopped: {result['stopped']}; rerun to resume: {root}")
    # Each run reports only its own calls; a resumed build's cost is the sum over every run, stopped ones included.
    runs = [json.loads(line) for line in (root / "runs.jsonl").read_text().splitlines() if line.strip()]
    totals = [run.get("llm") or {} for run in runs]
    result["llm"] = {key: sum(int(t.get(key) or 0) for t in totals) for key in {k for t in totals for k in t}}
    result["seconds"] = sum(int(run.get("seconds") or 0) for run in runs)
    result["runs"] = len(runs)
    return result


def graphiti_held(root: Path, units: list[dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[str]], int]:
    """Per unit: everything that names its episode, and the extracted facts alone. Episode text is the raw unit
    Graphiti keeps; an entity summary is shared by every unit that mentions the entity (review FIND-5)."""
    done = graphiti_run(root, "export")
    if done.returncode:
        raise PermanentError(f"Graphiti export failed ({done.returncode}): {done.stderr[-300:]}")
    out: dict[str, list[str]] = {str(u["id"]): [] for u in units}
    extracted: dict[str, list[str]] = {str(u["id"]): [] for u in units}
    for line in done.stdout.splitlines():
        if line.startswith("{"):
            item = json.loads(line)
            for unit in item.get("units") or []:
                out.setdefault(str(unit), []).append(str(item["text"]))
                if item.get("kind") == "fact":
                    extracted.setdefault(str(unit), []).append(str(item["text"]))
    return out, extracted, 0


ROWS = {
    "hindsight": {"row": "hindsight-b", "version": HS_VERSION, "settings": HS_SETTINGS},
    "graphiti": {"row": "graphiti-a", "version": GRAPHITI_VERSION, "settings": GRAPHITI_SETTINGS},
}


def per_record(units: list[dict[str, Any]], held: dict[str, list[str]]) -> dict[str, list[str]]:
    """A unit's items for each of its records; a unit with nothing stored gives [""] so its values miss in scope."""
    return {str(rid): held.get(str(u["id"])) or [""] for u in units for rid in u["records"]}


def build(round_: Any, name: str, small: bool) -> dict[str, Any]:
    from wcatbench.pipeline import memory_r3_rivals as rivals
    from wcatbench.pipeline.memory_r2_archive import load

    spec = ROWS[name]
    local_.disk_gate(round_.stores, small)
    corpus = rivals.corpus_target(round_.dataset, round_.size)
    if small:
        units, records = local_.frozen_small(round_)
        root = round_.stores / f"{spec['row']}{rivals.SMALL_SUFFIX}"
    else:
        units, records = r3.units(load(round_.dataset)), []
        root = round_.stores / spec["row"]
    units = hs_items(units)
    root.mkdir(parents=True, exist_ok=True)
    if name == "hindsight":
        try:
            result = hs_build(root, units)
            held, extracted, failed_reads = hs_held(root, units)
        finally:
            hindsight_.stop(root)
    else:
        result = graphiti_build(root, units)
        held, extracted, failed_reads = graphiti_held(root, units)
    built = {
        "row": spec["row"],
        "version": spec["version"],
        "settings": spec["settings"],
        "feed": "the v3 units Mem0 gets (memory_r3.units, AM-4), one per item or episode, oldest first",
        "units_stored": sum(bool(texts) for texts in held.values()),
        "units_with_extracted": sum(bool(texts) for texts in extracted.values()),
        "failed_reads": failed_reads,
        "at": datetime.now(UTC).isoformat(),
        "code": local_.code_version(),
        # Store data only: not Postgres binaries (home/.pg0/installation) or compile caches (review FIND-7).
        "disk_bytes": sum(
            p.stat().st_size
            for p in root.rglob("*")
            if p.is_file() and not {"installation", ".SuiteSparse", ".cache"} & set(p.relative_to(root).parts)
        ),
        "corpus": corpus["corpus"],
        "corpus_md5": corpus["md5"],
    } | result
    if small:
        slice_path = round_.stores / "small-slice.json"
        built |= {"slice": str(slice_path), "slice_sha256": hashlib.sha256(slice_path.read_bytes()).hexdigest()}
    (root / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1, default=str))
    if not small:
        return built
    inspection = r3.small_inspection(root, units, records, built, {uid: {"held": t} for uid, t in held.items()})
    items = [text for texts in held.values() for text in texts]
    only = [text for texts in extracted.values() for text in texts]
    provenance = {key: built[key] for key in ("corpus", "corpus_md5", "slice", "slice_sha256")}
    check = r3.store_check(records, items) | {"extracted_only": r3.store_check(records, only)}
    (root / "store-check.json").write_text(json.dumps(check | provenance, ensure_ascii=False, indent=1))
    coverage = r3.small_coverage(round_.dataset, records, items, per_record(units, held))
    coverage["extracted_only"] = r3.small_coverage(round_.dataset, records, only, per_record(units, extracted))[
        "coverage"
    ]
    (root / "coverage.json").write_text(json.dumps(coverage | provenance, ensure_ascii=False, indent=1))
    return {"build": built, "inspection": str(inspection)}

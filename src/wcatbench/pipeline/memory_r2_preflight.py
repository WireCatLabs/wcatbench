"""The check before every stage: each row's own search finds a known record through the session's real path (jail,
shim, relay), each store holds what its build recorded, and no fallback answered in its place.

Owner, 2026-12-02: 79 openviking-b sessions ran with OpenViking's embedder down and fell back to grep unnoticed. So
the stage stops here when a row's search is not the one it is meant to be. No model is called.
"""

from __future__ import annotations

import ast
import json
import re
import shlex
import shutil
import subprocess  # nosec B404
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline import memory_r2_basic_memory as bm_
from wcatbench.pipeline import memory_r2_graphiti as graphiti_
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline import memory_r2_mem0 as mem0_
from wcatbench.pipeline import memory_r2_mempalace as mempalace_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline import memory_r2_supermemory as sm_
from wcatbench.pipeline import memory_r2_zep as zep_
from wcatbench.pipeline.memory_r2 import ROWS, R2Round, folder_digest
from wcatbench.pipeline.memory_r2_canary import output_of, replay
from wcatbench.stores.mem0 import Mem0Store

# A single-record question every row answered in all three full31 runs: «9:40» in one Telegram message.
PROBE_QUESTION = "k26"
OLLAMA_LOG = viking.OLLAMA_MODELS.parent / "ollama.log"
SEARCH_ROUTE = re.compile(r"route=/api/v1/search/\w+ status=(\d{3})")
EMBEDDING_CALL = re.compile(r'\|\s*(\d{3})\s*\|[^\n]*"/v1/embeddings"')


@dataclass(frozen=True)
class Known:
    query: str
    marker: str
    # The key's evidence as the generator stated it, and the unit that holds it (review stage-1-rivals-3 BLOCKER-1:
    # MemPalace and Basic Memory echo the query, so the value alone in their output proved nothing).
    statement: str = ""
    unit: str = ""
    # The unit's own line with the value: what the store holds word for word, for a search that proves the wiring.
    line: str = ""


def known(dataset: Path, qid: str = PROBE_QUESTION) -> Known:
    """The question as the user asks it, and the answer's value (the key's answer reads «<value>: <how>»)."""
    key = next(k for k in json.loads((dataset / "keys.json").read_text()) if k["id"] == qid)
    marker = key["answer"].split(": ", 1)[0]
    specs = key.get("evidence_specs") or []
    specs = ast.literal_eval(specs) if isinstance(specs, str) else specs
    statement = specs[0]["states"] if specs else ""
    words = set(re.findall(r"\w{4,}", statement.lower()))
    units = hindsight_.all_units(dataset) if (dataset / "corpus.jsonl").exists() else []
    texts = {u["id"]: "\n".join(m["content"] for m in u["messages"]) for u in units}
    holding = [i for i, t in texts.items() if marker in t]
    unit = max(holding, key=lambda i: len(words & set(re.findall(r"\w{4,}", texts[i].lower()))), default="")
    line = next((ln.strip()[:150] for ln in texts.get(unit, "").splitlines() if marker in ln), "")
    return Known(key["ask"], marker, statement, unit, line)


def search_command(kind: str, probe: Known) -> list[str]:
    query = shlex.quote(probe.query)
    marker = shlex.quote(probe.line or probe.statement or probe.marker)
    return {
        "wcat": [
            f"wcat search all {query} --json --limit 10",
            "wcat doctor --json",
            "wcat memories list --json --limit 1",
        ],
        "archive": [f"rg -l -F {shlex.quote(probe.marker)} archive"],
        "mem0": [f"mem0 search {query}"],
        "openviking": [f"ov -o json find {query}"],
        "hindsight": [f"hindsight -o json memory recall me {query}"],
        "mempalace": [f"mempalace search {query} --results 10", "mempalace status", f"mempalace search {marker}"],
        "basic-memory": [f"bm tool search {query} --json --page-size 10", "bm status", f"bm tool search {marker}"],
        "supermemory": [
            f"supermemory search {query} --limit 10 --json",
            "supermemory docs list --json",
            f"supermemory search {marker} --json",
        ],
        "zep": [
            f"zepctl graph search {query} --user {{user}} --limit 10 -o json",
            f"zepctl graph search {query} --user {{user}} --scope episodes --limit 10 -o json",
            f"zepctl graph search {marker} --user {{user}} --scope episodes -o json",
        ],
        "zep-context": [
            f"zep search_graph {query} --scope edges --limit 10",
            "zep list_episodes --limit 1",
            f"zep search_graph {marker} --scope episodes",
        ],
        "graphiti": [
            f"graphiti facts {query} --limit 10",
            f"graphiti nodes {query} --limit 3",
            f"graphiti facts {marker}",
        ],
        "memory-bank": [
            "find memory-bank -name '*.md' | wc -l",
            "grep -m1 'MEMORY BANK START' AGENTS.md",
            f"rg -l -F {shlex.quote(probe.marker)} memory-bank; echo rg-exit=$?",
        ],
    }.get(kind, [])


def check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def parse(output: str) -> dict[str, Any]:
    """The JSON object a CLI printed, after any `cmd:` line it echoes first and before any hint it adds after."""
    start = output.find("{")
    try:
        found, _ = json.JSONDecoder().raw_decode(output[start:]) if start >= 0 else ({}, 0)
    except json.JSONDecodeError:
        return {}
    return found if isinstance(found, dict) else {}


def expected_gap(missing: dict[str, Any], memories: int | None) -> bool:
    """The bench imports chats offline, so wcat says they were never fetched; and 3.10 says memories match by words
    only while none has vectors, which is no loss when the store holds no memory at all."""
    if missing.get("field") == "coverage":
        return True
    return memories == 0 and str(missing.get("why", "")).startswith("Memories by words only")


def wcat_checks(outputs: list[str], probe: Known, messages: int) -> list[dict[str, Any]]:
    found = parse(outputs[0])
    items = found.get("items") or []
    hit = next((i for i in items if probe.marker in str(i.get("excerpt", ""))), None)
    doctor = (parse(outputs[1]).get("item") or {}).get("store") or {}
    memories = len(parse(outputs[2]).get("items") or []) if len(outputs) > 2 else None
    return [
        check("search finds the known record", hit is not None, f"{len(items)} items; marker {probe.marker!r}"),
        check(
            "found by meaning, not by words only (the embedding model ran)",
            hit is not None and "meaning" in hit.get("found_by", []),
            f"found_by {hit.get('found_by') if hit else None}",
        ),
        check(
            "search reports nothing missing but what this store has none of",
            bool(found) and not [m for m in found.get("missing") or [] if not expected_gap(m, memories)],
            f"missing {[m.get('field') for m in found.get('missing') or []]}; memories {memories}",
        ),
        check(
            "store healthy and holds every message",
            (doctor.get("health") or {}).get("ok") is True and doctor.get("messages") == messages,
            f"health {(doctor.get('health') or {}).get('ok')}, messages {doctor.get('messages')} of {messages}",
        ),
    ]


def ceiling_checks(outputs: list[str], dataset: Path, store: Path) -> list[dict[str, Any]]:
    listed = [line for line in outputs[0].splitlines() if line.strip().startswith("archive/")]
    with tempfile.TemporaryDirectory(prefix="wcat-preflight-") as scratch:
        written = archive.export_archive(dataset, Path(scratch) / "archive")
        same = folder_digest(Path(scratch) / "archive") == folder_digest(store / "archive")
    recorded = json.loads((store / "written.json").read_text())
    return [
        check("rg finds the known record", bool(listed), f"{len(listed)} files"),
        check(
            "export equals a fresh export of the data",
            same and written == recorded,
            f"same files {same}; records {sum(written.values())} vs build {sum(recorded.values())}",
        ),
    ]


def mem0_held(user: str) -> Any:
    store = Mem0Store(api_key=service_key("mem0", mem0_.KEYRING_ACCOUNT))
    store.open(user, Path(tempfile.gettempdir()), datetime.now(UTC))
    try:
        return store.describe().get("memories")
    finally:
        store.close()


def mem0_checks(outputs: list[str], probe: Known, held: Any, recorded: Any) -> list[dict[str, Any]]:
    return [
        check(
            "semantic search finds the known memory",
            probe.marker in outputs[0] and "Score:" in outputs[0],
            outputs[0][:160].replace("\n", " "),
        ),
        check("memories match the build", held is not None and held == recorded, f"{held} held vs {recorded} at build"),
    ]


def grown(path: Path, offset: int) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as handle:
        handle.seek(offset)
        return handle.read().decode(errors="replace")


def openviking_checks(outputs: list[str], probe: Known, root: Path, logs: dict[Path, int]) -> list[dict[str, Any]]:
    found = parse(outputs[0])
    resources = (found.get("result") or {}).get("resources") or []
    tool = viking.relay_tool(root)
    texts = []
    for item in resources[:5]:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [*tool.argv, "read", item["uri"]], env=tool.env, cwd=tool.cwd, capture_output=True, text=True, timeout=60
        )
        texts.append(done.stdout)
    listed = subprocess.run(  # noqa: S603  # nosec B603
        [*tool.argv, "ls", viking.TARGET, "-s", "-n", "100000", "--limit", "100000"],
        env=tool.env,
        cwd=tool.cwd,
        capture_output=True,
        text=True,
        timeout=120,
    )
    files = sum(line.startswith("viking://") for line in listed.stdout.splitlines())
    recorded = json.loads((root / "build.json").read_text())["files"]
    server = [int(s) for s in SEARCH_ROUTE.findall(grown(viking.paths(root)["log"], logs[viking.paths(root)["log"]]))]
    embedded = [int(s) for s in EMBEDDING_CALL.findall(grown(OLLAMA_LOG, logs[OLLAMA_LOG]))]
    return [
        check("embedding endpoint answers", viking.embeds(), f"{viking.OLLAMA} {viking.EMBEDDING['model']}"),
        check(
            "semantic find answers with scored resources",
            found.get("ok") is True and any(float(r.get("score") or 0) > 0 for r in resources),
            outputs[0][:200].replace("\n", " ") if not resources else f"{len(resources)} resources",
        ),
        check(
            "a top-5 hit holds the known record",
            any(probe.marker in t for t in texts),
            f"marker {probe.marker!r} in {sum(probe.marker in t for t in texts)} of {len(texts)}",
        ),
        check(
            "the server searched by vector, no 5xx (its log)",
            bool(server) and all(s < 500 for s in server),
            f"search statuses {server}",
        ),
        check(
            "the query was embedded (Ollama's log)",
            bool(embedded) and all(s == 200 for s in embedded),
            f"embedding statuses {embedded}",
        ),
        check("resources match the build", files == recorded, f"{files} held vs {recorded} at build"),
    ]


def hindsight_checks(outputs: list[str], probe: Known, root: Path, seconds: float) -> list[dict[str, Any]]:
    found = parse(outputs[0])
    results = found.get("results") or []
    texts = " ".join(str(r.get("text", "")) + " " + str(r.get("chunk_text", "")) for r in results)
    chunks = " ".join(str(c.get("text", "")) for c in (found.get("chunks") or {}).values()) if found else ""
    if not found and '"results"' in outputs[0]:
        # Hermes cuts a terminal output over 50,000 characters in the middle, so the JSON no longer parses; the
        # recall still printed its memories (review of the 2026-12-03 pilot).
        results = [None] * outputs[0].count('"type": ')
        texts = outputs[0]
    client = hindsight_.api()
    try:
        held = hindsight_.stats(client).get("total_documents")
    finally:
        client.close()
    recorded = json.loads((root / "build.json").read_text()).get("documents")
    loaded = hindsight_.effective(hindsight_.paths(root)["log"])
    want = {
        "embeddings": hindsight_.SETTINGS["embeddings"],
        "reranker": hindsight_.SETTINGS["reranker"],
        "llm_provider": hindsight_.SETTINGS["llm_provider"],
        "llm_model": hindsight_.SETTINGS["llm_model"],
    }
    return [
        check("recall answers with memories", bool(results), outputs[0][:200].replace("\n", " ")),
        check(
            "a recalled memory or its chunk holds the known record",
            probe.marker in texts or probe.marker in chunks,
            f"marker {probe.marker!r}; {len(results)} memories",
        ),
        check("the server loaded the declared models (its log)", loaded == want, f"{loaded}"),
        check("documents match the build", held == recorded, f"{held} held vs {recorded} at build"),
        check("one recall under 120 s (relay timeout 180 s)", seconds < 120, f"{seconds:.1f} s for the probe"),
    ]


def text_store_checks(outputs: list[str], probe: Known, root: Path, seconds: float) -> list[dict[str, Any]]:
    """MemPalace, Basic Memory and Graphiti print the stored text. The wiring is proven when the store's own search
    finds the known record by its value; whether the question's words rank it in the top 10 is the tool's retrieval,
    reported and not failed (Basic Memory ranked it 10th or lower in the rivals-3 pilot)."""
    recorded = json.loads((root / "build.json").read_text())
    echoes = root.name in ("mempalace", "basic-memory")

    def found(out: str) -> bool:
        return bool(probe.unit) and probe.unit in out if echoes else probe.marker in out

    ranked = "in the top 10" if found(outputs[0]) else "not in the top 10"
    proof = f"unit {probe.unit}" if echoes else f"value {probe.marker!r}"
    return [
        check("search answers", len(outputs[0].strip()) > 200, outputs[0][:200].replace("\n", " ")),
        check("the question's own words", True, f"the known record {ranked} for the question's words"),
        check("its search finds the known record by its statement", found(outputs[2]), proof),
        check(
            "the status is read from the built store",
            len(outputs[1].strip()) > 0,
            outputs[1][-300:].replace("\n", " ") + f" (build: {recorded.get('files')} files)",
        ),
        check("one search under 120 s (relay timeout 180 s)", seconds < 120, f"{seconds:.1f} s for the probe"),
    ]


def bank_checks(outputs: list[str], store: Path) -> list[dict[str, Any]]:
    """The bank's search is the agent's own `rg` over the files. Whether the curating session kept the known record
    is a result of curation (coverage.json), not of the wiring, so a miss is reported and does not fail the row."""
    recorded = json.loads((store / "build.json").read_text())["files"]
    listed = next((int(w) for w in outputs[0].split() if w.isdigit()), -1)
    code = outputs[2].rsplit("rg-exit=", 1)[-1].strip()
    hits = [line for line in outputs[2].splitlines() if line.startswith("memory-bank/")]
    found = f"found in {', '.join(hits)}" if hits else "not in the bank: the curation left it out"
    return [
        check("the bank is mounted with every file of the build", listed == recorded, f"{listed} vs {recorded}"),
        check("AGENTS.md holds the bank's managed block", "MEMORY BANK START" in outputs[1], outputs[1][:120]),
        check("rg searches the mounted bank", code in ("0", "1"), f"exit {code}; the known record {found}"),
    ]


def row_checks(round_: R2Round, name: str, into: Path, probe: Known) -> dict[str, Any]:
    row = ROWS[name]
    commands = search_command(row.kind, probe)
    if row.kind == "zep":
        commands = [c.replace("{user}", zep_.user_of(zep_.root_for(round_.size))) for c in commands]
    started = time.monotonic()
    if not commands:
        return {"checks": [], "passed": True, "seconds": 0.0, "note": "no store: nothing to search"}
    root = viking.root_for(round_.size)
    logs = {p: p.stat().st_size if p.exists() else 0 for p in (viking.paths(root)["log"], OLLAMA_LOG)}
    steps = [{"task": "preflight", "fresh": n == 0, "calls": [{"command": c}]} for n, c in enumerate(commands)]
    trial = into / name
    turns = replay(round_, row, trial, steps)
    outputs = [output_of(r) for turn in turns for r in turn["results"]]
    (trial / "outputs.json").write_text(json.dumps(outputs, ensure_ascii=False, indent=1))
    if row.kind == "wcat":
        messages = sum(r["kind"] == "message" for r in archive.load(round_.dataset))
        checks = wcat_checks(outputs, probe, messages)
    elif row.kind == "archive":
        checks = ceiling_checks(outputs, round_.dataset, round_.stores / "ceiling")
    elif row.kind == "hindsight":
        checks = hindsight_checks(outputs, probe, hindsight_.root_for(round_.size), time.monotonic() - started)
    elif row.kind == "mempalace":
        checks = text_store_checks(outputs, probe, mempalace_.root_for(round_.size), time.monotonic() - started)
    elif row.kind == "basic-memory":
        checks = text_store_checks(outputs, probe, bm_.root_for(round_.size), time.monotonic() - started)
    elif row.kind == "graphiti":
        checks = text_store_checks(outputs, probe, graphiti_.root_for(round_.size), time.monotonic() - started)
    elif row.kind == "supermemory":
        checks = text_store_checks(outputs, probe, sm_.root_for(round_.size), time.monotonic() - started)
    elif row.kind in ("zep", "zep-context"):
        checks = text_store_checks(outputs, probe, zep_.root_for(round_.size), time.monotonic() - started)
    elif row.kind == "memory-bank":
        checks = bank_checks(outputs, round_.stores / "memory-bank")
    elif row.kind == "mem0":
        recorded = json.loads((round_.stores / "mem0-raw" / "build.json").read_text()).get("memories")
        checks = mem0_checks(outputs, probe, mem0_held(mem0_.user_for(round_.dataset) + "-raw"), recorded)
    else:
        checks = openviking_checks(outputs, probe, root, logs)
    shutil.rmtree(trial / "hermes-home-after", ignore_errors=True)
    return {
        "checks": checks,
        "passed": all(c["ok"] for c in checks),
        "seconds": round(time.monotonic() - started, 1),
    }


def preflight(round_: R2Round, rows: list[str], into: Path, qid: str = PROBE_QUESTION) -> dict[str, Any]:
    """Every row side by side; the rivals' relay and servers must already run, as for the sessions."""
    # The unseen keys (scripts/memory-r2/pick_unseen.py) search the same archive; its probe record is the round's.
    unseen = round_.dataset.parent.name.startswith(("unseen", "heldout-"))
    source = round_.dataset.parent.parent / round_.dataset.name if unseen else None
    probe = known(source or round_.dataset, qid)
    started = time.monotonic()
    into.mkdir(parents=True, exist_ok=True)

    def one(name: str) -> dict[str, Any]:
        try:
            return row_checks(round_, name, into, probe)
        except Exception as error:  # noqa: BLE001  # a broken path is a failed check, not a crash
            return {"checks": [check("ran", False, f"{type(error).__name__}: {error}"[:400])], "passed": False}

    with ThreadPoolExecutor(max_workers=max(1, len(rows))) as pool:
        done = dict(zip(rows, pool.map(one, rows), strict=True))
    result = {
        "question": qid,
        "query": probe.query,
        "marker": probe.marker,
        "rows": done,
        "passed": all(r["passed"] for r in done.values()),
        "seconds": round(time.monotonic() - started, 1),
    }
    (into / "preflight.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    return result


def failures(result: dict[str, Any]) -> list[str]:
    return [
        f"{row}: {c['name']} ({c['detail']})"
        for row, value in result["rows"].items()
        for c in value["checks"]
        if not c["ok"]
    ]

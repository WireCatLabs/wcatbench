"""memory-r3 local rivals: qmd, Basic Memory and MemPalace over a Markdown copy of the per-unit text Mem0 gets.

Named choice (coordinator, 2026-12-05): qmd and Basic Memory read Markdown only, so the native files gave them 3 of 23
files and measured the file format, not the tool. Every Markdown tool instead reads one .md per v3 unit, holding the
text Mem0 adds for that unit (memory_r3.units: each record's shared rendering, memory_r3.context_text, AM-4) under a
frontmatter with the unit's date, kind, source and authors, the metadata Mem0's add carries. The harness writes the
folder once per size (`units-md`, `units-md-small` beside the stores) with a manifest of each file's record ids; each
tool indexes its own copy, never a hard link: Basic Memory writes frontmatter into the notes it indexes and MemPalace
writes mempalace.yaml into the folder it mines. The shared folder's digest is compared before and after every build.

Coverage reads each tool's own index (qmd's content table, Basic Memory's note content, MemPalace's drawers), keyed by
file path and mapped to record ids through the manifest, so a value counts only inside its own evidence records.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess  # nosec B404
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r3 as r3

TOOLS = Path(os.environ.get("WCATBENCH_R3_LOCAL_TOOLS", str(r3.TOOLS / "r3-more")))
VIEW = "raw"
STEPS = "steps.csv"
UNITS_MD = "units-md"
MANIFEST = "manifest.json"
# Review r3-more-small-md FIND-2: ONNX Runtime 1.32 queued a Microsoft (1DS) telemetry event per build. Off, so the same
# store setup can later run on real data (coordinator, 2026-12-05); its Privacy.md names this variable.
ONNX_TELEMETRY = (
    "off: ORT_DISABLE_TELEMETRY=1 (ONNX Runtime docs/Privacy.md: no uploader, events or device id; default on)"
)
FEED = (
    "a Markdown copy of the per-unit text Mem0 gets: one .md per v3 unit, memory_r3.units' messages joined by a blank "
    "line under a frontmatter of the unit's date, kind, source and authors (coordinator, 2026-12-05)"
)


@dataclass(frozen=True)
class LocalTool:
    name: str
    row: str
    version: str
    label: str
    settings: dict[str, str]
    env: Callable[[Path], dict[str, str]]
    build: Callable[[Path, Path], dict[str, Any]]
    export: Callable[[Path, Path], dict[str, str]]
    # The store keeps absolute paths (project folders, drawer sources) that sessions see through the jail's mount
    jailed: bool = False


def move_paths(root: Path, old: str, new: str) -> int:
    """Rewrite `old` to `new` in the store's JSON configs and every text column of its SQLite files; returns the
    values changed. Sessions mount a store at /data/<store> (memory_r3.RIVAL_STORE_INSIDE), so a project list or a
    drawer's source printed the build's host path and the leak gate rejected the session (stage-3 pilot2,
    basic-memory-md). Logs keep their host lines, as the round-3 stores did."""
    changed = 0
    home = root / "home"
    for path in (p for p in home.rglob("*.json") if p.is_file()):
        text = path.read_text()
        if old in text:
            changed += text.count(old)
            path.write_text(text.replace(old, new))
    for path in (p for p in home.rglob("*") if p.is_file() and p.suffix in (".db", ".sqlite3")):
        db = sqlite3.connect(path)
        try:
            listed = db.execute("SELECT name, coalesce(sql, '') FROM sqlite_master WHERE type = 'table'").fetchall()
            # A virtual table (Basic Memory's vec0, a full-text index) needs its module and owns its shadow tables:
            # writing those directly would break the index, and they hold no paths
            virtual = [name for name, sql in listed if sql.upper().startswith("CREATE VIRTUAL")]
            tables = [name for name, _ in listed if not any(name == v or name.startswith(f"{v}_") for v in virtual)]
            for table in tables:
                for column in [c[1] for c in db.execute(f'PRAGMA table_info("{table}")')]:
                    try:
                        changed += db.execute(
                            f'UPDATE "{table}" SET "{column}" = replace("{column}", ?, ?) WHERE "{column}" LIKE ?',  # noqa: S608  # nosec B608
                            (old, new, f"%{old}%"),
                        ).rowcount
                    except sqlite3.OperationalError:
                        continue
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            db.close()
    return changed


def base_env(root: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TZ": "UTC",
        "NO_COLOR": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "ORT_DISABLE_TELEMETRY": "1",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
    }


def run(tool: LocalTool, root: Path, *argv: str, timeout: int = 12 * 3600) -> str:
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603  # nosec B603
        list(argv), env=tool.env(root), cwd=root, capture_output=True, text=True, timeout=timeout, check=False
    )
    # Progress bars redraw with carriage returns and pushed the tool's own summary out of the kept tail (review
    # r3-more-small-md FIND-4): keep the last state of each line and drop the bars.
    lines = (line.rsplit("\r", 1)[-1] for line in (done.stdout + done.stderr).splitlines())
    tail = "\n".join(line for line in lines if "%|" not in line)
    with (root / "build.log").open("a") as log:
        log.write(f"$ {' '.join(argv)}\n{tail[-20000:]}\nexit {done.returncode}\n")
    seconds = round(time.monotonic() - started, 1)
    new = not (root / STEPS).exists()
    with (root / STEPS).open("a", newline="") as handle:
        writer = csv.writer(handle)
        if new:
            writer.writerow(["step", "status", "seconds", "time"])
        step = " ".join([Path(argv[0]).name, *argv[1:3]])
        writer.writerow([step, done.returncode, seconds, datetime.now(UTC).isoformat()])
        handle.flush()
    if done.returncode:
        raise PermanentError(f"{tool.name} {' '.join(argv[1:3])} failed ({done.returncode}); see {root / 'build.log'}")
    return tail


def unit_markdown(unit: dict[str, Any]) -> tuple[str, str]:
    """A unit's file name and text. The frontmatter is plain YAML every tool reads; the body is exactly the messages
    Mem0 adds for the unit, in order."""
    meta = unit["metadata"]
    head = {
        "date": datetime.fromtimestamp(unit["timestamp"], UTC).isoformat(),
        "kind": meta["kind"],
        "source": meta["source"],
        "authors": meta["authors"],
    }
    lines = ["---", *(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in head.items()), "---"]
    body = "\n\n".join(str(message["content"]) for message in unit["messages"])
    return f"{meta['kind']}/{meta['date']}-{unit['id']}.md", "\n".join(lines) + f"\n\n{body}\n"


def units_folder(into: Path, units: list[dict[str, Any]], corpus_md5: str) -> Path:
    """Write the shared Markdown folder once; reuse it while the corpus and the units are the same. Written beside
    and renamed into place, so a crash never leaves a half folder that looks done."""
    files = dict(unit_markdown(unit) for unit in units)
    stamp = {
        "corpus_md5": corpus_md5,
        "units": len(units),
        "sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
    }
    manifest = into.parent / f"{into.name}.{MANIFEST}"
    if into.exists() and manifest.exists():
        saved = json.loads(manifest.read_text())
        on_disk = {str(p.relative_to(into)) for p in into.rglob("*") if p.is_file()}
        same = on_disk == set(files) and all((into / name).read_text() == text for name, text in files.items())
        if saved.get("stamp") == stamp and same:
            return into
        if saved.get("stamp") == stamp:
            raise PermanentError(f"{into}: files differ from what the units render; remove it and its manifest")
        raise PermanentError(f"{into} was written from other units: remove it and {manifest} after its stores")
    partial = into.parent / f"{into.name}.partial"
    if partial.exists():
        shutil.rmtree(partial)
    for name, text in files.items():
        (partial / name).parent.mkdir(parents=True, exist_ok=True)
        (partial / name).write_text(text)
    names = {unit["id"]: unit_markdown(unit)[0] for unit in units}
    body = {"stamp": stamp, "files": {names[unit["id"]]: unit["records"] for unit in units}, "feed": FEED}
    manifest.write_text(json.dumps(body, ensure_ascii=False, indent=1))
    partial.rename(into)
    return into


def manifest_of(folder: Path) -> dict[str, list[str]]:
    data = json.loads((folder.parent / f"{folder.name}.{MANIFEST}").read_text())
    return {str(name): [str(rid) for rid in rids] for name, rids in data["files"].items()}


def copy_view(source: Path, into: Path) -> dict[str, Any]:
    """An own copy of the shared folder; kept on a rerun when the source is unchanged, so a resumed build indexes the
    same files."""
    stamp = into.parent / f"{into.name}.source.json"
    current = {"source": str(source), "digest": r3.tree_digest(source)}
    old = json.loads(stamp.read_text()) if stamp.exists() else {}
    if into.exists() and {key: old.get(key) for key in current} == current:
        return dict(old["counts"])
    if into.exists():
        raise PermanentError(f"{into} holds an older copy: remove {into.parent} and build again")
    counts: Counter[str] = Counter()
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        target = into / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        counts[extension(target)] += 1
    stamp.write_text(json.dumps(current | {"counts": dict(sorted(counts.items()))}, indent=1))
    return dict(sorted(counts.items()))


def extension(path: Path | str) -> str:
    return Path(path).suffix.lower() or "(none)"


def by_record(manifest: dict[str, list[str]], held: dict[str, str]) -> dict[str, list[str]]:
    """What the store holds per record id: the indexed text of its unit's file. A file the tool did not index gives
    [""], because small_coverage reads an empty list as "no provenance" and searches the whole store."""
    out: dict[str, list[str]] = {}
    for name, records in manifest.items():
        for rid in records:
            out.setdefault(rid, []).append(held.get(name, ""))
    return out


def read_rows(database: Path, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        return list(db.execute(sql, params))
    finally:
        db.close()


# qmd 2.9.0 (npm @tobilu/qmd): one collection over the copy with its default mask, then `embed`. The three GGUF
# models (embedding, rerank, query expansion) are pulled once into a shared cache; the index lives in the store.
QMD_HOME = TOOLS / "qmd-2.9.0"
QMD = QMD_HOME / "node_modules" / ".bin" / "qmd"
QMD_MODELS = TOOLS / "qmd-cache"
QMD_COLLECTION = "archive"


def qmd_env(root: Path) -> dict[str, str]:
    node = Path(shutil.which("node") or "/usr/bin/node").parent
    return base_env(root) | {
        "PATH": f"{node}:/usr/bin:/bin",
        "XDG_CONFIG_HOME": str(root / "home" / ".config"),
        "XDG_CACHE_HOME": str(QMD_MODELS),
        "INDEX_PATH": str(root / "index.sqlite"),
    }


def qmd_build(root: Path, view: Path) -> dict[str, Any]:
    if QMD_COLLECTION not in run(QMD_TOOL, root, str(QMD), "collection", "list"):
        run(QMD_TOOL, root, str(QMD), "collection", "add", str(view), "--name", QMD_COLLECTION)
    else:
        run(QMD_TOOL, root, str(QMD), "update")
    # The embed session's own 30-minute cap stops a long first build; a rerun resumes it, so no cap is the same
    # result in one step.
    run(QMD_TOOL, root, str(QMD), "embed", "--timeout", "0")
    return {"status": run(QMD_TOOL, root, str(QMD), "status").strip().splitlines()[:30]}


def qmd_export(root: Path, view: Path) -> dict[str, str]:
    rows = read_rows(
        root / "index.sqlite",
        "SELECT d.path, c.doc FROM documents d JOIN content c ON c.hash = d.hash WHERE d.active = 1",
    )
    return {str(path): str(doc) for path, doc in rows}


QMD_TOOL = LocalTool(
    name="qmd",
    row="qmd-md",
    version="2.9.0",
    label="qmd over a Markdown copy (the per-unit text Mem0 gets)",
    settings={
        "feed": FEED,
        "mask": "**/*.md (default)",
        "embed_timeout": "0 (no cap; a rerun resumes anyway)",
    },
    env=qmd_env,
    build=qmd_build,
    export=qmd_export,
)


# Basic Memory 1.0.0 (PyPI basic-memory): the copy as a project of its own, the default project, indexed with its
# defaults (bge-small-en-v1.5 through fastembed, hybrid search, reranker off).
BM_HOME = TOOLS / "bm-1.0.0"
BM = BM_HOME / "venv" / "bin" / "bm"
BM_PROJECT = "archive"


def bm_env(root: Path) -> dict[str, str]:
    return base_env(root) | {
        "PATH": f"{BM.parent}:/usr/bin:/bin",
        "FASTEMBED_CACHE_PATH": str(TOOLS / "bm-fastembed"),
        "BASIC_MEMORY_NO_PROMOS": "1",
        "COLUMNS": "200",
    }


def bm_build(root: Path, view: Path) -> dict[str, Any]:
    (root / "home").mkdir(parents=True, exist_ok=True)
    run(BM_TOOL, root, str(BM), "config", "set", "auto_update", "false")
    if BM_PROJECT not in run(BM_TOOL, root, str(BM), "project", "list"):
        run(BM_TOOL, root, str(BM), "project", "add", BM_PROJECT, str(view))
    run(BM_TOOL, root, str(BM), "project", "default", BM_PROJECT)
    run(BM_TOOL, root, str(BM), "project", "index", BM_PROJECT)
    return {"status": run(BM_TOOL, root, str(BM), "status").strip().splitlines()[:30]}


def bm_export(root: Path, view: Path) -> dict[str, str]:
    rows = read_rows(
        root / "home" / ".basic-memory" / "memory.db",
        "SELECT e.file_path, e.title, coalesce(n.markdown_content, '') FROM entity e "
        "JOIN project p ON p.id = e.project_id LEFT JOIN note_content n ON n.entity_id = e.id WHERE p.name = ?",
        (BM_PROJECT,),
    )
    return {str(path): f"{title}\n{content}" if content else "" for path, title, content in rows}


BM_TOOL = LocalTool(
    name="basic-memory",
    row="basic-memory-md",
    version="1.0.0",
    label="Basic Memory over a Markdown copy (the per-unit text Mem0 gets)",
    settings={
        "feed": FEED,
        "auto_update": "false (no update download during a run)",
        "default_project": f"{BM_PROJECT} (the copy; `main` stays empty)",
        "semantic_embedding_model": "bge-small-en-v1.5 (default)",
        "onnx_telemetry": ONNX_TELEMETRY,
    },
    env=bm_env,
    build=bm_build,
    export=bm_export,
    jailed=True,
)


# MemPalace 3.12.0 (PyPI mempalace): `init --yes --no-llm`, then its default projects mode over the copy.
MP_HOME = TOOLS / "mempalace-3.12.0"
MEMPALACE = MP_HOME / "venv" / "bin" / "mempalace"


# Chroma keeps its ONNX MiniLM under ~/.cache/chroma, so each store's HOME downloaded it again (79 MB, 95% of the small
# store's size; review r3-more-small-md FIND-1). One shared copy, linked into every store's HOME.
MP_CHROMA = TOOLS / "mp-chroma"
# memory_r3.RIVAL_STORE_INSIDE: the session jail mounts a rival's store parts at /data/<store>/<part>.
MP_INSIDE_ROOT = "/data"


def mp_env(root: Path) -> dict[str, str]:
    return base_env(root) | {
        "PATH": f"{MEMPALACE.parent}:/usr/bin:/bin",
        # The machine has no CUDA; an explicit CPU keeps MemPalace from probing for one.
        "MEMPALACE_EMBEDDING_DEVICE": "cpu",
        "ANONYMIZED_TELEMETRY": "False",
    }


def mp_build(root: Path, view: Path) -> dict[str, Any]:
    cache = root / "home" / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    MP_CHROMA.mkdir(parents=True, exist_ok=True)
    if not (cache / "chroma").exists():
        (cache / "chroma").symlink_to(MP_CHROMA, target_is_directory=True)
    if not (view / "mempalace.yaml").exists():
        run(MP_TOOL, root, str(MEMPALACE), "init", str(view), "--yes", "--no-llm")
    # A second mine skips files already filed, so a rerun resumes.
    mined = run(MP_TOOL, root, str(MEMPALACE), "mine", str(view))
    status = run(MP_TOOL, root, str(MEMPALACE), "status")
    return {"mine_tail": mined.strip().splitlines()[-12:], "status": status.strip().splitlines()[:30]}


def mp_export(root: Path, view: Path) -> dict[str, str]:
    """Drawers by their source file. Chroma keeps a drawer's text and metadata in embedding_metadata."""
    palaces = sorted((root / "home").rglob("chroma.sqlite3"))
    if not palaces:
        raise FileNotFoundError(f"no chroma.sqlite3 under {root / 'home'}")
    out: dict[str, list[str]] = {}
    # The store's paths were rewritten to where the session jail mounts it (lead ruling A, 2026-12-05): an exported
    # drawer printed the build's host path.
    inside = Path(MP_INSIDE_ROOT) / root.name / view.name
    # Drawers hold the text; closets are index lines pointing at drawers (review r3-more-small-md FIND-7).
    drawers_only = (
        "SELECT m.id, m.key, m.string_value FROM embedding_metadata m JOIN embeddings e ON e.id = m.id "
        "JOIN segments s ON s.id = e.segment_id JOIN collections c ON c.id = s.collection "
        "WHERE c.name = 'mempalace_drawers'"
    )
    for palace in palaces:
        drawers: dict[int, dict[str, str]] = {}
        for rowid, key, value in read_rows(palace, drawers_only):
            drawers.setdefault(rowid, {})[str(key)] = str(value or "")
        for meta in drawers.values():
            source = meta.get("source_file") or meta.get("source") or ""
            text = meta.get("chroma:document") or ""
            if source and text:
                path = Path(source)
                base = next((b for b in (view, inside) if path.is_absolute() and path.is_relative_to(b)), None)
                name = str(path.relative_to(base)) if base else source
                out.setdefault(name, []).append(text)
    return {name: "\n".join(texts) for name, texts in out.items()}


MP_TOOL = LocalTool(
    name="mempalace",
    row="mempalace-md",
    version="3.12.0",
    label="MemPalace over a Markdown copy (the per-unit text Mem0 gets)",
    settings={
        "feed": FEED,
        "llm": "off (--no-llm): its init refinement needs a local Ollama model or an API key; neither is set up",
        "embedding_model": "minilm (default), one shared copy of Chroma's ONNX model (tools/r3-more/mp-chroma)",
        "mode": "projects (default)",
        "device": "cpu (MEMPALACE_EMBEDDING_DEVICE): no CUDA here; build seconds are CPU seconds, qmd's are GPU",
        "onnx_telemetry": ONNX_TELEMETRY,
    },
    env=mp_env,
    build=mp_build,
    export=mp_export,
    jailed=True,
)

LOCAL_TOOLS = {tool.name: tool for tool in (QMD_TOOL, BM_TOOL, MP_TOOL)}
# The coordinator's floor for any 1x build (2026-12-05): other sessions fill /home too.
MIN_FREE_FULL = 15 * 1024**3


def disk_gate(stores: Path, small: bool) -> None:
    free = shutil.disk_usage(stores if stores.exists() else stores.parent).free
    if not small and free < MIN_FREE_FULL:
        raise PermanentError(f"{free / 1024**3:.1f} GB free under {stores}; a full build needs 15 GB")


def code_version() -> dict[str, Any]:
    """The harness commit a bundle was built with; a bundle once predated its reviewed commit (review FIND-6)."""
    from wcatbench.pipeline.memory_r2_provenance import REPO

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603  # nosec B603
            [shutil.which("git") or "/usr/bin/git", *args], cwd=REPO, capture_output=True, text=True, check=False
        ).stdout.strip()

    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--untracked-files=no"))}


def frozen_small(round_: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The frozen slice as written, not recomputed: the dev keys were rebuilt after it was frozen (104 to 82 on
    2026-12-05), which moves the shared selection rule's pick, and every other small store was built on this one."""
    from wcatbench.pipeline import memory_r3_rivals as rivals
    from wcatbench.pipeline.memory_r2_archive import load

    path = round_.stores / "small-slice.json"
    saved = json.loads(path.read_text())
    if saved.get("corpus_md5") != rivals.corpus_target(round_.dataset, round_.size)["md5"]:
        raise PermanentError(f"{path}: corpus md5 differs from the current frozen corpus")
    by_id = {str(record["id"]): record for record in load(round_.dataset)}
    records = [by_id[str(rid)] for rid in saved["records"]]
    return r3.units_from_small_slice(round_.dataset, round_.size, records), records


def full_audits(
    round_: Any,
    root: Path,
    units: list[dict[str, Any]],
    records: list[dict[str, Any]],
    held: dict[str, str],
    manifest: dict[str, list[str]],
    built: dict[str, Any],
) -> dict[str, Any]:
    """Store-check and coverage of a full build. Each record is checked inside its own unit's indexed file, not the
    whole store: stricter, and one pass over 9M characters per record would take hours."""
    by_id = {str(record["id"]): record for record in records}
    rows: list[dict[str, Any]] = []
    for unit in units:
        mine = [by_id[str(rid)] for rid in unit["records"]]
        rows += r3.store_check(mine, [held.get(unit_markdown(unit)[0], "")])["records"]
    provenance = {key: built[key] for key in ("corpus", "corpus_md5", "source_sha256")}
    check = {
        "scope": "each record inside its own unit's indexed file",
        "records_given": len(rows),
        "records_found": sum(row["found"] for row in rows),
        "records": rows,
    }
    (root / "store-check.json").write_text(json.dumps(check | provenance, ensure_ascii=False, indent=1))
    items = [text for text in held.values() if text.strip()]
    coverage = r3.small_coverage(round_.dataset, records, items, by_record(manifest, held))
    (root / "coverage.json").write_text(json.dumps(coverage | provenance, ensure_ascii=False, indent=1))
    hits = sum(row["hit"] for row in coverage["coverage"])
    return built | {
        "records_found": f"{check['records_found']}/{check['records_given']}",
        "values_held": f"{hits}/{len(coverage['coverage'])}",
    }


def build(round_: Any, name: str, small: bool) -> dict[str, Any]:
    """Write (once) the shared Markdown folder, copy it, let the tool index it, read the store back and write the
    audits. Rerun to resume."""
    from wcatbench.pipeline import memory_r3_rivals as rivals
    from wcatbench.pipeline.memory_r2_archive import load

    tool = LOCAL_TOOLS[name]
    disk_gate(round_.stores, small)
    corpus = rivals.corpus_target(round_.dataset, round_.size)
    if small:
        units, records = frozen_small(round_)
        source = units_folder(round_.stores / f"{UNITS_MD}{rivals.SMALL_SUFFIX}", units, corpus["md5"])
        root = round_.stores / f"{tool.row}{rivals.SMALL_SUFFIX}"
    else:
        records = load(round_.dataset)
        units = r3.units(records)
        source = units_folder(round_.stores / UNITS_MD, units, corpus["md5"])
        root = round_.stores / tool.row
    before = r3.native_digest(source)
    root.mkdir(parents=True, exist_ok=True)
    view = root / VIEW
    given = copy_view(source, view)
    inside = f"{r3.RIVAL_STORE_INSIDE}/{root.name}"
    if tool.jailed:
        # A rerun resumes on host paths, then moves them back below
        move_paths(root, inside, str(root))
    started = time.monotonic()
    load_before = os.getloadavg()[1]
    result = tool.build(root, view)
    seconds = round(time.monotonic() - started)
    # Builds share the machine with timed benchmark sessions and run at nice 19, so seconds are not a tool's speed.
    timing = {
        "nice": os.nice(0),
        "load_5min_start": round(load_before, 1),
        "load_5min_end": round(os.getloadavg()[1], 1),
        "cores": os.cpu_count(),
        "fair_speed_number": False,
    }
    if r3.native_digest(source) != before:
        raise PermanentError(f"{tool.name} changed the shared folder {source}")
    held = tool.export(root, view)
    jailed = move_paths(root, str(root), inside) if tool.jailed else 0
    manifest = manifest_of(source)
    indexed = sum(1 for name in manifest if held.get(name, "").strip())
    built = {
        "tool": tool.name,
        "row": tool.row,
        "label": tool.label,
        "version": tool.version,
        "settings": tool.settings,
        "source": str(source),
        "source_sha256": before,
        "source_unchanged": True,
        "given_by_extension": given,
        "units": len(manifest),
        "units_indexed": indexed,
        "store_paths": {"moved_to": inside, "values": jailed} if tool.jailed else "as built",
        "indexed_characters": sum(len(text) for text in held.values()),
        "seconds": seconds,
        "timing": timing,
        # The store itself: not the fed copy and not model caches (rglob does not follow the shared model link).
        "disk_bytes": sum(
            p.stat().st_size
            for p in root.rglob("*")
            if p.is_file() and p.relative_to(root).parts[0] != VIEW and ".cache" not in p.relative_to(root).parts
        ),
        "env": {key: value for key, value in tool.env(root).items() if key not in ("PATH", "HOME")},
        "at": datetime.now(UTC).isoformat(),
        "code": code_version(),
        "corpus": corpus["corpus"],
        "corpus_md5": corpus["md5"],
    } | result
    if small:
        built |= {
            "slice": str(round_.stores / "small-slice.json"),
            "slice_sha256": hashlib.sha256((round_.stores / "small-slice.json").read_bytes()).hexdigest(),
        }
    (root / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
    if not small:
        return full_audits(round_, root, units, records, held, manifest, built)
    files = {unit["id"]: unit_markdown(unit)[0] for unit in units}
    inputs = {uid: {"file": name, "indexed": bool(held.get(name, "").strip())} for uid, name in files.items()}
    inspection = r3.small_inspection(root, units, records, built, inputs)
    items = [text for text in held.values() if text.strip()]
    provenance = {key: built[key] for key in ("corpus", "corpus_md5", "slice", "slice_sha256", "source_sha256")}
    (root / "store-check.json").write_text(
        json.dumps(r3.store_check(records, items) | provenance, ensure_ascii=False, indent=1)
    )
    coverage = r3.small_coverage(round_.dataset, records, items, by_record(manifest, held))
    (root / "coverage.json").write_text(json.dumps(coverage | provenance, ensure_ascii=False, indent=1))
    return {"build": built, "inspection": str(inspection)}

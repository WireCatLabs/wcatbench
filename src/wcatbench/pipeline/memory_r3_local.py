"""memory-r3 local rivals: qmd, Basic Memory and MemPalace over the native export, as each ships.

Each tool gets its own copy of the files Memory Bank's raw/ gets (the native export without imports.json), never a
hard link: Basic Memory writes frontmatter into the notes it indexes and MemPalace writes mempalace.yaml into the
folder it mines, and a write through a shared inode would change the export every row reads. The export's digest is
compared before and after every build.

What a tool indexes is its own choice: qmd reads `**/*.md` by default, Basic Memory reads Markdown (other files become
title-only entries), MemPalace's projects mode reads its own list of text extensions and its extract mode office
documents. The row is named for what the store holds, counted per file extension from the store itself.

Coverage reads each tool's own index (qmd's content table, Basic Memory's note content, MemPalace's drawers), keyed by
file path and mapped to record ids through imports.json, so a value counts only inside its own evidence records.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
import subprocess  # nosec B404
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r3 as r3

TOOLS = Path(os.environ.get("WCATBENCH_R3_LOCAL_TOOLS", str(r3.TOOLS / "r3-more")))
VIEW = "raw"
STEPS = "steps.csv"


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
    notes: list[str] = field(default_factory=list)


def base_env(root: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root / "home"),
        "TZ": "UTC",
        "NO_COLOR": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "DBUS_SESSION_BUS_ADDRESS": "disabled:",
    }


def run(tool: LocalTool, root: Path, *argv: str, timeout: int = 12 * 3600) -> str:
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603  # nosec B603
        list(argv), env=tool.env(root), cwd=root, capture_output=True, text=True, timeout=timeout, check=False
    )
    # Progress bars redraw with carriage returns; the log keeps the last state of each line.
    tail = "\n".join(line.rsplit("\r", 1)[-1] for line in (done.stdout + done.stderr).splitlines())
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


def copy_view(native: Path, into: Path) -> dict[str, Any]:
    """The bank's raw/ file set (memory_r3.link_view's skip list) as an own copy; mtimes kept, since a document's
    date is its mtime. Kept on a rerun when the export is unchanged, so a resumed build indexes the same files."""
    stamp = into.parent / f"{into.name}.source.json"
    current = {"digest": r3.tree_digest(native), "skip": sorted(r3.CEILING_SKIP)}
    old = json.loads(stamp.read_text()) if stamp.exists() else {}
    if into.exists() and {key: old.get(key) for key in current} == current:
        return dict(old["counts"])
    if into.exists():
        raise PermanentError(f"{into} holds an older copy of the export: remove {into.parent} and build again")
    counts: Counter[str] = Counter()
    for path in sorted(native.rglob("*")):
        relative = path.relative_to(native)
        if not path.is_file() or str(relative) in r3.CEILING_SKIP:
            continue
        target = into / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        counts[extension(target)] += 1
    stamp.write_text(json.dumps(current | {"counts": dict(sorted(counts.items()))}, indent=1))
    return dict(sorted(counts.items()))


def extension(path: Path | str) -> str:
    return Path(path).suffix.lower() or "(none)"


def by_record(native: Path, held: dict[str, str]) -> dict[str, list[str]]:
    """What the store holds per record id: the indexed text of each file an import entry names (or of every file
    under the folder it names). A record whose files the tool did not index gets nothing, so its values miss."""
    out: dict[str, list[str]] = {}
    for entry in r3.imports_of(native):
        path = str(entry.get("path") or "")
        if not path or path == "-" or not entry.get("records"):
            continue
        texts = [text for name, text in held.items() if name == path or name.startswith(f"{path.rstrip('/')}/")]
        for rid in entry["records"]:
            out.setdefault(str(rid), []).extend(texts)
    # small_coverage reads an empty list as "no provenance" and searches the whole store; a known file the tool
    # left out must miss inside its own records instead.
    return {rid: texts or [""] for rid, texts in out.items()}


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
    row="qmd-raw",
    version="2.9.0",
    label="qmd over the native files (its default mask: Markdown only)",
    settings={"mask": "**/*.md (default)", "embed_timeout": "0 (no cap; a rerun resumes anyway)"},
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
    """Each entity's stored Markdown; a non-Markdown file is an entity with a title and no content."""
    rows = read_rows(
        root / "home" / ".basic-memory" / "memory.db",
        "SELECT e.file_path, e.title, coalesce(n.markdown_content, '') FROM entity e "
        "JOIN project p ON p.id = e.project_id LEFT JOIN note_content n ON n.entity_id = e.id WHERE p.name = ?",
        (BM_PROJECT,),
    )
    return {str(path): f"{title}\n{content}" if content else "" for path, title, content in rows}


BM_TOOL = LocalTool(
    name="basic-memory",
    row="basic-memory-raw",
    version="1.0.0",
    label="Basic Memory over the native files (reads Markdown; other files are title-only entries)",
    settings={
        "auto_update": "false (no update download during a run)",
        "default_project": f"{BM_PROJECT} (the copy; `main` stays empty)",
        "semantic_embedding_model": "bge-small-en-v1.5 (default)",
    },
    env=bm_env,
    build=bm_build,
    export=bm_export,
)


# MemPalace 3.12.0 (PyPI mempalace[extract]): `init --yes --no-llm`, then its default projects mode (text files) and
# its extract mode (office documents and PDFs, the documented `extract` extra) over the copy.
MP_HOME = TOOLS / "mempalace-3.12.0"
MEMPALACE = MP_HOME / "venv" / "bin" / "mempalace"


def mp_env(root: Path) -> dict[str, str]:
    return base_env(root) | {
        "PATH": f"{MEMPALACE.parent}:/usr/bin:/bin",
        "HF_HOME": str(TOOLS / "mp-hf"),
        "MEMPALACE_EMBEDDING_DEVICE": "cpu",
        "ANONYMIZED_TELEMETRY": "False",
    }


def mp_build(root: Path, view: Path) -> dict[str, Any]:
    (root / "home").mkdir(parents=True, exist_ok=True)
    if not (view / "mempalace.yaml").exists():
        run(MP_TOOL, root, str(MEMPALACE), "init", str(view), "--yes", "--no-llm")
    # A second mine skips files already filed, so a rerun resumes.
    projects = run(MP_TOOL, root, str(MEMPALACE), "mine", str(view))
    extract = run(MP_TOOL, root, str(MEMPALACE), "mine", str(view), "--mode", "extract")
    status = run(MP_TOOL, root, str(MEMPALACE), "status")
    return {
        "projects_tail": projects.strip().splitlines()[-12:],
        "extract_tail": extract.strip().splitlines()[-12:],
        "status": status.strip().splitlines()[:30],
    }


def mp_export(root: Path, view: Path) -> dict[str, str]:
    """Drawers by their source file. Chroma keeps a drawer's text and metadata in embedding_metadata."""
    palaces = sorted((root / "home").rglob("chroma.sqlite3"))
    if not palaces:
        raise FileNotFoundError(f"no chroma.sqlite3 under {root / 'home'}")
    out: dict[str, list[str]] = {}
    for palace in palaces:
        rows = read_rows(palace, "SELECT id, key, string_value FROM embedding_metadata")
        drawers: dict[int, dict[str, str]] = {}
        for rowid, key, value in rows:
            drawers.setdefault(rowid, {})[str(key)] = str(value or "")
        for meta in drawers.values():
            source = meta.get("source_file") or meta.get("source") or ""
            text = meta.get("chroma:document") or ""
            if source and text:
                path = Path(source)
                name = str(path.relative_to(view)) if path.is_absolute() and path.is_relative_to(view) else source
                out.setdefault(name, []).append(text)
    return {name: "\n".join(texts) for name, texts in out.items()}


MP_TOOL = LocalTool(
    name="mempalace",
    row="mempalace-raw",
    version="3.12.0",
    label="MemPalace over the native files (projects mode for text files, extract mode for documents)",
    settings={
        "llm": "off (--no-llm): its init refinement needs a local Ollama model or an API key; neither is set up",
        "embedding_model": "minilm (default)",
        "modes": "projects (default) + extract (office documents and PDFs, mempalace[extract])",
    },
    env=mp_env,
    build=mp_build,
    export=mp_export,
)

LOCAL_TOOLS = {tool.name: tool for tool in (QMD_TOOL, BM_TOOL, MP_TOOL)}


def frozen_small(round_: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Path, list[dict[str, Any]]]:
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
    units = r3.units_from_small_slice(round_.dataset, round_.size, records)
    native = round_.stores / "wcat-b-small" / "native"
    if not (native / "imports.json").exists():
        raise PermanentError(f"no shared small export at {native}")
    return units, records, native, r3.imports_of(native)


def build(round_: Any, name: str, small: bool) -> dict[str, Any]:
    """Copy the export, let the tool index it, read the store back and write the audits. Rerun to resume."""
    from wcatbench.pipeline import memory_r3_rivals as rivals

    tool = LOCAL_TOOLS[name]
    if small:
        units, records, native, entries = frozen_small(round_)
        root = round_.stores / f"{tool.row}{rivals.SMALL_SUFFIX}"
    else:
        native, root = round_.native, round_.stores / tool.row
    before = r3.native_digest(native)
    root.mkdir(parents=True, exist_ok=True)
    view = root / VIEW
    given = copy_view(native, view)
    started = time.monotonic()
    result = tool.build(root, view)
    seconds = round(time.monotonic() - started)
    if r3.native_digest(native) != before:
        raise PermanentError(f"{tool.name} changed the shared export {native}")
    held = tool.export(root, view)
    indexed = Counter(extension(path) for path, text in held.items() if text.strip())
    built = {
        "tool": tool.name,
        "row": tool.row,
        "label": tool.label,
        "version": tool.version,
        "settings": tool.settings,
        "given_by_extension": given,
        "indexed_by_extension": dict(sorted(indexed.items())),
        "indexed_characters": sum(len(text) for text in held.values()),
        "seconds": seconds,
        "disk_bytes": sum(
            p.stat().st_size for p in root.rglob("*") if p.is_file() and p.relative_to(root).parts[0] != VIEW
        ),
        "at": datetime.now(UTC).isoformat(),
        "native": str(native),
        "native_unchanged": True,
    } | result
    if small:
        built |= r3.slice_provenance(round_.dataset, round_.size, native)
    else:
        built |= {"corpus": rivals.corpus_target(round_.dataset, round_.size)}
    (root / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
    if not small:
        return built
    items = [text for text in held.values() if text.strip()]
    per_record = by_record(native, held)
    inputs = r3.native_inputs(units, entries)
    for unit_inputs in inputs.values():
        unit_inputs["indexed"] = [
            name for name in held if any(name == f or name.startswith(f"{f}/") for f in unit_inputs["native_files"])
        ]
    inspection = r3.small_inspection(root, units, records, built, inputs)
    r3.write_small_audits(
        root, round_.dataset, round_.size, native, records, items, r3.store_check(records, items), per_record
    )
    return {"build": built, "inspection": str(inspection)}

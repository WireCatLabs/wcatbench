"""memory-r3 local rivals: the shared per-unit Markdown folder, its copy, the shared-folder guard and per-record
provenance from a stub tool. No tool binary runs here."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_local as local_

RECORDS = [
    {
        "id": "r1",
        "unit": "u1",
        "kind": "note",
        "timestamp": "2025-09-19T08:00:00+00:00",
        "source": "notes/Vault/Daily",
        "author": "Ann Example",
        "text": "Boiler service at 09:30",
        "metadata": {"title": "Daily"},
    },
    {
        "id": "r2",
        "unit": "u2",
        "kind": "mail",
        "timestamp": "2025-09-20T10:00:00+00:00",
        "source": "mail/personal",
        "author": "Bob Example",
        "text": "Rent is 1240 from June",
        "metadata": {"subject": "Rent"},
    },
]


def folder(tmp_path: Path) -> tuple[Path, list[dict[str, Any]]]:
    units = r3.units(RECORDS)
    return local_.units_folder(tmp_path / "units-md", units, "md5"), units


def test_each_unit_file_holds_exactly_what_mem0_adds(tmp_path: Path) -> None:
    source, units = folder(tmp_path)
    for unit in units:
        name, _ = local_.unit_markdown(unit)
        text = (source / name).read_text()
        assert text.startswith("---\ndate: ")
        for message in unit["messages"]:
            assert message["content"] in text
        assert f"kind: {json.dumps(unit['metadata']['kind'])}" in text
    assert sorted(rid for rids in local_.manifest_of(source).values() for rid in rids) == ["r1", "r2"]


def test_the_folder_is_written_once_and_refused_for_other_units(tmp_path: Path) -> None:
    source, units = folder(tmp_path)
    stamp = r3.tree_digest(source)
    assert local_.units_folder(source, units, "md5") == source
    assert r3.tree_digest(source) == stamp
    with pytest.raises(PermanentError, match="other units"):
        local_.units_folder(source, units[:1], "md5")
    name, _ = local_.unit_markdown(units[0])
    (source / name).write_text("edited\n")
    with pytest.raises(PermanentError, match="files differ"):
        local_.units_folder(source, units, "md5")


def test_copy_view_is_an_own_copy(tmp_path: Path) -> None:
    source, units = folder(tmp_path)
    view = tmp_path / "store" / "raw"
    assert local_.copy_view(source, view) == {".md": 2}
    name, _ = local_.unit_markdown(units[0])
    assert (view / name).stat().st_ino != (source / name).stat().st_ino
    (view / name).write_text("---\npermalink: a\n---\n")
    assert "Boiler" in (source / name).read_text()
    assert local_.copy_view(source, view) == {".md": 2}


def test_by_record_reads_only_what_the_tool_indexed(tmp_path: Path) -> None:
    source, units = folder(tmp_path)
    first, _ = local_.unit_markdown(units[0])
    held = {first: "Boiler service at 09:30"}
    assert local_.by_record(local_.manifest_of(source), held) == {"r1": ["Boiler service at 09:30"], "r2": [""]}


def test_a_full_build_refuses_under_15_gb_free(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(local_.shutil, "disk_usage", lambda path: SimpleNamespace(free=14 * 1024**3))
    local_.disk_gate(tmp_path, small=True)
    with pytest.raises(PermanentError, match="needs 15 GB"):
        local_.disk_gate(tmp_path, small=False)


def test_a_full_build_checks_each_record_inside_its_own_unit_file(tmp_path: Path, monkeypatch: Any) -> None:
    def indexes_one(root: Path, view: Path) -> dict[str, str]:
        name = local_.unit_markdown(r3.units(RECORDS)[0])[0]
        return {name: (view / name).read_text()}

    tool = local_.LocalTool(
        name="stub",
        row="stub-md",
        version="0",
        label="stub",
        settings={},
        env=local_.base_env,
        build=lambda root, view: {},
        export=indexes_one,
    )
    monkeypatch.setitem(local_.LOCAL_TOOLS, "stub", tool)
    monkeypatch.setattr(local_, "MIN_FREE_FULL", 0)
    monkeypatch.setattr("wcatbench.pipeline.memory_r2_archive.load", lambda dataset: RECORDS)
    monkeypatch.setattr(
        "wcatbench.pipeline.memory_r3_rivals.corpus_target", lambda dataset, size: {"corpus": "c", "md5": "md5"}
    )
    monkeypatch.setattr(r3, "small_coverage", lambda dataset, records, items, by_record: {"coverage": []})
    round_ = SimpleNamespace(stores=tmp_path, dataset=tmp_path, size="1x")
    built = local_.build(round_, "stub", small=False)
    check = json.loads((tmp_path / "stub-md" / "store-check.json").read_text())
    assert built["records_found"] == "1/2"
    assert [row["found"] for row in check["records"]] == [True, False]


def test_mempalace_export_names_drawers_by_host_or_jail_path(tmp_path: Path) -> None:
    root = tmp_path / "mempalace-md"
    view = root / "raw"
    palace = root / "home" / ".config" / "mempalace" / "palace"
    palace.mkdir(parents=True)
    db = sqlite3.connect(palace / "chroma.sqlite3")
    db.executescript(
        "CREATE TABLE collections (id TEXT, name TEXT); CREATE TABLE segments (id TEXT, collection TEXT);"
        "CREATE TABLE embeddings (id INTEGER, segment_id TEXT);"
        "CREATE TABLE embedding_metadata (id INTEGER, key TEXT, string_value TEXT);"
        "INSERT INTO collections VALUES ('c', 'mempalace_drawers'); INSERT INTO segments VALUES ('s', 'c');"
        "INSERT INTO embeddings VALUES (1, 's'), (2, 's');"
    )
    rows = [
        (1, "source_file", f"{view}/message/a.md"),
        (1, "chroma:document", "host"),
        (2, "source_file", "/data/mempalace-md/raw/message/b.md"),
        (2, "chroma:document", "jail"),
    ]
    db.executemany("INSERT INTO embedding_metadata VALUES (?, ?, ?)", rows)
    db.commit()
    db.close()
    assert local_.mp_export(root, view) == {"message/a.md": "host", "message/b.md": "jail"}


def test_build_refuses_a_tool_that_writes_into_the_shared_folder(tmp_path: Path, monkeypatch: Any) -> None:
    source, units = folder(tmp_path)

    def writes_source(root: Path, view: Path) -> dict[str, Any]:
        (source / local_.unit_markdown(units[0])[0]).write_text("changed\n")
        return {}

    tool = local_.LocalTool(
        name="stub",
        row="stub-md",
        version="0",
        label="stub",
        settings={},
        env=local_.base_env,
        build=writes_source,
        export=lambda root, view: {},
    )
    monkeypatch.setitem(local_.LOCAL_TOOLS, "stub", tool)
    monkeypatch.setattr(local_, "MIN_FREE_FULL", 0)
    monkeypatch.setattr("wcatbench.pipeline.memory_r2_archive.load", lambda dataset: RECORDS)
    monkeypatch.setattr(
        "wcatbench.pipeline.memory_r3_rivals.corpus_target", lambda dataset, size: {"corpus": "c", "md5": "md5"}
    )
    round_ = SimpleNamespace(stores=tmp_path, dataset=tmp_path, size="1x")
    with pytest.raises(PermanentError, match="changed the shared folder"):
        local_.build(round_, "stub", small=False)


def test_move_paths_points_configs_and_databases_at_the_jail_mount_and_back(tmp_path: Path) -> None:
    # stage-3 pilot2: `bm project list` printed the build's host path and the leak gate rejected the session
    root = tmp_path / "basic-memory-md"
    (root / "home" / ".basic-memory").mkdir(parents=True)
    config = root / "home" / ".basic-memory" / "config.json"
    config.write_text(json.dumps({"projects": {"archive": {"path": f"{root}/raw"}}}))
    db = sqlite3.connect(root / "home" / ".basic-memory" / "memory.db")
    db.execute("CREATE TABLE project (name TEXT, path TEXT, n INTEGER)")
    db.execute("INSERT INTO project VALUES ('archive', ?, 1)", (f"{root}/raw",))
    db.execute("CREATE VIRTUAL TABLE search USING fts5(body)")
    db.execute("INSERT INTO search VALUES ('notes')")
    db.commit()
    db.close()
    assert local_.move_paths(root, str(root), "/data/basic-memory-md") == 2
    assert "/data/basic-memory-md/raw" in config.read_text()
    db = sqlite3.connect(root / "home" / ".basic-memory" / "memory.db")
    assert db.execute("SELECT path, n FROM project").fetchone() == ("/data/basic-memory-md/raw", 1)
    db.close()
    assert local_.move_paths(root, "/data/basic-memory-md", str(root)) == 2
    assert str(root) in config.read_text()

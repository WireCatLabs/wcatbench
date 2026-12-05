"""memory-r3 local rivals: the copied export, the shared-export guard and per-record provenance from a stub tool.
No tool binary runs here."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_local as local_


def native(tmp_path: Path) -> Path:
    root = tmp_path / "native"
    (root / "notes").mkdir(parents=True)
    (root / "mail").mkdir()
    (root / "notes" / "a.md").write_text("Boiler service at 09:30\n")
    (root / "mail" / "box.mbox").write_text("From x\n\nRent is 1240\n")
    os.utime(root / "notes" / "a.md", (1_700_000_000, 1_700_000_000))
    entries = [{"path": "notes", "records": ["r1"]}, {"path": "mail/box.mbox", "records": ["r2"]}]
    (root / "imports.json").write_text(json.dumps(entries))
    return root


def test_copy_view_is_an_own_copy_without_the_import_list(tmp_path: Path) -> None:
    source = native(tmp_path)
    view = tmp_path / "store" / "raw"
    counts = local_.copy_view(source, view)
    assert counts == {".mbox": 1, ".md": 1}
    assert not (view / "imports.json").exists()
    assert (view / "notes" / "a.md").stat().st_ino != (source / "notes" / "a.md").stat().st_ino
    assert int((view / "notes" / "a.md").stat().st_mtime) == 1_700_000_000
    (view / "notes" / "a.md").write_text("---\npermalink: a\n---\n")
    assert (source / "notes" / "a.md").read_text() == "Boiler service at 09:30\n"
    assert local_.copy_view(source, view) == counts


def test_copy_view_refuses_a_stale_copy(tmp_path: Path) -> None:
    source = native(tmp_path)
    view = tmp_path / "store" / "raw"
    local_.copy_view(source, view)
    (source / "notes" / "b.md").write_text("new\n")
    with pytest.raises(PermanentError, match="older copy"):
        local_.copy_view(source, view)


def test_by_record_reads_only_what_the_tool_indexed(tmp_path: Path) -> None:
    source = native(tmp_path)
    held = {"notes/a.md": "Boiler service at 09:30"}
    assert local_.by_record(source, held) == {"r1": ["Boiler service at 09:30"], "r2": [""]}


def test_build_refuses_a_tool_that_writes_into_the_shared_export(tmp_path: Path, monkeypatch: Any) -> None:
    source = native(tmp_path)

    def writes_source(root: Path, view: Path) -> dict[str, Any]:
        (source / "notes" / "a.md").write_text("changed\n")
        return {}

    tool = local_.LocalTool(
        name="stub",
        row="stub-raw",
        version="0",
        label="stub",
        settings={},
        env=local_.base_env,
        build=writes_source,
        export=lambda root, view: {},
    )
    monkeypatch.setitem(local_.LOCAL_TOOLS, "stub", tool)
    round_ = SimpleNamespace(native=source, stores=tmp_path / "stores", dataset=tmp_path, size="1x")
    with pytest.raises(PermanentError, match="changed the shared export"):
        local_.build(round_, "stub", small=False)
    assert r3.native_digest(source)

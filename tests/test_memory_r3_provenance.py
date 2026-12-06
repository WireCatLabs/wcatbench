"""What each store holds per record (the store-check provenance): the ceiling's byte-for-byte rule, files named by
the import list, OpenViking's resource folders and an extraction store's memories."""

from __future__ import annotations

import json
from pathlib import Path

from wcatbench.pipeline import memory_r3 as r3


def native_folder(root: Path) -> Path:
    native = root / "native"
    (native / "slack" / "general").mkdir(parents=True)
    (native / "notes").mkdir()
    (native / "slack" / "general" / "2024-12-01.json").write_text('[{"text": "boiler on Friday"}]')
    (native / "slack" / "general" / "2024-12-02.json").write_text('[{"text": "plumber at nine"}]')
    (native / "notes" / "rent.md").write_text("Rent is 1450 a month\n")
    (native / "notes" / "spare.md").write_text("nobody imports this\n")
    entries = [
        {"path": "slack", "records": ["r1", "r2"], "command": "wcat import slack"},
        {"path": "notes/rent.md", "records": ["r3"]},
        {"path": "-", "records": ["r9"]},
        {"path": "notes/spare.md", "records": []},
    ]
    (native / "imports.json").write_text(json.dumps(entries))
    return native


def test_ceiling_check_names_missing_and_changed_files_but_not_the_import_list(tmp_path: Path) -> None:
    native = native_folder(tmp_path)
    ceiling = tmp_path / "ceiling"
    r3.link_view(native, ceiling)
    (ceiling / "notes" / "spare.md").unlink()
    (ceiling / "notes" / "rent.md").unlink()
    (ceiling / "notes" / "rent.md").write_text("Rent is 1500 a month\n")

    check = r3.archive_store_check(native, ceiling, [])

    assert not (ceiling / "imports.json").exists()
    assert check["files_missing"] == ["notes/spare.md"]
    assert check["files_changed"] == ["notes/rent.md"]
    assert "imports.json is left out" in check["ceiling_rule"]


def test_files_by_record_follows_each_import_entry(tmp_path: Path) -> None:
    native = native_folder(tmp_path)

    held = r3.files_by_record(native, native)

    assert set(held) == {"r1", "r2", "r3"}
    assert held["r1"] == held["r2"]
    assert any("boiler on Friday" in text for text in held["r1"])
    assert any("plumber at nine" in text for text in held["r1"])
    assert held["r3"] == [r3.file_text(native / "notes" / "rent.md")]


def test_openviking_folders_map_to_one_unit_or_none(tmp_path: Path) -> None:
    def unit(uid: str, first_line: str, records: list[str]) -> dict[str, object]:
        return {"id": uid, "records": records, "messages": [{"content": f"{first_line}\nbody"}]}

    units = [
        unit("u1", "2024-12-01 note Rent", ["r1"]),
        unit("u2", "2024-12-02 chat Boiler", ["r2", "r3"]),
        unit("u3", "2024-12-02 chat", ["r4"]),
    ]
    archive = tmp_path / "archive"
    for name, text in {
        "2024-12-01_note_Rent_0a1b2c3d": "rent summary",
        "2024-12-02_chat_Boiler": "boiler summary",
        "unrelated": "nobody",
    }.items():
        (archive / name).mkdir(parents=True)
        (archive / name / ".overview.md").write_text(text)

    held = r3.openviking_by_record(units, archive)

    # The Boiler folder's name starts with u3's stem too, so it has no single owner and stays out.
    assert held == {"r1": ["rent summary"]}
    assert r3.openviking_by_record(units, tmp_path / "none") == {}


def test_memories_reach_records_through_their_unit() -> None:
    units = [{"id": "u1", "records": ["r1", "r2"]}, {"id": "u2", "records": ["r3"]}]
    memories = [
        {"memory": "Rent is 1450", "metadata": {"rid": "u1"}},
        {"memory": "Boiler on Friday", "metadata": {"rid": "u1"}},
        {"memory": "no unit"},
    ]

    held = r3.memories_by_record(units, memories)

    assert held == {"r1": ["Rent is 1450", "Boiler on Friday"], "r2": ["Rent is 1450", "Boiler on Friday"], "r3": []}

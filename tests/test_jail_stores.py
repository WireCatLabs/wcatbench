"""core.jail read_only_stores: a store folder whose databases stay on disk, read-only, under a throwaway overlay."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from wcatbench.core.jail import Jail, database_files

INSIDE = "/home/agent/.local/share/WireCat"


def store(folder: Path) -> Path:
    folder.mkdir()
    with sqlite3.connect(folder / "wirecat.db") as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE notes (body TEXT)")
        # About 2 MB, so a copy into the overlay's tmpfs would show well above the bound the test sets.
        con.executemany("INSERT INTO notes VALUES (?)", [(f"note {n} " + "x" * 1000,) for n in range(2000)])
    con.close()
    return folder


def digest(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def describe_database_files() -> None:
    def it_takes_databases_and_their_logs_but_not_the_shared_memory_file(tmp_path: Path) -> None:
        for name in ("wirecat.db", "wirecat.db-wal", "wirecat.db-shm", "index.sqlite", "notes.txt", "x.db.bak"):
            (tmp_path / name).write_text("x")
        (tmp_path / "models").mkdir()
        assert database_files(tmp_path) == ["index.sqlite", "wirecat.db", "wirecat.db-wal"]

    def it_finds_nothing_in_a_missing_folder(tmp_path: Path) -> None:
        assert database_files(tmp_path / "missing") == []


def describe_read_only_stores() -> None:
    def it_overlays_the_folder_then_binds_each_database_read_only_on_top(tmp_path: Path) -> None:
        folder = store(tmp_path / "WireCat")
        (folder / "wirecat.db-wal").write_text("")
        command = Jail(read_only_stores=((folder, INSIDE),)).command(["true"])
        at = command.index("--overlay-src")
        assert command[at : at + 4] == ["--overlay-src", str(folder), "--tmp-overlay", INSIDE]
        assert command[at + 4 : at + 10] == [
            "--ro-bind",
            str(folder / "wirecat.db"),
            f"{INSIDE}/wirecat.db",
            "--ro-bind",
            str(folder / "wirecat.db-wal"),
            f"{INSIDE}/wirecat.db-wal",
        ]

    def it_mounts_the_store_before_an_overlay_inside_it(tmp_path: Path) -> None:
        folder = store(tmp_path / "WireCat")
        model = tmp_path / "mmarco"
        model.mkdir()
        command = Jail(read_only_stores=((folder, INSIDE),), overlays=((model, f"{INSIDE}/models/mmarco"),)).command(
            ["true"]
        )
        assert command.index(str(folder)) < command.index(str(model))

    def it_is_a_plain_overlay_for_a_folder_with_no_database(tmp_path: Path) -> None:
        # memory-r3's empty-store row: wcat-b's models and engines, no database.
        (tmp_path / "models").mkdir()
        command = Jail(read_only_stores=((tmp_path, INSIDE),)).command(["true"])
        at = command.index("--overlay-src")
        assert command[at : at + 4] == ["--overlay-src", str(tmp_path), "--tmp-overlay", INSIDE]
        assert command[at + 4] != "--ro-bind"

    @pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")
    def it_reads_the_database_refuses_a_write_and_copies_nothing_into_memory(tmp_path: Path) -> None:
        folder = store(tmp_path / "WireCat")
        before = digest(folder)
        probe = (
            "import sqlite3, os, sys\n"
            "con = sqlite3.connect(sys.argv[1] + '/wirecat.db')\n"  # read-write, as a CLI opens it
            "print(con.execute('SELECT count(*) FROM notes').fetchone()[0])\n"
            "try:\n"
            "    con.execute(\"INSERT INTO notes VALUES ('new')\"); con.commit(); print('wrote')\n"
            "except sqlite3.OperationalError as error:\n"
            "    print('refused:', error)\n"
            "open(sys.argv[1] + '/lock', 'w').write('small files still go to the overlay')\n"
            "s = os.statvfs(sys.argv[1])\n"
            "print((s.f_blocks - s.f_bfree) * s.f_frsize // 1024)\n"
        )
        done = subprocess.run(
            Jail(read_only_stores=((folder, INSIDE),), network=False, workdir=INSIDE).command(
                ["/usr/bin/python3", "-I", "-c", probe, INSIDE]
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        count, write, used_kb = done.stdout.split("\n")[:3]
        assert (count, write) == ("2000", "refused: attempt to write a readonly database"), done.stderr
        # statfs on the overlay reports its tmpfs upper layer: the -shm and the lock file, not the database.
        assert int(used_kb) < 256
        assert digest(folder) == before

    @pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")
    def it_reads_rows_that_are_still_only_in_the_write_ahead_log(tmp_path: Path) -> None:
        folder = store(tmp_path / "WireCat")
        # A writer that exits without closing leaves its rows in -wal, unchecked into the database (as a store whose
        # last writer was killed, or one copied while open).
        writer = (
            "import os, sqlite3, sys\n"
            "con = sqlite3.connect(sys.argv[1])\n"
            "con.execute(\"INSERT INTO notes VALUES ('only in the log')\"); con.commit()\n"
            "os._exit(0)\n"
        )
        subprocess.run(["/usr/bin/python3", "-I", "-c", writer, str(folder / "wirecat.db")], check=True)
        assert (folder / "wirecat.db-wal").stat().st_size > 0
        before = digest(folder)
        reader = (
            "import sqlite3, sys\n"
            "con = sqlite3.connect(sys.argv[1] + '/wirecat.db')\n"
            "print(con.execute('SELECT count(*) FROM notes').fetchone()[0])\n"
        )
        done = subprocess.run(
            Jail(read_only_stores=((folder, INSIDE),), network=False, workdir=INSIDE).command(
                ["/usr/bin/python3", "-I", "-c", reader, INSIDE]
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.stdout.strip() == "2001", done.stderr
        assert digest(folder) == before

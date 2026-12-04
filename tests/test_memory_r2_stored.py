import json
import sqlite3
from types import SimpleNamespace

import pytest

from wcatbench.pipeline import memory_r2_stored as stored


def database(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE messages (id INTEGER, body TEXT, sender TEXT)")
    db.execute("CREATE VIRTUAL TABLE messages_fts USING fts5(body)")
    db.executemany("INSERT INTO messages VALUES (?, ?, ?)", rows)
    db.executemany("INSERT INTO messages_fts VALUES (?)", [(r[1],) for r in rows])
    db.commit()
    db.close()


def describe_local_stores():
    def it_reads_each_row_of_a_database_once_and_writes_nothing_beside_it(tmp_path):
        path = tmp_path / "home" / ".local" / "share" / "WireCat" / "wirecat.db"
        database(path, [(1, "реестр уйдёт в банк в 9:40", "Громова"), (2, None, "x")])
        before = sorted(p.name for p in path.parent.iterdir())
        found = stored.wcat(tmp_path)
        assert found.items == ["реестр уйдёт в банк в 9:40 Громова"]
        assert sorted(p.name for p in path.parent.iterdir()) == before

    def it_fails_when_a_store_has_no_database(tmp_path):
        with pytest.raises(FileNotFoundError):
            stored.wcat(tmp_path)
        with pytest.raises(FileNotFoundError):
            stored.mempalace(tmp_path)

    def it_reads_the_palace(tmp_path):
        database(tmp_path / "home" / ".config" / "palace" / "chroma.sqlite3", [(1, "чат про корт", "a")])
        assert stored.mempalace(tmp_path).items == ["чат про корт"]

    def it_reads_text_files_and_skips_binary_ones(tmp_path):
        (tmp_path / "archive" / "mail").mkdir(parents=True)
        (tmp_path / "archive" / "mail" / "inbox.mbox").write_text("From: Оля\n\nсчёт эквайринга")
        (tmp_path / "archive" / "blob.bin").write_bytes(b"\0\1\2")
        assert stored.ceiling(tmp_path).items == ["From: Оля\n\nсчёт эквайринга"]

    def it_reads_the_bank_the_notes_and_the_viking_resources(tmp_path):
        (tmp_path / "curated" / "memory-bank").mkdir(parents=True)
        (tmp_path / "curated" / "AGENTS.md").write_text("bank rules")
        (tmp_path / "home" / "basic-memory" / "chat").mkdir(parents=True)
        (tmp_path / "home" / "basic-memory" / "chat" / "a.md").write_text("note")
        (tmp_path / "home" / "basic-memory" / "config.json").write_text("{}")
        (tmp_path / "data" / "viking" / "resources").mkdir(parents=True)
        (tmp_path / "data" / "viking" / "resources" / ".abstract.md").write_text("abstract")
        assert stored.memory_bank(tmp_path).items == ["bank rules"]
        assert stored.basic_memory(tmp_path).items == ["note"]
        assert stored.openviking(tmp_path).items == ["abstract"]


def describe_servers():
    def it_reads_graphiti_from_a_copy(tmp_path, monkeypatch):
        (tmp_path / "graph.db").write_bytes(b"rdb")
        seen = {}

        def run(argv, **kwargs):
            seen["cwd"] = kwargs["cwd"]
            return SimpleNamespace(returncode=0, stdout='{"text": "эпизод"}\nnoise\n{"text": "факт"}\n', stderr="")

        monkeypatch.setattr(stored.subprocess, "run", run)
        assert stored.graphiti(tmp_path).items == ["эпизод", "факт"]
        assert seen["cwd"] != str(tmp_path)

    def it_reports_a_failed_graphiti_export(tmp_path, monkeypatch):
        (tmp_path / "graph.db").write_bytes(b"rdb")
        failed = SimpleNamespace(returncode=1, stdout="", stderr="boom")
        monkeypatch.setattr(stored.subprocess, "run", lambda *a, **k: failed)
        with pytest.raises(RuntimeError, match="boom"):
            stored.graphiti(tmp_path)

    def it_lists_hindsight_memories_and_chunks_and_stops_a_server_it_started(tmp_path, monkeypatch):
        events = []

        class Api:
            def request(self, method, path):
                if "/memories/list" in path:
                    return {"items": [{"text": "факт"}], "total": 1}
                if path.endswith("/chunks"):
                    return {"chunks": [{"text": "кусок"}]}
                return {"items": [{"id": "d1"}], "total": 1}

            def close(self):
                events.append("closed")

        monkeypatch.setattr(stored.hindsight_, "live", lambda: False)
        monkeypatch.setattr(stored.hindsight_, "start", lambda root: events.append("started"))
        monkeypatch.setattr(stored.hindsight_, "stop", lambda root: events.append("stopped"))
        monkeypatch.setattr(stored.hindsight_, "api", Api)
        found = stored.hindsight(tmp_path)
        assert found.items == ["факт", "кусок"]
        assert events == ["started", "closed", "stopped"]


def describe_hosted_stores():
    def it_splits_a_mem0_window_deeper_than_its_paging_and_pages_each_half(monkeypatch):
        pages = [
            {"count": 2001, "results": [], "next": "2"},
            {"count": 2, "results": [{"memory": "a"}], "next": "2"},
            {"count": 2, "results": [{"memory": "b"}], "next": None},
            {"count": 1, "results": [{"memory": "c"}], "next": None},
        ]

        class Store:
            def __init__(self, **_):
                self.api = SimpleNamespace(request=lambda *a: pages.pop(0))

            def open(self, *a):
                pass

            def close(self):
                pass

        monkeypatch.setattr(stored, "service_key", lambda *a: "secret")
        monkeypatch.setattr(stored, "Mem0Store", Store)
        assert stored.mem0("user").items == ["a", "b", "c"]

    def it_retries_a_rate_limited_cli_and_masks_the_key(monkeypatch):
        replies = [
            SimpleNamespace(returncode=1, stdout="", stderr="API key rate limit exceeded"),
            SimpleNamespace(returncode=0, stdout='note\n{"documents": []}', stderr=""),
        ]
        monkeypatch.setattr(stored.subprocess, "run", lambda *a, **k: replies.pop(0))
        monkeypatch.setattr(stored.time, "sleep", lambda s: None)
        assert stored.cli_json(["cli"], {}, "secret") == {"documents": []}
        monkeypatch.setattr(
            stored.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=2, stdout="", stderr="bad secret")
        )
        with pytest.raises(RuntimeError) as error:
            stored.cli_json(["cli"], {}, "secret")
        assert "secret" not in str(error.value)

    def it_reads_supermemory_documents_and_their_chunks(monkeypatch, tmp_path):
        def cli(argv, env, key):
            if "list" in argv:
                return {"documents": [{"id": "d1", "summary": "сводка"}]}
            return {"chunks": [{"content": "кусок"}]}

        monkeypatch.setattr(stored, "service_key", lambda *a: "secret")
        monkeypatch.setattr(stored, "cli_json", cli)
        assert stored.supermemory(tmp_path, "1x").items == ["сводка", "кусок"]

    def it_reads_zep_episodes_edges_and_nodes_by_cursor(monkeypatch, tmp_path):
        (tmp_path / "user.json").write_text(json.dumps({"uuid": "u1"}))
        calls = []

        def cli(argv, env, key):
            calls.append(argv)
            noun = argv[1]
            if noun == "episode" and "--cursor" not in argv:
                return {"episodes": [{"content": "эпизод 1"}], "next_cursor": "c2"}
            if noun == "episode":
                return {"episodes": [{"content": "эпизод 2"}]}
            return {f"{noun}s": [{"fact": "факт", "summary": "узел", "name": "Оля"}]}

        monkeypatch.setattr(stored, "service_key", lambda *a: "secret")
        monkeypatch.setattr(stored, "cli_json", cli)
        assert stored.zep(tmp_path).items == ["эпизод 1", "эпизод 2", "факт", "узел", "Оля"]
        assert len(calls) == 4

    def it_names_an_exporter_for_every_row_kind_with_a_store(tmp_path):
        found = stored.exporters(tmp_path, "1x", tmp_path, tmp_path)
        assert set(found) == {
            "wcat",
            "archive",
            "memory-bank",
            "mempalace",
            "basic-memory",
            "openviking",
            "graphiti",
            "hindsight",
            "mem0",
            "supermemory",
            "zep",
            "zep-context",
        }

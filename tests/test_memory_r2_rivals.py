import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from wcatbench.core.errors import WcatbenchError
from wcatbench.core.relay import verb_of
from wcatbench.pipeline import memory_r2_hindsight as hindsight
from wcatbench.pipeline import memory_r2_mem0 as mem0
from wcatbench.pipeline import memory_r2_memory_bank as bank
from wcatbench.pipeline import memory_r2_openviking as viking


def record(rid, kind, ts, text, author="", thread=None, chat=""):
    return {
        "id": rid,
        "kind": kind,
        "timestamp": ts,
        "text": text,
        "author": author,
        "thread": thread,
        "metadata": {"chat": chat} if chat else {},
    }


CORPUS = [
    record("m1", "message", "2026-06-24T09:00:00+00:00", "Нонна забирает Алису", "Анна", "t1", "Семья"),
    record("m2", "message", "2026-06-24T09:05:00+00:00", "Купи рыбу", "Анна", "t1", "Семья"),
    record("m3", "message", "2026-06-25T10:00:00+00:00", "Завтра планёрка", "Игорь", "t1", "Семья"),
    record("e1", "mail", "2026-06-20T08:00:00+00:00", "Смета на кластер\nтекст", "Марина", "th9"),
    record("e2", "mail", "2026-06-21T08:00:00+00:00", "Re: смета", "Игорь", "th9"),
    record("d1", "document", "2026-06-01T00:00:00+00:00", "Регламент склада\nраздел 1"),
]


def dataset(tmp_path, records=CORPUS):
    folder = tmp_path / "1x"
    folder.mkdir()
    (folder / "corpus.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    return folder


class FakeStore:
    def __init__(self, refuse=()):
        self.sent = []
        self.refuse = set(refuse)
        self.api = SimpleNamespace(request=self.request)

    def request(self, method, path, body):
        if body["metadata"]["rid"] in self.refuse:
            raise WcatbenchError("400 too many messages")
        self.sent.append(body)

    def held(self):
        return {b["metadata"]["rid"]: SimpleNamespace(value="done") for b in self.sent}

    def describe(self):
        return {"memories": len(self.sent)}


def describe_mem0_units():
    def it_groups_a_chat_day_a_mail_thread_and_one_record():
        units = mem0.units(CORPUS)
        assert sorted(len(u["records"]) for u in units) == [1, 1, 2, 2]
        day = next(u for u in units if u["records"] == ["m1", "m2"])
        assert day["metadata"] == {"date": "2026-06-24", "kind": "message", "chat": "Семья", "authors": "Анна"}
        thread = next(u for u in units if u["records"] == ["e1", "e2"])
        assert thread["metadata"]["authors"] == "Марина, Игорь"

    def it_splits_a_long_chat_day_into_parts_of_thirty():
        day = [
            record(f"m{n}", "message", f"2026-06-24T09:{n:02d}:00+00:00", f"сообщение {n}", "Анна", "t1")
            for n in range(45)
        ]
        assert [len(u["records"]) for u in mem0.units(day)] == [30, 15]

    def it_names_the_user_after_the_data_version(tmp_path):
        folder = dataset(tmp_path)
        assert mem0.user_for(folder).startswith("r2-1x-")
        assert mem0.user_for(folder) == mem0.user_for(folder)


def describe_mem0_build():
    def it_sends_each_unit_once_and_resumes_from_the_status_file(tmp_path, monkeypatch):
        folder = dataset(tmp_path)
        store = FakeStore()
        build = mem0.Mem0Build(dataset=folder, folder=tmp_path / "store", user="r2-test")
        monkeypatch.setattr(mem0.Mem0Build, "store", lambda self: store)
        result = build.build()
        assert result["refused"] == 0
        assert result["memories"] == 4
        assert {b["user_id"] for b in store.sent} == {"r2-test"}
        assert all(b["infer"] is False for b in store.sent)
        again = build.build()
        assert len(store.sent) == 4
        assert again["refused"] == 0

    def it_records_a_refused_add_and_sends_it_again_next_time(tmp_path, monkeypatch):
        folder = dataset(tmp_path)
        units = mem0.units(CORPUS)
        store = FakeStore(refuse={units[-1]["id"]})
        build = mem0.Mem0Build(dataset=folder, folder=tmp_path / "store", user="r2-test")
        monkeypatch.setattr(mem0.Mem0Build, "store", lambda self: store)
        monkeypatch.setattr(mem0.Mem0Build, "settle", lambda self, store, ids, wait=0: dict.fromkeys(ids, "done"))
        assert build.build()["refused"] == 1
        assert list(build.status().values()).count("error") == 1
        store.refuse.clear()
        assert build.build()["refused"] == 0
        assert len(store.sent) == 4


def describe_openviking_setup():
    def it_keeps_the_store_and_its_sign_in_out_of_the_users_home(tmp_path):
        root = tmp_path / "openviking"
        environment = viking.env(root)
        assert environment["HOME"] == str(root / "home")
        assert environment["OPENVIKING_CODEX_AUTH_PATH"] == str(root / "conf" / "codex_auth.json")
        assert environment["DBUS_SESSION_BUS_ADDRESS"] == "disabled:"
        config = viking.config(root)
        assert config["vlm"]["max_concurrent"] == 5
        assert config["embedding"]["dense"]["dimension"] == 1024
        assert viking.root_for("1x").name == "openviking"

    def it_writes_one_markdown_file_per_unit(tmp_path):
        folder = dataset(tmp_path)
        out = tmp_path / "files"
        out.mkdir()
        assert viking.write_files(folder, out) == 4
        assert viking.disk(out) > 0
        assert any("Нонна" in f.read_text() for f in out.iterdir())

    def it_stops_nothing_without_a_pid_file(tmp_path):
        viking.stop(tmp_path)
        assert not (tmp_path / "server.pid").exists()

    def it_gives_the_relay_no_codex_sign_in(tmp_path, monkeypatch):
        monkeypatch.setattr(viking, "start", lambda root: None)
        tool = viking.relay_tool(tmp_path)
        assert "OPENVIKING_CODEX_AUTH_PATH" not in tool.env
        assert "OPENVIKING_CODEX_BOOTSTRAP_PATH" not in tool.env
        assert tool.forbidden == viking.FORBIDDEN
        assert not tool.secrets

    def it_leaves_a_working_ollama_alone(monkeypatch):
        monkeypatch.setattr(viking, "embeds", lambda: True)
        monkeypatch.setattr(
            viking.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started"))
        )
        viking.start_ollama()


def describe_hindsight():
    def it_keeps_models_local_and_offline_and_codex_calls_narrow(tmp_path):
        environment = hindsight.server_env(tmp_path)
        assert environment["HF_HUB_OFFLINE"] == "1"
        assert environment["DBUS_SESSION_BUS_ADDRESS"] == "disabled:"
        assert environment["HINDSIGHT_API_LLM_MAX_CONCURRENT"] == "5"
        assert environment["HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL"] == "BAAI/bge-m3"
        assert environment["HINDSIGHT_API_RERANKER_LOCAL_BUCKET_BATCHING"] == "true"
        assert environment["HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE"] == "russian"
        assert environment["HOME"] == str(tmp_path / "home")

    def it_sends_one_item_per_unit_with_its_date():
        unit = {
            "id": "u1",
            "iso": "2026-06-24T09:00:00+00:00",
            "messages": [{"content": "Нонна забирает Алису"}, {"content": "Купи рыбу"}],
            "metadata": {"kind": "message", "chat": "Семья", "n": 2},
        }
        sent = hindsight.item(unit)
        assert sent["content"] == "Нонна забирает Алису\n\nКупи рыбу"
        assert sent["timestamp"] == "2026-06-24T09:00:00+00:00"
        assert sent["document_id"] == "u1"
        assert sent["metadata"]["n"] == "2"

    def it_dates_each_unit_by_its_first_record(tmp_path):
        found = hindsight.all_units(dataset(tmp_path))
        assert {u["iso"] for u in found} >= {"2026-06-24T09:00:00+00:00", "2026-06-20T08:00:00+00:00"}

    def it_reads_the_models_the_last_start_loaded(tmp_path):
        log = tmp_path / "server.log"
        log.write_text(
            "LLM: provider=openai, model=old\n"
            "Embeddings: initializing local provider with model BAAI/bge-small-en-v1.5\n"
            "LLM: provider=openai-codex, model=gpt-5.6-luna\n"
            "Embeddings: initializing local provider with model BAAI/bge-m3\n"
            "Reranker: initializing local provider with model BAAI/bge-reranker-v2-m3\n"
        )
        assert hindsight.effective(log) == {
            "embeddings": "BAAI/bge-m3",
            "reranker": "BAAI/bge-reranker-v2-m3",
            "llm_provider": "openai-codex",
            "llm_model": "gpt-5.6-luna",
        }
        assert hindsight.effective(tmp_path / "missing.log") == {}

    def it_relays_reads_and_refuses_writes_and_other_servers(tmp_path, monkeypatch):
        monkeypatch.setattr(hindsight, "start", lambda root: None)
        tool = hindsight.relay_tool(tmp_path)
        assert tool.env["HINDSIGHT_API_URL"] == hindsight.URL
        assert not tool.secrets
        assert verb_of(tool, ["-o", "json", "memory", "recall", "me", "смета"]) == "memory recall"
        assert verb_of(tool, ["memory", "list", "me", "-o", "json"]) == "memory list"
        assert verb_of(tool, ["memory", "--help"]) == "help"
        assert verb_of(tool, ["memory"]) == "help"
        for argv in (
            ["memory", "retain", "me", "x"],
            ["-o", "json", "memory", "clear", "me"],
            ["bank", "delete", "me"],
            ["document", "delete", "me", "d1"],
            ["memory", "recall", "me", "q", "--api-url", "http://elsewhere.example"],
            ["memory", "recall", "me", "q", "-pother"],
            ["memory", "list", "me", "--out", "copy.json"],
            ["--api-key", "k", "memory", "recall", "me", "q"],
            ["config", "set", "api_url", "x"],
            ["memory", "reflect", "me", "q", "-s", "/etc/hostname"],
            ["memory", "reflect", "me", "q", "-s/etc/hostname"],
            ["memory", "reflect", "me", "q", "--schema=/etc/hostname"],
            ["memory", "recall", "me", "q", "--schema", "/etc/hostname"],
            ["memory", "reflect", "me", "q", "-vs", "/etc/hostname"],
            ["memory", "recall", "me", "q", "-vp", "other"],
        ):
            assert verb_of(tool, argv).startswith("refused:"), argv
        assert verb_of(tool, ["memory", "list", "me", "-s", "20"]) == "memory list"


def describe_memory_bank_curation():
    def it_runs_codex_without_the_owners_config_or_web_search():
        argv = bank.codex_argv(Path("/w"), Path("/w/last.txt"))
        assert {"--ignore-user-config", "--ignore-rules", "--ephemeral"} <= set(argv)
        assert 'web_search="disabled"' in argv
        assert argv[argv.index("-m") + 1] == "gpt-5.6-terra"
        assert argv[argv.index("-s") + 1] == "workspace-write"
        assert argv[-1] == "-"
        assert all(f in argv for f in ("memories", "multi_agent", "plugins"))

    def it_sums_the_usage_of_every_turn():
        events = "\n".join(
            [
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 7}}),
                "not json",
                json.dumps({"type": "item.completed"}),
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 3}}),
            ]
        )
        assert bank.usage_of(events) == {"turns": 2, "input_tokens": 150, "output_tokens": 10}

    def it_finds_which_answer_values_reached_the_bank(tmp_path):
        folder = tmp_path / "data"
        folder.mkdir()
        keys = [{"id": "k1", "type": "fact", "answer": "9:40: в банк"}, {"id": "k2", "answer": "Марина: она"}]
        (folder / "keys.json").write_text(json.dumps(keys, ensure_ascii=False))
        (tmp_path / "curated" / "memory-bank").mkdir(parents=True)
        (tmp_path / "curated" / "memory-bank" / "adr.md").write_text("Реестр уходит в 9:40")
        found = {row["id"]: row["in_bank"] for row in bank.coverage(folder, tmp_path / "curated")}
        assert found == {"k1": True, "k2": False}


class FakeHindsight:
    def __init__(self):
        self.posted = []
        self.polls = [{"pending_operations": 2, "pending_consolidation": 1}]

    def request(self, method, path, body=None, timeout=None):
        if method == "POST":
            self.posted.append([i["document_id"] for i in body["items"]])
            return {}
        if path.endswith("/stats"):
            done = {"pending_operations": 0, "pending_consolidation": 0, "total_documents": 4, "failed_operations": 0}
            return self.polls.pop() if self.polls else done
        if "llm-requests" in path:
            return {"buckets": [{"total": 3, "tokens": {"input": 100, "output": 9}}, {"total": 1, "tokens": {}}]}
        return {"api_version": "1.3.0"} if path == "/version" else {}

    def close(self):
        pass


def describe_hindsight_build():
    def it_retains_every_unit_once_and_records_the_build(tmp_path, monkeypatch):
        client = FakeHindsight()
        monkeypatch.setattr(hindsight, "start", lambda root: None)
        monkeypatch.setattr(hindsight, "api", lambda: client)
        monkeypatch.setattr(hindsight.time, "sleep", lambda _: None)
        monkeypatch.setattr(hindsight, "BATCH", 3)
        root = tmp_path / "store"
        data = dataset(tmp_path)

        pilot = hindsight.build(data, root, limit=2)
        result = hindsight.build(data, root)

        assert pilot["units"] == 2
        assert (root / "build-pilot.json").exists()
        posted = [i for batch in client.posted for i in batch]
        assert len(posted) == len(set(posted)) == len(hindsight.all_units(data))
        assert result["llm"] == {"requests": 4, "input": 100, "output": 9}
        assert result["version"] == {"api_version": "1.3.0"}
        assert json.loads((root / "build.json").read_text())["documents"] == 4
        assert result["first_sent"] == pilot["first_sent"]

    def it_stops_waiting_after_the_deadline(monkeypatch):
        busy = SimpleNamespace(request=lambda *a, **k: {"pending_operations": 1})
        monkeypatch.setattr(hindsight.time, "sleep", lambda _: None)
        with pytest.raises(WcatbenchError, match="still busy"):
            hindsight.settle(busy, -1, 0.0)

    def it_stops_the_server_group_and_forgets_it(tmp_path, monkeypatch):
        killed = []
        monkeypatch.setattr(hindsight.os, "killpg", lambda pid, sig: killed.append(pid))
        (tmp_path / "server.pid").write_text("4242")
        hindsight.stop(tmp_path)
        assert killed == [4242]
        assert not (tmp_path / "server.pid").exists()


def curation(tmp_path, monkeypatch, code=0, said=""):
    data = tmp_path / "data"
    data.mkdir()
    ceiling = tmp_path / "ceiling"
    ceiling.mkdir()
    (ceiling / "mail.mbox").write_text("From: Марина")
    monkeypatch.setattr(bank, "prompt", lambda dataset: "перенеси")

    def upstream(into):
        (into / "template" / "memory-bank").mkdir(parents=True)
        (into / "template" / "memory-bank" / "README.md").write_text("шаблон")

    monkeypatch.setattr(bank, "upstream_copy", upstream)

    def run(argv, stdout, stderr, **_):
        workspace = Path(argv[argv.index("-C") + 1])
        assert (workspace / "raw" / "mail.mbox").exists()
        assert (workspace / bank.UPSTREAM / "template").exists()
        if code == 0:
            (workspace / "memory-bank").mkdir()
            (workspace / "memory-bank" / "README.md").write_text("шаблон")
            (workspace / "memory-bank" / "adr.md").write_text("Решение: смета")
        stdout.write(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10}}) + "\n")
        stderr.write(said)
        if code == 0:
            Path(argv[argv.index("-o") + 1]).write_text("готово")
        return SimpleNamespace(returncode=code)

    monkeypatch.setattr(bank.subprocess, "run", run)
    return data, tmp_path / "store", ceiling


def describe_memory_bank_build():
    def it_keeps_a_block_the_session_wrote(tmp_path):
        agents = tmp_path / "AGENTS.md"
        agents.write_text("# rules\n<!-- MEMORY BANK START -->\nv3\n<!-- MEMORY BANK END -->\n")
        assert bank.managed(agents) == "session"
        assert agents.read_text().count("MEMORY BANK START") == 1

    def it_keeps_the_curated_bank_and_drops_the_export(tmp_path, monkeypatch):
        data, store, ceiling = curation(tmp_path, monkeypatch)
        result = bank.build(data, store, ceiling)
        assert result["usage"] == {"turns": 1, "input_tokens": 10}
        assert result["files"] == result["template_files"] + 1
        assert result["managed_block"] == "harness"
        assert "MEMORY BANK START" in (store / "curated" / "AGENTS.md").read_text()
        assert not (store / "curation" / "workspace" / "raw").exists()
        assert not (store / "curation" / "workspace" / bank.UPSTREAM).exists()
        assert bank.build(data, store, ceiling) == result

    def it_sets_a_failed_curation_aside(tmp_path, monkeypatch):
        data, store, ceiling = curation(tmp_path, monkeypatch, code=1, said="You've hit your usage limit")
        with pytest.raises(WcatbenchError, match="limit"):
            bank.build(data, store, ceiling)
        assert not (store / "curated").exists()
        assert any(p.name.startswith("curation.failed-") for p in store.iterdir())


class ProjectApi:
    def __init__(self, keeps=True, pages=()):
        self.instructions = None
        self.keeps = keeps
        self.pages = list(pages)
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        if path == "/v1/ping/":
            return {"org_id": "o1", "project_id": "p1", "user_email": "x@example.com"}
        if path.startswith("/v3/memories/"):
            return self.pages.pop(0)
        if method == "PATCH" and self.keeps:
            self.instructions = body["custom_instructions"]
        return {"custom_instructions": self.instructions}


def describe_mem0_best():
    def it_saves_the_old_instructions_and_checks_the_new_ones_stuck(tmp_path):
        store = SimpleNamespace(api=ProjectApi())
        assert mem0.set_instructions(store, "keep names", tmp_path) == "keep names"
        assert json.loads((tmp_path / "custom-instructions-before.json").read_text()) == {"custom_instructions": None}
        assert ("PATCH", "/api/v1/orgs/organizations/o1/projects/p1/") in store.api.calls

    def it_stops_when_mem0_drops_the_instructions(tmp_path):
        with pytest.raises(WcatbenchError):
            mem0.set_instructions(SimpleNamespace(api=ProjectApi(keeps=False)), "keep names", tmp_path)

    def it_counts_units_whose_memory_holds_a_name_or_date_from_the_unit():
        pages = [
            {"results": [{"memory": "Анна просит купить рыбу", "metadata": {"rid": "u1"}}], "next": "2"},
            {"results": [{"memory": "the user likes fish", "metadata": {"rid": "u2"}}, {"memory": "loose"}]},
        ]
        store = SimpleNamespace(api=ProjectApi(pages=pages))
        units = [{"id": "u1"}, {"id": "u2"}, {"id": "u3"}]
        texts = {"u1": "Анна: Купи рыбу", "u2": "Игорь: Завтра планёрка", "u3": "Нонна забирает Алису"}
        got = mem0.coverage(store, "user", units, texts)
        assert {k: got[k] for k in ("memories", "unattributed", "units_with_memory", "units_with_name_or_date")} == {
            "memories": 3,
            "unattributed": 1,
            "units_with_memory": 2,
            "units_with_name_or_date": 1,
        }


class BatchApi:
    def __init__(self, failed=0):
        self.batches = []
        self.failed = failed

    def request(self, method, path, body=None, timeout=None):
        self.batches.append((path, [d["id"] for d in body["documents"]]))
        return {"failed": self.failed}

    def close(self):
        pass


def describe_supermemory_build():
    def it_sends_dated_documents_oldest_first_once_and_resumes(tmp_path, monkeypatch):
        from wcatbench.pipeline import memory_r2_supermemory as sm

        client = BatchApi()
        monkeypatch.setattr(sm, "api", lambda: client)
        root, data = tmp_path / "store", dataset(tmp_path)
        sm.build(data, root, "1x", limit=2)
        sm.build(data, root, "1x")
        sent = [i for _, ids in client.batches for i in ids]
        assert len(sent) == len(set(sent)) == len(sm.documents(data))
        assert client.batches[0][0] == "/ns/wcatbench-r2-1x/document/batch"
        assert all(d["date"] for d in sm.documents(data))

    def it_stops_on_a_failed_document(tmp_path, monkeypatch):
        from wcatbench.pipeline import memory_r2_supermemory as sm

        monkeypatch.setattr(sm, "api", lambda: BatchApi(failed=1))
        with pytest.raises(WcatbenchError):
            sm.build(dataset(tmp_path), tmp_path / "store", "1x")
        assert (tmp_path / "store" / "failed-batch.json").exists()


def fake_cli(tmp_path, body):
    script = tmp_path / "fake-cli"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return script


def describe_hosted_cli_runs():
    def it_masks_the_key_logs_the_call_and_stops_on_a_failure(tmp_path, monkeypatch):
        from wcatbench.pipeline import memory_r2_zep as zep

        monkeypatch.setattr(zep, "CLI", fake_cli(tmp_path, 'echo "key $ZEP_API_KEY"; [ "$1" = ok ]'))
        assert zep.run(tmp_path, "secret-key-123", "ok") == "key ***\n"
        assert "exit 0" in (tmp_path / "build.log").read_text()
        with pytest.raises(WcatbenchError):
            zep.run(tmp_path, "secret-key-123", "bad")

    def it_runs_supermemory_with_the_key_masked(tmp_path, monkeypatch):
        from wcatbench.pipeline import memory_r2_supermemory as sm

        monkeypatch.setattr(sm, "NODE", Path("/bin/sh"))
        monkeypatch.setattr(sm, "CLI", fake_cli(tmp_path, 'echo "key $SUPERMEMORY_API_KEY"'))
        monkeypatch.setattr(sm, "service_key", lambda *_: "secret-key-123")
        assert sm.cli(tmp_path, "1x", "search", "q") == "key ***\n"

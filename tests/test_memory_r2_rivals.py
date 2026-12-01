import json
from types import SimpleNamespace

from wcatbench.core.errors import WcatbenchError
from wcatbench.pipeline import memory_r2_mem0 as mem0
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

import json
import subprocess
from types import SimpleNamespace

from tests.test_memory_r2_rivals import dataset
from wcatbench.core.relay import verb_of
from wcatbench.pipeline import memory_r2_basic_memory as bm
from wcatbench.pipeline import memory_r2_graphiti as graphiti
from wcatbench.pipeline import memory_r2_mempalace as mempalace
from wcatbench.pipeline import memory_r2_supermemory as sm
from wcatbench.pipeline import memory_r2_zep as zep
from wcatbench.pipeline.memory_r2 import ROWS, prompt_for


def fake_run(calls):
    def run(argv, **kwargs):
        calls.append((argv, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="done\n", stderr="")

    return run


def describe_mempalace():
    def it_writes_one_dated_file_per_unit_in_a_folder_per_kind(tmp_path):
        units = mempalace.write_archive(dataset(tmp_path), tmp_path / "archive")
        files = sorted(p.relative_to(tmp_path / "archive").as_posix() for p in (tmp_path / "archive").rglob("*.md"))
        assert len(files) == len(units)
        assert any(f.startswith("message/2026-06-24-") for f in files)
        text = next((tmp_path / "archive" / "message").glob("2026-06-24-*.md")).read_text()
        assert text.startswith("---\ndate: 2026-06-24T09:00:00+00:00\nkind: message\n")
        assert "Нонна забирает Алису" in text

    def it_builds_offline_with_the_multilingual_embedder(tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(subprocess, "run", fake_run(calls))
        result = mempalace.build(dataset(tmp_path), tmp_path / "store")
        init = next(argv for argv, _ in calls if argv[1] == "init")
        assert init[init.index("--embedding-model") :][:2] == ["--embedding-model", "embeddinggemma"]
        assert "--no-llm" in init
        env = calls[0][1]
        assert env["HF_HUB_OFFLINE"] == "1"
        assert env["HOME"] == str(tmp_path / "store" / "home")
        assert result["files"] == result["units"]
        assert json.loads((tmp_path / "store" / "build.json").read_text())["version"] == "3.12.0"

    def it_relays_reads_and_refuses_writes_and_other_palaces(tmp_path):
        tool = mempalace.relay_tool(tmp_path, "Europe/Moscow")
        assert tool.env["TZ"] == "Europe/Moscow"
        assert verb_of(tool, ["search", "--results", "3", "смета"]) == "search"
        assert verb_of(tool, ["mine", "archive"]).startswith("refused")
        assert verb_of(tool, ["hallways", "--rebuild"]).startswith("refused")
        assert verb_of(tool, ["search", "смета", "--palace", "other"]).startswith("refused")


def describe_basic_memory():
    def it_writes_notes_with_title_type_and_created(tmp_path):
        units = mempalace.write_archive(dataset(tmp_path), tmp_path / "unused")
        name, text = bm.note(next(u for u in units if u["metadata"]["kind"] == "mail"))
        assert name.startswith("mail/2026-06-20-")
        head = dict(line.split(": ", 1) for line in text.split("---")[1].strip().splitlines())
        assert json.loads(head["type"]) == "mail"
        assert json.loads(head["created"]) == "2026-06-20T08:00:00+00:00"
        assert json.loads(head["title"]).startswith("Смета на кластер")

    def it_sets_its_config_then_indexes_offline(tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(subprocess, "run", fake_run(calls))
        result = bm.build(dataset(tmp_path), tmp_path / "store")
        verbs = [argv[1:3] for argv, _ in calls]
        assert verbs[:4] == [["config", "set"]] * 4
        assert ["project", "index"] in verbs
        assert calls[0][1]["BASIC_MEMORY_NO_PROMOS"] == "1"
        assert result["files"] == result["units"]

    def it_relays_plain_reads_and_tool_reads_only(tmp_path):
        tool = bm.relay_tool(tmp_path)
        assert verb_of(tool, ["grep", "смета"]) == "grep"
        assert verb_of(tool, ["tool", "search", "--page-size", "3", "смета"]) == "tool search"
        assert verb_of(tool, ["tool", "write", "--title", "x"]).startswith("refused")
        assert verb_of(tool, ["reindex"]).startswith("refused")
        assert verb_of(tool, ["tool", "search", "смета", "--all-projects"]) == "tool search"
        assert verb_of(tool, ["tool", "search", "смета", "--cloud"]).startswith("refused")
        assert verb_of(tool, ["grep", "смета", "--cloud"]).startswith("refused")


def describe_graphiti():
    def it_writes_each_unit_with_its_date_and_kind(tmp_path):
        path = graphiti.write_units(dataset(tmp_path), tmp_path)
        units = json.loads(path.read_text())
        first = next(u for u in units if u["kind"] == "message")
        assert first["iso"] == "2026-06-24T09:00:00+00:00"
        assert "Нонна забирает Алису" in first["content"]

    def it_reads_the_build_summary_the_script_prints_last(tmp_path, monkeypatch):
        def run(argv, **kwargs):
            kwargs["stdout"].write('{\n "units": 1\n}\nepisodes 1/1 done\n{\n "units": 6,\n "llm": {"calls": 9}\n}\n')
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(subprocess, "run", run)
        result = graphiti.build(dataset(tmp_path), tmp_path / "store", limit=6)
        assert result["llm"] == {"calls": 9}
        assert (tmp_path / "store" / "build-pilot.json").exists()

    def it_relays_its_three_reads_only(tmp_path, monkeypatch):
        monkeypatch.setattr(graphiti.viking, "start_ollama", lambda: None)
        tool = graphiti.relay_tool(tmp_path, "Europe/Moscow")
        assert tool.env["GRAPHITI_STORE"] == str(tmp_path)
        assert verb_of(tool, ["facts", "--limit", "3", "смета"]) == "facts"
        assert verb_of(tool, ["build", "--units", "x"]).startswith("refused")
        assert verb_of(tool, ["facts", "смета", "--model", "x"]).startswith("refused")


def describe_zep():
    def it_dates_each_episode_and_prices_it_by_size(tmp_path):
        first = next(e for e in zep.episodes(dataset(tmp_path)) if "Нонна забирает Алису" in e["data"])
        assert first["reference_time"] == "2026-06-24T09:00:00+00:00"
        assert zep.credits_for("я" * 175) == 1
        assert zep.credits_for("я" * 176) == 2

    def it_never_resends_a_batch_zep_accepted(tmp_path, monkeypatch):
        sent = []

        def run(root, key, *args):
            sent.append(args)
            return "Created user 11111111-2222-3333-4444-555555555555" if args[0] == "user" else ""

        monkeypatch.setattr(zep, "service_key", lambda *_: "k")
        monkeypatch.setattr(zep, "run", run)
        data = dataset(tmp_path)
        zep.build(data, tmp_path / "zep")
        zep.build(data, tmp_path / "zep")
        assert sum(a[:2] == ("graph", "add") for a in sent) == 1
        assert zep.user_of(tmp_path / "zep") == "11111111-2222-3333-4444-555555555555"

    def it_relays_reads_only_and_names_the_user_in_the_prompt(tmp_path, monkeypatch):
        monkeypatch.setattr(zep, "service_key", lambda *_: "k")
        monkeypatch.setattr(zep.tempfile, "mkdtemp", lambda **_: str(tmp_path))
        tool = zep.relay_tool(tmp_path, "Europe/Moscow")
        assert verb_of(tool, ["graph", "search", "смета", "--user", "u"]) == "graph search"
        assert verb_of(tool, ["graph", "add", "--user", "u", "--data", "x"]).startswith("refused")
        assert verb_of(tool, ["-k", "other", "graph", "search", "x"]).startswith("refused")
        assert "мой пользователь `u-1`" in prompt_for(ROWS["zep-a"], "вопрос", "u-1")


def it_answers_help_on_any_command_without_reading_memory(tmp_path):
    tool = bm.relay_tool(tmp_path, "UTC")
    assert verb_of(tool, ["project", "--help"]) == "help"
    assert verb_of(tool, ["project", "list"]).startswith("refused")


def describe_supermemory():
    def it_dates_each_document_and_sends_a_batch_once(tmp_path, monkeypatch):
        posted = []

        class Api:
            def request(self, method, path, body=None, timeout=60):
                posted.append((path, body))
                return {"count": len(body["documents"]), "failed": 0}

            def close(self):
                pass

        monkeypatch.setattr(sm, "api", Api)
        data = dataset(tmp_path)
        sm.build(data, tmp_path / "sm", "1x")
        sm.build(data, tmp_path / "sm", "1x")
        assert len(posted) == 1
        assert posted[0][0] == "/ns/wcatbench-r2-1x/document/batch"
        first = posted[0][1]["documents"][0]
        assert set(first) == {"id", "content", "date", "metadata"}

    def it_relays_reads_only_in_its_namespace(tmp_path, monkeypatch):
        monkeypatch.setattr(sm, "service_key", lambda *_: "k")
        monkeypatch.setattr(sm.tempfile, "mkdtemp", lambda **_: str(tmp_path))
        tool = sm.relay_tool(tmp_path, "1x", "Europe/Moscow")
        assert tool.env["SUPERMEMORY_NAMESPACE"] == "wcatbench-r2-1x"
        assert tool.env["SUPERMEMORY_TELEMETRY"] == "off"
        assert verb_of(tool, ["search", "смета", "--limit", "3"]) == "search"
        assert verb_of(tool, ["docs", "get", "x"]) == "docs get"
        assert verb_of(tool, ["add", "x"]).startswith("refused")
        assert verb_of(tool, ["docs", "delete", "x"]).startswith("refused")
        assert verb_of(tool, ["search", "x", "--namespace", "other"]).startswith("refused")


def it_forwards_only_command_words_with_a_help_flag(tmp_path):
    from wcatbench.core.relay import Relay

    tool = bm.relay_tool(tmp_path, "UTC")
    seen = []
    relay = Relay({"bm": tool}, folder=tmp_path)
    import subprocess as sp

    def run(argv, **kwargs):
        seen.append(argv[len(tool.argv) :])
        return sp.CompletedProcess(argv, 0, "", "")

    original = sp.run
    sp.run = run
    try:
        relay.run("bm", ["tool", "move", "--identifier", "message/x", "--destination", "--help"])
        relay.run("bm", ["tool", "write", "--content", "x", "--title", "--help"])
    finally:
        sp.run = original
    assert seen == [["tool", "move", "--help"], ["tool", "write", "--help"]]


def it_lets_basic_memory_list_projects_only(tmp_path):
    tool = bm.relay_tool(tmp_path, "UTC")
    assert verb_of(tool, ["tool", "project", "list", "--json"]) == "tool project list"
    assert verb_of(tool, ["tool", "project", "create", "x"]).startswith("refused")
    assert verb_of(tool, ["tool", "project"]).startswith("refused")
    assert verb_of(tool, ["tool", "project", "--name", "list", "create"]).startswith("refused")


def it_masks_a_printed_prefix_of_a_key():
    from wcatbench.core.relay import mask

    key = "sm_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    assert mask(f"API Key {key[:30]}**** [full access]", (key,)) == "API Key ******* [full access]"
    assert mask(f"full {key} end", (key,)) == "full *** end"
    assert mask("sm_ABC short", (key,)) == "sm_ABC short"

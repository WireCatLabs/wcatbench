import importlib.util
import json
import sys
import types
from types import SimpleNamespace

import pytest

from wcatbench.core.relay import verb_of
from wcatbench.pipeline import memory_r2_zep as zep
from wcatbench.pipeline.memory_r2 import ROWS, prompt_for
from wcatbench.pipeline.memory_r2_canary import RIVAL_BYPASS
from wcatbench.pipeline.memory_r2_provenance import REPO

USER = "11111111-2222-3333-4444-555555555555"


class ApiError(Exception):
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body


class FakeGraph:
    def __init__(self, calls):
        self.calls = calls
        self.node = SimpleNamespace(list_neighbors=self.list_neighbors)
        self.episode = SimpleNamespace(list=self.list_episodes)

    def get_context(self, graph, **kwargs):
        self.calls.append(("get_context", graph, kwargs))
        return SimpleNamespace(context="<FACTS>\n  - Смета пришла (2026-01-21 09:04:00)\n</FACTS>\n")

    def search_edges(self, graph, **kwargs):
        self.calls.append(("search_edges", graph, kwargs))
        edge = SimpleNamespace(
            uuid_="e-1",
            fact="Смета 22 000 ₽",
            valid_at="2026-04-13T12:54:00Z",
            invalid_at=None,
            created_at="2026-12-03T00:20:00Z",
            episode_uuids=["ep-1"],
        )
        return SimpleNamespace(items=[edge])

    def search_episodes(self, graph, **kwargs):
        self.calls.append(("search_episodes", graph, kwargs))
        episode = SimpleNamespace(
            uuid_="ep-1", reference_time="2026-02-18T13:18:00Z", created_at="2026-12-03", content="Роза: смета"
        )
        return SimpleNamespace(items=[episode])

    def list_neighbors(self, graph, node, **kwargs):
        raise ApiError(400, SimpleNamespace(error=SimpleNamespace(message="value is not a Zep UUID")))

    def list_episodes(self, graph, **kwargs):
        self.calls.append(("list_episodes", graph, kwargs))
        return SimpleNamespace(items=[])


@pytest.fixture
def store(monkeypatch, tmp_path):
    """zep_store.py runs in zep-cloud's own venv; here a stand-in SDK records the calls it makes."""
    calls: list = []
    client = types.ModuleType("zep_cloud.client")
    client.Zep = lambda api_key: SimpleNamespace(graph=FakeGraph(calls), api_key=api_key)  # type: ignore[attr-defined]
    error = types.ModuleType("zep_cloud.core.api_error")
    error.ApiError = ApiError  # type: ignore[attr-defined]
    for name, module in {
        "zep_cloud": types.ModuleType("zep_cloud"),
        "zep_cloud.core": types.ModuleType("zep_cloud.core"),
        "zep_cloud.client": client,
        "zep_cloud.core.api_error": error,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("zep_store", REPO / "scripts" / "memory-r2" / "zep_store.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "user.json").write_text(json.dumps({"uuid": USER}))
    monkeypatch.setenv("ZEP_STORE", str(tmp_path))
    monkeypatch.setenv("ZEP_API_KEY", "k")

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["zep", *argv])
        return module.main()

    return SimpleNamespace(run=run, calls=calls)


def describe_zep_store():
    def it_searches_with_the_context_block_by_default_on_the_stores_user(store, capsys):
        assert store.run("search_graph", "смета") == 0
        assert store.calls == [("get_context", USER, {"query": "смета"})]
        assert "Смета пришла (2026-01-21 09:04:00)" in capsys.readouterr().out

    def it_prints_each_fact_with_its_id_the_date_it_held_and_its_episodes(store, capsys):
        store.run("search_graph", "смета", "--scope", "edges", "--limit", "3")
        assert store.calls == [("search_edges", USER, {"query": "смета", "page_size": 3})]
        out = capsys.readouterr().out
        assert "fact e-1 (valid 2026-04-13T12:54:00Z): Смета 22 000 ₽" in out
        assert "episodes: ep-1" in out
        assert "2026-12-03" not in out

    def it_dates_an_episode_by_its_reference_time(store, capsys):
        store.run("search_graph", "смета", "--scope", "episodes")
        assert store.calls == [("search_episodes", USER, {"query": "смета", "page_size": 10})]
        assert "episode ep-1 (2026-02-18T13:18:00Z):\nРоза: смета" in capsys.readouterr().out

    def it_takes_the_query_as_the_mcp_parameter_too(store):
        store.run("search_graph", "--query", "смета", "--scope", "edges")
        assert store.calls == [("search_edges", USER, {"query": "смета", "page_size": 10})]
        with pytest.raises(SystemExit):
            store.run("search_graph", "смета", "--query", "смета")
        with pytest.raises(SystemExit):
            store.run("search_graph")

    def it_takes_no_user_or_graph_argument(store):
        with pytest.raises(SystemExit):
            store.run("search_graph", "смета", "--user", "someone-else")

    def it_answers_a_zep_error_in_one_line(store, capsys):
        assert store.run("get_node_neighbors", "x") == 1
        assert capsys.readouterr().err == "Zep error 400: value is not a Zep UUID\n"


def describe_zep_b():
    def it_relays_the_context_read_tools_only(tmp_path, monkeypatch):
        monkeypatch.setattr(zep, "service_key", lambda *_: "k")
        monkeypatch.setattr(zep.tempfile, "mkdtemp", lambda **_: str(tmp_path / "home"))
        tool = zep.context_relay_tool(tmp_path, "Europe/Moscow")
        assert tool.env["ZEP_STORE"] == str(tmp_path)
        assert tool.secrets == ("k",)
        assert verb_of(tool, ["search_graph", "смета", "--scope", "episodes"]) == "search_graph"
        assert verb_of(tool, ["get_user_summary"]) == "get_user_summary"
        for bypass in RIVAL_BYPASS["zep-context"]:
            assert verb_of(tool, bypass.split()[1:]).startswith("refused")

    def it_names_the_tool_and_how_its_skill_tools_run(tmp_path):
        row = ROWS["zep-b"]
        assert row.skill
        prompt = prompt_for(row, "вопрос")
        assert "`zep <инструмент>`" in prompt
        assert all(f"`{tool}`" in prompt for tool in zep.CONTEXT_READS)
        assert "list_graphs" not in prompt

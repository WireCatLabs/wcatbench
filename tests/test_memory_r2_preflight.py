import json
from types import SimpleNamespace

from wcatbench.pipeline import memory_r2_preflight as preflight
from wcatbench.pipeline import memory_r2_report as report

PROBE = preflight.Known("Во сколько уходит в банк итоговый реестр?", "9:40")
HIT = {"excerpt": "Итоговый реестр уйдёт в банк в 9:40", "found_by": ["words", "meaning"]}
COVERAGE = {"field": "coverage", "why": "26 chats never fetched"}
# The reply every openviking-b session got while OpenViking's embedder was down (full31, run 2, k16).
EMBEDDER_DOWN = (
    'cmd: ov find --uri= -n 10 "смета"\n{"ok":false,"error":{"code":"UNAVAILABLE","message":"Upstream model service '
    "unavailable: Circuit breaker is OPEN, retry after 463s OpenAI API error: Connection error. All connection "
    "attempts failed [Errno 111] Connect call failed ('127.0.0.1', 11535)\"}}"
)


def search(items, missing=()):
    return json.dumps({"items": items, "missing": list(missing), "meta": {"complete": False}})


def doctor(messages=708, ok=True):
    store = {"health": {"ok": ok}, "messages": messages}
    return json.dumps({"item": {"store": store}}) + "\nto make it private: chmod 700 '/home/agent/.local/share'"


def failed(checks):
    return [c["name"] for c in checks if not c["ok"]]


class DescribePreflight:
    def it_takes_the_question_and_the_answer_value_from_the_key(self, tmp_path):
        key = {"id": "k26", "ask": "Во сколько реестр?", "answer": "9:40: Елизавета написала, что реестр уйдёт в 9:40"}
        (tmp_path / "keys.json").write_text(json.dumps([key], ensure_ascii=False))

        assert preflight.known(tmp_path, "k26") == preflight.Known("Во сколько реестр?", "9:40")

    def it_passes_wcat_when_meaning_search_finds_the_record(self):
        checks = preflight.wcat_checks([search([HIT], [COVERAGE]), doctor()], PROBE, 708)

        assert failed(checks) == []

    def it_fails_wcat_found_by_words_only(self):
        checks = preflight.wcat_checks([search([HIT | {"found_by": ["words"]}]), doctor()], PROBE, 708)

        assert failed(checks) == ["found by meaning, not by words only (the embedding model ran)"]

    def it_fails_wcat_when_something_besides_coverage_is_missing(self):
        missing = [COVERAGE, {"field": "meaning", "why": "model not installed"}]

        checks = preflight.wcat_checks([search([HIT], missing), doctor()], PROBE, 708)

        assert failed(checks) == ["search reports nothing missing but what this store has none of"]

    def it_accepts_memories_by_words_only_when_the_store_has_no_memory(self):
        words_only = {"field": "found_by", "why": "Memories by words only: no memory has vectors of embeddinggemma yet"}
        none, one = json.dumps({"items": []}), json.dumps({"items": [{"ref": "memory:1"}]})

        empty = preflight.wcat_checks([search([HIT], [words_only]), doctor(), none], PROBE, 708)
        holding = preflight.wcat_checks([search([HIT], [words_only]), doctor(), one], PROBE, 708)

        assert failed(empty) == []
        assert failed(holding) == ["search reports nothing missing but what this store has none of"]

    def it_fails_wcat_when_the_store_lost_messages(self):
        checks = preflight.wcat_checks([search([HIT]), doctor(messages=700)], PROBE, 708)

        assert failed(checks) == ["store healthy and holds every message"]

    def it_fails_wcat_when_the_record_is_not_found(self):
        checks = preflight.wcat_checks([search([{"excerpt": "другое", "found_by": ["meaning"]}]), doctor()], PROBE, 708)

        assert "search finds the known record" in failed(checks)

    def it_fails_mem0_on_a_count_that_differs_from_the_build(self):
        output = "Found 10 memories:\n 1. Итоговый реестр уйдёт в банк в 9:40\n Score: 0.70"

        assert failed(preflight.mem0_checks([output], PROBE, 1498, 1498)) == []
        assert failed(preflight.mem0_checks([output], PROBE, 1200, 1498)) == ["memories match the build"]
        assert failed(preflight.mem0_checks(["Error: unauthorized"], PROBE, None, 1498)) == [
            "semantic search finds the known memory",
            "memories match the build",
        ]

    def it_reads_the_embedder_outage_as_an_error_reply(self):
        assert preflight.parse(EMBEDDER_DOWN)["ok"] is False

    def it_reads_search_and_embedding_statuses_from_the_logs(self):
        server = (
            'message="HTTP request completed method=POST route=/api/v1/search/find status=503 duration_ms=17.0"\n'
            'message="HTTP request completed method=POST route=/api/v1/search/find status=200 duration_ms=9.0"\n'
            'message="HTTP request completed method=GET route=/api/v1/fs/ls status=200"'
        )
        ollama = (
            '[GIN] 2026/12/02 - 06:27:29 | 200 |  110.3ms |       127.0.0.1 | POST     "/v1/embeddings"\n'
            '[GIN] 2026/12/02 - 06:27:28 | 200 |    1.0ms |       127.0.0.1 | GET      "/api/tags"'
        )

        assert preflight.SEARCH_ROUTE.findall(server) == ["503", "200"]
        assert preflight.EMBEDDING_CALL.findall(ollama) == ["200"]


class DescribeToolErrors:
    def it_flags_a_row_whose_search_failed_in_over_a_tenth_of_its_sessions(self):
        replies = [("openviking-b", f"k{n:02d}", EMBEDDER_DOWN if n < 3 else "9 results") for n in range(10)]
        replies += [("wcat-b", f"k{n:02d}", "no session for profile" if n == 0 else "ok") for n in range(10)]

        found = report.tool_errors(replies)

        assert found["openviking-b"]["hit"] == 3
        assert set(found["openviking-b"]["patterns"]) == {"model service down", "connection refused"}
        assert found["openviking-b"]["ok"] is False
        assert found["wcat-b"]["share"] == 0.1
        assert found["wcat-b"]["ok"] is True
        assert report.tool_error_gate(found)["ok"] is False

    def it_leaves_an_agents_own_misuse_alone(self):
        misuse = '{"ok":false,"error":{"code":"INVALID_ARGUMENT","message":"Cannot grep from root directory"}}'

        found = report.tool_errors([("openviking-b", "k07", misuse)])

        assert found["openviking-b"]["hit"] == 0


class DescribeOpenVikingChecks:
    def setup(self, monkeypatch, tmp_path, embeds, server_log, ollama_log):
        root = tmp_path / "openviking"
        root.mkdir()
        (root / "build.json").write_text(json.dumps({"files": 2}))
        server, ollama = root / "server.log", tmp_path / "ollama.log"
        server.write_text("old line\n")
        ollama.write_text("old line\n")
        offsets = {server: server.stat().st_size, ollama: ollama.stat().st_size}
        server.write_text(server.read_text() + server_log)
        ollama.write_text(ollama.read_text() + ollama_log)
        monkeypatch.setattr(preflight, "OLLAMA_LOG", ollama)
        monkeypatch.setattr(preflight.viking, "embeds", lambda: embeds)
        monkeypatch.setattr(preflight.viking, "relay_tool", lambda _: SimpleNamespace(argv=("ov",), env={}, cwd=root))

        def run(argv, **_):
            if argv[1] == "read":
                return SimpleNamespace(stdout="Елизавета Громова: Итоговый реестр уйдёт в банк в 9:40")
            return SimpleNamespace(stdout="viking://resources/archive/a\nviking://resources/archive/b\n")

        monkeypatch.setattr(preflight.subprocess, "run", run)
        return root, offsets

    def it_passes_when_the_vector_search_ran(self, monkeypatch, tmp_path):
        root, offsets = self.setup(
            monkeypatch,
            tmp_path,
            True,
            "route=/api/v1/search/find status=200 duration_ms=9\n",
            '| 200 |  110ms |  127.0.0.1 | POST     "/v1/embeddings"\n',
        )
        found = json.dumps(
            {"ok": True, "result": {"resources": [{"uri": "viking://resources/archive/a", "score": 0.8}]}}
        )

        assert failed(preflight.openviking_checks([found], PROBE, root, offsets)) == []

    def it_fails_every_search_check_when_the_embedder_is_down(self, monkeypatch, tmp_path):
        root, offsets = self.setup(monkeypatch, tmp_path, False, "route=/api/v1/search/find status=503\n", "")

        assert failed(preflight.openviking_checks([EMBEDDER_DOWN], PROBE, root, offsets)) == [
            "embedding endpoint answers",
            "semantic find answers with scored resources",
            "a top-5 hit holds the known record",
            "the server searched by vector, no 5xx (its log)",
            "the query was embedded (Ollama's log)",
        ]


class DescribeNewRivals:
    LOG = (
        "LLM: provider=openai-codex, model=gpt-5.6-luna\n"
        "Embeddings: initializing local provider with model BAAI/bge-m3\n"
        "Reranker: initializing local provider with model BAAI/bge-reranker-v2-m3\n"
    )

    def setup_hindsight(self, monkeypatch, tmp_path, held=773):
        (tmp_path / "build.json").write_text(json.dumps({"documents": 773}))
        (tmp_path / "server.log").write_text(self.LOG)
        client = SimpleNamespace(close=lambda: None)
        monkeypatch.setattr(preflight.hindsight_, "api", lambda: client)
        monkeypatch.setattr(preflight.hindsight_, "stats", lambda _: {"total_documents": held})

    def it_passes_hindsight_when_recall_finds_the_record(self, monkeypatch, tmp_path):
        self.setup_hindsight(monkeypatch, tmp_path)
        found = json.dumps({"entities": {}, "results": [{"text": "Итоговый реестр уйдёт в банк в 9:40", "id": "1"}]})

        assert failed(preflight.hindsight_checks([found], PROBE, tmp_path, 8.0)) == []

    def it_fails_hindsight_on_a_miss_a_lost_document_or_a_slow_recall(self, monkeypatch, tmp_path):
        self.setup_hindsight(monkeypatch, tmp_path, held=700)
        found = json.dumps({"results": [{"text": "другое"}]})

        assert failed(preflight.hindsight_checks([found], PROBE, tmp_path, 130.0)) == [
            "a recalled memory or its chunk holds the known record",
            "documents match the build",
            "one recall under 120 s (relay timeout 180 s)",
        ]

    def it_fails_hindsight_when_the_server_loaded_other_models(self, monkeypatch, tmp_path):
        self.setup_hindsight(monkeypatch, tmp_path)
        (tmp_path / "server.log").write_text(self.LOG.replace("bge-m3", "bge-small-en-v1.5"))
        found = json.dumps({"results": [{"text": "в 9:40"}]})

        assert failed(preflight.hindsight_checks([found], PROBE, tmp_path, 8.0)) == [
            "the server loaded the declared models (its log)"
        ]

    def it_checks_the_bank_is_mounted_whole_with_its_block(self, tmp_path):
        (tmp_path / "build.json").write_text(json.dumps({"files": 42}))

        block = "<!-- MEMORY BANK START -->"
        missed = preflight.bank_checks(["42\n", block, "rg-exit=1"], tmp_path)

        assert failed(missed) == []
        assert "the curation left it out" in missed[2]["detail"]
        assert failed(preflight.bank_checks(["42\n", block, "memory-bank/adr/ADR-006.md\nrg-exit=0"], tmp_path)) == []
        assert failed(preflight.bank_checks(["41\n", "", "rg: command not found\nrg-exit=127"], tmp_path)) == [
            "the bank is mounted with every file of the build",
            "AGENTS.md holds the bank's managed block",
            "rg searches the mounted bank",
        ]


class DescribeRun:
    def it_fails_the_whole_preflight_when_one_row_fails_or_crashes(self, monkeypatch, tmp_path):
        def row_checks(_round, name, _into, _probe):
            if name == "mem0-b":
                raise RuntimeError("relay not started")
            ok = name != "openviking-b"
            return {"checks": [preflight.check("search", ok, "detail")], "passed": ok, "seconds": 1.0}

        monkeypatch.setattr(preflight, "known", lambda *_: PROBE)
        monkeypatch.setattr(preflight, "row_checks", row_checks)
        round_ = SimpleNamespace(dataset=tmp_path)

        result = preflight.preflight(round_, ["wcat-b", "mem0-b", "openviking-b"], tmp_path / "out")

        assert result["passed"] is False
        assert result["rows"]["wcat-b"]["passed"] is True
        assert preflight.failures(result) == [
            "mem0-b: ran (RuntimeError: relay not started)",
            "openviking-b: search (detail)",
        ]
        assert json.loads((tmp_path / "out" / "preflight.json").read_text())["marker"] == "9:40"


class DescribeRowChecks:
    def it_has_nothing_to_search_for_the_gates(self, tmp_path):
        round_ = SimpleNamespace(size="1x", dataset=tmp_path)

        result = preflight.row_checks(round_, "gate-key", tmp_path, PROBE)

        assert result["passed"] is True
        assert result["note"] == "no store: nothing to search"

    def it_runs_mem0s_search_through_the_session_path_and_counts_its_memories(self, monkeypatch, tmp_path):
        stores = tmp_path / "stores"
        (stores / "mem0-raw").mkdir(parents=True)
        (stores / "mem0-raw" / "build.json").write_text(json.dumps({"memories": 1498}))
        ran = []

        def replay(_round, row, trial, steps):
            ran.append((row.name, [c["command"] for s in steps for c in s["calls"]]))
            trial.mkdir(parents=True)
            return [{"results": [json.dumps({"output": "1. реестр в 9:40\n Score: 0.70"})]}]

        monkeypatch.setattr(preflight, "replay", replay)
        monkeypatch.setattr(preflight.mem0_, "user_for", lambda _: "r2-1x")
        monkeypatch.setattr(preflight, "mem0_held", lambda user: 1498 if user == "r2-1x-raw" else 0)
        round_ = SimpleNamespace(size="1x", dataset=tmp_path, stores=stores)

        result = preflight.row_checks(round_, "mem0-b", tmp_path / "pre", PROBE)

        assert result["passed"] is True
        assert ran == [("mem0-b", ["mem0 search 'Во сколько уходит в банк итоговый реестр?'"])]


def it_reads_a_hindsight_recall_that_hermes_cut_in_the_middle(tmp_path, monkeypatch):
    from wcatbench.pipeline import memory_r2_hindsight as hs
    from wcatbench.pipeline import memory_r2_preflight as pf

    (tmp_path / "build.json").write_text('{"documents": 3}')
    client = type("C", (), {"close": lambda self: None})()
    monkeypatch.setattr(hs, "api", lambda: client)
    monkeypatch.setattr(hs, "stats", lambda _: {"total_documents": 3})
    monkeypatch.setattr(hs, "effective", lambda _: {})
    cut = (
        '{"results": [{"text": "в 9:40", "type": "world"},'
        '\n... [OUTPUT TRUNCATED - 5 chars omitted] ...\n "type": "observation"}]}'
    )
    probe = pf.Known("вопрос", "9:40", "", "u1", "")
    checks = {c["name"]: c["ok"] for c in pf.hindsight_checks([cut], probe, tmp_path, 10.0)}
    assert checks["recall answers with memories"]
    assert checks["a recalled memory or its chunk holds the known record"]

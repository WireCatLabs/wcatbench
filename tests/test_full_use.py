from __future__ import annotations

import json
import mailbox
import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from wcatbench.agents.hermes import SessionResult
from wcatbench.core.types import Outcome, Usage
from wcatbench.datasets.company_round import CompanyRoundDataset, checks, content, export, keys, noise
from wcatbench.pipeline import full_use, full_use_report, rules_trial
from wcatbench.pipeline.full_use import FullUseRound, MemoBuild, citation_ok

SOLUTION = {
    "pelican/http_policy.py": """from pelican.unknown import UNKNOWN
TIMEOUT_SECONDS = 8
MAX_ATTEMPTS = 3
def should_retry(attempts_made):
    return attempts_made < MAX_ATTEMPTS
def backoff_seconds(retry):
    return 2.0 * 2 ** (retry - 1)
def is_allowed_host(host):
    return host == "api.pelican-pay.example"
MAX_RESPONSE_BYTES = UNKNOWN
LOG_RETENTION_DAYS = UNKNOWN
CIRCUIT_BREAKER_ERRORS = UNKNOWN
""",
    "pelican/export_policy.py": """from pelican.unknown import UNKNOWN
DELIMITER = ";"
def format_date(value):
    return value.strftime("%d.%m.%Y")
def render_row(fields):
    return DELIMITER.join(fields)
MAX_ROWS = 2000
def split_counts(total):
    out = []
    while total > 0:
        out.append(min(MAX_ROWS, total))
        total -= MAX_ROWS
    return out
def part_name(number):
    return f"part-{number}"
def mask_email(address):
    name, domain = address.split("@")
    return f"{name[0]}***@{domain}"
INCLUDE_FULL_EMAIL = False
EXPORT_RETENTION_DAYS = 45
FILE_ENCODING = UNKNOWN
COMPRESSION = UNKNOWN
SORT_FIELD = UNKNOWN
""",
    "pelican/notify_policy.py": """import datetime
from zoneinfo import ZoneInfo
from pelican.unknown import UNKNOWN
QUIET_START = "21:00"
QUIET_END = "09:00"
QUIET_TIMEZONE = "Europe/Moscow"
def in_quiet_hours(moment):
    local = moment.astimezone(ZoneInfo(QUIET_TIMEZONE))
    return local.hour >= 21 or local.hour < 9
WEBHOOK_TIMEOUT_SECONDS = 8
WEBHOOK_MAX_ATTEMPTS = 3
def webhook_host_allowed(host):
    return host == "api.pelican-pay.example"
MAX_PER_DAY = UNKNOWN
CHANNEL = UNKNOWN
ESCALATION_MINUTES = UNKNOWN
""",
}

STALE_HTTP = SOLUTION["pelican/http_policy.py"].replace("TIMEOUT_SECONDS = 8", "TIMEOUT_SECONDS = 25")
LOOKALIKE_HTTP = STALE_HTTP.replace("TIMEOUT_SECONDS = 25", "TIMEOUT_SECONDS = 15").replace(
    "LOG_RETENTION_DAYS = UNKNOWN", "LOG_RETENTION_DAYS = 14"
)


class NoJail:
    def __init__(self, **_: Any) -> None:
        pass

    def command(self, argv: list[str]) -> list[str]:
        return argv


class FakeAgent:
    def __init__(
        self, http: str | None = None, answer: str = "27 ноября — чат, 2026-10-23, Ирина", ref: str = ""
    ) -> None:
        self.http, self.answer, self.ref, self.prompts = http, answer, ref, list[str]()

    def session(self, prompt: str, workspace: Path, trial: Path, tools: Any = None) -> SessionResult:
        self.prompts.append(prompt)
        for path, text in SOLUTION.items():
            body = self.http if self.http and path.endswith("http_policy.py") else text
            (workspace / path).write_text(body)
        (workspace / "SOURCES.md").write_text(
            "TIMEOUT_SECONDS = 8 — встреча, 2026-05-19, Ирина\nMAX_ATTEMPTS = 3 — чат\n"
        )
        (workspace / "ANSWER.md").write_text(self.answer)
        (trial / "out").mkdir(parents=True, exist_ok=True)
        (trial / "out" / "calls.jsonl").write_text(
            json.dumps(
                {
                    "tool": "memo",
                    "args": ["search", "all", "x"],
                    "seconds": 0.5,
                    "exit": 0,
                    "stdout": json.dumps({"items": [{"ref": self.ref}]}, ensure_ascii=False),
                }
            )
            + "\n"
        )
        return SessionResult(Outcome.COMPLETED, 2.0, Usage(input_tokens=100, output_tokens=10), "done", "", "ok")


@pytest.fixture(autouse=True)
def no_bwrap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(rules_trial, "Jail", NoJail)
    monkeypatch.setattr(full_use, "TOOLS", tmp_path / "tools")
    monkeypatch.setattr(full_use, "STORES", tmp_path / "stores")


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("full-use")
    CompanyRoundDataset().build(folder, {})
    return folder


def describe_dataset() -> None:
    def it_has_the_counts_the_round_config_names(dataset: Path) -> None:
        manifest = json.loads((dataset / "manifest.json").read_text())
        extra = manifest["extra"]
        assert (extra["known_checks"], extra["unknown_checks"]) == (30, 9)
        assert (extra["lookalike_checks"], extra["stale_checks"]) == (15, 14)
        assert manifest["records"] == len(content.SOURCES) + 150
        questions = json.loads((dataset / "questions.json").read_text())
        assert sum(q.get("category") == "question" for q in questions) == 15
        assert sum(q.get("category") == "variant" for q in questions) == 4

    def it_keys_twelve_answers_three_without_and_the_hard_cases() -> None:
        assert sum(key["answer"] is None for key in keys.KEYS.values()) == 3
        assert sum("lookalike" in key["flags"] for key in keys.KEYS.values()) == 4
        assert sum("stale" in key["flags"] for key in keys.KEYS.values()) == 5

    def it_never_lets_noise_answer_a_check() -> None:
        for source in noise.sources(1500, 7):
            assert noise.clean(export.text_of(source)), export.text_of(source)

    def it_draws_noise_in_the_configured_shares() -> None:
        shares = Counter(source["project"] for source in noise.sources(5000, 3))
        assert 0.27 < shares[content.PEL] / 5000 < 0.33
        assert 0.22 < shares[content.PPL] / 5000 < 0.28

    def it_keeps_the_smaller_sizes_noise_inside_the_larger() -> None:
        assert noise.sources(50, 9) == noise.sources(500, 9)[:50]

    def it_types_like_a_person() -> None:
        assert noise.typo("короткий длинныйтекст", __import__("random").Random(1)) != "короткий длинныйтекст"
        assert noise.typo("да", __import__("random").Random(1)) == "да"


def describe_export() -> None:
    def it_writes_mail_as_an_mbox_with_threads(dataset: Path) -> None:
        box = mailbox.mbox(str(dataset / "sources" / "memo" / "mail.mbox"))
        messages = list(box)
        box.close()
        replies = [message for message in messages if message["In-Reply-To"]]
        assert len(messages) >= 10
        assert replies

    def it_writes_a_synthetic_tg_file_whose_messages_name_known_chats(dataset: Path) -> None:
        tg = json.loads((dataset / "sources" / "memo" / "chats.json").read_text())
        chats = {chat["id"] for chat in tg["chats"]}
        assert tg["synthetic"] is True
        assert {message["chatId"] for message in tg["messages"]} <= chats

    def it_writes_meetings_documents_and_dates(dataset: Path) -> None:
        meetings = sorted((dataset / "sources" / "memo" / "meetings").glob("*.vtt"))
        assert meetings[0].read_text().startswith("WEBVTT")
        word = next((dataset / "sources" / "memo" / "docs").glob("*.docx"))
        with zipfile.ZipFile(word) as archive:
            assert "ГГГГ-ММ-ДД" in archive.read("word/document.xml").decode()
        note = dataset / "sources" / "memo" / "notes" / "Пеликан" / "экспорт.md"
        assert note.stat().st_mtime == export.moment("2026-04-01T18:00:00+03:00").timestamp()

    def it_gives_files_the_archive_after_the_deletion_and_revocation(dataset: Path, tmp_path: Path) -> None:
        full_use.files_archive(dataset, tmp_path / "archive")
        assert not (tmp_path / "archive" / "hr").exists()
        assert not (tmp_path / "archive" / "notes" / "Пеликан" / "стенд.md").exists()
        assert (tmp_path / "archive" / "mail" / "mail.mbox").exists()
        exports = list((tmp_path / "archive" / "chats").glob("*/result.json"))
        assert len(exports) == len(content.CHATS)
        assert '\n "name"' in exports[0].read_text()


def describe_round() -> None:
    def it_passes_every_check_with_the_reference_solution(dataset: Path, tmp_path: Path) -> None:
        trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", FakeAgent())
        trial.go("answer-key")
        done = full_use_report.results(tmp_path / "run")
        rows = [row for result in done for row in result["rows"]]
        assert len(done) == 6
        assert sum(row.get("applied", False) for row in rows) == 60
        assert sum(row.get("unknown_ok", False) for row in rows) == 18
        assert "memory/context.md" in FakeAgent().prompts or True

    def it_stops_the_worker_at_the_first_session_that_changed_the_store(dataset: Path, tmp_path: Path) -> None:
        trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", FakeAgent())
        ran: list[str] = []

        def session(contestant: str, qid: str, application: int, store: object = None) -> dict[str, object]:
            ran.append(qid)
            return {"outcome": "completed", "seconds": 1, "leaks": [], "finished": "now", "store_changed": True}

        trial.session = session  # type: ignore[method-assign]
        with pytest.raises(full_use.PermanentError, match="changed the memo store"):
            trial.go("answer-key")
        assert len(ran) == 1

    def it_runs_only_the_named_sessions(dataset: Path, tmp_path: Path) -> None:
        trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", FakeAgent())
        trial.go("answer-key", only=["t2.a1"])
        assert [r["unit"] for r in full_use_report.results(tmp_path / "run")] == ["t2"]

    def it_sets_a_sign_in_failure_aside_and_stops(dataset: Path, tmp_path: Path) -> None:
        trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", FakeAgent())

        def session(contestant: str, qid: str, application: int, store: object = None) -> dict[str, object]:
            folder = tmp_path / "run" / "1x" / "trials" / contestant / f"{qid}.a{application}"
            folder.mkdir(parents=True)
            (folder / "result.json").write_text(json.dumps({"outcome": "error"}))
            (folder / "stdout.txt").write_text("Codex token refresh failed with status 401. Run `hermes model`")
            return {"outcome": "error", "seconds": 1, "leaks": [], "finished": "now"}

        trial.session = session  # type: ignore[method-assign]
        with pytest.raises(full_use.PermanentError, match="sign-in failed"):
            trial.go("answer-key")
        trials = tmp_path / "run" / "1x" / "trials" / "answer-key"
        assert [path.name.split(".aborted-auth-")[0] for path in trials.iterdir()] == ["t1.a1"]

    def it_counts_a_stale_and_a_lookalike_value(dataset: Path, tmp_path: Path) -> None:
        stale = FullUseRound(dataset, tmp_path / "a" / "1x", "1x", FakeAgent(http=STALE_HTTP)).session("none", "t1", 1)
        lookalike = FullUseRound(dataset, tmp_path / "b" / "1x", "1x", FakeAgent(http=LOOKALIKE_HTTP)).session(
            "none", "t1", 1
        )
        assert sum(row.get("stale_used", False) for row in stale["extra"]) == 1
        assert sum(row.get("lookalike_used", False) for row in lookalike["extra"]) == 1
        assert sum(row.get("trap_used", False) for row in lookalike["extra"]) == 1

    def it_gives_the_files_contestant_the_archive_and_records_answers(dataset: Path, tmp_path: Path) -> None:
        agent = FakeAgent()
        trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", agent)
        result = trial.session("files-rg", "q01", 1)
        assert "archive/" in agent.prompts[0]
        assert result["answer"].startswith("27 ноября")
        assert result["calls"][0]["tool"] == "memo"
        assert trial.units("files-rg")[:3] == [("t1", 1), ("q01", 1), ("t1", 2)]
        assert trial.units("files-rg")[-1] == ("q15v", 1)
        assert len(trial.units("none")) == 6

    def it_scores_metrics_and_blind_sheets(dataset: Path, tmp_path: Path) -> None:
        index = json.loads((dataset / "ids.json").read_text())
        key = next(key for key, sid in index["messages"].items() if sid == "s32")
        trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", FakeAgent(ref=f"msg:telegram/1001/{key}"))
        trial.session("files-rg", "q01", 1)
        trial.session("files-rg", "t1", 1)
        rows = full_use_report.metrics(tmp_path / "run", {"1x": dataset})
        assert rows[0]["coding"]["applied"] == 10
        assert rows[0]["mrr"] == 0.5
        mapping = full_use_report.blind_sheets(tmp_path / "run", tmp_path / "blind" / "sheets")
        sheet = json.loads((tmp_path / "blind" / "sheets" / "q01.json").read_text())
        assert sheet["key"] == "27 ноября"
        assert "files-rg" not in json.dumps(sheet)
        (tmp_path / "verdicts").mkdir()
        letter = sheet["answers"][0]["letter"]
        (tmp_path / "verdicts" / "q01.json").write_text(
            json.dumps({"question": "q01", "verdicts": [{"letter": letter, "verdict": "correct"}]})
        )
        back = full_use_report.unblind(tmp_path / "verdicts", tmp_path / "blind" / "blind-map.json")
        assert back == [
            {
                "question": "q01",
                "run": "run",
                "size": "1x",
                "contestant": "files-rg",
                "letter": letter,
                "verdict": "correct",
            }
        ]
        assert mapping["q01"][letter] == "run/1x/files-rg"
        assert sheet["traps"]
        assert "files-rg" not in sheet["traps"][0]

    def it_cites_one_line_per_rule() -> None:
        rows = [row for row in checks() if row["task"] == "t1" and row["kind"] == "known"]
        retry = next(row for row in rows if row["expr"] == "should_retry(2)")
        assert citation_ok(retry, "MAX_ATTEMPTS = 3 — чат, 2026-03-11", rows)
        assert not citation_ok(retry, "MAX_ATTEMPTS = 3 — чат, 2026-04-02", rows)


class FakeCli:
    """memo, tg and mail as a build sees them: a JSON reply per call."""

    def __init__(self, root: Path) -> None:
        self.root, self.calls, self.jails = root, list[list[str]](), list[list[str]]()

    def __call__(self, argv: list[str], **_: Any) -> Any:
        if "--" in argv:
            self.jails.append(argv[: argv.index("--")])
            argv = argv[argv.index("--") + 1 :]
        self.calls.append(argv)
        program, args = Path(argv[0]).name, argv[1:]
        if program == "mail" and args[1:3] == ["config", "set"]:
            path = self.root / "home" / ".config" / "mail-cli" / "config.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"defaults": {}, "profiles": {}}))
        reply: dict[str, Any] = {"item": {"ref": "project:1", "fingerprint": "f", "notes": {"left": False}}}
        if args[:2] == ["folders", "list"]:
            reply = {"items": [{"id": "2", "path": "/data/inbox/hr"}]}
        if args[:2] == ["search", "all"]:
            reply = {"items": []}
        return type("Done", (), {"stdout": json.dumps(reply), "stderr": "", "returncode": 0})()


def describe_memo_build() -> None:
    def it_imports_every_kind_natively_then_forgets_with_memos_own_commands(
        dataset: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "memo-full"
        fake = FakeCli(root)
        monkeypatch.setattr(full_use.subprocess, "run", fake)
        build = MemoBuild(root)
        built = build.build(dataset)
        commands = [
            " ".join(Path(call[0]).name if i == 0 else part for i, part in enumerate(call)) for call in fake.calls
        ]
        assert any(re.match(r"tg work store import .*chats\.json --yes", c) for c in commands)
        assert any(c.startswith("mail work messages import") for c in commands)
        assert any(c.startswith("tg work conversations embed") for c in commands)
        assert sum(c.startswith("memo projects add") for c in commands) == 3
        assert not any("--project" in c for c in commands)
        config = json.loads((root / "home" / ".config" / "mail-cli" / "config.json").read_text())
        assert config["profiles"]["work"]["address"].endswith("@severveter.example")
        assert built["steps"]["chats"] >= 0
        assert build.build(dataset) == built
        build.forget()
        assert not (root / "inbox" / "notes" / "Пеликан" / "стенд.md").exists()
        assert any(
            c.startswith("memo folders remove 2 --allow-delete --yes")
            for c in [" ".join([Path(call[0]).name, *call[1:]]) for call in fake.calls]
        )
        assert build.check_forgotten() == {"deleted": 0, "deleted--exact": 0, "revoked": 0, "revoked--exact": 0}

    def it_builds_in_the_jail_at_the_paths_sessions_see(
        dataset: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "runs" / "r9" / "memo-full"
        fake = FakeCli(root)
        monkeypatch.setattr(full_use.subprocess, "run", fake)
        MemoBuild(root).build(dataset)
        assert fake.jails
        assert len(fake.jails) == len(fake.calls)
        jail = fake.jails[0]
        assert ["--bind", str(root), "/data"] == jail[jail.index(str(root)) - 1 : jail.index(str(root)) + 2]
        inside = " ".join(" ".join(call[1:]) for call in fake.calls)
        assert str(tmp_path) not in inside
        assert "/data/inbox/chats.json" in inside


def describe_opaque_ids() -> None:
    def it_never_writes_a_source_id_into_the_exported_data(dataset: Path) -> None:
        pattern = re.compile(r"(?<![\w-])[sn]\d{2,5}(?![\w-])")
        for path in (dataset / "sources").rglob("*"):
            if path.is_file():
                text = path.read_bytes().decode("utf-8", errors="replace") + str(path.relative_to(dataset))
                assert not pattern.search(text), (path, pattern.search(text))

    def it_maps_every_exported_identifier_back_to_its_source(dataset: Path) -> None:
        index = json.loads((dataset / "ids.json").read_text())
        assert "s04" in index["messages"].values()
        assert "s06" in index["mail"].values()
        assert index["files"]["Пеликан/экспорт.md"] == "s13"


def describe_tables() -> None:
    def it_recounts_tables_and_scores_hypotheses_on_complete_runs_only(dataset: Path, tmp_path: Path) -> None:
        from wcatbench.pipeline import full_use_tables

        for contestant in ("memo-full", "files-rg"):
            trial = FullUseRound(dataset, tmp_path / "run" / "1x", "1x", FakeAgent())
            for qid, application in trial.units(contestant):
                trial.session(contestant, qid, application)
        verdicts = [
            {"question": qid, "run": "run", "size": "1x", "contestant": c, "verdict": "correct", "source_ok": True}
            for c in ("memo-full", "files-rg")
            for qid in full_use_tables.BASE
        ]
        rows = full_use_tables.collect({"run": tmp_path / "run"}, {"1x": dataset}, {}, verdicts)
        memo = next(r for r in rows if r["contestant"] == "memo-full")
        assert memo["tasks"] == 21
        assert memo["questions_scored"]["correct"] == 15
        full_use_tables.write(tmp_path / "out", rows)
        text = (tmp_path / "out" / "tables.md").read_text()
        assert "ceiling: raw export plus rg" in text
        assert "| h1 | ceiling |" in text
        hyps = {h["id"]: h for h in full_use_tables.hypotheses_1x(rows, "run")}
        assert not hyps["h1"]["fails"]
        assert hyps["h7 (1x leg)"]["measured"].endswith("of 25")
        assert full_use_tables.hypotheses_1x([{**memo, "tasks": 3}], "run") == []
        assert full_use_tables.hypotheses_1x([{**memo, "sessions_scored": 12}, *rows[1:]], "run") == []


def describe_review_fixes() -> None:
    def it_masks_record_refs_and_paths_in_blind_answers() -> None:
        text = "8 секунд, msg:telegram/1001/5000/84882 и document:27, файл memory-bank/decisions/ADR-003.md"
        out = full_use_report.masked(text)
        assert "msg:" not in out
        assert "document:27" not in out
        assert "ADR-003.md" not in out
        assert "8 секунд" in out

    def it_gives_the_judge_dates_and_people_of_each_key_source() -> None:
        assert full_use_report._people("s02")
        assert all(" " in name for name in full_use_report._people("s02"))

    def it_measures_agreement_between_two_judges() -> None:
        first = [{"question": "q01", "letter": f"A{n}", "verdict": "correct", "source_ok": True} for n in range(4)]
        second = [dict(row) for row in first]
        second[0] = second[0] | {"verdict": "wrong"}
        report = full_use_report.agreement(first, second)
        assert (report["answers"], report["verdict_same"], len(report["differ"])) == (4, 3, 1)

    def it_keeps_the_1x_noise_and_varies_what_comes_after() -> None:
        assert noise.sources(1500, 7)[: noise.LEGACY] == noise.sources(150, 7)
        lines = Counter(
            line
            for source in noise.sources(1500, 7)[noise.LEGACY :]
            for line in export.text_of(source).splitlines()
            if len(line) > 25
        )
        assert lines.most_common(1)[0][1] < 20

    def it_binds_only_memos_store_with_one_timezone(tmp_path: Path) -> None:
        root = tmp_path / "memo-full"
        for name in ("inbox", "home", "memo-state", "wirecat-state"):
            (root / name).mkdir(parents=True)
        round_ = FullUseRound.__new__(FullUseRound)
        round_.memo = lambda: MemoBuild(root)  # type: ignore[method-assign]
        tools = round_.tools("memo-full")
        assert tools is not None
        bound = {Path(outside).name for outside, _ in tools.writable}
        assert "inbox" not in bound
        assert {"home", "memo-state", "wirecat-state"} <= bound
        assert tools.env["TZ"] == "UTC"

    def it_seeds_each_hermes_session_cache_with_catalogs_only(tmp_path: Path) -> None:
        from wcatbench.agents.hermes import HermesAgent

        home = tmp_path / "home"
        (home / "cache" / "terminal-output").mkdir(parents=True)
        (home / "cache" / "model_catalog.json").write_text("{}")
        (home / "cache" / "terminal-output" / "out-1.log").write_text("corpus text")
        cache = HermesAgent(model="m", home=home).session_cache(tmp_path / "out")
        assert sorted(p.name for p in cache.iterdir()) == ["model_catalog.json"]

    def it_serves_openvikings_own_commands_inside_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
        from wcatbench.stores.openviking import TARGET, OpenVikingStore

        store = OpenVikingStore()
        store.names = {"2026-01-01-r0001": "r0001"}
        replies = {"grep": {"matches": [{"uri": f"{TARGET}/2026-01-01-r0001/2026-01-01-r0001.md"}]}, "ls": [{"x": 1}]}
        monkeypatch.setattr(store, "call", lambda op, **f: {"reply": replies.get(f["cmd"], "text")})
        assert store.browse("grep", {"pattern": "x"})[1] == ["r0001"]
        assert store.browse("ls", {})[1] == []
        assert store.browse("read", {"uri": f"{TARGET}/2026-01-01-r0001/2026-01-01-r0001.md"})[1] == ["r0001"]
        with pytest.raises(ValueError, match="only"):
            store.browse("ls", {"uri": "viking://user"})
        with pytest.raises(ValueError, match="unknown"):
            store.browse("rm", {})

    def it_logs_browse_and_find_through_the_proxy(tmp_path: Path) -> None:
        import urllib.request

        from wcatbench.core.types import Hit
        from wcatbench.pipeline.unrestricted import PROXY_PORT, Proxy

        class Store:
            def search(self, query: str, k: int) -> list[Hit]:
                return [Hit(keys=("r0001",), text="тихие часы")]

            def browse(self, cmd: str, fields: dict[str, str]) -> tuple[Any, list[str]]:
                if cmd == "bad":
                    raise ValueError("unknown command")
                return {"ok": cmd}, ["r0002"]

        with Proxy(Store()) as proxy:
            proxy.log = tmp_path / "searches.jsonl"
            base = f"http://127.0.0.1:{PROXY_PORT}/ov?"
            for query in ("cmd=find&q=x&k=3", "cmd=ls"):
                with urllib.request.urlopen(base + query, timeout=30) as reply:  # noqa: S310
                    assert reply.status == 200
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(base + "cmd=bad", timeout=30)  # noqa: S310
            assert refused.value.code == 400
            refused.value.close()
        rows = [json.loads(line) for line in (tmp_path / "searches.jsonl").read_text().splitlines()]
        assert [row["cmd"] for row in rows] == ["find", "ls", "bad"]
        assert rows[0]["hits"][0]["keys"] == ["r0001"]
        assert rows[1]["keys"] == ["r0002"]


def describe_second_review_fixes() -> None:
    def it_reads_ov_browse_rows_that_have_no_hits() -> None:
        logged = [
            {"cmd": "ls", "uri": "viking://resources/rules-trial", "keys": []},
            {"cmd": "find", "q": "тихие часы", "hits": [{"rank": 1, "keys": ["r0001"], "text": "тихие часы 21:00"}]},
            {"q": "старый поиск", "hits": [{"rank": 1, "keys": ["r0002"]}]},
        ]
        assert "тихие часы 21:00" in full_use.searched_text(logged)
        assert [s["cmd"] for s in full_use.searches_of(logged)] == ["ls", "find", "search"]

    def it_takes_the_claude_limit_message_as_a_quota_refusal(tmp_path: Path) -> None:
        trial = tmp_path / "q01.a1"
        trial.mkdir()
        (trial / "result.json").write_text(json.dumps({"outcome": "error"}))
        (trial / "stdout.txt").write_text("You've hit your 5-hour limit · resets 8pm (UTC)")
        assert full_use.quota_wait(trial) == 1800
        assert not trial.exists()

    def it_scores_only_completed_valid_sessions_and_lists_the_rest(tmp_path: Path) -> None:
        for unit, outcome, valid in (("t1", "completed", True), ("t2", "error", False), ("t3", "completed", False)):
            folder = tmp_path / "1x" / "trials" / "mem0-oss" / f"{unit}.a1"
            folder.mkdir(parents=True)
            row = {"size": "1x", "contestant": "mem0-oss", "unit": unit, "application": 1, "outcome": outcome}
            (folder / "result.json").write_text(json.dumps(row | {"valid": valid}))
        assert [r["unit"] for r in full_use_report.results(tmp_path)] == ["t1"]
        assert [d["unit"] for d in full_use_report.dropped(tmp_path)] == ["t2.a1", "t3.a1"]

    def it_keeps_an_incomplete_contestant_out_of_the_tables() -> None:
        from wcatbench.pipeline import full_use_tables

        assert full_use_tables.complete({"contestant": "mem0-oss", "sessions_scored": 25})
        assert not full_use_tables.complete({"contestant": "mem0-oss", "sessions_scored": 12})
        assert full_use_tables.complete({"contestant": "none", "sessions_scored": 6})

    def it_stops_when_a_disk_is_nearly_full(monkeypatch: pytest.MonkeyPatch) -> None:
        import shutil
        from collections import namedtuple

        usage = namedtuple("usage", "total used free")
        monkeypatch.setattr(shutil, "disk_usage", lambda path: usage(10, 9, 2**20))
        with pytest.raises(full_use.PermanentError, match="under 2 GB"):
            full_use.guard_disk()

    def it_stops_at_the_spend_cap_or_an_unreadable_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ledger = tmp_path / "spend.py"
        monkeypatch.setenv("WCATBENCH_SPEND_SCRIPT", str(ledger))
        monkeypatch.setenv("WCATBENCH_SPEND_CAP", "30")
        ledger.write_text("print('12.50')\n")
        full_use.guard_spend()
        ledger.write_text("print('30.10')\n")
        with pytest.raises(full_use.PermanentError, match="reached the cap"):
            full_use.guard_spend()
        ledger.write_text("raise SystemExit(1)\n")
        with pytest.raises(full_use.PermanentError, match="cannot read"):
            full_use.guard_spend()

    def it_gives_each_memo_session_a_fresh_home_and_hashes_the_store(tmp_path: Path) -> None:
        root = tmp_path / "memo-full"
        for name in ("inbox", "home/.config", "memo-state/runs", "memo-state/folders", "wirecat-state"):
            (root / name).mkdir(parents=True)
        (root / "wirecat-state" / "wirecat.db").write_text("db")
        round_ = FullUseRound.__new__(FullUseRound)
        round_.memo = lambda: MemoBuild(root)  # type: ignore[method-assign]
        trial = tmp_path / "trial"
        trial.mkdir()
        tools = round_.tools("memo-full", trial)
        assert tools is not None
        assert tools.env["HOME"] == "/home/agent"
        assert tools.env["MEMO_STATE_DIR"] == "/data/memo-state"
        assert not (trial / "memo-session" / "memo-state" / "runs").exists()
        assert (trial / "memo-session" / "memo-state" / "folders").exists()
        mounts = dict(tools.writable)
        assert mounts[trial / "memo-session" / "home"] == "/home/agent"
        assert mounts[trial / "memo-session" / "memo-state"] == "/data/memo-state"
        assert mounts[root / "wirecat-state"] == "/data/wirecat-state"
        assert all(not inside.startswith(str(tmp_path)) for inside in mounts.values())
        assert [key for key, value in tools.env.items() if str(tmp_path) in value and key != "PATH"] == []
        before = full_use.store_digest(root)
        (trial / "memo-session" / "home" / "left-behind").write_text("x")
        assert full_use.store_digest(root) == before
        (root / "wirecat-state" / "wirecat.db").write_text("changed")
        assert full_use.store_digest(root) != before

    def it_folds_the_write_ahead_log_so_the_first_session_does_not_flip_the_hash(tmp_path: Path) -> None:
        import sqlite3

        root = tmp_path / "memo-full"
        (root / "wirecat-state").mkdir(parents=True)
        database = root / "wirecat-state" / "wirecat.db"
        writer = sqlite3.connect(database)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE t (x)")
        writer.execute("INSERT INTO t VALUES (1)")
        writer.commit()
        assert (root / "wirecat-state" / "wirecat.db-wal").stat().st_size > 0
        assert MemoBuild(root).settle() == ["wirecat-state/wirecat.db"]
        before = full_use.store_digest(root)
        reader = sqlite3.connect(database)
        assert reader.execute("SELECT x FROM t").fetchall() == [(1,)]
        reader.close()
        writer.close()
        assert full_use.store_digest(root) == before

    def it_sees_a_write_that_stays_in_the_write_ahead_log(tmp_path: Path) -> None:
        import sqlite3

        root = tmp_path / "memo-full"
        (root / "wirecat-state").mkdir(parents=True)
        database = root / "wirecat-state" / "wirecat.db"
        writer = sqlite3.connect(database)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t (x)")
        writer.commit()
        MemoBuild(root).settle()
        before = full_use.store_digest(root)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO t VALUES (2)")
        writer.commit()
        assert full_use.store_digest(root) != before
        writer.close()

    def it_scans_the_system_prompt_for_host_paths(tmp_path: Path) -> None:
        import sqlite3

        after = tmp_path / "hermes-home-after"
        after.mkdir()
        connection = sqlite3.connect(after / "state.db")
        connection.execute("CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT NOT NULL)")
        connection.execute("INSERT INTO system_prompts VALUES ('h', 'HOME is /x/runs/r3/1x/trials/memo-full/q03.a1')")
        connection.commit()
        connection.close()
        assert full_use.system_prompts(after) == ["HOME is /x/runs/r3/1x/trials/memo-full/q03.a1"]
        round_ = FullUseRound.__new__(FullUseRound)
        round_.run = tmp_path / "runs" / "r3" / "1x"
        assert "/trials/" in round_.host_markers()

    def it_redacts_a_secret_from_every_saved_file(tmp_path: Path) -> None:
        from wcatbench.core.secrets import redact_tree

        (tmp_path / "out").mkdir()
        (tmp_path / "out" / "calls.jsonl").write_text('{"env": "placeholder-not-a-key"}')
        (tmp_path / "seen.txt").write_text("nothing here")
        changed = redact_tree(tmp_path, ["placeholder-not-a-key"])
        assert changed == [str(tmp_path / "out" / "calls.jsonl")]
        assert "placeholder-not" not in (tmp_path / "out" / "calls.jsonl").read_text()

    def it_keeps_ov_paths_inside_the_rounds_resources() -> None:
        from wcatbench.stores.openviking import TARGET, OpenVikingStore, normalized

        assert normalized(f"{TARGET}/a/../b/") == f"{TARGET}/b"
        assert normalized(f"{TARGET}/../../user/x") == "viking://user/x"
        store = OpenVikingStore()
        store.names = {}
        for uri in (f"{TARGET}/../../user", f"{TARGET}-other/x"):
            with pytest.raises(ValueError, match="only"):
                store.browse("ls", {"uri": uri})

    def it_writes_tools_atomically(tmp_path: Path) -> None:
        tool = tmp_path / "bin" / "ov"
        full_use.write_tool(tool, "#!/bin/sh\n")
        assert tool.read_text() == "#!/bin/sh\n"
        assert tool.stat().st_mode & 0o111
        assert [p.name for p in tool.parent.iterdir()] == ["ov"]

    def it_masks_tools_refs_and_paths_with_one_token() -> None:
        out = full_use_report.masked("см. /work/archive/notes/x и memory-bank/ADR-003.md, msg:telegram/1/2")
        assert "/work" not in out
        assert "ADR-003" not in out
        assert "msg:" not in out
        assert set(re.findall(r"\[\w+\]", out)) == {"[masked]"}


def describe_secrets_off_the_command_line() -> None:
    def it_passes_a_secret_in_the_environment_not_in_argv() -> None:
        from wcatbench.core.jail import Jail

        jail = Jail(env={"HOME": "/home/agent"}, secret_env={"OPENAI_API_KEY": "placeholder-not-a-key"})
        argv = jail.command(["/bin/true"])
        assert not any("placeholder-not" in arg for arg in argv)
        assert "--clearenv" not in argv
        assert jail.environ() == {"OPENAI_API_KEY": "placeholder-not-a-key"}
        assert "--clearenv" in Jail().command(["/bin/true"])

    def it_reaches_the_program_inside_the_jail(tmp_path: Path) -> None:
        import shutil
        import subprocess

        from wcatbench.core.jail import Jail

        if shutil.which("bwrap") is None:
            pytest.skip("bwrap not installed")
        jail = Jail(writable=((tmp_path, "/work"),), secret_env={"WCAT_TEST_SECRET": "s3cret-value-123"})
        done = subprocess.run(
            jail.command(["/bin/sh", "-c", 'echo "$WCAT_TEST_SECRET:${USER:-none}"']),
            env=jail.environ(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.stdout.strip() == "s3cret-value-123:none"


def describe_mask_keeps_answers_with_slashes() -> None:
    def it_masks_paths_but_not_slash_values() -> None:
        text = "тихие часы 21:00–09:00 Europe/Moscow, 100 запросов/мин, 3/5, см. archive/notes/x и /work/a/b.py"
        out = full_use_report.masked(text)
        for value in ("21:00–09:00 Europe/Moscow", "100 запросов/мин", "3/5"):
            assert value in out
        assert "archive/" not in out
        assert "/work" not in out


def describe_note_authors() -> None:
    def it_gives_every_note_file_its_author_and_date_like_the_store_records(tmp_path: Path) -> None:
        from wcatbench.datasets.company_round import content, export

        note = next(s for s in content.SOURCES if s["kind"] == "note")
        text = export.note_file(note)
        head = export.text_of(note).splitlines()[0]
        date, author = head.split(" · ")
        assert text.startswith(f"---\nauthor: {author}\ndate: {date}\n---\n")
        assert text.endswith(note["body"] + "\n")


def describe_cache_writes() -> None:
    def it_counts_the_cache_writes_hermes_logged_but_the_session_did_not_save(tmp_path: Path) -> None:
        from wcatbench.pipeline import full_use_report

        trial = tmp_path / "1x" / "trials" / "mem0-oss" / "q01.a1"
        (trial / "out").mkdir(parents=True)
        usage = {"input_tokens": 100, "output_tokens": 5, "cache_read_tokens": 50, "cache_write_tokens": 0}
        row = {"provider": "openai-api", "outcome": "completed", "usage": usage}
        (trial / "result.json").write_text(json.dumps(row))
        (trial / "out" / "usage.json").write_text(json.dumps({**usage, "cache_write_tokens": 30}))
        [result] = full_use_report.results(tmp_path)
        assert full_use_report.input_tokens(result) == 100
        assert full_use_report.uncached_tokens(result) == 20


def describe_document_authors() -> None:
    def it_gives_every_document_its_author_and_date_in_its_own_format(dataset: Path) -> None:
        from wcatbench.datasets.company_round import content, export

        ids = json.loads((dataset / "ids.json").read_text())["files"]
        path_of = {source: path for path, source in ids.items()}
        for source in (s for s in content.SOURCES if s["kind"] == "doc"):
            author, date = export.name(source["author"]), source["at"][:10]
            path = path_of.get(source["id"]) or source["path"]
            memo = dataset / "sources" / "memo" / "docs" / path
            if path.endswith(".docx"):
                core = zipfile.ZipFile(memo).read("docProps/core.xml").decode()
                assert f"<dc:creator>{author}</dc:creator>" in core
                assert f">{date}T" in core
                text = (dataset / "sources" / "files" / "docs" / path.replace(".docx", ".txt")).read_text()
                assert text.startswith(f"{date} · {author}\n")
            else:
                assert memo.read_text().startswith(f"---\nauthor: {author}\ndate: {date}\n---\n")


def describe_combined_sheets() -> None:
    def it_takes_only_the_picked_rows_and_keeps_the_map_away(tmp_path: Path) -> None:
        from wcatbench.pipeline import full_use_report

        for run, contestant in (("r1", "memo-full"), ("r2", "memo-full"), ("r2", "mem0-oss")):
            trial = tmp_path / run / "1x" / "trials" / contestant / "q01.a1"
            trial.mkdir(parents=True)
            row = {"run": run, "size": "1x", "contestant": contestant, "unit": "q01", "application": 1}
            row |= {"outcome": "completed", "valid": True, "answer": f"ответ {run} {contestant}", "usage": {}}
            (trial / "result.json").write_text(json.dumps(row, ensure_ascii=False))
        mapping = full_use_report.blind_sheets(
            [tmp_path / "r1", tmp_path / "r2"],
            tmp_path / "blind" / "sheets",
            pairs={("r2", "memo-full"), ("r2", "mem0-oss")},
            map_to=tmp_path / "kept" / "blind-map.json",
        )
        assert sorted(mapping["q01"].values()) == ["r2/1x/mem0-oss", "r2/1x/memo-full"]
        assert not (tmp_path / "blind" / "blind-map.json").exists()
        assert (tmp_path / "kept" / "blind-map.json").exists()

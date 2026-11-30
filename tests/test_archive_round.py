"""memory-r2 generator, offline: a small plan, a stub writer in place of Codex, the export the harness reads."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from wcatbench.core import dataset_files
from wcatbench.datasets.archive_round import COUNTS, export, llm, specs, world, write


def person(key: str, name: str, group: str, near: str | None = None) -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "short": name.split()[0],
        "gender": "m",
        "role": "инженер",
        "org": "Север",
        "group": group,
        "near_name_of": near,
    }


def small_plan() -> dict[str, Any]:
    people = [
        person(f"p{i}", f"Имя{i} Фамилия{i}", "core" if i < 5 else "work" if i < 10 else "side") for i in range(14)
    ]
    return {
        "company": {"name": "Север", "city": "Тверь", "business": "делает сайты", "domain": "sever"},
        "owner": {"key": "owner", "name": "Пётр Иванов", "short": "Петя", "role": "директор"},
        "people": people,
        "projects": [
            {
                "key": "alpha",
                "name": "Альфа",
                "aliases": ["альфа"],
                "summary": "сайт",
                "client": None,
                "people": ["p1", "p2"],
                "start": "2024-01-10",
                "end": None,
                "lookalike_of": None,
            }
        ],
        "chats": [
            {
                "key": "dev",
                "title": "Альфа dev",
                "app": "telegram",
                "type": "group",
                "members": ["owner", "p1", "p2"],
                "project": "alpha",
                "topics": ["релиз", "баги"],
            },
            {
                "key": "news",
                "title": "Новости",
                "app": "telegram",
                "type": "channel",
                "members": ["p3"],
                "project": None,
                "topics": ["новости"],
            },
            {
                "key": "dm",
                "title": "Имя4",
                "app": "telegram",
                "type": "dialog",
                "members": ["owner", "p4"],
                "project": None,
                "topics": ["обед"],
            },
            {
                "key": "fam",
                "title": "Семья",
                "app": "whatsapp",
                "type": "group",
                "members": ["owner", "p11"],
                "project": None,
                "topics": ["дача"],
            },
            {
                "key": "school",
                "title": "Школа",
                "app": "max",
                "type": "group",
                "members": ["owner", "p12"],
                "project": None,
                "topics": ["родительское собрание"],
            },
        ],
        "mail_auto": [{"key": "shop", "name": "Лавка", "kind": "receipt", "topics": ["заказ"]}],
        "side_topics": ["дача", "машина"],
    }


def small_keys() -> list[dict[str, Any]]:
    def rec(kind: str, where: str, day: str, states: str, **extra: Any) -> dict[str, Any]:
        return {
            "kind": kind,
            "where": where,
            "date": day,
            "time": "11:00",
            "author": "p1",
            "people": ["p1"],
            "states": states,
            "amount": None,
        } | extra

    return [
        {
            "id": "a01",
            "type": "update",
            "ask": "когда релиз альфы",
            "entity": "alpha",
            "answer": "14 марта",
            "value_forms": ["14 марта"],
            "stale_forms": ["2 марта"],
            "event": None,
            "evidence": [rec("mail", "релиз", "2026-03-01", "по альфе релиз 14 марта")],
            "traps": [rec("message", "dev", "2026-02-10", "альфа релиз 2 марта", trap="stale")],
        },
        {
            "id": "b01",
            "type": "aggregation",
            "ask": "сколько заплатили Имя2",
            "entity": "p2",
            "answer": "30 000",
            "value_forms": ["30 000"],
            "event": None,
            "evidence": [
                rec("payment", "Имя2 Фамилия2", "2026-04-01", "оплата Имя2 Фамилия2", amount=10000),
                rec("payment", "Имя2 Фамилия2", "2026-05-01", "оплата Имя2 Фамилия2", amount=20000),
            ],
            "traps": [rec("note", "долги", "2026-06-01", "Имя3 Фамилия3 должен 30 000", trap="near_value")],
        },
    ]


def stub_reply(batch: dict[str, Any]) -> dict[str, Any]:
    threads = []
    for spec in batch["specs"]:
        records = []
        first = spec["n"] - len(spec["plants"])
        for n in range(spec["n"]):
            plant = spec["plants"][n - first] if n >= first else None
            text = plant["states"] if plant else f"запись {spec['id']} номер {n} про {spec['topic']}"
            records.append(
                {
                    "author": spec["people"][0],
                    "reply_to": n - 1,
                    "time": "",
                    "text": text,
                    "subject": "тема",
                    "to": ["owner"],
                    "title": f"заголовок {spec['id']}",
                    "location": "онлайн",
                    "description": "",
                    "duration_min": 30,
                    "direction": "outgoing",
                    "duration_sec": 40,
                    "turns": [{"speaker": "owner", "text": text}],
                    "note": text,
                    "status": "done",
                    "assignee": "p1",
                    "comments": [],
                    "counterparty": "ИП Имя9",
                    "purpose": text,
                    "plant": plant["plant"] if plant else "",
                }
            )
        threads.append({"spec": spec["id"], "records": records})
    return {"threads": threads}


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(
        COUNTS,
        "tiny",
        {
            "message": 60,
            "mail": 20,
            "calendar": 4,
            "call": 3,
            "document": 3,
            "note": 3,
            "transcript": 3,
            "video": 2,
            "task": 3,
            "payment": 5,
        },
    )
    monkeypatch.setattr(specs, "MESSENGER", {"tg_group": 40, "tg_channel": 8, "tg_dialog": 6, "whatsapp": 4, "max": 2})
    monkeypatch.setattr(export, "MESSENGER", specs.MESSENGER)
    plan_dir, size_dir = tmp_path / "world", tmp_path / "tiny"
    plan_dir.mkdir()
    (plan_dir / "world.json").write_text(json.dumps(small_plan(), ensure_ascii=False))
    (plan_dir / "story.json").write_text(json.dumps({"events": []}))
    (plan_dir / "keys-a.json").write_text(json.dumps({"keys": small_keys()[:1]}, ensure_ascii=False))
    (plan_dir / "keys-b.json").write_text(json.dumps({"keys": small_keys()[1:]}, ensure_ascii=False))
    spec_list = specs.build(plan_dir, size_dir, "tiny", 3)
    (size_dir / "written").mkdir()
    for batch in write.stable_batches(size_dir, spec_list):
        reply = stub_reply(batch)
        assert write.check_reply(batch, reply) == ""
        assert "spec:" in write.prompt(batch, small_plan())
        (size_dir / "written" / f"{batch['id']}.json").write_text(json.dumps(reply, ensure_ascii=False))
    (size_dir / "batches.json").write_text(
        json.dumps(
            [
                {"id": b["id"], "family": b["family"], "specs": [x["id"] for x in b["specs"]]}
                for b in write.stable_batches(size_dir, spec_list)
            ]
        )
    )
    export.build(plan_dir, size_dir, "tiny", 3)
    return size_dir


def describe_archive_round() -> None:
    def it_exports_the_exact_count_per_kind_in_the_harness_format(built: Path) -> None:
        manifest = dataset_files.manifest(built)
        records = dataset_files.records(built)
        assert manifest.records == len(records) == 106
        assert {r.kind for r in records} == set(COUNTS["tiny"])
        assert sum(r.kind == "message" for r in records) == 60

    def it_maps_every_planted_record_to_its_key(built: Path) -> None:
        bank = {k["id"]: k for k in json.loads((built / "keys.json").read_text())}
        assert all(bank["a01"]["evidence"])
        assert all(bank["b01"]["evidence"])
        roles = json.loads((built / "roles.json").read_text())
        assert roles[bank["a01"]["traps"][0]]["trap"] == "stale"

    def it_keeps_generator_ids_out_of_visible_fields(built: Path) -> None:
        text = (built / "corpus.jsonl").read_text()
        assert '"plant"' not in text
        assert all(r.thread and not r.thread.startswith("t0") for r in dataset_files.records(built))

    def it_writes_phones_from_the_fake_block_and_reserved_mail_domains(built: Path) -> None:
        records = dataset_files.records(built)
        assert all(export.PHONE_BLOCK in r.text for r in records if r.kind == "call")
        assert all(".example>" in r.text for r in records if r.kind == "mail")

    def it_makes_a_blind_sample_without_ids(built: Path) -> None:
        sample = export.blind_sample(built, 3).read_text()
        ids = {r.id for r in dataset_files.records(built)}
        assert not any(i in sample for i in ids)

    def it_redraws_only_the_chosen_kinds_and_keeps_the_other_batches(built: Path) -> None:
        before = {b["id"]: b for b in json.loads((built / "batches.json").read_text())}
        untouched = {i for i, b in before.items() if b["family"] not in ("message", "human", "auto")}
        specs.rebuild(built.parent / "world", built, "tiny", 3, {"message", "mail"})
        spec_list = [json.loads(line) for line in (built / "specs.jsonl").read_text().splitlines()]
        after = {b["id"]: b for b in write.stable_batches(built, spec_list)}
        assert all(after[i]["family"] == before[i]["family"] for i in untouched)
        assert {p.stem for p in (built / "written").iterdir()} == untouched
        redrawn = [s for s in spec_list if s["kind"] == "message"]
        assert redrawn
        assert all(s["id"].startswith("g1-") for s in redrawn)
        assert any(s.get("detail") for s in redrawn)
        assert any(p.get("mode") for s in redrawn for p in s["plants"])

    def it_rejects_a_planted_reply_without_a_quote() -> None:
        batch = {"specs": [{"id": "t1", "kind": "message", "n": 2, "plants": [{"plant": "a01-e1", "mode": "reply"}]}]}
        reply = {
            "threads": [{"spec": "t1", "records": [{"plant": "", "reply_to": -1}, {"plant": "a01-e1", "reply_to": -1}]}]
        }
        assert "not a reply" in write.check_reply(batch, reply)

    def it_rejects_a_reply_that_lost_a_plant() -> None:
        batch = {"specs": [{"id": "t1", "kind": "message", "n": 2, "plants": [{"plant": "a01-e1"}]}]}
        reply = {"threads": [{"spec": "t1", "records": [{"plant": ""}, {"plant": ""}]}]}
        assert "lost plant" in write.check_reply(batch, reply)

    def it_validates_a_plan_and_names_its_gaps() -> None:
        problems = world.validate(small_plan(), [], small_keys())
        assert any("projects" in p for p in problems)
        assert any("slot type single" in p for p in problems)

    def it_reads_codex_usage_from_turn_completed() -> None:
        usage = llm.codex_usage(
            [{"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 7}}]
        )
        assert (usage.input_tokens, usage.cached_input_tokens, usage.output_tokens) == (10, 4, 7)

    def it_merges_a_reply_split_into_several_json_objects() -> None:
        assert world.parse('```json\n{"a": [1]}\n{"a": [2]}\n```') == {"a": [1, 2]}

    def it_writes_strict_schemas_for_every_kind() -> None:
        for name in write.BUDGET:
            item = write.record_schema(name)["properties"]["threads"]["items"]["properties"]["records"]["items"]
            assert set(item["required"]) == set(item["properties"])


FAKE_CODEX = """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
out = args[args.index("-o") + 1]
sys.stdin.read()
mode = open(__file__ + ".mode").read().strip()
if mode == "limit":
    print(json.dumps({"type": "error", "message": "You've hit your usage limit. Try again at 5 pm."}))
    sys.exit(1)
open(out, "w").write(open(__file__ + ".reply").read())
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 900, "cached_input_tokens": 100,
                                                       "output_tokens": 50}}))
"""

FAKE_CLAUDE = """#!/usr/bin/env python3
import json, sys
sys.stdin.read()
print(json.dumps({"result": '{"ok": [1]}', "is_error": False, "usage": {"input_tokens": 5, "output_tokens": 7,
                  "cache_creation_input_tokens": 3, "cache_read_input_tokens": 2}}))
"""


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("codex", FAKE_CODEX), ("claude", FAKE_CLAUDE)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (bin_dir / "codex.mode").write_text("ok")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(llm, "EMPTY_ROOT", tmp_path / "empty")
    monkeypatch.setattr(llm, "CODEX_CMD", ["codex"])
    return bin_dir


def describe_writers() -> None:
    def it_logs_tokens_of_an_isolated_codex_call(fake_tools: Path, tmp_path: Path) -> None:
        (fake_tools / "codex.reply").write_text('{"threads": []}')
        ledger = llm.Ledger(tmp_path / "usage.csv")
        assert llm.codex("hi", "m", "low", ledger, "write", "b1", {"type": "object"}) == '{"threads": []}'
        row = (tmp_path / "usage.csv").read_text().splitlines()[1].split(",")
        assert row[5:9] == ["ok", "900", "100", "50"]

    def it_stops_on_a_usage_limit(fake_tools: Path, tmp_path: Path) -> None:
        (fake_tools / "codex.mode").write_text("limit")
        with pytest.raises(llm.BlockedError):
            llm.codex("hi", "m", "low", llm.Ledger(tmp_path / "u.csv"), "write", "b1")
        assert ",blocked," in (tmp_path / "u.csv").read_text()

    def it_reads_claude_usage(fake_tools: Path, tmp_path: Path) -> None:
        ledger = llm.Ledger(tmp_path / "usage.csv")
        assert world.ask("p", "m", ledger, "world", tmp_path / "world.raw.txt") == {"ok": [1]}
        assert world.ask("p", "m", ledger, "world", tmp_path / "world.raw.txt") == {"ok": [1]}
        assert len((tmp_path / "usage.csv").read_text().splitlines()) == 2

    def it_resumes_a_write_run_and_skips_done_batches(
        built: Path, fake_tools: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec_list = [json.loads(line) for line in (built / "specs.jsonl").read_text().splitlines()]
        replies = {b["id"]: stub_reply(b) for b in write.batches(spec_list, 1)}
        calls: list[str] = []

        def fake(prompt: str, model: str, effort: str, ledger: llm.Ledger, step: str, unit: str, schema: Any) -> str:
            batch_id = unit.split("#")[0]
            calls.append(batch_id)
            return json.dumps(replies[batch_id], ensure_ascii=False)

        monkeypatch.setattr(llm, "codex", fake)
        ledger = llm.Ledger(built / "usage.csv")
        assert write.run(built, "m", "low", 3, 2, ledger) == 0
        assert len(calls) == 2
        assert write.run(built, "m", "low", 3, 0, ledger) == 0
        assert len(calls) == len(replies)

    def it_validates_a_plan_from_the_command_line(built: Path) -> None:
        from wcatbench.datasets.archive_round.__main__ import main

        assert main(["validate", "--data", str(built.parent)]) == 1
        assert json.loads((built.parent / "world" / "validate.json").read_text())


def describe_pilot() -> None:
    def it_takes_a_pilot_from_every_family_starting_with_chats(
        built: Path, fake_tools: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec_list = [json.loads(line) for line in (built / "specs.jsonl").read_text().splitlines()]
        families = {b["id"]: b["family"] for b in write.batches(spec_list, 1)}
        replies = {b["id"]: stub_reply(b) for b in write.batches(spec_list, 1)}
        seen: list[str] = []

        def fake(prompt: str, model: str, effort: str, ledger: llm.Ledger, step: str, unit: str, schema: Any) -> str:
            seen.append(families[unit.split("#")[0]])
            return json.dumps(replies[unit.split("#")[0]], ensure_ascii=False)

        monkeypatch.setattr(llm, "codex", fake)
        assert write.run(built, "m", "low", 1, 3, llm.Ledger(built / "u.csv")) == 0
        assert set(seen) == {"message", "human", "transcript"}

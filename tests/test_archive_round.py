"""memory-r2 generator, offline: a small plan, a stub writer in place of Codex, the export the harness reads."""

from __future__ import annotations

import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from wcatbench.core import dataset_files
from wcatbench.datasets import archive_round
from wcatbench.datasets.archive_round import COUNTS, export, ledger, llm, questions, specs, world, write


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
    people[1]["near_name_of"], people[2]["near_name_of"] = "p2", "p1"
    return {
        "company": {"name": "Север", "city": "Тверь", "business": "делает сайты", "domain": "sever"},
        "owner": {"key": "owner", "name": "Пётр Иванов", "short": "Петя", "role": "директор"},
        "people": people,
        "projects": [
            {
                "key": "alpha",
                "name": "Альфа",
                "domain": "grocery",
                "aliases": ["альфа"],
                "summary": "сайт",
                "client": None,
                "people": ["p1", "p2"],
                "start": "2024-01-10",
                "end": None,
                "lookalike_of": "beta",
            },
            {
                "key": "beta",
                "name": "Бета",
                "domain": "grocery",
                "aliases": ["бета"],
                "summary": "сайт",
                "client": None,
                "people": ["p2", "p3"],
                "start": "2024-01-10",
                "end": None,
                "lookalike_of": "alpha",
            },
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
                "key": "beta_dev",
                "title": "Бета dev",
                "app": "telegram",
                "type": "group",
                "kind": "work_group",
                "members": ["owner", "p2", "p3"],
                "project": "beta",
                "topics": ["релиз"],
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


def stub_fill(events: list[dict[str, Any]]) -> dict[str, Any]:
    out = []
    for event in events:
        number = event.get("number")
        name = "Вектор" + "".join("абвгдежзик"[int(c)] for c in event["id"][1:])
        text = f"решили про подрядчика {name}"
        out.append(
            {
                "id": event["id"],
                "subject": "подрядчик",
                "text": f"{text}, срок {{{number}}}" if number else text,
                "value": f"{{{number}}}" if number else name,
            }
        )
    return {"events": out}


def stub_reply(batch: dict[str, Any]) -> dict[str, Any]:
    threads = []
    for spec in batch["specs"]:
        records = []
        events = spec.get("events", [])
        for n in range(spec["n"]):
            event = events[n] if n < len(events) else None
            text = event["text"] if event else f"запись {spec['id']} номер {n} про {spec['topic']}"
            if n == spec["n"] - 1 and len(events) > spec["n"]:
                text += " " + " ".join(e["text"] for e in events[n + 1 :])
            tags = [e["id"] for e in events[n:]] if n == spec["n"] - 1 else ([event["id"]] if event else [])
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
                    "purpose": text,
                    "events": tags,
                }
            )
        threads.append({"spec": spec["id"], "records": records})
    return {"threads": threads}


def fake_claude(prompt: str, system: str, model: str, usage: llm.Ledger, step: str, **_: Any) -> str:
    """The ledger fill and the question writer, answered from the ids in the prompt."""
    items = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"id"')]
    if "Slots:" in prompt:
        return json.dumps(stub_fill(items), ensure_ascii=False)
    return json.dumps(
        {"questions": [{"id": i["id"], "question": f"что там с {i['about']}", "second": "а ещё"} for i in items]}
    )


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
    monkeypatch.setattr(
        archive_round, "MESSENGER", {"tg_group": 40, "tg_channel": 8, "tg_dialog": 6, "whatsapp": 4, "max": 2}
    )
    monkeypatch.setattr(specs, "PROFILE", tmp_path / "no-profile.json")
    monkeypatch.setattr(ledger, "RUN_SIZES", [3])
    monkeypatch.setattr(ledger, "DEBIT_SHARE", 1.0)

    monkeypatch.setattr(llm, "claude", fake_claude)
    plan_dir, size_dir = tmp_path / "world", tmp_path / "tiny"
    plan_dir.mkdir()
    (plan_dir / "world.json").write_text(json.dumps(small_plan(), ensure_ascii=False))
    (plan_dir / "story.json").write_text(json.dumps({"events": []}))
    (plan_dir / "keys-a.json").write_text(json.dumps({"keys": small_keys()[:1]}, ensure_ascii=False))
    (plan_dir / "keys-b.json").write_text(json.dumps({"keys": small_keys()[1:]}, ensure_ascii=False))
    specs.build(plan_dir, size_dir, "tiny", 3)
    assert ledger.build(plan_dir, size_dir, 3, "m", llm.Ledger(tmp_path / "u.csv")) == []
    spec_list = [json.loads(line) for line in (size_dir / "specs.jsonl").read_text().splitlines()]
    (size_dir / "written").mkdir()
    for batch in write.stable_batches(size_dir, spec_list):
        reply = stub_reply(batch)
        assert write.check_reply(batch, reply) == ""
        assert "spec:" in write.prompt(batch, json.loads((plan_dir / "world-a1.json").read_text()))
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
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "memory-r2"))
    import pick_keys

    picker = pick_keys.Picker(size_dir, 3)
    picked, report = picker.pick(1.0)
    pick_keys.write(picker, picked, report)
    questions.write(size_dir, "m", llm.Ledger(tmp_path / "u.csv"), 3)
    return size_dir


def describe_archive_round() -> None:
    def it_exports_the_exact_count_per_kind_in_the_harness_format(built: Path) -> None:
        manifest = dataset_files.manifest(built)
        records = dataset_files.records(built)
        assert manifest.records == len(records) == 106
        assert {r.kind for r in records} == set(COUNTS["tiny"])
        assert sum(r.kind == "message" for r in records) == 60

    def it_lays_the_ledger_over_the_specs_and_tags_records(built: Path) -> None:
        events = json.loads((built / "ledger.json").read_text())
        assert {e["rel"] for e in events} >= {"single", "payment"}
        assert all("{" not in e["text"] for e in events)
        tags = json.loads((built / "tags.json").read_text())
        assert sum(bool(t["events"]) for t in tags.values()) > len(tags) / 4

    def it_picks_keys_after_the_write_with_their_roles(built: Path) -> None:
        bank = json.loads((built / "keys.json").read_text())
        assert bank
        roles = json.loads((built / "roles.json").read_text())
        for key in bank:
            assert all(roles[r]["role"] == "evidence" and roles[r]["key"] == key["id"] for r in key["evidence"])
            assert all(roles[r]["role"] == "trap" for r in key["traps"])
        report = json.loads((built / "pick-report.json").read_text())
        assert report["pool"]
        assert {k["type"] for k in bank} & {"lookalike", "nearname", "update", "unanswerable"}
        asked = json.loads((built / dataset_files.QUESTIONS).read_text())
        assert len(asked) == len(bank)
        assert all(q["text"].startswith("что там") for q in asked)

    def it_adds_the_writers_burst_around_an_evidence_message(built: Path) -> None:
        import pick_keys

        picker = pick_keys.Picker(built, 3)
        first = next(r for r in picker.by_id.values() if r["kind"] == "message")
        message = first | {"id": "base", "thread": "burst-test"}
        at = datetime.fromisoformat(message["timestamp"])
        near = message | {"id": "near", "timestamp": (at + timedelta(minutes=9)).isoformat()}
        nearer = message | {"id": "nearer", "timestamp": (at + timedelta(minutes=17)).isoformat()}
        far = message | {"id": "far", "timestamp": (at + timedelta(minutes=40)).isoformat()}
        other = message | {"id": "other", "author": "кто-то ещё", "timestamp": near["timestamp"]}
        picker.by_id |= {r["id"]: r for r in (message, near, nearer, far, other)}
        assert picker.burst_of(["base"]) == ["near", "nearer"]

    def it_keeps_generator_ids_out_of_visible_fields(built: Path) -> None:
        text = (built / "corpus.jsonl").read_text()
        assert '"events"' not in text
        assert all(r.thread and not r.thread.startswith("t0") for r in dataset_files.records(built))

    def it_writes_phones_from_the_fake_block_and_reserved_mail_domains(built: Path) -> None:
        records = dataset_files.records(built)
        assert all(export.PHONE_BLOCK in r.text for r in records if r.kind == "call")
        assert all(".example>" in r.text for r in records if r.kind == "mail")
        assert all(r.metadata.get("counterparty") for r in records if r.kind == "payment")

    def it_makes_a_blind_sample_without_ids(built: Path) -> None:
        sample = export.blind_sample(built, 3).read_text()
        ids = {r.id for r in dataset_files.records(built)}
        assert not any(i in sample for i in ids)

    def it_rejects_a_reply_that_lost_an_event() -> None:
        batch = {"specs": [{"id": "t1", "kind": "message", "n": 2, "events": [{"id": "e0001"}]}]}
        reply = {"threads": [{"spec": "t1", "records": [{"events": []}, {"events": []}]}]}
        assert "lost event" in write.check_reply(batch, reply)

    def it_adds_media_link_and_forward_entries_by_the_profile_shares() -> None:
        plan = specs.extend(small_plan())
        world_ = export.World(plan, 3)
        spec = {"id": "t1", "date": "2026-05-01", "where": "dev", "people": ["owner", "p1"]}
        chat = world_.chats["dev"]
        rows = [export.message_row(world_, spec, chat, "Пётр Иванов", "10:00", f"текст {n}", []) for n in range(40)]
        source = export.message_row(
            world_, spec | {"date": "2026-04-01"}, world_.chats["news"], "Имя3", "09:00", "т", ["e1"]
        )
        shares = {"empty_text": 0.2, "media": 0.3, "link": 0.1, "forward": 0.1}
        out = export.entries(world_, spec, rows, [source], shares, random.Random(1))  # noqa: S311
        assert len(out) > len(rows)
        assert any(r["raw"].startswith("[переслано") and r["events"] == ["e1"] for r in out)
        assert any(r["raw"].startswith("[фото] текст") for r in out)
        assert any("https://" in r["raw"] for r in out)

    def it_splits_long_messages_into_bursts_and_keeps_the_event_on_its_fragment() -> None:
        plan = specs.extend(small_plan())
        world_ = export.World(plan, 3)
        spec = {"id": "t1", "date": "2026-05-01", "where": "dev", "people": ["owner", "p1"]}
        chat = world_.chats["dev"]
        text = "Привет всем, как дела у команды. Созвон переносим на четверг. Оплата за сервер 4 500 ₽ уже ушла."
        rows = [export.message_row(world_, spec, chat, f"Автор {n}", "10:00", text, ["e1"]) for n in range(30)]
        ledger = {"e1": {"forms": ["4 500 ₽"], "value": "4 500 ₽", "subject": "оплата за сервер"}}
        out = export.bursts(world_, spec, rows, ledger, random.Random(2))  # noqa: S311
        assert len(out) > len(rows)
        tagged = [r for r in out if r["events"]]
        assert len(tagged) == len(rows)
        assert all("4 500" in r["raw"] for r in tagged)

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
            batch_id = unit.split("#")[0].removeprefix("a1-")
            calls.append(batch_id)
            return json.dumps(replies[batch_id], ensure_ascii=False)

        monkeypatch.setattr(llm, "codex", fake)
        ledger = llm.Ledger(built / "usage.csv")
        assert write.run(built, "m", "low", 3, 2, ledger) == 0
        assert len(calls) == len(json.loads((built / "pilot.json").read_text())) < len(replies)
        assert write.run(built, "m", "low", 3, 0, ledger) == 0
        assert len(calls) == len(replies)

    def it_validates_a_plan_from_the_command_line(built: Path) -> None:
        from wcatbench.datasets.archive_round.__main__ import main

        assert main(["validate", "--data", str(built.parent)]) == 1
        assert json.loads((built.parent / "world" / "validate.json").read_text())


def describe_pilot() -> None:
    def it_draws_a_seeded_pilot_from_every_family(built: Path) -> None:
        spec_list = [json.loads(line) for line in (built / "specs.jsonl").read_text().splitlines()]
        all_batches = write.batches(spec_list, 1)
        first = write.pilot_batches(all_batches, 18, 5)
        assert first == write.pilot_batches(all_batches, 18, 5)
        families = {b["id"]: b["family"] for b in all_batches}
        assert {"message", "human", "auto"} <= {families[i] for i in first}


def describe_sizes() -> None:
    def it_scales_the_messenger_mix_to_the_exact_message_count() -> None:
        for size in ("1x", "10x"):
            assert sum(archive_round.messenger(size).values()) == COUNTS[size]["message"]
        assert archive_round.messenger("1x") == archive_round.MESSENGER

    def it_names_usage_rows_by_size() -> None:
        assert archive_round.usage_prefix("1x") == "a1-"
        assert archive_round.usage_prefix("10x") == "a10-"

    def it_keeps_a_pair_in_one_fill_call_past_event_9999() -> None:
        plan = small_plan()
        events = [{"id": f"e{n:04d}", "rel": "single", "project": None} for n in range(9990, 10000)]
        events += [
            {"id": "e10000", "rel": "update", "project": None, "side": "a", "pair": "e10001"},
            {"id": "e10001", "rel": "update", "project": None, "side": "b", "pair": "e10000"},
        ]
        order = [e["id"] for chunk in ledger.clusters(events, plan) for e in chunk]
        assert order[-2:] == ["e10000", "e10001"]

    def it_ends_the_value_draw_when_the_value_space_runs_out(tmp_path: Path) -> None:
        raw = tmp_path / "ledger-raw"
        raw.mkdir()
        events = [
            {"id": f"e{n:04d}", "rel": "single", "project": f"p{n % 3}", "date": "2025-05-01", "number": "PCT"}
            for n in range(1, 121)
        ]
        written = [{"id": e["id"], "subject": "доля", "text": "скидка {PCT}", "value": "{PCT}"} for e in events]
        (raw / "fill-01.json").write_text(json.dumps({"events": written}, ensure_ascii=False))
        out, problems = ledger.values(tmp_path, events, 1)
        assert problems == []
        assert len(out) == 120
        for project in ("p0", "p1", "p2"):
            shown = [e["shown"] for e in out if e["project"] == project]
            assert len(set(shown)) == len(shown)


def describe_resume() -> None:
    def it_rewrites_a_batch_marked_done_whose_file_is_empty(tmp_path: Path) -> None:
        (tmp_path / "b0001.json").write_text("")
        (tmp_path / "b0002.json").write_text('{"threads": []}')
        assert not write.readable(tmp_path / "b0001.json")
        assert write.readable(tmp_path / "b0002.json")
        assert not write.readable(tmp_path / "b0003.json")


def describe_key_rules() -> None:
    def _picker(built: Path) -> Any:
        sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "memory-r2"))
        import pick_keys

        return pick_keys.Picker(built, 3)

    def it_rejects_a_cancellation_after_the_plan_took_place(built: Path) -> None:
        p = _picker(built)
        p.ledger |= {
            "m1": {"id": "m1", "family": "calendar", "date": "2026-06-11", "text": "прогон регресса"},
            "n1": {"id": "n1", "family": "message", "date": "2026-02-04", "text": "во вторник играем на дальнем корте"},
            "d1": {
                "id": "d1",
                "family": "message",
                "date": "2026-03-01",
                "text": "сдача макета 20 марта",
                "number": "DATE",
                "shown": "20 марта",
            },
            "l1": {"id": "l1", "family": "human", "date": "2026-01-07", "text": "предложил заменить поддоны"},
        }
        cancel = {"m1": "2026-08-18", "n1": "2026-02-13", "d1": "2026-03-25", "l1": "2026-02-08"}
        late = {plan: p.late_cancel({"pair": plan, "date": when}) for plan, when in cancel.items()}
        assert late == {"m1": True, "n1": True, "d1": True, "l1": False}

    def it_rejects_a_key_the_agent_check_flagged(built: Path) -> None:
        bank = json.loads((built / "keys.json").read_text())
        key = next(k for k in bank if k["type"] != "unanswerable")
        (built / "second-answers").mkdir()
        verdict = {"flag": True, "signature": key["signature"], "key": key["id"]}
        (built / "second-answers" / "x.json").write_text(json.dumps(verdict))
        p = _picker(built)
        cand = {"type": key["type"], "evidence": key["events"], "traps": []}
        assert p.check(cand, set(), set()) == "second answer (agent check)"

    def it_keeps_counts_near_their_draw_past_10x(tmp_path: Path) -> None:
        events = [
            {"id": f"e{n:04d}", "rel": "single", "project": f"p{n % 40}", "date": "2025-05-01", "number": "COUNT"}
            for n in range(1, 801)
        ]
        written = [{"id": e["id"], "subject": "число", "text": "всего {COUNT}", "value": "{COUNT}"} for e in events]
        medians = {}
        for size in ("10x", "100x"):
            (tmp_path / size / "ledger-raw").mkdir(parents=True)
            (tmp_path / size / "ledger-raw" / "fill-01.json").write_text(json.dumps({"events": written}))
            out, _ = ledger.values(tmp_path / size, [dict(e) for e in events], 1)
            medians[size] = sorted(int(e["shown"]) for e in out)[len(out) // 2]
        assert medians["100x"] < 80 < medians["10x"]

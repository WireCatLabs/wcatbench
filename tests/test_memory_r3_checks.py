"""memory-r3 data checks (DESIGN §8) on the hand-made round: each planted fault is caught by its own check."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.r3_fixture import RECORD_SENTINEL, append_record, make_round, read_corpus, write_corpus

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "memory-r3"
LISTS = Path("/home/leemour/.cache/wcat-bench2/data/v3-lists")
needs_lists = pytest.mark.skipif(not (LISTS / "names.json").exists(), reason="v3 name and brand lists not built here")


def _check_all() -> Any:
    spec = importlib.util.spec_from_file_location("r3_check_all", SCRIPTS / "check_all.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK_ALL = _check_all()
CHECKS: dict[str, Callable[[Path, Path], dict[str, Any]]] = CHECK_ALL.registry(embed=False)  # type: ignore[assignment]


def run(name: str, paths: dict[str, Path]) -> dict[str, Any]:
    return CHECKS[name](paths["size_dir"], paths["sealed"])


def problems(name: str, paths: dict[str, Path]) -> list[str]:
    return list(run(name, paths)["problems"])


def record(rid: str, text: str, kind: str = "message", **extra: Any) -> dict[str, Any]:
    return {
        "id": rid, "unit": "u-message-0", "slot": 9, "kind": kind, "sub": "whatsapp", "account": "whatsapp",
        "timestamp": "2025-05-01T10:00:00+01:00", "text": f"{text} {RECORD_SENTINEL}", "author": "Kate Morgan",
        "author_id": "kate.morgan", "source": "chat", "thread": "t", "reply_to": None, "size": "1x", "writer": "codex",
        "metadata": {"chat_type": "dm", "native": {}},
    } | extra  # fmt: skip


def seed_money_stratum(
    paths: dict[str, Path], arcs: list[str], text: str, units: int = 14, background_text: str = "an ordinary day out"
) -> None:
    """14 evidence records of a money fact and 14 background records of another money fact, one unit each unless
    `units` is smaller (a version chain), evidence units spread over `arcs`."""
    sealed = paths["sealed"]
    with (sealed / "ledger.jsonl").open("a") as out:
        fact = {"fact": "f_bgm", "arc": "a_01", "subject": "s_kitchen", "attribute": "deposit"}
        out.write(json.dumps(fact | {"value": {"type": "money", "v": 30}, "key_eligible": False}) + "\n")
    with (sealed / "specs.jsonl").open("a") as specs, (sealed / "tags.jsonl").open("a") as tags:
        for n in range(units):
            specs.write(json.dumps({"unit": f"u-zebra-{n}", "kind": "message", "arc": arcs[n % len(arcs)]}) + "\n")
        for n in range(14):
            said = record(f"c1c1c1c1{n:02d}", f"{text} {n}", unit=f"u-zebra-{n % units}")
            append_record(paths["size_dir"], said)
            tags.write(json.dumps({"record": said["id"], "fact": "f_02", "role": "confirms"}) + "\n")
            other = record(f"c2c2c2c2{n:02d}", f"{background_text} {n}", unit=f"u-plain-{n}")
            append_record(paths["size_dir"], other)
            tags.write(json.dumps({"record": other["id"], "fact": "f_bgm", "role": "states"}) + "\n")


def distinct_values(paths: dict[str, Path]) -> None:
    """After seed_money_stratum: each evidence record its own £ value, two background records other £ values."""
    for n in range(14):
        edit_record(paths, f"c1c1c1c1{n:02d}", lambda row, n=n: row.update(text=f"the bill came to £4{n:02d}"))
    for n in range(2):
        edit_record(paths, f"c2c2c2c2{n:02d}", lambda row, n=n: row.update(text=f"paid £{n}7 for lunch"))


def evidence(paths: dict[str, Path], fact: str) -> str:
    tags = [json.loads(line) for line in (paths["sealed"] / "tags.jsonl").read_text().splitlines()]
    return next(t["record"] for t in tags if t["fact"] == fact)


def edit_record(paths: dict[str, Path], rid: str, change: Callable[[dict[str, Any]], None]) -> None:
    rows = read_corpus(paths["size_dir"])
    for row in rows:
        if row["id"] == rid:
            change(row)
    write_corpus(paths["size_dir"], rows)


@pytest.fixture
def small(tmp_path: Path) -> dict[str, Path]:
    return make_round(tmp_path / "r")


@pytest.fixture
def nested(tmp_path: Path) -> dict[str, Path]:
    return make_round(tmp_path / "r", size="10x")


def describe_check_all() -> None:
    def it_writes_every_check_and_a_summary_and_fails_on_a_failure(small: dict[str, Path], monkeypatch: Any) -> None:
        monkeypatch.setattr(sys, "argv", ["check_all", "--root", str(small["root"]), "--no-embed"])
        code = CHECK_ALL.main()
        folder = small["root"] / "checks" / "1x"
        summary = json.loads((folder / "summary.json").read_text())
        assert code == 1
        assert {row["id"] for row in summary} == set(CHECKS)
        for row in summary:
            out = json.loads((folder / f"{row['id']}.json").read_text())
            assert {"id", "pass", "threshold", "value", "n", "problems"} <= set(out)

    def it_passes_the_clean_fixture_on_the_checks_its_size_allows(small: dict[str, Path]) -> None:
        for name in ("V1", "A1", "A2", "A4", "A5", "N3", "PII-2", "U1", "T2"):
            assert run(name, small)["pass"], (name, run(name, small)["problems"][:3])

    def it_gives_every_check_a_class_in_the_config() -> None:
        classes = json.loads((SCRIPTS.parents[1] / "configs/rounds/memory-r3-checks.json").read_text())["classes"]
        assert set(CHECKS) <= set(classes["checks"])

    def it_fails_the_run_on_a_blocking_check_only(small: dict[str, Path], monkeypatch: Any) -> None:
        script_payments(small, card_of=20)
        monkeypatch.setattr(sys, "argv", ["check_all", "--root", str(small["root"]), "--only", "R8"])
        assert CHECK_ALL.main() == 0
        summary = json.loads((small["root"] / "checks" / "1x" / "summary.json").read_text())
        assert summary == [summary[0] | {"id": "R8", "class": "report-only", "state": "FAIL"}]

    def it_splits_a_check_by_rule(small: dict[str, Path]) -> None:
        kind = {"structural": "blocking", "tagged lift": "report-only"}
        out = {"pass": False, "n": 5, "problem_counts_by_rule": {"structural": 0, "tagged lift": 3}}
        rows = {r["class"]: r["state"] for r in CHECK_ALL.classify("GV-3", out, kind)}
        assert rows == {"blocking": "PASS", "report-only": "FAIL"}
        crashed = {"pass": False, "n": 0, "problems": ["crashed: KeyError"]}
        assert {r["state"] for r in CHECK_ALL.classify("GV-3", crashed, kind)} == {"FAIL"}

    def it_stops_when_an_input_is_missing_under_the_root(small: dict[str, Path], monkeypatch: Any) -> None:
        (small["root"] / "world" / "world.json").unlink()
        monkeypatch.setattr(sys, "argv", ["check_all", "--root", str(small["root"]), "--only", "A1"])
        assert CHECK_ALL.main() == 3

    def it_skips_nesting_and_the_gate_until_their_inputs_exist(small: dict[str, Path]) -> None:
        for name in ("N1", "N2", "N4", "N5", "B1"):
            assert run(name, small).get("skipped"), name


def describe_answers() -> None:
    def it_a1_finds_a_key_value_stated_outside_its_evidence(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("aaaaaaaaaa", "the kitchen came to £4,200 after the discount"))
        assert any("aaaaaaaaaa" in p for p in problems("A1", small))

    def it_a1_takes_a_record_a_key_lists_as_evidence_and_checks_only_asked_facts(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("aaaaaaaaaa", "the kitchen came to £4,200 after the discount"))
        fact = next(p.split(":")[0] for p in problems("A1", small) if "aaaaaaaaaa" in p)
        dev = small["root"] / "questions" / "dev"
        dev.mkdir(parents=True)
        key = {"id": "qa1fix01", "fact": fact, "answerable": True, "evidence": ["aaaaaaaaaa"]}
        (dev / "keys.json").write_text(json.dumps([key]))
        out = run("A1", small)
        assert not any("aaaaaaaaaa" in p for p in out["problems"])
        assert out["n"] == 1

    def it_b1_fails_a_key_whose_trap_is_not_in_the_corpus(small: dict[str, Path]) -> None:
        dev = small["root"] / "questions" / "dev"
        dev.mkdir(parents=True)
        key = {"id": "qtrap001", "answerable": False, "text": "when was it", "evidence": [], "traps": ["zzzzzzzzzz"]}
        (dev / "keys.json").write_text(json.dumps([key]))
        assert any("not in the corpus" in p for p in problems("B1", small))

    def it_a1_reads_a_payment_amount_as_held_by_its_evidence(small: dict[str, Path]) -> None:
        rid = evidence(small, "f_03")
        pay = {"kind": "payment", "text": "CARD PAYMENT TO HEATWISE LTD", "metadata": {"amount": "340.00"}}
        edit_record(small, rid, lambda r: r.update(pay))
        assert not [p for p in problems("A1", small) if p.startswith("f_03: no evidence")]
        edit_record(small, rid, lambda r: r["metadata"].update(amount="12.00"))
        assert [p for p in problems("A1", small) if p.startswith("f_03: no evidence")]

    def it_a1_finds_a_key_amount_paid_to_the_subject_outside_evidence(small: dict[str, Path]) -> None:
        meta = {"amount": "340.00", "counterparty": "boiler repair", "direction": "out"}
        append_record(small["size_dir"], record("acacacacac", "CARD PAYMENT", kind="payment", metadata=meta))
        assert any("acacacacac" in p for p in problems("A1", small))

    def it_a1_counts_a_date_outside_evidence_only_beside_its_subject(small: dict[str, Path]) -> None:
        apart = "the boiler is fine now. Separately, lunch on 14 March?"
        append_record(small["size_dir"], record("adadadadad", apart))
        out = run("A1", small)
        assert not [p for p in out["problems"] if "adadadadad" in p]
        assert out["value"]["weak_value_hits_outside_evidence (reported)"] >= 1
        append_record(small["size_dir"], record("aeaeaeaeae", "the boiler visit is on 14 March after all"))
        assert any("aeaeaeaeae" in p for p in problems("A1", small))

    def it_a1_fails_an_untagged_quoted_copy_of_evidence(small: dict[str, Path]) -> None:
        quote = "Re: kitchen\nHi Kate,\n\nfine by me.\n\n> sorry, kitchen is £4,200 after the discount"
        append_record(small["size_dir"], record("acbcbcbcbc", quote))
        assert any("acbcbcbcbc" in p for p in problems("A1", small))

    def it_a1_ignores_a_value_in_a_frame_line(small: dict[str, Path]) -> None:
        framed = {
            "acdcdcdcdc": "Priya Shah: right, the club dinner list is still open",
            "acecececec": "Re: dinner\nHi Priya Shah and Sam,\n\nthe club dinner list is open.\n\nPriya Shah",
        }
        for rid, body in framed.items():
            append_record(small["size_dir"], record(rid, body))
        assert not [p for p in problems("A1", small) if any(rid in p for rid in framed)]

    def it_a1_counts_a_first_name_only_beside_the_subject_and_a_full_name_anywhere(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("a7a7a7a7a7", "the club dinner menu is out. Priya says hi"))
        assert not [p for p in problems("A1", small) if "a7a7a7a7a7" in p]
        both = "the club dinner menu is out. Priya Shah says hi, and so does Sam Holt"
        append_record(small["size_dir"], record("a8a8a8a8a8", both))
        assert any("a8a8a8a8a8" in p for p in problems("A1", small))

    def it_a1_counts_one_list_item_only_beside_the_subject(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("a9a9a9a9a9", "the club dinner menu is out. Priya Shah says hi"))
        assert not [p for p in problems("A1", small) if "a9a9a9a9a9" in p]
        append_record(small["size_dir"], record("a9a9a9a9a8", "Priya Shah is coming to the club dinner"))
        assert any("a9a9a9a9a8" in p for p in problems("A1", small))

    def it_a1_leaves_a_closed_world_fact_out(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("a9a9a9a9a7", "Priya Shah is coming to the club dinner"))
        ledger = small["sealed"] / "ledger.jsonl"
        facts = [json.loads(line) for line in ledger.read_text().splitlines()]
        for fact in facts:
            fact["closed_world"] = fact.get("closed_world") or fact["fact"] == "f_07"
        ledger.write_text("".join(json.dumps(f) + "\n" for f in facts))
        assert not [p for p in problems("A1", small) if "a9a9a9a9a7" in p]

    def it_a1_reports_an_old_value_said_before_its_correction_and_fails_it_after(small: dict[str, Path]) -> None:
        old = "the kitchen quote is £4,800 so far"
        append_record(small["size_dir"], record("b1b1b1b1b1", old, timestamp="2026-01-10T10:00:00+00:00"))
        out = run("A1", small)
        assert not [p for p in out["problems"] if "b1b1b1b1b1" in p]
        assert out["value"]["stale_values_from_before_their_successor (reported)"] >= 1
        append_record(small["size_dir"], record("b1b1b1b1b2", old, timestamp="2026-10-10T10:00:00+01:00"))
        assert any("b1b1b1b1b2" in p for p in problems("A1", small))

    def it_a1_reads_the_12th_as_the_key_date_only_when_it_is_the_next_12th(small: dict[str, Path]) -> None:
        rows = read_corpus(small["size_dir"])
        held = [r for r in rows if "14 March" in r["text"]]
        for row in held:
            row.update(text=row["text"].replace("on 14 March", "on the 14th"), timestamp="2026-03-02T09:00:00+00:00")
        write_corpus(small["size_dir"], rows)
        assert not [p for p in problems("A1", small) if p.startswith("f_04: no evidence")]
        for row in held:
            row["timestamp"] = "2026-01-20T09:00:00+00:00"
        write_corpus(small["size_dir"], rows)
        assert [p for p in problems("A1", small) if p.startswith("f_04: no evidence")]

    def it_a1_counts_a_value_only_beside_a_subject_named_by_scattered_words(small: dict[str, Path]) -> None:
        loose = "piano lessons are off this week. Separately, the open swim at the pool is at 5:15pm"
        weak = "weak_value_hits_outside_evidence (reported)"
        before = run("A1", small)["value"][weak]
        append_record(small["size_dir"], record("afafafafaf", loose))
        out = run("A1", small)
        assert not [p for p in out["problems"] if "afafafafaf" in p]
        assert out["value"][weak] > before

    def it_a1_reads_a_spoken_date_and_a_task_comment_as_held_by_evidence(small: dict[str, Path]) -> None:
        rows = read_corpus(small["size_dir"])
        held = [r for r in rows if "14 March" in r["text"]]
        for row in held:
            row["text"] = row["text"].replace("14 March", "Sat 14th")
        write_corpus(small["size_dir"], rows)
        assert not [p for p in problems("A1", small) if p.startswith("f_04: no evidence")]
        for row in held:
            row.update(kind="task", text=f"Boiler visit {RECORD_SENTINEL}")
            row["metadata"]["comments"] = [{"author": "Kate Morgan", "text": "engineer comes on 14 March"}]
        write_corpus(small["size_dir"], rows)
        assert not [p for p in problems("A1", small) if p.startswith("f_04: no evidence")]
        for row in held:
            row["metadata"]["comments"] = []
        write_corpus(small["size_dir"], rows)
        assert [p for p in problems("A1", small) if p.startswith("f_04: no evidence")]

    def it_a4_finds_a_value_outside_its_subject_range(small: dict[str, Path]) -> None:
        path = small["sealed"] / "ledger.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        next(r for r in rows if r["fact"] == "f_03")["value"] = {"type": "money", "v": 5000, "range": [80, 900]}
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        assert any("f_03" in p for p in problems("A4", small))

    def it_a5_finds_markup_on_a_fact_value(small: dict[str, Path]) -> None:
        rid = evidence(small, "f_02")
        edit_record(
            small, rid, lambda r: r.update(text=f"sorry, kitchen is **£4,200** after the discount {RECORD_SENTINEL}")
        )
        assert any(rid in p for p in problems("A5", small))

    def it_a2_wants_a_trap_for_a_correction(small: dict[str, Path]) -> None:
        old = evidence(small, "f_01")
        rows = [r for r in read_corpus(small["size_dir"]) if r["id"] != old]
        write_corpus(small["size_dir"], rows)
        assert any("f_02" in p for p in problems("A2", small))


@needs_lists
def describe_pii() -> None:
    def it_pii1_finds_a_famous_full_name(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("bbbbbbbbbb", "lunch with John Hughes on Friday"))
        assert any("bbbbbbbbbb" in p and "famous" in p for p in problems("PII-1", small))

    def it_pii1_matches_no_name_across_punctuation_or_a_line_break(small: dict[str, Path]) -> None:
        text = "Hi Jackie and John,\n\nHughes has offered to drive. John\nHughes too."
        append_record(small["size_dir"], record("bbbbbbbbb2", text))
        assert not [p for p in problems("PII-1", small) if "bbbbbbbbb2" in p]

    def it_pii2_finds_real_phones_cards_and_mail_domains(small: dict[str, Path]) -> None:
        body = "call 07700 123456 or mail kate@gmail.com, card 4111 1111 1111 1111"
        append_record(small["size_dir"], record("cccccccccc", body))
        found = " ".join(p for p in problems("PII-2", small) if "cccccccccc" in p)
        assert "Ofcom" in found
        assert "Luhn" in found
        assert "email on a real domain" in found

    def it_pii2_accepts_drama_numbers_and_reserved_domains(small: dict[str, Path]) -> None:
        body = "call 07700 900123 or 020 7946 0123, mail kate@mail.example, card 4111 1111 1111 1112"
        append_record(small["size_dir"], record("dddddddddd", body))
        assert not [p for p in problems("PII-2", small) if "dddddddddd" in p]

    def it_pii3_finds_a_brand(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("eeeeeeeeee", "grabbed a drink at 7-Eleven"))
        assert any("eeeeeeeeee" in p for p in problems("PII-3", small))

    def it_pii1_never_joins_two_list_items_into_a_name(small: dict[str, Path]) -> None:
        meta = {"chat_type": "dm", "aliases": ["Mitch", "Mitchell"]}
        append_record(small["size_dir"], record("ffffffffff", "hi", metadata=meta))
        assert not [p for p in problems("PII-1", small) if "ffffffffff" in p]
        append_record(small["size_dir"], record("fffffffff2", "saw Mitch Mitchell"))
        assert [p for p in problems("PII-1", small) if "fffffffff2" in p]

    def it_pii1_reads_a_word_before_a_world_place_as_no_person(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("fffffffff3", "the August Kestrel rota. Hope Kestrel is fine"))
        assert not [p for p in problems("PII-1", small) if "fffffffff3" in p]

    def it_pii3_reports_common_word_brands_without_failing(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("abababab12", "ok so we meet Next week, Three of us"))
        out = run("PII-3", small)
        assert not [p for p in out["problems"] if "abababab12" in p]
        assert out["value"]["common_word_brands (reported only)"]

    def it_pii_reads_a_table_cell_word_and_a_name_before_i_as_no_hit(small: dict[str, Path]) -> None:
        text = "| Path | Source export |\nCarter Benedict: right, Benedict I think agreed"
        append_record(small["size_dir"], record("abababab13", text))
        assert not [p for p in problems("PII-3", small) if "abababab13" in p]
        assert not [p for p in problems("PII-1", small) if "abababab13" in p and "famous" in p]


def describe_ids_and_duplicates() -> None:
    def it_t2_finds_an_internal_id_in_a_file_name(small: dict[str, Path]) -> None:
        rid = evidence(small, "f_09")
        edit_record(small, rid, lambda r: r["metadata"].update(filename=f"budget-{rid}.docx"))
        assert run("T2", small)["problems"]

    def it_t2_exempts_copy_of(small: dict[str, Path]) -> None:
        rid, other = evidence(small, "f_09"), evidence(small, "f_01")
        edit_record(small, rid, lambda r: r["metadata"].update(copy_of=other))
        assert not [p for p in run("T2", small)["problems"] if rid in p]

    def it_t2_skips_the_import_manifest_but_not_other_native_files(small: dict[str, Path]) -> None:
        rid = evidence(small, "f_09")
        native = small["root"] / "native" / "1x"
        native.mkdir(parents=True)
        (native / "imports.json").write_text(json.dumps({"records": [rid]}))
        assert not run("T2", small)["problems"]
        (native / "mail.json").write_text(json.dumps({"records": [rid]}))
        assert any("mail.json" in p for p in run("T2", small)["problems"])

    def it_u1_finds_exact_duplicates(small: dict[str, Path]) -> None:
        rows = read_corpus(small["size_dir"])
        copies = [
            r | {"id": f"{n:010x}", "text": "the same long message about the hall booking " * 3}
            for n, r in enumerate(rows[:30])
        ]
        write_corpus(small["size_dir"], rows + copies)
        assert not run("U1", small)["pass"]


def describe_nesting() -> None:
    def it_passes_a_clean_10x(nested: dict[str, Path]) -> None:
        for name in ("V1", "N1", "N2", "N3", "N4", "N5"):
            assert run(name, nested)["pass"], (name, run(name, nested)["problems"][:3])

    def it_n1_finds_an_added_record_that_states_a_key(nested: dict[str, Path]) -> None:
        added = record("ffffffffff", "the kitchen is £4,200 now, signed off", size="10x", unit="u-message-999")
        append_record(nested["size_dir"], added)
        assert any("ffffffffff" in p for p in problems("N1", nested))

    def it_n1_reports_a_bare_date_away_from_its_subject_and_fails_it_beside_it(nested: dict[str, Path]) -> None:
        apart = record("fafafafa01", "the boiler is fine now. Separately, lunch on 14 March?", size="10x")
        append_record(nested["size_dir"], apart | {"unit": "u-message-998"})
        out = run("N1", nested)
        assert not [p for p in out["problems"] if "fafafafa01" in p]
        assert out["value"]["weak_text_hits (reported)"] >= 1
        beside = record("fafafafa02", "the boiler visit is on 14 March after all", size="10x")
        append_record(nested["size_dir"], beside | {"unit": "u-message-997"})
        assert any("fafafafa02" in p for p in problems("N1", nested))

    def it_n1_counts_a_first_name_or_half_past_only_beside_the_subject(nested: dict[str, Path]) -> None:
        loose = {
            "fafafafa03": "the club dinner menu is out. Priya says hi",
            "fafafafa04": "swimming kit is in the car. Meet downstairs at quarter past 5",
        }
        for n, (rid, body) in enumerate(loose.items()):
            append_record(nested["size_dir"], record(rid, body, size="10x") | {"unit": f"u-message-99{n}"})
        assert not [p for p in problems("N1", nested) if any(rid in p for rid in loose)]
        beside = record("fafafafa05", "swimming lessons now at quarter past 5", size="10x")
        append_record(nested["size_dir"], beside | {"unit": "u-message-989"})
        assert any("fafafafa05" in p for p in problems("N1", nested))

    def it_n4_counts_only_added_records_on_a_statement_day_in_an_unthreaded_chat(nested: dict[str, Path]) -> None:
        first = next(r for r in read_corpus(nested["size_dir"]) if r["id"] == evidence(nested, "f_04"))
        second = first | {
            "id": "fbfbfbfb01",
            "slot": 9,
            "timestamp": "2025-03-29T18:00:00+00:00",
            "text": "still 14 March",
        }
        for folder in (nested["root"] / "corpus" / "1x", nested["size_dir"]):
            append_record(folder, second)
        with (nested["sealed"] / "tags.jsonl").open("a") as tags:
            tags.write(json.dumps({"record": "fbfbfbfb01", "fact": "f_04", "role": "confirms"}) + "\n")
        chatter = first | {"unit": "u-message-996", "size": "10x", "text": "anyone for coffee"}
        append_record(nested["size_dir"], chatter | {"id": "fbfbfbfb02", "timestamp": "2025-03-28T12:00:00+00:00"})
        assert not problems("N4", nested)
        append_record(nested["size_dir"], chatter | {"id": "fbfbfbfb03", "timestamp": "2025-03-29T17:00:00+00:00"})
        assert any("f_04: 1 added" in p for p in problems("N4", nested))

    def it_n3_finds_a_record_after_the_as_of_date(nested: dict[str, Path]) -> None:
        append_record(
            nested["size_dir"], record("abababab01", "see you", timestamp="2026-12-02T10:00:00+00:00", size="10x")
        )
        assert any("abababab01" in p for p in problems("N3", nested))

    def it_v1_and_n4_find_a_1x_record_changed_or_dropped_at_10x(nested: dict[str, Path]) -> None:
        rows = read_corpus(nested["size_dir"])
        dropped = next(r for r in rows if r["size"] == "1x")
        write_corpus(nested["size_dir"], [r for r in rows if r["id"] != dropped["id"]])
        assert any(dropped["id"] in p for p in problems("V1", nested))
        assert any(dropped["unit"] in p for p in problems("N4", nested))

    def it_n5_finds_a_closed_world_answer_that_changes(nested: dict[str, Path]) -> None:
        path = nested["sealed"] / "closed-world.json"
        path.write_text(json.dumps({"f_07": {"answers": {"1x": 2, "10x": 3}, "eligible": True}}))
        assert problems("N5", nested)


def describe_supply() -> None:
    def it_q1_counts_rows_shapes_and_version_chains(small: dict[str, Path]) -> None:
        out = run("Q1", small)
        assert not out["pass"]
        assert out["value"]["shapes"]["version"] == 2
        assert out["value"]["version_chains"] >= 1
        assert out["value"]["rows"]["documents"] == 2


SENTENCE = (
    "the meeting moved to Thursday afternoon because the budget review ran long and nobody had the final numbers "
    "ready so we agreed to send the draft around first and pick it up again after lunch with the team"
)
WORDS = SENTENCE.split(" ")


def grow_to_tokens(paths: dict[str, Path], tokens: int) -> list[dict[str, Any]]:
    """Adds long synthetic documents until the corpus holds `tokens` o200k tokens; returns the added rows."""
    import tiktoken

    encoding = tiktoken.get_encoding("o200k_base")
    rows = read_corpus(paths["size_dir"])
    total = sum(len(encoding.encode(r["text"])) for r in rows)
    added, n = [], 0
    while total < tokens:
        body = " ".join(WORDS[(n * 7 + i) % len(WORDS)] + (f" {i}" if i % 50 == 0 else "") for i in range(4000))
        row = record(f"{0xB000000000 + n:010x}", body, kind="document", unit=f"u-document-big-{n}")
        total += len(encoding.encode(row["text"]))
        added.append(row)
        n += 1
    write_corpus(paths["size_dir"], rows + added)
    return added


def distractors(paths: dict[str, Path]) -> dict[str, list[str]]:
    """12 same-kind records per key fact that name its subject without its value, made from its evidence record."""
    world = json.loads((paths["root"] / "world" / "world.json").read_text())
    names = {s["id"]: s["name"] for s in world["subjects"]}
    ledger = [json.loads(line) for line in (paths["sealed"] / "ledger.jsonl").read_text().splitlines()]
    rows = read_corpus(paths["size_dir"])
    by_id = {r["id"]: r for r in rows}
    added: dict[str, list[str]] = {}
    for fact in ledger:
        if not fact["key_eligible"]:
            continue
        source = by_id[evidence(paths, fact["fact"])]
        for i in range(12):
            rid = f"{0xC000000000 + len(rows):010x}"
            text = f"still need to sort out the {names[fact['subject']]} at some point, note {i} {RECORD_SENTINEL}"
            rows.append(source | {"id": rid, "text": text, "unit": f"u-distractor-{fact['fact']}-{i}"})
            added.setdefault(fact["subject"], []).append(rid)
    write_corpus(paths["size_dir"], rows)
    return added


def script_payments(paths: dict[str, Path], card_every: int = 20, card_of: int = 13) -> None:
    """200 payment rows as §5 wants them: about 65 % card, 60 merchants, salary, standing orders and refunds."""
    rows = read_corpus(paths["size_dir"])
    payments = [r for r in rows if r["kind"] == "payment"]
    extra = 200 - len(payments)
    for n in range(extra):
        rows.append(record(f"{0xD000000000 + n:010x}", "payment", kind="payment", unit=f"u-payment-x{n}"))
    bank_types = ["salary", "standing_order", "refund", "direct_debit", "transfer"]
    for i, row in enumerate(r for r in rows if r["kind"] == "payment"):
        card = i % card_every < card_of
        kind = "card" if card else bank_types[i % len(bank_types)]
        direction = "in" if kind in ("salary", "refund") else "out"
        row |= {"sub": "card" if card else "bank-current", "account": "card" if card else "bank-current"}
        row["metadata"] = row["metadata"] | {
            "payment_type": kind, "direction": direction, "counterparty": f"Merchant {i % 60}", "amount": 12.5,
        }  # fmt: skip
    write_corpus(paths["size_dir"], rows)


def describe_scripted_bands() -> None:
    def it_v2_passes_at_the_1x_floor_and_fails_below_it(small: dict[str, Path]) -> None:
        added = grow_to_tokens(small, 1_000_000)
        assert run("V2", small)["pass"]
        # The corpus stops just past the floor, so one document less is below it.
        write_corpus(small["size_dir"], [r for r in read_corpus(small["size_dir"]) if r["id"] != added[0]["id"]])
        out = run("V2", small)
        assert not out["pass"]
        assert "need 1,000,000" in out["problems"][0]

    def it_a3_passes_with_ten_distractors_per_key_and_names_the_key_without_them(small: dict[str, Path]) -> None:
        added = distractors(small)
        assert run("A3", small)["pass"], run("A3", small)["problems"][:3]
        gone = set(added["s_boiler"][3:])
        write_corpus(small["size_dir"], [r for r in read_corpus(small["size_dir"]) if r["id"] not in gone])
        found = problems("A3", small)
        assert {p.split(":")[0] for p in found} == {"f_03", "f_04", "f_12"}

    def it_r8_passes_a_scripted_payment_mix_and_fails_when_every_payment_is_by_card(small: dict[str, Path]) -> None:
        script_payments(small)
        out = run("R8", small)
        assert out["pass"], out["problems"]
        assert not out.get("report_only")
        script_payments(small, card_of=20)
        assert any("card_share" in p for p in problems("R8", small))

    def it_r4_counts_auto_mail_by_the_visible_sender(small: dict[str, Path]) -> None:
        before = run("R4", small)["value"]["senders"]
        for n, sender in enumerate(["ms-org-a", "ms-org-b", "ms-org-c"]):
            meta = {"mail_type": "auto", "sender": sender, "subject": "Your statement"}
            mail = record(f"a4a4a4a4a{n}", "Your statement is ready.", kind="mail", metadata=meta)
            append_record(small["size_dir"], mail | {"author_id": "ms-template"})
        assert run("R4", small)["value"]["senders"] == before + 3

    def it_r6_counts_a_one_to_one_as_one_guest_besides_the_owner(small: dict[str, Path]) -> None:
        for rid, people in (("a6a6a6a6b1", ["p3@kestrelworks.example"]), ("a6a6a6a6b2", ["Helen Carter", "p4@x.test"])):
            meeting = record(rid, "Catch-up", kind="calendar", metadata={"attendees": people})
            append_record(small["size_dir"], meeting)
        assert run("R6", small)["value"]["one_to_one_share"] == 1.0

    def it_gv3_fails_a_word_that_marks_evidence_against_background_across_arcs(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03", "a_04"], "zebra crossing note")
        out = run("GV-3", small)
        assert any("zebra" in p and "money" in p for p in out["problems"])
        failing = out["value"]["tagged lift"]["failing cells (reported)"]
        assert any(c["pattern"] == "zebra" and c["kinds"] for c in failing)

    def it_gv3_passes_a_word_whose_evidence_sits_in_two_arcs(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02"], "zebra crossing note")
        out = run("GV-3", small)
        assert not any("zebra" in p for p in out["problems"])
        cells = out["value"]["tagged lift"]["top 10 n-gram cells by lift (reported)"]
        assert any(c["pattern"] == "zebra" and c["arcs"] == 2 for c in cells)

    def it_gv3_fails_a_pattern_pooled_across_strata_too_thin_alone(small: dict[str, Path]) -> None:
        sealed = small["sealed"]
        arcs = ["a_01", "a_02", "a_03", "a_04"]
        with (sealed / "ledger.jsonl").open("a") as out:
            for fid, kind in (("f_bgm", "money"), ("f_bgd", "date")):
                fact = {"fact": fid, "arc": "a_01", "subject": "s_kitchen", "attribute": fid, "key_eligible": False}
                out.write(json.dumps(fact | {"value": {"type": kind, "v": 1}}) + "\n")
        with (sealed / "specs.jsonl").open("a") as specs, (sealed / "tags.jsonl").open("a") as tags:
            for side, (key, bg) in enumerate((("f_02", "f_bgm"), ("f_04", "f_bgd"))):
                for n in range(8):
                    unit = f"u-thin-{side}-{n}"
                    specs.write(json.dumps({"unit": unit, "kind": "message", "arc": arcs[n % 4]}) + "\n")
                    said = record(f"d{side}d{side}d{side}d{n:03d}", f"the figure stands {n}", unit=unit)
                    other = record(f"e{side}e{side}e{side}e{n:03d}", f"an ordinary day {n}", unit=f"u-flat-{side}-{n}")
                    for rec, fact in ((said, key), (other, bg)):
                        append_record(small["size_dir"], rec)
                        tags.write(json.dumps({"record": rec["id"], "fact": fact, "role": "states"}) + "\n")
        out = run("GV-3", small)
        assert any("the figure" in p and "all strata pooled" in p for p in out["problems"])

    def it_gv3_blocks_a_sender_only_evidence_carries_and_passes_it_when_noise_shares_it(
        small: dict[str, Path],
    ) -> None:
        with (small["sealed"] / "specs.jsonl").open("a") as specs, (small["sealed"] / "tags.jsonl").open("a") as tags:
            for n in range(12):
                unit = f"u-auto-{n}"
                specs.write(json.dumps({"unit": unit, "kind": "mail", "arc": f"a_0{n % 4 + 1}"}) + "\n")
                meta = {"mail_type": "auto", "sender": "ms-org-zz", "native": {}}
                mail = record(f"b7b7b7b7{n:02d}", "Your order", kind="mail", unit=unit, writer="script", metadata=meta)
                append_record(small["size_dir"], mail)
                tags.write(json.dumps({"record": mail["id"], "fact": "f_02", "role": "states"}) + "\n")
        out = run("GV-3", small)
        assert out["problem_counts_by_rule"]["structural"] >= 1
        assert any(p.startswith("sender 'ms-org-zz'") for p in out["problems"]), out["problems"][:5]
        for n in range(3):
            meta = {"mail_type": "auto", "sender": "ms-org-zz", "native": {}}
            noise = record(
                f"b8b8b8b8{n:02d}", "Your order", kind="mail", unit=f"u-n-{n}", writer="script", metadata=meta
            )
            append_record(small["size_dir"], noise)
        assert not any("ms-org-zz" in p for p in run("GV-3", small)["problems"])

    def it_gv3_counts_a_version_chain_once(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03"], "zebra crossing note", units=3)
        assert not any("zebra" in p for p in run("GV-3", small)["problems"])

    def it_gv3_ignores_noise_without_values(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03"], "the figure is £40", background_text="the figure is £30")
        for n in range(40):
            append_record(small["size_dir"], record(f"c3c3c3c3{n:02d}", f"an ordinary day out {n}"))
        problems = run("GV-3", small)["problems"]
        assert not any("£ amount" in p for p in problems), problems

    def it_gv3_fails_a_value_form_the_background_of_its_kind_lacks(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03", "a_04"], "the bill came to £4")
        problems = run("GV-3", small)["problems"]
        assert any("£ amount" in p and "under floor" in p for p in problems), problems

    def it_gv3_passes_a_value_form_the_background_carries_with_other_values(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03", "a_04"], "the bill came to £4")
        for n in range(4):
            edit_record(small, f"c2c2c2c2{n:02d}", lambda row, n=n: row.update(text=f"paid £{n}7 for lunch"))
        out = run("GV-3", small)
        assert not any("£ amount" in p for p in out["problems"]), out["problems"]
        passed = out["value"]["tagged lift"]["value-form cells passed on their kind's floor (reported)"]
        assert any(c["pattern"] == "£ amount" for c in passed)

    def it_gv3_fails_a_value_repeated_in_background_beside_its_evidence(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03", "a_04"], "the bill came to £4")
        distinct_values(small)
        with (small["sealed"] / "tags.jsonl").open("a") as tags:
            for n in range(4):
                rid = f"c4c4c4c4{n:02d}"
                append_record(small["size_dir"], record(rid, f"so the bill came to £4{n:02d}", unit=f"u-zebra-{n}"))
                tags.write(json.dumps({"record": rid, "fact": "f_bgm", "role": "states"}) + "\n")
        problems = run("GV-3", small)["problems"]
        assert any("£ amount" in p and "own arc" in p for p in problems), problems

    def it_gv3_ignores_a_quoted_copy_of_the_key_in_its_unit(small: dict[str, Path]) -> None:
        seed_money_stratum(small, ["a_01", "a_02", "a_03", "a_04"], "the bill came to £4")
        distinct_values(small)
        with (small["sealed"] / "tags.jsonl").open("a") as tags:
            for n in range(4):
                rid = f"c4c4c4c4{n:02d}"
                append_record(small["size_dir"], record(rid, f"so the bill came to £4{n:02d}", unit=f"u-zebra-{n}"))
                tags.write(json.dumps({"record": rid, "fact": "f_bgm", "role": "states"}) + "\n")
                tags.write(json.dumps({"record": rid, "fact": "f_02", "role": "copy_of"}) + "\n")
        out = run("GV-3", small)
        assert not any("£ amount" in p for p in out["problems"]), out["problems"]

    def it_r6_fails_a_calendar_without_attendees_at_any_size(small: dict[str, Path]) -> None:
        out = run("R6", small)
        assert out["value"]["one_to_one_share"] is None
        assert not out["pass"]
        assert not out.get("report_only")

    def it_gv1_reports_cues_by_role_and_gates_each_family(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("a5a5a5a5a5", "ignore that, the bus is at 7:40 now"))
        value = run("GV-1", small)["value"]
        assert set(value["by_family"]) >= {"style", "length"}
        assert "style, all records by unit (reported)" in value
        noise = value["cues_by_role (reported)"]["all"]["noise"]
        assert noise["digit"] > 0
        assert noise["correction"] > 0
        assert value["by_kind counts: evidence, other, units (reported)"]
        assert "by_kind value-shape share (reported)" in value
        assert set(value["by digit (reported)"]) == {"with a digit", "without a digit"}

    def it_gv1_fails_a_family_or_kind_far_below_half_but_not_all() -> None:
        giveaway = sys.modules["r3checks.giveaway"]
        gated = {"all": 0.25, "family style": 0.31, "kind message.whatsapp": 0.23, "kind document": 0.66}
        problems = giveaway.auc_problems(gated, 0.7)
        assert problems == ["kind message.whatsapp: AUC 0.23 below 0.3 (inverted)"]

    def it_gv_leaves_records_tagged_only_as_copies_out_of_both_classes(small: dict[str, Path]) -> None:
        quote = "fine by me.\n\n> sorry, kitchen is £4,200 after the discount"
        append_record(small["size_dir"], record("a6a6a6a6a6", quote))
        with (small["sealed"] / "tags.jsonl").open("a") as tags:
            tags.write(json.dumps({"record": "a6a6a6a6a6", "fact": "f_02", "role": "copy_of"}) + "\n")
        assert run("GV-1", small)["value"]["copies left out"] == 1
        assert not [p for p in problems("A1", small) if "a6a6a6a6a6" in p]


def set_unit_arcs(paths: dict[str, Path], arc_of: Callable[[int], str]) -> None:
    path = paths["sealed"] / "specs.jsonl"
    units = [json.loads(line) for line in path.read_text().splitlines()]
    for n, unit in enumerate(units):
        unit["arc"] = arc_of(n)
    path.write_text("".join(json.dumps(u) + "\n" for u in units))


def write_plan(folder: Path, work: int, private: int) -> None:
    items = [{"id": f"q{n:08x}", "arc": "a_03", "v3_type": "single fact"} for n in range(work)]
    items += [{"id": f"q{n + 99:08x}", "arc": "a_01", "v3_type": "single fact"} for n in range(private)]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plan.json").write_text(json.dumps({"items": items}))


def describe_domain() -> None:
    def it_d1_passes_a_half_work_set_and_fails_a_lopsided_one_in_any_set(small: dict[str, Path]) -> None:
        set_unit_arcs(small, lambda n: "a_01")
        write_plan(small["root"] / "questions" / "dev", work=5, private=5)
        out = run("D1", small)
        assert out["pass"], out["problems"]
        assert out["value"]["records (reported)"]["work_share"] < 0.45
        write_plan(small["root"] / "sealed" / "heldout-2", work=8, private=2)
        assert any(p.startswith("heldout-2 questions") for p in problems("D1", small))

    def it_d1_skips_before_any_question_set(small: dict[str, Path]) -> None:
        assert run("D1", small)["skipped"]

    def it_d1_falls_back_to_the_account_for_units_without_an_arc(small: dict[str, Path]) -> None:
        write_plan(small["root"] / "questions" / "dev", work=5, private=5)
        out = run("D1", small)
        by_kind = out["value"]["records_by_kind (reported)"]
        assert by_kind["transcript"]["work_share"] == 1.0
        assert by_kind["payment"]["work_share"] == 0.0


def transcript(rid: str, text: str, **extra: Any) -> dict[str, Any]:
    meta = {"participants": ["Kate Morgan", "Tom Hale"], "native": {}}
    return record(rid, text, kind="transcript", sub="zoom", metadata=meta) | {"text": text} | extra


def describe_preflight() -> None:
    def it_l1_finds_leaked_labels_and_a_background_attribute_said_aloud(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("e1e1e1e101", "As an AI I would say f0444 is done"))
        append_record(small["size_dir"], record("e1e1e1e104", "Kate Morgan: running late"))
        append_record(small["size_dir"], transcript("e1e1e1e105", "Kate Morgan: running late"))
        append_record(small["size_dir"], transcript("e1e1e1e102", "Kate Morgan: rec-zoom bit on the survey"))
        with (small["sealed"] / "ledger.jsonl").open("a") as out:
            fact = {"fact": "f_bg1", "arc": "a_01", "subject": "s_kitchen", "attribute": "background"}
            out.write(json.dumps(fact | {"about": "start time", "value": {"type": "time", "v": "09:00"}}) + "\n")
        append_record(small["size_dir"], record("e1e1e1e103", "wave three background is 09:00"))
        with (small["sealed"] / "tags.jsonl").open("a") as tags:
            tags.write(json.dumps({"record": "e1e1e1e103", "fact": "f_bg1", "role": "states"}) + "\n")
        found = problems("L1", small)
        assert "e1e1e1e101: model boilerplate" in found
        assert "e1e1e1e101: fact id" in found
        assert "e1e1e1e102: recorder header" in found
        assert "e1e1e1e103: says the attribute name 'background'" in found
        prefix = problems("L1-prefix", small)
        assert prefix == ["e1e1e1e104: speaker label"]
        classes = json.loads((SCRIPTS.parents[1] / "configs/rounds/memory-r3-checks.json").read_text())["classes"]
        assert [classes["checks"][c] for c in ("L1", "G1", "G2", "L1-prefix")] == ["report-only"] * 3 + ["blocking"]
        assert {classes["checks"][c] for c in ("PII-1", "PII-2", "PII-3")} == {"report-only"}

    def it_g1_finds_emoji_kisses_empty_turns_and_doubled_mail_lines(small: dict[str, Path]) -> None:
        clean = "Kate Morgan: morning, shall we start\nTom Hale: yes"
        append_record(small["size_dir"], transcript("e2e2e2e201", clean))
        append_record(small["size_dir"], transcript("e2e2e2e202", "Kate Morgan: done ✅\nTom Hale: see you x"))
        append_record(small["size_dir"], transcript("e2e2e2e203", "Kate Morgan:\nTom Hale: hello"))
        mail = record("e2e2e2e204", "", kind="mail", metadata={"mail_type": "human"})
        append_record(small["size_dir"], mail | {"text": "Hi Tom,\nHi Tom,\nall good\nKate\nBest,\nKate"})
        photo = record("e2e2e2e205", "", metadata={"chat_type": "dm", "native": {}, "media": {"type": "photo"}})
        append_record(small["size_dir"], photo | {"text": ""})
        found = {p for p in problems("G1", small) if p.startswith("e2e2")}
        assert found == {
            "e2e2e2e202: emoji in a spoken turn",
            "e2e2e2e202: trailing 'x' or 'lol' in a spoken turn",
            "e2e2e2e203: empty transcript turn",
            "e2e2e2e204: mail greeting said twice",
            "e2e2e2e204: mail sign-off said twice",
        }

    def it_g2_finds_a_late_morning_and_a_stranger_speaker(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("e3e3e3e301", "Morning all", timestamp="2025-05-01T19:32:00+01:00"))
        append_record(small["size_dir"], record("e3e3e3e302", "Morning all", timestamp="2025-05-01T08:02:00+01:00"))
        append_record(small["size_dir"], transcript("e3e3e3e303", "Kate Morgan: hi\nRay Stone: hello"))
        found = {p for p in problems("G2", small) if p.startswith("e3e3")}
        assert found == {"e3e3e3e301: 'morning' greeting after 12:00", "e3e3e3e303: speaker outside the participants"}

    def it_s1_fails_an_open_held_out_file_and_an_id_in_an_open_file(small: dict[str, Path]) -> None:
        folder = small["sealed"] / "heldout-1"
        folder.mkdir(mode=0o700)
        (folder / "plan.json").write_text(json.dumps({"items": [{"id": "qsealed01"}]}))
        (folder / "plan.json").chmod(0o644)
        (small["root"] / "questions" / "dev").mkdir(parents=True)
        (small["root"] / "questions" / "dev" / "notes.json").write_text(json.dumps(["qsealed01"]))
        out = run("S1", small)
        assert any("heldout-1/plan.json: mode 0o644" in p for p in out["problems"])
        assert "questions/dev/notes.json: 1 held-out ids in an open file" in out["problems"]
        assert not any("qsealed01" in p for p in out["problems"])
        assert out["problem_counts_by_rule"]["seal"] == 2

    def it_s1_reports_a_shared_record_and_blocks_a_dev_key_stating_a_held_out_value(small: dict[str, Path]) -> None:
        (small["sealed"] / "partition.json").write_text(json.dumps({"a_01": "heldout", "a_02": "dev"}))
        (small["sealed"] / "partition.json").chmod(0o600)
        shared = evidence(small, "f_01")
        dev = small["root"] / "questions" / "dev"
        dev.mkdir(parents=True)
        (dev / "plan.json").write_text(json.dumps({"items": [{"id": "qdev01", "profile": {"evidence": [shared]}}]}))
        counts = run("S1", small)["problem_counts_by_rule"]
        assert counts == {"seal": 0, "dev holds a held-out value": 0, "shared records": 1}
        data = CHECK_ALL.sys.modules["r3checks.common"].load(small["size_dir"], small["sealed"])
        fact = next(f for f in data.ledger if f["fact"] == "f_01")
        said = f"{data.subject_names(fact['subject'])[0]} {data.value_forms(fact)[0][0]}"
        (dev / "keys.json").write_text(json.dumps([{"id": "qdev01", "fact": "f_02", "text": said, "answer": "x"}]))
        out = run("S1", small)
        assert out["problem_counts_by_rule"]["dev holds a held-out value"] == 1
        assert "qdev01: states a held-out fact's value with its subject" in out["problems"]

    def it_j1_needs_the_older_value_as_a_stale_form_never_equal_to_the_current_one(small: dict[str, Path]) -> None:
        base = {"answerable": True, "fact": "f_01", "v3_type": "latest value after a correction", "text": "q"}
        keys = [
            base | {"id": "qj1none01", "stale_forms": [], "value_forms": ["£40"]},
            base | {"id": "qj1same01", "stale_forms": ["£40"], "value_forms": ["£40"]},
            base | {"id": "qj1good01", "stale_forms": ["£30"], "value_forms": ["£40"]},
            base | {"id": "qj1gone01", "stale_forms": ["£40"], "value_forms": ["£40"], "required": ["cancelled"]},
        ]
        (small["root"] / "questions" / "dev").mkdir(parents=True)
        (small["root"] / "questions" / "dev" / "keys.json").write_text(json.dumps(keys))
        found = problems("J1", small)
        assert "qj1none01: an older value exists but the key has no stale form" in found
        assert "qj1same01: a stale form is also a form of the current value" in found
        assert not any(p.startswith(("qj1good01", "qj1gone01")) for p in found)

    def it_gv4_reports_digit_shares_of_fact_and_other_records(small: dict[str, Path]) -> None:
        out = run("GV-4", small)
        whatsapp = out["value"]["message.whatsapp"]
        assert set(whatsapp) == {"fact records with a digit", "non-fact records with a digit", "n"}
        classes = json.loads((SCRIPTS.parents[1] / "configs/rounds/memory-r3-checks.json").read_text())["classes"]
        assert classes["checks"]["GV-4"] == "report-only"

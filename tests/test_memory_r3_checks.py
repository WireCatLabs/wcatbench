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

    def it_skips_nesting_and_the_gate_until_their_inputs_exist(small: dict[str, Path]) -> None:
        for name in ("N1", "N2", "N4", "N5", "B1"):
            assert run(name, small).get("skipped"), name


def describe_answers() -> None:
    def it_a1_finds_a_key_value_stated_outside_its_evidence(small: dict[str, Path]) -> None:
        append_record(small["size_dir"], record("aaaaaaaaaa", "the kitchen came to £4,200 after the discount"))
        assert any("aaaaaaaaaa" in p for p in problems("A1", small))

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


def describe_ids_and_duplicates() -> None:
    def it_t2_finds_an_internal_id_in_a_file_name(small: dict[str, Path]) -> None:
        rid = evidence(small, "f_09")
        edit_record(small, rid, lambda r: r["metadata"].update(filename=f"budget-{rid}.docx"))
        assert run("T2", small)["problems"]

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

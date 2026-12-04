"""memory-r3 question pipeline (DESIGN §6, §7.2) on the hand-made round, with a stub in place of Codex and Claude."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path
from typing import Any

import pytest

from tests.r3_fixture import HINT_SENTINEL, RECORD_SENTINEL, make_round
from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3.questions import audit, gate, picker, pipeline, supply, writer
from wcatbench.datasets.memory_r3.questions.data import Round

ID = re.compile(r'"id": "(q[0-9a-f]{8}(?:-[a-z]+)?)"')


class Stub:
    """Plays both writer families and the auditor. Its questions copy the subject's words, so BM25 finds the
    evidence and the gate has to rewrite."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool) -> str:
        self.calls.append({"family": family, "step": step, "prompt": prompt, "private": private})
        if "audit" in step:
            return json.dumps({"another_answer": False, "key_only_reading": True, "alternative": "", "records": []})
        return json.dumps(
            {
                "questions": [
                    {"id": i, "question": f"kitchen boiler offsite budget quote {i}"} for i in ID.findall(prompt)
                ]
            }
        )


def cards(root: Path) -> Path:
    path = root / "questions" / "style-cards.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    dev = "".join(f"{n}. dev card {n}\n" for n in range(1, 11))
    held = "".join(f"{n}. held card {n}\n" for n in range(11, 21))
    path.write_text(f"# cards\n\n## Dev\n{dev}\n## Held-out\n{held}")
    return path


@pytest.fixture
def done(tmp_path: Path) -> dict[str, Any]:
    root = make_round(tmp_path / "r")["root"]
    stub = Stub()
    out: dict[str, Any] = {"root": root, "stub": stub, "pick": pipeline.pick(root, 7)}
    for part in ("dev", "heldout"):
        pipeline.write(root, part, cards(root), stub)
        pipeline.errors(root, part, stub)
        out[f"gate-{part}"] = pipeline.gate(root, part, "1x", stub)
        pipeline.audit(root, part, "1x", stub)
        out[f"final-{part}"] = pipeline.finalize(root, part)
    out["seal"] = pipeline.seal(root)
    return out


def describe_question_pipeline() -> None:
    def it_partitions_arcs_apart_with_spares(done: dict[str, Any]) -> None:
        parts = json.loads((done["root"] / "sealed" / "partition.json").read_text())
        assert set(parts.values()) == {"dev", "heldout", "spare"}
        plans = {
            p: json.loads((pipeline.set_dir(done["root"], p) / "plan.json").read_text())["items"]
            for p in ("dev", "heldout")
        }
        for part, items in plans.items():
            assert {parts[i["arc"]] for i in items} == {part}

    def it_never_shows_a_writer_record_text_or_a_wording_hint(done: dict[str, Any]) -> None:
        writes = [c for c in done["stub"].calls if "audit" not in c["step"]]
        assert writes
        for call in writes:
            assert RECORD_SENTINEL not in call["prompt"]
            assert HINT_SENTINEL not in call["prompt"]

    def it_uses_codex_for_dev_claude_for_heldout_and_the_other_family_to_audit(done: dict[str, Any]) -> None:
        seen = {(c["step"].split("-")[2], "audit" in c["step"], c["family"]) for c in done["stub"].calls}
        assert seen >= {
            ("dev", False, "codex"),
            ("dev", True, "claude"),
            ("heldout", False, "claude"),
            ("heldout", True, "codex"),
        }
        assert all(c["private"] for c in done["stub"].calls if c["step"].split("-")[2] == "heldout")

    def it_splits_the_style_cards_into_disjoint_halves(done: dict[str, Any]) -> None:
        dev, held = writer.cards(cards(done["root"]), "dev"), writer.cards(cards(done["root"]), "heldout")
        assert len(dev) == len(held) == 10
        assert not set(dev) & set(held)

    def it_rewrites_at_most_a_fifth_of_a_failing_set_and_reports_them_apart(done: dict[str, Any]) -> None:
        held = done["gate-heldout"]
        result = json.loads((done["root"] / "sealed" / "heldout" / "gate-1x.json").read_text())
        assert held["rewritten"] <= int(0.2 * result["set"]["n"])
        assert set(result["rewritten"]) >= {"ids", "rest_of_set", "rewritten_subset"}
        for row in result["questions"].values():
            assert {"pre", "post"} <= set(row)

    def it_keeps_the_heldout_gate_problems_out_of_the_open_summary(done: dict[str, Any]) -> None:
        summary = json.loads((done["root"] / "questions" / "heldout-gate-1x.json").read_text())
        assert isinstance(summary["verdict"]["problems"], int)

    def it_writes_keys_in_the_v2_shape_with_traps_and_judge_rules(done: dict[str, Any]) -> None:
        folder = done["root"] / "questions" / "dev"
        keys = json.loads((folder / "keys.json").read_text())
        answer_keys = json.loads((folder / "key.json").read_text())
        assert {"question_id", "answers", "sources", "stale_answers"} <= set(answer_keys[0])
        assert all({"traps", "judge_rules", "evidence", "answer", "type"} <= set(k) for k in keys)
        assert json.loads((folder / "variants.json").read_text())

    def it_seals_heldout_files_600_in_a_700_folder_with_their_hashes(done: dict[str, Any]) -> None:
        folder = done["root"] / "sealed" / "heldout"
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        for path in folder.rglob("*"):
            if path.is_file():
                assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
        assert "sealed/heldout/keys.json" in done["seal"]["sha256"]
        assert (done["root"] / "questions" / "heldout-seal.json").exists()

    def it_b1_reads_the_written_sets(done: dict[str, Any]) -> None:
        data = Round.load(done["root"] / "corpus" / "1x", done["root"] / "sealed")
        keys = json.loads((done["root"] / "questions" / "dev" / "keys.json").read_text())
        out = gate.evaluate(data, [k for k in keys if not k.get("variant_of")])
        assert out["set"]["n"] == done["final-dev"]["answerable"]


def describe_audit_input() -> None:
    def it_caps_snippets_at_30k_tokens_and_400_chars_each_side(tmp_path: Path) -> None:
        root = make_round(tmp_path / "r")["root"]
        data = Round.load(root / "corpus" / "1x", root / "sealed")
        for record in data.corpus:
            record["text"] = "kitchen quote " + "word " * 3000
        key = {"id": "q1", "text": "kitchen quote", "subject": "s_kitchen", "value_forms": [], "answerable": True}
        pieces, used = audit.snippets(data, gate.index(data), key)
        assert used <= audit.CAP_TOKENS
        assert all(len(p["text"]) <= 2 * audit.WINDOW for p in pieces)


def describe_supply_for_the_generator() -> None:
    def it_takes_the_ledger_and_units_only(tmp_path: Path) -> None:
        paths = make_round(tmp_path / "r")
        data = Round.load(paths["size_dir"], paths["sealed"])
        out = supply.supply_table(data.ledger, data.specs)
        assert out["value"]["shapes"]["contradiction"] == 2
        assert not out["pass"]


def describe_picker() -> None:
    def it_keeps_dev_and_spare_arcs_when_heldout_is_greedy() -> None:
        assert picker.arc_caps(100) == {"heldout": 65, "dev": 25, "spare": 10}
        assert picker.arc_caps(7) == {"heldout": 4, "dev": 2, "spare": 1}

    def it_finds_lookalike_subjects_through_their_projects(tmp_path: Path) -> None:
        paths = make_round(tmp_path / "r")
        data = Round.load(paths["size_dir"], paths["sealed"])
        assert data.lookalike("s_dinner") == ["s_row"]
        assert data.two_meaning_arcs == {"launch": ["a_03", "a_07"]}
        assert data.owner["name"] == "Helen Carter"

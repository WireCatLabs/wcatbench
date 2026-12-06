"""memory-r3 question pipeline (DESIGN §6, §7.2) on the hand-made round, with a stub in place of Codex and Claude."""

from __future__ import annotations

import importlib.util
import json
import re
import stat
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from tests.r3_fixture import HINT_SENTINEL, RECORD_SENTINEL, append_record, make_round
from tests.r3_fixture import world as fixture_world
from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3.questions import audit, gate, leak, picker, pipeline, supply, text, writer
from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions import sets as qsets
from wcatbench.datasets.memory_r3.questions.data import Round

ID = re.compile(r'"id": "(q[0-9a-f]{8}(?:-[a-z]+)?)"')
# The fixture world has 7 arcs, so the sets are small; the real sizes live in the checks config.
SIZES = {
    "dev": {"answerable": 4, "unanswerable": 2},
    "heldout-1": {"answerable": 2, "unanswerable": 1},
    "heldout-2": {"answerable": 2, "unanswerable": 1},
    "heldout-spare": {"answerable": 2, "unanswerable": 0},
}
WRITTEN = ("dev", "heldout-1", "heldout-2")
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "memory-r3"
ADDED = {
    "unit": "u-message-998", "slot": 0, "kind": "message", "sub": "whatsapp", "account": "whatsapp",
    "timestamp": "2025-08-01T10:00:00+01:00", "author": "Kate Morgan", "author_id": "kate.morgan", "source": "chat",
    "thread": "t", "reply_to": None, "size": "10x", "writer": "codex", "metadata": {"chat_type": "dm", "native": {}},
}  # fmt: skip


def load_script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"r3_{name[:-3]}", SCRIPTS / name)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Stub:
    """Plays both writer families and the auditor. Its questions copy the subject's words, so BM25 finds the
    evidence and the gate has to rewrite."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool) -> str:
        self.calls.append({"family": family, "step": step, "prompt": prompt, "private": private})
        if "audit" in step:
            return json.dumps({"another_answer": False, "key_only_reading": True, "alternative": "", "records": []})
        if "leak" in step:
            return "I don't know"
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
    root = make_round(tmp_path / "r", size="10x")["root"]
    stub = Stub()
    out: dict[str, Any] = {"root": root, "stub": stub, "pick": pipeline.pick(root, 7, SIZES)}
    for part in WRITTEN:
        pipeline.write(root, part, cards(root), stub)
        pipeline.errors(root, part, stub)
        out[f"leak-{part}"] = pipeline.leak(root, part, stub)
        out[f"gate-{part}"] = pipeline.gate(root, part, "1x", stub)
        pipeline.audit(root, part, "1x", stub)
        out[f"final-{part}"] = pipeline.finalize(root, part)
    out["seal"] = pipeline.seal(root)
    return out


def describe_question_pipeline() -> None:
    def it_partitions_arcs_apart_with_spares(done: dict[str, Any]) -> None:
        parts = json.loads((done["root"] / "sealed" / "partition.json").read_text())
        assert set(parts.values()) == {"dev", "heldout", "spare"}
        plans = {p: json.loads((pipeline.set_dir(done["root"], p) / "plan.json").read_text())["items"] for p in SIZES}
        for part, items in plans.items():
            assert {parts[i["arc"]] for i in items} <= {"heldout" if part != "dev" else "dev"}
        held = [i for p in ("heldout-1", "heldout-2", "heldout-spare") for i in plans[p]]
        assert max(Counter(i["arc"] for i in held).values()) <= picker.ARC_CAP
        assert len({i["id"] for i in held}) == len(held)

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
        held = done["gate-heldout-1"]
        result = json.loads((done["root"] / "sealed" / "heldout-1" / "gate-1x.json").read_text())
        assert held["rewritten"] <= int(0.2 * result["set"]["n"])
        assert set(result["rewritten"]) >= {"ids", "rest_of_set", "rewritten_subset"}
        for row in result["questions"].values():
            assert {"pre", "post"} <= set(row)

    def it_keeps_the_heldout_gate_problems_out_of_the_open_summary(done: dict[str, Any]) -> None:
        summary = json.loads((done["root"] / "questions" / "heldout-1-gate-1x.json").read_text())
        assert isinstance(summary["verdict"]["problems"], int)

    def it_writes_keys_in_the_v2_shape_with_traps_and_judge_rules(done: dict[str, Any]) -> None:
        folder = done["root"] / "questions" / "dev"
        keys = json.loads((folder / "keys.json").read_text())
        answer_keys = json.loads((folder / "key.json").read_text())
        assert {"question_id", "answers", "sources", "stale_answers"} <= set(answer_keys[0])
        assert all({"traps", "judge_rules", "evidence", "answer", "type"} <= set(k) for k in keys)
        assert json.loads((folder / "variants.json").read_text())

    def it_seals_heldout_files_600_in_a_700_folder_with_their_hashes(done: dict[str, Any]) -> None:
        for part in WRITTEN[1:]:
            folder = done["root"] / "sealed" / part
            assert stat.S_IMODE(folder.stat().st_mode) == 0o700
            for path in folder.rglob("*"):
                if path.is_file():
                    assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
        seal = json.loads((done["root"] / "questions" / "heldout-seal.json").read_text())
        assert seal == done["seal"]
        assert "sealed/heldout-1/keys.json" in seal["sets"]["heldout-1"]["files"]
        assert "sealed/heldout-1/keys.json" not in seal["sets"]["heldout-2"]["files"]
        assert len({seal["sets"][p]["sha256"] for p in WRITTEN[1:]}) == 2

    def it_leaves_no_heldout_id_in_any_open_check_or_question_file(done: dict[str, Any], monkeypatch: Any) -> None:
        root = done["root"]
        for n, subject in enumerate(fixture_world()["subjects"]):
            # Added 10x records near every key subject, so N1 has candidates and problems to hide.
            body = f"the {subject['name']} cost total date venue came up again {RECORD_SENTINEL}"
            append_record(root / "corpus" / "10x", {**ADDED, "id": f"{n:010x}", "text": body})
        check_all = load_script("check_all.py")
        for size in ("1x", "10x"):
            monkeypatch.setattr(sys, "argv", ["check_all", "--root", str(root), "--size", size, "--no-embed"])
            check_all.main()
        plan = [i for p in WRITTEN[1:] for i in json.loads((root / "sealed" / p / "plan.json").read_text())["items"]]
        keys = [k for p in WRITTEN[1:] for k in json.loads((root / "sealed" / p / "keys.json").read_text())]
        data = Round.load(root / "corpus" / "1x", root / "sealed")
        facts = {i["fact"] for i in plan if i.get("fact")}
        secret = {i["id"] for i in plan} | facts
        secret |= {r for k in keys for r in [*k["evidence"], *k["traps"]]}
        secret |= {r for f in facts for r in data.records_by_fact.get(f, [])}
        assert (root / "checks" / "10x" / "N1-candidates.json").exists()
        assert stat.S_IMODE((root / "sealed" / "checks" / "10x" / "N1-candidates.json").stat().st_mode) == 0o600
        opened = [p for folder in ("checks", "questions") for p in (root / folder).rglob("*") if p.is_file()]
        assert opened
        for path in opened:
            words = set(re.findall(r"[\w-]+", path.read_text()))
            assert not words & secret, (path, sorted(words & secret)[:5])

    def it_b1_reads_the_written_sets(done: dict[str, Any]) -> None:
        data = Round.load(done["root"] / "corpus" / "1x", done["root"] / "sealed")
        keys = json.loads((done["root"] / "questions" / "dev" / "keys.json").read_text())
        out = gate.evaluate(data, [k for k in keys if not k.get("variant_of")])
        assert out["set"]["n"] == done["final-dev"]["answerable"]


def describe_value_forms() -> None:
    @pytest.mark.parametrize(
        ("value", "said"),
        [
            ("19:00", "see you at 7pm"),
            ("19:30", "Tue 7.30 then"),
            ("19:30", "it starts 7:30pm"),
            ("19:30", "back for half 7"),
            ("19:45", "leave at quarter to 8"),
            ("19:15", "quarter past 7 works"),
            ("19:30", "booked for 19:30"),
        ],
    )
    def it_reads_a_key_time_the_way_people_say_it(value: str, said: str) -> None:
        forms = text.forms_of({"type": "time", "v": value})[0]
        assert text.holds(text.norm(said), forms)

    def it_does_not_read_half_past_another_hour() -> None:
        assert not text.holds(text.norm("back for half 8"), text.forms_of({"type": "time", "v": "19:30"})[0])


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

    def it_tells_the_auditor_the_rounds_today(tmp_path: Path) -> None:
        root = make_round(tmp_path / "r")["root"]
        data = Round.load(root / "corpus" / "1x", root / "sealed")
        key = {"id": "q1", "text": "last month's quote", "subject": "s_kitchen", "value_forms": [], "answerable": True}
        assert audit.prompt(data, gate.index(data), key)[0].startswith("Today is Monday 30 November 2026")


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

    def it_drops_a_lookalike_question_that_a_record_answers(tmp_path: Path) -> None:
        paths = make_round(tmp_path / "r", size="10x")
        data = Round.load(paths["size_dir"], paths["sealed"])
        assert not picker.Answered(data)("s_dinner", "venue")
        said = ADDED | {"id": "d1d1d1d1d1", "text": "The club dinner venue is the Old Mill this year."}
        append_record(paths["size_dir"], said)
        data = Round.load(paths["size_dir"], paths["sealed"])
        assert picker.Answered(data)("s_dinner", "venue")
        specs = picker.unanswerable(data, ["a_04"], 20, Counter(), 7)
        assert ("s_dinner", "venue") not in {(s["subject"], s["attribute"]) for s in specs}

    def it_finds_lookalike_subjects_through_their_projects(tmp_path: Path) -> None:
        paths = make_round(tmp_path / "r")
        data = Round.load(paths["size_dir"], paths["sealed"])
        assert data.lookalike("s_dinner") == ["s_row"]
        assert data.two_meaning_arcs == {"launch": ["a_03", "a_07"]}
        assert data.owner["name"] == "Helen Carter"


def describe_domain_quota() -> None:
    def it_reads_the_owner_sizes_from_the_checks_config() -> None:
        sizes = qsets.config()
        assert sizes["heldout-1"] == {"answerable": 40, "unanswerable": 7}
        assert sizes["heldout-2"] == {"answerable": 20, "unanswerable": 3}
        assert sizes["dev"] == {"answerable": 60, "unanswerable": 10}
        assert sizes["heldout-3"] == {"answerable": 40, "unanswerable": 5}
        needs = picker.group_needs(sizes)
        assert needs["heldout"].total == 115
        assert needs["heldout"].quota == {"work": 58, "private": 57}
        assert sum(needs["heldout"].types.values()) == 115
        assert needs["dev"].quota == {"work": 30, "private": 30}

    def it_takes_no_more_of_a_domain_once_its_quota_is_full() -> None:
        need = picker.Need.of("heldout", 4, 1, {"work": 2, "private": 2})
        cand = {"types": [next(iter(need.types))], "kinds": [], "second": False, "both": False, "age_days": 100}
        need.domains["work"] = 2
        assert need.gain(cand | {"domain": "work"}) == (0.0, None)
        assert need.gain(cand | {"domain": None}) == (0.0, None)
        assert need.gain(cand | {"domain": "private"})[0] > 0

    def it_deals_a_group_to_its_sets_by_exact_domain_quota() -> None:
        items = [
            {"v3_type": t, "domain": d, "profile": {"age_days": n}}
            for n, (t, d) in enumerate([("a", "work"), ("b", "work"), ("a", "private"), ("b", "private")] * 3)
        ]
        sizes = {"heldout-1": {"answerable": 4, "unanswerable": 0}, "heldout-2": {"answerable": 2, "unanswerable": 0}}
        dealt, left = picker.split(items, sizes)
        assert Counter(i["domain"] for i in dealt["heldout-1"]) == {"work": 2, "private": 2}
        assert Counter(i["domain"] for i in dealt["heldout-2"]) == {"work": 1, "private": 1}
        assert {i["v3_type"] for i in dealt["heldout-1"]} == {"a", "b"}
        assert len(left) == 6

    def it_tags_each_question_with_its_domain_and_reports_each_set(done: dict[str, Any]) -> None:
        shortfall = done["pick"]["shortfall"]
        for part in WRITTEN[1:]:
            assert shortfall[part]["domain"]["pass"], (part, shortfall[part])
        # The 7-arc fixture cannot fill dev after held-out, so dev reports its shortfall honestly.
        items = json.loads((done["root"] / "questions" / "dev" / "plan.json").read_text())["items"]
        answerable = Counter(i["domain"] for i in items if i["v3_type"] != "unanswerable" and not i.get("variant_of"))
        assert shortfall["dev"]["domain"]["answerable"] == dict(answerable)
        assert {i["domain"] for i in items} <= {"work", "private"}


def describe_gate_easy_stratum() -> None:
    def it_reports_the_gate_as_a_property_of_each_set(done: dict[str, Any]) -> None:
        prop = done["gate-heldout-1"]["gate_property"]
        assert set(prop["thresholds"]) == {"max_rank1", "max_top5", "max_rare_overlap", "rewrite_cap"}
        assert 0.0 <= prop["rewritten_share"] <= 0.2

    def it_keeps_each_rewritten_question_sealed_in_its_original_form(done: dict[str, Any]) -> None:
        root = done["root"]
        keys = json.loads((root / "sealed" / "heldout-1" / "keys.json").read_text())[:2]
        pipeline.keep_dropped(root, "heldout-1", keys)
        pipeline.keep_dropped(root, "heldout-1", keys)
        path = root / "sealed" / "gate-dropped" / "heldout.json"
        stratum = json.loads(path.read_text())
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert [q["text"] for q in stratum["questions"]] == [k["text"] for k in keys]
        assert {r["question_id"] for r in stratum["key"]} == {k["id"] for k in keys}
        assert {k["set"] for k in stratum["keys"]} == {"heldout-1"}
        assert "gate-dropped" in pipeline.seal(root)["sets"]


def describe_answer_leak_gate() -> None:
    def it_finds_an_answer_inside_its_own_question() -> None:
        key = {"text": "was the kitchen £4,200 in the end?", "value_forms": ["£4,200", "4200"], "required": ["£4,200"]}
        assert leak.in_question(key)
        assert not leak.in_question(key | {"text": "how much was the kitchen in the end?"})

    def it_counts_a_no_archive_reply_right_only_with_every_required_form() -> None:
        key = {"required": ["£4,200"]}
        assert leak.answered(key, "It was £4,200.")
        assert not leak.answered(key, "I don't know")
        assert not leak.answered(key, "about £4,800")

    def it_drops_leaking_questions_and_replace_refills_them(done: dict[str, Any]) -> None:
        root = done["root"]
        assert done["leak-dev"]["checked"] >= 1
        assert done["leak-dev"]["dropped_by_model"] == 0
        data = Round.load(root / "corpus" / "1x", root / "sealed")
        keys = [k for k in pipeline.build_keys(data, root, "dev") if k["answerable"] and not k.get("variant_of")]
        answers = {k["text"]: k["required"] for k in keys}
        folder = pipeline.set_dir(root, "dev")
        (folder / "leaked.json").unlink()
        for raw in (folder / "raw").glob("leak-*.txt"):
            raw.unlink()

        def knows(family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool) -> str:
            question = prompt.split("Question: ", 1)[1].strip()
            return " ".join(answers.get(question, ["no idea"]))

        out = pipeline.leak(root, "dev", knows)
        assert out["dropped_by_model"] + out["dropped_by_script"] == len(keys)
        # Before replace writes rejected.json, the dropped questions and their variants already leave the keys.
        kept = {pipeline.base_id(k["id"]) for k in pipeline.build_keys(data, root, "dev") if k["answerable"]}
        assert not kept & {k["id"] for k in keys}
        assert json.loads((root / "questions" / "dev-leak.json").read_text()) == out
        assert pipeline.replace(root, "dev", 7)["rejected"] == len(keys)
        assert pipeline.finalize(root, "dev")["dropped_by_leak_gate"] == len(keys)

    def it_rejects_a_question_that_asks_two_things_unless_its_type_is_composite(done: dict[str, Any]) -> None:
        root = done["root"]
        folder = pipeline.set_dir(root, "dev")
        items = [i for i in pipeline.items_of(root, "dev") if not i.get("variant_of")]
        single = next(i for i in items if i["v3_type"] not in pipeline.COMPOSITE | {"unanswerable"})
        final = json.loads((folder / "errors.json").read_text())
        final[single["id"]] = "Who led the onboarding, and had that been settled?"
        composite = next((i for i in items if i["v3_type"] in pipeline.COMPOSITE), None)
        if composite:
            final[composite["id"]] = "Who came to the dinner and who paid for it?"
        (folder / "errors.json").write_text(json.dumps(final))
        assert pipeline.errors(root, "dev", done["stub"])["two_asks_rejected"] == 1
        data = Round.load(root / "corpus" / "1x", root / "sealed")
        assert single["id"] not in {k["id"] for k in pipeline.build_keys(data, root, "dev")}
        assert pipeline.replace(root, "dev", 7)["rejected"] >= 1

    def it_replaces_a_question_once_when_its_variants_are_flagged_too(done: dict[str, Any]) -> None:
        root = done["root"]
        folder = pipeline.set_dir(root, "dev")
        items = pipeline.items_of(root, "dev")
        base = next(i["id"] for i in items if any(j["id"].startswith(i["id"] + "-") for j in items))
        family = [i["id"] for i in items if pipeline.base_id(i["id"]) == base]
        flagged = {q: {"problem": True, "alternative_is_wrong": False} for q in family}
        (folder / "audit-1x.json").write_text(json.dumps(flagged))
        out = pipeline.replace(root, "dev", 7)
        assert out["rejected"] == 1
        assert set(family) <= set(json.loads((folder / "rejected.json").read_text()))

    def it_applies_key_fixes_on_every_key_build(done: dict[str, Any]) -> None:
        root = done["root"]
        folder = pipeline.set_dir(root, "dev")
        data = Round.load(root / "corpus" / "1x", root / "sealed")
        keys = [k for k in pipeline.build_keys(data, root, "dev") if k["answerable"] and not k.get("variant_of")]
        gone, fixed = keys[0]["id"], keys[1]["id"]
        extra = next(r for r in data.records if r not in keys[1]["evidence"])
        fixes = {gone: {"drop": "A1"}, fixed: {"add_evidence": [extra], "drop_stale": True}}
        (folder / "key-fixes.json").write_text(json.dumps(fixes))
        after = {k["id"]: k for k in pipeline.build_keys(data, root, "dev")}
        assert gone not in after
        assert not any(pipeline.base_id(q) == gone for q in after)
        assert extra in after[fixed]["evidence"]
        assert after[fixed]["stale_forms"] == []
        assert after[fixed]["key_fixes"] == ["add_evidence", "drop_stale"]

    def it_replaces_a_question_a_check_flagged(done: dict[str, Any]) -> None:
        root = done["root"]
        folder = pipeline.set_dir(root, "dev")
        qid = next(i["id"] for i in pipeline.items_of(root, "dev") if i.get("fact") and not i.get("variant_of"))
        (folder / "flagged.json").write_text(json.dumps({qid: "S1"}))
        assert pipeline.replace(root, "dev", 7)["rejected"] == 1
        assert qid in json.loads((folder / "rejected.json").read_text())


def describe_key_exports() -> None:
    def it_lists_stale_values_with_their_kinds(tmp_path: Path) -> None:
        paths = make_round(tmp_path / "r")
        data = Round.load(paths["size_dir"], paths["sealed"])
        corrected = qkeys.key_for(data, {"id": "q1", "fact": "f_02", "v3_type": "latest value after a correction"})
        assert "4800" in corrected["stale_forms"]
        assert "superseded" in corrected["stale_kinds"]
        disputed = qkeys.key_for(data, {"id": "q2", "fact": "f_05", "v3_type": "contradiction"})
        assert "other side of a contradiction" in disputed["stale_kinds"]
        assert len(disputed["stale_forms"]) == len(disputed["stale_kinds"])

    def it_buckets_the_evidence_rank() -> None:
        assert [pipeline.rank_bucket(r) for r in (1, 3, 30, 31, None)] == [
            "1",
            "2-5",
            "6-30",
            *["31+ or not found"] * 2,
        ]

    def it_exports_rank_and_stale_kinds_per_key(done: dict[str, Any]) -> None:
        rows = json.loads((done["root"] / "questions" / "dev" / "key.json").read_text())
        assert all({"stale_answers", "stale_kinds", "evidence_rank", "rank_bucket"} <= set(r) for r in rows)
        assert "rank_buckets" in done["final-dev"]


def drop_tags(root: Path, fact: str) -> None:
    path = root / "sealed" / "tags.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows if r["fact"] != fact))


def first_answerable(root: Path, part: str) -> dict[str, Any]:
    items = json.loads((pipeline.set_dir(root, part) / "plan.json").read_text())["items"]
    return next(i for i in items if i.get("fact") and not i.get("variant_of"))


def describe_reprofile() -> None:
    def it_keeps_the_picks_and_counts_items_that_lost_their_evidence(tmp_path: Path) -> None:
        root = make_round(tmp_path / "r")["root"]
        pipeline.pick(root, 7, SIZES)
        dev, held = first_answerable(root, "dev"), first_answerable(root, "heldout-1")
        data = pipeline.round_data(root)
        for item in (dev, held):
            for fid in [item["fact"], *(f["fact"] for f in qkeys.contradicting(data, data.facts[item["fact"]]))]:
                drop_tags(root, fid)
        report = pipeline.reprofile(root)
        assert report["dev"]["lost all evidence"] >= 1
        assert dev["id"] in report["dev"]["lost ids"]
        assert report["heldout-1"]["lost all evidence"] >= 1
        assert held["id"] not in json.dumps(report)
        lost = root / "sealed" / "reprofile-lost.json"
        assert held["id"] in json.loads(lost.read_text())["heldout-1"]
        plan = pipeline.set_dir(root, "heldout-1") / "plan.json"
        assert stat.S_IMODE(lost.stat().st_mode) == stat.S_IMODE(plan.stat().st_mode) == 0o600
        after = first_answerable(root, "dev")
        assert after["fact"] == dev["fact"]
        assert after["profile"]["evidence"] == []

    def it_refuses_the_original_data_root() -> None:
        with pytest.raises(SystemExit, match="copied root"):
            pipeline.reprofile(pipeline.DATA)


def describe_error_pass_rewrite() -> None:
    drafts = {
        "qa": "what was the final amount I paid for the school residential",
        "qb": "what time was the farm trip meant to start on the original date",
    }

    def it_keeps_a_rewrite_of_its_own_draft() -> None:
        got = "what was the final amout I paid for the school residental"
        assert pipeline._own_rewrite("qa", got, drafts) == got

    def it_refuses_a_sibling_question_returned_under_its_id() -> None:
        got = "what time was the farm trip meant start on the original date"
        assert pipeline._own_rewrite("qa", got, drafts) == drafts["qa"]

    def it_falls_back_to_the_draft_when_nothing_came_back() -> None:
        assert pipeline._own_rewrite("qa", None, drafts) == drafts["qa"]


def describe_apply_fix_set() -> None:
    def it_sets_answer_fields_and_names_the_fix() -> None:
        key = {"answer": "30 or 25", "required": ["30", "25"], "evidence": ["r1"]}
        fixed = pipeline.apply_fix(key, {"set": {"answer": "25 months", "required": ["25"], "stale_forms": ["30"]}})
        assert (fixed["answer"], fixed["required"], fixed["stale_forms"]) == ("25 months", ["25"], ["30"])
        assert fixed["key_fixes"] == ["set"]

    def it_refuses_a_field_outside_the_answer() -> None:
        with pytest.raises(SystemExit, match="cannot set"):
            pipeline.apply_fix({"evidence": []}, {"set": {"text": "a new question"}})

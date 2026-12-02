import json

import pytest

from wcatbench.pipeline import memory_r2_joint as joint


def result(row, question, calls=3):
    counted = {"counted": calls, "counted_big": calls, "over_stop": False, "orientation": 0, "stopped": 0, "chars": []}
    usage = {"input_tokens": 100, "output_tokens": 10}
    return {
        "row": row,
        "question": question,
        "answer": f"{row} {question}",
        "calls": counted,
        "per_call": [],
        "usage": usage,
        "seconds": 30.0,
        "provider": "openai-codex",
    }


class FakeBank:
    def __init__(self, *_):
        pass

    def sheet(self, qid, answers):
        return {"question": qid, "answers": [{"letter": letter, "text": text} for letter, text in answers]}

    def slot(self, qid):
        return {"type": {"k1": "single", "k2": "update"}[qid]}


def finished_run(folder, results, verdict_of):
    folder.mkdir()
    (folder / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in results))
    sheets, mapping = joint.blind(FakeBank(), results, "old")
    (folder / "blind-map.json").write_text(json.dumps(mapping))
    for name in ("claude", "gpt"):
        (folder / "verdicts" / name).mkdir(parents=True)
        for sheet in sheets:
            verdicts = [
                {"letter": a["letter"], **verdict_of(mapping[sheet["question"]][a["letter"]], sheet["question"])}
                for a in sheet["answers"]
            ]
            path = folder / "verdicts" / name / f"{sheet['question']}.json"
            path.write_text(json.dumps({"question": sheet["question"], "verdicts": verdicts}))


def right(row, question):
    return {"verdict": "correct", "source_ok": True}


def describe_joint():
    def it_judges_every_row_on_one_sheet_and_lists_changed_verdicts(tmp_path, monkeypatch):
        base = tmp_path / "full31-run-1"
        finished_run(base, [result("wcat-b", "k1"), result("wcat-b", "k2")], right)
        new = tmp_path / "new.jsonl"
        new.write_text("".join(json.dumps(result("hindsight-b", q, calls=7)) + "\n" for q in ("k1", "k2")))
        monkeypatch.setattr(joint.judge, "Bank", FakeBank)

        def judge_all(sheets, into, judges):
            out = {}
            for name in judges:
                out[name] = []
                for sheet in sheets:
                    assert len(sheet["answers"]) == 2
                    for a in sheet["answers"]:
                        flipped = name == "gpt" and a["text"] == "wcat-b k2"
                        verdict = "wrong" if flipped else "correct"
                        out[name].append(
                            {
                                "question": sheet["question"],
                                "letter": a["letter"],
                                "verdict": verdict,
                                "source_ok": True,
                            }
                        )
            return out

        monkeypatch.setattr(joint.judge, "judge_all", judge_all)

        tables = joint.joint(tmp_path, base, [new], tmp_path / "joint-run-1")

        assert tables["changed"] == [
            {
                "judge": "gpt",
                "row": "wcat-b",
                "question": "k2",
                "was": {"verdict": "correct", "source_ok": True},
                "now": {"verdict": "wrong", "source_ok": True},
            }
        ]
        assert tables["scores"]["hindsight-b"]["claude Pass@5 right+source"] == 0
        assert tables["scores"]["hindsight-b"]["claude Acc@10 right+source"] == 2
        assert tables["by_type"]["wcat-b"] == {
            "single": {"n": 1, "claude": 1, "gpt": 1},
            "update": {"n": 1, "claude": 1, "gpt": 0},
        }
        assert len(joint.load(tmp_path / "joint-run-1" / "results.jsonl")) == 4

    def it_refuses_a_row_that_is_in_both(tmp_path, monkeypatch):
        base = tmp_path / "base"
        finished_run(base, [result("wcat-b", "k1")], right)
        new = tmp_path / "new.jsonl"
        new.write_text(json.dumps(result("wcat-b", "k1")) + "\n")
        monkeypatch.setattr(joint.judge, "Bank", FakeBank)
        with pytest.raises(ValueError, match="wcat-b"):
            joint.joint(tmp_path, base, [new], tmp_path / "out")

    def it_reports_a_verdict_the_new_sheets_lack():
        old = {"claude": {("wcat-b", "k1"): {"verdict": "correct", "source_ok": True}}}
        assert joint.changed(old, {"claude": {}})[0]["now"] is None

    def it_gives_the_mean_and_range_over_runs():
        runs = [
            {
                "scores": {
                    "x": {
                        f"claude {n} {s}": v for n in ("Pass@2", "Pass@5", "Acc@10") for s in ("right", "right+source")
                    }
                }
            }
            for v in (3, 4, 8)
        ]
        assert joint.summary(runs, "claude")["x"]["Pass@5 right+source"] == "5.0 (3–8)"
        assert joint.spread([]) == "–"


def describe_blind():
    def it_maps_letters_back_to_rows():
        results = [result("a", "k1"), result("b", "k1")]
        sheets, mapping = joint.blind(FakeBank(), results, "seed")
        raw = {
            "claude": [{"question": "k1", "letter": a["letter"], "verdict": a["text"]} for a in sheets[0]["answers"]]
        }
        verdicts = joint.unblind(raw, mapping)
        assert {k: v["verdict"] for k, v in verdicts["claude"].items()} == {("a", "k1"): "a k1", ("b", "k1"): "b k1"}

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3 import pregate


def unit(uid: str, kind: str, facts: list[dict[str, Any]], sub: str = "") -> dict[str, Any]:
    slot = {"slot": 0, "time": "2026-03-02T10:00:00+00:00", "len": 50, "facts": facts}
    return {"unit": uid, "kind": kind, "sub": sub, "sizes": ["1x"], "slots": [slot]}


def fact(fid: str, kind: str, v: Any, shape: str = "direct", about: str = "") -> dict[str, Any]:
    return {"fact": fid, "shape": shape, "attribute": "fee", "about": about, "value": {"type": kind, "v": v}}


def test_gate_flags_kind_share_forms_and_topics(tmp_path: Path) -> None:
    facts = [fact(f"k{n}", "money", 1250.0, about="venue fee") for n in range(12)]
    facts += [fact(f"b{n}", "count", 4, shape="background", about="biscuits") for n in range(12)]
    specs = [unit(f"t{n}", "transcript", [{"fact": f"k{n}", "role": "states"}]) for n in range(12)]
    specs += [unit(f"d{n}", "document", [{"fact": f"b{n}", "role": "background"}]) for n in range(12)]
    (tmp_path / "sealed").mkdir()
    (tmp_path / "sealed" / "ledger.jsonl").write_text("".join(json.dumps(f) + "\n" for f in facts))
    (tmp_path / "sealed" / "specs.jsonl").write_text("".join(json.dumps(s) + "\n" for s in specs))
    gate = pregate.run(tmp_path, topics={"transcript": ("fee",)})
    assert not gate["pass"]
    assert gate["groups"]["transcript"]["add"] > 0
    assert gate["groups"]["document"]["add"] == 0
    assert any("money x transcript: pound" in p for p in gate["problems"])
    assert any("topic 'fee'" in p for p in gate["problems"])

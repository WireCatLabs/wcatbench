"""Automated mail fill (BUG-4): the sender's own vocabulary, zero-padded times, key values only in their own slot."""

from __future__ import annotations

import random
import re
from typing import Any

from wcatbench.datasets.memory_r3 import assemble


class Ctx:
    def __init__(self) -> None:
        self.people = {
            "owner": {"id": "owner", "name": "Hannah Doyle", "relation": "self"},
            "p001": {"id": "p001", "name": "Sam Reed", "relation": "friend"},
        }
        self.senders = {
            "ms-grocer": {"id": "ms-grocer", "name": "Green Basket", "category": "receipt", "domain": "greenbasket"},
            "ms-org-sunny": {"id": "ms-org-sunny", "name": "Sunnyside Camp", "category": "booking", "domain": "sunny"},
        }
        self.subjects = {"s1": {"name": "the summer camp"}}
        self.facts: dict[str, dict[str, Any]] = {
            "f1": {"subject": "s1", "attribute": "fee", "value": {"type": "money", "v": 240}}
        }

    def name(self, pid: str) -> str:
        return str(self.people[pid]["name"])

    def subject_name(self, sid: str) -> str:
        return str(self.subjects[sid]["name"])


TEMPLATE: dict[str, Any] = {
    "vocabulary": {
        "item": ["fruit box"],
        "text": ["out for delivery"],
        "place": [],
        "amount_low": 10,
        "amount_high": 60,
    },
    "templates": [
        {"id": "t1", "subject": "Your {item}", "body": "Hi {first_name}, {item} at {time}: {text}.", "slots": []},
        {"id": "t2", "subject": "Receipt", "body": "{item} {amount} on {date}.", "slots": []},
    ],
}


def spec(sender: str, facts: list[dict[str, Any]]) -> dict[str, Any]:
    slot = {"id": "r1", "slot": 0, "time": "2025-10-03T09:00:00", "author": sender, "facts": facts, "native": {}}
    return {
        "unit": "u1",
        "kind": "mail",
        "sub": "gmail",
        "account": "personal",
        "sizes": ["1x"],
        "mail_type": "auto",
        "sender": sender,
        "slots": [slot],
    }


def assembler() -> assemble.Assembler:
    for t in TEMPLATE["templates"]:
        t["slots"] = sorted(set(re.findall(r"\{(\w+)\}", t["subject"] + t["body"])))
    templates = dict.fromkeys(("ms-grocer", "ms-org-sunny"), TEMPLATE)
    return assemble.Assembler(Ctx(), {}, templates, seed=7)  # type: ignore[arg-type]


def test_filler_uses_the_sender_vocabulary_and_zero_padded_times() -> None:
    [rec] = assembler().auto_mail(spec("ms-grocer", []))
    assert rec["metadata"]["subject"] == "Your fruit box"
    assert re.search(r"at \d\d:\d\d: out for delivery\.$", rec["text"])


def test_key_value_goes_into_a_template_with_its_slot_and_keeps_the_sender_item() -> None:
    asm = assembler()
    [rec] = asm.auto_mail(spec("ms-org-sunny", [{"fact": "f1", "role": "states"}]))
    assert rec["text"].startswith("fruit box £240 on ")
    assert "\n" not in rec["text"]


def test_a_key_value_with_no_slot_is_reported_not_appended() -> None:
    asm = assembler()
    asm.ctx.facts["f1"]["value"] = {"type": "count", "v": 7}
    assert asm.auto_mail(spec("ms-org-sunny", [{"fact": "f1", "role": "states"}])) == []
    assert asm.misfit == [{"unit": "u1", "sender": "ms-org-sunny", "slots": ["count"]}]


def test_prices_look_like_prices() -> None:
    rnd = random.Random(1)  # noqa: S311
    for _ in range(200):
        cents = f"{assemble.price(rnd, 3, 4000):.2f}".split(".")[1]
        assert cents in ("99", "49", "00")

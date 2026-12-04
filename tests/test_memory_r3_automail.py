"""Automated mail fill (BUG-4): the sender's own vocabulary, zero-padded times, key values only in their own slot."""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from typing import Any

from wcatbench.datasets.memory_r3 import assemble, write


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


def kinded() -> assemble.Assembler:
    templates = {
        "ms-org-sunny": {
            "vocabulary": TEMPLATE["vocabulary"],
            "templates": [
                {
                    "id": "c1",
                    "kind": "confirmation",
                    "subject": "Booked: {item}",
                    "body": "Your {item} on {date} is booked. Status: {text}. Places: {count}.",
                    "text": ["confirmed"],
                    "item": ["craft workshop"],
                    "count_low": 1,
                    "count_high": 4,
                    "carries": ["fee:text"],
                },
                {
                    "id": "c2",
                    "kind": "cancellation",
                    "subject": "Cancelled: {item}",
                    "body": "We received your note on {date_past}. Your {item} is {text}. 3 session(s) refunded.",
                    "text": ["cancelled"],
                    "item": ["craft workshop"],
                    "carries": ["fee:text"],
                },
            ],
        }
    }
    for entry in templates.values():
        for t in entry["templates"]:
            t["slots"] = sorted(set(re.findall(r"\{(\w+)\}", t["subject"] + t["body"])))
    return assemble.Assembler(Ctx(), {}, templates, seed=7)  # type: ignore[arg-type]


def test_a_cancelled_value_goes_to_a_cancellation_and_a_status_to_the_carrying_template() -> None:
    asm = kinded()
    asm.ctx.facts["f1"]["value"] = {"type": "text", "v": "cancelled"}
    asm.templates["ms-org-sunny"]["templates"][0]["carries"] = []
    [rec] = asm.auto_mail(spec("ms-org-sunny", [{"fact": "f1", "role": "corrects"}]))
    assert rec["metadata"]["template"] == "c2"
    assert "is cancelled. 3 sessions refunded." in rec["text"]
    asm.templates["ms-org-sunny"]["templates"][0]["carries"] = ["fee:text"]
    asm.templates["ms-org-sunny"]["templates"][1]["carries"] = []
    [rec] = asm.auto_mail(spec("ms-org-sunny", [{"fact": "f1", "role": "corrects"}]))
    assert rec["metadata"]["template"] == "c2"
    assert asm.uncarried == 1


def test_filler_follows_the_template_and_dates_follow_the_wording() -> None:
    asm = kinded()
    for n in range(30):
        mail = spec("ms-org-sunny", [])
        mail["slots"][0] |= {"id": f"r{n}", "template_draw": 0.0}
        [rec] = asm.auto_mail(mail)
        if rec["metadata"]["template"] == "c1":
            assert "Status: confirmed." in rec["text"]
            assert 1 <= int(re.search(r"Places: (\d+)", rec["text"]).group(1)) <= 4  # type: ignore[union-attr]
    cancel = asm.templates["ms-org-sunny"]["templates"][1]
    sender = asm.ctx.senders["ms-org-sunny"]
    for n in range(30):
        fills = asm.auto_values(spec("ms-org-sunny", [])["slots"][0] | {"id": f"r{n}"}, sender, {}, cancel)
        assert fills["text"] == "cancelled"
        assert fills["date_past"] in days(-20, -1)
        assert fills["date"] in days(1, 20)


def days(first: int, last: int) -> set[str]:
    sent = datetime.fromisoformat("2025-10-03T09:00:00")
    return {
        assemble.date_text(sent + timedelta(days=n), style)
        for n in range(first, last + 1)
        for style in range(len(assemble.DATE_STYLES))
    }


def test_author_and_message_id_follow_the_visible_sender() -> None:
    mail = spec("ms-grocer", [])
    mail["slots"][0] |= {"author": "ms-other", "native": {"message_id": "<abc@mail.other.example>"}}
    asm = assembler()
    [rec] = asm.auto_mail(mail)
    assert rec["author_id"] == "ms-grocer"
    assert rec["metadata"]["native"]["message_id"] == "<abc@mail.greenbasket.example>"
    assert asm.repointed == {"author": 1, "message_id": 1}


def test_tidy_fixes_plurals_and_doubled_words() -> None:
    assert assemble.tidy("30 booking(s) and 1 item(s)") == "30 bookings and 1 item"
    assert assemble.tidy("You were assigned the assigned learning module.") == (
        "You were assigned the learning module."
    )


def test_a_count_key_needs_a_line_in_its_own_unit() -> None:
    def line(body: str) -> dict[str, str]:
        return {"subject": "s", "body": body}

    assert not assemble.unit_fits("break_clause_notice_months:count", line("Notice period: {count} weeks"))
    assert not assemble.unit_fits("weeks_booked:count", line("Places booked: {count}"))
    assert assemble.unit_fits("weeks_booked:count", line("Weeks booked: {count}"))
    assert assemble.unit_fits("licence_count:count", line("Seats: {count}"))
    assert assemble.unit_fits("distance_km:count", line("Distance: {count}"))


def test_a_half_written_placeholder_is_closed_at_merge() -> None:
    assert write.repair("The {item planned for {date}; item} ok") == "The {item} planned for {date}; {item} ok"
    assert write.broken({"subject": "", "body": write.repair("{foo bar")})


def test_prices_look_like_prices() -> None:
    rnd = random.Random(1)  # noqa: S311
    for _ in range(200):
        cents = f"{assemble.price(rnd, 3, 4000):.2f}".split(".")[1]
        assert cents in ("99", "49", "00")


def test_filler_dates_and_amounts_are_written_like_key_values() -> None:
    asm = assembler()
    sender = asm.ctx.senders["ms-grocer"]
    receipt = TEMPLATE["templates"][1]
    for n in range(40):
        fills = asm.auto_values(spec("ms-grocer", [])["slots"][0] | {"id": f"r{n}"}, sender, {}, receipt)
        assert not fills["amount"].endswith(".00")
        day = datetime.strptime(fills["date"], "%A %d %B %Y")
        assert fills["date"] == write.show_value({"type": "date", "v": day.date().isoformat()})

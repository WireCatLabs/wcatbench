from __future__ import annotations

import json
import random
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wcatbench.datasets.memory_r3 import evenmix, pregate

KEY = {"fact": "k1", "role": "states", "plan": "p1"}


def mail(n: int, account: str, sender: str, day: str, facts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    slot = {
        "slot": 0,
        "id": f"m{n}",
        "time": f"{day}T10:00:00+00:00",
        "author": sender,
        "facts": facts or [],
        "native": {"message_id": f"<x{n}@mail.old.example>"},
    }
    return {
        "unit": f"u-mail-{n}",
        "kind": "mail",
        "mail_type": "auto",
        "sub": account,
        "account": account,
        "date": day,
        "sizes": ["1x", "10x"],
        "sender": sender,
        "slots": [slot],
    }


def sender(sid: str, account: str) -> dict[str, Any]:
    return {"id": sid, "domain": sid.replace("-", ""), "account": account}


def mail_ledger() -> SimpleNamespace:
    rnd = random.Random(1)  # noqa: S311
    units = []
    n = 0
    for k in range(20):
        units.append(mail(n := n + 1, "personal", "ms-org-camp", f"2026-0{1 + k % 9}-10", [KEY]))
    for k in range(10):
        units.append(mail(n := n + 1, "work", "ms-org-tools", f"2026-0{1 + k % 9}-12", [KEY]))
    services = [f"ms-svc{i}" for i in range(40)]
    for k in range(300):
        sid = services[0] if k < 120 else services[1 + min(k - 120, 39 - 1) % 39]
        units.append(mail(n := n + 1, "work", sid, f"2025-{1 + k % 12:02d}-0{1 + k % 9}"))
    for k in range(60):
        units[-1 - k]["sizes"] = ["10x"]
    for k in range(300):
        units.append(mail(n := n + 1, "personal", f"ms-psvc{k % 30}", f"2025-{1 + k % 12:02d}-15"))
        units[-1]["sizes"] = ["10x"] if k >= 20 else ["1x", "10x"]
    rnd.shuffle(units)
    every = {u["sender"] for u in units}
    senders = {s: sender(s, "personal" if "camp" in s or "psvc" in s else "work") for s in every}
    return SimpleNamespace(seed=1, units=units, senders=senders, facts=[], world={})


def test_storyline_senders_send_free_mail_and_accounts_follow_the_evidence() -> None:
    led = mail_ledger()
    out = evenmix.auto_mail(led, random.Random(3))  # noqa: S311
    one = [u for u in led.units if "1x" in u["sizes"]]
    free = [u for u in one if not evenmix.has_facts(u)]
    org_free = [u for u in free if u["sender"].startswith("ms-org-")]
    assert len(org_free) >= 0.6 * len(free)
    by_account = Counter(u["account"] for u in one)
    evidence = Counter(u["account"] for u in one if evenmix.has_facts(u))
    assert abs(by_account["personal"] / len(one) - evidence["personal"] / sum(evidence.values())) < 0.02
    assert out["account_moved_1x"] > 0
    for u in org_free:
        assert u["slots"][0]["author"] == u["sender"]
        assert u["slots"][0]["native"]["message_id"].endswith(f"@mail.{led.senders[u['sender']]['domain']}.example>")
        assert led.senders[u["sender"]]["account"] == u["account"]
    counts = Counter(u["sender"] for u in one)
    assert sum(c == 1 for c in counts.values()) <= evenmix.ONE_OFF_KEEP


def pay(n: int, account: str, day: str, party: str, ptype: str, facts: list[dict[str, Any]] | None = None) -> dict:
    slot = {
        "slot": 0,
        "id": f"p{n}",
        "time": f"{day}T12:00:00+00:00",
        "author": "owner",
        "facts": facts or [],
        "account": account,
        "type": {"card": "POS", "transfer": "FPO"}[ptype],
        "payment_type": ptype,
        "counterparty": party,
        "direction": "out",
        "amount": "35.00" if facts else f"{10 + n % 40}.25",
        "currency": "GBP",
        "reference": "",
        "native": {"type": "POS", "external_id": "abc"},
    }
    if ptype == "transfer":
        slot["reference"] = f"{party[:12].upper()} 0a1b2c"
    return {
        "unit": f"u-payment-{n}",
        "kind": "payment",
        "sub": account,
        "account": account,
        "container": f"statement-{account}",
        "date": day,
        "sizes": ["1x", "10x"],
        "slots": [slot],
    }


def test_payees_and_methods_of_evidence_also_occur_in_other_rows() -> None:
    fact = {"fact": "k1", "key_eligible": True, "value": {"type": "money", "v": 35.0}, "statements": []}
    units = [pay(n, "card", f"2026-02-{1 + n:02d}", "Molly Ferguson", "card", [KEY]) for n in range(3)]
    units += [
        pay(10 + n, "bank-current", f"2026-03-{1 + n:02d}", "Molly Ferguson", "transfer", [KEY]) for n in range(3)
    ]
    units += [pay(100 + n, "card", f"2026-{1 + n % 9:02d}-{10 + n % 18}", f"Shop {n}", "card") for n in range(200)]
    fact["statements"] = [{"unit": u["unit"], "slot": 0} for u in units[:6]]
    world = {
        "people": [{"name": "Dev Patel", "relation": "friend"}],
        "orgs": [{"name": "Oak School", "kind": "school"}],
    }
    led = SimpleNamespace(seed=1, units=units, facts=[fact], world=world)
    out = evenmix.payments(led, random.Random(2))  # noqa: S311
    rows = [u["slots"][0] for u in units]
    free = [s for s in rows if not s["facts"]]
    molly = [s for s in free if s["counterparty"] == "Molly Ferguson"]
    assert {s["payment_type"] for s in molly} >= {"card", "transfer"}
    assert len(molly) >= 6
    assert all(s["amount"] != "35.00" for s in molly)
    assert out["card_share_1x"] <= 0.75
    assert {"transfer", "standing_order"} <= {s["payment_type"] for s in free}
    ref = re.compile(r"^.{1,12} [A-Z0-9]{6}$")
    for s in rows:
        if s["payment_type"] in ("transfer", "standing_order"):
            assert ref.match(s["reference"]), s["reference"]
            assert not re.search(r"[a-z]", s["reference"].split()[-1])
        else:
            assert s["reference"] == ""
    for u in units:
        assert u["account"] == u["slots"][0]["account"]


def test_pregate_flags_evidence_only_senders_and_a_steep_sender_curve(tmp_path: Path) -> None:
    facts = [{"fact": "k1", "shape": "direct", "attribute": "fee", "value": {"type": "money", "v": 35.0}}]
    specs = [mail(n, "personal", "ms-org-camp", "2026-01-10", [KEY]) for n in range(10)]
    specs += [mail(100 + n, "personal", "ms-svc0", "2025-01-10") for n in range(200)]
    specs += [mail(400 + n, "personal", f"ms-one{n}", "2025-02-10") for n in range(30)]
    (tmp_path / "sealed").mkdir()
    (tmp_path / "sealed" / "ledger.jsonl").write_text("".join(json.dumps(f) + "\n" for f in facts))
    (tmp_path / "sealed" / "specs.jsonl").write_text("".join(json.dumps(s) + "\n" for s in specs))
    gate = pregate.run(tmp_path)
    assert not gate["pass"]
    assert gate["script"]["mail.auto"]["sender"]["evidence_only_share"] == 1.0
    assert any("mail.auto: sender evidence vs other" in p for p in gate["problems"])
    assert any("Zipf" in p for p in gate["problems"])
    assert gate["script"]["mail.auto"]["account"]["tvd"] == 0.0

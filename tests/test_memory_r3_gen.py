"""memory-r3 generator (G1 merge, G2 specs, G3 ledger, writer queue, assemble) on a small hand-made world, with the
LLM replaced by a fake writer that states every value it is given."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3 import AS_OF, assemble, rhythm, usage
from wcatbench.datasets.memory_r3 import ledger as facts_mod
from wcatbench.datasets.memory_r3 import queue as wq
from wcatbench.datasets.memory_r3 import specs as specs_mod
from wcatbench.datasets.memory_r3 import world as world_mod
from wcatbench.datasets.memory_r3 import write as write_mod

SEED = 7


def person(pid: str, name: str, relation: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": pid,
        "key": pid,
        "name": name,
        "gender": "f",
        "cohort": "adult",
        "aliases": [],
        "near_name_of": None,
        "relation": relation,
        **extra,
    }


def roster() -> dict[str, Any]:
    people = [
        person("owner", "Hannah Doyle", "self"),
        person("p001", "Ella Doyle", "child"),
        person("p002", "Leo Doyle", "child"),
        person("p003", "Mark Fenn", "ex_partner"),
    ]
    names = [
        "Sam Reed",
        "Priya Nair",
        "Tom Hale",
        "Ruth Oakes",
        "Ian Moss",
        "Jo Kerr",
        "Amy Lund",
        "Ben Tate",
        "Cara Wynn",
        "Dev Shah",
        "Eve Lowe",
        "Finn Roe",
        "Gail Pratt",
        "Hugo Vance",
        "Iris Holt",
        "Jack Byrne",
    ]
    for n, name in enumerate(names, start=4):
        people.append(person(f"p{n:03d}", name, ""))
    people += [person(f"c{i:03d}", f"Crowd Person{i}", "crowd") for i in range(1, 6)]
    return {"owner": people[0], "kids": people[1:3], "people": people}


def roles() -> list[dict[str, Any]]:
    voice = {"len": "short", "typos": 1, "emoji": 1, "bursts": 1, "tone": "plain and quick"}
    work = ["work_mail", "slack_work", "phone"]
    home = ["personal_mail", "whatsapp", "telegram", "phone"]
    out = [
        {
            "id": "p001",
            "role": "daughter",
            "relation": "child",
            "domain": "private",
            "closeness": "core",
            "containers": ["wa-family"],
            "sources": ["whatsapp"],
            "voice": voice,
        },
        {
            "id": "p002",
            "role": "son",
            "relation": "child",
            "domain": "private",
            "closeness": "core",
            "containers": [],
            "sources": [],
            "voice": voice,
        },
        {
            "id": "p003",
            "role": "former partner",
            "relation": "ex_partner",
            "domain": "private",
            "closeness": "core",
            "containers": [],
            "sources": home,
            "voice": voice,
        },
    ]
    for n in range(4, 20):
        is_work = n < 12
        out.append(
            {
                "id": f"p{n:03d}",
                "aliases": ["Sammy"] if n == 4 else [],
                "role": "team lead" if is_work else "friend",
                "relation": "report" if n < 8 else "colleague" if is_work else "friend",
                "org": "org-employer" if is_work else None,
                "domain": "work" if is_work else "private",
                "closeness": "core" if n % 3 == 0 else "regular",
                # tg-trail lists p015 without telegram in sources: merge must still give the account.
                "containers": ["sw-ops", "sw-leads", "sc-general"] if is_work else ["wa-family", "wa-club", "tg-trail"],
                "sources": [*work, "slack_community"] if is_work else (home if n != 15 else ["whatsapp"]),
                "voice": voice,
            }
        )
    return out


def orgs() -> dict[str, Any]:
    senders = []
    cats = [
        "receipt",
        "shipping",
        "booking",
        "school",
        "bank",
        "saas_alert",
        "newsletter",
        "invite",
        "travel",
        "utility",
        "health",
        "delivery",
        "subscription",
        "security",
        "hr",
    ]
    for n, cat in enumerate(cats * 2):
        senders.append(
            {
                "id": f"ms-s{n}",
                "name": f"Sender {n}",
                "domain": f"sender{n}",
                "category": cat,
                "account": "work" if n % 2 else "personal",
                "summary": "invented",
            }
        )
    return {
        "employer": {
            "id": "org-employer",
            "name": "Corvane",
            "aliases": ["CV"],
            "domain": "corvane",
            "product": "field software",
        },
        "orgs": [
            {"id": "org-client", "name": "Harlow Pike", "kind": "client", "domain": "harlow", "summary": ""},
            {"id": "org-supplier", "name": "Brindle Data", "kind": "supplier", "domain": "brindle", "summary": ""},
            {"id": "org-community", "name": "Ops Guild", "kind": "community", "domain": "opsguild", "summary": ""},
            {"id": "org-landlord", "name": "Fernley Lettings", "kind": "landlord", "domain": "fernley", "summary": ""},
        ],
        "projects": [
            {
                "id": "prj-mig",
                "name": "Helpdesk migration",
                "domain": "work",
                "summary": "",
                "org": "org-supplier",
                "lookalike_of": "prj-mig2",
            },
            {
                "id": "prj-mig2",
                "name": "Helpdesk migration phase 2",
                "domain": "work",
                "summary": "",
                "org": None,
                "lookalike_of": "prj-mig",
            },
            {
                "id": "prj-kit",
                "name": "Kitchen renovation",
                "domain": "private",
                "summary": "",
                "org": None,
                "lookalike_of": "prj-bath",
            },
            {
                "id": "prj-bath",
                "name": "Bathroom renovation",
                "domain": "private",
                "summary": "",
                "org": None,
                "lookalike_of": "prj-kit",
            },
        ],
        "containers": [
            {
                "slot": "slack-work channel",
                "id": "sw-ops",
                "title": "#ops",
                "purpose": "",
                "domain": "work",
                "topics": ["deploys", "lunch"],
            },
            {
                "slot": "slack-work group_dm",
                "id": "sw-leads",
                "title": "x",
                "purpose": "",
                "domain": "work",
                "topics": ["rota"],
            },
            {
                "slot": "slack-community channel",
                "id": "sc-general",
                "title": "#general",
                "purpose": "",
                "domain": "work",
                "topics": ["events"],
            },
            {
                "slot": "whatsapp group",
                "id": "wa-family",
                "title": "Family",
                "purpose": "",
                "domain": "private",
                "topics": ["dinner"],
            },
            {
                "slot": "whatsapp large_group",
                "id": "wa-club",
                "title": "Year 5 parents",
                "purpose": "",
                "domain": "private",
                "topics": ["trip"],
            },
            {
                "slot": "telegram large_group",
                "id": "tg-trail",
                "title": "Trail runners",
                "purpose": "",
                "domain": "private",
                "topics": ["routes"],
            },
            {
                "slot": "telegram channel",
                "id": "tg-news",
                "title": "Town news",
                "purpose": "",
                "domain": "private",
                "topics": ["roads"],
            },
        ],
        "mail_senders": senders,
        "two_meaning_words": [],
    }


def arcs() -> list[dict[str, Any]]:
    def arc(aid: str, matter: str, domain: str, plans: list[dict[str, Any]], chats: list[str]) -> dict[str, Any]:
        return {
            "id": aid,
            "title": f"arc {aid}",
            "matter": matter,
            "domain": domain,
            "summary": "things happen",
            "people": ["p004", "p005"] if domain == "work" else ["p012", "p013"],
            "containers": chats,
            "subjects": [{"id": f"{aid}-s1", "name": f"the {aid} quote", "aliases": []}],
            "facts": [dict(p, subject=f"{aid}-s1") for p in plans],
            "background": ["the coffee machine is broken", "someone brought cake"],
            "milestones": [],
        }

    money = {"type": "money", "range": [800, 4000], "kinds": ["document", "slack"], "speaker": "p004"}
    work = [
        dict(money, attribute=f"cost_{n}", shape=shape, when="2025-06-10")
        for n, shape in enumerate(["version", "direct", "correction", "qa", "context", "direct"])
    ]
    work += [
        {
            "attribute": "owner_person",
            "type": "person",
            "choices": ["p004", "p005"],
            "shape": "contradiction",
            "kinds": ["work_human_mail", "slack"],
            "when": "2025-06-12",
            "speaker": "p005",
        },
        {
            "attribute": "standup",
            "type": "time",
            "range": ["09:00", "10:00"],
            "shape": "recurring",
            "kinds": ["calendar", "slack"],
            "when": "2025-06-01",
            "speaker": "owner",
        },
        {
            "attribute": "fee",
            "type": "money",
            "range": [0, 300],
            "shape": "chain",
            "kinds": ["auto_mail", "payment", "sc-general"],
            "when": "2025-06-05",
            "speaker": "owner",
        },
    ]
    home = [
        {
            "attribute": "start_date",
            "type": "date",
            "range": ["2025-05-01", "2025-08-01"],
            "shape": "cancellation",
            "kinds": ["wa_group", "calendar"],
            "when": "2025-05-20",
            "speaker": "p012",
        },
        {
            "attribute": "guests",
            "type": "person",
            "choices": ["p012", "p013", "p014"],
            "shape": "list",
            "kinds": ["wa_group"],
            "when": "2025-06-02",
            "speaker": "owner",
        },
        {
            "attribute": "stage",
            "type": "text",
            "choices": ["quote", "booked", "done"],
            "shape": "status",
            "kinds": ["wa_group", "note"],
            "when": "2025-06-02",
            "speaker": "owner",
        },
    ]
    return [
        arc("a001", "prj-mig", "work", work, ["sw-ops"]),
        arc("a002", "prj-kit", "private", home, ["wa-family"]),
        arc("a003", "misc", "private", home[:1], ["tg-trail"]),
    ]


@pytest.fixture(scope="module")
def world() -> dict[str, Any]:
    drawn = roster()
    people = world_mod.merge_people(drawn["people"], roles())
    projects = world_mod.mark_lookalikes(orgs()["projects"])
    slots = [
        {"id": a, "matter": m, "domain": d, "start": "2025-04-01", "end": "2025-09-30"}
        for a, m, d in (("a001", "prj-mig", "work"), ("a002", "prj-kit", "private"), ("a003", "misc", "private"))
    ]
    return world_mod.merge(drawn, orgs(), people, projects, [{"arcs": arcs()}], slots, SEED)


@pytest.fixture(scope="module")
def data(world: dict[str, Any], tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("v3")
    (root / "world").mkdir()
    (root / "world" / "world.json").write_text(json.dumps(world))
    specs_mod.build(root / "world", root, SEED)
    original = facts_mod.external_q1
    facts_mod.external_q1 = lambda sealed: {"id": "Q1", "pass": True, "problems": [], "source": "test"}
    try:
        facts_mod.build(root / "world", root, SEED)
    finally:
        facts_mod.external_q1 = original
    return root


def units_of(data: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (data / "sealed" / "specs.jsonl").read_text().splitlines()]


def test_merge_normalises_plans_and_gives_chat_members_their_app(world: dict[str, Any]) -> None:
    problems = world_mod.validate(world, {"first": set(), "last": set()})["problems"]
    assert not [p for p in problems if "has no" in p and "account" in p]
    fee = next(p for p in world["fact_plans"] if p["attribute"] == "fee")
    assert fee["range"] == [1, 300]
    assert fee["kinds"] == ["auto_mail", "payment"]
    assert fee["dropped_kinds"] == ["sc-general"]


def test_specs_are_in_the_span_with_ids_from_the_seed(data: Path) -> None:
    units = units_of(data)
    slots = [s for u in units for s in u["slots"]]
    assert all(s["time"] <= rhythm.iso(AS_OF) for s in slots)
    ids = [s["id"] for s in slots]
    assert len(ids) == len(set(ids))
    gmail = [s["native"]["gmail_id"] for u in units if u["kind"] == "mail" for s in u["slots"]]
    assert len(gmail) == len(set(gmail))
    by_chat: dict[int, list[tuple[str, int]]] = {}
    for unit in units:
        if unit["sub"] == "telegram":
            for s in unit["slots"]:
                by_chat.setdefault(s["native"]["chat_id"], []).append((s["time"], s["native"]["message_id"]))
                assert not str(s["native"]["from_id"]).endswith(("user0", "userNone"))
    for items in by_chat.values():
        ordered = [m for _, m in sorted(items)]
        assert ordered == sorted(ordered)
        assert len(set(ordered)) == len(ordered)
    world_ids = {p["id"] for p in json.loads((data / "world" / "world.json").read_text())["people"]}
    slack_users = {s["native"]["user_id"] for u in units if u["sub"].startswith("slack") for s in u["slots"]}
    assert not slack_users & world_ids


def test_ledger_is_sealed_and_places_statements_in_1x(data: Path) -> None:
    sealed = data / "sealed"
    assert stat.S_IMODE(sealed.stat().st_mode) == 0o700
    for name in ("specs.jsonl", "ledger.jsonl", "closed-world.json", "supply.json"):
        assert stat.S_IMODE((sealed / name).stat().st_mode) == 0o600
    units = {u["unit"]: u for u in units_of(data)}
    ledger = [json.loads(line) for line in (sealed / "ledger.jsonl").read_text().splitlines()]
    placed = [st for f in ledger for st in f["statements"] if st["role"] != "background"]
    assert placed
    for st in placed:
        assert "1x" in units[st["unit"]]["sizes"]
        assert any(s["slot"] == st["slot"] for s in units[st["unit"]]["slots"])
    versions = [f for f in ledger if f["shape"] == "version" and f["key_eligible"]]
    assert versions
    for fact in versions:
        unit = units[fact["statements"][0]["unit"]]
        assert unit["chain"]
        assert fact["statements"][0]["slot"] >= 1
    assert any(u["pilot"] for u in units.values())


def fake_reply(batch: wq.Batch, ctx: write_mod.Context) -> dict[str, Any]:
    """A writer that states every value it was given, in the reply shape of the batch's family."""
    out = []
    for uid in batch.meta["units"]:
        spec = ctx.by_unit[uid]
        values = {
            s["slot"]: " ".join(
                write_mod.show_value(ctx.facts[f["fact"]]["value"], ctx)
                for f in s["facts"]
                if f["role"] != "background"
            )
            for s in spec["slots"]
        }
        asked = " ".join(
            write_mod.show_value(ctx.facts[f["fact"]]["value"], ctx)
            for _, f in write_mod.writer_facts(ctx, spec)
            if f["role"] != "background"
        )
        kind = spec["kind"]
        if kind == "message":
            out.append({"unit": uid, "messages": [{"slot": s, "text": f"ok {v}"} for s, v in values.items()]})
        elif kind == "mail":
            out.append(
                {
                    "unit": uid,
                    "subject": "Plan",
                    "messages": [
                        {"slot": s, "text": f"Hi,\n{v}\nH", "attachment_title": "Invoice", "attachment_text": "Total"}
                        for s, v in values.items()
                    ],
                }
            )
        elif kind == "calendar":
            out.append(
                {
                    "unit": uid,
                    "events": [
                        {"slot": s, "title": "Meet", "location": "Zoom", "description": v} for s, v in values.items()
                    ],
                }
            )
        elif kind == "document":
            out.append({"unit": uid, "title": f"Plan {uid}", "text": f"# Plan\n\nCost {asked}\n"})
        elif kind == "transcript":
            out.append({"unit": uid, "title": "Sync", "turns": [{"speaker": "Hannah Doyle", "text": asked}]})
        elif kind == "note":
            out.append({"unit": uid, "title": "Note", "text": asked, "tags": ["home"]})
        else:
            out.append(
                {
                    "unit": uid,
                    "title": "Task",
                    "description": asked,
                    "comments": [{"index": n, "text": "done"} for n in range(len(spec["slots"][0]["comments"]))],
                }
            )
    return {"units": out}


def test_assemble_writes_records_tags_and_versions(data: Path) -> None:
    ctx = write_mod.Context(data)
    out = data / "written" / "batches"
    out.mkdir(parents=True, exist_ok=True)
    for batch in write_mod.g6_batches(ctx, write_mod.selected(ctx, False), out):
        reply = fake_reply(batch, ctx)
        assert batch.check(reply) == "" or batch.check(reply).startswith("soft:")
        batch.out.write_text(json.dumps({"batch": batch.id, "writer": "codex", "reply": reply}))
    body = "Hi {first_name}, {item} {amount} on {date} at {time}, {place}, ref {ref}. {count} for {person}: {text}."
    templates = {
        s: {
            "vocabulary": {"item": ["fruit box"], "text": ["ready"], "place": ["Mill Lane"]},
            "templates": [
                {
                    "id": f"{s}-t1",
                    "kind": "receipt",
                    "subject": "Your {item}",
                    "body": body,
                    "slots": sorted(write_mod.PLACEHOLDERS),
                }
            ],
        }
        for s in ctx.senders
    }
    (data / "templates").mkdir(exist_ok=True)
    (data / "templates" / "mail.json").write_text(json.dumps(templates))
    result = assemble.run(ctx, data, pilot=False, seed=SEED)
    assert result["ok"], result
    records = [json.loads(line) for line in (data / "corpus" / "1x" / "corpus.jsonl").read_text().splitlines()]
    ids = {r["id"] for r in records}
    assert len(ids) == len(records)
    assert all(r["reply_to"] in ids for r in records if r["reply_to"])
    assert all("edited" in r["metadata"] and "bot" in r["metadata"] for r in records if r["kind"] == "message")
    assert all("exdate" in r["metadata"] for r in records if r["kind"] == "calendar")
    auto = [r for r in records if r["kind"] == "mail" and r["metadata"]["mail_type"] == "auto"]
    assert auto
    assert all("{" not in r["text"] for r in auto)
    ledger = {
        f["fact"]: f for f in (json.loads(x) for x in (data / "sealed" / "ledger.jsonl").read_text().splitlines())
    }
    by_id = {r["id"]: r for r in records}
    for fact in ledger.values():
        if fact["shape"] == "version" and fact["key_eligible"]:
            spec = ctx.by_unit[fact["statements"][0]["unit"]]
            last = by_id[spec["slots"][-1]["id"]]
            assert write_mod.has_value(last["text"], fact["value"], ctx)
    tags = [json.loads(x) for x in (data / "sealed" / "tags.jsonl").read_text().splitlines()]
    assert tags
    assert all(t["record"] in ids for t in tags)


def test_queue_falls_back_to_claude_while_codex_is_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def codex(*args: Any, **kwargs: Any) -> str:
        calls.append("codex")
        raise llm.BlockedError("You've hit your usage limit")

    def claude(*args: Any, **kwargs: Any) -> str:
        calls.append("claude")
        return json.dumps({"ok": True})

    monkeypatch.setattr(wq.llm, "codex", codex)
    monkeypatch.setattr(wq.llm, "claude", claude)
    monkeypatch.setattr(wq, "REPROBE_SECONDS", 3600)
    batches = [wq.Batch(f"b{n}", "g6", "p", {}, tmp_path / f"b{n}.json", lambda r: "") for n in range(3)]
    (tmp_path / "b0.json").write_text(json.dumps({"reply": {}}))
    led = usage.ledger(tmp_path / "usage.csv")
    result = wq.run(batches, led, wq.Settings(codex_workers=1, claude_workers=2), tmp_path / "status.csv")
    assert result["ok"]
    assert result["skipped"] == 1
    assert result["by_writer"]["claude"] == 2
    assert calls[0] == "codex"
    assert json.loads((tmp_path / "b1.json").read_text())["writer"] == "claude"


def test_version_swap_replaces_whole_values_only() -> None:
    text = "Rent £1,285, due on the 8th. Break after 8 months. Ends 11 February."
    text, count = assemble.swap(text, "8", "22")
    assert count == 2
    assert text == "Rent £1,285, due on the 22nd. Break after 22 months. Ends 11 February."
    assert assemble.swap(text, "Feb", "Mar")[1] == 0


def test_gmail_thread_ids_never_pass_luhn() -> None:
    for value in range(10**18, 10**18 + 200):
        fixed = int(assemble.not_card_hex(format(value, "016x")), 16)
        assert not assemble.luhn_valid(str(fixed))

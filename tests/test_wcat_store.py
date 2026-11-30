from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from wcatbench.core.errors import PermanentError
from wcatbench.core.types import Record
from wcatbench.stores import wcat

STARTED = datetime(2026, 11, 30, tzinfo=UTC)


class Done:
    def __init__(self, reply: dict[str, Any], code: int = 0) -> None:
        self.stdout, self.returncode, self.stderr = json.dumps(reply), code, ""


class FakeWcat:
    """Answers each wcat command by its first words, and records every call."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.imports = iter([{"complete": False, "remaining": 1}, {"complete": True, "remaining": 0}])
        self.memories = 0

    def __call__(self, argv: list[str], **_: Any) -> Done:
        if argv[0] == "/usr/bin/script":
            argv = argv[2].split()
        args = [a for a in argv if not a.startswith("--wcat-dispatch") and not a.endswith("wcat-wirecat")]
        self.calls.append(args)
        words = " ".join(args[:4])
        if "messages import" in words:
            return Done({"item": next(self.imports)})
        if words.startswith("memories add"):
            self.memories += 1
            return Done({"item": {"ref": f"memory:{self.memories}", "status": "confirmed"}})
        if words.startswith("search all"):
            return Done({"items": [{"ref": next(iter(self.refs)), "kind": "message"}, {"ref": "msg:other"}]})
        if words.startswith("conversations embed") or "conversations embed" in words:
            return Done({"item": {"left": [], "messages": {"left": 0}}})
        if words.startswith("sync"):
            return Done({"item": {"mail_embedded": {"left": False}}})
        return Done({"item": {}})

    refs: ClassVar[dict[str, str]] = {}


def record(key: str, kind: str, text: str, **extra: Any) -> Record:
    return Record(id=key, kind=kind, timestamp="2026-07-02T17:17:00+00:00", text=text, **extra)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[wcat.WcatStore, FakeWcat]:
    fake = FakeWcat()
    monkeypatch.setattr(wcat.subprocess, "run", fake)
    monkeypatch.setattr(wcat.WcatStore, "map_notes", lambda self: None)
    target = wcat.WcatStore(owner="Maren Dovik", address="maren.dovik@gmail.com", bin_dir=Path("/bin"))
    target.open("pilot", tmp_path, STARTED)
    return target, fake


def describe_wcat_store() -> None:
    def it_imports_each_kind_natively_with_opaque_ids(store: tuple[wcat.WcatStore, FakeWcat]) -> None:
        target, fake = store
        target.ingest(
            [
                record("key-chat", "message", "My flight goes to Porto.", author="Maren Dovik", thread="Dario Vance"),
                record(
                    "key-mail", "mail", "Outbound.", author="Brightwing", thread="t1", metadata={"subject": "Booked"}
                ),
                record("key-note", "notes", "The club meets on Tuesdays.", author="Maren Dovik"),
            ]
        )
        chats = json.loads((target.inbox / "chats.json").read_text())
        assert chats["synthetic"] is True
        assert chats["messages"][0]["senderId"] == wcat.ACCOUNT_ID
        mbox = (target.inbox / "mail.mbox").read_text()
        assert "Subject: =?utf-8?q?Booked?=" in mbox
        assert "Message-ID: <" in mbox
        for key in ("key-chat", "key-mail", "key-note"):
            assert key not in json.dumps(chats["messages"]) + mbox.split("\n\n")[0]
        note = (target.inbox / "notes" / "the-club-meets-on-tuesdays.md").read_text()
        assert note.startswith("---\ndate: 2026-07-02")
        assert sum(call[:4] == ["mail", "bench", "messages", "import"] for call in fake.calls) == 2
        assert next(c for c in fake.calls if "store" in c)[:4] == ["tg", "bench", "store", "import"]

    def it_writes_memories_as_the_owner_and_links_the_one_they_replace(
        store: tuple[wcat.WcatStore, FakeWcat],
    ) -> None:
        target, fake = store
        target.ingest(
            [
                record("e", "message", "I buy beans at Kestrel.", author="Maren Dovik", thread="Dario Vance"),
                record("m1", "memory", "Maren buys beans at Kestrel.", metadata={"evidence": "e"}),
                record("m2", "memory", "Maren buys at Ottoline.", metadata={"evidence": "e", "supersedes": "m1"}),
            ]
        )
        adds = [c for c in fake.calls if c[:2] == ["memories", "add"]]
        assert "--supersedes" not in adds[0]
        assert adds[1][adds[1].index("--supersedes") + 1] == "memory:1"
        assert any(a.startswith("--json=") for a in adds[0])

    def it_refuses_a_memory_without_stored_evidence(store: tuple[wcat.WcatStore, FakeWcat]) -> None:
        target, _ = store
        with pytest.raises(PermanentError, match="needs --evidence"):
            target.ingest([record("m1", "memory", "Maren buys beans at Kestrel.", metadata={"evidence": "x"})])

    def it_maps_hits_back_to_record_keys(store: tuple[wcat.WcatStore, FakeWcat]) -> None:
        target, _ = store
        target.ingest([record("a", "message", "My flight goes to Porto.", author="Maren Dovik", thread="Dario")])
        FakeWcat.refs = {target.state["keys"]["a"]: "a"}
        hits = target.search("flight", 20)
        assert hits[0].keys == ("a",)
        assert hits[1].keys == ()

    def it_finds_the_reply_after_progress_lines() -> None:
        assert wcat.last_json('{"event":"progress"}\n{"item":{"ok":1}}\n') == {"item": {"ok": 1}}

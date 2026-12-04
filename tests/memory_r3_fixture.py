"""A hand-made memory-r3 data folder in the contract's schemas: a few records of every kind, a DST day (29 March and
26 October), a recurring series with an override and a cancelled instance, a document version chain with a copy, a
Telegram and a mail reply chain, and a 10x size that adds whole units to 1x."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

OWNER = {
    "id": "owner",
    "key": "owner",
    "name": "Hannah Doyle",
    "relation": "self",
    "accounts": {
        "email": {"work": "hannah.doyle@corvane.example", "personal": "hannah.doyle@mailbox.example"},
        "phone": "+44 7700 900123",
        "telegram_id": 7041,
        "slack_user_id": {"work": "U07HD0001", "community": "U09HD0042"},
        "whatsapp_name": "Hannah Doyle",
    },
}
SAM = {
    "id": "p-sam",
    "key": "p-sam",
    "name": "Sam Reed",
    "relation": "colleague",
    "accounts": {
        "email": {"work": "sam.reed@corvane.example"},
        "phone": "+44 7700 900456",
        "telegram_id": 5521,
        "slack_user_id": {"work": "U07SR0002"},
        "whatsapp_name": "Sam Reed",
    },
}
PRIYA = {
    "id": "p-priya",
    "key": "p-priya",
    "name": "Priya Nair",
    "relation": "friend",
    "accounts": {
        "email": {"personal": "priya.n@mailbox.example"},
        "phone": "+44 7700 900789",
        "whatsapp_name": "Priya",
    },
}


def rec(rid: str, unit: str, kind: str, sub: str, account: str, ts: str, text: str, **extra: Any) -> dict[str, Any]:
    meta = extra.pop("metadata", {})
    return {
        "id": rid,
        "unit": unit,
        "slot": extra.pop("slot", 0),
        "kind": kind,
        "sub": sub,
        "account": account,
        "timestamp": ts,
        "text": text,
        "author": extra.pop("author", "Hannah Doyle"),
        "author_id": extra.pop("author_id", "owner"),
        "source": extra.pop("source", ""),
        "thread": extra.pop("thread", unit),
        "reply_to": extra.pop("reply_to", None),
        "size": extra.pop("size", "1x"),
        "writer": "script",
        "metadata": meta,
    }


def records() -> list[dict[str, Any]]:
    tg = {"chat_id": 1882736451, "chat_type": "private_supergroup"}
    out = [
        # Telegram: a reply chain across the spring DST change (01:00 GMT -> 02:00 BST on 2026-03-29).
        rec(
            "a1b2c3d4e5",
            "u-message-1",
            "message",
            "telegram",
            "telegram",
            "2026-03-29T00:30:00+00:00",
            "Anyone up for the long run tomorrow? Route is on https://club.example/r/77",
            author="Sam Reed",
            author_id="p-sam",
            source="Riverside Runners",
            metadata={"native": tg | {"message_id": 311, "from_id": "user5521"}},
        ),
        rec(
            "b2c3d4e5f6",
            "u-message-1",
            "message",
            "telegram",
            "telegram",
            "2026-03-29T02:30:00+01:00",
            "count me in, 7:40 at the bridge",
            slot=1,
            reply_to="a1b2c3d4e5",
            source="Riverside Runners",
            metadata={"native": tg | {"message_id": 312, "from_id": "user7041", "edited": "2026-03-29T02:31:00+01:00"}},
        ),
        rec(
            "c3d4e5f6a7",
            "u-message-1",
            "message",
            "telegram",
            "telegram",
            "2026-03-29T02:35:10+01:00",
            "",
            slot=2,
            author="Sam Reed",
            author_id="p-sam",
            source="Riverside Runners",
            metadata={
                "native": tg
                | {"message_id": 313, "from_id": "user5521", "media": {"type": "file", "file_name": "route-map.pdf"}}
            },
        ),
        # Slack: a thread.
        rec(
            "d4e5f6a7b8",
            "u-message-2",
            "message",
            "slack-work",
            "slack-work",
            "2026-10-26T09:05:00+00:00",
            "Deploy of the billing service is moving to Thursday",
            author="Sam Reed",
            author_id="p-sam",
            source="ops",
            metadata={
                "native": {
                    "team_id": "T07CV",
                    "channel_id": "C07OPS1",
                    "channel_name": "ops",
                    "channel_type": "channel",
                    "ts": "1793005500.000100",
                    "thread_ts": None,
                    "user_id": "U07SR0002",
                }
            },
        ),
        rec(
            "e5f6a7b8c9",
            "u-message-2",
            "message",
            "slack-work",
            "slack-work",
            "2026-10-26T09:07:30+00:00",
            "ok, I'll tell the support leads",
            slot=1,
            reply_to="d4e5f6a7b8",
            source="ops",
            metadata={
                "native": {
                    "team_id": "T07CV",
                    "channel_id": "C07OPS1",
                    "channel_name": "ops",
                    "channel_type": "channel",
                    "ts": "1793005650.000200",
                    "thread_ts": "1793005500.000100",
                    "user_id": "U07HD0001",
                }
            },
        ),
        # WhatsApp: one Android chat, one iPhone chat (zip).
        rec(
            "f6a7b8c9d0",
            "u-message-3",
            "message",
            "whatsapp",
            "whatsapp",
            "2026-03-29T08:15:00+01:00",
            "Kids are with their dad this weekend",
            author="Priya",
            author_id="p-priya",
            source="Priya",
            metadata={"native": {"zip": False}},
        ),
        rec(
            "a7b8c9d0e1",
            "u-message-3",
            "message",
            "whatsapp",
            "whatsapp",
            "2026-03-29T08:17:00+01:00",
            "Lovely, coffee Saturday then?\nSay 10?",
            slot=1,
            source="Priya",
            metadata={"native": {"zip": False}},
        ),
        rec(
            "b8c9d0e1f2",
            "u-message-4",
            "message",
            "whatsapp",
            "whatsapp",
            "2025-10-26T01:30:00+00:00",
            "Swim lessons move to Wednesdays from March",
            author="Priya",
            author_id="p-priya",
            source="School parents",
            metadata={"native": {"zip": True}},
        ),
        # Mail: a human thread with a reply, an automated mail with a PDF invoice.
        rec(
            "c9d0e1f2a3",
            "u-mail-1",
            "mail",
            "work",
            "mail-work",
            "2026-03-27T16:02:00+00:00",
            "Hi Hannah,\n\nThe vendor quote came in at 4,800. Can you approve by Monday?\n\nSam",
            author="Sam Reed",
            author_id="p-sam",
            source="Inbox",
            metadata={
                "subject": "Vendor quote",
                "to": ["hannah.doyle@corvane.example"],
                "cc": [],
                "labels": ["Inbox", "Important"],
                "mail_type": "human",
                "native": {
                    "gmail_id": "18e2a4c1f0b3d5e7",
                    "thrid": "18e2a4c1f0b3d5e7",
                    "message_id": "<k3J9x2@mail.corvane.example>",
                    "in_reply_to": None,
                    "references": [],
                    "from_address": "sam.reed@corvane.example",
                },
            },
        ),
        rec(
            "d0e1f2a3b4",
            "u-mail-1",
            "mail",
            "work",
            "mail-work",
            "2026-03-30T08:44:00+01:00",
            "Sorry, it's 4,200 after the discount. Approved.\n\nHannah",
            slot=1,
            reply_to="c9d0e1f2a3",
            source="Sent",
            metadata={
                "subject": "Re: Vendor quote",
                "to": ["sam.reed@corvane.example"],
                "cc": ["ops-leads@corvane.example"],
                "labels": ["Sent"],
                "mail_type": "human",
                "native": {
                    "gmail_id": "18e2b7d9a1c4e6f8",
                    "thrid": "18e2a4c1f0b3d5e7",
                    "message_id": "<p8Qz1m@mail.corvane.example>",
                    "in_reply_to": "<k3J9x2@mail.corvane.example>",
                    "references": ["<k3J9x2@mail.corvane.example>"],
                    "from_address": "hannah.doyle@corvane.example",
                },
            },
        ),
        rec(
            "e1f2a3b4c5",
            "u-mail-2",
            "mail",
            "personal",
            "mail-personal",
            "2026-05-02T07:10:00+01:00",
            "Your invoice for April is ready. Amount due: 32.40 GBP. Thank you for choosing Brightwave Energy.",
            author="Brightwave Energy",
            author_id="auto:brightwave",
            source="Inbox",
            metadata={
                "subject": "Your April invoice",
                "to": ["hannah.doyle@mailbox.example"],
                "labels": ["Inbox", "Category Updates"],
                "mail_type": "auto",
                "native": {
                    "gmail_id": "18f3c5e7a9b1d2f4",
                    "thrid": "18f3c5e7a9b1d2f4",
                    "message_id": "<inv-q7W2@mail.brightwave.example>",
                    "from_address": "billing@brightwave.example",
                    "attachments": [
                        {
                            "filename": "Invoice-April.pdf",
                            "format": "pdf",
                            "text": "# Invoice\n\nMeter reading 48213. Total 32.40 GBP.",
                        }
                    ],
                },
            },
        ),
    ]
    out += calendar_records() + document_records() + other_records()
    return out


def calendar_records() -> list[dict[str, Any]]:
    base = {"calendar_name": "Hannah Doyle", "organizer": "hannah.doyle@corvane.example"}
    return [
        rec(
            "f2a3b4c5d6",
            "u-calendar-1",
            "calendar",
            "work",
            "calendar-work",
            "2026-03-05T09:30:00+00:00",
            "Weekly support sync\nAgenda in the ops doc",
            source="Hannah Doyle",
            metadata={
                "rrule": "FREQ=WEEKLY;BYDAY=TH",
                "status": "CONFIRMED",
                "location": "Room 3",
                "attendees": ["sam.reed@corvane.example"],
                "native": base
                | {
                    "uid": "4q8vm2kd7c1h0r5e9t3b6n2a1s@google.com",
                    "recurrence_id": None,
                    "sequence": 1,
                    "exdate": ["2026-04-02T09:30:00+01:00"],
                    "end": "2026-03-05T10:00:00+00:00",
                    "all_day": False,
                },
            },
        ),
        rec(
            "a3b4c5d6e7",
            "u-calendar-1",
            "calendar",
            "work",
            "calendar-work",
            "2026-04-10T11:00:00+01:00",
            "Weekly support sync\nMoved to Friday this week",
            slot=1,
            source="Hannah Doyle",
            metadata={
                "status": "CONFIRMED",
                "location": "Room 3",
                "attendees": ["sam.reed@corvane.example"],
                "native": base
                | {
                    "uid": "4q8vm2kd7c1h0r5e9t3b6n2a1s@google.com",
                    "recurrence_id": "2026-04-09T09:30:00+01:00",
                    "sequence": 2,
                    "end": "2026-04-10T11:30:00+01:00",
                    "all_day": False,
                },
            },
        ),
        rec(
            "b4c5d6e7f8",
            "u-calendar-1",
            "calendar",
            "work",
            "calendar-work",
            "2026-04-16T09:30:00+01:00",
            "Weekly support sync",
            slot=2,
            source="Hannah Doyle",
            metadata={
                "status": "CANCELLED",
                "attendees": ["sam.reed@corvane.example"],
                "native": base
                | {
                    "uid": "4q8vm2kd7c1h0r5e9t3b6n2a1s@google.com",
                    "recurrence_id": "2026-04-16T09:30:00+01:00",
                    "sequence": 3,
                    "end": "2026-04-16T10:00:00+01:00",
                    "all_day": False,
                },
            },
        ),
        rec(
            "c5d6e7f8a9",
            "u-calendar-2",
            "calendar",
            "family",
            "calendar-family",
            "2026-03-29T00:00:00+00:00",
            "Riverside 10k",
            source="Family",
            metadata={
                "status": "CONFIRMED",
                "location": "Riverside Park",
                "native": {
                    "calendar_name": "Family",
                    "uid": "7hd2k9q1m4c8v0b3n6x5z2a7lp@google.com",
                    "recurrence_id": None,
                    "sequence": 0,
                    "end": "2026-03-30T00:00:00+01:00",
                    "all_day": True,
                },
            },
        ),
    ]


CHAIN = """# Budget FY26

Summary of the support budget.

| Line | Amount |
|---|---|
| Tooling | {tooling} |
| Training | 2,400 |
"""


def document_records() -> list[dict[str, Any]]:
    out = []
    for n, (name, tooling, ts) in enumerate(
        [
            ("Budget FY26 v1.xlsx", "18,000", "2026-02-02T10:00:00+00:00"),
            ("Budget FY26 v2.xlsx", "17,200", "2026-02-09T15:20:00+00:00"),
            ("Budget FY26 FINAL.xlsx", "16,500", "2026-02-16T09:10:00+00:00"),
            ("Budget FY26 FINAL (1).xlsx", "16,500", "2026-02-16T09:12:00+00:00"),
        ]
    ):
        out.append(
            rec(
                f"d6e7f8a9b{n}",
                "u-document-1",
                "document",
                "drive",
                "drive",
                ts,
                CHAIN.format(tooling=tooling),
                slot=n,
                source="Drive",
                metadata={
                    "filename": name,
                    "format": "xlsx",
                    "version_chain": "budget-fy26",
                    "version": n + 1,
                    "native": {"folder": "Finance/Budgets"},
                },
            )
        )
    body = (
        "# Vendor migration plan\n\nWe move ticketing to the new vendor in two waves.\n\n"
        "- Wave one: billing queue\n- Wave two: everything else\n\n## Risks\n\nData export may slip a week.\n"
    )
    for n, ext in enumerate(["docx", "pdf", "pptx", "md"]):
        out.append(
            rec(
                f"e7f8a9b0c{n}",
                f"u-document-{n + 2}",
                "document",
                "local" if ext == "md" else "drive",
                "local" if ext == "md" else "drive",
                f"2026-06-0{n + 1}T14:00:00+01:00",
                body,
                source="Drive",
                metadata={
                    "filename": f"Vendor migration plan.{ext}",
                    "format": ext,
                    "native": {"folder": "Projects" if ext != "md" else ""},
                },
            )
        )
    return out


def other_records() -> list[dict[str, Any]]:
    return [
        rec(
            "f8a9b0c1d2",
            "u-transcript-1",
            "transcript",
            "zoom",
            "zoom",
            "2026-03-26T14:00:07+00:00",
            "Hannah Doyle: Morning, um, so the migration.\nSam Reed: Yeah we're on track for wave one.\n"
            "Hannah Doyle: Great, uh, let's keep Thursday.",
            source="Zoom",
            metadata={"duration_s": 1500, "native": {"topic": "Migration check-in"}},
        ),
        rec(
            "a9b0c1d2e3",
            "u-transcript-2",
            "transcript",
            "phone-recorder",
            "phone-recorder",
            "2026-10-25T01:20:00+01:00",
            "Priya: Hi, it's me, about Saturday.\nHannah Doyle: Yes, ten is fine.",
            source="Recorder",
            metadata={"duration_s": 95, "native": {}},
        ),
        rec(
            "b0c1d2e3f4",
            "u-note-1",
            "note",
            "obsidian",
            "obsidian",
            "2026-03-29T21:00:00+01:00",
            "Long run done. Next: [[Riverside 10k]] plan.",
            source="Vault",
            metadata={"native": {"daily": True, "tags": ["running"]}},
        ),
        rec(
            "c1d2e3f4a5",
            "u-note-2",
            "note",
            "obsidian",
            "obsidian",
            "2026-04-02T19:30:00+01:00",
            "Pace plan for the 10k: 5:10 per km, negative split.",
            source="Vault",
            metadata={"title": "Riverside 10k", "native": {"folder": "Running", "tags": ["race"]}},
        ),
        rec(
            "d2e3f4a5b6",
            "u-task-1",
            "task",
            "tracker",
            "tracker",
            "2026-04-03T12:00:00+01:00",
            "Export ticket history before wave one.",
            source="Tracker",
            metadata={
                "title": "Export ticket history",
                "native": {
                    "key": "OPS-142",
                    "status": "In Progress",
                    "assignee": "Sam Reed",
                    "created": "2026-03-20T10:00:00+00:00",
                    "updated": "2026-04-03T12:00:00+01:00",
                    "comments": [{"author": "Sam Reed", "time": "2026-04-03T12:00:00+01:00", "text": "Half done."}],
                },
            },
        ),
        rec(
            "e3f4a5b6c7",
            "u-call-1",
            "call",
            "phone",
            "phone",
            "2026-03-29T09:12:00+01:00",
            "",
            source="Phone",
            author="Sam Reed",
            author_id="p-sam",
            metadata={
                "direction": "in",
                "duration_s": 48,
                "counterparty": "Sam Reed",
                "native": {"phone": "+44 7700 900456"},
            },
        ),
        rec(
            "f4a5b6c7d8",
            "u-call-1",
            "call",
            "phone",
            "phone",
            "2026-03-29T18:40:00+01:00",
            "",
            slot=1,
            source="Phone",
            metadata={
                "direction": "missed",
                "duration_s": 0,
                "counterparty": "Priya",
                "native": {"phone": "+44 7700 900789"},
            },
        ),
        rec(
            "a5b6c7d8e9",
            "u-payment-1",
            "payment",
            "bank-current",
            "bank-current",
            "2026-03-30T00:00:00+01:00",
            "BRIGHTWAVE ENERGY DD",
            source="Current Account",
            metadata={
                "amount": "32.40",
                "currency": "GBP",
                "direction": "out",
                "counterparty": "Brightwave Energy",
                "reference": "BW-449120",
                "native": {"type": "DD", "external_id": "tx-7q2w9e"},
            },
        ),
        rec(
            "b6c7d8e9f0",
            "u-payment-2",
            "payment",
            "card",
            "card",
            "2026-03-30T00:00:00+01:00",
            "RIVERSIDE RUNNERS CLUB FEE",
            source="Credit Card",
            metadata={
                "amount": "25.00",
                "currency": "GBP",
                "direction": "out",
                "counterparty": "Riverside Runners",
                "reference": "",
                "native": {"type": "POS", "external_id": "tx-3k8m1p"},
            },
        ),
    ]


def added_10x() -> list[dict[str, Any]]:
    """Whole added units, plus one added message in a Telegram chat 1x already has (a new chat-day unit)."""
    tg = {"chat_id": 1882736451, "chat_type": "private_supergroup"}
    return [
        rec(
            "0a1b2c3d4e",
            "u-message-9",
            "message",
            "telegram",
            "telegram",
            "2026-02-01T10:00:00+00:00",
            "New season kit is in",
            author="Sam Reed",
            author_id="p-sam",
            source="Riverside Runners",
            size="10x",
            metadata={"native": tg | {"message_id": 207, "from_id": "user5521"}},
        ),
        rec(
            "1b2c3d4e5f",
            "u-mail-9",
            "mail",
            "work",
            "mail-work",
            "2026-01-12T09:00:00+00:00",
            "Reminder: quarterly review notes are due.",
            author="Sam Reed",
            author_id="p-sam",
            source="Inbox",
            size="10x",
            metadata={
                "subject": "Quarterly review",
                "to": ["hannah.doyle@corvane.example"],
                "labels": ["Inbox"],
                "mail_type": "human",
                "native": {
                    "gmail_id": "18d0a1b2c3d4e5f6",
                    "thrid": "18d0a1b2c3d4e5f6",
                    "message_id": "<z1X8c@mail.corvane.example>",
                    "from_address": "sam.reed@corvane.example",
                },
            },
        ),
        # An added file named like a 1x one and older: the 1x file must keep its name at 10x.
        rec(
            "2c3d4e5f6a",
            "u-document-41",
            "document",
            "local",
            "local",
            "2026-02-20T18:00:00+00:00",
            "# Kitchen quotes\n\nAn older list from the first visit.",
            size="10x",
            metadata={
                "subject": "Kitchen quotes",
                "format": "docx",
                "version_label": "draft",
                "native": {"folder": "Documents/House"},
            },
        ),
    ]


def specs(all_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    units: dict[str, dict[str, Any]] = {}
    for r in all_records:
        unit = units.setdefault(
            r["unit"],
            {
                "unit": r["unit"],
                "kind": r["kind"],
                "account": r["account"],
                "sub": r["sub"],
                "container": None,
                "sizes": [],
                "pilot": False,
                "slots": [],
            },
        )
        for size in ["1x", "10x"] if r["size"] == "1x" else ["10x"]:
            if size not in unit["sizes"]:
                unit["sizes"].append(size)
        unit["slots"].append({"slot": r["slot"], "time": r["timestamp"], "native": r["metadata"].get("native", {})})
    return list(units.values())


def generator_shaped() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Units laid out as the generator's specs hold them: the record has its text and subject only; recipients and
    attendees as person ids, durations, status, version labels and comments sit in the spec slot (export enriches)."""
    gen_specs: list[dict[str, Any]] = [
        {
            "unit": "u-mail-40",
            "kind": "mail",
            "sub": "personal",
            "account": "personal",
            "container": "mbox-personal",
            "mail_type": "human",
            "sizes": ["1x", "10x"],
            "slots": [
                {
                    "slot": 0,
                    "id": "9a0b1c2d3e",
                    "time": "2026-05-11T19:05:00+01:00",
                    "author": "p-priya",
                    "to": ["owner"],
                    "cc": ["p-sam"],
                    "forward": True,
                    "attachment": {"format": "pdf", "filename": None},
                    "native": {
                        "gmail_id": "19a2b3c4d5e6f708",
                        "thrid": str(int("19a2b3c4d5e6f708", 16)),
                        "message_id": "<z8y7x6w5v4u3t2s1r0q9p8o7@mail.mailbox.example>",
                        "in_reply_to": None,
                        "references": [],
                    },
                }
            ],
        },
        {
            "unit": "u-calendar-40",
            "kind": "calendar",
            "sub": "family",
            "account": "calendar-family",
            "container": "cal-family",
            "series": True,
            "title": "Swimming - Ella",
            "rrule": "FREQ=WEEKLY;BYDAY=TH",
            "sizes": ["1x", "10x"],
            "slots": [
                {
                    "slot": 0,
                    "id": "8b9c0d1e2f",
                    "time": "2026-01-08T17:15:00+00:00",
                    "author": "owner",
                    "attendees": ["p-priya"],
                    "duration_min": 45,
                    "all_day": False,
                    "recurrence_id": None,
                    "native": {
                        "uid": "k2m4p6r8t0v2x4z6b8d0f2h4j6@gcal.example",
                        "recurrence_id": None,
                        "sequence": 0,
                        "exdate": ["2026-02-12T17:15:00+00:00"],
                        "calendar_name": "Family",
                    },
                },
                {
                    "slot": 1,
                    "id": "7c8d9e0f1a",
                    "time": "2026-02-19T18:15:00+00:00",
                    "author": "owner",
                    "attendees": ["p-priya"],
                    "duration_min": 45,
                    "all_day": False,
                    "recurrence_id": "2026-02-19T17:15:00+00:00",
                    "native": {
                        "uid": "k2m4p6r8t0v2x4z6b8d0f2h4j6@gcal.example",
                        "recurrence_id": "2026-02-19T17:15:00+00:00",
                        "sequence": 1,
                        "exdate": [],
                        "calendar_name": "Family",
                        "status": "CONFIRMED",
                    },
                },
            ],
        },
        {
            "unit": "u-document-40",
            "kind": "document",
            "sub": "local",
            "account": "local",
            "container": "docs-local",
            "format": "docx",
            "chain": True,
            "sizes": ["1x", "10x"],
            "slots": [
                {
                    "slot": n,
                    "id": rid,
                    "time": ts,
                    "author": "owner",
                    "version": n + 1,
                    "version_label": label,
                    "native": {"folder": "Documents/House"},
                }
                for n, (rid, ts, label) in enumerate(
                    [
                        ("6d7e8f9a0b", "2026-03-02T20:00:00+00:00", "draft"),
                        ("5e6f7a8b9c", "2026-03-09T21:30:00+00:00", "v2"),
                    ]
                )
            ],
        },
        {
            "unit": "u-task-40",
            "kind": "task",
            "sub": "tracker",
            "account": "tracker",
            "container": "tracker",
            "sizes": ["1x", "10x"],
            "slots": [
                {
                    "slot": 0,
                    "id": "4f5a6b7c8d",
                    "time": "2026-06-03T16:40:00+01:00",
                    "author": "owner",
                    "assignee": "p-sam",
                    "created": "2026-05-28T10:05:00+01:00",
                    "status": "review",
                    "comments": [{"author": "p-sam", "time": "2026-06-01T09:00:00+01:00"}],
                    "native": {"key": "OPS-1207"},
                }
            ],
        },
    ]
    gen_records = [
        rec(
            "9a0b1c2d3e",
            "u-mail-40",
            "mail",
            "personal",
            "personal",
            "2026-05-11T19:05:00+01:00",
            "Forwarding the pool timetable for the summer term, see the attached.",
            author="Priya Nair",
            author_id="p-priya",
            metadata={
                "subject": "Fwd: Summer pool timetable",
                "attachment_title": "Summer timetable",
                "attachment_text": "Lane swim Thursday 17:15",
            },
        ),
        rec(
            "8b9c0d1e2f",
            "u-calendar-40",
            "calendar",
            "family",
            "calendar-family",
            "2026-01-08T17:15:00+00:00",
            "Bring the green towel",
            metadata={"subject": "Swimming - Ella", "location": "Leisure centre"},
        ),
        rec(
            "7c8d9e0f1a",
            "u-calendar-40",
            "calendar",
            "family",
            "calendar-family",
            "2026-02-19T18:15:00+00:00",
            "Moved an hour later this week",
            slot=1,
            metadata={"subject": "Swimming - Ella", "location": "Leisure centre"},
        ),
        rec(
            "6d7e8f9a0b",
            "u-document-40",
            "document",
            "local",
            "local",
            "2026-03-02T20:00:00+00:00",
            "# Kitchen quotes\n\nThree quotes so far for the worktop.",
            metadata={"subject": "Kitchen quotes"},
        ),
        rec(
            "5e6f7a8b9c",
            "u-document-40",
            "document",
            "local",
            "local",
            "2026-03-09T21:30:00+00:00",
            "# Kitchen quotes\n\nFour quotes now, the oak worktop is the cheapest.",
            slot=1,
            metadata={"subject": "Kitchen quotes"},
        ),
        rec(
            "4f5a6b7c8d",
            "u-task-40",
            "task",
            "tracker",
            "tracker",
            "2026-06-03T16:40:00+01:00",
            "Customers on the old plan see the wrong renewal date in the portal.",
            metadata={
                "subject": "Renewal date wrong on legacy plan",
                "comments": [{"author": "p-sam", "time": "2026-06-01T09:00:00+01:00", "text": "Fix is in review."}],
            },
        ),
    ]
    return gen_records, gen_specs


def write(root: Path) -> Path:
    gen_records, gen_specs = generator_shaped()
    one = records() + gen_records
    ten = one + added_10x()
    world = {
        "people": [OWNER, SAM, PRIYA],
        "containers": [],
        "accounts": [
            {"account": "mail-work", "kind": "mail", "sub": "work", "address": "hannah.doyle@corvane.example"},
            {"account": "mail-personal", "kind": "mail", "sub": "personal", "address": "hannah.doyle@mailbox.example"},
        ],
    }
    (root / "world").mkdir(parents=True, exist_ok=True)
    (root / "world" / "world.json").write_text(json.dumps(world, indent=1))
    (root / "sealed").mkdir(exist_ok=True)
    shaped = {s["unit"] for s in gen_specs}
    all_specs = [s for s in specs(ten) if s["unit"] not in shaped] + gen_specs
    (root / "sealed" / "specs.jsonl").write_text("".join(json.dumps(s) + "\n" for s in all_specs))
    for size, rows in (("1x", one), ("10x", ten)):
        folder = root / "corpus" / size
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "corpus.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return root

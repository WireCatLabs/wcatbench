"""`assemble`: written batches + specs -> records (contract "Record"), `corpus/<size>/corpus.jsonl` and
`sealed/tags.jsonl`.

Script-made parts land here: automated mail from the G5 templates, payments and calls from their spec rows, mail
headers, quoted replies and signatures, document versions as script edits of the written first version (the late
value of a version fact replaces the early one), big documents' appended tables. Record ids are the spec slot ids,
native ids come from the spec; nothing is numbered by position, so a 1x record is the same at 10x (N6).

Metadata layout (agreed with r3-export): `native` = the slot's native ids as G2/G3 set them (plus what the record
needs: from_address, attachments, end, organizer, media, edited, comments with text); the other slot fields are
copied under their own names; writer fields (subject, title, location, tags, attachment) sit beside them.
"""

from __future__ import annotations

import json
import math
import random
import re
import string
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from wcatbench.datasets.memory_r3 import sealed_dir, write_sealed

if TYPE_CHECKING:
    from wcatbench.datasets.memory_r3.write import Context

STRAIGHT = {0x2019: "'", 0x2018: "'", 0x201C: '"', 0x201D: '"'}
SLOT_FIELDS = (
    "to",
    "cc",
    "attendees",
    "duration_min",
    "all_day",
    "duration_s",
    "direction",
    "amount",
    "currency",
    "counterparty",
    "reference",
    "type",
    "payment_type",
    "assignee",
    "created",
    "status",
    "comments",
    "media",
    "caption",
    "bot",
    "version",
    "version_label",
    "participants",
    "attachment",
    "quoted",
    "forward",
    "recurrence_id",
    "edited",
    "big",
    "copy_of_slot",
)
# Keys the realism checks (R1-R9) read on every record of a kind, so an absent value is explicit.
DEFAULTS: dict[str, dict[str, Any]] = {
    "message": {"edited": False, "media": None, "bot": False},
    "mail": {"attachments": []},
    "calendar": {"all_day": False, "recurrence_id": None, "exdate": [], "duration_min": 0},
    "document": {"copy_of": None},
    "payment": {"payment_type": "card"},
}
VERSION_SUFFIX = re.compile(r"[\s_-]*\(?(v\d+(\.\d+)?|version \d+|draft|final)\)?$", re.IGNORECASE)
SIGN_OFF = re.compile(
    r"^(best|thanks|thank you|cheers|kind regards|regards|many thanks|speak soon|ta)\b[^\n]{0,20}$", re.I | re.M
)
SIGN_OFFS = ("Thanks,", "Best,", "Cheers,", "Many thanks,", "Kind regards,", "Thanks", "Best wishes,", "Speak soon,")
SPOKEN_FILLERS = ("um, ", "erm, ", "uh, ", "so, um, ", "I mean, ", "you know, ", "er, ")
FILLER_WORDS = re.compile(r"\b(um+|uh+|erm+|er|hmm+|you know|i mean|sort of|kind of|like)\b", re.I)
FILLERS_PER_100 = 1.2
# A count a sender of that kind would print: a clinic books one or two people, an alerting tool counts incidents.
COUNT_RANGE = {
    "health": (1, 2),
    "booking": (1, 6),
    "invite": (4, 30),
    "school": (1, 3),
    "receipt": (1, 6),
    "delivery": (1, 5),
    "shipping": (1, 5),
    "saas_alert": (1, 40),
    "newsletter": (3, 12),
    "travel": (1, 4),
    "hr": (1, 10),
    "bank": (1, 5),
    "utility": (1, 3),
}
UNIT_FIELDS = ("rrule", "title", "format", "daily", "chain", "domain", "chat_type", "mail_type", "series", "sender")
# Only for a sender whose G5 vocabulary lacks a list; each sender normally names its own things (BUG-4).
FILLER = {
    "item": [
        "your order",
        "monthly plan",
        "account update",
        "booking",
        "subscription",
        "delivery",
        "statement",
        "service visit",
        "renewal",
        "ticket",
    ],
    "place": [
        "Harrowgate Road",
        "the Market Hall",
        "Station Approach",
        "Unit 4, Fenwick Park",
        "the Riverside Centre",
        "Mill Lane depot",
        "Elmfield House",
        "the Old Library",
    ],
    "text": [
        "no action needed",
        "please review",
        "reminder",
        "your request was received",
        "status updated",
        "scheduled maintenance",
        "new sign-in",
        "policy update",
    ],
}
AUTO_LOCAL = {
    "receipt": "receipts",
    "shipping": "dispatch",
    "booking": "bookings",
    "school": "office",
    "bank": "alerts",
    "saas_alert": "alerts",
    "newsletter": "news",
    "invite": "calendar",
    "travel": "trips",
    "utility": "billing",
    "health": "appointments",
    "delivery": "delivery",
    "subscription": "billing",
    "security": "security",
    "hr": "people",
}
SLOT_OF_TYPE = {
    "money": "amount",
    "date": "date",
    "time": "time",
    "place": "place",
    "count": "count",
    "person": "person",
}


def unit_writer_files(*dirs: Path) -> dict[str, dict[str, Any]]:
    """Unit id -> {writer, reply unit} from every finished G6 batch."""
    out: dict[str, dict[str, Any]] = {}
    for folder in dirs:
        for path in sorted(folder.glob("g6-*.json")):
            batch = json.loads(path.read_text())
            for unit in batch["reply"].get("units", []):
                out[str(unit.get("unit"))] = {"writer": batch["writer"], "reply": unit}
    return out


class Assembler:
    def __init__(
        self, ctx: Context, written: dict[str, dict[str, Any]], templates: dict[str, dict[str, Any]], seed: int
    ) -> None:
        self.ctx = ctx
        self.written = written
        self.templates = templates
        self.seed = seed
        self.owner = ctx.people["owner"]
        self.missing: list[str] = []
        self.misfit: list[dict[str, Any]] = []
        self.repointed = {"author": 0, "message_id": 0}
        # Key facts on automated mail that no G5 template lists in "carries" (the ledger changed after G5).
        self.uncarried = 0
        # A reply's "> " block repeats the record it quotes; lead ruling 2026-12-04: that reply is evidence too.
        self.quotes: dict[str, str] = {}
        self.carried: dict[str, list[str]] = {}

    # ---- helpers -------------------------------------------------------------------------------------------------
    def draw(self, *tag: Any) -> random.Random:
        return random.Random(":".join(str(t) for t in (self.seed, "assemble", *tag)))  # noqa: S311  # nosec B311

    def name(self, pid: str) -> str:
        if pid in self.ctx.senders:
            return str(self.ctx.senders[pid]["name"])
        return self.ctx.name(pid)

    def email(self, pid: str, account: str) -> str:
        person = self.ctx.people.get(pid, {})
        mails = person.get("accounts", {}).get("email", {}) or {}
        found = mails.get(account) or mails.get("work") or mails.get("personal")
        if found:
            return str(found)
        local = re.sub(r"[^a-z]+", ".", self.name(pid).lower()).strip(".") or "someone"
        return f"{local}@mailbox.example"

    @staticmethod
    def typed(text: str) -> str:
        """The writer's long dash and curly apostrophes came in some batches and not others, so a curly "'s" marked
        evidence in WhatsApp (GV-1 style, round 11). Straight ones also keep names like O'Brien matching."""
        text = text.replace(" — ", " - ").replace("—", "-")
        return text.translate(STRAIGHT)

    def base(
        self,
        spec: dict[str, Any],
        slot: dict[str, Any],
        text: str,
        author: str,
        writer: str,
        source: str,
        thread: str | None,
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {k: slot[k] for k in SLOT_FIELDS if k in slot}
        meta |= {k: spec[k] for k in UNIT_FIELDS if k in spec}
        meta["native"] = dict(slot.get("native") or {})
        if meta["native"].get("gmail_id"):
            meta["native"]["gmail_id"] = not_card_hex(meta["native"]["gmail_id"])
            meta["native"]["thrid"] = str(int(not_card_hex(format(int(meta["native"]["thrid"]), "016x")), 16))
        # Person ids are the generator's; the record shows names, as the apps do.
        if "assignee" in meta:
            meta["assignee"] = self.name(meta["assignee"])
        if "participants" in meta:
            meta["participants"] = [self.name(p) for p in meta["participants"]]
        for key, value in DEFAULTS.get(spec["kind"], {}).items():
            meta.setdefault(key, value)
        by_slot = {s["slot"]: s for s in spec["slots"]}
        reply = slot.get("reply_to_slot")
        return {
            "id": slot["id"],
            "unit": spec["unit"],
            "slot": slot["slot"],
            "kind": spec["kind"],
            "sub": spec["sub"],
            "account": spec["account"],
            "timestamp": slot["time"],
            # The writer's long dash sat in evidence more than in other text (a GV-1 style n-gram); people type "-".
            "text": self.typed(text) if writer != "script" else text,
            "author": author,
            "author_id": slot["author"],
            "source": source,
            "thread": thread,
            "reply_to": by_slot[reply]["id"] if reply is not None and reply in by_slot else None,
            "size": "1x" if "1x" in spec["sizes"] else "10x",
            "writer": writer,
            "metadata": meta,
        }

    # ---- per kind ------------------------------------------------------------------------------------------------
    def unit(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        kind = spec["kind"]
        if kind == "payment":
            return self.payments(spec)
        if kind == "call":
            return self.calls(spec)
        if kind == "mail" and spec.get("mail_type") == "auto":
            return self.auto_mail(spec)
        got = self.written.get(spec["unit"])
        if got is None:
            self.missing.append(spec["unit"])
            return []
        made: list[dict[str, Any]] = getattr(self, kind)(spec, got["reply"], got["writer"])
        return made

    def message(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        container = self.ctx.containers.get(spec["container"], {})
        texts = {int(m["slot"]): str(m["text"]) for m in reply.get("messages", [])}
        out = []
        for slot in spec["slots"]:
            native = slot.get("native") or {}
            if spec["sub"].startswith("slack"):
                thread = native.get("thread_ts") or native.get("channel_id")
            elif spec["sub"] == "telegram":
                thread = str(native.get("chat_id"))
            else:
                thread = str(container.get("title"))
            author = self.name(slot["author"]) if slot["author"] != "channel" else str(container.get("title"))
            rec = self.base(
                spec, slot, texts.get(slot["slot"], ""), author, writer, str(container.get("title")), thread
            )
            rec["metadata"]["chat_type"] = spec.get("chat_type")
            if slot.get("media"):
                rec["metadata"]["native"]["media"] = slot["media"]
            if slot.get("edited"):
                edited = datetime.fromisoformat(slot["time"]) + timedelta(minutes=self.draw(slot["id"]).randint(1, 4))
                rec["metadata"]["native"]["edited"] = edited.isoformat(timespec="seconds")
            out.append(rec)
        return out

    def mail(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        account = spec["account"]
        msgs = {int(m["slot"]): m for m in reply.get("messages", [])}
        subject = str(reply.get("subject") or "(no subject)").strip()
        out: list[dict[str, Any]] = []
        for slot in spec["slots"]:
            m = msgs.get(slot["slot"], {})
            body = str(m.get("text", "")).rstrip()
            rnd = self.draw("sign-off", slot["id"])
            if body and not SIGN_OFF.search(body[-200:]) and rnd.random() < 0.8:
                # R5: 0.36 of human mail ended with a sign-off (target >= 0.4); most people sign most mail.
                first = self.name(slot["author"]).split()[0]
                body += f"\n\n{rnd.choice(SIGN_OFFS)}\n{first}"
            sent = slot["author"] == "owner"
            if sent and account == "work":
                body += (
                    f"\n\n--\n{self.owner['name']}\nHead of Customer Operations, {self.ctx.world['employer']['name']}"
                )
            if slot.get("quoted") and out:
                prev = out[-1]
                self.quotes[slot["id"]] = prev["id"]
                when = datetime.fromisoformat(prev["timestamp"])
                quoted = "\n".join("> " + line if line else ">" for line in prev["text"].splitlines())
                body += (
                    f"\n\nOn {when:%a}, {when.day} {when:%b %Y} at {when:%H:%M}, {prev['author']} "
                    f"<{prev['metadata']['native']['from_address']}> wrote:\n{quoted}"
                )
            prefix = "" if slot["slot"] == 0 else "Re: "
            if slot.get("forward"):
                prefix = "Fwd: "
            rec = self.base(
                spec,
                slot,
                body,
                self.name(slot["author"]),
                writer,
                "Sent" if sent else "Inbox",
                slot["native"].get("thrid"),
            )
            meta = rec["metadata"]
            meta["subject"] = prefix + subject
            meta["to"] = [self.email(p, account) for p in slot.get("to", [])]
            meta["cc"] = [self.email(p, account) for p in slot.get("cc", [])]
            meta["labels"] = (
                ["Sent"] if sent else ["Inbox"] + (["Important"] if self.draw(slot["id"]).random() < 0.2 else [])
            )
            meta["mail_type"] = "human"
            meta["native"]["from_address"] = self.email(slot["author"], account)
            if slot.get("attachment"):
                fmt = slot["attachment"]["format"]
                title = str(m.get("attachment_title") or "Attachment").strip()
                meta["attachment_title"] = title
                meta["attachment_text"] = str(m.get("attachment_text", ""))
                meta["attachments"] = meta["native"]["attachments"] = [
                    {"filename": f"{safe_name(title)}.{fmt}", "format": fmt, "text": meta["attachment_text"]}
                ]
            out.append(rec)
        return out

    def auto_mail(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        sender = self.ctx.senders[spec["sender"]]
        slot = spec["slots"][0]
        own = self.templates.get(sender["id"]) or {}
        options = own.get("templates") or []
        if not options:
            self.missing.append(spec["unit"])
            return []
        keys = self.key_values(slot)
        wanted = {k["slot"] for k in keys}
        known = set().union(*(t.get("carries") or [] for t in options))

        def fits(template: dict[str, Any], slots: set[str], strict: bool = True) -> bool:
            if not slots <= set(template["slots"]):
                return False
            for key in keys:
                if strict and key["key"] in known and key["key"] not in (template.get("carries") or []):
                    return False
                if key["slot"] == "text" and not text_fits(key["shown"], template):
                    return False
                if not unit_fits(key["key"], template):
                    return False
            return True

        choose = wanted
        if not wanted:
            # An organisation's evidence mail needs a template with the value's slot, mostly {amount}; all other mail
            # picks templates the same way, or "£" alone told evidence apart (GV-1 mail.auto 0.86, round 10), and
            # service mail had 6.6 digits against evidence's 10.5 (full 1x). A service sender keeps to the slots of
            # its main template, or R4's within-sender similarity falls (0.74 -> 0.32 on the scratch 1x).
            slots: tuple[str, ...] = ("amount", "amount", "amount", "date", "time", "text")
            if not sender["id"].startswith("ms-org-"):
                slots = tuple(s for s in slots if s in options[0]["slots"]) or slots
            choose = {self.draw("org-slot", slot["id"]).choice(slots)}
        fitting = [t for t in options if fits(t, choose)] or [t for t in options if fits(t, wanted)]
        if not fitting:
            # G5 carried the key only in templates whose wording contradicts the value: any template that fits it.
            fitting = [t for t in options if fits(t, wanted, strict=False)]
            self.uncarried += len(keys)
        if not fitting:
            # Every non-background entry is a key statement; a record without its value would carry a false tag.
            self.misfit.append({"unit": spec["unit"], "sender": sender["id"], "slots": sorted(wanted)})
            return []
        if any(k["slot"] == "time" and not k["shown"][:1].isdigit() for k in keys):
            # A time with its own weekday ("Tuesday 08:00") next to a filled date names two days.
            fitting = [t for t in fitting if "date" not in t["slots"]] or fitting
        if sender["id"].startswith("ms-org-"):
            fitting = [t for t in fitting if "item" in t["slots"]] or fitting
        # A sender sends mostly one kind of mail (R4: consecutive mails of a sender share >= half their trigrams), so
        # 19 in 20 use its main template when the values fit it, and the rest spread over the others.
        draw = float(slot.get("template_draw", 0.0))
        main = draw < 0.95 and options[0] in fitting and options[0].get("kind") != "cancellation"
        own_mail = sender["id"].startswith("ms-org-") and not keys
        if own_mail:
            # An organisation's evidence sits in the template that carries the key (main template in 0.18 of
            # evidence against 0.67 of other mail, cancellations 0.25 against 0.03): its other mail spreads the same.
            pick = self.draw("org-template", slot["id"])
            main = main and pick.random() < ORG_MAIN
            cancels = [t for t in options if t.get("kind") == "cancellation"]
            if cancels and pick.random() < ORG_CANCEL:
                fitting = cancels
        template = options[0] if main else fitting[int(draw * 997) % len(fitting)]
        fills = self.auto_values(slot, sender, own.get("vocabulary") or {}, template)
        fills |= {k["slot"]: k["shown"] for k in keys}
        weekday = next((k["shown"].split()[0] for k in keys if k["slot"] == "time" and " " in k["shown"]), None)
        if weekday in WEEKDAYS and "date" not in wanted:
            sent = datetime.fromisoformat(slot["time"])
            ahead = (WEEKDAYS.index(weekday) - sent.weekday()) % 7 or 7
            fills["date"] = date_text(sent + timedelta(days=ahead), KEY_DATE_STYLE)
        subject = tidy(fill(template["subject"], fills))
        body = tidy(fill(template["body"], fills))
        rec = self.base(spec, slot, body, str(sender["name"]), "script", "Inbox", slot["native"].get("thrid"))
        # BUG-6: the visible sender is the author and owns the Message-ID domain. G2/G3 should already agree, so a
        # disagreement is counted in the summary, not silently kept.
        if rec["author_id"] != sender["id"]:
            self.repointed["author"] += 1
            rec["author_id"] = sender["id"]
        message_id = str(rec["metadata"]["native"].get("message_id") or "")
        domain = f"@mail.{sender['domain']}.example>"
        if "@mail." in message_id and not message_id.endswith(domain):
            self.repointed["message_id"] += 1
            rec["metadata"]["native"]["message_id"] = message_id.split("@mail.")[0] + domain
        meta = rec["metadata"]
        meta["subject"] = subject
        meta["to"] = [self.email("owner", spec["account"])]
        meta["cc"] = []
        meta["mail_type"] = "auto"
        meta["template"] = template["id"]
        category = sender.get("category")
        meta["labels"] = [
            "Inbox",
            "Category Promotions" if category in ("newsletter", "subscription") else "Category Updates",
        ]
        meta["native"]["from_address"] = f"{AUTO_LOCAL.get(str(category), 'no-reply')}@{sender['domain']}.example"
        meta["native"]["html"] = True
        return [rec]

    def key_values(self, slot: dict[str, Any]) -> list[dict[str, str]]:
        """The slot's key facts: the placeholder each needs, its G5 key and its value exactly as `show_value` gives
        it, so the key finds it."""
        from wcatbench.datasets.memory_r3.write import show_value

        out = []
        for entry in slot["facts"]:
            if entry["role"] == "background":
                continue
            fact = self.ctx.facts[entry["fact"]]
            name = key_slot(fact, slot["time"])
            out.append(
                {"slot": name, "key": f"{fact['attribute']}:{name}", "shown": show_value(fact["value"], self.ctx)}
            )
        return out

    def key_times(self, sender_id: str) -> set[str]:
        """Key time values of the matters whose organisation is this sender."""
        if not hasattr(self, "_key_times"):
            from wcatbench.datasets.memory_r3 import senders as senders_mod

            by_org: dict[str, set[str]] = defaultdict(set)
            arcs = getattr(self.ctx, "arcs", {})
            org_of = {a: senders_mod.arc_org(self.ctx.world, arc) for a, arc in arcs.items()}
            for fact in self.ctx.facts.values():
                org = org_of.get(fact.get("arc") or "")
                if org and fact["value"]["type"] == "time" and fact["shape"] not in ("background", "closed_world"):
                    by_org["ms-org-" + org.removeprefix("org-")].add(str(fact["value"]["v"])[:5])
            self._key_times = by_org
        return self._key_times.get(sender_id, set())

    def auto_values(
        self, slot: dict[str, Any], sender: dict[str, Any], vocabulary: dict[str, Any], template: dict[str, Any]
    ) -> dict[str, str]:
        """Filler from the template's own lists and ranges (a status that fits a receipt, places that fit a
        workshop), else the sender's vocabulary. The item stays the sender's own word: subject names are how the
        owner speaks of a matter ("Your knee is booked"), not how a clinic's system words it."""
        rnd = self.draw(slot["id"])
        sent = datetime.fromisoformat(slot["time"])
        people = [p for p in self.ctx.people.values() if p.get("relation") not in ("crowd", "self")]
        low = template.get("amount_low") or vocabulary.get("amount_low") or 5.0
        high = template.get("amount_high") or vocabulary.get("amount_high") or 120.0
        count_low, count_high = template.get("count_low") or 0, template.get("count_high") or 0
        if not 1 <= count_low <= count_high:
            count_low, count_high = COUNT_RANGE.get(str(sender.get("category")), (1, 12))
        # Key dates are written as show_value writes them ("Tuesday 3 March 2026"), so filler dates are too: weekday
        # names marked evidence (0.55 of evidence, 0.25 of other mail on the scratch 1x, round 17).
        style = KEY_DATE_STYLE
        clock = f"{rnd.randint(8, 18):02d}:{rnd.choice(('00', '15', '30', '45'))}"
        if clock in self.key_times(sender["id"]):
            # A drawn time equal to a key time of the sender's own matters read as a leak of it (A1: f0852 17:45 in
            # two Acorn mails, full 1x); the next free quarter hour keeps the stream.
            quarters = [f"{h:02d}:{m}" for h in range(8, 19) for m in ("00", "15", "30", "45")]
            free = [c for c in quarters if c not in self.key_times(sender["id"])]
            clock = ([c for c in free if c > clock] or free or [clock])[0]
        if "date" not in template["slots"] and rnd.random() < TIME_WEEKDAY:
            clock = f"{WEEKDAYS[(sent + timedelta(days=rnd.randint(1, 7))).weekday()]} {clock}"

        def word(key: str) -> str:
            # A sender mostly mails about the same thing (one subscription, one standing order); R4's within-sender
            # similarity was 0.43 against >= 0.5 when every mail drew a fresh item.
            options = template.get(key) or vocabulary.get(key) or FILLER[key]
            own = options[self.draw(sender["id"], template["id"], key).randrange(len(options))]
            return str(own if rnd.random() < 0.85 else rnd.choice(options))

        return {
            "first_name": self.owner["name"].split()[0],
            "date": date_text(sent + timedelta(days=rnd.randint(1, 20)), style),
            "date_past": date_text(sent - timedelta(days=rnd.randint(1, 20)), style),
            "time": clock,
            "amount": money_text(price(rnd, float(low), float(high))),
            "item": word("item"),
            "place": word("place"),
            "ref": "".join(rnd.choice(string.ascii_uppercase + string.digits) for _ in range(8)),
            "count": str(rnd.randint(count_low, count_high)),
            "person": str(rnd.choice(people)["name"]),
            "text": word("text"),
        }

    def calendar(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        events = {int(e["slot"]): e for e in reply.get("events", [])}
        cal = "Work" if spec["sub"] == "work" else "Family"
        out = []
        for slot in spec["slots"]:
            e = events.get(slot["slot"], {})
            title = str(spec.get("title") or e.get("title") or "Event")
            description = str(e.get("description", "")).strip()
            rec = self.base(
                spec,
                slot,
                title + (f"\n{description}" if description else ""),
                self.owner["name"],
                writer,
                cal,
                slot["native"].get("uid"),
            )
            meta = rec["metadata"]
            start = datetime.fromisoformat(slot["time"])
            minutes = slot.get("duration_min") or 0
            all_day = bool(slot.get("all_day"))
            end = start + (timedelta(days=1) if all_day else timedelta(minutes=minutes))
            meta |= {
                "subject": title,
                "title": title,
                "location": str(e.get("location", "")),
                "attendees": [
                    self.email(p, "work" if cal == "Work" else "personal") for p in slot.get("attendees", [])
                ],
                "status": slot["native"].get("status", "CONFIRMED"),
                "duration_s": minutes * 60,
                "exdate": slot["native"].get("exdate", []),
                "recurrence_id": slot.get("recurrence_id"),
            }
            if spec.get("series") and slot["slot"] == 0:
                meta["rrule"] = spec.get("rrule")
            else:
                meta.pop("rrule", None)
            meta["native"] |= {
                "end": end.isoformat(timespec="seconds"),
                "all_day": all_day,
                "organizer": self.email("owner", "work" if cal == "Work" else "personal"),
            }
            out.append(rec)
        return out

    def document(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        title = safe_name(str(reply.get("title") or spec.get("topic") or "Untitled"))
        # The version label comes from the spec; a writer told "version 1" sometimes puts its own in the title.
        title = VERSION_SUFFIX.sub("", title) or title
        first = str(reply.get("text", ""))
        fmt = spec.get("format", "md")
        out = []
        chain_slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") if spec.get("chain") else None
        late = late_corrections(self.ctx, spec)
        for slot in spec["slots"]:
            text = first
            if slot.get("version", 1) > 1 and slot.get("version_label") != "copy":
                text = self.revise(first, spec, slot, late)
            if slot["slot"] == 0 and slot.get("big"):
                text += big_tables(self.draw(slot["id"]), title)
            label = slot.get("version_label") or ""
            if label == "copy":
                filename = f"{title} (1).{fmt}"
            else:
                filename = f"{title} {label}.{fmt}" if label else f"{title}.{fmt}"
            rec = self.base(
                spec,
                slot,
                text,
                self.owner["name"],
                writer,
                "Drive" if spec["sub"] == "drive" else "Documents",
                chain_slug,
            )
            meta = rec["metadata"]
            meta |= {"filename": filename, "title": title, "format": fmt}
            if chain_slug:
                meta |= {"version_chain": chain_slug, "version": slot.get("version", 1)}
            if slot.get("copy_of_slot") is not None:
                meta["copy_of"] = spec["slots"][slot["copy_of_slot"]]["id"]
                rec["text"] = first
            # Every version is an edit of one written text, so each holds most values of the others (r3-checks A1:
            # tenancy rent restated untagged, the boiler date in two versions).
            self.carried[slot["id"]] = [s["id"] for s in spec["slots"] if s["id"] != slot["id"]]
            out.append(rec)
        return out

    def revise(
        self,
        first: str,
        spec: dict[str, Any],
        slot: dict[str, Any],
        late: list[tuple[int, dict[str, Any], dict[str, Any]]],
    ) -> str:
        """A later version: a changed revision line, and every version fact corrected at this version or before
        carries its new value where the old one stood (appended as a change note when the old form is not found)."""
        from wcatbench.datasets.memory_r3.write import doc_form, show_value, value_forms

        text = first
        notes = []
        for at, old, new in late:
            if slot["slot"] < at:
                continue
            shown = doc_form(new["value"], self.ctx)
            # The writer copies the chain document's one exact form (write.doc_form); the long form is a fallback.
            pairs = [
                (doc_form(old["value"], self.ctx), shown),
                (show_value(old["value"], self.ctx), show_value(new["value"], self.ctx)),
            ]
            if old["value"]["type"] != "date":
                # A bare day number or month name is shared by unrelated text ("Feb" in "February"); only whole
                # dates are swapped for dates.
                pairs += list(
                    zip(value_forms(old["value"], self.ctx), value_forms(new["value"], self.ctx), strict=False)
                )
            replaced = False
            for form_old, form_new in pairs:
                text, count = swap(text, form_old, form_new)
                if count:
                    replaced = True
                    break
            if not replaced:
                subject = self.ctx.subject_name(new["subject"])
                attribute = new["attribute"].replace("_", " ")
                what = subject if attribute in subject.lower() else f"{subject}, {attribute}"
                notes.append(f"- {what}: now {shown}")
        when = datetime.fromisoformat(slot["time"])
        # No version label or long date in the text (RISK-6, BUG-1): an edit stamp as a working file has one.
        stamp = f"\n\nLast edited {when:%d/%m/%Y}"
        if notes:
            stamp += "\n\nChanged:\n" + "\n".join(notes)
        return text.rstrip() + stamp

    def transcript(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        slot = spec["slots"][0]
        turns = [str(t["text"]) for t in reply.get("turns", [])]
        # R9: the writer gave 0.7 fillers per 100 words against >= 1 in real recognised speech, so some turns open
        # with one; turns are only prefixed, never cut, so stated values stay intact.
        rnd = self.draw("fillers", slot["id"])
        words = sum(len(t.split()) for t in turns)
        have = sum(len(FILLER_WORDS.findall(t)) for t in turns)
        order = rnd.sample(range(len(turns)), len(turns))
        for i in order:
            if not words or have * 100 / words >= FILLERS_PER_100:
                break
            filler = rnd.choice(SPOKEN_FILLERS)
            turns[i] = filler[0].upper() + filler[1:] + turns[i]
            have += 1
        text = "\n".join(f"{t['speaker']}: {said}" for t, said in zip(reply.get("turns", []), turns, strict=True))
        title = str(reply.get("title") or "Call")
        rec = self.base(
            spec, slot, text, self.owner["name"], writer, "Zoom" if spec["sub"] == "zoom" else "Recorder", None
        )
        rec["metadata"] |= {"title": title, "subject": title, "duration_s": slot.get("duration_s")}
        rec["metadata"]["native"]["topic"] = title
        return [rec]

    def note(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        slot = spec["slots"][0]
        day = datetime.fromisoformat(slot["time"])
        title = day.strftime("%Y-%m-%d") if spec.get("daily") else safe_name(str(reply.get("title") or "Note"))
        tags = [vault_tag(t) for t in reply.get("tags", [])][:6]
        rec = self.base(spec, slot, str(reply.get("text", "")), self.owner["name"], writer, "Vault", None)
        rec["metadata"] |= {"title": title, "subject": title, "tags": tags}
        rec["metadata"]["native"] |= {
            "daily": bool(spec.get("daily")),
            "tags": tags,
            "folder": "Daily" if spec.get("daily") else ("Work" if spec.get("domain") == "work" else "Home"),
        }
        return [rec]

    def task(self, spec: dict[str, Any], reply: dict[str, Any], writer: str) -> list[dict[str, Any]]:
        slot = spec["slots"][0]
        texts = {int(c["index"]): str(c["text"]) for c in reply.get("comments", [])}
        comments = [
            {"author": self.name(c["author"]), "time": c["time"], "text": texts.get(n, "")}
            for n, c in enumerate(slot.get("comments") or [])
        ]
        title = str(reply.get("title") or "Task")
        rec = self.base(spec, slot, str(reply.get("description", "")), self.owner["name"], writer, "Tracker", None)
        status = {
            "todo": "To Do",
            "in_progress": "In Progress",
            "review": "In Review",
            "done": "Done",
            "cancelled": "Cancelled",
        }.get(str(slot.get("status")), "To Do")
        rec["metadata"] |= {"title": title, "subject": title, "comments": comments}
        rec["metadata"]["native"] |= {
            "status": status,
            "assignee": self.name(slot.get("assignee", "owner")),
            "created": slot.get("created"),
            "updated": slot["time"],
            "comments": comments,
        }
        return [rec]

    def calls(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for slot in spec["slots"]:
            party = str(slot.get("counterparty") or slot["native"].get("phone"))
            rec = self.base(spec, slot, "", party, "script", "Phone", None)
            out.append(rec)
        return out

    def payments(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for slot in spec["slots"]:
            party = str(slot.get("counterparty", ""))
            kind = slot.get("payment_type", "card")
            ref = slot.get("reference") or ""
            text = {
                "salary": f"{party.upper()} SALARY",
                "standing_order": f"STANDING ORDER {party.upper()} {ref}",
                "direct_debit": f"DIRECT DEBIT {party.upper()}",
                "transfer": f"FASTER PAYMENT TO {party.upper()} {ref}",
                "refund": f"REFUND FROM {party.upper()}",
            }.get(str(kind), f"CARD PAYMENT TO {party.upper()}")
            rec = self.base(
                spec,
                slot,
                text.strip(),
                self.owner["name"],
                "script",
                "Current Account" if spec["account"] == "bank-current" else "Credit Card",
                None,
            )
            rec["metadata"]["amount"] = f"{float(slot.get('amount', 0)):.2f}"
            out.append(rec)
        return out


def late_corrections(ctx: Context, spec: dict[str, Any]) -> list[tuple[int, dict[str, Any], dict[str, Any]]]:
    """(slot, old fact, new fact) for version facts whose corrected value first appears in a later version."""
    out = []
    for slot in spec["slots"]:
        if slot["slot"] == 0:
            continue
        for entry in slot["facts"]:
            fact = ctx.facts[entry["fact"]]
            if entry["role"] == "corrects" and fact["shape"] == "version" and fact.get("supersedes"):
                out.append((slot["slot"], ctx.facts[fact["supersedes"]], fact))
    return out


DATE_STYLES = (
    "{d:%a} {day} {d:%b}",
    "{d:%d/%m/%Y}",
    "{day} {d:%B %Y}",
    "{d:%A} {day} {d:%B}",
    "{day} {d:%b %Y}",
    "{d:%A} {day} {d:%B %Y}",
)
KEY_DATE_STYLE = 5
ORG_MAIN = 0.2
ORG_CANCEL = 0.25
# Share of key times shown with a weekday ("Tuesday 08:00"): 37 of 91 on the full 1x.
TIME_WEEKDAY = 0.4


def money_text(amount: float) -> str:
    """As show_value writes a key: whole pounds without pence (filler "£40.00" was in 0.46 of other mail, 0.05 of
    evidence)."""
    return f"£{amount:,.2f}" if amount != int(amount) else f"£{int(amount):,}"


def date_text(day: datetime, style: int) -> str:
    """One house style per sender, as real automated mail keeps one."""
    return DATE_STYLES[style].format(d=day, day=day.day)


def price(rnd: random.Random, low: float, high: float) -> float:
    """A charge in the sender's range, rounded like a price list: small sums end in .99, .49 or .00, larger ones
    are whole fives."""
    low = max(1.0, min(low, high))
    high = max(high, low * 1.5)
    value = math.exp(rnd.uniform(math.log(low), math.log(high)))
    if value < 100:
        return max(1, round(value)) - rnd.choice((0.01, 0.51, 0.0))
    return float(round(value / 5) * 5)


def fill(text: str, values: dict[str, str]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), text)


def key_slot(fact: dict[str, Any], sent: str) -> str:
    """The placeholder a key fact fills: a date before the send day only where the template words it as past."""
    name = SLOT_OF_TYPE.get(fact["value"]["type"], "text")
    if name == "date" and str(fact["value"]["v"])[:10] < sent[:10]:
        return "date_past"
    return name


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
STATUS_LABEL = re.compile(r"status[^\n{]*\{text\}", re.IGNORECASE)


UNITS = {
    "month": r"months?",
    "week": r"weeks?",
    "day": r"days?",
    "hour": r"hours?",
    "place": r"places?",
    "percent": r"percent|per cent|%",
    "km": r"km|kilometres?",
    "session": r"sessions?",
    # A licence invoice counts seats.
    "licence": r"licen[cs]es?|seats?",
}


def unit_fits(key: str, template: dict[str, Any]) -> bool:
    """A key whose attribute names a unit ("break_clause_notice_months") never sits on a line that names another
    one ("Notice period: {count} weeks", "Places booked: {count}" for weeks_booked)."""
    attribute, slot = key.split(":")
    if slot != "count":
        return True
    own = {u for u, pattern in UNITS.items() if any(re.fullmatch(pattern, part) for part in attribute.split("_"))}
    if not own:
        return True
    lines = [line for line in (template["subject"] + "\n" + template["body"]).split("\n") if f"{{{slot}}}" in line]
    for line in lines:
        named = {u for u, pattern in UNITS.items() if re.search(rf"(?<![a-z])({pattern})", line, re.IGNORECASE)}
        if named and not named & own:
            return False
    return True


def text_fits(shown: str, template: dict[str, Any]) -> bool:
    """A key text value the template's wording does not contradict (BUG-4): "cancelled" only in a cancellation and
    nothing else in one, a confirmation's status says confirmed, and a list never sits on a "Status:" line."""
    kind = template.get("kind")
    value = shown.lower()
    if (value == "cancelled") != (kind == "cancellation"):
        return False
    if kind == "confirmation" and "confirm" not in value:
        return False
    return not ("," in shown and STATUS_LABEL.search(template["subject"] + "\n" + template["body"]))


PLURAL = re.compile(r"\b(\d[\d,]*) (\w+)\(s\)")
REPEAT = re.compile(r"\b(\w{3,}) (the|your|a|an|this) \1\b", re.IGNORECASE)


def tidy(text: str) -> str:
    """Grammar a fixed template breaks once filled: "3 booking(s)" -> "3 bookings", and "assigned the assigned
    module" (a verb in the template, the same word starting the item) -> "assigned the module"."""
    text = PLURAL.sub(lambda m: f"{m.group(1)} {m.group(2)}{'' if m.group(1) == '1' else 's'}", text)
    return REPEAT.sub(r"\1 \2", text)


def luhn_valid(digits: str) -> bool:
    rev = [int(c) for c in digits][::-1]
    return (sum(rev[0::2]) + sum(sum(divmod(2 * d, 10)) for d in rev[1::2])) % 10 == 0


def not_card_hex(gmail_id: str) -> str:
    """A Gmail thread id shows as a 19-digit decimal; one in ten such numbers would pass Luhn like a card number
    (AGENT-RULES: card numbers fail Luhn). Flipping the lowest bit always breaks the checksum."""
    value = int(gmail_id, 16)
    return format(value ^ 1, f"0{len(gmail_id)}x") if luhn_valid(str(value)) else gmail_id


def ordinal(number: str) -> str:
    n = int(number)
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def swap(text: str, old: str, new: str) -> tuple[str, int]:
    """Replace a whole value only: "8" must not touch "£1,285", and "8th" becomes "22nd", not "22th"."""
    if not old:
        return text, 0
    ordinal_ok = old.isdigit() and new.isdigit()
    tail = r"(st|nd|rd|th)?" if ordinal_ok else "()"
    pattern = re.compile(r"(?<![\w.,£$€])" + re.escape(old) + tail + r"(?![\w]|[.,]\d)")

    def put(match: re.Match[str]) -> str:
        return ordinal(new) if match.group(1) else new

    return pattern.subn(put, text)


def safe_name(name: str) -> str:
    return re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", name).strip(" .")[:100] or "Untitled"


def vault_tag(tag: object) -> str:
    """Obsidian tags take no spaces ("Fenner Close" was written by G6): words join with "-"."""
    return re.sub(r"[^\w/-]+", "-", str(tag).strip().lstrip("#")).strip("-")


def big_tables(rnd: random.Random, title: str) -> str:
    """The bulk of a large file (§5: 80-150 KB): a script-made appendix table, never a fact value."""
    rows = rnd.randint(900, 1500)
    lines = [
        f"\n\n## Appendix: {title} data\n",
        "| Date | Ref | Line | Category | Qty | Amount |",
        "|---|---|---|---|---|---|",
    ]
    cats = ["Licences", "Contractors", "Travel", "Training", "Hardware", "Hosting", "Support", "Misc"]
    for _ in range(rows):
        lines.append(
            f"| 2025-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d} | R{rnd.randint(10000, 99999)} | "
            f"L{rnd.randint(100, 999)} | {rnd.choice(cats)} | {rnd.randint(1, 40)} | "
            f"{rnd.uniform(5, 2400):,.2f} |"
        )
    return "\n".join(lines) + "\n"


def unplanned_statements(ctx: Context, tags: list[dict[str, str]], text_of: dict[str, str]) -> list[dict[str, str]]:
    """A writer asked for one fact of an arc sometimes states a sibling too (round 10: the Moorland mail planned for
    f0503 also lists the kit, f0815). Such a record gets a `states` tag marked found, so the key lists it and its
    quoting replies inherit it. Only facts of the arcs already tagged on the record are tried: a list needs two of
    its items in the text, any other value its subject's name as well."""
    from wcatbench.datasets.memory_r3.write import has_value

    arcs: dict[str, set[str]] = defaultdict(set)
    tagged = {(t["record"], t["fact"]) for t in tags}
    # A record planned for one value of a subject's attribute is never also tagged with its successor or rival: the
    # old version of a document then held both, and A2 found no trap record for 4 keys (full 1x, 652009a6).
    attributes: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for t in tags:
        if t["role"] != "background":
            arcs[t["record"]].add(ctx.facts[t["fact"]]["arc"])
            attributes[t["record"]].add((ctx.facts[t["fact"]]["subject"], ctx.facts[t["fact"]]["attribute"]))
    by_arc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fact in ctx.facts.values():
        if fact["shape"] != "background" and fact["status"] == "current":
            by_arc[fact["arc"]].append(fact)
    out = []
    for record in sorted(arcs):
        text = text_of.get(record, "")
        low = text.lower()
        for arc in sorted(arcs[record]):
            for fact in by_arc[arc]:
                if (record, fact["fact"]) in tagged or (fact["subject"], fact["attribute"]) in attributes[record]:
                    continue
                value = fact["value"]
                if isinstance(value["v"], list):
                    said = sum(ctx.name(str(item)).lower() in low for item in value["v"])
                    hit = said >= 2
                else:
                    hit = ctx.subject_name(fact["subject"]).lower() in low and has_value(text, value, ctx, fixed=True)
                if hit:
                    out.append({"record": record, "fact": fact["fact"], "role": "states", "found": "text"})
    return out


def quote_tags(quotes: dict[str, str], tags: list[dict[str, str]], ids: set[str]) -> list[dict[str, str]]:
    """A quoting reply carries the fact tags of every record in its "> " block, nested quotes included, as copy_of."""
    by_record: dict[str, list[dict[str, str]]] = defaultdict(list)
    for tag in tags:
        # Background too: a quoted background value untagged read as a stray number in key evidence (u-mail-505
        # £2,526, full 1x).
        by_record[tag["record"]].append(tag)
    out = []
    for reply in sorted(quotes):
        if reply not in ids:
            continue
        seen: set[str] = set()
        source = quotes.get(reply)
        while source and source not in seen:
            seen.add(source)
            facts = {t["fact"] for t in by_record[source]}
            out += [{"record": reply, "fact": f, "role": "copy_of", "copy_of": source} for f in sorted(facts)]
            source = quotes.get(source)
    return out


def run(ctx: Context, out_root: Path, pilot: bool, seed: int) -> dict[str, Any]:
    templates_path = ctx.data / "templates" / "mail.json"
    templates = json.loads(templates_path.read_text()) if templates_path.exists() else {}
    dirs = [out_root / "written" / "batches"]
    if out_root != ctx.data:
        dirs.append(ctx.data / "written" / "batches")
    written = unit_writer_files(*dirs)
    units = [u for u in ctx.units if u["pilot"]] if pilot else [u for u in ctx.units if "1x" in u["sizes"]]
    asm = Assembler(ctx, written, templates, seed)
    records = []
    for spec in sorted(units, key=lambda u: u["unit"]):
        records += asm.unit(spec)
    records.sort(key=lambda r: (r["timestamp"], r["id"]))
    tags: list[dict[str, str]] = []
    ids = {r["id"] for r in records}
    for spec in units:
        for slot in spec["slots"]:
            if slot["id"] in ids:
                tags += [{"record": slot["id"], "fact": f["fact"], "role": f["role"]} for f in slot["facts"]]
    from wcatbench.datasets.memory_r3.write import has_value

    text_of = {r["id"]: str(r.get("text") or "") for r in records}
    tags += unplanned_statements(ctx, tags, text_of)
    tags += quote_tags(asm.quotes, tags, ids)
    extra = sealed_dir(out_root) / "extra-tags.jsonl"
    if extra.exists():
        # Reviewed tags a text matcher missed (fixups.a1_tags), kept only for records this assemble made.
        tags += [t for t in map(json.loads, extra.read_text().splitlines()) if t["record"] in ids]
    tagged = {(t["record"], t["fact"]) for t in tags}
    by_record: dict[str, set[str]] = defaultdict(set)
    for t in tags:
        if t["role"] != "background":
            by_record[t["record"]].add(t["fact"])
    for record, siblings in sorted(asm.carried.items()):
        if record not in ids:
            continue
        for sibling in siblings:
            for fact in sorted(by_record[sibling]):
                value = ctx.facts[fact]["value"]
                if (record, fact) not in tagged and has_value(text_of[record], value, ctx, fixed=True):
                    tags.append({"record": record, "fact": fact, "role": "copy_of", "copy_of": sibling})
                    tagged.add((record, fact))
    written_dir = out_root / "written"
    written_dir.mkdir(parents=True, exist_ok=True)
    (written_dir / "records.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    counts: dict[str, Any] = {}
    for size in ("1x", "10x"):
        rows = [r for r in records if r["size"] == "1x" or size == "10x"]
        if not pilot and size == "10x":
            continue
        folder = out_root / "corpus" / size
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "corpus.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        by_kind: dict[str, int] = defaultdict(int)
        for r in rows:
            by_kind[f"{r['kind']}/{r['sub']}"] += 1
        counts[size] = {"records": len(rows), "by_kind": dict(sorted(by_kind.items()))}
    sealed = sealed_dir(out_root)
    write_sealed(sealed / "tags.jsonl", "".join(json.dumps(t) + "\n" for t in tags))
    if pilot:
        source = sealed_dir(ctx.data)
        for name in ("ledger.jsonl", "closed-world.json", "supply.json", "partition.json"):
            if (source / name).exists():
                write_sealed(sealed / name, (source / name).read_text())
        write_sealed(sealed / "specs.jsonl", "".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units))
        world_dir = out_root / "world"
        world_dir.mkdir(parents=True, exist_ok=True)
        (world_dir / "world.json").write_text((ctx.data / "world" / "world.json").read_text())
    writers: dict[str, int] = defaultdict(int)
    for r in records:
        writers[r["writer"]] += 1
    return {
        "records": len(records),
        "units": len(units),
        "missing_units": len(asm.missing),
        "missing_sample": asm.missing[:10],
        # Automated mails left out because no template of their sender has a key fact's slot.
        "misfit": len(asm.misfit),
        "misfit_sample": asm.misfit[:10],
        "auto_repointed": asm.repointed,
        "auto_uncarried": asm.uncarried,
        "tags": len(tags),
        "writers": dict(writers),
        "sizes": counts,
        "ok": not asm.missing and not asm.misfit,
    }

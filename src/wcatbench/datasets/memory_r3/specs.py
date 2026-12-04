"""G2: unit specs for 10x with the 1x selection marked (design §1.3, §2, §5).

A unit is what is generated whole: a chat-day, a mail thread, one automated mail, a calendar series or a day of one-off
events, a document or a version chain, a transcript, a note, a task, a call-log day, a statement day. The script
decides every slot: time (Europe/London), author, reply target, thread, bursts, owner presence, target length and
every native id (random from the seed, never from file position), so 1x records keep their ids at 10x. The writer
later fills only text. 1x is a seeded selection of whole units; facts are placed by G3 into 1x units only.
"""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3 import AS_OF, SEED, SPAN_END, SPAN_START, rhythm, sealed_dir, write_sealed
from wcatbench.datasets.memory_r3 import senders as senders_mod
from wcatbench.datasets.memory_r3 import world as world_mod
from wcatbench.datasets.memory_r3.ledger import expand_rrule

# Records at 10x and at 1x per kind and account (design §1.3).
MESSAGES = {"slack-work": (7000, 700), "slack-community": (600, 60), "whatsapp": (4400, 440), "telegram": (2200, 220)}
MAIL = {"work": (7300, 1100, 0.27), "personal": (1500, 250, 0.06)}
CALLS = (1500, 300)
PAYMENTS_1X = 450
DOCUMENTS = (800, 80)
CHAINS = (40, 10)
TRANSCRIPTS = (300, 30)
NOTES = (500, 50)
TASKS = (1000, 100)
# Series are the same at both sizes, so the 10x count alone sets the 10x recurring share (about 0.45 here).
CALENDAR_ONEOFF = (400, 300)
SERIES_OPEN_SHARE = 0.2
SERIES_COUNT = (4, 16)
# Work one-off events by kind (solo hold, 1:1, small meeting); a meeting has invitees (RISK-8).
ONEOFF_MEETINGS = (20, 30, 50)
SOLO_SERIES = {"Focus time"}

# Chat-day sizes (low, high, mode) and container weights per chat type.
DAY_SIZE = {
    "dm": (2, 12, 4),
    "group_dm": (2, 10, 4),
    "group": (3, 22, 7),
    "large_group": (4, 30, 10),
    "channel": (1, 2, 1),
    "slack_channel": (3, 24, 8),
}
CONTAINER_WEIGHT = {"dm": 0.6, "group_dm": 0.5, "group": 1.0, "large_group": 1.6, "channel": 0.35, "slack_channel": 1.0}
# Owner's share of messages (§1.3, hypotheses the owner may veto).
OWNER_SHARE = {
    "led": 0.38,
    "slack_channel": 0.15,
    "group_dm": 0.35,
    "dm": 0.45,
    "family": 0.15,
    "group": 0.12,
    "large_group": 0.02,
    "channel": 0.0,
    "community": 0.08,
}
QUOTE_SHARE = {"dm": 0.08, "group": 0.20, "group_dm": 0.20, "large_group": 0.30, "channel": 0.0, "slack_channel": 0.0}
MEDIA_SHARE = {"dm": 0.12, "group": 0.22, "group_dm": 0.1, "large_group": 0.18, "channel": 0.3, "slack_channel": 0.08}
SLACK_THREAD_SHARE = 0.25
# Per work-channel message. Bots post only in work channels, so this is set above the ~0.09 wanted over all Slack
# rows of full 1x (R2's band is 0.04-0.14). The pilot's share swings with which channel-days it holds.
SLACK_BOT_SHARE = 0.12
EDIT_SHARE = 0.03
DOC_FORMATS = {"docx": 0.35, "xlsx": 0.25, "pdf": 0.25, "pptx": 0.05, "md": 0.10}
HEX = "0123456789abcdef"
ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
BOTS = ["Deploybot", "PagerAlert", "Calendar", "Statusbot"]
SPAN_DAYS = (SPAN_END - SPAN_START).days + 1


class Builder:
    def __init__(self, world: dict[str, Any], seed: int) -> None:
        self.world = world
        self.seed = seed
        self.draw = random.Random(f"{seed}:specs")  # noqa: S311  # nosec B311  # data generation
        self.ids = random.Random(f"{seed}:ids")  # noqa: S311  # nosec B311
        self.people = {p["id"]: p for p in world["people"]}
        self.units: list[dict[str, Any]] = []
        self.counter: Counter[str] = Counter()
        self.used_ids: set[str] = set()

    def rid(self, length: int = 10, alphabet: str = HEX) -> str:
        while True:
            value = "".join(self.ids.choice(alphabet) for _ in range(length))
            if value not in self.used_ids:
                self.used_ids.add(value)
                return value

    def unit(self, kind: str, sub: str, account: str, container: str, day: date, **extra: Any) -> dict[str, Any]:
        self.counter[kind] += 1
        spec = {
            "unit": f"u-{kind}-{self.counter[kind]}",
            "kind": kind,
            "sub": sub,
            "account": account,
            "container": container,
            "date": day.isoformat(),
            "start": None,
            "end": None,
            "sizes": ["10x"],
            "pilot": False,
            "arc": None,
            "people": [],
            "topic": None,
            "allowed_attributes": [],
            "forbid": [],
            "length": {},
            "slots": [],
            **extra,
        }
        self.units.append(spec)
        return spec

    def slot(self, spec: dict[str, Any], moment: datetime, author: str, **extra: Any) -> dict[str, Any]:
        moment = rhythm.clamp(moment)
        item = {
            "slot": len(spec["slots"]),
            "id": self.rid(),
            "time": rhythm.iso(moment),
            "author": author,
            "reply_to_slot": None,
            "thread": None,
            "native": {},
            "facts": [],
            **extra,
        }
        spec["slots"].append(item)
        return item

    def close(self, spec: dict[str, Any]) -> None:
        times = sorted(s["time"] for s in spec["slots"])
        spec["start"], spec["end"] = times[0], times[-1]
        spec["people"] = sorted(
            {s["author"] for s in spec["slots"] if s["author"] in self.people} | set(spec["people"])
        )
        spec["length"] = {"tokens": int(sum(s.get("len", 0) for s in spec["slots"]) / 4)}

    # ---- messages -------------------------------------------------------------------------------------------
    def messages(self) -> None:
        containers = [c for c in self.world["containers"] if c["kind"] == "message"]
        for sub, (total, _) in MESSAGES.items():
            mine = [c for c in containers if c["sub"] == sub]
            weights = [CONTAINER_WEIGHT[self.ctype(c)] for c in mine]
            share = [w / sum(weights) for w in weights]
            for container, part in zip(mine, share, strict=True):
                self.chat_days(container, int(total * part))

    def ctype(self, container: dict[str, Any]) -> str:
        if container["sub"].startswith("slack") and container["type"] == "channel":
            return "slack_channel"
        return str(container["type"])

    def owner_share(self, container: dict[str, Any], index: int) -> float:
        ctype = self.ctype(container)
        if container["sub"] == "slack-community":
            return OWNER_SHARE["community"] if ctype == "slack_channel" else OWNER_SHARE["dm"]
        if ctype == "slack_channel":
            return OWNER_SHARE["led"] if index < 5 else OWNER_SHARE["slack_channel"]
        if ctype == "group" and "family" in container["id"]:
            return OWNER_SHARE["family"]
        return OWNER_SHARE.get(ctype, 0.12)

    def chat_days(self, container: dict[str, Any], budget: int) -> None:
        ctype = self.ctype(container)
        domain = "work" if container["sub"].startswith("slack") else "private"
        if any(word in (container["id"] + container.get("title", "")).lower() for word in ("school", "year", "class")):
            domain = "school"
        low, high, mode = DAY_SIZE[ctype]
        index = [c["id"] for c in self.world["containers"] if c["sub"] == container["sub"]].index(container["id"])
        owner_p = self.owner_share(container, index)
        members = [m for m in container["members"] if m != "owner"]
        used: set[date] = set()
        written = 0
        while written < budget and len(used) < SPAN_DAYS:
            day = rhythm.pick_day(self.draw, domain)
            if day in used:
                continue
            used.add(day)
            n = max(low, min(high, int(self.draw.triangular(low, high, mode))))
            spec = self.unit(
                "message", container["sub"], container["account"], container["id"], day, chat_type=chat_type(ctype)
            )
            self.fill_chat(spec, container, ctype, day, n, owner_p, members, domain)
            written += len(spec["slots"])

    def fill_chat(
        self,
        spec: dict[str, Any],
        container: dict[str, Any],
        ctype: str,
        day: date,
        n: int,
        owner_p: float,
        members: list[str],
        domain: str,
    ) -> None:
        draw = self.draw
        minute = rhythm.start_minute(draw, "work" if domain == "work" else "private")
        moment = rhythm.local(day, minute)
        author, run = "", 0
        authors_today = draw.sample(members, min(len(members), max(2, n // 2))) if members else []
        for i in range(n):
            if ctype == "channel":
                author = "channel"
            elif run <= 0:
                choices = [m for m in authors_today if m != author] or authors_today or ["owner"]
                author = "owner" if author != "owner" and draw.random() < owner_p * 1.15 else draw.choice(choices)
                # R1 wants 20-40 % of same-author runs to be bursts; bots, G3 speaker swaps and day joins break
                # some, so the spec aims near 30 %.
                run = 1 if draw.random() < 0.70 else draw.randint(2, 4)
            if container["sub"] == "slack-work" and ctype == "slack_channel" and draw.random() < SLACK_BOT_SHARE:
                bot_author = f"bot:{draw.choice(BOTS)}"
                slot = self.slot(spec, moment, bot_author, len=rhythm.lognormal_len(draw, 70, 140), bot=True)
            else:
                length = (
                    rhythm.lognormal_len(draw, 260, 600, 40, 2500)
                    if ctype == "channel"
                    else rhythm.lognormal_len(draw, 50, 125)
                )
                slot = self.slot(spec, moment, author, len=length, bot=False)
                run -= 1
            if i > 0 and ctype not in ("channel",) and draw.random() < QUOTE_SHARE.get(ctype, 0.1):
                earlier = [s for s in spec["slots"][:-1] if s["author"] != slot["author"]][-6:]
                if earlier:
                    slot["reply_to_slot"] = draw.choice(earlier)["slot"]
            if ctype == "slack_channel" and i > 0 and draw.random() < SLACK_THREAD_SHARE:
                parents = [s for s in spec["slots"][:-1] if s["reply_to_slot"] is None]
                if parents:
                    slot["reply_to_slot"] = draw.choice(parents[-5:])["slot"]
            if draw.random() < MEDIA_SHARE[ctype]:
                slot["media"] = media(draw, container["sub"])
                slot["caption"] = draw.random() < 0.5 or container["sub"] == "slack-work"
                if not slot["caption"]:
                    slot["len"] = 0
            if draw.random() < EDIT_SHARE:
                slot["edited"] = True
            gap = draw.lognormvariate(1.0, 1.3) if draw.random() < 0.85 else draw.uniform(30, 180)
            moment = moment + timedelta(minutes=max(0.2, gap))
            if moment.date() != day:
                moment = rhythm.local(day, 23 * 60 + 50)
        for s in spec["slots"]:
            s["thread"] = (
                spec["slots"][s["reply_to_slot"]]["id"]
                if (s["reply_to_slot"] is not None and ctype == "slack_channel")
                else None
            )
        self.close(spec)

    # ---- mail ----------------------------------------------------------------------------------------------
    def mail(self) -> None:
        for account, (total, _, human_share) in MAIL.items():
            source = "work_mail" if account == "work" else "personal_mail"
            people = [
                p["id"] for p in self.world["people"] if source in (p.get("sources") or []) and p["id"] != "owner"
            ]
            written = 0
            while written < total * human_share:
                spec = self.human_thread(account, people)
                written += len(spec["slots"])
            self.auto_mail(account, int(total * (1 - human_share)))

    def human_thread(self, account: str, people: list[str]) -> dict[str, Any]:
        draw = self.draw
        domain = "work" if account == "work" else "private"
        day = rhythm.pick_day(draw, domain)
        size = draw.choices(range(1, 13), weights=[35, 25, 14, 9, 6, 4, 2, 1.5, 1.2, 1, 0.8, 0.5])[0]
        others = draw.sample(people, min(len(people), draw.choice((1, 1, 1, 2, 2, 3))))
        spec = self.unit("mail", account, account, f"mbox-{account}", day, mail_type="human")
        moment = rhythm.local(day, rhythm.start_minute(draw, domain))
        first_author = "owner" if draw.random() < 0.35 else others[0]
        author = first_author
        thrid = None
        # R5 wants 5-15 % of human mail rows to be forwards with an attachment; one per thread at most.
        forward = draw.random() < 0.25
        for i in range(size):
            participants = ["owner", *others]
            # R5: about 30 % of human mail carries a CC; the other participants are usually all on To.
            to = [p for p in participants if p != author] or ["owner"]
            cc: list[str] = []
            if len(to) > 1 and draw.random() < 0.45:
                to, cc = to[:1], to[1:]
            elif draw.random() < 0.10 and len(people) > 3:
                cc = [draw.choice([p for p in people if p not in participants])]
            gmail_id = self.rid(16)
            thrid = thrid or str(int(gmail_id, 16))
            slot = self.slot(
                spec,
                moment,
                author,
                len=rhythm.lognormal_len(draw, 550, 1000, 60, 5000),
                to=to,
                cc=cc,
                quoted=i > 0 and draw.random() < 0.5,
            )
            slot["reply_to_slot"] = i - 1 if i else None
            slot["native"] = {"gmail_id": gmail_id, "thrid": thrid, "message_id": self.message_id(author, account)}
            if i == 0 and forward:
                slot["forward"] = True
                slot["attachment"] = {"format": draw.choice(("pdf", "pdf", "ics")), "filename": None}
            moment += timedelta(minutes=draw.lognormvariate(4.5, 1.2))
            if 0 <= moment.hour < 6:
                # A reply gap that runs past midnight is answered the next morning (R3: 10 % of mail was at 1-6 am).
                moment = moment.replace(hour=7 + draw.randint(0, 2), minute=draw.randint(0, 59))
            if rhythm.day_weight(moment.date(), domain) < 0.1:
                moment += timedelta(days=2)
            others_turn = [p for p in participants if p != author]
            author = "owner" if author != "owner" and draw.random() < 0.6 else draw.choice(others_turn)
        for s in spec["slots"]:
            if s["slot"]:
                prev = spec["slots"][s["slot"] - 1]["native"]
                s["native"]["in_reply_to"] = prev["message_id"]
                s["native"]["references"] = [*prev.get("references", []), prev["message_id"]]
            else:
                s["native"]["in_reply_to"], s["native"]["references"] = None, []
        spec["slots"] = [s for s in spec["slots"] if s["time"] <= rhythm.iso(AS_OF)]
        self.close(spec)
        return spec

    def message_id(self, author: str, account: str) -> str:
        person = self.people.get(author, {})
        address = (person.get("accounts", {}).get("email", {}) or {}).get(account) or "x@mailbox.example"
        domain = address.split("@", 1)[1].removesuffix(".example")
        return f"<{self.rid(24, HEX + 'ghijklmnopqrstuvwxyz')}@mail.{domain}.example>"

    def auto_mail(self, account: str, count: int) -> None:
        draw = self.draw
        senders = [s for s in self.world["mail_senders"] if s["account"] == account]
        draw.shuffle(senders)
        regular = senders[: max(1, int(len(senders) * 0.6))]
        rare = senders[len(regular) :]
        weights = [1 / (k + 1) ** 1.1 for k in range(len(regular))]
        for i in range(count):
            # The tail: a rare sender appears a handful of times over two years. assign_senders() redraws who sends
            # what once 1x is chosen; these draws stay so every other unit keeps its values.
            sender = rare[i % len(rare)] if rare and i < len(rare) * 3 else draw.choices(regular, weights)[0]
            day = rhythm.pick_day(draw, "private" if account == "personal" else "work")
            spec = self.unit("mail", account, account, f"mbox-{account}", day, mail_type="auto", sender=sender["id"])
            moment = rhythm.local(day, draw.randint(6 * 60, 22 * 60))
            slot = self.slot(spec, moment, sender["id"], len=0, to=["owner"], cc=[])
            slot["native"] = {
                "gmail_id": self.rid(16),
                "message_id": self.message_id_auto(sender),
                "in_reply_to": None,
                "references": [],
            }
            slot["native"]["thrid"] = str(int(slot["native"]["gmail_id"], 16))
            slot["template_draw"] = draw.random()
            self.close(spec)

    def assign_senders(self) -> None:
        """Who sends each automated mail, after 1x is chosen. R4 wants >= 60 senders and >= 25 one-off senders at
        1x (the full-1x plan had 57 and 16): every service and organisation sender of the account sends at 1x, 85 %
        of the tail (half the senders) once, the rest of the tail three times, the regulars share the remainder by a
        power law. 10x-only mail comes from the regulars, so a one-off sender stays one-off at 10x."""
        for account in ("work", "personal"):
            draw = random.Random(f"{self.seed}:senders:{account}")  # noqa: S311  # nosec B311
            senders = sorted(
                (s for s in senders_mod.all_senders(self.world).values() if s["account"] == account),
                key=lambda s: s["id"],
            )
            draw.shuffle(senders)
            regular = senders[: max(1, int(len(senders) * 0.5))]
            rare = senders[len(regular) :]
            once = rare[: (len(rare) * 17 + 19) // 20]
            weights = [1 / (k + 1) ** 1.1 for k in range(len(regular))]
            units = [u for u in self.units if u.get("mail_type") == "auto" and u["account"] == account]
            ones = [u for u in units if "1x" in u["sizes"]]
            tail = [*once, *[s for s in rare[len(once) :] for _ in range(3)]][: len(ones)]
            plan = tail + draw.choices(regular, weights, k=max(0, len(ones) - len(tail)))
            draw.shuffle(plan)
            rest = draw.choices(regular, weights, k=len(units) - len(ones))
            for unit, sender in zip(
                [*ones, *(u for u in units if "1x" not in u["sizes"])], [*plan, *rest], strict=True
            ):
                unit["sender"] = sender["id"]
                for slot in unit["slots"]:
                    slot["author"] = sender["id"]
                    old = str(slot.get("native", {}).get("message_id") or "")
                    if "@mail." in old:
                        slot["native"]["message_id"] = f"{old.split('@mail.')[0]}@mail.{sender['domain']}.example>"

    def message_id_auto(self, sender: dict[str, Any]) -> str:
        return f"<{self.rid(28, HEX + 'ghijklmnopqrstuvwxyz')}@mail.{sender['domain']}.example>"

    # ---- calendar ------------------------------------------------------------------------------------------
    def calendar(self) -> None:
        draw = self.draw
        world = self.world
        # Attendees come from a side stream, so adding them leaves every other draw of the plan as it was.
        side = random.Random(f"{self.seed}:attendees")  # noqa: S311  # nosec B311
        reports = [p for p in world["people"] if p.get("relation") == "report"][:5]
        colleagues = [p["id"] for p in world["people"] if p.get("relation") in ("colleague", "report", "manager")]
        clients = [o for o in world["orgs"] if o.get("kind") == "client"]
        suppliers = [o for o in world["orgs"] if o.get("kind") == "supplier"]
        kids = [p for p in world["people"] if p.get("relation") == "child"]
        ex = [p["id"] for p in world["people"] if p.get("relation") == "ex_partner"]

        def org_people(org: dict[str, Any]) -> list[str]:
            staff = [p["id"] for p in world["people"] if p.get("org") == org["id"]]
            return side.sample(staff, min(len(staff), 3)) + side.sample(colleagues, 1)

        series: list[tuple[str, str, str, int, int, list[str]]] = []
        for p in reports:
            series.append(
                (
                    "work",
                    f"1:1 {p['name'].split()[0]}",
                    "FREQ=WEEKLY;BYDAY=" + draw.choice(("MO", "TU", "WE", "TH")),
                    30,
                    rhythm.start_minute(draw, "work", True),
                    [p["id"]],
                )
            )
        for title, rule, minutes in (
            ("CS leads weekly", "FREQ=WEEKLY;BYDAY=MO", 60),
            ("Support standup", "FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR", 15),
            ("Ops review", "FREQ=WEEKLY;INTERVAL=2;BYDAY=WE", 60),
            ("All hands", "FREQ=MONTHLY;BYDAY=1TH", 45),
            ("Leadership sync", "FREQ=WEEKLY;BYDAY=TU", 60),
            ("Escalations triage", "FREQ=WEEKLY;BYDAY=TH", 30),
            ("Hiring sync", "FREQ=WEEKLY;INTERVAL=2;BYDAY=FR", 30),
            ("Onboarding review", "FREQ=WEEKLY;BYDAY=WE", 45),
            ("Quality calibration", "FREQ=MONTHLY;BYDAY=2TU", 60),
            ("Focus time", "FREQ=WEEKLY;BYDAY=FR", 120),
        ):
            minute = rhythm.start_minute(draw, "work", True)
            team = draw.sample(colleagues, min(4, len(colleagues)))
            series.append(("work", title, rule, minutes, minute, [] if title in SOLO_SERIES else team))
        for org in clients:
            series.append(
                (
                    "work",
                    f"{org['name']} QBR",
                    "FREQ=MONTHLY;INTERVAL=3;BYDAY=2WE",
                    60,
                    rhythm.start_minute(draw, "work", True),
                    org_people(org),
                )
            )
            series.append(
                (
                    "work",
                    f"{org['name']} weekly check-in",
                    "FREQ=WEEKLY;BYDAY=TU",
                    30,
                    rhythm.start_minute(draw, "work", True),
                    org_people(org)[:2],
                )
            )
        for org in suppliers:
            series.append(
                (
                    "work",
                    f"{org['name']} vendor sync",
                    "FREQ=WEEKLY;INTERVAL=2;BYDAY=TH",
                    30,
                    rhythm.start_minute(draw, "work", True),
                    org_people(org)[:2],
                )
            )
        # A child's activity names the child in its title; children have no address to invite.
        for kid in kids:
            first = kid["name"].split()[0]
            series.append(("family", f"Swimming - {first}", "FREQ=WEEKLY;BYDAY=TH", 45, 17 * 60 + 15, []))
            series.append(
                (
                    "family",
                    f"{draw.choice(('Piano', 'Football', 'Drama club', 'Brownies'))} - {first}",
                    "FREQ=WEEKLY;BYDAY=" + draw.choice(("MO", "WE", "SA")),
                    60,
                    16 * 60 + 30,
                    [],
                )
            )
        for title, rule, minutes, start in (
            ("Club run", "FREQ=WEEKLY;BYDAY=TU", 75, 19 * 60),
            ("Long run", "FREQ=WEEKLY;BYDAY=SU", 90, 8 * 60 + 30),
            ("Club committee", "FREQ=MONTHLY;BYDAY=1WE", 90, 19 * 60 + 30),
            ("Kids with their dad", "FREQ=WEEKLY;INTERVAL=2;BYDAY=FR", 0, 0),
            ("Bin day", "FREQ=WEEKLY;BYDAY=TH", 0, 0),
            ("Book club", "FREQ=MONTHLY;BYDAY=3TH", 120, 19 * 60 + 30),
            ("Yoga", "FREQ=WEEKLY;BYDAY=SA", 60, 9 * 60 + 30),
            ("Mum's call", "FREQ=WEEKLY;BYDAY=SU", 30, 18 * 60),
        ):
            series.append(("family", title, rule, minutes, start, ex if title == "Kids with their dad" else []))
        for cal, title, base_rule, minutes, start, attendees in series:
            rule, instances = series_span(draw, base_rule, start)
            moment = instances[0]
            first_day = moment.date()
            spec = self.unit(
                "calendar",
                cal,
                f"calendar-{cal}",
                f"cal-{cal}",
                first_day,
                series=True,
                title=title,
                rrule=rule,
                sizes=["1x", "10x"],
                domain="work" if cal == "work" else "private",
            )
            all_day = minutes == 0
            kind = "solo" if not attendees else "one_to_one" if title.startswith("1:1") else "group"
            slot = self.slot(
                spec,
                moment,
                "owner",
                len=60,
                attendees=attendees,
                meeting=kind,
                duration_min=minutes,
                all_day=all_day,
                recurrence_id=None,
            )
            uid = f"{self.rid(26, '0123456789abcdefghijklmnopqrstuv')}@gcal.example"
            slot["native"] = {
                "uid": uid,
                "recurrence_id": None,
                "sequence": 0,
                "exdate": [],
                "calendar_name": "Work" if cal == "work" else "Family",
            }
            # Skipped and moved occurrences are real instances of the rule, never the first one, never the same twice.
            n_ex, n_over = draw.randint(0, 2), draw.randint(0, 2)
            picked = draw.sample(instances[1:], min(len(instances) - 1, n_ex + n_over))
            slot["native"]["exdate"] = sorted(rhythm.iso(e) for e in picked[:n_ex])
            for original in sorted(picked[n_ex:]):
                shifts = (-1440, 1440) if all_day else (-60, -30, 30, 60, 120, 1440)
                moved = original + timedelta(minutes=draw.choice(shifts))
                if moved > AS_OF:
                    moved = original - timedelta(minutes=60 if not all_day else 1440)
                over = self.slot(
                    spec,
                    moved,
                    "owner",
                    len=40,
                    attendees=attendees,
                    meeting=kind,
                    duration_min=minutes,
                    all_day=all_day,
                    recurrence_id=rhythm.iso(original),
                )
                over["native"] = {
                    "uid": uid,
                    "recurrence_id": rhythm.iso(original),
                    "sequence": 1,
                    "exdate": [],
                    "calendar_name": slot["native"]["calendar_name"],
                    "status": "CANCELLED" if draw.random() < 0.3 else "CONFIRMED",
                }
            self.close(spec)
        written = 0
        while written < CALENDAR_ONEOFF[0]:
            cal = "work" if draw.random() < 0.6 else "family"
            day = rhythm.pick_day(draw, "work" if cal == "work" else "private")
            spec = self.unit(
                "calendar",
                cal,
                f"calendar-{cal}",
                f"cal-{cal}",
                day,
                series=False,
                domain="work" if cal == "work" else "private",
            )
            for _ in range(draw.choice((1, 1, 1, 2, 3))):
                all_day = cal == "family" and draw.random() < 0.2
                minutes = 0 if all_day else draw.choice((15, 15, 30, 30, 45, 60, 90))
                start = 0 if all_day else rhythm.start_minute(draw, "work" if cal == "work" else "private", True)
                kind, attendees = "solo", []
                if cal == "work":
                    kind = side.choices(("solo", "one_to_one", "group"), ONEOFF_MEETINGS)[0]
                    size = {"solo": 0, "one_to_one": 1}.get(kind, side.choice((2, 2, 3, 3, 4, 5)))
                    attendees = side.sample(colleagues, size)
                slot = self.slot(
                    spec,
                    rhythm.local(day, start),
                    "owner",
                    len=80,
                    attendees=attendees,
                    meeting=kind,
                    duration_min=minutes,
                    all_day=all_day,
                    recurrence_id=None,
                )
                slot["native"] = {
                    "uid": f"{self.rid(26, '0123456789abcdefghijklmnopqrstuv')}@gcal.example",
                    "recurrence_id": None,
                    "sequence": 0,
                    "exdate": [],
                    "calendar_name": "Work" if cal == "work" else "Family",
                }
                written += 1
            self.close(spec)

    # ---- calls and payments (script-made) -------------------------------------------------------------------
    def calls(self) -> None:
        draw = self.draw
        callers = [p for p in self.world["people"] if p["accounts"].get("phone") and p["id"] != "owner"]
        weights = [{"core": 6, "regular": 2}.get(p.get("closeness", ""), 0.5) for p in callers]
        written = 0
        used: set[date] = set()
        # ~2 calls a day over 730 days: each day is one unit, so the per-day count carries the volume.
        while written < CALLS[0] and len(used) < SPAN_DAYS:
            day = rhythm.pick_day(draw, "private")
            if day in used:
                continue
            used.add(day)
            spec = self.unit("call", "phone", "phone", "calls", day)
            for _ in range(draw.choices((1, 2, 3, 4, 5), (30, 30, 20, 12, 8))[0]):
                unknown = draw.random() < 0.15
                person = None if unknown else draw.choices(callers, weights)[0]
                direction = draw.choices(("in", "out", "missed"), (45, 35, 20))[0]
                duration = 0 if direction == "missed" else int(min(3600, draw.lognormvariate(3.9, 1.1)))
                moment = rhythm.local(day, rhythm.start_minute(draw, "private"))
                number = person["accounts"]["phone"] if person else f"+44 20 7946 0{draw.randint(0, 999):03d}"
                slot = self.slot(
                    spec,
                    moment,
                    person["id"] if person else "unknown",
                    len=0,
                    direction=direction,
                    duration_s=duration,
                    counterparty=person["name"] if person else number,
                )
                slot["native"] = {"phone": number}
                written += 1
            spec["slots"].sort(key=lambda s: s["time"])
            for i, s in enumerate(spec["slots"]):
                s["slot"] = i
            self.close(spec)

    def payments(self) -> None:
        """The full two-year statement stream of both accounts: salary, standing orders, direct debits, card
        purchases from a long tail of fictional merchants, transfers to people and refunds (~48 a month, S8)."""
        draw = self.draw
        merchants = merchant_names(draw, 140)
        merchant_w = [1 / (k + 1) ** 1.05 for k in range(len(merchants))]
        people = [
            p
            for p in self.world["people"]
            if p.get("relation") in ("ex_partner", "friend", "family", "tradesperson", "club_member")
        ]
        rows: dict[date, list[dict[str, Any]]] = defaultdict(list)
        landlord = next((o["name"] for o in self.world["orgs"] if o.get("kind") == "landlord"), "Fernley Lettings")
        utility_names = [s["name"] for s in self.world["mail_senders"] if s.get("category") == "utility"][:4]
        utility_names += ["Hilltop Broadband", "Lumen Mobile", "Brightwater Energy"][: 4 - len(utility_names)]
        utilities = [
            (name, 0.0 if i == 0 else float(draw.choice((18, 24, 32, 45)))) for i, name in enumerate(utility_names)
        ]
        for day in rhythm.days():
            payday = day.replace(day=28)
            while payday.weekday() >= 5:
                payday -= timedelta(days=1)
            if day == payday:
                rows[day].append(
                    {
                        "account": "bank-current",
                        "type": "BGC",
                        "payment_type": "salary",
                        "counterparty": self.world["employer"]["name"],
                        "direction": "in",
                        "amount": 4870.0 + draw.choice((0, 0, 0, 120.5, 240.0)),
                    }
                )
            if day.day == 1:
                rows[day].append(
                    {
                        "account": "bank-current",
                        "type": "SO",
                        "payment_type": "standing_order",
                        "counterparty": landlord,
                        "direction": "out",
                        "amount": 1450.0,
                    }
                )
            if day.day == 3:
                for payee, amount in utilities:
                    value = amount or round(draw.uniform(70, 210), 2)
                    rows[day].append(
                        {
                            "account": "bank-current",
                            "type": "DD",
                            "payment_type": "direct_debit",
                            "counterparty": payee,
                            "direction": "out",
                            "amount": value,
                        }
                    )
            if day.day == 15:
                rows[day].append(
                    {
                        "account": "bank-current",
                        "type": "DD",
                        "payment_type": "direct_debit",
                        "counterparty": "Card repayment",
                        "direction": "out",
                        "amount": round(draw.uniform(400, 1600), 2),
                    }
                )
            for _ in range(draw.choices((0, 1, 2, 3), (40, 35, 18, 7))[0]):
                merchant = draw.choices(merchants, merchant_w)[0]
                amount = round(draw.lognormvariate(3.0, 1.0), 2)
                refund = draw.random() < 0.03
                rows[day].append(
                    {
                        "account": "card",
                        "type": "CRD" if refund else "POS",
                        "payment_type": "refund" if refund else "card",
                        "counterparty": merchant,
                        "direction": "in" if refund else "out",
                        "amount": max(1.2, amount),
                    }
                )
            if people and draw.random() < 0.06:
                person = draw.choice(people)
                rows[day].append(
                    {
                        "account": "bank-current",
                        "type": "FPO",
                        "payment_type": "transfer",
                        "counterparty": person["name"],
                        "direction": "out",
                        "amount": float(draw.choice((10, 15, 20, 25, 40, 50, 60, 85, 120))),
                    }
                )
        for day in sorted(rows):
            if not rows[day]:
                continue
            for account in ("bank-current", "card"):
                items = [r for r in rows[day] if r["account"] == account]
                if not items:
                    continue
                spec = self.unit("payment", account, account, f"statement-{account}", day)
                for item in items:
                    moment = rhythm.local(day, draw.randint(7 * 60, 21 * 60))
                    slot = self.slot(spec, moment, "owner", len=0, currency="GBP", **item)
                    slot["amount"] = f"{item['amount']:.2f}"
                    slot["reference"] = (
                        f"{item['counterparty'][:12].upper()} {self.rid(6, ALNUM)}"
                        if item["type"] in ("FPO", "SO")
                        else ""
                    )
                    slot["native"] = {"type": item["type"], "external_id": self.rid(18, ALNUM)}
                spec["slots"].sort(key=lambda s: s["time"])
                for i, s in enumerate(spec["slots"]):
                    s["slot"] = i
                self.close(spec)

    # ---- documents, transcripts, notes, tasks --------------------------------------------------------------
    def documents(self) -> None:
        draw = self.draw
        formats, shares = zip(*DOC_FORMATS.items(), strict=True)
        chains = 0
        files = 0
        big = 0
        while files < DOCUMENTS[0]:
            chain = chains < CHAINS[0] and draw.random() < 0.25
            account = "drive" if draw.random() < 0.75 else "local"
            domain = "work" if draw.random() < (0.8 if account == "drive" else 0.4) else "private"
            day = rhythm.pick_day(draw, domain)
            fmt = draw.choices(formats, shares)[0]
            spec = self.unit(
                "document", account, account, f"docs-{account}", day, format=fmt, domain=domain, chain=chain
            )
            versions = draw.randint(3, 5) if chain else 1
            moment = rhythm.local(day, rhythm.start_minute(draw, domain))
            length = rhythm.lognormal_len(draw, 5000, 12000, 900, 30000)
            is_big = big < 30 and not chain and fmt in ("xlsx", "pdf", "docx") and draw.random() < 0.05
            big += int(is_big)
            labels = version_labels(draw, versions)
            for v in range(versions):
                self.slot(
                    spec,
                    moment,
                    "owner",
                    len=length if v == 0 else 0,
                    version=v + 1,
                    version_label=labels[v],
                    big=is_big,
                )
                moment += timedelta(days=draw.randint(1, 12), minutes=draw.randint(-120, 120))
            # Clamped later versions would pile up on the as-of minute; they simply do not exist yet.
            spec["slots"] = [s for s in spec["slots"] if s["time"] < rhythm.iso(AS_OF) or s["version"] == 1]
            chains += int(chain)
            files += len(spec["slots"])
            if not chain and draw.random() < 0.025:
                spec["copy"] = True
                copy = self.slot(
                    spec,
                    rhythm.clamp(moment + timedelta(days=draw.randint(1, 40))),
                    "owner",
                    len=0,
                    version=1,
                    version_label="copy",
                    big=False,
                )
                copy["copy_of_slot"] = 0
                files += 1
            place = folder(draw, domain, account)
            for s in spec["slots"]:
                s["native"] = {"folder": place}
            self.close(spec)

    def transcripts(self) -> None:
        draw = self.draw
        colleagues = [
            p["id"] for p in self.world["people"] if p.get("domain") in ("work", "both") and p["id"] != "owner"
        ]
        private = [
            p["id"]
            for p in self.world["people"]
            if p.get("domain") in ("private", "both") and p["accounts"].get("phone") and p["id"] != "owner"
        ]
        for i in range(TRANSCRIPTS[0]):
            zoom = i % 10 < 7
            domain = "work" if zoom and draw.random() < 0.85 else "private"
            day = rhythm.pick_day(draw, domain)
            people = draw.sample(colleagues if domain == "work" else private, draw.randint(2, 5) if zoom else 1)
            sub = "zoom" if zoom else "phone-recorder"
            spec = self.unit("transcript", sub, sub, f"rec-{sub}", day, domain=domain)
            minutes = draw.randint(12, 45) if zoom else draw.randint(4, 18)
            start = rhythm.local(day, rhythm.start_minute(draw, domain, zoom))
            self.slot(
                spec,
                start,
                "owner",
                len=int(minutes * 400 * 0.55),
                duration_s=minutes * 60,
                participants=["owner", *people],
            )
            spec["people"] = ["owner", *people]
            self.close(spec)

    def notes(self) -> None:
        draw = self.draw
        for _ in range(NOTES[0]):
            daily = draw.random() < 0.4
            domain = "private" if draw.random() < 0.55 else "work"
            day = rhythm.pick_day(draw, domain)
            spec = self.unit("note", "obsidian", "notes", "vault", day, daily=daily, domain=domain)
            moment = rhythm.local(day, rhythm.start_minute(draw, domain))
            self.slot(spec, moment, "owner", len=rhythm.lognormal_len(draw, 1100, 2200, 150, 9000))
            self.close(spec)

    def tasks(self) -> None:
        draw = self.draw
        team = [p["id"] for p in self.world["people"] if p.get("relation") in ("report", "colleague")] or ["owner"]
        keys = draw.sample(range(100, 2600), TASKS[0])
        for n in range(TASKS[0]):
            day = rhythm.pick_day(draw, "work")
            spec = self.unit("task", "tracker", "tracker", "tracker", day)
            created = rhythm.local(day, rhythm.start_minute(draw, "work"))
            updated = rhythm.clamp(created + timedelta(days=draw.randint(0, 30), minutes=draw.randint(0, 600)))
            assignee = "owner" if draw.random() < 0.35 else draw.choice(team)
            comments = []
            moment = created
            for _ in range(draw.choices((0, 1, 2, 3), (35, 35, 20, 10))[0]):
                moment = rhythm.clamp(moment + (updated - created) / 3)
                comments.append(
                    {"author": draw.choice([assignee, "owner", draw.choice(team)]), "time": rhythm.iso(moment)}
                )
            slot = self.slot(
                spec,
                updated,
                "owner",
                len=rhythm.lognormal_len(draw, 450, 800, 80, 3000),
                assignee=assignee,
                created=rhythm.iso(created),
                status=draw.choices(("todo", "in_progress", "review", "done", "cancelled"), (15, 15, 8, 55, 7))[0],
                comments=comments,
            )
            slot["native"] = {"key": f"OPS-{keys[n]}"}
            self.close(spec)

    # ---- ids that need every unit first --------------------------------------------------------------------
    def telegram_ids(self) -> None:
        by_chat: dict[str, list[dict[str, Any]]] = defaultdict(list)
        containers = {c["id"]: c for c in self.world["containers"]}
        for spec in self.units:
            if spec["sub"] == "telegram":
                by_chat[spec["container"]] += [dict(s, _unit=spec["unit"]) for s in spec["slots"]]
        lookup = {(s["unit"], sl["slot"]): sl for s in self.units if s["sub"] == "telegram" for sl in s["slots"]}
        for chat, slots in by_chat.items():
            message_id = self.draw.randint(40, 4000)
            for item in sorted(slots, key=lambda s: s["time"]):
                message_id += self.draw.choice((1, 1, 1, 2, 3))
                real = lookup[(item["_unit"], item["slot"])]
                native = containers[chat]["native"]
                real["native"] = {
                    "chat_id": native["chat_id"],
                    "chat_type": native["chat_type"],
                    "message_id": message_id,
                    "from_id": None,
                }
        for spec in self.units:
            if spec["sub"] != "telegram":
                continue
            for s in spec["slots"]:
                if s["reply_to_slot"] is not None:
                    s["native"]["reply_to_message_id"] = spec["slots"][s["reply_to_slot"]]["native"]["message_id"]

    def slack_ids(self) -> None:
        containers = {c["id"]: c for c in self.world["containers"]}
        for spec in self.units:
            if not spec["sub"].startswith("slack"):
                continue
            native = containers[spec["container"]]["native"]
            for s in spec["slots"]:
                stamp = datetime.fromisoformat(s["time"]).timestamp()
                s["native"] = {
                    "team_id": native.get("team_id"),
                    "channel_id": native["channel_id"],
                    "channel_name": native["channel_name"],
                    "channel_type": native["channel_type"],
                    "ts": f"{int(stamp)}.{self.draw.randint(0, 999999):06d}",
                    "thread_ts": None,
                    "user_id": None,
                }
            for s in spec["slots"]:
                if s["thread"]:
                    parent = spec["slots"][s["reply_to_slot"]]
                    s["native"]["thread_ts"] = parent["native"]["ts"]
                    parent["native"]["thread_ts"] = parent["native"]["ts"]

    def whatsapp_native(self) -> None:
        containers = {c["id"]: c for c in self.world["containers"]}
        for spec in self.units:
            if spec["sub"] == "whatsapp":
                for s in spec["slots"]:
                    s["native"] = {"chat_name": containers[spec["container"]]["title"]}

    def build(self) -> list[dict[str, Any]]:
        self.messages()
        self.mail()
        self.calendar()
        self.calls()
        self.payments()
        self.documents()
        self.transcripts()
        self.notes()
        self.tasks()
        self.telegram_ids()
        self.slack_ids()
        self.whatsapp_native()
        author_ids(self.units, self.world, self.seed)
        self.select_1x()
        self.assign_senders()
        return self.units

    def select_1x(self) -> None:
        """Seeded whole-unit selection per kind and account. Calls and payments are re-selected by G3 once it knows
        which days hold facts; here they get a random base."""
        draw = random.Random(f"{self.seed}:select")  # noqa: S311  # nosec B311
        targets: dict[tuple[str, str], int] = {("message", k): v[1] for k, v in MESSAGES.items()}
        targets |= {("mail", f"{k}:human"): int(v[1] * v[2]) for k, v in MAIL.items()}
        targets |= {("mail", f"{k}:auto"): v[1] - int(v[1] * v[2]) for k, v in MAIL.items()}
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for spec in self.units:
            key = spec["sub"]
            if spec["kind"] == "mail":
                key = f"{spec['sub']}:{spec['mail_type']}"
            if spec["kind"] in ("document", "transcript", "note", "task", "call", "payment"):
                key = "all"
            if spec["kind"] == "calendar":
                key = "series" if spec.get("series") else "oneoff"
            groups[(spec["kind"], key)].append(spec)
        targets |= {
            ("document", "all"): DOCUMENTS[1],
            ("transcript", "all"): TRANSCRIPTS[1],
            ("note", "all"): NOTES[1],
            ("task", "all"): TASKS[1],
            ("call", "all"): CALLS[1],
            ("payment", "all"): PAYMENTS_1X,
            ("calendar", "oneoff"): CALENDAR_ONEOFF[1],
            ("calendar", "series"): 10**6,
        }
        for key, units in groups.items():
            target = targets[key]
            order = list(units)
            draw.shuffle(order)
            if key[0] == "document":
                chains = [u for u in order if u.get("chain")][: CHAINS[1]]
                order = chains + [u for u in order if not u.get("chain")]
            got = 0
            for spec in order:
                if got >= target:
                    break
                spec["sizes"] = ["1x", "10x"]
                got += len(spec["slots"])


def series_span(draw: random.Random, rule: str, minute: int) -> tuple[str, list[datetime]]:
    """A series' rule and its instances up to as-of. Most series ran for a while and ended (COUNT), the rest are still
    open and began in the last quarter of the span: open weekly series from day one would make nearly every calendar
    record a repeat (R6 wants about half)."""
    every = expand_rrule(rule, rhythm.local(SPAN_START, minute), AS_OF)
    if "FREQ=DAILY" not in rule and draw.random() < SERIES_OPEN_SHARE:
        return rule, every[draw.randint(len(every) * 3 // 4, len(every) - 2) :]
    first = draw.randint(0, len(every) - 2)
    instances = every[first : first + draw.randint(*SERIES_COUNT)]
    return f"{rule};COUNT={len(instances)}", instances


def author_ids(units: list[dict[str, Any]], world: dict[str, Any], seed: int) -> None:
    """Slack `user_id` and Telegram `from_id` from each slot's final author (G3 may hand a slot to the fact's
    speaker). An author with no account in that app gets an id drawn from the seed, never a world id (T2)."""
    people = {p["id"]: p for p in world["people"]}
    drawn: dict[tuple[str, str], str] = {}

    def draw_id(app: str, pid: str) -> str:
        if (app, pid) not in drawn:
            rnd = random.Random(f"{seed}:{app}:{pid}")  # noqa: S311  # nosec B311
            drawn[(app, pid)] = (
                str(rnd.randint(100_000_000, 7_999_999_999))
                if app == "telegram"
                else ("B" if pid.startswith("bot:") else "U") + "".join(rnd.choice(ALNUM) for _ in range(10))
            )
        return drawn[(app, pid)]

    for spec in units:
        if spec["sub"] == "telegram":
            for s in spec["slots"]:
                native = s["native"]
                if s["author"] == "channel":
                    native["from_id"] = f"channel{native['chat_id']}"
                else:
                    tid = people.get(s["author"], {}).get("accounts", {}).get("telegram_id")
                    native["from_id"] = f"user{tid or draw_id('telegram', s['author'])}"
        elif spec["sub"].startswith("slack"):
            workspace = "work" if spec["sub"] == "slack-work" else "community"
            for s in spec["slots"]:
                uid = people.get(s["author"], {}).get("accounts", {}).get("slack_user_id", {}).get(workspace)
                s["native"]["user_id"] = uid or draw_id(f"slack-{workspace}", s["author"])
    finish(units, world, seed)


def finish(units: list[dict[str, Any]], world: dict[str, Any], seed: int) -> None:
    """What depends on G3: a document's folder follows its final domain, a one-off event sits on the calendar of its
    matter and invites that matter's people, and every event was created some days before it starts. Runs at G2 and
    again after G3 (both through author_ids), with one stream per unit, so it gives the same result every time."""
    people = {p["id"]: p for p in world["people"]}
    arcs = {a["id"]: a for a in world.get("arcs") or []}
    plan_arc = {p["plan"]: p["arc"] for p in world.get("fact_plans") or [] if "plan" in p}
    for spec in units:
        if spec["kind"] not in ("document", "calendar"):
            continue
        draw = random.Random(f"{seed}:finish:{spec['unit']}")  # noqa: S311  # nosec B311
        arc = arcs.get(spec.get("arc") or "")
        if spec["kind"] == "document":
            domain = arc["domain"] if arc else spec.get("domain") or "work"
            spec["domain"] = domain
            place = (spec["slots"][0].get("native") or {}).get("folder")
            if place not in FOLDERS[(spec["account"], domain)]:
                place = draw.choice(FOLDERS[(spec["account"], domain)])
            for s in spec["slots"]:
                s.setdefault("native", {})["folder"] = place
            continue
        if not spec.get("series"):
            event_calendar(spec, arcs, plan_arc, people, draw)
        created(spec, draw)


def slot_arc(slot: dict[str, Any], plan_arc: dict[str, str]) -> str | None:
    for entry in slot.get("facts") or []:
        if entry.get("role") != "background" and entry.get("plan") in plan_arc:
            return plan_arc[entry["plan"]]
    return None


def event_calendar(
    spec: dict[str, Any],
    arcs: dict[str, dict[str, Any]],
    plan_arc: dict[str, str],
    people: dict[str, dict[str, Any]],
    draw: random.Random,
) -> None:
    """A one-off event day whose facts all belong to matters of the other domain moves to that calendar (a client
    session sat on the Family calendar); a work meeting of a matter invites that matter's work people."""
    sizes = {s["slot"]: len(s.get("attendees") or []) for s in spec["slots"]}
    domains = {arcs[a]["domain"] for a in (slot_arc(s, plan_arc) for s in spec["slots"]) if a in arcs}
    if len(domains) == 1:
        domain = domains.pop()
        cal = "work" if domain == "work" else "family"
        if cal != spec["sub"]:
            spec |= {"sub": cal, "account": f"calendar-{cal}", "container": f"cal-{cal}", "domain": domain}
            for s in spec["slots"]:
                s["native"]["calendar_name"] = "Work" if cal == "work" else "Family"
                s["attendees"], s["meeting"] = [], "solo"
                if cal == "work":
                    s["meeting"] = draw.choices(("solo", "one_to_one", "group"), ONEOFF_MEETINGS)[0]
                    sizes[s["slot"]] = {"solo": 0, "one_to_one": 1}.get(s["meeting"], draw.choice((2, 2, 3, 3, 4, 5)))
    if spec["sub"] != "work":
        return
    staff = sorted(p for p, v in people.items() if v.get("relation") in WORK_INVITEES)
    for s in spec["slots"]:
        want = sizes[s["slot"]]
        if not want:
            continue
        arc = arcs.get(slot_arc(s, plan_arc) or spec.get("arc") or "")
        own = [p for p in (arc or {}).get("people") or [] if people.get(p, {}).get("relation") in WORK_INVITEES]
        keep = [p for p in s.get("attendees") or [] if p in people and p not in own]
        pool = own + keep + [p for p in staff if p not in own and p not in keep]
        s["attendees"] = sorted(draw.sample(own, min(len(own), want))) if own else []
        s["attendees"] += [p for p in pool if p not in s["attendees"]][: want - len(s["attendees"])]


def created(spec: dict[str, Any], draw: random.Random) -> None:
    """ICS CREATED (DEBT-3): an event is put in the calendar one to three weeks ahead, in the day; an override keeps
    its series' value."""
    first = datetime.fromisoformat(spec["slots"][0]["time"])
    master: str | None = None
    for s in spec["slots"]:
        if spec.get("series") and master is not None:
            s["native"]["created"] = master
            continue
        start = first if spec.get("series") else datetime.fromisoformat(s["time"])
        moment = start - timedelta(days=draw.randint(1, 21))
        stamp = rhythm.iso(rhythm.local(moment.date(), draw.randint(8 * 60, 21 * 60)))
        s["native"]["created"] = master = min(stamp, rhythm.iso(AS_OF))


def chat_type(ctype: str) -> str:
    return {
        "slack_channel": "group",
        "group_dm": "group",
        "dm": "dm",
        "group": "group",
        "large_group": "large_group",
        "channel": "channel",
    }[ctype]


def media(draw: random.Random, sub: str) -> dict[str, Any]:
    kind = draw.choices(("photo", "video_file", "voice_message", "sticker", "file"), (55, 10, 15, 10, 10))[0]
    stamp = f"{draw.randint(1000, 9999)}"
    names = {
        "photo": f"IMG_{stamp}.jpg",
        "video_file": f"VID_{stamp}.mp4",
        "voice_message": f"PTT-{stamp}.opus",
        "sticker": "sticker.webp",
        "file": draw.choice((f"Scan_{stamp}.pdf", f"notes_{stamp}.docx", f"export_{stamp}.csv")),
    }
    if sub.startswith("slack"):
        kind = draw.choice(("photo", "file"))
    return {"type": kind, "file_name": names[kind]}


def version_labels(draw: random.Random, n: int) -> list[str]:
    styles = [
        ["v1", "v2", "v3", "v4", "FINAL"],
        ["draft", "v2", "v3", "FINAL", "FINAL (1)"],
        ["v0.1", "v0.2", "v1.0", "v1.1", "v2.0"],
        ["v1", "v2", "FINAL", "FINAL v2", "FINAL (1)"],
    ]
    style = draw.choice(styles)
    return [*style[: n - 1], style[-2] if n < len(style) else style[-1]] if n > 1 else [""]


# Folders by account and domain (RISK-5: a custody note sat in Shared/Finance, a conference talk in Kids).
FOLDERS = {
    ("local", "work"): ("Documents/Work", "Downloads", "Desktop"),
    ("local", "private"): ("Documents", "Downloads", "Documents/House", "Documents/Kids", "Desktop"),
    ("drive", "work"): (
        "Customer Ops",
        "Customer Ops/Support",
        "Customer Ops/Onboarding",
        "Shared/Finance",
        "Customer Ops/Hiring",
        "Shared/Vendors",
        "My Drive",
    ),
    ("drive", "private"): ("My Drive", "My Drive/Home", "My Drive/Running Club", "My Drive/School"),
}
WORK_INVITEES = world_mod.WORK_RELATIONS


def folder(draw: random.Random, domain: str, account: str) -> str:
    return draw.choice(FOLDERS[(account, domain)])


FIRST = [
    "Copper",
    "Larch",
    "Bramble",
    "Harbour",
    "Juniper",
    "Willow",
    "Marlow",
    "Thistle",
    "Penny",
    "Fernhill",
    "Oakridge",
    "Saltmarsh",
    "Kettle",
    "Hollin",
    "Brindle",
    "Quayside",
    "Lantern",
    "Meadow",
    "Corner",
    "Elm",
    "Ashby",
    "Rook",
    "Linden",
    "Wren",
    "Cobble",
    "Foxglove",
    "Heron",
    "Pebble",
    "Sorrel",
    "Tansy",
]
SECOND = [
    "Grocers",
    "Pantry",
    "Kitchen",
    "Bakehouse",
    "Cycles",
    "Books",
    "Hardware",
    "Pharmacy",
    "Coffee",
    "Deli",
    "Outdoors",
    "Garden Centre",
    "Florist",
    "Butchers",
    "Laundry",
    "Toys",
    "Pet Supplies",
    "Fuel",
    "Market",
    "Taproom",
    "Noodle Bar",
    "Pizzeria",
    "Opticians",
    "Stationers",
    "Fitness",
    "Cinema",
    "Parking",
    "Rail",
    "Taxis",
    "Home Store",
]


def merchant_names(draw: random.Random, n: int) -> list[str]:
    pairs = [f"{a} {b}" for a in FIRST for b in SECOND]
    draw.shuffle(pairs)
    return pairs[:n]


def build(world_dir: Path, data: Path, seed: int = SEED) -> dict[str, Any]:
    world = world_mod.load(world_dir)
    units = Builder(world, seed).build()
    sealed = sealed_dir(data)
    # G3 reads this G2 copy and writes specs.jsonl, so the ledger step can run again without placing facts twice.
    write_sealed(sealed / "specs-g2.jsonl", "".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units))
    return summary(units)


def summary(units: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for size in ("1x", "10x"):
        records: Counter[str] = Counter()
        count: Counter[str] = Counter()
        for spec in units:
            if size in spec["sizes"]:
                key = f"{spec['kind']}/{spec['sub']}" + (f"/{spec['mail_type']}" if spec["kind"] == "mail" else "")
                records[key] += len(spec["slots"])
                count[key] += 1
        out[size] = {
            "units": dict(sorted(count.items())),
            "records": dict(sorted(records.items())),
            "total_records": sum(records.values()),
        }
    last = max(s["time"] for u in units for s in u["slots"])
    out["latest"] = last
    out["after_as_of"] = sum(1 for u in units for s in u["slots"] if s["time"] > rhythm.iso(AS_OF))
    out["span_end"] = SPAN_END.isoformat()
    return out

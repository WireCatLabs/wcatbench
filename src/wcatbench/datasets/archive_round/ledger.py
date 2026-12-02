"""The event ledger (design 14, Amendment A1): what happens in the owner's world, laid over the thread specs before the
write. Keys are picked from it after the write, by scripts/memory-r2/pick_keys.py.

1. `assign` (script, seeded): every spec gets 0-k event slots by its chat type or kind, the same rule for every spec.
   The slots are joined into events: standalone facts, changes and cancellations of an earlier event, look-alike pairs
   (the same subject in a look-alike project with another value), one-sided subjects (only the look-alike has it),
   near-name pairs (two people with near names, the same subject), linked pairs across kinds, sequels (a later step of
   the same matter), and payments (some in series to one counterparty). Most events carry no number; which carry one,
   and of what type, is drawn per chat type and kind.
2. `fill` (Claude, a few calls): the wording of each event, with a placeholder where a number goes.
3. `values` (script): each placeholder gets a value drawn like ordinary talk, unique in the ledger where it matters.

The ledger holds about 5-10 times more events of each question type than the bank needs
(`QUOTA` in scripts/memory-r2/pick_keys.py).
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import COUNTS, llm, usage_prefix, world
from wcatbench.datasets.archive_round.specs import people_index

# Event slots per spec: (chance of at least one, events per written record beyond the first).
# Pilot 1: with about 0.35 events per chat message, 41 % of work-group text messages and 20 % of large-group ones
# carried an event, and fact-carrying messages against plain chatter gave the giveaway 0.75 on chats. Real chat-days
# are mostly about something, so most messages now carry a small everyday event.
DENSITY = {
    "work_group": (0.98, 0.7),
    "work_dialog": (0.98, 0.7),
    "personal_dialog": (0.9, 0.6),
    "personal_group": (0.9, 0.6),
    "large_group": (0.95, 0.45),
    "channel": (0.85, 0.0),
    "human": (0.95, 0.5),
    "auto": (0.6, 0.0),
    "calendar": (1.0, 0.0),
    "call": (0.35, 0.0),
    "transcript": (1.0, 0.0),
    "video": (1.0, 1.0),
    "document": (1.0, 1.0),
    "note": (0.85, 0.0),
    "task": (1.0, 0.0),
    "payment": (1.0, 0.0),
}
EXTRA_CAP = {"video": 1, "document": 1}

# Chance that an event carries a number, by where it is first said (owner's profile: digits in about a quarter of
# chat messages, money in 2-3 % of 1-1 and small-group messages).
NUMBER = {
    "work_group": 0.15,
    "work_dialog": 0.15,
    "personal_dialog": 0.08,
    "personal_group": 0.08,
    "large_group": 0.15,
    "channel": 0.3,
    "human": 0.3,
    "auto": 0.6,
    "calendar": 0.1,
    "call": 0.2,
    "transcript": 0.3,
    "video": 0.3,
    "document": 0.45,
    "note": 0.3,
    "task": 0.2,
    "payment": 0.0,
}
# Which number, given one. Money is rarer in chats than in mail and documents.
NUMBER_TYPES = {
    "chat": {"SUM": 0.25, "DATE": 0.25, "TIME": 0.2, "COUNT": 0.22, "PCT": 0.08},
    "other": {"SUM": 0.3, "DATE": 0.25, "TIME": 0.1, "COUNT": 0.25, "PCT": 0.1},
}

# Events of each relation the assignment aims at, before standalone facts fill the rest.
# About 8x the bank's quota per type, so the picker's rejection rules still leave a random choice (review RISK-5).
WANT = {"update": 48, "cancel": 24, "lookalike": 32, "oneside": 40, "nearname": 24, "link": 40, "sequel": 32}
# Payment runs per counterparty, the same draw for every payment (DESIGN 14, round 4).
RUN_SIZES = [4, 4, 4, 3, 2, 1, 1]
ORG_SHARE = 0.3
DEBIT_SHARE = 0.85
# A change, cancellation, sequel or linked step follows its first event within this many days (review BUG-3).
FOLLOW = (6, 90)
SECOND_PLACE = 0.2
MEETING = ("calendar", "video", "transcript", "call")  # a standalone event also said in a second thread later


def place(spec: dict[str, Any], chats: dict[str, dict[str, Any]]) -> str:
    """The density row of a spec: its chat kind for messages, mail type, else its kind."""
    if spec["kind"] == "message":
        return str(chats[spec["where"]].get("kind", "work_group"))
    if spec["kind"] == "mail":
        return str(spec["sub"])
    return str(spec["kind"])


def family(spec: dict[str, Any]) -> str:
    return "message" if spec["kind"] == "message" else str(spec["sub"]) if spec["kind"] == "mail" else spec["kind"]


class Assign:
    def __init__(self, plan: dict[str, Any], specs: list[dict[str, Any]], seed: int, scale: float = 1.0) -> None:
        self.plan = plan
        # Relations grow with the size, so a bigger set keeps 1x's share of them (the bank's types stay fillable).
        self.want = {r: round(n * scale) for r, n in WANT.items()}
        self.scale = scale
        self.specs = specs
        self.rng = random.Random(seed + 14)  # noqa: S311  # nosec B311
        self.people = people_index(plan)
        self.chats = {c["key"]: c for c in plan["chats"]}
        self.projects = {p["key"]: p for p in plan["projects"]}
        self.events: list[dict[str, Any]] = []
        self.free: dict[str, int] = {}
        # Spec order kept inside each index, so a filtered scan returns what a full scan would (same seeded draw).
        self.by_project: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        self.by_person: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in specs:
            self.by_project[item.get("project")].append(item)
            for person in dict.fromkeys(item["people"]):
                self.by_person[person].append(item)

    def slots(self) -> None:
        for item in self.specs:
            row = place(item, self.chats)
            first, extra = DENSITY[row]
            count = 0
            if self.rng.random() < first:
                count = 1 + sum(self.rng.random() < extra for _ in range(max(0, item["n"] - 1)))
                count = min(count, 1 + EXTRA_CAP.get(row, 99))
            self.free[item["id"]] = count

    def open(self, **want: Any) -> list[dict[str, Any]]:
        out = []
        scan = (
            self.by_project.get(want["project"], [])
            if "project" in want
            else self.by_person.get(want["person"], [])
            if "person" in want
            else self.specs
        )
        for item in scan:
            if self.free[item["id"]] <= 0:
                continue
            if "project" in want and item.get("project") != want["project"]:
                continue
            if "kind" in want and item["kind"] != want["kind"]:
                continue
            if "person" in want and want["person"] not in item["people"]:
                continue
            if "not_family" in want and family(item) == want["not_family"]:
                continue
            if "after" in want and item["date"] <= want["after"]:
                continue
            if "before" in want and item["date"] >= want["before"]:
                continue
            if want.get("no_auto") and item["kind"] == "mail" and item["sub"] == "auto":
                continue
            out.append(item)
        return out

    def author(self, item: dict[str, Any], person: str | None = None) -> str:
        if person:
            return person
        if item["kind"] == "message":
            chat = self.chats[item["where"]]
            if chat["type"] == "channel":
                return str(chat["members"][0])
        if item["kind"] == "mail" and item["sub"] == "auto":
            return str(item["sender"])
        return str(self.rng.choice(item["people"]))

    def number(self, item: dict[str, Any]) -> str | None:
        row = place(item, self.chats)
        if self.rng.random() >= NUMBER[row]:
            return None
        table = NUMBER_TYPES["chat" if item["kind"] == "message" else "other"]
        return self.rng.choices(list(table), weights=list(table.values()))[0]

    def add(self, item: dict[str, Any], rel: str, **rest: Any) -> dict[str, Any]:
        self.free[item["id"]] -= 1
        person = rest.pop("person", None)
        event = {
            "id": f"e{len(self.events) + 1:04d}",
            "rel": rel,
            "project": item.get("project"),
            "date": item["date"],
            "spec": item["id"],
            "places": [item["id"]],
            "family": family(item),
            "where": place(item, self.chats),
            "author": self.author(item, person),
            "people": item["people"],
            "number": rest.pop("number") if "number" in rest else self.number(item),
            **rest,
        }
        self.events.append(event)
        return event

    def pick(self, pool: list[dict[str, Any]]) -> dict[str, Any] | None:
        return self.rng.choice(pool) if pool else None

    def pairs(self) -> None:
        lookalike = {k: p["lookalike_of"] for k, p in self.projects.items() if p.get("lookalike_of")}
        near = {p["key"]: p["near_name_of"] for p in self.plan["people"] if p.get("near_name_of")}
        projects = list(self.projects)
        tries = 0
        made: dict[str, int] = defaultdict(int)
        want = {
            r: n
            for r, n in self.want.items()
            if (r not in ("lookalike", "oneside") or lookalike) and (r != "nearname" or near)
        }
        while any(made[r] < n for r, n in want.items()) and tries < 20000 * self.scale:
            tries += 1
            rel = self.rng.choice([r for r, n in want.items() if made[r] < n])
            if rel in ("update", "cancel", "sequel", "link"):
                project = self.rng.choice(projects)
                pool = self.open(project=project, no_auto=True)
                if rel == "cancel":
                    # A meeting, call or calendar event happens on its own date: cancelling it weeks later is
                    # nonsense (review data-10x DATA-6).
                    pool = [s for s in pool if family(s) not in MEETING]
                first = self.pick(pool)
                if not first:
                    continue
                start = date.fromisoformat(first["date"])
                rule: dict[str, Any] = {
                    "project": project,
                    "no_auto": True,
                    "after": (start + timedelta(days=FOLLOW[0] if rel != "link" else 0)).isoformat(),
                    "before": (start + timedelta(days=FOLLOW[1])).isoformat(),
                }
                if rel in ("update", "cancel", "link"):
                    rule["not_family"] = family(first)
                second = self.pick([s for s in self.open(**rule) if s["id"] != first["id"]])
                if not second:
                    continue
                a = self.add(first, rel, side="a")
                # A change keeps the type of value it changes; a cancellation has none of its own.
                same = {"update": {"number": a["number"]}, "cancel": {"number": None}}.get(rel, {})
                b = self.add(second, rel, side="b", pair=a["id"], **same)
                a["pair"] = b["id"]
            elif rel in ("lookalike", "oneside"):
                project = self.rng.choice(list(lookalike))
                first = self.pick(self.open(project=project, no_auto=True))
                if not first:
                    continue
                if rel == "oneside":
                    self.add(first, rel, side="a", absent=lookalike[project])
                else:
                    second = self.pick(self.open(project=lookalike[project], no_auto=True))
                    if not second:
                        continue
                    a = self.add(first, rel, side="a")
                    b = self.add(second, rel, side="b", pair=a["id"], number=a["number"])
                    a["pair"] = b["id"]
            elif rel == "nearname":
                person = self.rng.choice(list(near))
                first = self.pick(self.open(person=person, no_auto=True))
                if not first:
                    continue
                # Both sides in the same project when the two people share one, so the subjects can match (BUG-2).
                second = self.pick(
                    self.open(person=near[person], project=first.get("project"), no_auto=True)
                ) or self.pick(self.open(person=near[person], no_auto=True))
                if not first or not second or first["id"] == second["id"]:
                    continue
                a = self.add(first, rel, side="a", person=person, entity=person)
                b = self.add(
                    second, rel, side="b", person=near[person], entity=near[person], pair=a["id"], number=a["number"]
                )
                a["pair"] = b["id"]
            made[rel] += 1

    def payments(self) -> None:
        """Every payment record is a ledger event; its counterparty, amount and direction are script fields. Every
        counterparty gets a run of one to four payments by the same draw, and a run of four or three puts three in one
        year (a fourth in another). A run whose three in-year payments are debits is an aggregation series. Before
        this, only series counterparties recurred and only series were all debits, so they stood out (pilot 3)."""
        pays = [s for s in self.specs if s["kind"] == "payment" and self.free[s["id"]] > 0]
        self.rng.shuffle(pays)
        persons = [k for k, p in self.people.items() if k != "owner"]
        self.rng.shuffle(persons)
        orgs = sorted({p.get("org") or "" for p in self.people.values()} - {"", "семья", "друзья", "дом"})
        self.rng.shuffle(orgs)
        by_year: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in pays:
            by_year[item["date"][:4]].append(item)
        run = 0
        while any(by_year.values()):
            run += 1
            size = self.rng.choice(RUN_SIZES)
            if orgs and (self.rng.random() < ORG_SHARE or not persons):
                who = orgs.pop()
            elif persons:
                who = persons.pop()
            else:
                break
            in_year = min(size, 3)
            years = [y for y, items in by_year.items() if len(items) >= in_year] or [
                y for y, items in by_year.items() if items
            ]
            year = self.rng.choice(sorted(years))
            take = by_year[year][:in_year]
            by_year[year] = by_year[year][len(take) :]
            others = sorted(y for y, items in by_year.items() if y != year and items)
            extra = [by_year[self.rng.choice(others)].pop()] if size == 4 and others else []
            directions = ["debit" if self.rng.random() < DEBIT_SHARE else "credit" for _ in take]
            series = len(take) == 3 and who in self.people and set(directions) == {"debit"}
            for item, direction, outside in [
                *zip(take, directions, [False] * 3, strict=False),
                *[(x, "debit" if self.rng.random() < DEBIT_SHARE else "credit", True) for x in extra],
            ]:
                if who in self.people:
                    item["people"] = ["owner", who]
                fields: dict[str, Any] = {"run": f"r{run}", "counterparty": who, "direction": direction}
                if series:
                    fields |= {"series": f"r{run}", "outside": outside} if outside else {"series": f"r{run}"}
                self.add(item, "payment", person="owner", number=None, **fields)

    def rest(self) -> None:
        for item in self.specs:
            while self.free[item["id"]] > 0:
                event = self.add(item, "single")
                if self.rng.random() < SECOND_PLACE and item["kind"] != "payment":
                    later = (date.fromisoformat(item["date"]) + timedelta(days=1)).isoformat()
                    soon = (date.fromisoformat(item["date"]) + timedelta(days=30)).isoformat()
                    rule: dict[str, Any] = {"after": later, "before": soon, "no_auto": True}
                    if item.get("project"):
                        rule["project"] = item["project"]
                    other = self.pick(
                        [
                            s
                            for s in self.open(**rule)
                            if s["id"] != item["id"] and (item.get("project") or event["author"] in s["people"])
                        ]
                    )
                    if other:
                        self.free[other["id"]] -= 1
                        event["places"].append(other["id"])

    def run(self) -> list[dict[str, Any]]:
        self.slots()
        self.payments()
        self.pairs()
        self.rest()
        for event in self.events:
            event.setdefault("entity", entity_of(event))
        return self.events


def entity_of(event: dict[str, Any]) -> str | None:
    """What a question about the event names: its project, else its author, else (the owner's own event) the other
    person in it."""
    if event.get("project"):
        return str(event["project"])
    if event["author"] != "owner":
        return str(event["author"])
    return next((str(p) for p in event.get("people") or [] if p != "owner"), None)


def assign(plan: dict[str, Any], specs: list[dict[str, Any]], seed: int, scale: float = 1.0) -> list[dict[str, Any]]:
    return Assign(plan, specs, seed, scale).run()


def number(event_id: str) -> int:
    return int(event_id[1:])


FILL_SYSTEM = (
    "You write the event ledger of a fully fictional Russian person's archive, as test data for a memory benchmark. "
    "Everything is invented. Reply with one JSON object only, no prose, no Markdown fence."
)

FILL = """Here is the world (people, projects, chats):
{world}

Background storylines of these projects (for flavour; do not copy their numbers):
{story}

Below are event slots. Each slot is something that happens in the owner's life and is later said in a chat, a mail,
a call, a meeting, a document, a note, a task or a payment. For every slot write what happens. JSON object
{{"events": [{{"id", "subject", "text", "value"}}]}}, one item per slot, same ids.

- "subject": 2–6 Russian words naming what the event is about, as people would say it («окно доставки в Мытищах»,
  «кто ведёт приёмку тары», «корт на четверг»).
- "text": one or two Russian sentences: what happened or was decided, who did it, concrete and ordinary. Name people
  by name. Most events are not news: a hand-over, a meeting moved, a choice made, a problem found, who does what,
  a reminder, a small fact about a person. It must fit the place, the date and the people of the slot.
- If the slot has "number": T, the text holds exactly one placeholder {{T}} ({{SUM}} rubles, {{DATE}} a day and
  month, {{TIME}} a clock time, {{COUNT}} a count, {{PCT}} a percent) and no other digits. The script puts the value
  in. Without "number", the text holds no digits at all.
- "value": the exact part of the text a question about this event would ask for: the placeholder when there is one,
  else a short phrase copied from the text (a person's name, an organisation, a place, an option, a weekday, a
  product: 1–4 words), specific enough that it is not said elsewhere about the same subject.
- Relations, when a slot has them:
  - "update": side b changes the value of side a (same subject, a later date, another value: the text of b says what
    changed);
  - "cancel": side b cancels side a (same subject; b has no value of its own: its value is the word that says it is
    cancelled, «отменили», «не будет», «отказались»); side a plans something for later than side b's date
    ("cancelled_on"): a month, a season or a date after it, never a weekday, «завтра» or a clock time, so the plan
    has not happened yet when it is cancelled;
  - "lookalike": a and b are the same subject in two look-alike projects (b copies a's subject word for word), with
    different values;
  - "oneside": a subject that this project has and its look-alike project ("absent") does not; nothing in the text
    may say the look-alike has it too;
  - "nearname": a and b are said by or about two different people with near names; b has the same subject as a
    (copy a's subject word for word) and another value;
  - "link": b is a later or parallel step that refers to a (a payment after a meeting, a mail after a call): b's text
    names what a decided, so a question needs both;
  - "sequel": b is a later step of the same matter as a (a launch after a decision, a delivery after an order).
  - "payment": a bank payment; "direction" debit means the owner pays "counterparty", credit means "counterparty"
    pays the owner (a refund, a debt returned, a fee received); "text" says who pays whom for what in a few words (no
    amount: the script adds it), "value" is the purpose as a short phrase; in a series, each payment of the series is
    for a similar thing in a different month.
- Values differ between all slots: no two slots share a value phrase.

Slots:
{slots}
"""


def slot_line(
    event: dict[str, Any],
    plan: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    by_event: dict[str, dict[str, Any]] | None = None,
) -> str:
    people = people_index(plan)
    chats = {c["key"]: c for c in plan["chats"]}

    def who(key: str) -> str:
        return str(people[key]["name"]) if key in people else key

    item: dict[str, Any] = {"id": event["id"], "date": event["date"], "rel": event["rel"]}
    if event.get("project"):
        item["project"] = event["project"]
    item["author"] = who(event["author"])
    item["place"] = event["where"]
    if event["family"] == "message":
        item["chat"] = chats[by_id[event["spec"]]["where"]]["title"]
    item["people"] = [who(k) for k in event["people"][:6]]
    if event.get("number"):
        item["number"] = event["number"]
    for name in ("side", "pair", "absent", "series", "direction"):
        if event.get(name):
            item[name] = event[name]
    if by_event and event["rel"] == "cancel" and event.get("side") == "a" and event.get("pair") in by_event:
        item["cancelled_on"] = by_event[event["pair"]]["date"]
    if event.get("counterparty"):
        item["counterparty"] = who(event["counterparty"])
    return json.dumps(item, ensure_ascii=False)


def clusters(events: list[dict[str, Any]], plan: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Calls of at most 60 slots; a pair stays in one call so its two sides are written together."""
    domain = {p["key"]: p["domain"] for p in plan["projects"]}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_id = {e["id"]: e for e in events}
    for event in events:
        root = event if not event.get("pair") or event.get("side") == "a" else by_id[event["pair"]]
        name = "nearname" if root["rel"] == "nearname" else domain.get(root.get("project") or "", "side")
        groups[name].append(event)
    out = []
    for items in groups.values():
        # By number, not text: past e9999 a text sort splits a pair across calls.
        items.sort(key=lambda e: (number(e["id"]), 0) if e.get("side") != "b" else (number(e["pair"]), 1))
        chunk: list[dict[str, Any]] = []
        for event in items:
            if len(chunk) >= 60 and event.get("side") != "b":
                out.append(chunk)
                chunk = []
            chunk.append(event)
        if chunk:
            out.append(chunk)
    return out


def fill(
    world_dir: Path,
    size_dir: Path,
    events: list[dict[str, Any]],
    specs: list[dict[str, Any]],
    model: str,
    ledger: llm.Ledger,
    workers: int = 1,
) -> None:
    """Claude writes subject, text and value of every slot, one call per cluster, each reply kept on disk, `workers`
    calls at a time. A limit stops the run; a restart skips the clusters already on disk."""
    plan = json.loads((world_dir / "world-a1.json").read_text())
    story = json.loads((world_dir / "story.json").read_text())["events"]
    by_spec = {s["id"]: s for s in specs}
    raw_dir = size_dir / "ledger-raw"
    raw_dir.mkdir(exist_ok=True)
    slim = {
        "owner": plan["owner"],
        "company": plan["company"],
        "projects": [
            {k: p[k] for k in ("key", "name", "domain", "aliases", "summary", "lookalike_of")} for p in plan["projects"]
        ],
        "people": [{k: p.get(k) for k in ("key", "name", "short", "role", "org", "projects")} for p in plan["people"]],
    }
    prefix = usage_prefix(size_dir.name)
    by_event = {e["id"]: e for e in events}

    def one(n: int, chunk: list[dict[str, Any]]) -> None:
        path = raw_dir / f"fill-{n + 1:02d}.json"
        projects = {e.get("project") for e in chunk}
        lines = "\n".join(slot_line(e, plan, by_spec, by_event) for e in chunk)
        prompt = FILL.format(
            world=json.dumps(slim, ensure_ascii=False),
            story=json.dumps([s for s in story if s["project"] in projects][:40], ensure_ascii=False),
            slots=lines,
        )
        text = llm.claude(prompt, FILL_SYSTEM, model, ledger, f"{prefix}ledger-fill-{n + 1:02d}", timeout=2400)
        reply = world.parse(text)
        path.write_text(json.dumps(reply, ensure_ascii=False, indent=1))
        print(f"fill {n + 1}: {len(reply.get('events', []))} of {len(chunk)} slots", flush=True)  # noqa: T201

    todo = [(n, c) for n, c in enumerate(clusters(events, plan)) if not (raw_dir / f"fill-{n + 1:02d}.json").exists()]
    print(f"{len(todo)} fill calls to make", flush=True)  # noqa: T201
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(one, n, c) for n, c in todo]
        done, _ = wait(futures, return_when=FIRST_EXCEPTION)
        for future in done:
            if future.exception() is not None:
                for pending in futures:
                    pending.cancel()
                raise future.exception()  # type: ignore[misc]


MONTHS = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]
# Draws of a value before ledger-wide uniqueness gives way to uniqueness within the entity.
UNIQUE_TRIES = 200
PLACEHOLDER = re.compile(r"\{(SUM|DATE|TIME|COUNT|PCT)\}")


def chat_sum(rng: random.Random) -> int:
    value = rng.lognormvariate(8.6, 1.3)
    step = 10 if value < 3000 else 100 if value < 100000 else 1000
    return max(200, round(value / step) * step)


def draw_value(kind: str, event: dict[str, Any], rng: random.Random) -> tuple[str, list[str]]:
    """A value and its forms. Values are drawn like ordinary talk: many round, some not."""
    if kind == "SUM":
        value = chat_sum(rng)
        text = f"{value:,}".replace(",", " ")
        return f"{text} ₽", [text, str(value)]
    if kind == "DATE":
        when = date.fromisoformat(event["date"]) + timedelta(days=rng.randint(2, 45))
        return f"{when.day} {MONTHS[when.month - 1]}", [
            f"{when.day} {MONTHS[when.month - 1]}",
            f"{when.day:02d}.{when.month:02d}",
        ]
    if kind == "TIME":
        hour = rng.choice([8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21])
        minute = rng.choice([0, 0, 15, 30, 30, 45, 10, 20, 40, 50])
        return f"{hour}:{minute:02d}", [f"{hour}:{minute:02d}", f"{hour}.{minute:02d}"]
    if kind == "COUNT":
        value = max(3, round(rng.lognormvariate(3.6, 1.1)))
        return str(value), [str(value)]
    value = rng.randint(3, 45)
    return f"{value}%", [f"{value}%", f"{value} %", f"{value} процент"]


def values(size_dir: Path, events: list[dict[str, Any]], seed: int) -> tuple[list[dict[str, Any]], list[str]]:
    """Merge Claude's wording into the slots and put a value into each placeholder. Returns the ledger and the
    problems: a slot without wording, digits outside the placeholder, a value not in its text."""
    rng = random.Random(seed + 15)  # noqa: S311  # nosec B311
    written: dict[str, dict[str, Any]] = {}
    for path in sorted((size_dir / "ledger-raw").glob("fill-*.json")):
        for item in json.loads(path.read_text()).get("events", []):
            written[item["id"]] = item
    problems = []
    taken: set[str] = set()
    taken_in: set[tuple[str, str]] = set()
    # Ledger-wide uniqueness pushed 10x counts to the tail (median 303 against 45.5 at 1x, review data-10x DATA-7):
    # past 10x a value is unique only within its entity, which is what the uniqueness check reads. 1x and 10x keep
    # the rule their written records were made with.
    wide = UNIQUE_TRIES if size_dir.name in ("1x", "10x") else 0
    by_id = {e["id"]: e for e in events}
    out = []
    for event in events:
        item = written.get(event["id"])
        if not item:
            problems.append(f"{event['id']}: not written")
            continue
        text, value = str(item.get("text", "")), str(item.get("value", ""))
        kinds = PLACEHOLDER.findall(text)
        want = event.get("number")
        if want and kinds != [want]:
            problems.append(f"{event['id']}: wants one {{{want}}}, text has {kinds}")
        if re.search(r"\d", PLACEHOLDER.sub("", text)):
            problems.append(f"{event['id']}: digits outside the placeholder")
        forms: list[str] = []
        if kinds:
            pair = by_id.get(event.get("pair") or "")
            # The date a change or cancellation is about lies after the change itself (review BUG-3).
            later = by_id.get(event.get("pair") or "") if event["rel"] in ("update", "cancel") else None
            anchor = event | {"date": later["date"]} if later and event.get("side") == "a" else event
            scope = event.get("entity") or entity_of(event) or ""
            tries = 0
            while True:
                tries += 1
                shown, forms = draw_value(kinds[0], anchor, rng)
                same_pair = bool(pair and pair.get("shown") == shown)
                # Unique in the whole ledger while the value space allows; past that (PCT has 43 values, and 10x has
                # about 250 PCT events: the old loop never ended), unique within the event's entity, which is what
                # the uniqueness check reads; past that, only different from its pair.
                clash = (
                    shown in taken
                    if tries <= wide
                    else (scope, shown) in taken_in
                    if tries <= wide + 10 * UNIQUE_TRIES
                    else False
                )
                if not (clash or same_pair) or (kinds[0] in ("TIME", "DATE") and not same_pair):
                    break
            if kinds[0] in ("SUM", "COUNT", "PCT"):
                taken.add(shown)
                taken_in.add((scope, shown))
            event["shown"] = shown
            text = PLACEHOLDER.sub(shown, text, count=1)
            value = shown
        elif value and value not in text:
            problems.append(f"{event['id']}: value {value!r} not in its text")
        if event["rel"] == "payment":
            event["amount"] = chat_sum(rng) if not event.get("series") else round(rng.uniform(1500, 9000) / 10) * 10
            while f"{event['amount']:,}".replace(",", " ") in taken:
                event["amount"] += 10
            taken.add(f"{event['amount']:,}".replace(",", " "))
            event.setdefault("direction", "debit")
        out.append(
            event
            | {
                "subject": item.get("subject", ""),
                "text": text,
                "value": value,
                "forms": forms or ([value] if value else []),
            }
        )
    return out, problems


def build(world_dir: Path, size_dir: Path, seed: int, model: str, usage: llm.Ledger, workers: int = 1) -> list[str]:
    """assign → fill → values; writes ledger.json and puts each event into the specs that say it. Returns problems."""
    plan = json.loads((world_dir / "world-a1.json").read_text())
    specs = [json.loads(line) for line in (size_dir / "specs.jsonl").read_text().splitlines()]
    for item in specs:
        item["events"] = []
    slots_path = size_dir / "ledger-slots.json"
    if slots_path.exists():
        events = json.loads(slots_path.read_text())
    else:
        scale = max(1.0, sum(COUNTS.get(size_dir.name, COUNTS["1x"]).values()) / sum(COUNTS["1x"].values()))
        events = assign(plan, specs, seed, scale)
        made = Counter(e["rel"] for e in events if e.get("side") != "b")
        want = {r: round(n * scale) for r, n in WANT.items()}
        print(json.dumps({"made": dict(made), "want": want}, ensure_ascii=False), flush=True)  # noqa: T201
        slots_path.write_text(json.dumps(events, ensure_ascii=False, indent=1))
    fill(world_dir, size_dir, events, specs, model, usage, workers)
    final, problems = values(size_dir, events, seed)
    by_spec = {s["id"]: s for s in specs}
    people = people_index(plan)
    for event in final:
        for spec_id in event["places"]:
            by_spec[spec_id]["events"].append({"id": event["id"], "author": event["author"], "text": event["text"]})
        if event["rel"] == "payment":
            item = by_spec[event["spec"]]
            who = event["counterparty"]
            item["counterparty"] = people[who]["name"] if who in people else who
            item["amount"] = event["amount"]
            item["direction"] = event["direction"]
    (size_dir / "ledger.json").write_text(json.dumps(final, ensure_ascii=False, indent=1))
    (size_dir / "specs.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in specs))
    (size_dir / "ledger-problems.json").write_text(json.dumps(problems, ensure_ascii=False, indent=1))
    return problems

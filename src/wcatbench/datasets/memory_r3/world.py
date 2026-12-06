"""G1, the world plan (design §4.1): Claude writes organisations and containers, then people, then ~100 storyline arcs
in 8 parallel calls. Everything a script can decide is decided first and handed to Claude as fixed input: the roster
of names (drawn from the name pool, with near-name pairs built in), the container slots, and each arc's id, matter and
time window (so the age marginals of §6.3 hold by construction). `validate` checks what a script can see (§4.1).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.archive_round.world import parse
from wcatbench.datasets.memory_r3 import SEED, SPAN_START
from wcatbench.datasets.memory_r3 import names as name_pool

LISTS = name_pool.LISTS
ROSTER_SIZE = 180
CROWD_SIZE = 70
ARC_CALLS = 8

# Q1 buckets (§4.4): minimum key-eligible facts with a statement in the bucket at 1x.
SUPPLY_NEED = {
    "work_human_mail": 72,
    "auto_mail": 60,
    "personal_mail": 15,
    "slack": 84,
    "wa_group": 48,
    "wa_dm": 36,
    "tg_large": 36,
    "tg_dm": 9,
    "calendar": 27,
    "document": 72,
    "note": 27,
    "task": 27,
    "transcript": 36,
    "call": 9,
    "payment": 36,
}
BUCKETS = tuple(SUPPLY_NEED)

# §4.3 shares of key-eligible facts.
SHAPES = {
    "direct": 0.12,
    "qa": 0.14,
    "context": 0.08,
    "correction": 0.10,
    "cancellation": 0.06,
    "contradiction": 0.08,
    "version": 0.07,
    "chain": 0.12,
    "list": 0.07,
    "status": 0.07,
    "recurring": 0.05,
    "implied": 0.04,
}
KEY_FACTS = 760
VALUE_TYPES = ("money", "date", "time", "count", "person", "place", "text")

# Container slots the organisations call titles; DMs are added by script after the people call.
GROUP_SLOTS = [
    ("message", "slack-work", "channel", 12),
    ("message", "slack-work", "group_dm", 3),
    ("message", "slack-community", "channel", 5),
    ("message", "whatsapp", "group", 5),
    ("message", "whatsapp", "large_group", 1),
    ("message", "telegram", "large_group", 2),
    ("message", "telegram", "channel", 3),
]
DM_SLOTS = {"slack-work": 9, "slack-community": 2, "whatsapp": 12, "telegram": 4}

SYSTEM = (
    "You design the fully fictional life of one English person over two years, as test data for a memory benchmark. "
    "Everything is invented: no real people, no real companies, brands, shops, banks, apps, schools, councils or "
    "public "
    "bodies (no NHS, HMRC, DVLA and the like: invent neutral names such as 'the GP surgery' or 'Ashby Lane Surgery'). "
    "Reply with one JSON object only, no prose, no Markdown fence."
)

PERSONA = """The owner ("owner") is {name}, {age}, head of customer operations at a ~180-person B2B software company
in the UK (support, onboarding, customer success; she has team leads reporting to her). She lives in a town near a
mid-sized English city (invent both), has two children ({kids}), shares custody with her former partner ({ex}), and
sits on the committee of her local running club. Work: work Gmail, the company Slack, Google Drive,
Zoom, a work calendar and a task tracker. Private: WhatsApp (family, school parents, running club, friends,
tradespeople), personal Gmail, Telegram for a hobby community (trail running and gadgets) and news channels, a family
calendar, a notes vault (Obsidian) and a bank current account plus a credit card. Time span: 2024-12-01 to
2026-11-30 (today is Monday 30 November 2026, 09:30)."""

ORGS = """{persona}

Design the organisations, projects and group chats. JSON object with keys:

"employer": {{"id": "org-employer", "name", "aliases" (2-3 ways staff say it), "domain" (one lowercase word; mail goes
  to <word>.example), "product" (one sentence)}}
"orgs": 22-28 more organisations, each {{"id" ("org-..."), "name", "aliases", "kind" (client, supplier, school, club,
  landlord, community, health, trades, childcare, finance, other), "domain" (one lowercase word), "summary"}}. Exactly
  3 clients and 4 suppliers of the employer; the children's school; the running club; the landlord or letting agent;
  the industry community whose Slack workspace she joined; a GP surgery and a dentist; a few tradespeople's firms; an
  after-school club. All names invented and plain (like "Harlow & Pike", "Brindle Analytics").
"projects": exactly 28: 8 work projects and 6 private matters, each with a look-alike. Each {{"id" ("prj-..."),
  "name", "aliases" (how people say it: short forms, lowercase, nicknames), "domain" ("work" or "private"),
  "summary" (one sentence), "org" (an org id or null), "lookalike_of" (the id of its look-alike; set on both)}}.
  A look-alike is a different matter that is easy to confuse: a near name or the same kind of thing ("Helpdesk
  migration" vs "Helpdesk migration phase 2", "kitchen renovation" vs "bathroom renovation", "Year 5 trip" vs
  "Year 6 trip", "Spring 10k" vs "Autumn 10k").
"containers": group chats and channels for these exact slots: {slots}. Each {{"slot" (as given), "id" (short
  lowercase, like "sw-support-leads", "wa-family"), "title" (as it shows in the app: Slack channels like
  "#support-escalations", WhatsApp groups with an emoji or two where people would, Telegram titles), "purpose" (one
  sentence), "domain" ("work" or "private"), "topics" (8-12 everyday topics people really talk about there, many not
  about any project)}}. The WhatsApp large group is the school's year-group parents (about 120 members); the two
  Telegram large groups are an open trail-running community and a gadgets-and-deals community; the Telegram channels
  are a local news channel, a running channel and a tech-news channel; the second Slack workspace belongs to the
  industry community.
"mail_senders": exactly 66 automated mail senders, invented services: {{"id" ("ms-..."), "name", "domain" (one
  lowercase word), "category" (one of: receipt, shipping, booking, school, bank, saas_alert, newsletter, invite,
  travel, utility, health, delivery, subscription, security, hr), "account" ("work" or "personal"), "summary"}}.
  About 30 work (SaaS alerts, invoices, HR, calendar invites, vendor newsletters) and 36 personal.
"two_meaning_words": exactly 6, each {{"word" (an ordinary English word), "work" (what it means in a work project:
  {{"project": id, "meaning"}}), "private" ({{"project": id, "meaning"}})}}, like a product "launch" at work and a boat
  "launch" at the running club's open-water swim, a "release" of software and the school's "release" form.
"""

PEOPLE = """{persona}

Organisations, projects and group chats:
{orgs}

Here is the roster of people (fixed: id, full name, gender, age group, and for near-name pairs the other person).
Give every roster person a place in her life. Do not change names; you may add short forms and nicknames to aliases.
{roster}

JSON object {{"people": [...]}} with one entry per roster id, in roster order, compact. Each:
{{"id", "aliases" (1-3: how people write or say this name: "Kate", "Katie", "Mr Patel", a nickname), "role" (short),
"relation" (colleague, report, manager, executive, client, supplier, family, child, ex_partner, friend, neighbour,
school_parent, teacher, club_member, club_committee, tradesperson, service, community, acquaintance), "org" (org id or
null), "domain" ("work", "private" or "both"), "closeness" ("core": weekly contact, ~25 people; "regular" ~70;
"rare" the rest), "containers" (ids of the group chats above this person is in; the employer's Slack channels for
colleagues, community Slack for community people, WhatsApp/Telegram groups for private people; a few people are in
both worlds), "sources" (where the owner has them: any of work_mail, personal_mail, slack_work, slack_community,
whatsapp, telegram, phone), "voice" {{"len": "short"|"medium"|"long", "typos": 0-2, "emoji": 0-2, "bursts": 0-2,
"tone" (4-8 words, e.g. "dry, precise, signs off with initials")}}}}.
Mix: about 70 work people (her team leads and agents, peers, managers, the CEO, client and supplier contacts),
about 30 family, friends and neighbours (her children are already in the roster as child; the former partner as
ex_partner; parents and a sibling), about 25 school people (parents, a teacher, the office), about 25 running-club
people, 15 tradespeople and services, 15 community people (industry Slack, Telegram hobby groups).
"""

ARCS = """{persona}

The world (organisations, projects, group chats, people):
{world}

Write storyline arcs: things that happen over the two years, each a dated sequence with planned changes and
conflicts. You write exactly these arcs (id, project or "misc", domain, time window; keep every date inside the
window):
{slots}

JSON object {{"arcs": [...]}}. Each arc:
{{"id" (as given), "title", "matter" (as given), "domain" (as given), "summary" (2-3 sentences), "people" (3-8 person
ids who take part; "owner" is implied), "containers" (1-4 group chat ids where it is discussed, matching the domain),
"subjects": [1-4 {{"id" (arc id + "-s1" ...), "name" (what people call the thing: "the kitchen quote", "the 7:40
train", "Q3 vendor shortlist"), "aliases" (1-3 other ways it is said)}}],
"facts": [6-9 fact plans],
"background": [4-6 short everyday things also said around this arc that hold no key value],
"milestones": [3-8 {{"date", "text"}}]}}.
A fact plan: {{"subject" (one of the arc's subject ids), "attribute" (snake_case: price, date, start_time, venue,
headcount, owner_person, status, deadline, total, ...), "type" (money, date, time, count, person, place, text),
"range" (money and count: [low, high] realistic for this subject, in GBP for money: a court booking tens, a cluster
migration thousands; date: [first, last] inside the window; time: [earliest "HH:MM", latest "HH:MM"]),
"choices" (person: 2-5 person ids; place and text: 3-5 short alternatives; list facts: the 3-6 people or items),
"shape", "kinds" (2-3 places where it would be said, from: {buckets}), "when" (date inside the window),
"speaker" (person id or "owner"), "about" (one line: what this fact is)}}.
Shapes and what they need:
- direct: said in passing. qa: asked, answered a few messages later. context: a later message refers back to it ("the
  one Priya sent", "same as last time").
- correction: a value then a corrected value (range covers both). cancellation: planned, then cancelled (include
  "calendar" or "auto_mail" in kinds when a booking or meeting is cancelled).
- contradiction: two sources disagree and it is never resolved (kinds: two different places).
- version: a value that changes between versions of one document (kinds must include "document"; name the document
  in "about").
- chain: one value across sources, like an invoice, then a payment, then "paid" in a chat (kinds: three places, one
  of them "payment" or "document").
- list: several people or items (type person or text, all of them in "choices").
- status: a matter moving through steps (type text, the ordered steps in "choices").
- recurring: a routine with a weekday and time (type time; say the weekday in "about"; often moved once).
- implied: never said outright; follows from a message plus the calendar (kinds include "calendar").
Across your arcs use about these shape counts: {shapes}; and make "kinds" cover at least these counts: {kinds}.
Plant these two-meaning words in your arcs where marked: {words}.
"""


def rng(tag: str, seed: int = SEED) -> random.Random:
    return random.Random(f"{seed}:{tag}")  # noqa: S311  # nosec B311  # data generation, not security


def famous_names() -> set[str]:
    path = LISTS / "famous-people.json"
    if not path.exists():
        return set()
    data = json.loads(path.read_text())
    items: list[Any] = list((data.get("names") or data.get("people") or []) if isinstance(data, dict) else data)
    out = set()
    for item in items:
        value = item if isinstance(item, str) else item.get("name", "")
        out.add(str(value).lower())
    return out


def brand_names() -> set[str]:
    path = LISTS / "brands.json"
    if not path.exists():
        return set()
    data = json.loads(path.read_text())
    items: list[Any] = list((data.get("names") or data.get("brands") or []) if isinstance(data, dict) else data)
    return {str(i if isinstance(i, str) else i.get("name", "")).lower() for i in items}


# Near-name groups built in on purpose (§4.1): first names forced, surnames drawn.
NEAR = [
    ("Samuel", "m", ["Sam"], "Samantha", "f", ["Sam", "Sammy"]),
    ("Jonathan", "m", ["Jon"], "John", "m", ["Johnny"]),
    ("Stephanie", "f", ["Steph"], "Stefan", "m", ["Stef"]),
    ("Catherine", "f", ["Kate", "Cathy"], "Katie", "f", ["Kat"]),
    ("Christopher", "m", ["Chris"], "Christine", "f", ["Chris"]),
    ("Daniel", "m", ["Dan"], "Danielle", "f", ["Dani"]),
]


def roster(pool: dict[str, Any], seed: int = SEED, size: int = ROSTER_SIZE, crowd: int = CROWD_SIZE) -> dict[str, Any]:
    """Owner, children, former partner and the rest, with near-name pairs and one shared surname pair; a crowd for
    the large groups. Names only from the pool; any full name in the famous-people list is skipped."""
    draw = rng("roster", seed)
    famous = famous_names()
    by_sex = pool["first_by_sex"]
    adult = {s: [e["name"] for e in by_sex[s][:900] if "adult" in e["cohort"]] for s in ("female", "male")}
    young = {s: [e["name"] for e in by_sex[s][:600] if "young" in e["cohort"]] for s in ("female", "male")}
    surnames = [s["name"] for s in pool["surnames"][:2500]]
    used: set[str] = set()

    def full(first: str, surname: str | None = None) -> str:
        for _ in range(200):
            last = surname or draw.choice(surnames)
            name = f"{first} {last}"
            if name not in used and name.lower() not in famous:
                used.add(name)
                return name
            surname = None
        raise ValueError(f"no free surname for {first}")

    def first_of(gender: str, cohort: str = "adult") -> str:
        lists = adult if cohort == "adult" else young
        return str(draw.choice(lists["female" if gender == "f" else "male"][:400]))

    people: list[dict[str, Any]] = []

    def add(pid: str, first: str, gender: str, cohort: str, **extra: Any) -> dict[str, Any]:
        person = {
            "id": pid,
            "key": pid,
            "name": full(first, extra.pop("surname", None)),
            "gender": gender,
            "cohort": cohort,
            "aliases": extra.pop("aliases", []),
            "near_name_of": None,
            **extra,
        }
        people.append(person)
        return person

    owner = add("owner", first_of("f"), "f", "adult", relation="self")
    family_name = owner["name"].split(" ", 1)[1]
    kids = [
        add("p001", first_of("f", "young"), "f", "young", surname=family_name, relation="child"),
        add("p002", first_of("m", "young"), "m", "young", surname=family_name, relation="child"),
    ]
    add("p003", first_of("m"), "m", "adult", relation="ex_partner")
    n = 4
    for a_first, a_gender, a_alias, b_first, b_gender, b_alias in NEAR:
        a = add(f"p{n:03d}", a_first, a_gender, "adult", aliases=a_alias)
        b = add(f"p{n + 1:03d}", b_first, b_gender, "adult", aliases=b_alias)
        a["near_name_of"], b["near_name_of"] = b["id"], a["id"]
        n += 2
    shared = draw.choice(surnames[:300])
    a = add(f"p{n:03d}", first_of("f"), "f", "adult", surname=shared)
    b = add(f"p{n + 1:03d}", first_of("m"), "m", "adult", surname=shared)
    a["near_name_of"], b["near_name_of"] = b["id"], a["id"]
    n += 2
    while n <= size:
        gender = draw.choice("fm")
        add(f"p{n:03d}", first_of(gender), gender, "adult")
        n += 1
    for i in range(1, crowd + 1):
        gender = draw.choice("fm")
        add(f"c{i:03d}", first_of(gender), gender, "adult", relation="crowd")
    return {"owner": owner, "kids": kids, "people": people}


def persona(people: list[dict[str, Any]]) -> str:
    by_id = {p["id"]: p for p in people}
    return PERSONA.format(
        name=by_id["owner"]["name"],
        age=41,
        kids=f"{by_id['p001']['name'].split()[0]}, 10, and {by_id['p002']['name'].split()[0]}, 7",
        ex=by_id["p003"]["name"],
    )


def arc_slots(projects: list[dict[str, Any]], seed: int = SEED) -> list[dict[str, Any]]:
    """100 arc slots: 4 per main work project, 3 per main private matter, 1 per look-alike, the rest small misc arcs.
    Windows are drawn so that ~38 % of arcs end more than 12 months before the as-of date and ~22 % run into
    November 2026 (§6.3 age marginals)."""
    draw = rng("arcs", seed)
    main = [p for p in projects if not p.get("is_lookalike")]
    looks = [p for p in projects if p.get("is_lookalike")]
    slots: list[tuple[str, str]] = []
    for project in main:
        slots += [(project["id"], project["domain"])] * (4 if project["domain"] == "work" else 3)
    slots += [(p["id"], p["domain"]) for p in looks]
    while len(slots) < 100:
        slots.append(("misc", "work" if len(slots) % 2 else "private"))
    draw.shuffle(slots)
    out = []
    for i, (matter, domain) in enumerate(slots[:100]):
        band = i % 50
        length = draw.randint(21, 70) if matter == "misc" else draw.randint(60, 240)
        if band < 19:
            end = SPAN_START + timedelta(days=draw.randint(max(length, 40), 360))
        elif band < 30:
            end = date(2026, 11, 3) + timedelta(days=draw.randint(0, 26))
        else:
            end = date(2025, 12, 10) + timedelta(days=draw.randint(0, 320))
        start = max(SPAN_START, end - timedelta(days=length))
        out.append(
            {
                "id": f"a{i + 1:03d}",
                "matter": matter,
                "domain": domain,
                "start": start.isoformat(),
                "end": end.isoformat(),
            }
        )
    return out


def split_quota(total: dict[str, float], parts: int, margin: float) -> list[dict[str, int]]:
    """Integer quotas per call that sum to at least `total * margin`."""
    out: list[dict[str, int]] = [{} for _ in range(parts)]
    for key, value in total.items():
        want = round(value * margin)
        base, extra = divmod(want, parts)
        for i in range(parts):
            out[i][key] = base + (1 if i < extra else 0)
    return out


def save(path: Path, text: str) -> None:
    """Atomic, so a cut run leaves the old file or none, never an empty one that a restart would trust."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text)
    tmp.replace(path)


def present(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def call(prompt: str, model: str, ledger: llm.Ledger, step: str, raw: Path) -> dict[str, Any]:
    if present(raw):
        return parse(raw.read_text())
    text = llm.claude(prompt, SYSTEM, model, ledger, step, timeout=3600)
    save(raw, text)
    return parse(text)


def compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def world_brief(orgs: dict[str, Any], people: list[dict[str, Any]]) -> str:
    keep = {
        "employer": orgs["employer"],
        "orgs": [{k: o[k] for k in ("id", "name", "kind")} for o in orgs["orgs"]],
        "projects": [
            {k: p.get(k) for k in ("id", "name", "domain", "summary", "lookalike_of")} for p in orgs["projects"]
        ],
        "containers": [{k: c.get(k) for k in ("id", "title", "domain")} for c in orgs["containers"]],
        "people": [
            {
                "id": p["id"],
                "name": p["name"],
                "role": p.get("role"),
                "relation": p.get("relation"),
                "org": p.get("org"),
            }
            for p in people
            if p.get("relation") != "crowd"
        ],
    }
    return compact(keep)


def plan(out: Path, model: str, ledger: llm.Ledger, seed: int = SEED) -> dict[str, Any]:
    """Writes world/{roster,orgs,people}.json, arcs/NN.json and the merged world.json; skips finished calls."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "arcs").mkdir(exist_ok=True)
    pool = name_pool.load()
    roster_path = out / "roster.json"
    if present(roster_path):
        drawn = json.loads(roster_path.read_text())
    else:
        drawn = roster(pool, seed)
        save(roster_path, json.dumps(drawn, indent=2))
    people = drawn["people"]
    card = persona(people)
    slots = ", ".join(f'{n} with slot "{sub} {kind}"' for _, sub, kind, n in GROUP_SLOTS)
    orgs_path = out / "orgs.json"
    if present(orgs_path):
        orgs = json.loads(orgs_path.read_text())
    else:
        orgs = call(ORGS.format(persona=card, slots=slots), model, ledger, "g1-orgs", out / "orgs.raw.txt")
        save(orgs_path, json.dumps(orgs, indent=2))
    people_path = out / "people.json"
    if present(people_path):
        roles = json.loads(people_path.read_text())
    else:
        listed = [
            {
                "id": p["id"],
                "name": p["name"],
                "gender": p["gender"],
                "age": p["cohort"],
                "near": p["near_name_of"],
                **({"relation": p["relation"]} if p.get("relation") else {}),
            }
            for p in people
            if p.get("relation") not in ("crowd", "self")
        ]
        org_text = compact({k: orgs[k] for k in ("employer", "orgs", "projects", "containers")})
        roles = call(
            PEOPLE.format(persona=card, orgs=org_text, roster=compact(listed)),
            model,
            ledger,
            "g1-people",
            out / "people.raw.txt",
        )
        save(people_path, json.dumps(roles, indent=2))
    merged_people = merge_people(people, roles["people"])
    projects = mark_lookalikes(orgs["projects"])
    slots_all = arc_slots(projects, seed)
    save(out / "arc-slots.json", json.dumps(slots_all, indent=2))
    brief = world_brief(orgs, merged_people)
    shapes = split_quota({k: v * KEY_FACTS for k, v in SHAPES.items()}, ARC_CALLS, 1.0)
    kinds = split_quota({k: float(v) for k, v in SUPPLY_NEED.items()}, ARC_CALLS, 1.5)
    words = orgs.get("two_meaning_words", [])
    chunks = [slots_all[i::ARC_CALLS] for i in range(ARC_CALLS)]

    def one(i: int) -> dict[str, Any]:
        path = out / "arcs" / f"{i + 1:02d}.json"
        if present(path):
            return dict(json.loads(path.read_text()))
        plant = plant_words(words, chunks[i], i)
        prompt = ARCS.format(
            persona=card,
            world=brief,
            slots=compact(chunks[i]),
            buckets=", ".join(BUCKETS),
            shapes=compact(shapes[i]),
            kinds=compact(kinds[i]),
            words=compact(plant) or "none",
        )
        value = call(prompt, model, ledger, f"g1-arcs-{i + 1:02d}", out / "arcs" / f"{i + 1:02d}.raw.txt")
        save(path, json.dumps(value, indent=2))
        return value

    with ThreadPoolExecutor(max_workers=ARC_CALLS) as pool_:
        arc_parts = list(pool_.map(one, range(ARC_CALLS)))
    given = given_names(merged_people, pool)
    rename = surname_sub(
        surname_map(merged_people, pool, given, seed), given, json.dumps([orgs, merged_people, arc_parts])
    )
    orgs, merged_people, projects, arc_parts = (
        renamed(part, rename) for part in (orgs, merged_people, projects, arc_parts)
    )
    world = merge(drawn, orgs, merged_people, projects, arc_parts, slots_all, seed)
    save(out / "world.json", json.dumps(world, indent=2, ensure_ascii=False))
    return world


def plant_words(words: list[dict[str, Any]], chunk: list[dict[str, Any]], index: int) -> list[dict[str, str]]:
    """Each two-meaning word goes to two arcs: its work meaning in one call's arc, its private meaning in another's."""
    out = []
    for n, word in enumerate(words):
        for side, offset in (("work", 0), ("private", 3)):
            if (n + offset) % ARC_CALLS != index:
                continue
            meaning = word.get(side) or {}
            target = next((s for s in chunk if s["matter"] == meaning.get("project")), None)
            target = target or next((s for s in chunk if s["domain"] == side), chunk[0])
            out.append({"arc": target["id"], "word": word["word"], "meaning": str(meaning.get("meaning", ""))})
    return out


def mark_lookalikes(projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One side of each look-alike pair is the main project, the other the look-alike (fewer arcs)."""
    seen: set[str] = set()
    out = []
    for project in projects:
        project = dict(project, key=project["id"])
        other = project.get("lookalike_of")
        project["is_lookalike"] = bool(other and other in seen)
        seen.add(project["id"])
        out.append(project)
    return out


def merge_people(roster_people: list[dict[str, Any]], roles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {r["id"]: r for r in roles}
    out = []
    for person in roster_people:
        role = by_id.get(person["id"], {})
        merged = dict(person)
        for key in ("role", "relation", "org", "domain", "closeness", "containers", "sources", "voice"):
            if key in role:
                merged[key] = role[key]
        merged["aliases"] = list(dict.fromkeys([*person.get("aliases", []), *role.get("aliases", [])]))
        if person["id"] == "owner":
            merged.update(
                role="head of customer operations",
                relation="self",
                org="org-employer",
                domain="both",
                closeness="core",
                sources=[
                    "work_mail",
                    "personal_mail",
                    "slack_work",
                    "slack_community",
                    "whatsapp",
                    "telegram",
                    "phone",
                ],
            )
        if person.get("relation") == "crowd":
            merged.update(role="member", domain="private", closeness="rare", containers=[], sources=[])
        out.append(merged)
    return out


def phone(draw: random.Random, used: set[str]) -> str:
    """Ofcom's drama range for mobiles, 07700 900000-900999 (§8 PII-2)."""
    while True:
        number = f"+44 7700 900{draw.randint(0, 999):03d}"
        if number not in used:
            used.add(number)
            return number


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", ".", text.lower()).strip(".")


def merge(
    drawn: dict[str, Any],
    orgs: dict[str, Any],
    people: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    arc_parts: list[dict[str, Any]],
    slots: list[dict[str, Any]],
    seed: int,
) -> dict[str, Any]:
    """world.json: people with accounts per source, containers with members (DMs added here), arcs, subjects and the
    value ranges the A4 check reads."""
    draw = rng("accounts", seed)
    pool = name_pool.load() if name_pool.NAMES.exists() else {"first": [], "last": [], "surnames": []}
    pool |= {"first_set": set(pool["first"]), "last_set": set(pool["last"])}
    employer = orgs["employer"]
    org_by_id = {o["id"]: o for o in [employer, *orgs["orgs"]]}
    for org in org_by_id.values():
        org["key"] = org["id"]
    containers = [dict(c, key=c["id"]) for c in orgs["containers"]]
    for container in containers:
        sub, ctype = container_type(container)
        container["kind"], container["sub"], container["type"] = "message", sub, ctype
        container["account"] = sub
        container["members"] = ["owner"]
    by_container = {c["id"]: c for c in containers}
    phones: set[str] = set()
    tg_ids: set[int] = set()
    community = next((o for o in org_by_id.values() if o.get("kind") == "community"), employer)
    for person in people:
        # Being in a group chat means having that app; Claude sometimes listed the chat but not the app.
        in_subs = {
            by_container[c]["sub"].replace("-", "_") for c in person.get("containers") or [] if c in by_container
        }
        person["sources"] = list(dict.fromkeys([*(person.get("sources") or []), *sorted(in_subs)]))
    for person in people:
        first, last = person["name"].split(" ", 1)
        sources = set(person.get("sources") or [])
        accounts: Any = {"email": {}, "slack_user_id": {}}
        org = org_by_id.get(person.get("org") or "")
        if person["id"] == "owner":
            accounts["email"] = {
                "work": f"{slug(first)}.{slug(last)}@{employer['domain']}.example",
                "personal": f"{slug(first)}{slug(last)}{draw.randint(10, 89)}@mailbox.example",
            }
        else:
            # Work people are invited to meetings (RISK-8), so each has a work address even if no mail of theirs is
            # in the corpus; this takes no draw, so every other account keeps its value.
            if "work_mail" in sources or person.get("relation") in WORK_RELATIONS:
                domain = (org or employer)["domain"]
                accounts["email"]["work"] = f"{slug(first)}.{slug(last)}@{domain}.example"
            if "personal_mail" in sources:
                accounts["email"]["personal"] = f"{slug(first)}.{slug(last)}{draw.randint(1, 99)}@mailbox.example"
        if "phone" in sources or "whatsapp" in sources or person["id"] == "owner":
            accounts["phone"] = phone(draw, phones)
        if "whatsapp" in sources or person.get("relation") == "crowd" or person["id"] == "owner":
            accounts["whatsapp_name"] = person["name"] if draw.random() < 0.6 else (person.get("aliases") or [first])[0]
        if "telegram" in sources or person.get("relation") == "crowd" or person["id"] == "owner":
            tid = draw.randint(100_000_000, 7_999_999_999)
            while tid in tg_ids:
                tid = draw.randint(100_000_000, 7_999_999_999)
            tg_ids.add(tid)
            accounts["telegram_id"] = tid
        for src, ws in (("slack_work", "work"), ("slack_community", "community")):
            if src in sources or person["id"] == "owner":
                accounts["slack_user_id"][ws] = "U" + "".join(
                    draw.choice("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(10)
                )
        person["accounts"] = accounts
        for cid in person.get("containers") or []:
            if cid in by_container and person["id"] not in by_container[cid]["members"]:
                by_container[cid]["members"].append(person["id"])
    crowd = [p["id"] for p in people if p.get("relation") == "crowd"]
    for container in containers:
        if container["type"] == "large_group":
            container["members"] += draw.sample(crowd, min(len(crowd), 45))
    by_person = {p["id"]: p for p in people}
    for container in containers:
        if container["type"] == "group_dm":
            # Claude invented member names for these titles; Slack shows the members' own names.
            if len(container["members"]) < 3:
                pool_ = [
                    p["id"]
                    for p in people
                    if "slack_work" in (p.get("sources") or [])
                    and p["id"] not in container["members"]
                    and p["id"] != "owner"
                ]
                container["members"] += draw.sample(pool_, min(len(pool_), 3 - len(container["members"])))
            container["title"] = ", ".join(by_person[m]["name"].split()[0] for m in container["members"])
    containers += dm_containers(people, draw)
    for container in containers:
        container["native"] = native_container(container, draw, employer, community)
    arcs, subjects, value_ranges, fact_plans = [], [], {}, []
    slot_by_id = {s["id"]: s for s in slots}
    for part in arc_parts:
        for arc in part.get("arcs", []):
            slot = slot_by_id.get(arc.get("id", ""), {})
            arc = dict(
                arc,
                key=arc.get("id"),
                start=slot.get("start"),
                end=slot.get("end"),
                matter=slot.get("matter", arc.get("matter")),
                domain=slot.get("domain", arc.get("domain")),
            )
            subs = arc.get("subjects") or []
            for sub in subs:
                subjects.append(
                    {
                        "id": sub["id"],
                        "key": sub["id"],
                        "name": sub["name"],
                        "aliases": subject_aliases(sub["name"], sub.get("aliases") or []),
                        "arc": arc["id"],
                    }
                )
            for n, fact in enumerate(arc.get("facts") or []):
                fact = normalise_plan(dict(fact, plan=f"{arc['id']}-p{n + 1}", arc=arc["id"]))
                fact["choices"] = [pool_surname(c, pool) for c in fact.get("choices") or []] or fact.get("choices")
                fact_plans.append(fact)
                if fact.get("type") in ("money", "count") and isinstance(fact.get("range"), list):
                    value_ranges[f"{fact['subject']}.{fact['attribute']}"] = fact["range"]
            arc["subjects"] = [s["id"] for s in subs]
            arc.pop("facts", None)
            arcs.append(arc)
    accounts = [
        {
            "account": "work",
            "kind": "mail",
            "sub": "work",
            "address": people_by(people)["owner"]["accounts"]["email"]["work"],
        },
        {
            "account": "personal",
            "kind": "mail",
            "sub": "personal",
            "address": people_by(people)["owner"]["accounts"]["email"]["personal"],
        },
        {"account": "slack-work", "kind": "message", "sub": "slack-work", "team_id": slack_team(draw)},
        {"account": "slack-community", "kind": "message", "sub": "slack-community", "team_id": slack_team(draw)},
        {"account": "whatsapp", "kind": "message", "sub": "whatsapp"},
        {"account": "telegram", "kind": "message", "sub": "telegram"},
        {"account": "calendar-work", "kind": "calendar", "sub": "work", "calendar_name": "Work"},
        {"account": "calendar-family", "kind": "calendar", "sub": "family", "calendar_name": "Family"},
        {"account": "drive", "kind": "document", "sub": "drive"},
        {"account": "local", "kind": "document", "sub": "local"},
        {"account": "zoom", "kind": "transcript", "sub": "zoom"},
        {"account": "phone-recorder", "kind": "transcript", "sub": "phone-recorder"},
        {"account": "notes", "kind": "note", "sub": "obsidian"},
        {"account": "tracker", "kind": "task", "sub": "tracker"},
        {"account": "phone", "kind": "call", "sub": "phone"},
        {"account": "bank-current", "kind": "payment", "sub": "bank-current"},
        {"account": "card", "kind": "payment", "sub": "card"},
    ]
    team = {a["account"]: a.get("team_id") for a in accounts}
    for container in containers:
        if container["sub"].startswith("slack"):
            container["native"]["team_id"] = team[container["sub"]]
    return {
        "version": "v3-world-1",
        "seed": seed,
        "persona": persona(people),
        "owner": "owner",
        "employer": employer,
        "orgs": list(org_by_id.values()),
        "projects": projects,
        "people": people,
        "containers": containers,
        "accounts": accounts,
        "mail_senders": [dict(m, key=m["id"]) for m in orgs.get("mail_senders", [])],
        "two_meaning_words": orgs.get("two_meaning_words", []),
        "arcs": arcs,
        "subjects": subjects,
        "fact_plans": fact_plans,
        "value_ranges": value_ranges,
    }


def subject_aliases(name: str, aliases: list[str]) -> list[str]:
    """A one-word alias ("the trip", "the route", "marshals") names half the matters in the world, so A1 found it in
    other subjects' records; only longer aliases stay. A subject left with none gets its name in the other form, with
    or without "the"."""
    kept = [a for a in aliases if len(re.sub(r"^the ", "", a, flags=re.IGNORECASE).split()) > 1]
    if kept:
        return kept
    bare = re.sub(r"^the ", "", name, flags=re.IGNORECASE)
    return [bare if bare != name else f"the {name}"]


def normalise_plan(fact: dict[str, Any]) -> dict[str, Any]:
    """Kinds outside the §4.4 buckets are dropped (the ledger then picks one by domain); a money or count range that
    starts at 0 starts at 1, so no price is drawn as £0."""
    kinds = fact.get("kinds") or []
    fact["kinds"] = [k for k in kinds if k in SUPPLY_NEED]
    if len(fact["kinds"]) != len(kinds):
        fact["dropped_kinds"] = [k for k in kinds if k not in SUPPLY_NEED]
    rng_ = fact.get("range")
    if fact.get("type") in ("money", "count") and isinstance(rng_, list) and len(rng_) == 2:
        low, high = rng_
        if isinstance(low, int | float) and isinstance(high, int | float) and low <= 0 < high:
            fact["range"] = [1, high]
    return fact


FULL_NAME = re.compile(r"([A-Z][a-z]+) ([A-Z][A-Za-z'-]+)")


def pool_surname(value: Any, pool: dict[str, Any]) -> Any:
    """An arc writer's candidate name ("Hannah Pryce") must come from the name pool like the roster (PII-1): a
    surname outside the pool is swapped for a pool surname picked by a hash of the old one, so reruns agree."""
    match = FULL_NAME.fullmatch(value) if isinstance(value, str) else None
    if not match or match.group(1) not in pool["first_set"] or match.group(2) in pool["last_set"]:
        return value
    index = int(hashlib.sha256(match.group(2).encode()).hexdigest(), 16) % 2500
    return f"{match.group(1)} {pool['surnames'][index]['name']}"


# The persona is British but the roster was drawn from the US Census list (Resendiz, Guidry, Stjohn). ASK-1 first kept
# ~30 % Census surnames for a mixed UK town; the second pilot review (RISK-3) found 11 % of people still read as US
# (Yarbrough, Boudreaux, Zepeda), so every surname off the ONS list is remapped. The owner's family name stays: it is
# the persona's name in every brief, and Drummond is a British name anyway.
HONORIFICS = {"Mr", "Mrs", "Ms", "Miss", "Dr", "Mx"}
WORK_RELATIONS = {"report", "colleague", "manager", "executive", "client", "supplier"}


def given_names(people: list[dict[str, Any]], pool: dict[str, Any]) -> set[str]:
    """Words that may stand for a person's given name: pool first names, roster first names and alias words."""
    words = set(pool.get("first") or [])
    for person in people:
        words.add(person["name"].split(" ", 1)[0])
        words.update(w for alias in person.get("aliases") or [] for w in str(alias).split())
    return words


def surname_map(people: list[dict[str, Any]], pool: dict[str, Any], given: set[str], seed: int) -> dict[str, str]:
    """Old surname -> new one, decided per surname (so people who share a surname still share one) by a hash of the
    seed and the surname, so reruns agree. A surname already on the UK list stays, and so does the owner's. A new
    surname is not a given name, not any other surname in the world, and makes no famous full name for anyone who
    carries it."""
    british = list(pool.get("surnames_uk") or [])
    if not british:
        return {}
    firsts: dict[str, list[str]] = {}
    for person in people:
        first, last = person["name"].split(" ", 1)
        firsts.setdefault(last, []).append(first)
    uk = set(british)
    famous = famous_names()
    owner = {p["name"].split(" ", 1)[1] for p in people if p["id"] == "owner"}
    taken = {s for s in firsts if s in uk or s in owner}
    mapping = {}
    for old in sorted(set(firsts) - taken):
        for new in sorted(british, key=lambda n: hashlib.sha256(f"{seed}:{old}:{n}".encode()).hexdigest()):
            if new in taken or new in given or any(f"{f} {new}".lower() in famous for f in firsts[old]):
                continue
            mapping[old] = new
            taken.add(new)
            break
        else:
            raise ValueError(f"no free UK surname for {old}")
    return mapping


def surname_sub(mapping: dict[str, str], given: set[str], text: str = "") -> Callable[[str], str]:
    """Whole-word replacement of old surnames in free text, all in one pass so A->B and B->C never chain. A surname
    that is also a given name or an English word ("Carter Benedict", "Her mum", "French and German") is replaced
    only after a given name or a title, or before "family"; any other surname is replaced wherever it stands."""
    if not mapping:
        return lambda s: s
    bare = {o for o in mapping if o not in given and not re.search(rf"\b{re.escape(o.lower())}\b", text)}
    olds = "|".join(re.escape(o) for o in sorted(mapping, key=len, reverse=True))
    pattern = re.compile(rf"\b(?:(?P<pre>[A-Z][A-Za-z'-]*) )?(?P<old>{olds})\b(?P<post> family)?")

    def one(m: re.Match[str]) -> str:
        pre, old, post = m["pre"], m["old"], m["post"]
        if old in bare or pre in given or pre in HONORIFICS or post:
            return f"{pre + ' ' if pre else ''}{mapping[old]}{post or ''}"
        return m.group(0)

    return lambda s: pattern.sub(one, s)


def renamed(data: Any, rename: Callable[[str], str]) -> Any:
    """A copy with every string value renamed; keys stay."""
    if isinstance(data, str):
        return rename(data)
    if isinstance(data, list):
        return [renamed(v, rename) for v in data]
    if isinstance(data, dict):
        return {k: renamed(v, rename) for k, v in data.items()}
    return data


def people_by(people: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in people}


def slack_team(draw: random.Random) -> str:
    return "T" + "".join(draw.choice("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(10))


def container_type(container: dict[str, Any]) -> tuple[str, str]:
    slot = str(container.get("slot", ""))
    for _, sub, kind, _n in GROUP_SLOTS:
        if slot.split() == [sub, kind]:
            return sub, kind
    raise ValueError(f"container {container.get('id')}: unknown slot {slot!r}")


def dm_containers(people: list[dict[str, Any]], draw: random.Random) -> list[dict[str, Any]]:
    """1:1 chats with the people the owner talks to most in each app."""
    rank = {"core": 0, "regular": 1, "rare": 2}
    out = []
    for sub, count in DM_SLOTS.items():
        source = sub.replace("-", "_")
        pool = [p for p in people if p["id"] != "owner" and source in (p.get("sources") or [])]
        pool.sort(key=lambda p: (rank.get(p.get("closeness", "rare"), 2), draw.random()))
        for person in pool[:count]:
            title = person["name"] if sub != "whatsapp" else person["accounts"].get("whatsapp_name", person["name"])
            cid = f"dm-{sub}-{person['id']}"
            out.append(
                {
                    "id": cid,
                    "key": cid,
                    "slot": f"{sub} dm",
                    "kind": "message",
                    "sub": sub,
                    "type": "dm",
                    "account": sub,
                    "title": title,
                    "purpose": f"1:1 with {person['name']}",
                    "domain": "work" if sub.startswith("slack") else "private",
                    "topics": [],
                    "members": ["owner", person["id"]],
                }
            )
    return out


def native_container(
    c: dict[str, Any], draw: random.Random, employer: dict[str, Any], community: dict[str, Any]
) -> dict[str, Any]:
    if c["sub"] == "telegram":
        kinds = {
            "dm": "personal_chat",
            "group": "private_group",
            "large_group": "private_supergroup",
            "channel": "public_channel",
        }
        return {"chat_id": draw.randint(1_000_000_000, 9_999_999_999), "chat_type": kinds[c["type"]]}
    if c["sub"].startswith("slack"):
        prefix = {"channel": "C", "dm": "D", "group_dm": "G"}[c["type"]]
        channel_type = {"channel": "channel", "dm": "dm", "group_dm": "group_dm"}[c["type"]]
        return {
            "channel_id": prefix + "".join(draw.choice("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(10)),
            "channel_name": str(c["title"]).lstrip("#") if c["type"] == "channel" else None,
            "channel_type": channel_type,
            "workspace": (employer if c["sub"] == "slack-work" else community)["name"],
        }
    return {"chat_name": c["title"]}


def load(folder: Path) -> dict[str, Any]:
    return dict(json.loads((folder / "world.json").read_text()))


def full_name_ok(name: str, firsts: set[str], lasts: set[str]) -> bool:
    first, _, last = name.partition(" ")
    return first in firsts and last in lasts


def validate(world: dict[str, Any], pool: dict[str, Any] | None = None) -> dict[str, Any]:
    """§4.1 checks plus the planned supply: returns {problems, counts}; empty problems means G2 may run."""
    problems: list[str] = []
    pool = pool or name_pool.load()
    firsts, lasts = set(pool["first"]), set(pool["last"])
    famous, brands = famous_names(), brand_names()
    people = {p["id"]: p for p in world["people"]}
    for person in world["people"]:
        if not full_name_ok(person["name"], firsts, lasts):
            problems.append(f"person {person['id']}: name {person['name']!r} not from the pool")
        if person["name"].lower() in famous:
            problems.append(f"person {person['id']}: name in the famous-people list")
        if person.get("relation") not in ("crowd", "self") and not person.get("voice"):
            problems.append(f"person {person['id']}: no voice card")
        if person.get("relation") not in ("crowd",) and not person.get("role"):
            problems.append(f"person {person['id']}: no role")
    near = [p for p in world["people"] if p.get("near_name_of")]
    if len(near) < 12:
        problems.append(f"near-name people: {len(near)}, want >= 12 (6 pairs)")
    for org in world["orgs"]:
        if org["name"].lower() in brands:
            problems.append(f"org {org['id']}: name {org['name']!r} in the brand list")
    for sender in world["mail_senders"]:
        if sender["name"].lower() in brands:
            problems.append(f"mail sender {sender['id']}: name {sender['name']!r} in the brand list")
    if len(world["mail_senders"]) < 60:
        problems.append(f"mail senders: {len(world['mail_senders'])}, want >= 60")
    projects = {p["id"]: p for p in world["projects"]}
    for project in projects.values():
        other = project.get("lookalike_of")
        if not other or other not in projects or projects[other].get("lookalike_of") != project["id"]:
            problems.append(f"project {project['id']}: look-alike missing or one-sided")
    domains = Counter(p["domain"] for p in projects.values())
    if domains.get("work", 0) < 16 or domains.get("private", 0) < 12:
        problems.append(f"projects by domain {dict(domains)}, want 16 work and 12 private (with look-alikes)")
    containers = {c["id"]: c for c in world["containers"]}
    source_of = {
        "slack-work": "slack_work",
        "slack-community": "slack_community",
        "whatsapp": "whatsapp",
        "telegram": "telegram",
    }
    for container in containers.values():
        for member in container["members"]:
            person = people.get(member)
            if person is None:
                problems.append(f"container {container['id']}: unknown member {member}")
                continue
            acc = person.get("accounts", {})
            sub = container["sub"]
            have = {
                "slack_work": bool(acc.get("slack_user_id", {}).get("work")),
                "slack_community": bool(acc.get("slack_user_id", {}).get("community")),
                "whatsapp": bool(acc.get("whatsapp_name")),
                "telegram": bool(acc.get("telegram_id")),
            }[source_of[sub]]
            if not have:
                problems.append(f"container {container['id']}: member {member} has no {sub} account")
        if container["type"] != "channel" and len(container["members"]) < 2:
            problems.append(f"container {container['id']}: fewer than 2 members")
    arcs = world["arcs"]
    if not 95 <= len(arcs) <= 105:
        problems.append(f"arcs: {len(arcs)}, want ~100")
    subjects = {s["id"] for s in world["subjects"]}
    for arc in arcs:
        for pid in arc.get("people") or []:
            if pid not in people and pid != "owner":
                problems.append(f"arc {arc['id']}: unknown person {pid}")
        for cid in arc.get("containers") or []:
            if cid not in containers:
                problems.append(f"arc {arc['id']}: unknown container {cid}")
        for when in [m.get("date", "") for m in arc.get("milestones") or []]:
            if not (arc["start"] <= when[:10] <= arc["end"]):
                problems.append(f"arc {arc['id']}: milestone {when} outside {arc['start']}..{arc['end']}")
    text_of = {a["id"]: json.dumps(a).lower() for a in arcs}
    for word in world["two_meaning_words"]:
        hits = {a["domain"] for a in arcs if re.search(rf"\b{re.escape(word['word'].lower())}", text_of[a["id"]])}
        if not {"work", "private"} <= hits:
            problems.append(f"two-meaning word {word['word']!r}: in arcs of {sorted(hits)}, want work and private")
    shapes: Counter[str] = Counter()
    supply: Counter[str] = Counter()
    versions = set()
    for fact in world["fact_plans"]:
        where = f"fact plan {fact['plan']}"
        if fact.get("subject") not in subjects:
            problems.append(f"{where}: unknown subject {fact.get('subject')}")
        if fact.get("type") not in VALUE_TYPES:
            problems.append(f"{where}: type {fact.get('type')}")
        if fact.get("shape") not in SHAPES:
            problems.append(f"{where}: shape {fact.get('shape')}")
            continue
        rng_ = fact.get("range")
        if fact["type"] in ("money", "count") and not (
            isinstance(rng_, list)
            and len(rng_) == 2
            and all(isinstance(v, int | float) for v in rng_)
            and 0 < rng_[0] < rng_[1]
        ):
            problems.append(f"{where}: bad range {rng_}")
        if fact["type"] in ("person", "place", "text") and not fact.get("choices"):
            problems.append(f"{where}: no choices")
        shapes[fact["shape"]] += 1
        for kind in set(fact.get("kinds") or []):
            if kind in SUPPLY_NEED:
                supply[kind] += 1
            else:
                problems.append(f"{where}: unknown kind {kind}")
        if fact["shape"] == "version":
            versions.add(fact["arc"])
    total = sum(shapes.values())
    if total < KEY_FACTS * 0.95:
        problems.append(f"fact plans: {total}, want >= {int(KEY_FACTS * 0.95)}")
    for shape, share in SHAPES.items():
        got = shapes[shape] / max(1, total)
        if abs(got - share) > 0.04:
            problems.append(f"shape {shape}: {got:.1%} of plans, want {share:.0%} +-4 pts")
    for kind, need in SUPPLY_NEED.items():
        if supply[kind] < need * 1.2:
            problems.append(f"planned supply {kind}: {supply[kind]} candidate facts, want >= {int(need * 1.2)}")
    if len(versions) < 10:
        problems.append(f"arcs with a version fact: {len(versions)}, want >= 10 (one per chain)")
    return {
        "problems": problems,
        "counts": {
            "people": len(people),
            "arcs": len(arcs),
            "fact_plans": total,
            "shapes": dict(shapes),
            "supply_candidates": dict(supply),
            "version_arcs": len(versions),
        },
    }

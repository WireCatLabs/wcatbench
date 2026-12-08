"""Stage 3: the v3-lb10 corpus. v3-rw 1x as it is, plus LifeBench 2.0 and 1.0 phone records as background noise
(design reviews/stage3-lifebench-design.md, mix C4, owner rulings 2026-12-07). Deterministic: no randomness, every
choice by sorted order or sha1.

  python3 -I lb_assemble.py <v3-rw> <lifebench 2.0 data_en> <lifebench 1.0 data_en> <out data root>

Writes <out>/lifebench/records.jsonl (the LifeBench part), <out>/corpus/10x/corpus.jsonl (v3 lines byte-identical
first, then LifeBench by time) and <out>/lifebench/assemble.json (counts, md5). Reads no question or key.
"""

from __future__ import annotations

import collections
import datetime as dt
import hashlib
import json
import pathlib
import re
import sys
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
LISTS = HERE / "lists.json"
LONDON = ZoneInfo("Europe/London")
LAST_DAY = "2026-11-30"
SHIFT = dt.timedelta(days=364)
V3_RECORDS = 9778
TARGET_TOTAL = V3_RECORDS * 10
V2_SOURCES = ("sms", "note", "agent_chat", "push", "photo")
V1_SOURCES = ("sms", "note", "push", "photo")
AGENT_CHAT_TIME = "12:00:00"
RELATIONS = {
    "dad",
    "father",
    "mom",
    "mother",
    "mum",
    "mama",
    "papa",
    "wife",
    "husband",
    "son",
    "daughter",
    "brother",
    "sister",
    "grandma",
    "grandpa",
    "grandmother",
    "grandfather",
    "uncle",
    "aunt",
    "auntie",
    "friends",
    "boss",
    "baby",
    "honey",
    "mother-in-law",
    "father-in-law",
    "older brother",
    "younger brother",
    "older sister",
    "younger sister",
}
MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
CNMOB = re.compile(r"(?<![\d+])(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
LANDLINE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?0\d{2,3}[- ]\d{7,8}(?!\d)")
HOTLINE = re.compile(r"(?<!\d)[48]00[- ]?\d{3}[- ]?\d{4}(?!\d)")
IDN = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
# A house number before a street name ("128 Zhongbei Avenue", "No. 171, Xiqing Road"): personas' homes sit on real
# streets (design section 2), so the number goes and the street stays. "No. 125 bus" has no street after it and stays.
STREET_NO = re.compile(
    r"\b(?:No\. ?)?\d+(?:-\d+)?,? (?=(?:[A-Z][\w'-]* ){1,4}(?:Road|Street|Avenue|Lane|Highway|Boulevard)\b)"
)
# The +364-day move keeps weekdays but puts a holiday one day early: a 2.0 record written on the holiday that names it
# would say "New Year's Day" on 31 December (data review 2026-12-07). Lunar holidays fall on other days in 2026.
FIXED_HOLIDAYS = {
    "New Year's Day": (1, 1),
    "New Year": (1, 1),
    "Valentine's Day": (2, 14),
    "Women's Day": (3, 8),
    "Labour Day": (5, 1),
    "Labor Day": (5, 1),
    "Children's Day": (6, 1),
    "Teachers' Day": (9, 10),
    "Teacher's Day": (9, 10),
    "National Day": (10, 1),
    "Halloween": (10, 31),
    "Christmas Eve": (12, 24),
    "Christmas": (12, 25),
    "New Year's Eve": (12, 31),
}
LUNAR_TODAY = re.compile(
    r"(?=.*\b(?:today|tonight|this morning|this evening)\b)(?=.*\b(?:Spring Festival|Chinese New Year|Lunar New Year|"
    r"Lantern Festival|Dragon Boat Festival|Mid-Autumn Festival|Qingming|Tomb-Sweeping|Double Ninth|Qixi|Laba)\b)",
    re.I | re.S,
)
# Words an app's name may hold and still be no brand ("System Battery Management", "Health app", "Tianjin Metro").
# A lower-case word in prose, not part of a domain or address ("cnki.net" must not make CNKI a plain word).
PROSE_WORD = re.compile(r"(?<![\w./@-])[a-z][a-z'-]+(?![\w@]|\.[a-z])")
GENERIC_APP_WORDS = {
    # MTR runs Hong Kong's metro: kept like a place, as are the city metros below (owner ruling on brands, 2026-12-07).
    "mtr",
    "system",
    "app",
    "apps",
    "application",
    "applications",
    "health",
    "healthy",
    "fitness",
    "sports",
    "sport",
    "exercise",
    "and",
    "of",
    "the",
    "my",
    "phone",
    "calendar",
    "clock",
    "alarm",
    "weather",
    "notes",
    "note",
    "memo",
    "memorandum",
    "reminder",
    "reminders",
    "settings",
    "setting",
    "display",
    "music",
    "browser",
    "email",
    "mail",
    "podcast",
    "bank",
    "banking",
    "store",
    "storage",
    "battery",
    "management",
    "manager",
    "assistant",
    "monitoring",
    "tracker",
    "smart",
    "home",
    "scale",
    "body",
    "fat",
    "running",
    "run",
    "yoga",
    "meditation",
    "sleep",
    "shopping",
    "news",
    "reading",
    "reader",
    "camera",
    "photos",
    "photo",
    "gallery",
    "video",
    "maps",
    "map",
    "messages",
    "message",
    "text",
    "sms",
    "call",
    "calls",
    "contacts",
    "files",
    "file",
    "security",
    "service",
    "services",
    "center",
    "centre",
    "wallet",
    "pay",
    "payment",
    "payments",
    "ledger",
    "bookkeeping",
    "accounting",
    "finance",
    "tax",
    "income",
    "individual",
    "medical",
    "insurance",
    "hospital",
    "clinic",
    "doctor",
    "school",
    "class",
    "classroom",
    "study",
    "learning",
    "family",
    "kids",
    "baby",
    "parenting",
    "pregnancy",
    "food",
    "delivery",
    "takeout",
    "grocery",
    "taxi",
    "metro",
    "bus",
    "ferry",
    "railway",
    "train",
    "flight",
    "travel",
    "hotel",
    "cloud",
    "drive",
    "disk",
    "mobile",
    "network",
    "data",
    "step",
    "steps",
    "steps.",
    "diet",
    "nutrition",
    "water",
    "recipe",
    "recipes",
    "kitchen",
    "alarm.",
    "reminder.",
    "health.",
    "app.",
    "official",
    "public",
    "government",
    "city",
    "mail.",
    "assistant.",
    "management.",
    "club",
    "community",
    "forum",
    "group",
    "chat",
    "work",
    "office",
    "timer",
    "stopwatch",
    "voice",
    "recorder",
    "recording",
    "notepad",
    "journal",
    "diary",
    "planner",
    "schedule",
    "task",
    "tasks",
    "to-do",
    "todo",
}
URL = re.compile(r"(https?://|www\.)([A-Za-z0-9.-]+)")
RESERVED = (".example", "example.com", "example.org", "example.net", ".test", ".invalid")
MONTH_RE = "|".join(MONTHS)
DATES = re.compile(
    r"(?P<iso>(?<!\d)(?P<y>20[12]\d)(?P<sep>[-/.])(?P<m>\d{1,2})(?P=sep)(?P<d>\d{1,2})(?!\d))"
    r"|(?P<img>(?<=IMG_)(?P<iy>20[12]\d)(?P<im>\d{2})(?P<id>\d{2})(?=_))"
    rf"|(?P<md>\b(?P<mon>{MONTH_RE}) (?P<mday>\d{{1,2}})(?P<suf>st|nd|rd|th)?(?:(?P<comma>,? )(?P<my>20[12]\d))?\b)"
    rf"|(?P<dm>\b(?P<dday>\d{{1,2}})(?P<dsuf>st|nd|rd|th)? (?P<dmon>{MONTH_RE})(?: (?P<dy>20[12]\d))?\b)"
    r"|(?P<year>(?<![\d.\-/])(?P<yy>20(?:2[3-6]))(?![\d]))"
)


def trie(words) -> str:
    """One regex branch per shared prefix: a flat alternation of ~2,000 app names made a run take over 10 minutes."""
    root: dict = {}
    for w in words:
        node = root
        for ch in w:
            node = node.setdefault(ch, {})
        node[""] = {}

    def walk(node: dict) -> str:
        end = "" in node
        parts = [re.escape(ch) + walk(sub) for ch, sub in sorted(node.items()) if ch]
        if not parts:
            return ""
        body = parts[0] if len(parts) == 1 else "(?:" + "|".join(parts) + ")"
        return f"(?:{body})?" if end else body

    return walk(root)


def sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()  # noqa: S324  # nosec B324


class Scrub:
    """Brand and name renames, contact data replaced, v2 dates moved by 364 days. One instance, fixed lists."""

    def __init__(self) -> None:
        lists = json.loads(LISTS.read_text())
        brands = dict(lists["brands"])
        # Case-sensitive: "Excel" the app, never "excel" the verb.
        self.brands = brands
        self.source_only = dict(lists["source_only"])
        self.app_names: dict[str, str] = {}
        self.app_listed: dict[str, str] = {}
        self._compile()
        single = list(lists["single"])
        self.names = {n: single[int(sha(n), 16) % len(single)] for n in dict.fromkeys(lists["names"])}
        self.name_re = re.compile(
            r"(?<![\w])(" + "|".join(map(re.escape, sorted(self.names, key=len, reverse=True))) + r")(?![\w])"
        )
        self.counts: collections.Counter[str] = collections.Counter()

    def _compile(self) -> None:
        lists = json.loads(LISTS.read_text())
        exempt = {w.lower() for w in lists["ci_exempt"]}
        self.brands_ci = {
            k.lower(): v for k, v in sorted(lists["brands"].items()) if len(k) >= 5 and k.lower() not in exempt
        }
        self.brand_ci_re = re.compile(r"(?<![\w])(" + trie(self.brands_ci) + r")(?![\w])", re.I)
        self.brand_re = re.compile(r"(?<![\w])(" + trie(self.brands) + r")(?![\w])")
        alt = trie(self.source_only)
        self.source_only_re = re.compile(rf"(?<=[\[【])({alt})(?=[\]】])|\b({alt})(?= app\b)|^({alt})(?=: )", re.M)

    def learn_apps(self, apps: list[str], places: set[str], lower_words: set[str], taken: set[str]) -> None:
        """Every notification app is a brand unless each of its words is generic or a place (data review
        2026-12-07: a fixed list missed CapCut, Dangdang, Steam...). Each gets an invented name from its sha1."""
        keep = GENERIC_APP_WORDS | {p.lower() for p in places}
        used = set(taken) | set(self.brands.values()) | set(self.source_only.values())
        for app in sorted(set(apps)):
            renamed = self.app(app)
            if renamed != app:
                self.app_listed[app] = renamed
                continue
            if app in used or not app.strip() or len(app.split()) > MAX_APP_WORDS:
                continue
            words = re.findall(r"[\w'.+-]+", app)
            if all(w.lower() in keep for w in words):
                self.counts["app_kept"] += 1
                continue
            new = invented(app, used)
            used.add(new)
            self.app_names[app] = new
            # A one-word app that is also an ordinary word ("Steam", "Calm", "Get") or a number ("1688") changes
            # only where it stands as the app; "letting off steam" and "1688 yuan" stay.
            if app.isdigit() or (len(words) == 1 and app == app.capitalize() and app.lower() in lower_words):
                self.source_only[app] = new
            else:
                self.brands[app] = new
        self._compile()

    def brand(self, text: str) -> str:
        def one(m: re.Match[str]) -> str:
            self.counts["brand"] += 1
            return self.brands[m.group(1)]

        def word(m: re.Match[str]) -> str:
            self.counts["brand_source_only"] += 1
            return self.source_only[m.group(1) or m.group(2) or m.group(3)]

        def other_case(m: re.Match[str]) -> str:
            self.counts["brand_other_case"] += 1
            return self.brands_ci[m.group(1).lower()]

        text = self.brand_re.sub(one, text)
        # "XPENG", "hellobike", "github.com": the list holds one spelling; words such as "excel" stay (ci_exempt).
        text = self.brand_ci_re.sub(other_case, text)
        return self.source_only_re.sub(word, text)

    def app(self, name: str) -> str:
        name = self.brand(name)
        return self.source_only.get(name, name)

    def name(self, text: str) -> str:
        def one(m: re.Match[str]) -> str:
            self.counts["name"] += 1
            return self.names[m.group(1)]

        return self.name_re.sub(one, text)

    def contact(self, text: str) -> str:
        def email(m: re.Match[str]) -> str:
            addr, domain = m.group(0), m.group(1)
            if domain.lower().endswith(RESERVED):
                return addr
            self.counts["email"] += 1
            return f"{sha(addr.lower())[:8]}@{sha(domain.lower())[:6]}.example"

        def mobile(m: re.Match[str]) -> str:
            self.counts["phone"] += 1
            digits = re.sub(r"\D", "", m.group(0))[-11:]
            return "100" + str(int(sha(digits), 16))[:8]

        def landline(m: re.Match[str]) -> str:
            self.counts["landline"] += 1
            return "000-" + str(int(sha(m.group(0)), 16))[:8]

        def idn(m: re.Match[str]) -> str:
            self.counts["id_number"] += 1
            return "ID-" + sha(m.group(0))[:8]

        def url(m: re.Match[str]) -> str:
            host = m.group(2).rstrip(".")
            if host.lower().endswith(RESERVED):
                return m.group(0)
            self.counts["url_host"] += 1
            return f"{m.group(1)}{sha(host.lower())[:6]}.example"

        def street(m: re.Match[str]) -> str:
            if re.search(rf"\b(?:{MONTH_RE}) $", m.string[max(0, m.start() - 12) : m.start()]):
                return m.group(0)
            self.counts["house_number"] += 1
            return ""

        text = EMAIL.sub(email, text)
        text = URL.sub(url, text)
        # "No. 15, Lane 224, Guangfulin Road": the lane number goes first, then the house number reaches the street.
        for _ in range(3):
            text, n = STREET_NO.subn(street, text)
            if not n:
                break
        text = IDN.sub(idn, text)
        text = CNMOB.sub(mobile, text)
        text = LANDLINE.sub(landline, text)
        return HOTLINE.sub(landline, text)

    def shift(self, text: str) -> str:
        """Dates in 2.0 text move with the record (+364 days, weekdays stay right); a bare year moves by one."""

        def moved(y: int, m: int, d: int) -> dt.date | None:
            try:
                return dt.date(y, m, d) + SHIFT
            except ValueError:
                return None

        def one(mt: re.Match[str]) -> str:
            g = mt.groupdict()
            self.counts["date_shift"] += 1
            if g["iso"]:
                new = moved(int(g["y"]), int(g["m"]), int(g["d"]))
                if not new:
                    return mt.group(0)
                width = len(g["m"]), len(g["d"])
                return f"{new.year}{g['sep']}{new.month:0{width[0]}d}{g['sep']}{new.day:0{width[1]}d}"
            if g["img"]:
                new = moved(int(g["iy"]), int(g["im"]), int(g["id"]))
                return f"{new:%Y%m%d}" if new else mt.group(0)
            if g["md"]:
                new = moved(int(g["my"] or 2025), MONTHS.index(g["mon"]) + 1, int(g["mday"]))
                if not new:
                    return mt.group(0)
                out = f"{MONTHS[new.month - 1]} {new.day}{suffix(new.day) if g['suf'] else ''}"
                return out + (f"{g['comma']}{new.year}" if g["my"] else "")
            if g["dm"]:
                new = moved(int(g["dy"] or 2025), MONTHS.index(g["dmon"]) + 1, int(g["dday"]))
                if not new:
                    return mt.group(0)
                out = f"{new.day}{suffix(new.day) if g['dsuf'] else ''} {MONTHS[new.month - 1]}"
                return out + (f" {new.year}" if g["dy"] else "")
            return str(int(g["yy"]) + 1)

        return DATES.sub(one, text)

    def text(self, text: str, v2: bool) -> str:
        text = self.contact(self.name(self.brand(text)))
        return self.shift(text) if v2 else text


MAX_APP_WORDS = 6
HEADS = ["Bram", "Cor", "Dal", "Fen", "Gil", "Hav", "Jor", "Kel", "Lom", "Mar", "Nev", "Orl"]
HEADS += ["Pell", "Quen", "Ros", "Sel", "Tam", "Ulv", "Ven", "Wyn", "Yar", "Zel", "Brin", "Cald"]
TAILS = ["ora", "ix", "ly", "ent", "io", "ara", "eo", "um", "ex", "ine", "ova", "ast", "ock", "ery", "ane", "ith"]


MIDS = ["", "an", "el", "ov", "ir", "ad", "un", "et", "is", "om"]


def invented(seed: str, used: set[str]) -> str:
    # 24 x 10 x 16 = 3,840 names for ~2,200 apps; each try draws a fresh sha1, so the probe always ends.
    for attempt in range(20000):
        n = int(sha(f"{seed}:{attempt}"), 16)
        name = HEADS[n % 24] + MIDS[(n // 24) % 10] + TAILS[(n // 240) % 16]
        if name not in used:
            return name
    raise SystemExit(f"no free invented name for {seed!r}")


def suffix(day: int) -> str:
    return "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


# LifeBench 1.0 kept its translation prompt around some fields (2,006 records, data review 2026-12-07), whole or cut
# across list items; the field's real value is what is left once both parts are gone, and "None" means empty.
PROMPT_HEAD = re.compile(
    r"\s*Please translate the following Chinese text into English, strictly adhering to the (?:following )?"
    r"requirements(?: below)?:\s*"
)
PROMPT_TAIL = re.compile(r"\s*Translation requirements:.*?(?:\n\s*4\.[^\n]*|$)", re.S | re.I)


def unwrap(value):
    if isinstance(value, dict):
        return {k: unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [unwrap(v) for v in value]
    if isinstance(value, str) and (
        "please translate the following" in value.lower() or "translation requirements:" in value.lower()
    ):
        inner = PROMPT_TAIL.sub("", PROMPT_HEAD.sub("", value)).strip()
        return "" if inner == "None" else inner
    return value


def items(path: pathlib.Path) -> list[dict]:
    data = unwrap(json.loads(path.read_text()))
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def when(raw: dict, source: str) -> dt.datetime | None:
    stamp = raw.get("datetime") or (
        f"{raw['date']} {AGENT_CHAT_TIME}" if source == "agent_chat" and raw.get("date") else None
    )
    if not stamp:
        return None
    try:
        return dt.datetime.fromisoformat(str(stamp).replace("/", "-"))
    except ValueError:
        return None


def personas(v2: pathlib.Path) -> dict[str, str]:
    return {p.name: json.loads((p / "persona.json").read_text())["name"] for p in sorted(v2.iterdir()) if p.is_dir()}


def raw_records(v2: pathlib.Path, v1: pathlib.Path):
    for ver, root, sources in (("v2", v2, V2_SOURCES), ("v1", v1, V1_SOURCES)):
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            for source in sources:
                path = folder / "phone_data" / f"{source}.json"
                for index, raw in enumerate(items(path)):
                    yield ver, folder.name, source, index, raw


def chat_names(rows: list[tuple], scrub: Scrub, names: dict[str, str]) -> dict[tuple[str, str], str]:
    """SMS chat per persona and contact. A relation-only name, or a name two personas use, gets the persona's given
    name in brackets, so no LifeBench chat is called like a v3 chat ("Dad") and two phones never share one chat."""
    owners = collections.defaultdict(set)
    for _ver, persona, source, _i, raw in rows:
        if source == "sms":
            owners[scrub.name(scrub.brand(str(raw.get("contactName") or "Unknown")))].add(persona)
    out = {}
    for contact, people in owners.items():
        for persona in people:
            given = names[persona].split(" ", 1)[-1]
            plain = contact.lower() in RELATIONS or len(people) > 1
            out[(persona, contact)] = f"{contact} ({given})" if plain else contact
    return out


def photo_text(raw: dict) -> tuple[str, str]:
    loc = raw.get("location") or {}
    place = ", ".join(str(loc[k]) for k in ("poi", "district", "city", "province") if loc.get(k))
    faces = raw.get("faceRecognition") or []
    faces = [f for f in (faces if isinstance(faces, list) else [faces]) if str(f).strip()]
    lines = [str(raw.get("caption") or "")]
    if raw.get("ocrText"):
        lines.append(f"Text in photo: {raw['ocrText']}")
    if place:
        lines.append(f"Place: {place}")
    if faces:
        lines.append(f"People: {', '.join(map(str, faces))}")
    if raw.get("imageTag"):
        lines.append(f"Tags: {', '.join(map(str, raw['imageTag']))}")
    return "\n".join(line for line in lines if line.strip()), str(raw.get("title") or "")


def agent_text(raw: dict) -> str:
    out = []
    for turn in (raw.get("conversation") or {}).values():
        if not isinstance(turn, dict):
            continue
        for side, label in (("user", "Me"), ("assistant", "Assistant")):
            part = turn.get(side)
            if isinstance(part, dict) and part.get("content"):
                out.append(f"{label}: {part['content']}")
    return "\n\n".join(out)


def record(ver, persona, source, index, raw, stamp, scrub, names, chats) -> dict:
    v2 = ver == "v2"
    person = names[persona]
    nsid = f"lb:{ver}:{persona}:{source}:{index}"
    local = stamp.replace(tzinfo=LONDON)
    base = {
        "id": sha(nsid)[:10],
        "timestamp": local.isoformat(),
        "author_id": f"lb-{persona}",
        "reply_to": None,
        "size": "10x",
        "writer": "lifebench",
    }
    meta: dict = {"lifebench": nsid}
    t = lambda s: scrub.text(str(s or ""), v2)  # noqa: E731
    if source == "sms":
        contact = scrub.name(scrub.brand(str(raw.get("contactName") or "Unknown")))
        chat = chats[(persona, contact)]
        out_dir = str(raw.get("message_type") or "").lower().startswith("send")
        meta["direction"] = "out" if out_dir else "in"
        body = {
            "kind": "message",
            "sub": "sms",
            "account": "sms",
            "source": chat,
            "thread": chat,
            "author": person if out_dir else chat,
            "text": t(raw.get("message_content")),
        }
        if not out_dir:
            base["author_id"] = f"lb-{persona}-{sha(chat)[:8]}"
    elif source == "note":
        title = t(raw.get("title"))
        meta |= {"title": title, "tags": []}
        body = {
            "kind": "note",
            "sub": "phone-notes",
            "account": "phone-notes",
            "source": f"Phone notes ({person})",
            "thread": None,
            "author": person,
            "text": f"{title}\n{t(raw.get('content'))}".strip(),
        }
    elif source == "agent_chat":
        text = t(agent_text(raw))
        meta |= {"title": "Assistant chat", "tags": []}
        body = {
            "kind": "note",
            "sub": "assistant-chat",
            "account": "assistant",
            "source": f"Assistant chats ({person})",
            "thread": None,
            "author": person,
            "text": text,
        }
    elif source == "push":
        source_app = str(raw.get("source") or "System")
        # A few 1.0 push records hold a whole sentence where the app goes; no app is named that way.
        app = "System" if len(source_app.split()) > MAX_APP_WORDS else scrub.app(t(source_app))
        meta |= {"app": app, "status": raw.get("push_status")}
        title = t(raw.get("title"))
        # Most LifeBench titles already open with the app's name ("Evernote: training log reminder").
        head = title if title.lower().startswith(app.lower()) else f"{app}: {title}"
        body = {
            "kind": "notification",
            "sub": "push",
            "account": "phone",
            "source": f"Notifications ({person})",
            "thread": None,
            "author": app,
            "text": f"{head}\n{t(raw.get('content'))}".strip(),
        }
    else:
        text, title = photo_text(raw)
        meta |= {"filename": t(title)}
        body = {
            "kind": "photo",
            "sub": "photo",
            "account": "phone-photos",
            "source": f"Photos ({person})",
            "thread": None,
            "author": person,
            "text": t(text),
        }
    return base | body | {"metadata": meta}


def main() -> int:
    v3, v2, v1, out = (pathlib.Path(p) for p in sys.argv[1:5])
    scrub = Scrub()
    names = personas(v2)
    rows = list(raw_records(v2, v1))
    places = {
        w
        for *_, raw in rows
        if isinstance(raw.get("location"), dict)
        for k in ("city", "district", "province")
        for w in re.findall(r"[A-Z][\w'-]+", str(raw["location"].get(k) or ""))
    }
    lower_words = {w for *_, raw in rows for w in re.findall(PROSE_WORD, json.dumps(raw, ensure_ascii=False))}
    apps = [
        str(raw.get("source"))
        for _, _, source, _, raw in rows
        if source == "push" and raw.get("source") and len(str(raw["source"]).split()) <= MAX_APP_WORDS
    ]
    scrub.learn_apps(apps, places, lower_words, set(names.values()))
    chats = chat_names(rows, scrub, names)
    dropped = collections.Counter()
    kept = []
    drop = json.loads(LISTS.read_text())["drop"]
    for ver, persona, source, index, raw in rows:
        if f"lb:{ver}:{persona}:{source}:{index}" in drop:
            dropped["drop list"] += 1
            continue
        stamp = when(raw, source)
        if stamp is None:
            dropped["no date"] += 1
            continue
        if ver == "v1" and stamp.year != 2025:
            dropped["v1 outside 2025"] += 1
            continue
        if ver == "v2":
            blob = json.dumps(raw, ensure_ascii=False)
            day = (stamp.month, stamp.day)
            if any(day == date and re.search(rf"\b{re.escape(h)}", blob) for h, date in FIXED_HOLIDAYS.items()):
                dropped["2.0 holiday on its own day (moved a day early)"] += 1
                continue
            if LUNAR_TODAY.match(blob):
                dropped["2.0 lunar holiday 'today'"] += 1
                continue
            stamp += SHIFT
        if stamp.date().isoformat() > LAST_DAY:
            dropped["after 2026-11-30"] += 1
            continue
        kept.append((ver, persona, source, index, raw, stamp))
    non_push = [k for k in kept if k[2] != "push"]
    push = [k for k in kept if k[2] == "push"]
    room = TARGET_TOTAL - V3_RECORDS - len(non_push)
    v2_push = [k for k in push if k[0] == "v2"]
    v1_push = sorted((k for k in push if k[0] == "v1"), key=lambda k: sha(f"lb:v1:{k[1]}:push:{k[3]}"))
    if room < len(v2_push):
        raise SystemExit(f"target needs fewer pushes ({room}) than 2.0 holds ({len(v2_push)}): rethink the mix")
    take_v1 = v1_push[: room - len(v2_push)]
    dropped["v1 push over the 10x cap"] = len(v1_push) - len(take_v1)
    chosen = non_push + v2_push + take_v1
    records = [record(*k[:5], k[5], scrub, names, chats) for k in chosen]
    v3_lines = (v3 / "corpus" / "1x" / "corpus.jsonl").read_text().splitlines()
    v3_ids = {json.loads(line)["id"] for line in v3_lines if line.strip()}
    ids = [r["id"] for r in records]
    if len(set(ids)) != len(ids) or v3_ids & set(ids):
        raise SystemExit("id clash: a LifeBench id repeats or equals a v3 id")
    records.sort(key=lambda r: (r["timestamp"], r["id"]))
    slots: collections.Counter[str] = collections.Counter()
    for r in records:
        ver, persona = r["metadata"]["lifebench"].split(":")[1:3]
        r["unit"] = f"lb-{ver}-{persona}-{r['timestamp'][:10]}"
        r["slot"] = slots[r["unit"]]
        slots[r["unit"]] += 1
    order = [
        "id",
        "unit",
        "slot",
        "kind",
        "sub",
        "account",
        "timestamp",
        "text",
        "author",
        "author_id",
        "source",
        "thread",
        "reply_to",
        "size",
        "writer",
        "metadata",
    ]
    lines = [json.dumps({k: r[k] for k in order}, ensure_ascii=False) for r in records]
    (out / "lifebench").mkdir(parents=True, exist_ok=True)
    (out / "corpus" / "10x").mkdir(parents=True, exist_ok=True)
    (out / "lifebench" / "records.jsonl").write_text("\n".join(lines) + "\n")
    v3_text = (v3 / "corpus" / "1x" / "corpus.jsonl").read_text()
    corpus = v3_text + ("" if v3_text.endswith("\n") else "\n") + "\n".join(lines) + "\n"
    (out / "corpus" / "10x" / "corpus.jsonl").write_text(corpus)
    by = collections.Counter((r["kind"], r["sub"]) for r in records)
    src = collections.Counter(k[0] + ":" + k[2] for k in chosen)
    report = {
        "what": "v3-lb10: v3-rw 1x + LifeBench C4 (2.0 shifted +364 d, 1.0 in 2025; "
        "no calendar, calls, contacts, fitness)",
        "written": dt.date.today().isoformat(),
        "records": {
            "v3": len(v3_ids),
            "lifebench": len(records),
            "total": len(v3_ids) + len(records),
            "x": round((len(v3_ids) + len(records)) / len(v3_ids), 3),
        },
        "lifebench_by_kind": {f"{k}/{s}": n for (k, s), n in sorted(by.items())},
        "lifebench_by_source": dict(sorted(src.items())),
        "dropped": dict(dropped),
        "units": len(slots),
        "characters": {
            "v3": sum(len(json.loads(x)["text"]) for x in v3_lines if x.strip()),
            "lifebench": sum(len(r["text"]) for r in records),
        },
        "scrub_counts": dict(scrub.counts),
        "chats": len(set(chats.values())),
        "apps_renamed": scrub.app_names,
        "apps_by_position": sorted(a for a in scrub.app_names if a in scrub.source_only),
        "apps_renamed_by_list": scrub.app_listed,
        "apps_raw": sorted(set(apps)),
        "apps_kept": sorted({a for a in apps if scrub.app(a) == a}),
        "md5": {
            "corpus/10x/corpus.jsonl": hashlib.md5(corpus.encode(), usedforsecurity=False).hexdigest(),
            "lifebench/records.jsonl": hashlib.md5(
                ("\n".join(lines) + "\n").encode(), usedforsecurity=False
            ).hexdigest(),
            "v3 part (= v3-rw corpus/1x)": hashlib.md5(v3_text.encode(), usedforsecurity=False).hexdigest(),
        },
        "sources": {"lifebench_2.0": str(v2), "lifebench_1.0": str(v1), "v3": str(v3)},
        "lists": {"file": str(LISTS), "sha256": hashlib.sha256(LISTS.read_bytes()).hexdigest()},
    }
    (out / "lifebench" / "assemble.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

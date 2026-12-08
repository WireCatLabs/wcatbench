"""Free gates on the v3-lb10 corpus (design section 2 scrub gate, 4.5 collision gate). Prints counts only; held-out
and unanswerable question ids with their flagged LifeBench ids go to a mode-600 file for the checks role, never to
stdout. Dev flags are printed with ids (dev is not sealed).

  python3 -I lb_checks.py <v3-rw> <v3-lb10 data root>

Exit 1 when a blocking gate fails: PII (real-domain mail, CN mobile, 18-digit id, street number), a renamed brand or
name still present, a v3 full name or named org/project in LifeBench, LifeBench calendar or call records, an id clash,
or the v3 part not byte-identical; the LifeBench translation prompt left in text, a notification app neither
kept nor renamed, a renamed app left in text, a 2.0 holiday named a day early.
"""

from __future__ import annotations

import collections
import datetime as dt
import hashlib
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lb_assemble as assembler  # noqa: E402

LISTS = json.loads((HERE / "lists.json").read_text())
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
CNMOB = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
IDN = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
STREET_NO = re.compile(
    r"\b(?:No\. ?)?\d+(?:-\d+)?,? (?:[A-Z][\w'-]* ){1,4}(?:Road|Street|Avenue|Lane|Highway|Boulevard)\b"
)
NUMBERED = re.compile(r"\bNo\. ?\d+\b")
MONTH_BEFORE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December) $"
)
URL = re.compile(r"https?://([^\s/\"')\]:]+)|www\.([^\s/\"')\]:]+)")
RESERVED = (".example", "example.com", "example.org", "example.net", ".test", ".invalid")
TOK = re.compile(r"[a-z][a-z'&-]{3,}")
# The stop words of the design's collide.py, kept as one string so the two scripts can be compared by eye.
STOP_TEXT = """what when where which who whom whose why how did does do was were is are the a an and or but
for with from into onto about after before again also any back been being both could each ever have having
just last like made make many more most much must never next only other over said same should since some still
such than that their them then there these they this those through till under until very want went will would
your yours you mine myself i me my we us our ours it its in on at to of by as be not no yes can get got one two
first new old ever thing things time week month year day days today yesterday tomorrow again remind tell know
need think check"""
STOP = set(STOP_TEXT.split())
SETS = {
    "dev": "questions/dev/keys.json",
    "heldout-1": "sealed/heldout-1/keys-latest.json",
    "heldout-2": "sealed/heldout-2/keys-latest.json",
    "heldout-3": "sealed/heldout-3/keys-latest.json",
    "unans-1": "sealed/unans-1/keys.json",
}


def word_re(words: list[str], flags: int = 0) -> re.Pattern[str]:
    return re.compile(
        r"(?<![\w])(" + "|".join(map(re.escape, sorted(words, key=len, reverse=True))) + r")(?![\w])", flags
    )


def main() -> int:
    v3, root = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    lb = [json.loads(line) for line in (root / "lifebench" / "records.jsonl").read_text().splitlines() if line.strip()]
    out: dict = {"records": len(lb)}
    fail = []
    texts = [
        "\n".join([r["text"], r["author"] or "", r["source"] or "", json.dumps(r["metadata"], ensure_ascii=False)])
        for r in lb
    ]
    lower_all = [t.lower() for t in texts]
    pii = collections.Counter()
    for t in texts:
        pii["real-domain e-mail"] += sum(1 for m in EMAIL.finditer(t) if not m.group(1).lower().endswith(RESERVED))
        pii["CN mobile"] += len(CNMOB.findall(t))
        pii["18-digit id"] += len(IDN.findall(t))
        pii["street number"] += sum(
            1 for m in STREET_NO.finditer(t) if not MONTH_BEFORE.search(t[max(0, m.start() - 12) : m.start()])
        )
        pii["real-domain URL"] += sum(
            1 for m in URL.finditer(t) if not (m.group(1) or m.group(2)).lower().rstrip(".").endswith(RESERVED)
        )
    out["pii"] = dict(pii)
    fail += [f"pii {k}" for k, v in pii.items() if v]
    out["report_only_numbered_things"] = sum(len(NUMBERED.findall(t)) for t in texts)
    brand_re = word_re(list(LISTS["brands"]))
    brands = collections.Counter(m.group(1) for t in texts for m in brand_re.finditer(t))
    exempt = {w.lower() for w in LISTS["ci_exempt"]}
    any_case = word_re([k for k in LISTS["brands"] if len(k) >= 5], re.IGNORECASE)
    other = collections.Counter(m.group(1) for t in texts for m in any_case.finditer(t))
    out["report_only_brand_keys_other_case_exempt"] = {k: v for k, v in other.items() if k.lower() in exempt}
    out["brand_keys_other_case"] = {k: v for k, v in other.most_common() if k.lower() not in exempt}
    fail += ["brand keys left in another case"] if out["brand_keys_other_case"] else []
    # A replacement can contain an original key ("Huanyu" is not a key; "Weilo Pay" is not either); keys that are
    # substrings of replacements would show here as false hits.
    out["brands_left"] = dict(brands.most_common(30))
    fail += ["brands left"] if brands else []
    name_re = word_re(list(LISTS["names"]))
    names = collections.Counter(m.group(1) for t in texts for m in name_re.finditer(t))
    out["names_left"] = dict(names.most_common(30))
    fail += ["names left"] if names else []
    so = collections.Counter(
        r["metadata"].get("app")
        for r in lb
        if r["kind"] == "notification" and r["metadata"].get("app") in LISTS["source_only"]
    )
    out["source_only_apps_left"] = dict(so)
    fail += ["source-only app names left"] if so else []
    world = json.loads((v3 / "world" / "world.json").read_text())
    full = [p["name"] for p in world["people"] if p.get("name")]
    named = [o["name"] for o in world["orgs"] + world["projects"]]
    named += [
        a
        for o in world["orgs"] + world["projects"]
        for a in o.get("aliases", [])
        if len(a) >= 5 and not a.lower().startswith("the ")
    ]
    lower = [t.lower() for t in texts]
    hits = collections.Counter()
    for e in full + named:
        pat = re.compile(r"(?<![\w])" + re.escape(e.lower()) + r"(?![\w])")
        n = sum(1 for t in lower if e.lower() in t and pat.search(t))
        if n:
            hits[e] = n
    out["v3_entities_in_lifebench"] = dict(hits.most_common())
    generic = {a.lower() for a in LISTS["generic_v3_aliases"]}
    out["v3_entities_allowed_as_generic"] = sorted(e for e in hits if e.lower() in generic)
    fail += ["v3 full names or named orgs/projects in LifeBench"] if set(map(str.lower, hits)) - generic else []
    v3_words = {
        s.lower()
        for p in world["people"]
        for s in (p.get("name") or "").split() + list(p.get("aliases") or [])
        if len(s) >= 3
    }
    v3_words |= {a.lower() for o in world["orgs"] + world["projects"] for a in [o["name"], *o.get("aliases", [])]}
    assembled = json.loads((root / "lifebench" / "assemble.json").read_text())
    renamed = assembled["apps_renamed"]
    ours = list(LISTS["brands"].values()) + list(LISTS["source_only"].values()) + list(LISTS["single"])
    ours += list(renamed.values())
    leak = sum(1 for t in lower_all if "translation requirements" in t or "please translate the following" in t)
    out["generator_prompt_left"] = leak
    fail += ["LifeBench translation prompt left in text"] if leak else []
    raw_apps, kept_apps = set(assembled["apps_raw"]), set(assembled["apps_kept"])
    odd = collections.Counter(
        r["author"]
        for r in lb
        if r["kind"] == "notification" and r["author"] in raw_apps and r["author"] not in kept_apps
    )
    out["notification_apps_not_kept_or_renamed"] = dict(odd.most_common(20))
    fail += ["a LifeBench app name neither kept nor renamed"] if odd else []
    wide = [a for a in renamed if a not in set(assembled["apps_by_position"])]
    app_re = re.compile(r"(?<![\w])(" + assembler.trie(wide) + r")(?![\w])") if wide else None
    apps_left = collections.Counter(m.group(1) for t in texts for m in app_re.finditer(t)) if app_re else {}
    out["renamed_apps_left_in_text"] = dict(collections.Counter(apps_left).most_common(20))
    # Report only: a hit can span a replacement and the next word ("Tidewell Securities app"); read them by eye.
    out["apps"] = {"renamed": len(renamed), "kept": len(assembled["apps_kept"])}
    holiday = collections.Counter()
    for r in lb:
        if ":v2:" not in r["metadata"].get("lifebench", ""):
            continue
        day = dt.date.fromisoformat(r["timestamp"][:10]) + dt.timedelta(days=1)
        holiday.update(h for h, md in assembler.FIXED_HOLIDAYS.items() if (day.month, day.day) == md and h in r["text"])
    out["holiday_a_day_early"] = dict(holiday)
    fail += ["2.0 holiday named a day early"] if holiday else []
    clash = sorted({w for v in ours for w in [v.lower(), *v.lower().split()] if w in v3_words})
    out["replacement_words_equal_to_v3_names"] = clash
    fail += ["a replacement reuses a v3 name"] if clash else []
    kinds = collections.Counter(r["kind"] for r in lb)
    out["calendar_or_call"] = kinds["calendar"] + kinds["call"]
    fail += ["LifeBench calendar or call records"] if out["calendar_or_call"] else []
    v3_lines = (v3 / "corpus" / "1x" / "corpus.jsonl").read_text()
    merged = (root / "corpus" / "10x" / "corpus.jsonl").read_text()
    out["v3_part_identical"] = merged.startswith(v3_lines)
    fail += [] if out["v3_part_identical"] else ["v3 part changed"]
    v3_ids = {json.loads(x)["id"] for x in v3_lines.splitlines() if x.strip()}
    out["id_clash"] = len(v3_ids & {r["id"] for r in lb})
    fail += ["id clash"] if out["id_clash"] else []

    # Collisions (design 4.2 and 4.3) on the final mix.
    v3_recs = [json.loads(x) for x in v3_lines.splitlines() if x.strip()]
    df = collections.Counter()
    for r in v3_recs:
        df.update(set(TOK.findall(r["text"].lower())))
    inv = collections.defaultdict(set)
    for i, t in enumerate(lower):
        for w in set(TOK.findall(t)):
            inv[w].add(i)
    aliases = {
        a.lower() for o in world["orgs"] + world["projects"] for a in [o["name"], *o.get("aliases", [])] if len(a) >= 5
    }
    per_set = {}
    sealed_flags = {}
    dev_flags = {}
    for name, rel in SETS.items():
        keys = json.loads((v3 / rel).read_text())
        c = collections.Counter()
        for q in keys:
            text = q.get("text", "").lower()
            terms = {w for w in TOK.findall(text) if w not in STOP and df[w] <= 40}
            cnt = collections.Counter()
            for w in terms:
                cnt.update(inv.get(w, ()))
            topic = {i for i, n in cnt.items() if n >= 2}
            for a in aliases:
                if re.search(r"(?<![\w])" + re.escape(a) + r"(?![\w])", text):
                    topic |= {
                        i
                        for i, t in enumerate(lower)
                        if a in t and re.search(r"(?<![\w])" + re.escape(a) + r"(?![\w])", t)
                    }
            forms = [
                f.lower() for f in q.get("value_forms", []) if len(f) >= 4 and not re.fullmatch(r"[\d.,:]{1,3}", f)
            ]
            value = set()
            if q.get("answerable") and forms:
                pat = re.compile(r"(?<![\w])(?:" + "|".join(map(re.escape, forms)) + r")(?![\w])")
                value = {i for i in (cnt.keys() if terms else []) if pat.search(lower[i])}
            flagged = topic | value
            c["questions"] += 1
            c["with a flagged LifeBench record"] += bool(flagged)
            c["flagged records"] += len(flagged)
            if flagged:
                ids = sorted(lb[i]["id"] for i in flagged)
                (dev_flags if name == "dev" else sealed_flags)[f"{name}:{q['id']}"] = ids
        per_set[name] = dict(c)
    out["collisions"] = per_set
    out["dev_flags"] = dev_flags
    private = root / "sealed-checks"
    private.mkdir(mode=0o700, exist_ok=True)
    private.chmod(0o700)
    path = private / "collide-sealed.json"
    path.write_text(json.dumps(sealed_flags, indent=1) + "\n")
    path.chmod(0o600)
    out["sealed_flags_file"] = str(path)
    out["sealed_flagged_questions"] = len(sealed_flags)
    out["sealed_flagged_records"] = len({i for ids in sealed_flags.values() for i in ids})
    # Every flagged record needs a keep/drop decision: the checks role's in sealed-checks/decisions.json for held-out
    # sets, the dev reader's in dev-decisions.json. A dropped one must be gone. Ids and keep/drop only, no sealed text.
    decided_path = private / "decisions.json"
    decided = json.loads(decided_path.read_text())["decisions"] if decided_path.exists() else {}
    decided |= json.loads((HERE / "dev-decisions.json").read_text())["decisions"]
    flagged_ids = {i for ids in [*sealed_flags.values(), *dev_flags.values()] for i in ids}
    out["collision_flags_undecided"] = len(flagged_ids - decided.keys())
    out["collision_drops_still_in_corpus"] = sum(decided.get(i) == "drop" for i in flagged_ids)
    fail += ["a collision flag has no keep/drop decision"] if out["collision_flags_undecided"] else []
    fail += ["a record decided drop is still in the corpus"] if out["collision_drops_still_in_corpus"] else []
    out["fail"] = fail
    out["lifebench_md5"] = hashlib.md5((root / "lifebench" / "records.jsonl").read_bytes()).hexdigest()  # noqa: S324
    (root / "lifebench" / "checks.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())

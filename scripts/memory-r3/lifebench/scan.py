"""Free scan that feeds the fixed lists of lb_assemble.py: v3 name parts found in LifeBench (case-sensitive, with the
record fields they occur in) and capitalised organisation-like phrases (brands, employers, institutions) with counts.

  python3 -I scan.py <v3-rw> <lifebench 2.0 data_en> <lifebench 1.0 data_en>

Prints counts only; reads no question or key.
"""

import collections
import json
import pathlib
import re
import sys

V3, V2, V1 = (pathlib.Path(p) for p in sys.argv[1:4])
SOURCES = ("sms", "note", "push", "photo", "agent_chat")
ORG = re.compile(
    r"\b((?:[A-Z][\w&'.-]*\s){0,4}(?:Securities|Bank|Hospital|University|Insurance|Group|Company|Co\.|Ltd|Corporation|"
    r"Technology|Technologies|Mall|Hotel|Airlines|Airways|Railway|Telecom|Mobile|Unicom|Pharmacy|Clinic|College|"
    r"School|Institute|Exchange|Fund|Capital|Motors|Supermarket|Store|Restaurant|Cafe|Coffee|Fitness|Gym))\b"
)
CAMEL = re.compile(r"\b[A-Z][a-z]+[A-Z]\w+\b")


def items(f):
    d = json.loads(f.read_text())
    return d if isinstance(d, list) else []


def texts():
    for root in (V2, V1):
        for f in sorted(root.glob("*/phone_data/*.json")):
            if f.stem not in SOURCES:
                continue
            for r in items(f):
                if isinstance(r, dict):
                    yield f.stem, r


world = json.loads((V3 / "world" / "world.json").read_text())
parts = set()
for p in world["people"]:
    for s in (p.get("name") or "").split() + list(p.get("aliases") or []):
        if len(s) >= 3:
            parts.add(s)
name_hits = collections.Counter()
in_field = collections.defaultdict(collections.Counter)
orgs = collections.Counter()
camel = collections.Counter()
sources = collections.Counter()
for src, r in texts():
    for field, value in r.items():
        if field in ("daily_event_id", "event_id", "phone_id", "summarized_info"):
            continue
        s = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        for part in parts:
            if part in s and re.search(r"(?<![\w])" + re.escape(part) + r"(?![\w])", s):
                name_hits[part] += 1
                in_field[part][field] += 1
        for m in ORG.finditer(s):
            orgs[m.group(1).strip()] += 1
        for m in CAMEL.finditer(s):
            camel[m.group(0)] += 1
    if src == "push" and r.get("source"):
        sources[r["source"]] += 1
print("name parts found", len(name_hits))
for part, n in name_hits.most_common():
    print(f"  {part}\t{n}\t{dict(in_field[part].most_common(4))}")
print("org-like phrases (top 150)")
for o, n in orgs.most_common(150):
    print(f"  {n}\t{o}")
print("CamelCase tokens (top 60)", camel.most_common(60))
print("push sources (top 120)")
for s, n in sources.most_common(120):
    print(f"  {n}\t{s}")

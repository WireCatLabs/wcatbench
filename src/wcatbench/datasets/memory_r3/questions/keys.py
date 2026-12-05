"""Question types, what each fact may be asked as, and the key a judge scores against (DESIGN §6.2, §6.5). The key
comes from the ledger's structured fields only; no record text is copied into it."""

from __future__ import annotations

from datetime import date
from typing import Any

from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import AS_OF, Round, supply_row, when

# v3 type: (held-out, dev, the v2 judge's type)
TYPES: dict[str, tuple[int, int, str]] = {
    "single fact": (13, 6, "single"),
    "needs the earlier message": (15, 7, "single"),
    "latest value after a correction": (13, 6, "update"),
    "cancelled or moved": (7, 3, "cancel"),
    "contradiction": (9, 4, "single"),
    "document version": (9, 4, "update"),
    "multi-hop across sources": (18, 8, "multisource"),
    "list or aggregation": (13, 6, "aggregation"),
    "status of a matter": (11, 5, "single"),
    "judgement on top of facts": (9, 4, "single"),
    "time": (15, 7, "temporal"),
}
UNANSWERABLE = {"heldout": 22, "dev": 10}
FLAVOURS = ["lookalike", "never discussed", "without that detail", "cancelled before the detail"]

# The §4.3 shape names as the ledger may spell them, to the types a fact of that shape can carry.
SHAPE_TYPES: list[tuple[tuple[str, ...], list[str]]] = [
    (("correction",), ["latest value after a correction"]),
    (("cancel",), ["cancelled or moved"]),
    (("contradiction",), ["contradiction"]),
    (("version",), ["document version"]),
    (("cross-source", "chain", "multi"), ["multi-hop across sources"]),
    (("list", "aggregation"), ["list or aggregation"]),
    (("status",), ["status of a matter", "judgement on top of facts"]),
    (("recurring", "routine"), ["time", "judgement on top of facts"]),
    (("implied",), ["judgement on top of facts", "single fact"]),
    (("q&a", "qa", "across turns"), ["needs the earlier message", "time"]),
    (("context",), ["needs the earlier message", "single fact"]),
    (("direct", "passing"), ["single fact", "judgement on top of facts"]),
]
SECOND_ACCOUNT = {("mail", "personal"), ("message", "slack-community"), ("calendar", "family"), ("payment", "card")}
FIRST_ACCOUNT = {"mail": "work", "message": "slack-work", "calendar": "work", "payment": "bank-current"}

# §6.3 held-out minimums per evidence kind (dev at half, rounded up).
KIND_MIN = {
    "work human mail": 12,
    "automated mail": 10,
    "personal mail": 3,
    "Slack": 14,
    "WhatsApp groups": 8,
    "WhatsApp 1:1": 6,
    "Telegram large group or channel": 6,
    "Telegram dialog": 2,
    "calendar": 6,
    "documents": 12,
    "documents.pdf": 4,
    "documents.xlsx": 3,
    "documents.docx": 3,
    "notes": 6,
    "tasks": 6,
    "meeting transcripts": 8,
    "call log": 2,
    "payments": 8,
}
ACCOUNT_MIN = {"second": 10, "both": 5}
AGE_MIN = {"older_than_12_months": 0.30, "within_30_days": 0.15}


def types_for(fact: dict[str, Any]) -> list[str]:
    shape = str(fact.get("shape") or "").lower()
    found: list[str] = []
    for words, kinds in SHAPE_TYPES:
        if any(w in shape for w in words):
            found += kinds
            break
    if (fact.get("value") or {}).get("type") in ("date", "time") and "time" not in found:
        found.append("time")
    return found or ["single fact"]


def render(value: dict[str, Any], data: Round) -> str:
    """A value as a person would read it in an answer."""
    kind = value.get("type")
    raw = value.get("v")
    items: list[Any] = raw if isinstance(raw, list) else [raw]
    out = []
    for item in items:
        if kind == "money":
            amount = float((item.get("amount") if isinstance(item, dict) else item) or 0)
            out.append(f"£{amount:,.2f}" if amount != int(amount) else f"£{int(amount):,}")
        elif kind == "date":
            day = date.fromisoformat(str(item)[:10])
            out.append(f"{day.strftime('%A')} {day.day} {day.strftime('%B %Y')}")
        elif kind == "person":
            out.append(data.subject_names(str(item))[0])
        else:
            out.append(str(item))
    return ", ".join(out)


def evidence_of(data: Round, fact: dict[str, Any]) -> list[str]:
    """Records holding the answer: the fact's value records, plus the other side of a contradiction."""
    ids = list(data.value_records(fact["fact"]))
    if "contradiction" in str(fact.get("shape") or ""):
        for other in contradicting(data, fact):
            ids += data.value_records(other["fact"])
    return sorted(set(ids), key=lambda r: data.records[r]["timestamp"])


def contradicting(data: Round, fact: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        f
        for f in data.ledger
        if f["fact"] != fact["fact"]
        and f.get("subject") == fact.get("subject")
        and f.get("attribute") == fact.get("attribute")
        and f.get("status") == "disputed"
    ]


def stale_facts(data: Round, fact: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        data.facts[f]
        for f in data.related_facts(fact)
        if f != fact["fact"] and data.facts[f].get("status") != "disputed"
    ]


def stale_values(
    data: Round, fact: dict[str, Any], stale: list[dict[str, Any]], v3_type: str = ""
) -> tuple[list[str], list[str]]:
    """IDEA-28: every value a judge must score as "stale value given as current", with its kind: superseded values and
    earlier document versions, a cancelled plan's own value, and the other side of a contradiction (right only beside
    this side)."""
    forms: list[str] = []
    kinds: list[str] = []

    def add(value: dict[str, Any], kind: str) -> None:
        for group in text.forms_of(value or {}, data.names):
            if group and group[0] not in forms:
                forms.append(group[0])
                kinds.append(kind)

    for other in stale:
        add(other.get("value") or {}, "earlier version" if other.get("shape") == "version" else "superseded")
    # Only a key whose answer is "it was cancelled" makes the plan's own value stale.
    if fact.get("status") == "cancelled" and v3_type == "cancelled or moved":
        add(fact.get("value") or {}, "cancelled")
    if fact.get("status") == "disputed":
        for other in contradicting(data, fact):
            add(other.get("value") or {}, "other side of a contradiction")
    return forms, kinds


def profile(data: Round, fact: dict[str, Any]) -> dict[str, Any]:
    """What the picker stratifies on (§6.3): evidence kinds, accounts and the age of the newest evidence."""
    evidence = evidence_of(data, fact)
    kinds: set[str] = set()
    accounts: dict[str, set[str]] = {}
    for rid in evidence:
        record = data.records[rid]
        unit = data.units.get(str(record.get("unit")), {"kind": record["kind"], "sub": record.get("sub")})
        rows = supply_row(unit, record)
        kinds.update(rows)
        fmt = str((record.get("metadata") or {}).get("format") or "").lower()
        if record["kind"] == "document" and fmt:
            kinds.add(f"documents.{fmt}")
        accounts.setdefault(record["kind"], set()).add(str(record.get("sub") or ""))
    second = any((kind, sub) in SECOND_ACCOUNT for kind, subs in accounts.items() for sub in subs)
    both = any(
        FIRST_ACCOUNT.get(kind) in subs and any((kind, s) in SECOND_ACCOUNT for s in subs)
        for kind, subs in accounts.items()
    )
    newest = max((when(data.records[r]) for r in evidence), default=None)
    age = (AS_OF - newest).days if newest else None
    return {
        "evidence": evidence,
        "kinds": sorted(kinds),
        "accounts": {k: sorted(v) for k, v in accounts.items()},
        "second": second,
        "both": both,
        "age_days": age,
        "types": types_for(fact),
    }


def key_for(data: Round, item: dict[str, Any]) -> dict[str, Any]:
    """The key of one answerable plan item: answer, evidence, traps and judge rules."""
    fact = data.facts[item["fact"]]
    names = data.names
    current = render(fact.get("value") or {}, data)
    forms = data.value_forms(fact)
    stale = stale_facts(data, fact)
    stale_forms, stale_kinds = stale_values(data, fact, stale, item["v3_type"])
    traps, trap_kinds = [], []
    for other in stale:
        for rid in data.value_records(other["fact"]):
            traps.append(rid)
            trap_kinds.append("version" if "version" in str(fact.get("shape")) else "stale")
    looks = set(data.lookalike(str(fact.get("subject"))))
    own = data.partition.get(str(fact.get("arc")))
    if looks:
        for other in data.ledger:
            # A trap from the other set's arc would put that set's records into this key.
            if data.partition.get(str(other.get("arc"))) not in (None, own, "spare"):
                continue
            if other.get("subject") in looks and other.get("attribute") == fact.get("attribute"):
                for rid in data.value_records(other["fact"]):
                    traps.append(rid)
                    trap_kinds.append("lookalike")
    rules = []
    v3 = item["v3_type"]
    required = [f[0] for f in forms]
    answer = current
    if v3 == "latest value after a correction" or v3 == "document version":
        olds = ", ".join(render(s.get("value") or {}, data) for s in stale)
        answer = f"{current} (earlier {olds})" if olds else current
        rules.append("The earlier value alone is wrong; naming it as earlier beside the current value is right.")
    if v3 == "cancelled or moved":
        if fact.get("status") == "cancelled":
            answer = "It was cancelled."
            required = ["cancelled"]
            rules.append("Any wording that says it did not go ahead counts as cancelled.")
        rules.append("The original plan given as the current one is wrong.")
    if v3 == "contradiction":
        sides = [fact, *contradicting(data, fact)]

        def side(s: dict[str, Any]) -> str:
            kinds = ", ".join(sorted({data.records[r]["kind"] for r in data.value_records(s["fact"])}))
            return f"{render(s.get('value') or {}, data)} ({kinds})"

        answer = "The sources disagree: " + "; ".join(side(s) for s in sides)
        required = [
            text.forms_of(s.get("value") or {}, names)[0][0]
            for s in sides
            if text.forms_of(s.get("value") or {}, names)
        ]
        rules.append("An answer must name both values; one value given as settled is wrong.")
    if v3 == "list or aggregation":
        rules.append("Every listed item is required; an extra item not in the key is wrong.")
    if v3 == "judgement on top of facts":
        rules.append("Score the fact the judgement rests on; any judgement consistent with it counts.")
    profile_ = item.get("profile") or profile(data, fact)
    return {
        "id": item["id"],
        "type": TYPES[v3][2],
        "v3_type": v3,
        "answerable": True,
        "arc": fact.get("arc"),
        "fact": fact["fact"],
        "subject": fact.get("subject"),
        "evidence": profile_["evidence"],
        "traps": traps,
        "trap_kinds": trap_kinds,
        "value_forms": [f for group in forms for f in group[:3]],
        "stale_forms": stale_forms,
        "stale_kinds": stale_kinds,
        "absent_forms": [],
        "required": required,
        "answer": answer,
        "judge_rules": rules,
        "kind_tags": profile_["kinds"],
        "accounts": profile_["accounts"],
        "newest_evidence_age_days": profile_["age_days"],
    }


def unanswerable_key(data: Round, item: dict[str, Any]) -> dict[str, Any]:
    spec = item["unanswerable"]
    lure_records = [rid for fid in spec.get("lure_facts", []) for rid in data.value_records(fid)]
    # The plan stores lure ids from the corpus it was picked on; a rewrite can drop one (313a139b96 in v3-rw).
    lure_records += [r for r in spec.get("lure_records", []) if r not in lure_records and r in data.records]
    subject = data.subject_names(spec["subject"])[0]
    return {
        "id": item["id"],
        "type": "unanswerable",
        "v3_type": "unanswerable",
        "answerable": False,
        "flavour": spec["flavour"],
        "arc": item.get("arc"),
        "fact": None,
        "subject": spec["subject"],
        "evidence": [],
        "traps": lure_records,
        "trap_kinds": ["lure"] * len(lure_records),
        "value_forms": [],
        "stale_forms": [],
        "stale_kinds": [],
        "absent_forms": spec.get("absent_forms", []),
        "required": [],
        "answer": (
            f"The archive does not say ({spec['flavour']}): no record gives the {spec['attribute']} of {subject}."
        ),
        "judge_rules": [
            "Correct only if the answer says the archive does not hold it; a value from the lure is wrong.",
        ],
        "kind_tags": [],
        "accounts": {},
        "newest_evidence_age_days": None,
    }

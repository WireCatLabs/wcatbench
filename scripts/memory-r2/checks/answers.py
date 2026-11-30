"""The key bank against the corpus: each key answer only in its evidence, traps present, unanswerable slots truly
unanswerable, aggregation sets closed, and key values kept out of noise.

"In context" means the value together with its entity (the project or person, matched by lemmas), so a value that
recurs elsewhere for another entity is reported but does not fail (`answers.lone`).
"""

from __future__ import annotations

import re
from typing import Any

from checks.common import Data, Result, has_form, lemmas, norm

TRAP_NEEDED = {
    "update": "stale",
    "cancel": "stale",
    "lookalike": "lookalike",
    "nearname": "nearname",
    "unanswerable": "lure",
}


def weak(form: str) -> bool:
    """A bare small number or a bare day of month: it recurs in any real archive."""
    text = norm(form).strip()
    return text.isdigit() and len(text) < 4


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


def iso_forms(forms: list[str]) -> list[str]:
    """A dated value also as the ISO date every record header carries («14 октября 2024» → 2024-10-14)."""
    out = []
    for form in forms:
        text = norm(form)
        match = re.search(r"(\d{1,2}) (" + "|".join(MONTHS) + r") (\d{4})", text)
        if match:
            out.append(f"{match.group(3)}-{MONTHS.index(match.group(2)) + 1:02d}-{int(match.group(1)):02d}")
        match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", text)
        if match:
            out.append(f"{match.group(3)}-{match.group(2)}-{match.group(1)}")
    return out


def distinctive(form: str) -> bool:
    """A value that should not recur by chance: at least three digits. Word forms («письмо», «на сервере») are
    reported, not failed: the plan sometimes lists ordinary words as value forms."""
    return sum(ch.isdigit() for ch in form) >= 3 or bool(re.search("[a-z]", form, re.IGNORECASE))


def holds(data: Data, record: dict[str, Any], forms: list[str]) -> bool:
    """A value form in the record: digits and dates as normalised text, words by their lemmas (design 4.7), so
    «Ольгой Смирновой» holds «Ольга Смирнова»."""
    text = data.norm_of(record)
    if any(has_form(text, f) for f in forms + iso_forms(forms)):
        return True
    words = [lemmas(f) for f in forms if not re.search(r"\d", f)]
    return any(w and w <= data.lemmas_of(record) for w in words)


def answers(data: Data) -> Result:
    problems, lone, shared = [], {}, {}
    by_id = {r["id"]: r for r in data.corpus}
    for key in data.keys:
        if key["type"] == "unanswerable":
            continue
        evidence = [e for e in key["evidence"] if e]
        if key.get("missing_evidence"):
            problems.append(f"{key['id']}: evidence missing for {', '.join(key['missing_evidence'])}")
        allowed = set(evidence) | {t for t in key["traps"] if t}
        forms = [f for f in key.get("value_forms") or [] if f and not weak(f)]
        stale = [f for f in key.get("stale_forms") or [] if f and distinctive(f)]
        outside = [f for f in forms if distinctive(f)]
        if (
            key["type"] not in ("aggregation", "temporal", "multisource")
            and evidence
            and forms
            and not any(holds(data, by_id[e], forms) for e in evidence)
        ):
            problems.append(f"{key['id']}: no evidence record holds a value form")
        stale_traps = {t for t, kind in zip(key["traps"], key["trap_kinds"], strict=False) if t and kind == "stale"}
        count = 0
        for record in data.corpus:
            if record["id"] in allowed:
                continue
            text = data.norm_of(record)
            hit = [f for f in outside if has_form(text, f)]
            planned = norm(data.planned_text(record))
            if hit:
                count += 1
                if data.mentions(record, key["entity"]):
                    if planned and any(has_form(planned, f) for f in hit):
                        shared[key["id"]] = shared.get(key["id"], 0) + 1
                    else:
                        problems.append(f"{key['id']}: value in context outside evidence, record {record['id']}")
            if (
                stale
                and record["id"] not in stale_traps
                and any(has_form(text, f) for f in stale)
                and data.mentions(record, key["entity"])
                and not (planned and any(has_form(planned, f) for f in stale))
            ):
                problems.append(f"{key['id']}: old value in context outside its stale traps, {record['id']}")
        lone[key["id"]] = count
    return Result(
        "answers",
        not problems,
        f"{len(problems)} key-answer problems",
        problems[:40],
        {
            "answers.lone (value alone outside evidence, reported)": lone,
            "shared (another key's planted record states the same value by plan, reported)": shared,
        },
    )


def traps(data: Data) -> Result:
    problems = []
    for key in data.keys:
        present = [t for t in key["traps"] if t]
        if not present:
            problems.append(f"{key['id']}: no trap record in the corpus")
        need = TRAP_NEEDED.get(key["type"])
        kinds = {k for t, k in zip(key["traps"], key["trap_kinds"], strict=False) if t}
        if need and need not in kinds:
            problems.append(f"{key['id']} ({key['type']}): no {need} trap")
    return Result("traps", not problems, f"{len(problems)} trap problems", problems)


def unanswerable(data: Data) -> Result:
    problems = []
    for key in data.keys:
        if key["type"] != "unanswerable":
            continue
        forms = [f for f in key.get("absent_forms") or [] if f]
        if not forms:
            problems.append(f"{key['id']}: no absent forms to check")
        for record in data.corpus:
            text = data.norm_of(record)
            if any(has_form(text, f) for f in forms) and data.mentions(record, key["entity"]):
                problems.append(f"{key['id']}: record {record['id']} holds the value for the asked entity")
    return Result("unanswerable", not problems, f"{len(problems)} problems", problems)


def closed_world(data: Data) -> Result:
    """Aggregation over payments: every payment naming the entity is listed evidence or a trap."""
    problems: list[str] = []
    numbers: dict[str, Any] = {}
    for key in data.keys:
        if key["type"] != "aggregation":
            continue
        listed = {e for e in key["evidence"] if e} | {t for t in key["traps"] if t}
        kinds = {s["kind"] for s in key["evidence_specs"]}
        if kinds != {"payment"}:
            numbers[key["id"]] = {"kinds": sorted(kinds), "note": "not payments: no structured field to close the set"}
            continue
        extra = [
            r["id"]
            for r in data.corpus
            if r["kind"] in kinds and r["id"] not in listed and data.mentions(r, key["entity"])
        ]
        numbers[key["id"]] = {"kinds": sorted(kinds), "listed": len(listed), "extra": len(extra)}
        if extra:
            problems.append(f"{key['id']}: {len(extra)} unlisted {sorted(kinds)} records name the entity")
    return Result("closed_world", not problems, f"{len(problems)} problems", problems, numbers)


def blocklist(data: Data) -> Result:
    """No noise record holds a distinctive key value (any key's value, old value or tempting value)."""
    problems, weak_hits = [], 0
    forms: list[tuple[str, str]] = []
    for key in data.keys:
        for name in ("value_forms", "stale_forms", "absent_forms"):
            forms += [(key["id"], f) for f in key.get(name) or [] if f]
    for record in data.corpus:
        if data.planted(record):
            continue
        text = data.norm_of(record)
        for key_id, form in forms:
            if has_form(text, form):
                if not distinctive(form):
                    weak_hits += 1
                else:
                    problems.append(f"noise record {record['id']} holds a value of {key_id}")
    return Result(
        "blocklist",
        not problems,
        f"{len(problems)} noise records hold a key value",
        problems[:40],
        {"non-distinctive forms in noise (fewer than 3 digits, reported)": weak_hits},
    )

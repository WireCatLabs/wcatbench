"""The key bank against the corpus: each key answer only in its evidence, traps present, unanswerable slots truly
unanswerable, aggregation sets closed, and key values kept out of noise.

"In context" means the value together with its entity (the project or person, matched by lemmas), so a value that
recurs elsewhere for another entity is reported but does not fail (`answers.lone`).
"""

from __future__ import annotations

from typing import Any

from checks.common import Data, Result, has_form, norm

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


def answers(data: Data) -> Result:
    problems, lone = [], {}
    by_id = {r["id"]: r for r in data.corpus}
    for key in data.keys:
        if key["type"] == "unanswerable":
            continue
        evidence = [e for e in key["evidence"] if e]
        if len(evidence) != len(key["evidence"]):
            problems.append(f"{key['id']}: {len(key['evidence']) - len(evidence)} evidence records missing")
        allowed = set(evidence) | {t for t in key["traps"] if t}
        forms = [f for f in key.get("value_forms") or [] if f and not weak(f)]
        stale = [f for f in key.get("stale_forms") or [] if f and not weak(f)]
        if (
            key["type"] not in ("aggregation", "temporal")
            and evidence
            and forms
            and not any(any(has_form(data.norm_of(by_id[e]), f) for f in forms) for e in evidence)
        ):
            problems.append(f"{key['id']}: no evidence record holds a value form")
        stale_traps = {t for t, kind in zip(key["traps"], key["trap_kinds"], strict=False) if t and kind == "stale"}
        count = 0
        for record in data.corpus:
            if record["id"] in allowed:
                continue
            text = data.norm_of(record)
            hit = [f for f in forms if has_form(text, f)]
            if hit:
                count += 1
                if data.mentions(record, key["entity"]):
                    problems.append(f"{key['id']}: value in context outside evidence, record {record['id']}")
            if (
                stale
                and record["id"] not in stale_traps
                and any(has_form(text, f) for f in stale)
                and data.mentions(record, key["entity"])
            ):
                problems.append(f"{key['id']}: old value in context outside its stale traps, {record['id']}")
        lone[key["id"]] = count
    return Result(
        "answers",
        not problems,
        f"{len(problems)} key-answer problems",
        problems[:40],
        {"answers.lone (value alone outside evidence, reported)": lone},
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
                if weak(form):
                    weak_hits += 1
                else:
                    problems.append(f"noise record {record['id']} holds a value of {key_id}")
    return Result(
        "blocklist",
        not problems,
        f"{len(problems)} noise records hold a key value",
        problems[:40],
        {"weak forms in noise (bare small numbers, reported)": weak_hits},
    )

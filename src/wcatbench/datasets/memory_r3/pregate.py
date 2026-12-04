"""Pre-write gate on the plan (G3 output), before any text is written: would evidence units differ from background
units in what GV-3 greps for? Reads sealed/specs.jsonl and sealed/ledger.jsonl, never changes them.

GV-3 on the full 1x corpus (G8, 2026-12-04) failed on causes already visible in the plan (checks/1x/G8-diagnosis.md):
transcripts were 75 % evidence units, evidence documents and mails held "£", times and dates that background ones did
not, and some topics (cancellations, fees, invoices) had no background counterpart. Counted once per unit, as GV-3
does, per kind group and per stratum (value type x kind group):
- composition: each group's evidence share at most `share_ratio` x the overall share;
- value forms: background units hold each form at least 1 / `form_ratio` as often as evidence units;
- topics: each listed topic word appears in background units of its group.
Each problem says how many background units with the missing trait would close it."""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# GV-3's pool is LLM-written records without notes: script kinds and the vault are outside it.
SCRIPT_GROUPS = frozenset({"call", "payment", "mail.auto", "note"})
FORMS = ("pound", "digits3", "pence", "dm", "clock", "correction", "percent")
# From the G8 diagnosis: topics evidence held and background never did, per kind group.
TOPICS = {
    "message.whatsapp": ("cancel",),
    "document": ("fee",),
    "message.slack": ("invoice",),
    "mail.human": ("brindle",),
    "transcript": ("survey",),
}


def group_of(spec: dict[str, Any]) -> str:
    kind = str(spec["kind"])
    if kind == "mail":
        return f"mail.{spec.get('mail_type') or 'human'}"
    if kind == "message":
        return f"message.{str(spec.get('sub') or '').split('-')[0]}"
    return kind


def planned_forms(fact: dict[str, Any], voice: str, slot_time: str | None) -> set[str]:
    """The forms the writer is offered first for this value (write.spoken_forms order), as GV-3's regexes see them."""
    v, kind = fact["value"].get("v"), fact["value"]["type"]
    out: set[str] = set()
    if voice in ("corrects", "contradicts"):
        out.add("correction")
    if kind == "money":
        out.add("pound")
        if float(v) >= 100:
            out.add("digits3")
        if float(v) != int(float(v)):
            out.add("pence")
    elif kind == "count":
        if fact["value"].get("unit") == "%":
            out.add("percent")
        elif int(v) >= 100:
            out.add("digits3")
    elif kind == "time":
        out.add("clock")
    elif kind == "date":
        from wcatbench.datasets.memory_r3.write import spoken_forms

        if "/" in spoken_forms(fact["value"], None, slot_time)[0]:  # type: ignore[arg-type]
            out.add("dm")
    return out


def to_close(rate_ev: float, hits_bg: int, n_bg: int, ratio: float) -> int:
    """Background units carrying the trait to add so that evidence's rate is at most `ratio` x background's."""
    target = rate_ev / ratio
    if n_bg and hits_bg / n_bg >= target:
        return 0
    if target >= 1:
        return -1
    return max(1, math.ceil((target * n_bg - hits_bg) / (1 - target)))


def unit_traits(spec: dict[str, Any], facts: dict[str, dict[str, Any]]) -> list[tuple[str, set[str], set[str], str]]:
    """Per side ("ev" for key statements, "bg" for background ones): value types, planned forms and topic text. A unit
    with both is in both classes, as in GV-3 (its evidence records and its background records are different records).
    """
    entries = [(s, e) for s in spec["slots"] for e in s["facts"] if e["fact"] in facts]
    key = [(s, e) for s, e in entries if e["role"] != "background" and facts[e["fact"]]["shape"] != "closed_world"]
    bg = [(s, e) for s, e in entries if e["role"] == "background"]
    out = []
    for side, used in (("ev", key), ("bg", bg)):
        if not used:
            continue
        types: set[str] = set()
        forms: set[str] = set()
        text: list[str] = []
        for slot, entry in used:
            fact = facts[entry["fact"]]
            voice = str(entry.get("say") or "states") if entry["role"] == "background" else str(entry["role"])
            types.add(str(fact["value"]["type"]))
            forms |= planned_forms(fact, voice, slot.get("time"))
            text.append(f"{fact['attribute'].replace('_', ' ')} {fact.get('about', '')} {fact['value'].get('v')}")
        out.append((side, types, forms, " ".join(text).lower()))
    return out


def run(
    data: Path,
    size: str = "1x",
    share_ratio: float = 1.3,
    form_ratio: float = 1.3,
    min_units: int = 5,
    topics: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    sealed = data / "sealed"
    facts = {f["fact"]: f for f in map(json.loads, (sealed / "ledger.jsonl").read_text().splitlines())}
    units = [
        u for u in map(json.loads, (sealed / "specs.jsonl").read_text().splitlines()) if size in u.get("sizes", [])
    ]
    sides: dict[str, Counter[str]] = defaultdict(Counter)
    cells: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"ev": 0, "bg": 0, "ev_f": Counter(), "bg_f": Counter()}
    )
    topic_hits: dict[str, Counter[str]] = defaultdict(Counter)
    for spec in units:
        group = group_of(spec)
        if group in SCRIPT_GROUPS:
            continue
        for side, types, forms, text in unit_traits(spec, facts):
            sides[group][side] += 1
            for vtype in types:
                cell = cells[(vtype, group)]
                cell[side] += 1
                cell[f"{side}_f"].update(forms)
            for word in (topics or TOPICS).get(group, ()):
                topic_hits[group][f"{side}:{word}"] += word in text
    total_ev = sum(c["ev"] for c in sides.values())
    total = sum(c["ev"] + c["bg"] for c in sides.values())
    base = total_ev / total if total else 0.0
    problems: list[str] = []
    groups: dict[str, Any] = {}
    for group, c in sorted(sides.items()):
        n_ev, n_bg = c["ev"], c["bg"]
        share = n_ev / (n_ev + n_bg)
        limit = share_ratio * base
        # Adding x background units lowers both the group share and the base; solve both together.
        need = 0
        while (n_ev / (n_ev + n_bg + need)) > share_ratio * total_ev / (total + need):
            need += 1
        groups[group] = {"evidence": n_ev, "background": n_bg, "share": round(share, 3), "add": need}
        if need:
            problems.append(f"{group}: evidence share {share:.3f} > {limit:.3f}; +{need} background units")
        for word in (topics or TOPICS).get(group, ()):
            ev, bg = topic_hits[group][f"ev:{word}"], topic_hits[group][f"bg:{word}"]
            add = to_close(ev / n_ev, bg, n_bg, form_ratio) if ev >= min_units else 0
            groups[group][f"topic:{word}"] = {"ev": ev, "bg": bg, "add": add}
            if add:
                problems.append(f"{group}: topic '{word}' ev {ev}/{n_ev} bg {bg}/{n_bg}; +{add} background units")
    strata: dict[str, Any] = {}
    for (vtype, group), cell in sorted(cells.items()):
        n_ev, n_bg = cell["ev"], cell["bg"]
        row: dict[str, Any] = {"evidence": n_ev, "background": n_bg}
        for form in FORMS:
            h_ev, h_bg = cell["ev_f"][form], cell["bg_f"][form]
            if not n_ev:
                continue
            add = to_close(h_ev / n_ev, h_bg, n_bg, form_ratio) if h_ev >= min_units else 0
            row[form] = {"ev": h_ev, "bg": h_bg, "add": add}
            if add:
                problems.append(
                    f"{vtype} x {group}: {form} ev {h_ev}/{n_ev} bg {h_bg}/{n_bg}; +{add} background units with it"
                )
        strata[f"{vtype} x {group}"] = row
    return {
        "pass": not problems,
        "size": size,
        "base": round(base, 3),
        "share_ratio": share_ratio,
        "form_ratio": form_ratio,
        "groups": groups,
        "strata": strata,
        "problems": problems,
    }

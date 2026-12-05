"""Automated-mail senders: G1's invented services plus one sender per organisation an arc deals with.

The pilot review (BUG-4) found camp fees invoiced by an office-supplies shop and a recruiter's invoice in a running
app's renewal: G1's 66 services are generic, so no sender fitted an arc's invoice, booking or reminder. A school,
camp, clinic or supplier sends its own mail, so each such organisation gets a sender of its own.
"""

from __future__ import annotations

import re
from typing import Any

ORG_CATEGORY = {
    "supplier": "receipt",
    "school": "school",
    "childcare": "booking",
    "club": "invite",
    "landlord": "utility",
    "health": "health",
    "trades": "receipt",
    "finance": "bank",
    "community": "newsletter",
    "other": "receipt",
}
WORK_KINDS = ("supplier", "community")


def org_senders(world: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for org in world.get("orgs") or []:
        kind = org.get("kind")
        if kind not in ORG_CATEGORY:
            continue
        sid = "ms-org-" + org["id"].removeprefix("org-")
        out.append(
            {
                "id": sid,
                "key": sid,
                "name": org["name"],
                "domain": org.get("domain") or re.sub(r"[^a-z]", "", org["name"].lower()),
                "category": ORG_CATEGORY[kind],
                "account": "work" if kind in WORK_KINDS else "personal",
                "summary": org.get("summary", ""),
                "org": org["id"],
            }
        )
    return out


def all_senders(world: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in [*world["mail_senders"], *org_senders(world)]}


def org_words(org: dict[str, Any]) -> list[str]:
    """Names an arc may use for an organisation: its name, aliases and the distinctive first word ("Sunnyside")."""
    words = [org["name"], *(org.get("aliases") or [])]
    first = org["name"].split()[0]
    if len(first) > 3:
        words.append(first)
    return [w for w in words if len(w) > 2]


def arc_org(world: dict[str, Any], arc: dict[str, Any]) -> str | None:
    """The organisation an arc mainly deals with, by how often its names appear in the arc and its subjects."""
    subjects = {s["id"]: s for s in world.get("subjects") or []}
    text = " ".join(
        [
            arc.get("title", ""),
            arc.get("summary", ""),
            arc.get("matter", ""),
            *(
                " ".join([subjects[s]["name"], *subjects[s].get("aliases", [])])
                for s in arc.get("subjects") or []
                if s in subjects
            ),
        ]
    )
    best: tuple[int, str] | None = None
    for org in world.get("orgs") or []:
        if org.get("kind") not in ORG_CATEGORY:
            continue
        hits = sum(len(re.findall(rf"\b{re.escape(w)}\b", text)) for w in org_words(org))
        if hits and (best is None or hits > best[0]):
            best = (hits, org["id"])
    return best[1] if best else None

"""memory-r3 rivals, through round 2's code with v3's units and English text: Mem0 hosted (default and raw),
OpenViking local (with a timed pilot build that decides whether the row runs), Memory Bank beside its sources.

Hindsight, Graphiti and Zep keep their round-2 paths (memory_r2_hindsight, _graphiti, _zep) for after the first
publication; nothing here configures them.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.core.relay import Tool
from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_bank
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline import memory_r2_mem0 as mem0_
from wcatbench.pipeline import memory_r2_memory_bank as bank_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.stores.mem0 import Mem0Store

# The keyring entry round 2 read (service mem0, account wirecat); the owner puts the NEW organisation's key there
# (free plan, no BYOK key, no custom instructions; owner, 2026-12-04). The old org's key is no longer in it.
MEM0_ACCOUNT = os.environ.get("WCATBENCH_R3_MEM0_ACCOUNT", "wirecat")
# A pilot build whose extrapolation for the size is over this does not run (round config `openviking_build`).
OPENVIKING_MAX_SECONDS = 3 * 3600
OPENVIKING_PILOT_UNITS = 40


def mem0_user(dataset: Path, row: str) -> str:
    """One user per corpus and row, so a changed corpus or the other mode never mixes in. Named by the corpus's size
    folder, not the question view: the dev and held-out views share one store."""
    corpus = (dataset / "corpus.jsonl").resolve()
    digest = hashlib.sha256(corpus.read_bytes()).hexdigest()[:8]
    return f"r3-{corpus.parent.name}-{digest}{r3.MEM0_USER_SUFFIX[row]}"


class R3Mem0Build(mem0_.Mem0Build):
    """Round 2's build, then one more send of the adds Mem0's event feed shows failed or never listed. Success
    comes from the feed, never from listing memories: the list repeats and skips memories (lead, 2026-12-04,
    reviews/mem0-missing-records.md), so "list, then re-add what is missing" would re-add stored units."""

    def build(self, pilot_only: bool = False, limit: int = 0) -> dict[str, Any]:
        result = super().build(pilot_only, limit)
        if pilot_only:
            return result
        store = self.store()
        try:
            accepted = {i for i, s in self.status().items() if s == "sent"}
            states = self.settle(store, accepted, wait=0)
            again = [
                u
                for u in json.loads((self.folder / "units.json").read_text())
                if states.get(u["id"]) in ("failed", "absent")
            ]
            if again:
                by_id = {u["id"]: u for u in self.units_of(archive.load(self.dataset))}
                self.send(store, [by_id[u["id"]] for u in again])
                final = self.settle(store, {u["id"] for u in again})
                result["re_added"] = {s: sum(v == s for v in final.values()) for s in set(final.values())}
                result["memories"] = store.describe().get("memories")
                (self.folder / "build.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        finally:
            store.close()
        return result


def mem0_build(dataset: Path, folder: Path, row: str) -> mem0_.Mem0Build:
    return R3Mem0Build(
        dataset,
        folder,
        mem0_user(dataset, row),
        infer=row == "mem0-default",
        units_of=r3.units,
        account=MEM0_ACCOUNT,
    )


def mem0_relay(dataset: Path, row: str) -> Tool:
    return mem0_.relay_tool(mem0_user(dataset, row), MEM0_ACCOUNT)


def mem0_search(dataset: Path, row: str) -> Callable[[str], str]:
    """Mem0's own search for the oracle (C1): the results as JSON, each with the `rid` of the add it came from."""

    def search(query: str) -> str:
        store = Mem0Store(api_key=service_key("mem0", MEM0_ACCOUNT), infer=False)
        store.open(mem0_user(dataset, row), Path("/var/tmp"), datetime.now(UTC))  # noqa: S108  # nosec B108
        try:
            hits = store.search(query, 10)
        finally:
            store.close()
        return json.dumps([{"rid": h.keys[0] if h.keys else "", "memory": h.text} for h in hits])

    return search


# With the owner's own model key (BYOM), from mem0.ai/pricing read 2026-12-04.
MEM0_PLAN_ADDS = 50_000
MEM0_PLAN_READS = 10_000


def mem0_plan(dataset: Path) -> dict[str, Any]:
    """Adds a build would send, per kind, against the plan's limits (round config `mem0_budget`), and the sizes that
    meet Mem0's known add limits: 30 messages per add (units are split there) and 2,000 characters of metadata as
    escaped JSON (round 2's 400 replies). Mem0 documents no limit on a message's length; the largest are reported."""
    found = r3.units(archive.load(dataset))
    by_kind: dict[str, dict[str, int]] = {}
    for unit in found:
        cell = by_kind.setdefault(str(unit["metadata"]["kind"]), {"adds": 0, "split_parts": 0, "records": 0})
        cell["adds"] += 1
        cell["records"] += len(unit["records"])
        cell["split_parts"] += int(len(unit["records"]) == mem0_.MAX_MESSAGES)
    message_chars = [len(m["content"]) for u in found for m in u["messages"]]
    add_chars = [sum(len(m["content"]) for m in u["messages"]) for u in found]
    metadata = [len(json.dumps(u["metadata"])) for u in found]
    return {
        "adds": len(found),
        "records": sum(len(u["records"]) for u in found),
        "by_kind": dict(sorted(by_kind.items())),
        "largest_message_chars": max(message_chars, default=0),
        "messages_over_10000_chars": sum(c > 10_000 for c in message_chars),
        "largest_add_chars": max(add_chars, default=0),
        "largest_metadata_json_chars": max(metadata, default=0),
        "metadata_over_2000": sum(m > 2_000 for m in metadata),
        "plan_adds_a_month": MEM0_PLAN_ADDS,
        "plan_reads_a_month": MEM0_PLAN_READS,
        "fits_adds": len(found) <= MEM0_PLAN_ADDS,
    }


def openviking_root(size: str) -> Path:
    return viking.root_for(f"v3-{size}")


def openviking_pilot(dataset: Path, size: str, units: int = OPENVIKING_PILOT_UNITS) -> dict[str, Any]:
    """Build the first `units` units into a store of their own, timed, and extrapolate to the whole size."""
    root = viking.root_for(f"v3-pilot-{size}")
    total = len(r3.units(archive.load(dataset)))
    started = time.monotonic()
    try:
        built = viking.build(dataset, root, units, r3.units)
    finally:
        viking.stop(root)
    seconds = time.monotonic() - started
    per_unit = seconds / max(1, units)
    estimate = per_unit * total
    out = {
        "pilot_units": units,
        "pilot_seconds": round(seconds),
        "seconds_per_unit": round(per_unit, 2),
        "units": total,
        "estimate_seconds": round(estimate),
        "estimate_hours": round(estimate / 3600, 2),
        "rule_seconds": OPENVIKING_MAX_SECONDS,
        "runs": estimate <= OPENVIKING_MAX_SECONDS and built.get("exit") == 0,
        "build": built,
    }
    (root / "pilot-estimate.json").write_text(json.dumps(out, indent=1))
    return out


BANK_PROMPT = (
    "This is an existing project. Follow `{upstream}/docs/brownfield-adaptation-protocol.md` (the dapi/memory-bank "
    "repository at commit {commit} is in `{upstream}/`; there is no network).\n\n"
    "The project is the personal archive of its owner, {owner}, in `raw/`: chats (Slack, WhatsApp, Telegram), mail "
    "(mbox), calendars (.ics), a call log and bank statements (.csv), meeting and call transcripts (.vtt), documents "
    "(.docx, .xlsx, .pdf, .pptx, .md), an Obsidian vault of notes and one Markdown file per task. Memory Bank will "
    "be the memory of an agent that answers the owner's questions about {their} life and work; that agent will have "
    "`memory-bank/` and `AGENTS.md`, and `raw/` read-only beside them. Tools: `rg`, `grep`, `jq`, Python, `pdftotext`."
)


def owner(world: Path) -> tuple[str, str]:
    """The owner's name and pronoun from the generator's world: roster.json holds the owner as a person; world.json
    may name only the owner's id."""
    for name in ("world.json", "roster.json"):
        path = world / name
        if path.exists():
            data = json.loads(path.read_text())
            found = data.get("owner") or {}
            if isinstance(found, str):
                found = next((p for p in data.get("people") or [] if p.get("id") == found), {})
            if isinstance(found, dict) and found.get("name"):
                return str(found["name"]), {"f": "her", "m": "his"}.get(str(found.get("gender")), "their")
    raise FileNotFoundError(f"no owner in {world}/world.json or roster.json")


def bank_prompt(dataset: Path, world: Path | None = None) -> str:
    name, their = owner(world or r3.DATA / "world")
    return BANK_PROMPT.format(upstream=bank_.UPSTREAM, commit=memory_bank.COMMIT, owner=name, their=their)


def bank_build(round_: Any) -> dict[str, Any]:
    """One curation session over the ceiling's view of the native files, as round 2 built its bank."""
    store = round_.stores / "memory-bank-src"
    return bank_.build(round_.dataset, store, round_.ceiling_root(), bank_prompt(round_.dataset))

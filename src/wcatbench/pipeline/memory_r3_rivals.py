"""memory-r3 rivals, through round 2's code with v3's units and English text: Mem0 hosted (default and raw),
OpenViking local (with a timed pilot build that decides whether the row runs), Memory Bank beside its sources.

Hindsight, Graphiti and Zep keep their round-2 paths (memory_r2_hindsight, _graphiti, _zep) for after the first
publication; nothing here configures them.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import random
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from wcatbench.core.errors import PermanentError, TransientError
from wcatbench.core.relay import Tool
from wcatbench.core.secrets import service_key
from wcatbench.pipeline import memory_bank
from wcatbench.pipeline import memory_r2_archive as archive
from wcatbench.pipeline import memory_r2_mem0 as mem0_
from wcatbench.pipeline import memory_r2_memory_bank as bank_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_stores as stores_
from wcatbench.pipeline import setup_gates as setup_
from wcatbench.stores.mem0 import Mem0Store, literal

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


class SpendGuard:
    """The paid build's brake. Before each batch: committed = the larger of the key's spend since the start and the
    pilot's $ per character times the characters sent (Mem0 extracts after the add returns, so the read lags); the
    batch goes only if committed plus its own estimate stays at or under the cap. Every check is a row in
    SPEND_GUARD_LOG."""

    def __init__(
        self,
        cap: float,
        usd_per_char: float,
        log: Path,
        read: Callable[[], float] | None = None,
        poll: float | None = None,
    ) -> None:
        self.cap, self.usd_per_char, self.log = cap, usd_per_char, log
        self.read = read or openrouter_usage
        self.start = settled_usage(self.read, poll)
        self.sent_chars = 0
        self.spent = 0.0

    def check(self, batch: list[dict[str, Any]]) -> None:
        self.spent = self.read() - self.start
        committed = max(self.spent, self.sent_chars * self.usd_per_char)
        nxt = sum(add_chars(u) for u in batch) * self.usd_per_char
        go = committed + nxt <= self.cap
        new = not self.log.exists()
        with self.log.open("a", newline="") as handle:
            writer = csv.writer(handle)
            if new:
                writer.writerow(["time", "spent_usd", "estimate_sent_usd", "next_batch_usd", "cap_usd", "go"])
            row = [f"{self.spent:.4f}", f"{self.sent_chars * self.usd_per_char:.4f}", f"{nxt:.4f}", self.cap, go]
            writer.writerow([datetime.now(UTC).isoformat(), *row])
        logger.info(
            "Mem0 spend guard: spent {:.2f}, committed {:.2f}, next {:.2f}, cap {}",
            self.spent,
            committed,
            nxt,
            self.cap,
        )
        if not go:
            raise PermanentError(
                f"Mem0 build stopped before the {self.cap} USD cap: "
                f"{committed:.2f} committed + {nxt:.2f} next ({self.log})"
            )

    def sent(self, batch: list[dict[str, Any]]) -> None:
        self.sent_chars += sum(add_chars(u) for u in batch)


def build_preflight(root: Path, dataset: Path, units: list[dict[str, Any]], cap: float | None = None) -> float:
    """$ per character of the chosen pilot, after checking the corpus to build projects at or under the cap
    (COST_LIMIT_USD unless given)."""
    cap = COST_LIMIT_USD if cap is None else cap
    choice = json.loads((root / "choice.json").read_text())
    estimate = json.loads((root / choice["chosen"] / "estimate.json").read_text())
    per_char = estimate["pilot_usd"] / estimate["pilot_chars"]
    projected = sum(add_chars(u) for u in units) * per_char
    logger.info(
        "Mem0 build preflight on {}: {} adds, projected {:.2f} USD, cap {}", dataset, len(units), projected, cap
    )
    if projected > cap:
        raise PermanentError(
            f"Mem0 build on {dataset} projects {projected:.2f} USD, over the {cap} USD cap: ask the lead"
        )
    return float(per_char)


class R3Mem0Build(mem0_.Mem0Build):
    """Round 2's build, then one more send of the adds Mem0's event feed shows failed or never listed. Success
    comes from the feed, never from listing memories: the list repeats and skips memories (lead, 2026-12-04,
    reviews/mem0-missing-records.md), so "list, then re-add what is missing" would re-add stored units."""

    guard: SpendGuard | None = None

    def send(self, store: Mem0Store, todo: list[dict[str, Any]]) -> int:
        if self.guard is None:
            return super().send(store, todo)
        failed = 0
        for start in range(0, len(todo), SPEND_STEP):
            batch = todo[start : start + SPEND_STEP]
            self.guard.check(batch)
            failed += super().send(store, batch)
            self.guard.sent(batch)
        return failed

    def settle(self, store: Mem0Store, ids: set[str], wait: int = 1800) -> dict[str, str]:
        """An extraction build stops at the first FAILED add: in round 2 every one failed (out of credits), and a
        build must never carry on as if raw storage were extraction (owner, 2026-12-04)."""
        states = super().settle(store, ids, wait)
        if self.infer and any(s == "failed" for s in states.values()):
            failed = sum(s == "failed" for s in states.values())
            raise PermanentError(
                f"Mem0 extraction FAILED for {failed} adds; the build stops: {self.failures(store)[:2]}"
            )
        return states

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


def mem0_build(dataset: Path, folder: Path, row: str) -> R3Mem0Build:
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


# The paid cost pilot (owner, 2026-12-04): the same 20 adds with Mem0's default extraction, once per BYOK model, each
# under a user of its own (r3-cost-<slug>) that no store ever uses, before any full extraction build. The full 1x
# build runs on the model cheaper per add, at or under COST_LIMIT_USD for 1x, after an amendment names it; above
# that, or for 10x, the owner decides.
COST_SEED = "r3-cost-pilot"
COST_USER_PREFIX = "r3-cost-"
COST_UNITS = 20
SMOKE_UNITS = 2
# Raised from 40 by the owner, 2026-12-05 (AM-3): the realism rewrite makes chats longer.
COST_LIMIT_USD = 55.0
# The build reads the key's spend before every SPEND_STEP adds and stops before the cap would be crossed.
SPEND_STEP = 100
SPEND_GUARD_LOG = "spend-guard.csv"
COST_WAIT = 900
# The owner tells the two models' spends apart on OpenRouter by time: one model's runs end this long before the
# other's begin, and every run's exact start and end go to spend-log.csv.
COST_GAP_SECONDS = 600
SPEND_LOG = "spend-log.csv"


# The owner's OpenRouter key for this benchmark, the one Mem0's BYOK tab holds (keys.md: synthetic data only). Its
# spend is read with the key itself; the key is resolved in-process and never printed.
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
OPENROUTER_ACCOUNT = os.environ.get("WCATBENCH_R3_OPENROUTER_ACCOUNT", "wirecat-bench")
# Mem0 extracts after the adds report done, and OpenRouter books the spend later still (round 2, FIND-138: $0.05 read
# right after, $4.26 spent). The after-read waits until the figure holds for USAGE_STEADY reads USAGE_POLL apart.
USAGE_POLL = 60.0
USAGE_STEADY = 3
USAGE_MAX_WAIT = 1800.0


def openrouter_usage() -> float:
    """The key's total spend in USD so far (`data.usage`, openrouter.ai/docs/api/api-reference/api-keys)."""
    import httpx

    key = service_key("openrouter", OPENROUTER_ACCOUNT)
    reply = httpx.get(OPENROUTER_KEY_URL, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    if reply.status_code != 200:
        raise PermanentError(f"OpenRouter key usage: HTTP {reply.status_code}")
    return float(reply.json()["data"]["usage"])


def settled_usage(read: Callable[[], float] | None, poll: float | None = None) -> float:
    """The spend once it stops moving: USAGE_STEADY equal reads in a row, or the last read after USAGE_MAX_WAIT."""
    read = read or openrouter_usage
    poll = USAGE_POLL if poll is None else poll
    last, same = read(), 1
    deadline = time.monotonic() + USAGE_MAX_WAIT
    while same < USAGE_STEADY and time.monotonic() < deadline:
        time.sleep(poll)
        now = read()
        same = same + 1 if abs(now - last) < 1e-9 else 1
        last = now
    return last


USAGE_BEFORE = "usage-before.jsonl"
# Mem0 answered a memory list with HTTP 429 past the client's own retries (smoke 1, 2026-12-05): wait longer.
SLOW_TRIES = 10
SLOW_WAIT = 60.0


def usage_before(root: Path, user: str, usage: Callable[[], float] | None, poll: float | None) -> float:
    """The settled spend before a run, written down at once: a run that dies later still has it."""
    before = settled_usage(usage, poll)
    root.mkdir(parents=True, exist_ok=True)
    with (root / USAGE_BEFORE).open("a") as handle:
        handle.write(json.dumps({"user": user, "usage": before, "at": datetime.now(UTC).isoformat()}) + "\n")
    return before


def spend_rows(root: Path, user: str) -> list[dict[str, Any]]:
    path = root / SPEND_LOG
    if not path.exists():
        return []
    rows = [r for r in csv.DictReader(path.read_text().splitlines()) if not user or r["user"] == user]
    return [r | {"at": datetime.fromisoformat(r["start"])} for r in rows]


def slow(call: Callable[[], Any]) -> Any:
    for attempt in range(1, SLOW_TRIES + 1):
        try:
            return call()
        except TransientError as error:
            if attempt == SLOW_TRIES:
                raise
            logger.warning("Mem0 read: {}; again in {:.0f} s ({}/{})", error, SLOW_WAIT, attempt, SLOW_TRIES)
            time.sleep(SLOW_WAIT)
    return None


def memories_of(store: Any, user: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = slow(
        lambda: stores_.windowed(
            lambda page, body: store.api.request("POST", f"/v3/memories/?page={page}&page_size=100", body), user
        )
    )
    return result


def spend_start(root: Path, slug: str) -> datetime:
    """Refuses a run that starts within COST_GAP_SECONDS of another model's last run."""
    path = root / SPEND_LOG
    now = datetime.now(UTC)
    if path.exists():
        for row in csv.DictReader(path.read_text().splitlines()):
            ended = datetime.fromisoformat(row["end"])
            if row["slug"] != slug and (now - ended).total_seconds() < COST_GAP_SECONDS:
                wait = COST_GAP_SECONDS - (now - ended).total_seconds()
                raise PermanentError(f"{row['slug']} ended at {row['end']}: wait {wait:.0f} s more before {slug}")
    return now


def spend_end(
    root: Path, slug: str, step: str, user: str, started: datetime, outcome: str, usd: float | None = None
) -> None:
    path = root / SPEND_LOG
    root.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as handle:
        writer = csv.writer(handle)
        if new:
            writer.writerow(["slug", "step", "user", "start", "end", "outcome", "provider_usd"])
        spent = "" if usd is None else f"{usd:.6f}"
        writer.writerow([slug, step, user, started.isoformat(), datetime.now(UTC).isoformat(), outcome, spent])
    logger.info("Mem0 {} {} from {} ({}), times in {}", slug, step, started.isoformat(), outcome, path)


COST_COLUMNS = (
    "id",
    "kind",
    "records",
    "chars",
    "status",
    "sent_at",
    "event_created_at",
    "event_updated_at",
    "latency_s",
    "input_tokens",
    "output_tokens",
    "provider_usd",
    "detail",
)
TOKEN_KEYS = {
    "input_tokens": ("input_tokens", "prompt_tokens"),
    "output_tokens": ("output_tokens", "completion_tokens"),
}


def cost_sample(found: list[dict[str, Any]], n: int = COST_UNITS, seed: str = COST_SEED) -> list[dict[str, Any]]:
    """n adds drawn by seed, one kind after another, so every kind of add is priced."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for unit in found:
        by_kind.setdefault(str(unit["metadata"]["kind"]), []).append(unit)
    pools = []
    for kind in sorted(by_kind):
        pool = list(by_kind[kind])
        random.Random(f"{seed}-{kind}").shuffle(pool)  # noqa: S311  # nosec B311
        pools.append(pool)
    out: list[dict[str, Any]] = []
    while len(out) < n and any(pools):
        for pool in pools:
            if pool and len(out) < n:
                out.append(pool.pop())
    return out


def add_chars(unit: dict[str, Any]) -> int:
    return sum(len(m["content"]) for m in unit["messages"])


def tokens_in(event: Any, names: tuple[str, ...]) -> int | None:
    """A token count anywhere in an event, under any of its usual names; None when Mem0 does not return one."""
    if isinstance(event, dict):
        for key, value in event.items():
            if key in names and isinstance(value, int | float):
                return int(value)
            found = tokens_in(literal(value) if isinstance(value, str) else value, names)
            if found is not None:
                return found
    if isinstance(event, list):
        for value in event:
            found = tokens_in(value, names)
            if found is not None:
                return found
    return None


def add_events(store: Any, user: str, since: datetime) -> dict[str, dict[str, Any]]:
    """The newest ADD event per add id of `user` from Mem0's event feed, fields as Mem0 returns them."""
    out: dict[str, dict[str, Any]] = {}
    page = 1
    while page <= 50:
        reply = store.api.request("GET", f"/v1/events/?page={page}&page_size=100")
        for event in reply.get("results", []):
            if datetime.fromisoformat(event["created_at"]) < since:
                return out
            payload = literal(event.get("payload"))
            if event.get("event_type") != "ADD" or payload.get("user_id") != user:
                continue
            rid = literal(event.get("metadata")).get("rid") or literal(payload.get("metadata")).get("rid")
            if rid and rid not in out:
                out[str(rid)] = event
        if not reply.get("next"):
            return out
        page += 1
    return out


def latency(event: dict[str, Any], sent: datetime, seen: datetime) -> float:
    """From the event's own times when it has them, else from our send to the poll that first saw it finished
    (accurate to the poll interval)."""
    start = event.get("created_at")
    end = event.get("updated_at") or event.get("completed_at")
    if start and end:
        return round((datetime.fromisoformat(str(end)) - datetime.fromisoformat(str(start))).total_seconds(), 1)
    return round((seen - sent).total_seconds(), 1)


SLUG = re.compile(r"[a-z0-9]+")


def cost_pilot(
    dataset: Path,
    root: Path,
    slug: str,
    model: str,
    store: Any = None,
    poll: float = 10.0,
    plan: dict[str, dict[str, Any]] | None = None,
    usage: Callable[[], float] | None = None,
    usage_poll: float | None = None,
    user: str = "",
) -> dict[str, Any]:
    """One model's pilot: send the 20 sampled adds with extraction on as `r3-cost-<slug>`, wait for the event feed to
    finish them, and write `<root>/<slug>/cost.csv`, one row per add. The spend is the OpenRouter key's usage after
    the run settles minus before it; OpenRouter counts per key, not per add, so each processed add's provider_usd is
    an equal share of that total. Never resumes: a second run would pay twice and mix two models in one user."""
    if not SLUG.fullmatch(slug) or not model:
        raise PermanentError("give --slug (lower-case letters and digits) and --model, the model the org's BYOK uses")
    folder, user = root / slug, user or f"{COST_USER_PREFIX}{slug}"
    if not user.startswith(COST_USER_PREFIX) or user in {r["user"] for r in spend_rows(root, "")}:
        raise PermanentError(f"{user}: a cost user starts with {COST_USER_PREFIX} and is never used twice")
    if (folder / "cost.csv").exists():
        raise PermanentError(f"{folder / 'cost.csv'} exists: a model's pilot runs once (a new run needs a new slug)")
    smoke = folder / "smoke.json"
    if not smoke.exists() or not json.loads(smoke.read_text()).get("ok"):
        raise PermanentError(f"no passed smoke test at {smoke}: run mem0-cost-smoke --slug {slug} first")
    folder.mkdir(parents=True, exist_ok=True)
    sample = cost_sample(r3.units(archive.load(dataset)))
    build = mem0_.Mem0Build(dataset, folder, user, infer=True, units_of=r3.units, account=MEM0_ACCOUNT)
    own = store is None
    store = store or build.store()
    path = folder / "cost.csv"
    started = spend_start(root, slug)
    outcome, spent = "stopped", None
    before = usage_before(root, user, usage, usage_poll)
    logger.info("Mem0 cost pilot: {} adds as {} with {}; status file {}", len(sample), user, model, path)
    try:
        sent, refused, events, seen = send_and_wait(build, store, sample, poll)
        outcome = "sent"
        spent = settled_usage(usage, usage_poll) - before
        processed = sum(str(e.get("status")) in ("SUCCEEDED", "FAILED") for e in events.values())
        share = f"{spent / processed:.6f}" if processed else ""
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=COST_COLUMNS)
            writer.writeheader()
            for unit in sample:
                rid = unit["id"]
                event = events.get(rid, {})
                status = "refused" if rid in refused else str(event.get("status") or "absent").lower()
                writer.writerow(
                    {
                        "id": rid,
                        "kind": unit["metadata"]["kind"],
                        "records": len(unit["records"]),
                        "chars": add_chars(unit),
                        "status": status,
                        "sent_at": sent[rid].isoformat(),
                        "event_created_at": event.get("created_at", ""),
                        "event_updated_at": event.get("updated_at", ""),
                        "latency_s": latency(event, sent[rid], seen[rid]) if rid in seen else "",
                        "input_tokens": tokens_in(event, TOKEN_KEYS["input_tokens"]) or "",
                        "output_tokens": tokens_in(event, TOKEN_KEYS["output_tokens"]) or "",
                        "provider_usd": share if event.get("status") in ("SUCCEEDED", "FAILED") else "",
                        "detail": refused.get(rid, ""),
                    }
                )
                handle.flush()
        (folder / "events.jsonl").write_text("".join(json.dumps(e, default=str) + "\n" for e in events.values()))
        memories = memories_of(store, user)
    finally:
        spend_end(root, slug, "pilot", user, started, outcome, spent)
        if own:
            store.close()
    states = [r["status"] for r in csv.DictReader(path.read_text().splitlines())]
    checked = extraction_check(sample, refused, events, memories, model)
    if plan:
        checked["coverage"] = memory_coverage(plan, sample, dataset, memories)
    (folder / "check.json").write_text(json.dumps(checked, ensure_ascii=False, indent=1))
    if not checked["ok"]:
        raise PermanentError(
            f"Mem0 extraction check failed after the pilot ({folder / 'check.json'}): {checked['problems']}"
        )
    result = {
        "user": user,
        "model": model,
        "adds": len(sample),
        "states": {s: states.count(s) for s in sorted(set(states))},
        "check": {k: checked[k] for k in ("memories", "zero_memory_adds", "raw_copies", "event_types", "models_named")},
        "coverage": checked.get("coverage"),
        "provider_usd": spent,
        "csv": str(path),
        "next": f"mem0-cost-estimate --slug {slug} (provider_usd from the key's usage; --usd overrides it)",
    }
    (folder / "pilot.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    return result


def send_and_wait(
    build: mem0_.Mem0Build, store: Any, units: list[dict[str, Any]], poll: float
) -> tuple[dict[str, datetime], dict[str, str], dict[str, dict[str, Any]], dict[str, datetime]]:
    """Each add once, then the event feed until each is SUCCEEDED or FAILED (or COST_WAIT runs out)."""
    started = datetime.now(UTC)
    sent: dict[str, datetime] = {}
    refused: dict[str, str] = {}
    for unit in units:
        sent[unit["id"]] = datetime.now(UTC)
        error = build.add(store, unit)
        if error:
            refused[unit["id"]] = error
            logger.warning("Mem0 refused add {}: {}", unit["id"], error)
    events: dict[str, dict[str, Any]] = {}
    seen: dict[str, datetime] = {}
    deadline = time.monotonic() + COST_WAIT
    waiting = {u["id"] for u in units} - set(refused)
    while waiting and time.monotonic() < deadline:
        for rid, event in slow(lambda: add_events(store, build.user, started)).items():
            if rid in waiting and event.get("status") in ("SUCCEEDED", "FAILED"):
                events[rid], seen[rid] = event, datetime.now(UTC)
                waiting.discard(rid)
        if waiting:
            logger.info("Mem0: {} of {} adds still processing", len(waiting), len(units))
            time.sleep(poll)
    return sent, refused, events, seen


MEMORY_EVENTS = frozenset({"ADD", "UPDATE", "DELETE", "NONE"})


def found_values(value: Any, keys: frozenset[str]) -> list[Any]:
    """Every value under any of `keys`, at any depth (event payloads come as JSON or Python-literal strings)."""
    if isinstance(value, str) and value[:1] in "{[":
        value = literal(value) if value.startswith("{") else value
    out: list[Any] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys and not isinstance(item, dict | list):
                out.append(item)
            out += found_values(item, keys)
    elif isinstance(value, list):
        for item in value:
            out += found_values(item, keys)
    return out


def is_raw(memory: str, messages: list[str]) -> bool:
    """A memory that is a message as sent (or nearly all of one), not a fact extracted from it."""
    text = " ".join(memory.split()).casefold()
    for message in messages:
        sent = " ".join(message.split()).casefold()
        if text and (text == sent or (text in sent and len(text) >= 0.9 * len(sent))):
            return True
    return False


def same_model(named: str, model: str) -> bool:
    a, b = named.casefold().split("/")[-1], model.casefold().split("/")[-1]
    return a in b or b in a


def extraction_check(
    units: list[dict[str, Any]],
    refused: dict[str, str],
    events: dict[str, dict[str, Any]],
    memories: list[dict[str, Any]],
    model: str,
) -> dict[str, Any]:
    """Proof that extraction ran (owner, 2026-12-04; in round 2 every extraction add FAILED, out of credits): each add
    SUCCEEDED with no error, the memories are facts and not the text as sent, and any model the feed or the
    memories name is the chosen one. Any problem stops the run; nothing falls back to infer=False."""
    problems: list[str] = []
    per_add: dict[str, int] = {}
    raw = 0
    for unit in units:
        rid = unit["id"]
        event = events.get(rid)
        errors = [e for e in found_values(event or {}, frozenset({"error", "error_message"})) if e]
        if rid in refused:
            problems.append(f"{rid}: refused ({refused[rid][:120]})")
        elif event is None:
            problems.append(f"{rid}: no finished event (still PENDING or absent)")
        elif event.get("status") != "SUCCEEDED" or errors:
            problems.append(f"{rid}: {event.get('status')} {str(errors[:1])[:160]}")
        own = [m for m in memories if str((m.get("metadata") or {}).get("rid")) == rid]
        per_add[rid] = len(own)
        texts = [str(m["content"]) for m in unit["messages"]]
        raw += sum(is_raw(str(m.get("memory") or ""), texts) for m in own)
    kinds: dict[str, int] = {}
    for event in events.values():
        for kind in found_values(event, frozenset({"event"})):
            if kind in MEMORY_EVENTS:
                kinds[kind] = kinds.get(kind, 0) + 1
    named = sorted({str(v) for v in found_values([*events.values(), *memories], frozenset({"model", "llm_model"}))})
    if not memories:
        problems.append("no memory extracted from any add")
    if memories and raw > len(memories) / 2:
        problems.append(f"{raw} of {len(memories)} memories are the text as sent, not extracted facts")
    problems += [f"the feed names model {n}, not {model}" for n in named if not same_model(n, model)]
    example: dict[str, Any] = {}
    for unit in units:
        own = [m for m in memories if str((m.get("metadata") or {}).get("rid")) == unit["id"]]
        if own:
            sent_text = unit["messages"][0]["content"]
            example = {
                "input_chars": add_chars(unit),
                "input_start": sent_text[:80],
                "memories": [str(m.get("memory") or "")[:120] for m in own[:3]],
            }
            break
    return {
        "adds": len(units),
        "succeeded": sum(e.get("status") == "SUCCEEDED" for e in events.values()),
        "memories": len(memories),
        "memories_per_add": sorted(per_add.values()),
        "zero_memory_adds": sum(n == 0 for n in per_add.values()),
        "raw_copies": raw,
        "event_types": dict(sorted(kinds.items())),
        "models_named": named,
        # Mem0 names no model on events or memories (smoke 7, 2026-12-05): the lead's amendment takes the owner's
        # BYOK setting plus the spend on the wirecat-bench key as the proof, checked on OpenRouter before a build.
        "model_proof": "named by Mem0" if named else "none from Mem0: owner BYOK setting + spend on the key",
        "example": example,
        "problems": problems,
        "ok": not problems,
    }


def memory_coverage(
    plan: dict[str, dict[str, Any]], units: list[dict[str, Any]], dataset: Path, memories: list[dict[str, Any]]
) -> dict[str, Any]:
    """SG-store's coverage, limited to the keys whose evidence the sampled adds carried, against the memories."""
    records = {r for u in units for r in u["records"]}
    corpus = {str(r["id"]): r for r in archive.load(dataset)}
    mine = {q: s for q, s in stores_.widened(plan).items() if set(s.get("evidence") or []) & records}
    found = setup_.needles(mine, {rid: setup_.normalise(stores_.readable(r)) for rid, r in corpus.items()})
    rows = setup_.coverage(found, setup_.Exported([str(m.get("memory") or "") for m in memories], "memories"))
    checkable = [r for r in rows if r["checkable"]]
    return {"keys": len(rows), "checkable": len(checkable), "stored": sum(r["hit"] for r in checkable)}


def cost_smoke(
    dataset: Path,
    root: Path,
    slug: str,
    model: str,
    store: Any = None,
    poll: float = 10.0,
    usage: Callable[[], float] | None = None,
    usage_poll: float | None = None,
    recheck: int = 0,
    user: str = "",
) -> dict[str, Any]:
    """Before a model's 20 adds: 2 of them (the first two of the sample) under a smoke user of their own, through the
    same check. Each attempt gets a new user, so a failed attempt never mixes into the next. `recheck` N reads
    attempt N's events and memories again without sending (after a read failed: Mem0 answered 429)."""
    if not SLUG.fullmatch(slug) or not model:
        raise PermanentError("give --slug (lower-case letters and digits) and --model, the model the org's BYOK uses")
    folder = root / slug
    folder.mkdir(parents=True, exist_ok=True)
    tried = [r for r in spend_rows(root, "") if r["slug"] == slug and r["step"] == "smoke"]
    attempt = max(len(list(folder.glob("smoke-*.json"))), len(tried)) + 1
    user = user or f"{COST_USER_PREFIX}{slug}-smoke{attempt}"
    if not user.startswith(COST_USER_PREFIX) or user in {r["user"] for r in spend_rows(root, "")}:
        raise PermanentError(f"{user}: a cost user starts with {COST_USER_PREFIX} and is never used twice")
    units = cost_sample(r3.units(archive.load(dataset)))[:SMOKE_UNITS]
    build = mem0_.Mem0Build(dataset, folder, user, infer=True, units_of=r3.units, account=MEM0_ACCOUNT)
    refused: dict[str, str] = {}
    spent: float | None = None
    if recheck:
        # Read again what an earlier attempt sent (its events and memories), sending nothing and paying nothing.
        attempt, user = recheck, f"{COST_USER_PREFIX}{slug}-smoke{recheck}"
        sent_at = spend_rows(root, user)
        if not sent_at:
            raise PermanentError(f"{user} has no run in {root / SPEND_LOG}: nothing to recheck")
        paid = sent_at[-1].get("provider_usd")
        spent = float(paid) if paid else None
        ids = {u["id"] for u in units}
        own = store is None
        store = store or build.store()
        try:
            events = {r: e for r, e in slow(lambda: add_events(store, user, sent_at[0]["at"])).items() if r in ids}
            memories = memories_of(store, user)
        finally:
            if own:
                store.close()
    else:
        own = store is None
        store = store or build.store()
        started = spend_start(root, slug)
        outcome = "stopped"
        before = usage_before(root, user, usage, usage_poll)
        logger.info("Mem0 smoke test: {} adds as {} with {}", len(units), user, model)
        try:
            _, refused, events, _ = send_and_wait(build, store, units, poll)
            outcome = "sent"
            memories = memories_of(store, user)
        finally:
            if outcome == "sent":
                spent = settled_usage(usage, usage_poll) - before
            spend_end(root, slug, "smoke", user, started, outcome, spent)
            if own:
                store.close()
    checked = extraction_check(units, refused, events, memories, model) | {
        "user": user,
        "model": model,
        "provider_usd": spent,
    }
    text = json.dumps(checked, ensure_ascii=False, indent=1)
    (folder / f"smoke-{attempt}.json").write_text(text)
    (folder / "smoke.json").write_text(text)
    if not checked["ok"]:
        raise PermanentError(f"Mem0 smoke test failed ({folder / 'smoke.json'}): {checked['problems']}")
    return checked


def cost_estimate(root: Path, slug: str, usd: float, sizes: dict[str, Path]) -> dict[str, Any]:
    """One model's provider cost scaled to each size, by characters sent and by adds; the larger of the two is the
    estimate (a long add costs more to extract). `usd` is the 20 adds' total from the provider; 0 sums the
    provider_usd column the owner filled."""
    folder = root / slug
    rows = list(csv.DictReader((folder / "cost.csv").read_text().splitlines()))
    done = [r for r in rows if r["status"] == "succeeded"]
    if not done:
        raise PermanentError(f"no {slug} pilot add succeeded: there is nothing to scale")
    if not usd:
        if any(not r["provider_usd"] for r in rows if r["status"] in ("succeeded", "failed")):
            raise PermanentError(f"give --usd or fill provider_usd for every processed add in {folder / 'cost.csv'}")
        usd = sum(float(r["provider_usd"] or 0) for r in rows)
    chars = sum(int(r["chars"]) for r in rows if r["status"] in ("succeeded", "failed"))
    adds = sum(r["status"] in ("succeeded", "failed") for r in rows)
    model = json.loads((folder / "pilot.json").read_text())["model"]
    out: dict[str, Any] = {
        "model": model,
        "pilot_usd": usd,
        "pilot_adds": adds,
        "success_rate": round(len(done) / len(rows), 3),
        "usd_per_add": round(usd / adds, 5),
        "pilot_chars": chars,
    }
    tokens = {k: [int(r[k]) for r in done if r[k]] for k in TOKEN_KEYS}
    out["tokens_per_add"] = {k: round(sum(v) / len(v)) if v else None for k, v in tokens.items()}
    latencies = sorted(float(r["latency_s"]) for r in done if r["latency_s"])
    if latencies:
        out["latency_s"] = {"median": latencies[len(latencies) // 2], "max": latencies[-1]}
    for size, dataset in sizes.items():
        found = r3.units(archive.load(dataset))
        by_chars = usd / chars * sum(map(add_chars, found))
        by_adds = usd / adds * len(found)
        out[size] = {
            "adds": len(found),
            "usd_by_chars": round(by_chars, 2),
            "usd_by_adds": round(by_adds, 2),
            "usd": round(max(by_chars, by_adds), 2),
            "hours_at_median_latency_5_parallel": round(len(found) * latencies[len(latencies) // 2] / 5 / 3600, 1)
            if latencies
            else None,
        }
    (folder / "estimate.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def cost_choice(root: Path, amendments: str, approved_10x: str = "") -> dict[str, Any]:
    """The model cheaper per add among the priced pilots. Its 1x build may run when the 1x estimate is at or under
    COST_LIMIT_USD and the round config holds an amendment naming it ("Mem0 with <model>"); 10x only with the
    owner's approval written in (who and when)."""
    priced = {p.parent.name: json.loads(p.read_text()) for p in sorted(root.glob("*/estimate.json"))}
    if not priced:
        raise PermanentError(f"no priced Mem0 cost pilot under {root}: run mem0-cost-estimate first")
    slug = min(priced, key=lambda s: priced[s]["usd_per_add"])
    best = priced[slug]
    usd_1x = (best.get("1x") or {}).get("usd")
    named = f"Mem0 with {best['model']}" in amendments
    if usd_1x is None or usd_1x > COST_LIMIT_USD:
        decision_1x = f"ask the owner: 1x estimate {usd_1x} USD is over {COST_LIMIT_USD}"
    elif not named:
        decision_1x = f"write the amendment first: 'Mem0 with {best['model']}' in configs/rounds/memory-r3.yml"
    else:
        decision_1x = "go"
    out = {
        "models": {s: {k: e.get(k) for k in ("model", "usd_per_add", "success_rate")} for s, e in priced.items()},
        "chosen": slug,
        "model": best["model"],
        "user_note": f"the store's own user (mem0_user), never {COST_USER_PREFIX}{slug}",
        "decision_1x": decision_1x,
        "decision_10x": "go" if approved_10x else "ask the owner",
        "approved_10x": approved_10x,
        "limit_1x_usd": COST_LIMIT_USD,
    }
    (root / "choice.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def cost_gate(root: Path, size: str) -> None:
    """A full extraction build only after the cost pilots chose a model and cleared that size."""
    path = root / "choice.json"
    if not path.exists():
        raise PermanentError(f"no Mem0 cost choice at {path}: run mem0-cost, mem0-cost-estimate and mem0-cost-choose")
    found = json.loads(path.read_text())
    if found.get(f"decision_{size}") != "go":
        raise PermanentError(f"Mem0 cost pilot: {size} is '{found.get(f'decision_{size}')}' ({path})")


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

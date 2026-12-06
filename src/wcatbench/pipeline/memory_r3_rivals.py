"""memory-r3 rivals, through round 2's code with v3's units and English text: Mem0 hosted (default and raw),
OpenViking local (with a timed pilot build that decides whether the row runs), Memory Bank beside its sources.

Hindsight, Graphiti and Zep keep their round-2 paths (memory_r2_hindsight, _graphiti, _zep) for after the first
publication; nothing here configures them.
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import json
import os
import random
import re
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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


SPEND_START = "spend-start.json"


class SpendGuard:
    """The paid build's brake (review FIND-4). The build sends a batch only after the one before it is processed, so
    the key's spend read before a batch is real: committed = that spend since the build's start plus the pilot's $
    per character for any add still unprocessed; the batch goes only if committed plus its own estimate stays at or
    under the cap. The start is written once into the store folder, so a resumed build keeps counting from it. Every
    check is a row in SPEND_GUARD_LOG."""

    def __init__(
        self,
        cap: float,
        usd_per_char: float,
        folder: Path,
        read: Callable[[], float] | None = None,
        poll: float | None = None,
    ) -> None:
        self.cap, self.usd_per_char = cap, usd_per_char
        self.log = folder / SPEND_GUARD_LOG
        self.read = read or openrouter_usage
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / SPEND_START
        if path.exists():
            self.start = float(json.loads(path.read_text())["usage"])
        else:
            self.start = settled_usage(self.read, poll)
            path.write_text(json.dumps({"usage": self.start, "at": datetime.now(UTC).isoformat()}))
        self.spent = 0.0

    def check(self, batch: list[dict[str, Any]], sent_chars: int = 0) -> None:
        """`sent_chars`: every add accepted so far (status.csv, retries counted). OpenRouter books a call's cost
        some time after it, so the estimate for them is the floor while the read lags."""
        self.spent = self.read() - self.start
        pending = sent_chars * self.usd_per_char
        committed = max(self.spent, pending)
        nxt = sum(add_chars(u) for u in batch) * self.usd_per_char
        go = committed + nxt <= self.cap
        new = not self.log.exists()
        with self.log.open("a", newline="") as handle:
            writer = csv.writer(handle)
            if new:
                writer.writerow(["time", "spent_usd", "estimate_sent_usd", "next_batch_usd", "cap_usd", "go"])
            row = [f"{self.spent:.4f}", f"{pending:.4f}", f"{nxt:.4f}", self.cap, go]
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


# The round-3 store (AM-2): the owner's new org and its default project, which the key must open (review FIND-6).
MEM0_ORG = "org_9E15I518PlGgp5o5bKcC2ZNQQajnJq1Vo9ltSql6"
MEM0_PROJECT = "proj_Q9UTUgWILzOEI4vy0sNfNt1nPIMGwEzEUWj1xTWc"
# The final corpus a paid build may read: the rewrite's export, frozen by its READY.json.
FINAL_DATA = Path(os.environ.get("WCATBENCH_R3_FINAL_DATA", str(r3.ROOT / "data" / "v3-rw")))


def corpus_target(dataset: Path, size: str) -> dict[str, str]:
    """The final corpus a full round-3 build may read, with the digest its READY file froze."""
    corpus = (dataset / "corpus.jsonl").resolve()
    final = (FINAL_DATA / "corpus" / size / "corpus.jsonl").resolve()
    if corpus != final:
        raise PermanentError(f"the build reads {corpus}, not the final corpus {final}")
    # The export's READY.json sits at its root (data/v3-rw/READY.json) and keys md5s by path from there.
    ready = FINAL_DATA / "READY.json"
    if not ready.exists():
        raise PermanentError(f"{ready} is missing: the final corpus is not frozen")
    data = corpus.read_bytes()
    md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
    frozen = (json.loads(ready.read_text()).get("md5") or {}).get(f"corpus/{size}/corpus.jsonl")
    if md5 != frozen:
        raise PermanentError(f"{corpus} has md5 {md5}, READY.json froze {frozen}")
    return {"corpus": str(corpus), "md5": md5, "sha256": hashlib.sha256(data).hexdigest()}


def mem0_target(dataset: Path, size: str, ping: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """What a paid build must be built from and into, or an error: the final corpus and the round's project."""
    target = corpus_target(dataset, size)
    found = ping()
    where = {"org_id": found.get("org_id"), "project_id": found.get("project_id")}
    if where != {"org_id": MEM0_ORG, "project_id": MEM0_PROJECT}:
        raise PermanentError(f"the Mem0 key opens {where}, not org {MEM0_ORG} project {MEM0_PROJECT}")
    return target | where


def full_build_target(dataset: Path, size: str, small: bool = False, pilot: bool = False) -> dict[str, str] | None:
    """Reject a non-final corpus for every full build. Small and pilot loads remain inspection-only."""
    return None if small or pilot else corpus_target(dataset, size)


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


# Mem0 processes one account's adds one after another, about 7 s each (pilot, review FIND-3): a 1x build takes
# hours. The feed is read every MEM0_POLL seconds and progress logged every MEM0_LOG_EVERY. The pilot's events confirm
# the queue: each add finished one latency after the one before. A wider batch then saves only the idle time after a
# batch's last add, up to one poll per batch, so the full build shortens the poll too (WCATBENCH_R3_MEM0_POLL).
MEM0_POLL = float(os.environ.get("WCATBENCH_R3_MEM0_POLL", "300"))
MEM0_LOG_EVERY = 600.0
MEM0_ABSENT_GRACE = 1800.0
# A batch's events are read back to its send time less this, for a clock difference with Mem0's.
MEM0_CLOCK_SLACK = timedelta(minutes=10)
# A failed add is sent again this many times; failures past MEM0_FAIL_SHARE, or any on a key, credit or quota
# (round 2's LIMIT_FAILURE), stop the build.
MEM0_RETRIES = 2
MEM0_FAIL_SHARE = 0.02
OWNER = "owner.json"
FINAL = ("done", "failed")


class R3Mem0Build(mem0_.Mem0Build):
    """The round-3 build (review FIND-3 to FIND-6, FIND-10). In batches of SPEND_STEP: the brake, the batch, then a
    wait until every add of it is SUCCEEDED or FAILED, with no deadline. What is sent comes from Mem0's event feed,
    never from status.csv alone: a resume sends only the units the feed does not show (a crash mid-batch never
    sends an accepted add twice). Failed adds go again up to MEM0_RETRIES times. build.json says `complete` only
    when no add is pending; SG-store and sessions refuse anything else (stores_.mem0_finished)."""

    guard: SpendGuard | None = None
    target: dict[str, Any] | None = None
    poll: float = MEM0_POLL

    def states(self, store: Mem0Store, ids: set[str], since: datetime | None = None) -> dict[str, str]:
        """From the event feed, newest first. `since` stops the walk at a batch's own send time: a full walk of a 1x
        build is about 35 pages, twice, and whether feed reads count as retrievals is not known (review FIND-8)."""
        full = store.started
        if since is not None and full is not None:
            store.started = max(full, since)
        try:
            held = slow(store.held)
        finally:
            store.started = full
        return {i: held[i].value if i in held else "absent" for i in ids}

    def settle(
        self, store: Mem0Store, ids: set[str], wait: int | None = None, since: datetime | None = None
    ) -> dict[str, str]:
        """Until every add is done or failed; `wait` only for a bounded check (tests)."""
        deadline = None if wait is None else time.monotonic() + wait
        logged = began = time.monotonic()
        while True:
            states = self.states(store, ids, since)
            pending = [i for i, s in states.items() if s not in FINAL]
            if not pending or (deadline is not None and time.monotonic() > deadline):
                return states
            # An add the feed still does not list after the grace was lost on the way: the retry pass sends it.
            if all(states[i] == "absent" for i in pending) and time.monotonic() - began > MEM0_ABSENT_GRACE:
                return states
            if time.monotonic() - logged >= MEM0_LOG_EVERY:
                logger.info("Mem0 processing: {} of {} still pending", len(pending), len(ids))
                logged = time.monotonic()
            time.sleep(self.poll)

    def owned(self) -> None:
        """status.csv and the guard's start belong to one user and corpus: another one refuses this folder."""
        corpus = (self.dataset / "corpus.jsonl").resolve()
        mine = {"user": self.user, "corpus_sha256": hashlib.sha256(corpus.read_bytes()).hexdigest()}
        path = self.folder / OWNER
        if path.exists() and json.loads(path.read_text()) != mine:
            raise PermanentError(f"{self.folder} belongs to {json.loads(path.read_text())}, not {mine}")
        path.write_text(json.dumps(mine))

    def rows(self) -> list[dict[str, str]]:
        path = self.folder / "status.csv"
        return list(csv.DictReader(path.read_text().splitlines())) if path.exists() else []

    def sent_chars(self, by_id: dict[str, dict[str, Any]]) -> int:
        return sum(add_chars(by_id[r["id"]]) for r in self.rows() if r["status"] == "sent" and r["id"] in by_id)

    def refused(self, batch: list[dict[str, Any]]) -> None:
        """An add Mem0 refuses at once never reaches the event feed (smokes 2 to 6: "needs your own LLM key"): a
        refusal on a key, credit or quota stops the build before the next batch."""
        ids = {u["id"] for u in batch}
        latest = {r["id"]: r for r in self.rows() if r["id"] in ids}
        why = [r["detail"] for r in latest.values() if r["status"] != "sent"]
        # Mem0 answers a plan refusal with HTTP 429 and the reason only in the body, which the client drops.
        if any(mem0_.LIMIT_FAILURE.search(w) or "HTTP 429" in w for w in why):
            raise PermanentError(f"Mem0 refused an add on a key, credit or quota; the build stops: {why[0][:300]}")

    def stop_on_limits(self, store: Mem0Store, failed: set[str], total: int) -> None:
        if not failed:
            return
        why = self.failures(store)
        if any(mem0_.LIMIT_FAILURE.search(w) for w in why):
            raise PermanentError(f"a Mem0 add failed on a key, credit or quota; the build stops: {why[0][:300]}")
        if len(failed) > MEM0_FAIL_SHARE * total:
            raise PermanentError(f"{len(failed)} of {total} Mem0 adds failed; the build stops: {why[:2]}")

    def build(self, pilot_only: bool = False, limit: int = 0) -> dict[str, Any]:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.owned()
        units = self.units_of(archive.load(self.dataset))[: limit or None]
        (self.folder / "units.json").write_text(json.dumps([{k: u[k] for k in ("id", "records")} for u in units]))
        by_id = {u["id"]: u for u in units}
        ids = set(by_id)
        started = time.monotonic()
        store = self.store()
        try:
            states = self.states(store, ids)
            # Adds an earlier run left in flight finish first, so the brake reads their spend. An add status.csv
            # marks sent but the feed does not list yet (a crash right after the POST) is in flight too, until it
            # shows or MEM0_ABSENT_GRACE passes: sending it again would pay for it twice (re-review FIND-2).
            accepted = {i for i, s in self.status().items() if s == "sent"}
            flying = {i for i, s in states.items() if s not in FINAL and (s != "absent" or i in accepted)}
            if flying:
                states |= self.settle(store, flying)
            todo = [u for u in units if states[u["id"]] == "absent"]
            failed = {i for i, s in states.items() if s == "failed"}
            for start in range(0, len(todo), SPEND_STEP):
                batch = todo[start : start + SPEND_STEP]
                if self.guard:
                    self.guard.check(batch, self.sent_chars(by_id))
                since = datetime.now(UTC) - MEM0_CLOCK_SLACK
                self.send(store, batch)
                self.refused(batch)
                done = self.settle(store, {u["id"] for u in batch if self.status().get(u["id"]) == "sent"}, since=since)
                failed |= {i for i, s in done.items() if s == "failed"}
                self.stop_on_limits(store, failed, len(units))
            retried = 0
            for _ in range(MEM0_RETRIES):
                states = self.states(store, ids)
                again = [by_id[i] for i in sorted(ids) if states[i] in ("failed", "absent")]
                if not again:
                    break
                if self.guard:
                    self.guard.check(again, self.sent_chars(by_id))
                retried += len(again)
                since = datetime.now(UTC) - MEM0_CLOCK_SLACK
                self.send(store, again)
                self.refused(again)
                self.settle(store, {u["id"] for u in again if self.status().get(u["id"]) == "sent"}, since=since)
            final = self.states(store, ids)
            counts = {s: sum(v == s for v in final.values()) for s in sorted(set(final.values()))}
            result: dict[str, Any] = {
                "user": self.user,
                "infer": self.infer,
                "units": len(units),
                "states": counts,
                "failed": sorted(i for i, s in final.items() if s != "done"),
                "retried": retried,
                "complete": all(s in FINAL for s in final.values())
                and counts.get("failed", 0) + counts.get("absent", 0) <= MEM0_FAIL_SHARE * len(units),
                "memories": store.describe().get("memories"),
                "target": self.target,
                "batch": SPEND_STEP,
                "poll_s": self.poll,
                "cap_usd": self.guard.cap if self.guard else None,
                "spent_usd": round(self.guard.read() - self.guard.start, 4) if self.guard else None,
                "seconds": round(time.monotonic() - started),
            }
        finally:
            store.close()
        (self.folder / "build.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        if not result["complete"]:
            raise PermanentError(f"the Mem0 build did not finish: {counts} ({self.folder / 'build.json'})")
        return result


def prepare_paid_build(build: R3Mem0Build, size: str, root: Path) -> None:
    """Before an extraction build's first add, in this order: the cost choice cleared the size, the corpus is the
    final one and the key opens the round's project, the projection on this corpus is under the cap; then the brake
    with its start kept in the store folder."""
    cost_gate(root, size)

    def ping() -> dict[str, Any]:
        store = build.store()
        try:
            found: dict[str, Any] = store.api.request("GET", "/v1/ping/")
            return found
        finally:
            store.close()

    mem0_cli_version()
    build.target = mem0_target(build.dataset, size, ping)
    units = build.units_of(archive.load(build.dataset))
    per_char = build_preflight(root, build.dataset, units)
    headroom(sum(add_chars(u) for u in units) * per_char, build.folder)
    build.guard = SpendGuard(COST_LIMIT_USD, per_char, build.folder)


# The OpenRouter key must have this much more than the projection left under its own limit.
HEADROOM = 1.2


def headroom(projected: float, folder: Path, key: Callable[[], dict[str, Any]] | None = None) -> dict[str, Any]:
    """The key's limit and spend before a paid build, kept in quota-snapshot.json; an error when what is left under
    the key's limit does not cover the projection plus 20%. The account's own credit balance needs a management
    key, which the harness does not hold: the owner reads it on openrouter.ai."""
    data = (key or openrouter_key)()
    left = data.get("limit_remaining")
    snapshot = {
        "at": datetime.now(UTC).isoformat(),
        "projected_usd": round(projected, 2),
        "needed_usd": round(projected * HEADROOM, 2),
        "key_limit_usd": data.get("limit"),
        "key_limit_remaining_usd": left,
        "key_usage_usd": data.get("usage"),
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "quota-snapshot.json").write_text(json.dumps(snapshot, indent=1))
    if left is not None and float(left) < projected * HEADROOM:
        raise PermanentError(
            f"the OpenRouter key has {float(left):.2f} USD left under its limit, the build needs "
            f"{projected * HEADROOM:.2f} (projection plus 20%): top up or raise the key's limit"
        )
    return snapshot


def openrouter_key() -> dict[str, Any]:
    """The bench key's own record (`/api/v1/key`): limit, limit_remaining, usage. Numbers only are kept."""
    import httpx

    key = service_key("openrouter", OPENROUTER_ACCOUNT)
    reply = httpx.get(OPENROUTER_KEY_URL, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    if reply.status_code != 200:
        raise PermanentError(f"OpenRouter key record: HTTP {reply.status_code}")
    data: dict[str, Any] = reply.json()["data"]
    return {k: data.get(k) for k in ("limit", "limit_remaining", "usage")}


# A small load (bench-preflight step 4): one unit of every kind first, then more in turn up to this many.
SMALL_UNITS = 15
SMALL_SUFFIX = "-small"


def small_units(
    units: list[dict[str, Any]], n: int = SMALL_UNITS, prefer: set[str] | None = None
) -> list[dict[str, Any]]:
    """Pick broadly across kinds, bringing units with dev-key evidence forward within each kind."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for unit in units:
        by_kind.setdefault(str(unit["metadata"]["kind"]), []).append(unit)
    preferred = prefer or set()
    for kind, grouped in by_kind.items():
        by_kind[kind] = sorted(grouped, key=lambda unit: not bool(preferred & set(unit["records"])))
    picked: list[dict[str, Any]] = []
    depth = 0
    while len(picked) < n and any(len(v) > depth for v in by_kind.values()):
        picked += [v[depth] for _, v in sorted(by_kind.items()) if len(v) > depth][: n - len(picked)]
        depth += 1
    order = {u["id"]: n for n, u in enumerate(units)}
    return sorted(picked, key=lambda u: order[u["id"]])


def mem0_build(dataset: Path, folder: Path, row: str, small: bool = False) -> R3Mem0Build:
    """`small`: the small load under its own user (`…-small`), so a problem found in it never reaches the store."""
    units_of = r3.units
    if small:
        size = (dataset / "corpus.jsonl").resolve().parent.name
        if folder.is_relative_to(r3.STORES):
            r3.small_slice(dataset, size)

            def units_of(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return r3.units_from_small_slice(dataset, size, records)

        else:

            def units_of(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return small_units(r3.units(records))

    return R3Mem0Build(
        dataset,
        folder,
        mem0_user(dataset, row) + (SMALL_SUFFIX if small else ""),
        infer=row == "mem0-default",
        units_of=units_of,
        account=MEM0_ACCOUNT,
    )


def small_inspection(build: R3Mem0Build) -> Path:
    """The bundle a fresh agent inspects after the small load: per unit its exact upload, the memories Mem0 made
    from it, its record ids and kind; the build record and spend. One memory list, read once (mem0_export)."""
    built = stores_.mem0_finished(build.folder, build.user)
    memories = stores_.mem0_export(build.folder, build.user, build.account)
    by_unit: dict[str, list[str]] = {}
    for memory in memories:
        by_unit.setdefault(str((memory.get("metadata") or {}).get("rid") or ""), []).append(str(memory.get("memory")))
    units = [
        {
            "id": u["id"],
            "kind": u["metadata"]["kind"],
            "records": u["records"],
            "upload": [m["content"] for m in u["messages"]],
            "memories": by_unit.get(u["id"], []),
        }
        for u in build.units_of(archive.load(build.dataset))
    ]
    path = build.folder / "inspection.json"
    size = (build.dataset / "corpus.jsonl").resolve().parent.name
    provenance = (
        r3.slice_provenance(build.dataset, size, build.folder / "native") if (build.folder / "native").exists() else {}
    )
    path.write_text(json.dumps({"build": built | provenance, "units": units}, ensure_ascii=False, indent=1))
    return path


# mem0-cli 0.2.13 (PyPI; the pinned skill's mem0_tested_versions), reinstalled outside /var/tmp after round 2's copy
# there was removed (review FIND-7).
MEM0_CLI_VERSION = "0.2.13"
MEM0_CLI = Path(os.environ.get("WCATBENCH_R3_MEM0_CLI", str(r3.ROOT / "tools" / "r3" / "mem0-cli" / "bin" / "mem0")))


def pin_filter(user: str) -> Callable[[str, list[str]], list[str]]:
    """`--filter` is allowed (coordinator, 2026-12-05: Mem0 at its best, like the other rows), with the user pinned:
    mem0-cli sends a filter holding AND or OR as it is, without merging MEM0_USER_ID in (the skill's command
    reference), so every filter goes out as {"AND": [{"user_id": <the store's user>}, <the agent's filter>]}."""

    def rewrite(verb: str, argv: list[str]) -> list[str]:
        out, n = [], 0
        while n < len(argv):
            word = argv[n]
            if word == "--filter" or word.startswith("--filter="):
                if "=" in word:
                    raw = word.split("=", 1)[1]
                elif n + 1 < len(argv):
                    raw, n = argv[n + 1], n + 1
                else:
                    raise ValueError("--filter needs a JSON object")
                try:
                    given = json.loads(raw)
                except json.JSONDecodeError as error:
                    raise ValueError(f"--filter is not JSON: {error}") from error
                if not isinstance(given, dict):
                    raise ValueError("--filter must be a JSON object")
                out += ["--filter", json.dumps({"AND": [{"user_id": user}, given]})]
            else:
                out.append(word)
            n += 1
        return out

    return rewrite


def mem0_cli_version(cli: Path | None = None) -> str:
    """The installed mem0-cli's version, or an error when it is missing or not the pinned one (re-review FIND-1).
    Runs `--version` locally in a throwaway HOME with telemetry off."""
    cli = cli or MEM0_CLI
    if not cli.exists():
        raise PermanentError(f"mem0-cli is not installed at {cli}")
    with tempfile.TemporaryDirectory(prefix="wcat-mem0-version-") as home:
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "MEM0_TELEMETRY": "false", "NO_COLOR": "1"}
        done = subprocess.run(  # noqa: S603  # nosec B603
            [str(cli), "--version"], env=env, capture_output=True, text=True, timeout=60, check=False
        )
    found = re.search(r"\d+\.\d+\.\d+", done.stdout + done.stderr)
    if not found or found.group() != MEM0_CLI_VERSION:
        raise PermanentError(
            f"mem0-cli at {cli} reports {found.group() if found else 'no version'}, pinned {MEM0_CLI_VERSION}"
        )
    return found.group()


def mem0_relay(dataset: Path, row: str, folder: Path | None = None) -> Tool:
    """The agent's `mem0` for a finished store: round 2's relay on the reinstalled CLI, `--filter` allowed and
    pinned to the store's user."""
    user = mem0_user(dataset, row)
    if folder is not None:
        stores_.mem0_finished(folder, user)
    mem0_cli_version()
    tool = mem0_.relay_tool(user, MEM0_ACCOUNT)
    return dataclasses.replace(
        tool, argv=(str(MEM0_CLI),), forbidden=tool.forbidden - {"--filter"}, rewrite=pin_filter(user)
    )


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
# The owner raises it for a resume (WCATBENCH_R3_MEM0_CAP=70 ...); the brake keeps counting from the first start.
COST_LIMIT_USD = float(os.environ.get("WCATBENCH_R3_MEM0_CAP", "55.0"))
# The build reads the key's spend before every SPEND_STEP adds and stops before the cap would be crossed.
# Adds per batch; the build waits for a batch to finish before the next, so a wider batch is faster and the brake
# can overshoot by one batch's cost (coordinator, 2026-12-05: up to about $5 accepted). Named, logged in build.json.
SPEND_STEP = int(os.environ.get("WCATBENCH_R3_MEM0_BATCH", "100"))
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
    """SG-store's coverage as it runs on an extraction store (per evidence unit, stores_.unit_coverage), limited to
    the keys whose evidence the sampled adds carried. Also the store-wide match, for comparison."""
    records = {r for u in units for r in u["records"]}
    loaded = archive.load(dataset)
    corpus = {str(r["id"]): r for r in loaded}
    mine = {q: s for q, s in stores_.widened(plan).items() if set(s.get("evidence") or []) & records}
    rendered = {rid: setup_.normalise(stores_.readable(r)) for rid, r in corpus.items()}
    found = setup_.needles(mine, rendered)
    by_unit: dict[str, list[str]] = {}
    for memory in memories:
        by_unit.setdefault(str((memory.get("metadata") or {}).get("rid") or ""), []).append(
            str(memory.get("memory") or "")
        )
    rows = stores_.unit_coverage(found, mine, rendered, stores_.unit_ids(loaded), by_unit)
    wide = setup_.coverage(found, setup_.Exported([str(m.get("memory") or "") for m in memories], "memories"))
    checkable = [r for r in rows if r["checkable"]]
    return {
        "keys": len(rows),
        "checkable": len(checkable),
        "stored": sum(r["hit"] for r in checkable),
        "missed": sorted(r["id"] for r in checkable if not r["hit"]),
        "stored_store_wide": sum(r["hit"] for r in wide if r["checkable"]),
    }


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
    # Beside the round's other stores; round 2's /var/tmp/wcat-r2-rivals is gone (2026-12-05).
    return r3.STORES / size / "openviking-b"


def openviking_pilot(dataset: Path, size: str, units: int = OPENVIKING_PILOT_UNITS) -> dict[str, Any]:
    """Build the first `units` units into a store of their own, timed, and extrapolate to the whole size."""
    root = openviking_root(f"pilot-{size}")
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


def openviking_build(dataset: Path, size: str) -> dict[str, Any]:
    """Build the full OpenViking store only from the frozen corpus and retain its local configuration."""
    corpus = corpus_target(dataset, size)
    root = openviking_root(size)
    # Only the owner places the sign-in (bin/openviking-signin); without it the server would import ~/.codex itself.
    viking.check_auth_copies(root)
    if not viking.paths(root)["auth"].exists():
        raise PermanentError(f"no sign-in at {viking.paths(root)['auth']}: the owner places it first")
    try:
        built = viking.build(dataset, root, 0, r3.units)
    finally:
        viking.stop(root)
    built |= {
        "corpus": corpus,
        "settings": {"ov": str(viking.OV), "embedding": viking.EMBEDDING, "vlm": viking.VLM},
    }
    if built["exit"] != 0:
        # A refused add (a stopped build's lock, 2026-12-05) must not leave a build.json that reads as a store.
        (root / "build.json").unlink(missing_ok=True)
        (root / "build-failed.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
        raise PermanentError(f"OpenViking add exited {built['exit']}: see {root / 'add.log'}")
    (root / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
    return built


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
    corpus = corpus_target(round_.dataset, round_.size)
    built = bank_.build(round_.dataset, store, round_.ceiling_root(), bank_prompt(round_.dataset))
    built |= {
        "corpus": corpus,
        "settings": {
            "memory_bank_commit": memory_bank.COMMIT,
            "prompt_sha256": hashlib.sha256(bank_prompt(round_.dataset).encode()).hexdigest(),
        },
    }
    (store / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
    return built


def shared_small_native(round_: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Path, list[Any]]:
    """Every small store reads the one sliced export in wcat-b-small/native: a re-export draws new MIME boundaries,
    so each store's native digest differed for the same slice."""
    units, records, _ = r3.small_slice(round_.dataset, round_.size)
    native = round_.stores / "wcat-b-small" / "native"
    if not native.exists():
        r3.small_native(round_.native, native, {record["id"] for record in records})
    return units, records, native, r3.imports_of(native)


def bank_build_small(round_: Any) -> dict[str, Any]:
    """Curate the representative export in a sibling folder. The round-2 builder keeps its full-build default."""
    units, records, native, entries = shared_small_native(round_)
    provenance = r3.slice_provenance(round_.dataset, round_.size, native)
    ceiling = round_.stores / "memory-bank-src-small" / "raw"
    r3.link_view(native, ceiling)
    store = round_.stores / "memory-bank-src-small"
    built = bank_.build(round_.dataset, store, ceiling, bank_prompt(round_.dataset)) | provenance
    (store / "build.json").write_text(json.dumps(built, ensure_ascii=False, indent=1))
    inspection = r3.small_inspection(store, units, records, built, r3.native_inputs(units, entries))
    from wcatbench.pipeline import memory_r2_stored as stored_

    # The row's gate is SG-store on the bank plus the raw files it reaches (round config memory-bank-src): the bank
    # keeps navigation and leaves facts in raw/ by design, so scoring curated files alone found 1 of 22 values.
    held = stored_.memory_bank(store).items + [r3.file_text(p) for p in ceiling.rglob("*") if p.is_file()]
    # Per record: its raw files, plus the curated files, which name no source record (searched whole).
    curated = stored_.memory_bank(store).items
    by_record = {rid: texts + curated for rid, texts in r3.files_by_record(native, ceiling).items()}
    r3.write_small_audits(
        store, round_.dataset, round_.size, native, records, held, r3.store_check(records, held), by_record
    )
    return {"build": built, "inspection": str(inspection)}

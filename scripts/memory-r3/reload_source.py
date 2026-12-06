"""Reload one source of a built wcat store on a copy, the way a user fixes a bad import: `account remove
--delete-data` for each of the source's profiles, its imports.json entries run again, then embedded until nothing is
left. The store itself is never written: the copy is made with SQLite's backup, models and engines hard-linked.

  uv run python -I scripts/memory-r3/reload_source.py --store <store dir> --native <corrected native dir> \
      --store-native <native dir the store was built from> --kind slack --version 3.10.32 --out <empty folder> \
      [--imports imports-slack.json] [--wrong <ids json>]

It writes <out>/reload.json: seconds per step, rows per table before and after (the source's accounts apart from
everyone else's), chunks without a vector, and for Slack each corpus message's sender as the store links it (right
when the owner's message is outgoing or on the owner's person, and a colleague's is on a person of that name).
<out>/steps.csv has one row per CLI call, flushed as it goes.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.core.errors import PermanentError
from wcatbench.pipeline import memory_r2 as r2
from wcatbench.pipeline import memory_r3 as r3
from wcatbench.pipeline import memory_r3_stores as stores_

DATABASE = Path(".local/share/WireCat/wirecat.db")
HARD_LINKED = ("models", "engines")
STEPS_FIELDS = ["id", "status", "detail", "time"]


def copy_home(store: Path, out: Path) -> Path:
    """The store's HOME without its database, which comes from a backup so a reader never sees a torn copy."""
    source, home = store / "home", out / "home"
    if home.exists():
        raise PermanentError(f"{home} exists: give an empty --out")
    wirecat = DATABASE.parent

    def skip(folder: str, names: list[str]) -> set[str]:
        if Path(folder) == source / wirecat:
            return {n for n in names if n.startswith(DATABASE.name) or n in HARD_LINKED}
        return set()

    shutil.copytree(source, home, symlinks=True, ignore=skip)
    for name in HARD_LINKED:
        if (source / wirecat / name).exists():
            shutil.copytree(source / wirecat / name, home / wirecat / name, copy_function=os.link)
    with (
        closing(sqlite3.connect(f"file:{source / DATABASE}?mode=ro", uri=True)) as old,
        closing(sqlite3.connect(home / DATABASE)) as new,
    ):
        old.backup(new)
    return home


def source_entries(native: Path, imports: str, kind: str) -> list[dict[str, Any]]:
    entries = json.loads((native / imports).read_text())
    accounts = {e["account"] for e in entries if e.get("kind") == kind}
    if not accounts:
        raise PermanentError(f"{imports} has no {kind} entry")
    return [e for e in entries if e.get("account") in accounts and e.get("command")]


def tables_with_account(db: sqlite3.Connection) -> list[str]:
    names = [
        str(n)
        for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND sql NOT LIKE 'CREATE VIRTUAL%'")
    ]
    return [t for t in names if any(c[1] == "account_id" for c in db.execute(f'PRAGMA table_info("{t}")'))]


def counts(database: Path, provider: str) -> dict[str, Any]:
    """Rows per table, split into the source's accounts (by provider) and everyone else's; tables without an account
    are counted whole. Chunks per kind and those with no vector, for the other accounts only."""
    theirs = "SELECT id FROM accounts WHERE provider = ?"
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:

        def count(sql: str, *params: str) -> int:
            return int(db.execute(sql, params).fetchone()[0])

        # Table names come from the store's own sqlite_master, never from input.
        split = {
            t: {
                "source": count(f'SELECT count(*) FROM "{t}" WHERE account_id IN ({theirs})', provider),  # noqa: S608  # nosec B608
                "others": count(
                    f'SELECT count(*) FROM "{t}" WHERE account_id IS NULL OR account_id NOT IN ({theirs})',  # noqa: S608  # nosec B608
                    provider,
                ),
            }
            for t in tables_with_account(db)
        }
        whole = {
            t: count(f'SELECT count(*) FROM "{t}"')  # noqa: S608  # nosec B608
            for t in ("persons", "identities", "identity_links", "embeddings")
        }
        chunks = {
            str(kind): {"chunks": n, "without_vector": missing}
            for kind, n, missing in db.execute(
                "SELECT chunkable_type, count(*), sum(NOT EXISTS (SELECT 1 FROM embeddings v "
                "WHERE v.content_hash = k.content_hash)) FROM chunks k "
                "WHERE k.account_id IS NULL OR k.account_id NOT IN (SELECT id FROM accounts WHERE provider = ?) "
                "GROUP BY 1",
                (provider,),
            )
        }
    return {"by_account": split, "whole": whole, "other_chunks": chunks}


def unchanged(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What changed outside the source: rows of other accounts per table, and other accounts' chunks per kind. A
    person's card chunk has no account and changes with the people the source brings, so it is reported with the
    people (`whole`), and the chunks table is compared per kind instead."""
    rows = {
        t: [before["by_account"][t]["others"], after["by_account"].get(t, {}).get("others")]
        for t in before["by_account"]
        if t != "chunks" and before["by_account"][t]["others"] != after["by_account"].get(t, {}).get("others")
    }
    chunks = {
        k: [before["other_chunks"].get(k), after["other_chunks"].get(k)]
        for k in set(before["other_chunks"]) | set(after["other_chunks"])
        if k != "person" and before["other_chunks"].get(k) != after["other_chunks"].get(k)
    }
    return {"same": not rows and not chunks, "other_rows_changed": rows, "other_chunks_changed": chunks}


def slack_senders(database: Path, corpus: Path, wrong: set[str]) -> dict[str, Any]:
    """Each corpus Slack message matched by ts@channel to its stored row: right when an owner message is outgoing or
    on the owner's person, and a colleague's is incoming on a person (or, unnamed, an identity) of the author's name."""
    records = [r for r in map(json.loads, corpus.open()) if str(r.get("sub", "")).startswith("slack")]
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
        owner = {
            str(n) for (n,) in db.execute("SELECT name FROM accounts WHERE provider = 'slack' AND name IS NOT NULL")
        }
        stored = {
            f"{ts}@{chat}": (outgoing, is_owner, name)
            for ts, chat, outgoing, is_owner, name in db.execute(
                "SELECT m.external_id, c.external_id, m.outgoing, p.owner, coalesce(p.name, i.name) "
                "FROM messages m JOIN chats c ON c.id = m.chat_id JOIN accounts a ON a.id = m.account_id "
                "LEFT JOIN identities i ON i.id = m.sender_identity_id "
                "LEFT JOIN identity_links l ON l.identity_id = i.id LEFT JOIN persons p ON p.id = l.person_id "
                "WHERE a.provider = 'slack'"
            )
        }
    tally: Counter[str] = Counter()
    for r in records:
        native = r["metadata"]["native"]
        row = stored.get(f"{native['ts']}@{native['channel_id']}")
        if row is None:
            verdict = "missing"
        else:
            outgoing, is_owner, name = row
            if r["author"] in owner:
                verdict = "right" if outgoing == 1 or is_owner == 1 else "wrong"
            else:
                verdict = "right" if outgoing != 1 and is_owner != 1 and name == r["author"] else "wrong"
        tally[f"all {verdict}"] += 1
        if r["id"] in wrong:
            tally[f"audit {verdict}"] += 1
    return {"messages": len(records), "audit_ids": len(wrong), **dict(sorted(tally.items()))}


class Steps:
    """steps.csv, one row per CLI call, flushed after each."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file = path.open("a", newline="")
        self.writer = csv.DictWriter(self.file, STEPS_FIELDS)
        if path.stat().st_size == 0:
            self.writer.writeheader()
        print(f"steps: {path}", flush=True)

    def add(self, step: str, code: int, seconds: float, reply: dict[str, Any]) -> None:
        detail = {"exit": code, "seconds": seconds, "error": str(reply.get("error") or "")[:300]}
        row = {
            "id": step,
            "status": "done" if code == 0 else "failed",
            "detail": json.dumps(detail),
            "time": datetime.now(UTC).isoformat(),
        }
        self.writer.writerow(row)
        self.file.flush()
        print(f"{step}: exit {code}, {seconds} s", flush=True)
        if code:
            raise PermanentError(f"{step} exited {code}: {json.dumps(reply)[:400]}")


def embed_messages(
    build: stores_.R3WcatBuild, native: Path, profiles: list[tuple[str, str]], steps: Steps
) -> list[dict[str, Any]]:
    """`conversations rebuild` embeds a share of the messages per run and says how many are left (cli-core 3.15:
    872 of 1,823 in one 250 s run); `R3WcatBuild.embed` runs it once, so it runs here until none is left."""
    done = []
    for cli, profile in profiles:
        for run in range(1, stores_.EMBED_RUNS + 1):
            code, reply, took = build.run(native, [cli, profile, "conversations", "rebuild"])
            left = stores_.item_of(reply).get("messages", {}).get("left", 0)
            steps.add(f"{cli} {profile} conversations rebuild {run} (messages left {left})", code, took, reply)
            if not left:
                done.append({"step": f"{cli} {profile} conversations rebuild", "runs": run})
                break
        else:
            raise PermanentError(f"{cli} {profile}: messages still left after {stores_.EMBED_RUNS} rebuilds")
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--store", type=Path, required=True, help="a built store folder (home/, built.json)")
    parser.add_argument("--native", type=Path, required=True, help="the native folder whose files are imported again")
    parser.add_argument("--imports", default="imports.json", help="the imports file in --native")
    parser.add_argument(
        "--store-native", type=Path, required=True, help="the native folder the store was built from, for wcat sync"
    )
    parser.add_argument("--kind", required=True, help="the imports.json kind of the source, e.g. slack")
    parser.add_argument("--version", required=True, help="tools/wcat-<version> and its relocated wrappers")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, help="corpus.jsonl; default: the one the store's built.json names")
    parser.add_argument("--wrong", type=Path, help="a json of record ids reported wrong, counted apart")
    args = parser.parse_args()

    built = json.loads((args.store / "built.json").read_text())
    corpus = args.corpus or Path(built["corpus"]["corpus"])
    prefix, bin_ = r3.wcat_tools(args.version)
    entries = source_entries(args.native, args.imports, args.kind)
    profiles = list(dict.fromkeys((str(e["command"][0]), str(e["profile"])) for e in entries if e.get("profile")))
    provider = args.kind
    wrong = set(json.loads(args.wrong.read_text())) if args.wrong else set()

    args.out.mkdir(parents=True, exist_ok=True)
    seconds: dict[str, float] = {}
    started = time.perf_counter()
    home = copy_home(args.store, args.out)
    seconds["copy"] = round(time.perf_counter() - started, 1)
    database = home / DATABASE
    before = counts(database, provider)
    senders_before = slack_senders(database, corpus, wrong) if provider == "slack" else None

    build = stores_.R3WcatBuild(args.out, prefix, bin_, r2.NODE)
    steps = Steps(args.out / "steps.csv")
    reload_started = time.perf_counter()
    for cli, profile in profiles:
        code, reply, took = build.run(args.native, [cli, profile, "account", "remove", "--delete-data", "--yes"])
        steps.add(f"{cli} {profile} account remove", code, took, reply)
    seconds["remove"] = round(time.perf_counter() - reload_started, 1)
    removed = counts(database, provider)

    mark = time.perf_counter()
    for n, entry in enumerate(entries, 1):
        result = build.entry(args.native, entry)
        steps.add(
            f"import {n}: {entry['kind']} {entry.get('path') or ''}".strip(),
            result["exit"],
            result["seconds"],
            {"error": result.get("error")},
        )
    seconds["import"] = round(time.perf_counter() - mark, 1)
    mark = time.perf_counter()
    # `wcat sync` reads every folder the store holds (notes, documents) where the build left them: the store's own
    # native folder, not the one the source came from again.
    embedded = embed_messages(build, args.store_native, profiles, steps) + build.embed(args.store_native, entries)
    seconds["embed"] = round(time.perf_counter() - mark, 1)
    seconds["reload"] = round(time.perf_counter() - reload_started, 1)

    after = counts(database, provider)
    result = {
        "at": datetime.now(UTC).isoformat(),
        "store": str(args.store),
        "native": str(args.native / args.imports),
        "kind": args.kind,
        "version": args.version,
        "profiles": [f"{cli} {profile}" for cli, profile in profiles],
        "seconds": seconds,
        "embed_steps": embedded,
        "outside_the_source": unchanged(before, after),
        "counts": {"before": before, "after_remove": removed, "after": after},
        "senders": (
            {"before": senders_before, "after": slack_senders(database, corpus, wrong)} if provider == "slack" else None
        ),
    }
    (args.out / "reload.json").write_text(json.dumps(result, indent=1))
    print(json.dumps({k: result[k] for k in ("seconds", "outside_the_source", "senders")}, indent=1))


if __name__ == "__main__":
    main()

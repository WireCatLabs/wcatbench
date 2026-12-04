"""Eight keys per archive that WireCat was never fixed on (owner, NEED-2979 B): uv run --group data python
scripts/memory-r2/pick_unseen.py <data folder, e.g. .../data/1x> <replayed queries .jsonl> [...] [--seed N]

The search and skill fixes of 2026-12-02 (cli-core #3606, wirecat #993) came from misses on the round's 31 keys and
were checked on agents' queries for them. These keys come from the same ledger by the same seeded draw
(pick_keys.py), one per question type, with nothing in common with that work: no event, evidence or trap record of
any of the 31 keys, and no evidence record (burst neighbours included) that a replayed query returned in its top 10
(a trap it returned helps no one answer; counting traps too left 4 keys at 1x). A key may still be about a project or
person a seen key names: excluding those left 2 candidates at 1x. --reject takes ledger events a reviewer turned down
(an answer later records contradict), so a rerun with the same seed draws past them.

Writes a dataset folder `<data>/../unseen/<size>`: a copy of the archive with keys u01..u08 and their questions
(written by Claude from the key alone, as for the 31). The original folder is only read.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

import pick_keys

from wcatbench.datasets.archive_round import llm, questions

QUOTA = dict.fromkeys(
    ("single", "update", "cancel", "lookalike", "nearname", "temporal", "multisource", "unanswerable"), 1
)
# The 31 keys' wording draw scaled to 8 keys; no second wording (the rewordings were the first idea, set aside).
FLAGS = {"no_source": 4, "typo": 3, "two_meaning": 1, "misremembered": 1}
WRITTEN = ("keys.json", "roles.json", "key.json", "manifest.json", "pick-report.json", "questions.json")


def parse_counts(text: str) -> dict[str, int]:
    return {name: int(count) for name, count in (part.split("=") for part in text.split(","))}


def used(folder: Path) -> tuple[set[str], set[str]]:
    """Every event and record a key set in `folder` uses: events, trap events, evidence, traps, non-noise roles."""
    keys = json.loads((folder / "keys.json").read_text())
    roles = json.loads((folder / "roles.json").read_text())
    events = {e for k in keys for e in [*k["events"], *k["trap_events"], k["event"]]}
    records = {r for k in keys for r in [*k["evidence"], *k["traps"]]}
    records |= {rid for rid, role in roles.items() if role["role"] != "noise"}
    return events, records


def seen(source: Path, replays: list[Path], earlier: list[Path]) -> tuple[set[str], set[str], set[str]]:
    events, records = used(source)
    for folder in earlier:
        more_events, more_records = used(folder)
        events |= more_events
        records |= more_records
    state_path = source.parent.parent / "stores" / source.name / "wcat" / "store" / "state.json"
    state = json.loads(state_path.read_text())
    by_ref = {ref: rid for rid, ref in state["keys"].items()}
    # Notes and documents are not in state.json: a search returns them as document:<id> of the store's own table.
    # Only note and document titles, and only unique ones: 135 calls at 10x are all titled «звонок» (review 2).
    named: dict[str, list[str]] = {}
    for line in (source / "corpus.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record["kind"] in ("note", "document"):
            named.setdefault(record["metadata"]["title"], []).append(record["id"])
    titles = {title: ids[0] for title, ids in named.items() if len(ids) == 1}
    db = state_path.parent / "home" / ".local" / "share" / "WireCat" / "wirecat.db"
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
        for doc_id, name in con.execute("select id, file_name from documents"):
            rid = titles.get(name) or titles.get(name.rsplit(".", 1)[0])
            if rid:
                by_ref.setdefault(f"document:{doc_id}", rid)
    returned: set[str] = set()
    for path in replays:
        for line in path.read_text().splitlines():
            row = json.loads(line) if line.strip() else {}
            returned |= {by_ref[ref] for ref in row.get("refs") or [] if ref in by_ref}
    return events, records, returned


def copy(source: Path, name: str) -> Path:
    target = source.parent / name / source.name
    if target.exists():
        raise SystemExit(f"{target} exists: move it aside first")
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("second-answers", "questions*", "*.raw*.txt"))
    world = target.parent / "world"
    if not world.exists():
        world.symlink_to(source.parent / "world")
    return target


def replace(
    picker: pick_keys.Picker,
    picked: list[dict[str, Any]],
    kept: list[dict[str, Any]],
    kid: str,
    events: set[str],
    records: set[str],
    seed: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The same draw gives the written set again (checked), then only the replaced key's type is drawn once more,
    past the rejected event and every event and record of the 7 kept keys."""

    def event(c: dict[str, Any]) -> str:
        return c["evidence"][0] if c["evidence"] else c["traps"][0][0]

    at = next(n for n, k in enumerate(kept) if k["id"] == kid)
    if [event(c) for n, c in enumerate(picked) if n != at] != [k["event"] for n, k in enumerate(kept) if n != at]:
        raise SystemExit("the draw no longer gives the written keys: pass the --seed and --reject they were drawn with")
    others = [c for n, c in enumerate(picked) if n != at]
    ids = {i for c in others for i in [*c["evidence"], *(t for t, _ in c["traps"])]}
    # The drawn key and the one written in its place (a replace run before) both go.
    events |= ids | {event(picked[at]), kept[at]["event"]}
    own = [rid for i in ids for rid in picker.records[i]]
    records |= {*own, *picker.burst_of(own)}
    picker.quota = {picked[at]["type"]: 1}
    picker.rng = pick_keys.random.Random(seed)
    new, report = picker.pick(1.0)
    if not new:
        raise SystemExit(f"no {picked[at]['type']} candidate left for {kid}")
    report["replaced"] = {kid: {"was": event(picked[at]), "now": event(new[0])}}
    return [*picked[:at], new[0], *picked[at + 1 :]], report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("replays", type=Path, nargs="+")
    parser.add_argument("--seed", type=int, default=20261203)
    parser.add_argument("--claude-model", default="sonnet")
    parser.add_argument("--reject", nargs="*", default=[])
    parser.add_argument(
        "--replace",
        default="",
        help="a written key id: draw its type again, keep the other keys and wordings",
    )
    parser.add_argument("--set", default="unseen", help="the dataset folder's name beside the archive (unseen2, ...)")
    parser.add_argument("--prefix", default="u", help="key ids: u01.. for the first set, v01.. for the second")
    parser.add_argument("--quota", default="", help="keys per type, e.g. single=24,unanswerable=2 (default: one each)")
    parser.add_argument("--flags", default="", help="wording flags, e.g. no_source=13,typo=10 (default: for 8 keys)")
    parser.add_argument("--also-seen", type=Path, nargs="*", default=[], help="earlier sets' folders, as seen keys")
    args = parser.parse_args()
    events, records, returned = seen(args.folder, args.replays, args.also_seen)
    events |= set(args.reject)
    target = args.folder.parent / args.set / args.folder.name
    kept = json.loads((target / "keys.json").read_text()) if args.replace else []
    if not args.replace:
        target = copy(args.folder, args.set)
        for name in WRITTEN:
            (target / name).unlink(missing_ok=True)
    quota = parse_counts(args.quota) if args.quota else QUOTA
    flags = parse_counts(args.flags) if args.flags else FLAGS
    picker = pick_keys.Picker(target, args.seed)
    picker.quota = quota
    check, near = picker.check, picker.near_trap

    def fresh_check(cand, used_events, used_records):
        own = [rid for e in cand["evidence"] for rid in picker.records[e]]
        if {*own, *picker.burst_of(own)} & returned:
            return "evidence a replayed query returned"
        return check(cand, used_events | events, used_records | records)

    picker.check = fresh_check
    picker.near_trap = lambda cand, used_events, used_records: near(cand, used_events | events, used_records | records)
    picked, report = picker.pick(1.0)
    if len(picked) < sum(quota.values()):
        # A type with no candidate left gives its place to a single fact; same seed, so the others stay.
        picker.quota = quota | {"single": quota.get("single", 0) + sum(quota.values()) - len(picked)}
        picker.rng = pick_keys.random.Random(args.seed)
        picked, report = picker.pick(1.0)
    if args.replace:
        picked, report = replace(picker, picked, kept, args.replace, events, records, args.seed)
    report["excluded"] = {
        "events": len(events),
        "records": len(records),
        "returned by replays": len(returned),
        "rejected by review": sorted(args.reject),
    }
    report["excluded"]["earlier sets"] = [str(p) for p in args.also_seen]
    pick_keys.write(picker, picked, report, prefix=args.prefix)
    questions.FLAGS = flags
    questions.SECOND = 0
    only = {args.replace} if args.replace else None
    questions.write(target, args.claude_model, llm.Ledger(target.parent.parent / "usage.csv"), args.seed, only)
    print(json.dumps(report | {"folder": str(target)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

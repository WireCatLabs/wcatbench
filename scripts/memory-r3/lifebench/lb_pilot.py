"""The pilot-size slice of v3-lb10: the 10x mix at small scale, for the 2-question pilot (runbook section 3).

  python3 -I lb_pilot.py <v3-lb10 root> <small-slice.json> <out root> <question id> <question id>

v3 part: the frozen small slice of round 3 (stores/v3/1x/small-slice.json), every v3 unit holding an evidence record
of the pilot questions, and every other v3 unit on an evidence day. LifeBench part: whole day units until it holds 9
times the v3 records (10x by record count, as in the full mix), first the units holding a record the collision check
flagged for a pilot question, then units on an evidence day, then by sha1 of the unit id. Writes <out>/corpus/10x/
corpus.jsonl (v3 lines in their original order, then LifeBench), questions/dev-pilot/ and pilot.json. Deterministic.
"""

from __future__ import annotations

import collections
import hashlib
import json
import pathlib
import sys


def sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()  # noqa: S324  # nosec B324


def main() -> int:
    src, small, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
    qids = sys.argv[4:]
    lines = [x for x in (src / "corpus" / "10x" / "corpus.jsonl").read_text().splitlines() if x.strip()]
    records = [json.loads(x) for x in lines]
    v3 = [r for r in records if r.get("writer") != "lifebench"]
    lb = [r for r in records if r.get("writer") == "lifebench"]
    qdir = src / "questions" / "dev"
    keys = [q for q in json.loads((qdir / "keys.json").read_text()) if q["id"] in qids]
    if {q["id"] for q in keys} != set(qids):
        raise SystemExit("a pilot question is not in dev keys.json")
    evidence = {str(e) for q in keys for e in q.get("evidence") or []}
    by_id = {r["id"]: r for r in v3}
    if evidence - by_id.keys():
        raise SystemExit("an evidence record is not in the v3 corpus")
    days = {by_id[e]["timestamp"][:10] for e in evidence}
    slice_ids = {str(i) for i in json.loads(small.read_text())["records"]}
    units = {by_id[i]["unit"] for i in slice_ids | evidence}
    units |= {r["unit"] for r in v3 if r["timestamp"][:10] in days}
    v3_keep = [r for r in v3 if r["unit"] in units]
    flags = json.loads((src / "lifebench" / "checks.json").read_text())["dev_flags"]
    flagged = {i for q in qids for i in flags.get(f"dev:{q}", [])}
    lb_units = collections.defaultdict(list)
    for r in lb:
        lb_units[r["unit"]].append(r)

    def rank(unit: str) -> tuple[int, str]:
        rows = lb_units[unit]
        if any(r["id"] in flagged for r in rows):
            return 0, sha(unit)
        return (1 if rows[0]["timestamp"][:10] in days else 2), sha(unit)

    want = 9 * len(v3_keep)
    picked, total = [], 0
    for unit in sorted(lb_units, key=rank):
        if total >= want:
            break
        picked.append(unit)
        total += len(lb_units[unit])
    keep_ids = {r["id"] for r in v3_keep} | {r["id"] for u in picked for r in lb_units[u]}
    kept_lines = [x for x, r in zip(lines, records, strict=True) if r["id"] in keep_ids]
    (out / "corpus" / "10x").mkdir(parents=True, exist_ok=True)
    (out / "corpus" / "10x" / "corpus.jsonl").write_text("\n".join(kept_lines) + "\n")
    qout = out / "questions" / "dev-pilot"
    qout.mkdir(parents=True, exist_ok=True)
    for name in ("questions.json", "keys.json", "key.json", "variants.json"):
        path = qdir / name
        if not path.exists():
            continue
        data = json.loads(path.read_text())
        if isinstance(data, list):
            data = [x for x in data if (x.get("id") or x.get("question_id")) in qids]
        elif isinstance(data, dict):
            data = {k: v for k, v in data.items() if k in qids}
        (qout / name).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    kinds = collections.Counter(
        r["kind"] + ("/lifebench" if r.get("writer") == "lifebench" else "") for r in records if r["id"] in keep_ids
    )
    report = {
        "questions": qids,
        "evidence_records": sorted(evidence),
        "evidence_days": sorted(days),
        "v3_records": len(v3_keep),
        "v3_units": len(units),
        "lifebench_records": total,
        "lifebench_units": len(picked),
        "lifebench_flagged_included": len(flagged & keep_ids),
        "lifebench_flagged": len(flagged),
        "x": round((len(v3_keep) + total) / len(v3_keep), 2),
        "by_kind": dict(sorted(kinds.items())),
        "corpus_md5": hashlib.md5(("\n".join(kept_lines) + "\n").encode()).hexdigest(),  # noqa: S324  # nosec B324
        "source_corpus_md5": hashlib.md5(("\n".join(lines) + "\n").encode()).hexdigest(),  # noqa: S324  # nosec B324
        "small_slice": str(small),
    }
    (out / "pilot.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

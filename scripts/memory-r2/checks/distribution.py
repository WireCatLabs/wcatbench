"""Counts per kind and channel against the design's table, the share of the last 12 months, and length medians."""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import date

from checks.common import Data, Result, body
from wcatbench.datasets.archive_round import COUNTS
from wcatbench.datasets.archive_round.export import targets

OWNER_SHARE = {"message": 0.58, "mail": 0.39, "calendar": 0.016, "call": 0.009}
RECENT = date(2025, 11, 16)


def check(data: Data) -> Result:
    kinds = Counter(r["kind"] for r in data.corpus)
    buckets = Counter(data.bucket(r) for r in data.corpus)
    problems = []
    for kind, want in COUNTS[data.size].items():
        if kinds.get(kind, 0) != want:
            problems.append(f"kind {kind}: {kinds.get(kind, 0)}, want {want}")
    for name, want in targets(data.size).items():
        if buckets.get(name, 0) != want:
            problems.append(f"bucket {name}: {buckets.get(name, 0)}, want {want}")
    total = len(data.corpus)
    recent = sum(date.fromisoformat(r["timestamp"][:10]) >= RECENT for r in data.corpus) / total
    if not 0.87 <= recent <= 0.93:
        problems.append(f"last-12-months share {recent:.1%}, want 87–93 %")
    shares = {kind: kinds.get(kind, 0) / total for kind in OWNER_SHARE}
    if data.size != "1x":
        for kind, share in OWNER_SHARE.items():
            if share >= 0.01 and abs(shares[kind] / share - 1) > 0.03:
                problems.append(f"kind {kind}: share {shares[kind]:.1%}, owner {share:.1%}, more than 3 % relative off")
    inflation = {k: f"{shares[k]:.1%} vs owner {v:.1%}" for k, v in OWNER_SHARE.items()}
    medians = {
        name: statistics.median(len(body(r["text"])) for r in data.corpus if data.bucket(r) == name) for name in buckets
    }
    return Result(
        "distribution",
        not problems,
        f"counts match the {data.size} table" if not problems else f"{len(problems)} count problems",
        problems,
        {
            "kinds": dict(kinds),
            "buckets": dict(buckets),
            "recent_share": round(recent, 3),
            "share_vs_owner (1x distorted on purpose, design 4.2)": inflation,
            "median_chars": {k: round(v) for k, v in sorted(medians.items())},
        },
    )

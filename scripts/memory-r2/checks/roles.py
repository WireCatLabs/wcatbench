"""Evidence and traps must not stand out from noise of the same kind: by length, hour, weekday, thread size; and
their share per kind and per month stays small. Effect size decides, not p alone (design review 2, N4)."""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import datetime

from checks.common import Data, Result, body

MIN_PLANTED = 15  # below this a kind is reported, not tested: KS on a handful of records is noise


def ks(a: list[float], b: list[float]) -> float:
    points = sorted(set(a) | set(b))
    sa, sb = sorted(a), sorted(b)

    def cdf(sample: list[float], x: float) -> float:
        lo, hi = 0, len(sample)
        while lo < hi:
            mid = (lo + hi) // 2
            if sample[mid] <= x:
                lo = mid + 1
            else:
                hi = mid
        return lo / len(sample)

    return max(abs(cdf(sa, x) - cdf(sb, x)) for x in points)


def check(data: Data) -> Result:
    problems, numbers = [], {}
    thread_size = Counter(r["thread"] for r in data.corpus)
    groups: dict[str, list[dict]] = defaultdict(list)
    for record in data.corpus:
        groups[record["kind"]].append(record)
    for kind, records in sorted(groups.items()):
        planted = [r for r in records if data.planted(r)]
        noise = [r for r in records if not data.planted(r)]
        share = len(planted) / len(records)
        row = {"planted": len(planted), "share": round(share, 3)}
        if share > 0.20:
            problems.append(f"{kind}: evidence plus traps {share:.0%} of the kind, above 20 %")
        if planted and noise:
            features = {
                "length": lambda r: float(len(body(r["text"]))),
                "hour": lambda r: float(r["timestamp"][11:13]),
                "weekday": lambda r: float(datetime.fromisoformat(r["timestamp"]).weekday()),
                "thread_size": lambda r: float(thread_size[r["thread"]]),
            }
            for name, fn in features.items():
                d = ks([fn(r) for r in planted], [fn(r) for r in noise])
                row[f"ks_{name}"] = round(d, 3)
                if len(planted) >= MIN_PLANTED and d > 0.15:
                    problems.append(f"{kind}: KS D {d:.2f} on {name}, above 0.15")
            ratio = statistics.median(len(body(r["text"])) for r in planted) / max(
                1, statistics.median(len(body(r["text"])) for r in noise)
            )
            row["median_length_ratio"] = round(ratio, 2)
            if len(planted) >= MIN_PLANTED and not 0.8 <= ratio <= 1.25:
                problems.append(f"{kind}: median length ratio {ratio:.2f} outside 0.8–1.25")
        numbers[kind] = row
    months: dict[str, list[bool]] = defaultdict(list)
    for record in data.corpus:
        months[record["timestamp"][:7]].append(data.planted(record))
    worst = max(((sum(v) / len(v), m, len(v)) for m, v in months.items()), default=(0, "", 0))
    numbers["worst_month"] = {"month": worst[1], "share": round(worst[0], 3), "records": worst[2]}
    if data.size != "1x" and worst[0] > 0.05:
        problems.append(f"month {worst[1]}: evidence plus traps {worst[0]:.0%}, above 5 %")
    return Result("roles", not problems, f"{len(problems)} role-shape problems", problems, numbers)

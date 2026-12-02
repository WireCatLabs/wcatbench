"""Evidence and traps must not stand out from noise of the same kind: by length, hour, weekday, thread size; and
their share per kind and per month stays small. Effect size decides, not p alone (design review 2, N4)."""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import datetime

from checks.common import Data, Result, body
from checks.style import media_only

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
    left_out = 0
    for record in data.corpus:
        # Media-only and empty-text entries carry no event by nature: compared like the giveaway (design 14), apart.
        if media_only(record):
            left_out += 1
            continue
        groups[f"mail.{data.bucket(record)}" if record["kind"] == "mail" else record["kind"]].append(record)
    for kind, records in sorted(groups.items()):
        planted = [r for r in records if data.planted(r)]
        # Same kind and topic (design 4.7): for chats and mail, noise from the same chats and mail type as the
        # planted records, not the family chat against a work decision.
        places = {(data.bucket(r), r.get("source") if kind == "message" else "") for r in planted}
        noise = [
            r
            for r in records
            if not data.planted(r) and (data.bucket(r), r.get("source") if kind == "message" else "") in places
        ]
        same_kind = [r for r in data.corpus if r["kind"] == records[0]["kind"]]
        share = sum(data.planted(r) for r in same_kind) / len(same_kind)
        row = {"planted": len(planted), "noise_reference": len(noise), "share": round(share, 3)}
        if share > 0.20:
            problems.append(f"{kind}: evidence plus traps {share:.0%} of the kind, above 20 %")
        # Amendment A2: length is gated against non-key records that also carry an event; the gap to all noise,
        # chatter included, is reported.
        events = [r for r in noise if (data.roles.get(r["id"]) or {}).get("events")]
        row["event_reference"] = len(events)
        if planted and noise:
            length = [float(len(body(r["text"]))) for r in planted]
            row["ks_length_to_all_noise (reported)"] = round(
                ks(length, [float(len(body(r["text"]))) for r in noise]), 3
            )
            row["median_length_ratio_to_all_noise (reported)"] = round(
                statistics.median(length) / max(1, statistics.median(len(body(r["text"])) for r in noise)), 2
            )
        if planted and events:
            d = ks([float(len(body(r["text"]))) for r in planted], [float(len(body(r["text"]))) for r in events])
            row["ks_length"] = round(d, 3)
            if len(planted) >= MIN_PLANTED and d > 0.15:
                problems.append(f"{kind}: KS D {d:.2f} on length against event records, above 0.15")
            ratio = statistics.median(len(body(r["text"])) for r in planted) / max(
                1, statistics.median(len(body(r["text"])) for r in events)
            )
            row["median_length_ratio"] = round(ratio, 2)
            if len(planted) >= MIN_PLANTED and not 0.8 <= ratio <= 1.25:
                problems.append(f"{kind}: median length ratio {ratio:.2f} against event records outside 0.8–1.25")
        if planted and noise:
            features = {
                "hour": lambda r: float(r["timestamp"][11:13]),
                "weekday": lambda r: float(datetime.fromisoformat(r["timestamp"]).weekday()),
                "thread_size": lambda r: float(thread_size[r["thread"]]),
            }
            for name, fn in features.items():
                d = ks([fn(r) for r in planted], [fn(r) for r in noise])
                row[f"ks_{name}"] = round(d, 3)
                if len(planted) >= MIN_PLANTED and d > 0.15:
                    problems.append(f"{kind}: KS D {d:.2f} on {name}, above 0.15")
        if planted:
            # Counted by chat or thread, not by record (reported, no gate): a key sample of 30 to 50 records often
            # sits in a dozen chats, and every record of a chat shares its size (review data-10x DATA-15).
            mine = {r["thread"] for r in planted}
            others = {r["thread"] for r in records} - mine
            row["threads_with_keys"] = len(mine)
            if others:
                row["ks_thread_size_by_thread (reported)"] = round(
                    ks([float(thread_size[t]) for t in mine], [float(thread_size[t]) for t in others]), 3
                )
        numbers[kind] = row
    months: dict[str, list[bool]] = defaultdict(list)
    for record in data.corpus:
        months[record["timestamp"][:7]].append(data.planted(record))
    worst = max(((sum(v) / len(v), m, len(v)) for m, v in months.items()), default=(0, "", 0))
    numbers["left out (media-only or empty text)"] = left_out
    numbers["worst_month"] = {"month": worst[1], "share": round(worst[0], 3), "records": worst[2]}
    if data.size != "1x" and worst[0] > 0.05:
        problems.append(f"month {worst[1]}: evidence plus traps {worst[0]:.0%}, above 5 %")
    return Result("roles", not problems, f"{len(problems)} role-shape problems", problems, numbers)

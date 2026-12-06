"""R1-R9: realism per kind against the §5 targets, with the bands in memory-r3-checks.json (DESIGN §5, §8).

R1 messages, R2 Slack, R3 hours and weekdays, R4 automated mail, R5 human mail, R6 calendar, R7 documents,
R8 payments, R9 call log and transcripts. A check with fewer than `min_n` records is report-only.
"""

from __future__ import annotations

import itertools
import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions.data import AS_OF, Round, when

from .common import band, config, load, quantile, result, share, write

MEDIA = re.compile(r"<media omitted>|<attached:|\[(photo|video|file|sticker|voice|image|gif|document)\b", re.I)
QUOTED = re.compile(r"^\s*>|^on .{4,80} wrote:\s*$", re.I | re.M)
SIGN_OFF = re.compile(
    r"^(best|thanks|thank you|cheers|kind regards|regards|many thanks|speak soon|ta)\b[^\n]{0,20}$", re.I | re.M
)
FILLERS = re.compile(r"\b(um+|uh+|erm+|er|hmm+|you know|i mean|sort of|kind of|like)\b", re.I)


def _rules() -> dict[str, Any]:
    return dict(config()["R"])


def _finish(
    data: Round,
    check: str,
    ok_items: list[tuple[str, bool, Any, Any]],
    n: int,
    extra: dict[str, Any],
    missing_fails: tuple[str, ...] = (),
) -> dict[str, Any]:
    """`ok_items`: (name, inside the band, value, band). Fewer than min_n records → report-only, unless a measure in
    `missing_fails` has no value at all: an absent feature is not a small sample."""
    rules = _rules()
    problems = [f"{name}: {value} outside {limit}" for name, ok, value, limit in ok_items if not ok]
    value = {name: v for name, _, v, _ in ok_items} | extra
    threshold = {name: limit for name, _, _, limit in ok_items}
    absent = [name for name, _, v, _ in ok_items if name in missing_fails and v is None]
    report = f"n {n} below {rules['min_n']}" if n < rules["min_n"] and not absent else None
    return write(data, result(check, not problems, threshold, value, n, problems, report))


def _meta(record: dict[str, Any]) -> dict[str, Any]:
    return dict(record.get("metadata") or {})


def owner_addresses(data: Round) -> set[str]:
    """The owner's e-mail addresses and names, wherever world.json keeps them."""
    out: set[str] = set()
    stack: list[Any] = [data.owner]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack += list(item.values())
        elif isinstance(item, list):
            stack += item
        elif isinstance(item, str) and ("@" in item or item == data.owner.get("name")):
            out.add(item.lower())
    return out


def _guests(record: dict[str, Any], mine: set[str]) -> list[str]:
    return [a for a in _meta(record).get("attendees") or [] if str(a).lower() not in mine]


def _chat_runs(chats: dict[str, list[dict[str, Any]]]) -> list[int]:
    lengths = []
    for rows in chats.values():
        rows.sort(key=lambda r: r["timestamp"])
        current, author = 0, None
        for record in rows:
            if record.get("author_id", record.get("author")) == author:
                current += 1
            else:
                if current:
                    lengths.append(current)
                current, author = 1, record.get("author_id", record.get("author"))
        if current:
            lengths.append(current)
    return lengths


def r1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R1_messages"]
    rows = [r for r in data.corpus if r["kind"] == "message"]
    texts = [str(r.get("text") or "") for r in rows]
    lengths = [float(len(t)) for t in texts if t.strip()]
    chats: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in rows:
        chats[f"{record.get('sub')}/{record.get('source')}"].append(record)
    runs = _chat_runs(chats)
    burst = round(sum(n >= 2 for n in runs) / len(runs), 3) if runs else None
    items = [
        ("length_p50", band(quantile(lengths, 0.5), rules["length_p50"]), quantile(lengths, 0.5), rules["length_p50"]),
        (
            "length_p75",
            band(quantile(lengths, 0.75), rules["length_p75"]),
            quantile(lengths, 0.75),
            rules["length_p75"],
        ),
        ("length_p90", band(quantile(lengths, 0.9), rules["length_p90"]), quantile(lengths, 0.9), rules["length_p90"]),
    ]
    short = share(texts, lambda t: len(t.strip()) < rules["short_chars"])
    items.append(("short_share", band(short, rules["short_share"]), short, rules["short_share"]))
    items.append(("burst_share", band(burst, rules["burst_share"]), burst, rules["burst_share"]))
    for chat_type, limit in rules["reply_share"].items():
        typed = [r for r in rows if _meta(r).get("chat_type") == chat_type]
        if len(typed) >= _rules()["min_n"]:
            value = share(typed, lambda r: r.get("reply_to"))
            items.append((f"reply_share.{chat_type}", band(value, limit), value, limit))
    edits = share(rows, lambda r: _meta(r).get("edited"))
    media = share(rows, lambda r: _meta(r).get("media") or MEDIA.search(str(r.get("text") or "")))
    items.append(("edit_share", band(edits, rules["edit_share"]), edits, rules["edit_share"]))
    items.append(("media_share", band(media, rules["media_share"]), media, rules["media_share"]))
    return _finish(data, "R1", items, len(rows), {"chats": len(chats)})


def r2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R2_slack"]
    rows = [r for r in data.corpus if r["kind"] == "message" and str(r.get("sub") or "").startswith("slack")]
    channel = [r for r in rows if _meta(r).get("chat_type") in ("channel", "group", "large_group")]

    def thread_reply(record: dict[str, Any]) -> bool:
        native = _meta(record).get("native") or {}
        ts, thread_ts = native.get("ts"), native.get("thread_ts")
        return bool(thread_ts and ts and thread_ts != ts) or bool(record.get("reply_to"))

    replies = share(channel, thread_reply)
    bots = share(rows, lambda r: _meta(r).get("bot"))
    items = [
        ("thread_reply_share", band(replies, rules["thread_reply_share"]), replies, rules["thread_reply_share"]),
        ("bot_share", band(bots, rules["bot_share"]), bots, rules["bot_share"]),
    ]
    return _finish(data, "R2", items, len(rows), {"channel_messages": len(channel)})


def _work(record: dict[str, Any]) -> bool:
    sub, meta = str(record.get("sub") or ""), _meta(record)
    if record["kind"] == "message":
        return sub == "slack-work"
    return record["kind"] == "mail" and sub == "work" and meta.get("mail_type") != "auto"


def _human(record: dict[str, Any]) -> bool:
    meta = _meta(record)
    return (record["kind"] == "message" and not meta.get("bot")) or (
        record["kind"] == "mail" and meta.get("mail_type") != "auto"
    )


def r3(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R3_activity"]
    work = [when(r) for r in data.corpus if _work(r)]
    human = [when(r) for r in data.corpus if _human(r)]
    weekend = share(work, lambda t: t.weekday() >= 5)
    night = share(human, lambda t: 1 <= t.hour < 6)
    hours = Counter(t.hour for t in human)
    items = [
        ("weekend_share_work", band(weekend, rules["weekend_share_work"]), weekend, rules["weekend_share_work"]),
        ("night_share", band(night, rules["night_share"]), night, rules["night_share"]),
    ]
    extra = {
        "human_by_hour": dict(sorted(hours.items())),
        "weekday_counts": dict(Counter(t.strftime("%a") for t in human)),
    }
    return _finish(data, "R3", items, len(human), extra)


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z]+", text.lower())
    return {tuple(words[i : i + 3]) for i in range(max(1, len(words) - 2))}


def zipf_s(counts: list[int]) -> float | None:
    """The exponent of a rank-frequency line fitted in log-log space (least squares)."""
    ranked = sorted((c for c in counts if c > 0), reverse=True)
    if len(ranked) < 5:
        return None
    xs = [math.log(i + 1) for i in range(len(ranked))]
    ys = [math.log(c) for c in ranked]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sum((x - mx) ** 2 for x in xs)
    return round(-slope, 3)


def r4(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R4_auto_mail"]
    rows = [r for r in data.corpus if r["kind"] == "mail" and _meta(r).get("mail_type") == "auto"]
    by_sender: dict[str, list[str]] = defaultdict(list)
    for record in rows:
        # Review 2 BUG-6: the reader sees the From sender; author_id may still name the template it was written from.
        sender = _meta(record).get("sender") or record.get("author_id") or record.get("author")
        by_sender[str(sender)].append(str(record.get("text") or ""))
    counts = [len(v) for v in by_sender.values()]
    similarity = []
    for texts in by_sender.values():
        if len(texts) < 2:
            continue
        pairs = list(itertools.pairwise(texts))[:10]
        values = []
        for a, b in pairs:
            sa, sb = _shingles(a), _shingles(b)
            values.append(len(sa & sb) / max(1, len(sa | sb)))
        similarity.append(statistics.fmean(values))
    jaccard = round(statistics.median(similarity), 3) if similarity else None
    s = zipf_s(counts)
    one_off = sum(c == 1 for c in counts)
    items = [
        ("senders", len(by_sender) >= rules["min_senders"], len(by_sender), f">= {rules['min_senders']}"),
        ("one_off_senders", one_off >= rules["min_one_off"], one_off, f">= {rules['min_one_off']}"),
        ("zipf_s", band(s, rules["zipf_s"]), s, rules["zipf_s"]),
        (
            "median_within_sender_jaccard",
            jaccard is not None and jaccard >= rules["median_jaccard"],
            jaccard,
            f">= {rules['median_jaccard']}",
        ),
    ]
    return _finish(data, "R4", items, len(rows), {})


def r5(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R5_human_mail"]
    rows = [r for r in data.corpus if r["kind"] == "mail" and _meta(r).get("mail_type") != "auto"]
    threads = Counter(str(r.get("thread")) for r in rows)
    sizes = [float(n) for n in threads.values()]
    replies = [r for r in rows if r.get("reply_to") or str(_meta(r).get("subject") or "").lower().startswith("re:")]
    cc = share(rows, lambda r: _meta(r).get("cc"))
    quoted = share(replies, lambda r: QUOTED.search(str(r.get("text") or "")))
    forwards = share(
        rows,
        lambda r: re.match(r"fwd?:", str(_meta(r).get("subject") or ""), re.I) and _meta(r).get("attachments"),
    )
    signature = share(rows, lambda r: SIGN_OFF.search(str(r.get("text") or "")[-200:]))
    median = quantile(sizes, 0.5)
    items = [
        ("thread_median", band(median, rules["thread_median"]), median, rules["thread_median"]),
        (
            "thread_max",
            (max(sizes) if sizes else 0) <= rules["thread_max"],
            max(sizes) if sizes else None,
            f"<= {rules['thread_max']}",
        ),
        ("cc_share", band(cc, rules["cc_share"]), cc, rules["cc_share"]),
        (
            "quoted_share_of_replies",
            band(quoted, rules["quoted_share_of_replies"]),
            quoted,
            rules["quoted_share_of_replies"],
        ),
        (
            "forward_attach_share",
            band(forwards, rules["forward_attach_share"]),
            forwards,
            rules["forward_attach_share"],
        ),
        ("signature_share", band(signature, rules["signature_share"]), signature, rules["signature_share"]),
    ]
    return _finish(data, "R5", items, len(rows), {"threads": len(threads), "replies": len(replies)})


RRULE_PART = re.compile(r"([A-Z]+)=([^;]+)")


def instances(record: dict[str, Any], end: datetime = AS_OF) -> int:
    """How many times a VEVENT happens inside the span: 1 for a one-off, the RRULE count for a series (EXDATEs off).
    Enough to weigh recurring against one-off events; not a full RFC 5545 expansion."""
    meta = _meta(record)
    rule = str(meta.get("rrule") or "")
    if not rule:
        return 1
    parts = dict(RRULE_PART.findall(rule.upper().removeprefix("RRULE:")))
    start = when(record)
    stop = end
    if "UNTIL" in parts:
        raw = parts["UNTIL"]
        until = datetime.strptime(raw[:8], "%Y%m%d").replace(tzinfo=start.tzinfo)
        stop = min(stop, until + timedelta(days=1))
    interval = int(parts.get("INTERVAL", "1"))
    days = max(0, (stop - start).days)
    per_week = len(parts.get("BYDAY", "x").split(","))
    count = {
        "DAILY": days // interval + 1,
        "WEEKLY": (days // (7 * interval) + 1) * per_week,
        "MONTHLY": days // (30 * interval) + 1,
        "YEARLY": days // (365 * interval) + 1,
    }.get(parts.get("FREQ", ""), 1)
    if "COUNT" in parts:
        count = min(count, int(parts["COUNT"]))
    return max(0, count - len(meta.get("exdate") or []))


def r6(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R6_calendar"]
    rows = [r for r in data.corpus if r["kind"] == "calendar"]
    timed = [r for r in rows if not _meta(r).get("all_day")]
    quarter = share(timed, lambda r: when(r).minute in (0, 15, 30, 45))
    weights = {r["id"]: instances(r) for r in rows if _meta(r).get("status", "").lower() != "cancelled"}
    total = sum(weights.values())
    recurring = (
        round(sum(w for rid, w in weights.items() if _meta(data.records[rid]).get("rrule")) / total, 3)
        if total
        else None
    )
    # Review 3 DEBT-8: corpus attendees leave out the owner (the ICS lists the owner as ORGANIZER), so a one-to-one
    # meeting has one guest besides the owner.
    mine = owner_addresses(data)
    meetings = [r for r in timed if _guests(r, mine)]
    one_to_one_weight = sum(weights.get(r["id"], 0) for r in meetings if len(_guests(r, mine)) == 1)
    meeting_weight = sum(weights.get(r["id"], 0) for r in meetings)
    one_to_one = round(one_to_one_weight / meeting_weight, 3) if meeting_weight else None
    present = {
        # Calendar slots carry duration_min (r3-gen specs, r3-export); duration_s is the contract's name.
        "ad_hoc_15": any(
            (int(_meta(r).get("duration_s") or 0) == 900 or int(_meta(r).get("duration_min") or 0) == 15)
            and not _meta(r).get("rrule")
            for r in timed
        ),
        "all_day": any(_meta(r).get("all_day") for r in rows),
        "override": any(_meta(r).get("recurrence_id") for r in rows),
        "exdate": any(_meta(r).get("exdate") for r in rows),
    }
    items = [
        (
            "quarter_hour_share",
            quarter is not None and quarter >= rules["quarter_hour_share"],
            quarter,
            f">= {rules['quarter_hour_share']}",
        ),
        ("recurring_share", band(recurring, rules["recurring_share"]), recurring, rules["recurring_share"]),
        ("one_to_one_share", band(one_to_one, rules["one_to_one_share"]), one_to_one, rules["one_to_one_share"]),
    ] + [(f"has_{name}", present[name], present[name], True) for name in rules["need"]]
    # Review 2 RISK-8: a calendar with no meeting attendees at all fails at any size.
    return _finish(data, "R6", items, len(rows), {"instances": total}, missing_fails=("one_to_one_share",))


def r7(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R7_documents"]
    rows = [r for r in data.corpus if r["kind"] == "document"]
    sizes = [len(str(r.get("text") or "").encode()) / 1024 for r in rows]
    items = []
    for name, q in (("p10_kb", 0.1), ("p50_kb", 0.5), ("p90_kb", 0.9)):
        value = quantile(sizes, q)
        items.append((name, band(value, rules[name]), round(value, 2) if value is not None else None, rules[name]))
    big = sum(rules["big_kb"][0] <= s <= rules["big_kb"][1] for s in sizes)
    items.append(("big_files", big >= rules["big_files"], big, f">= {rules['big_files']} in {rules['big_kb']} KB"))
    formats = Counter(str(_meta(r).get("format") or "").lower() for r in rows)
    for fmt, target in rules["formats"].items():
        value = round(formats.get(fmt, 0) / len(rows), 3) if rows else None
        limit = [round(target - rules["format_tolerance"], 3), round(target + rules["format_tolerance"], 3)]
        items.append((f"format.{fmt}", band(value, limit), value, limit))
    chains = Counter(str(_meta(r).get("version_chain")) for r in rows if _meta(r).get("version_chain"))
    good = sum(rules["chain_len"][0] <= n <= rules["chain_len"][1] for n in chains.values())
    items.append(
        ("version_chains", good >= rules["chains"], good, f">= {rules['chains']} chains of {rules['chain_len']}")
    )
    copies = sum(bool(_meta(r).get("copy_of")) for r in rows)
    items.append(("near_duplicate_copies", copies >= rules["copies"], copies, f">= {rules['copies']}"))
    return _finish(data, "R7", items, len(rows), {"formats": dict(formats)})


def r8(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R8_payments"]
    rows = [r for r in data.corpus if r["kind"] == "payment"]
    card = share(
        rows, lambda r: "card" in str(r.get("sub") or r.get("account") or "") or _meta(r).get("payment_type") == "card"
    )
    spending = [r for r in rows if _meta(r).get("direction", "out") == "out"]
    merchants = Counter(str(_meta(r).get("counterparty") or "") for r in spending)
    top = round(merchants.most_common(1)[0][1] / len(spending), 3) if spending else None
    types = {str(_meta(r).get("payment_type") or "") for r in rows}
    items = [
        ("card_share", band(card, rules["card_share"]), card, rules["card_share"]),
        (
            "top_merchant_share",
            top is not None and top <= rules["top_merchant_max"],
            top,
            f"<= {rules['top_merchant_max']}",
        ),
        ("merchants", len(merchants) >= rules["min_merchants"], len(merchants), f">= {rules['min_merchants']}"),
    ] + [(f"has_{t}", t in types, t in types, True) for t in rules["need"]]
    return _finish(data, "R8", items, len(rows), {"payment_types": sorted(types)})


def r9(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = _rules()["R9_calls_transcripts"]
    calls = [r for r in data.corpus if r["kind"] == "call"]
    missed = share(calls, lambda r: _meta(r).get("direction") == "missed" or not _meta(r).get("duration_s"))
    answered = [float(_meta(r).get("duration_s") or 0) for r in calls if _meta(r).get("duration_s")]
    median = quantile(answered, 0.5)
    rates: dict[str, float | None] = {}
    for sub in ("zoom", "phone-recorder"):
        texts = [str(r.get("text") or "") for r in data.corpus if r["kind"] == "transcript" and r.get("sub") == sub]
        words = sum(len(t.split()) for t in texts)
        rates[sub] = round(100 * sum(len(FILLERS.findall(t)) for t in texts) / words, 2) if words else None
    items = [
        ("call_median_s", band(median, rules["call_median_s"]), median, rules["call_median_s"]),
        ("missed_share", band(missed, rules["missed_share"]), missed, rules["missed_share"]),
    ]
    for sub, rate in rates.items():
        items.append(
            (
                f"fillers_per_100.{sub}",
                rate is not None and rate >= rules["fillers_per_100_words"],
                rate,
                f">= {rules['fillers_per_100_words']}",
            )
        )
    if all(rates.values()):
        ratio = round(float(rates["zoom"] or 0) / float(rates["phone-recorder"] or 1), 2)
        items.append(
            (
                "filler_ratio_zoom_to_phone",
                band(ratio, rules["filler_ratio_between_subs"]),
                ratio,
                rules["filler_ratio_between_subs"],
            )
        )
    transcripts = sum(r["kind"] == "transcript" for r in data.corpus)
    return _finish(data, "R9", items, len(calls) + transcripts, {"calls": len(calls), "transcripts": transcripts})


CHECKS = {"R1": r1, "R2": r2, "R3": r3, "R4": r4, "R5": r5, "R6": r6, "R7": r7, "R8": r8, "R9": r9}

"""B1, the BM25 gate (DESIGN §6.4): plain BM25 over every record's text at the size, English Snowball stems, stop
words removed, the question as written as the query. Per set: evidence at rank 1 for at most 25 % of answerable
questions, in the top 5 for at most 50 %, a shared rare stem (in at most 1 % of records, names exempt) for at most
40 %. The ranks before the error pass must pass the top-5 line on their own."""

from __future__ import annotations

import json
from typing import Any

from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import Round, visible_text
from wcatbench.datasets.memory_r3.questions.supply import CONFIG

RULES: dict[str, Any] = json.loads(CONFIG.read_text())["B1"]


def index(data: Round) -> text.Bm25:
    return text.Bm25({r["id"]: text.stems(visible_text(r)) for r in data.corpus})


def rare_overlap(bm25: text.Bm25, data: Round, question: str, evidence: list[str], rules: dict[str, Any]) -> list[str]:
    """Non-name stems of the question that are rare in the archive and occur in an evidence record."""
    shared = set()
    held = set().union(*(data.stems_of(data.records[e]) for e in evidence if e in data.records)) if evidence else set()
    for stem in set(text.stems(question)):
        if stem in data.person_names or stem.isdigit():
            continue
        if stem in held and 0 < bm25.share(stem) <= rules["rare_share"]:
            shared.add(stem)
    return sorted(shared)


def measure(bm25: text.Bm25, data: Round, key: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    evidence = [e for e in key.get("evidence") or [] if e in data.records]
    row: dict[str, Any] = {}
    for name, question in (("pre", key.get("text_pre_error") or key.get("text")), ("post", key.get("text"))):
        rank = bm25.rank(text.stems(str(question or "")), evidence)
        row[name] = {"rank": rank, "rare": rare_overlap(bm25, data, str(question or ""), evidence, rules)}
    return row


def verdict(rows: dict[str, dict[str, Any]], rules: dict[str, Any]) -> dict[str, Any]:
    """Set-level shares and pass or fail; `rows` maps question id to `measure`'s output."""
    n = len(rows)

    def share(stage: str, test: Any) -> float:
        return round(sum(1 for r in rows.values() if test(r[stage])) / n, 3) if n else 0.0

    out: dict[str, Any] = {"n": n}
    for stage in ("pre", "post"):
        out[stage] = {
            "rank1": share(stage, lambda r: r["rank"] == 1),
            "top5": share(stage, lambda r: r["rank"] is not None and r["rank"] <= 5),
            "rare_overlap": share(stage, lambda r: bool(r["rare"])),
        }
    post, pre = out["post"], out["pre"]
    failed: list[tuple[str, str]] = []
    if post["rank1"] > rules["max_rank1"]:
        failed.append(("rank1", f"rank 1 for {post['rank1']:.0%} of questions, above {rules['max_rank1']:.0%}"))
    if post["top5"] > rules["max_top5"]:
        failed.append(("top5", f"top 5 for {post['top5']:.0%}, above {rules['max_top5']:.0%}"))
    if pre["top5"] > rules["max_top5"]:
        failed.append(
            (
                "top5 before the error pass",
                f"before the error pass, top 5 for {pre['top5']:.0%}: the error pass alone cannot pass the gate",
            )
        )
    if post["rare_overlap"] > rules["max_rare_overlap"]:
        failed.append(
            ("rare overlap", f"rare-stem overlap in {post['rare_overlap']:.0%}, above {rules['max_rare_overlap']:.0%}")
        )
    problems = [text for _rule, text in failed]
    out["failed_rules"] = [rule for rule, _text in failed]
    out["problems"] = problems
    out["pass"] = not problems
    return out


def evaluate(data: Round, keys: list[dict[str, Any]], rules: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = rules or RULES
    bm25 = index(data)
    rows = {k["id"]: measure(bm25, data, k, rules) for k in keys if k.get("answerable", True)}
    return {"rules": rules, "size": data.size, "set": verdict(rows, rules), "questions": rows}


def worst(rows: dict[str, dict[str, Any]], limit: int) -> list[str]:
    """Questions to rewrite first: rank 1, then top 5, then rare overlap; the pre-error rank breaks ties."""

    def badness(row: dict[str, Any]) -> tuple[int, int, int]:
        post, pre = row["post"], row["pre"]
        rank = post["rank"] or 10**6
        return (rank == 1, rank <= 5 or (pre["rank"] or 10**6) <= 5, bool(post["rare"]))

    bad = [qid for qid, row in rows.items() if any(badness(row))]
    bad.sort(key=lambda q: badness(rows[q]), reverse=True)
    return bad[:limit]

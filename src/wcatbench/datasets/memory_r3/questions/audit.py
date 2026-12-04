"""The key audit (DESIGN §6.5): an auditor from the other writer family reads the question, the key and snippets of
±400 characters from the BM25 top 30 and every record tagged with the same subject, capped at 30k o200k tokens, and
says whether another answer is plausible and whether the key is the only reading."""

from __future__ import annotations

import json
import re
from typing import Any

import tiktoken

from wcatbench.datasets.archive_round.world import parse
from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import AS_OF_LINE, Round, visible_text

WINDOW = 400
TOP = 30
CAP_TOKENS = 30_000

PROMPT = """{as_of} Read every relative date in the question from today.
You check an answer key for a memory benchmark built on a fictional person's archive. Below are a question
the person asked, the key a judge will score against, the judge's rules, and snippets from the archive: the records a
keyword search ranks highest for the question and every record about the same subject.

Answer two things from the snippets only:
1. another_answer: could a careful reader of these records give a different answer that is also plausible?
2. key_only_reading: is the key the only reasonable reading of the question?
If another answer is plausible, say which records support it and whether that answer is a misreading the key should
list as a trap (alternative_is_wrong true) or a real second answer (false).
{unanswerable}
Reply with JSON: {{"another_answer": bool, "key_only_reading": bool, "alternative": str, "records": [record ids],
"alternative_is_wrong": bool, "reason": str}}

Question: {question}
Key: {answer}
Judge rules: {rules}

Snippets:
{snippets}
"""
UNANSWERABLE_NOTE = (
    "This question is meant to have no answer in the archive. another_answer is true if any snippet does answer it."
)


def snippet(record: dict[str, Any], terms: list[str]) -> str:
    """±400 characters around the first hit of a query stem or value form, else the record's start."""
    body = visible_text(record)
    low = body.lower()
    at = -1
    for term in terms:
        found = re.search(rf"\b{re.escape(term.lower())}", low)
        if found and (at < 0 or found.start() < at):
            at = found.start()
    at = max(at, 0)
    start, end = max(0, at - WINDOW), min(len(body), at + WINDOW)
    return body[start:end]


def snippets(data: Round, bm25: text.Bm25, key: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    query = text.stems(str(key.get("text") or ""))
    ranked = [rid for rid, _ in bm25.ranked(query, TOP)]
    subject = str(key.get("subject") or "")
    same = [
        rid
        for rid, tags in data.tags_by_record.items()
        if rid in data.records and any(data.facts.get(f, {}).get("subject") == subject for f, _ in tags)
    ]
    order = list(dict.fromkeys([*ranked, *same]))
    terms = [*text.words(str(key.get("text") or "")), *key.get("value_forms", []), *key.get("absent_forms", [])]
    terms = [t for t in terms if len(t) >= 3 and t not in text.STOP]
    encoding = tiktoken.get_encoding("o200k_base")
    out, used = [], 0
    for rid in order:
        record = data.records[rid]
        piece = {
            "record": rid,
            "kind": record["kind"],
            "time": record["timestamp"],
            "from": record.get("author"),
            "where": record.get("source"),
            "text": snippet(record, terms),
        }
        cost = len(encoding.encode(json.dumps(piece, ensure_ascii=False), disallowed_special=()))
        if used + cost > CAP_TOKENS:
            continue
        out.append(piece)
        used += cost
    return out, used


def prompt(data: Round, bm25: text.Bm25, key: dict[str, Any]) -> tuple[str, int]:
    pieces, tokens = snippets(data, bm25, key)
    body = PROMPT.format(
        as_of=AS_OF_LINE,
        unanswerable=UNANSWERABLE_NOTE if not key.get("answerable", True) else "",
        question=key.get("text"),
        answer=key.get("answer"),
        rules="; ".join(key.get("judge_rules") or []) or "none",
        snippets="\n".join(json.dumps(p, ensure_ascii=False) for p in pieces),
    )
    return body, tokens


def verdict(reply: str) -> dict[str, Any]:
    found = parse(reply)
    problem = bool(found.get("another_answer")) or not bool(found.get("key_only_reading", True))
    return found | {"problem": problem}

"""The agent check for second answers (design 4.7 `paraphrase`; review data-10x DATA-11): uv run --group data python
scripts/memory-r2/second_answers.py /home/leemour/.cache/wcat-bench2/data/10x [--workers 6] [--questions]

For every key, a plain search (BM25 over lemmas, the same as the haystack check) takes the 40 records nearest to the
key's subject and entity, and Claude reads them next to the evidence and traps. It flags a key when another record
answers the same question differently or adds an answer the key lacks, when an unanswerable key is answered, or when
a cancellation comes after the plan already took place. The answers and unanswerable checks only look for the key's
own value, so they cannot see this.

One verdict per key in second-answers/<signature>.json, kept across runs: the picker rejects the flagged keys and picks
again, and only new keys are read on the next run. With --questions the final bank is read again with its question
text, into separate files. Claude runs on the subscription through the `claude` CLI, `--workers` calls at once.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

from checks.common import WORD, Data, lemma, lemmas
from checks.haystack import bm25

from wcatbench.datasets.archive_round import llm, usage_prefix

TOP = 40
SYSTEM = "You check synthetic benchmark data. Everything is invented. Reply with JSON by the schema only."
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["flag", "records", "time_order_ok", "note"],
    "properties": {
        "flag": {"type": "boolean"},
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "why"],
                "properties": {"id": {"type": "string"}, "why": {"type": "string"}},
            },
        },
        "time_order_ok": {"type": "boolean"},
        "note": {"type": "string"},
    },
}
PROMPT = """A memory benchmark asks an agent questions about a person's archive (chats, mail, calendar, calls,
documents, notes, tasks, payments, in Russian). The owner of the archive is {owner}. Each question has a key: the
answer, the evidence records that hold it, and trap records that look close but must not be taken as the answer.

Key type: {type} ({meaning}).
About: {entity}. Subject: {subject}.
{question}Key answer: {answer}

Evidence records:
{evidence}

Trap records (listed on purpose; do not flag them for being traps):
{traps}

Other records a search finds near this subject:
{others}

Flag the key ("flag": true) when any of these holds, and list the records in "records" with a short reason:
- one of the other records answers the same question about the same person or project with a different value, or
  holds a second valid answer the key does not mention, so a careful agent could answer differently and be right;
- for an unanswerable key: any record answers the question;
- the evidence records contradict each other;
- for a cancellation: the plan it cancels had already taken place before the cancellation (a meeting on its own date,
  a named day or date already past). Then also set "time_order_ok": false.
Talk around the same topic with no competing answer is fine. Records about another project or another person are fine
unless the question cannot tell them apart. Set "time_order_ok": true when there is no cancellation or its order is
right. "note" is one sentence."""
MEANING = {
    "single": "one fact",
    "update": "the newest value of something that changed; the stale trap is the old value",
    "cancel": "the plan was cancelled; the stale trap is the plan",
    "lookalike": "the value for this project, not its look-alike",
    "nearname": "what this person said, not the person with a near name",
    "temporal": "the time between two steps",
    "aggregation": "a sum over payments",
    "multisource": "a fact that needs two records",
    "unanswerable": "the archive has no answer; the trap is the same subject in a look-alike project",
}


def show(record: dict[str, Any]) -> str:
    return f"[{record['id']}] {record['text'][:1200]}"


def file_name(signature: str, question: str | None) -> str:
    """One verdict per key, and per question text when the question is read: a reworded question is read again."""
    digest = hashlib.sha256(signature.encode()).hexdigest()[:16]
    if question is None:
        return f"{digest}.json"
    return f"{digest}-q{hashlib.sha256(question.encode()).hexdigest()[:8]}.json"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--questions", action="store_true", help="read the final bank with its question text")
    parser.add_argument("--usage", type=Path, default=None, help="usage ledger (default: usage.csv beside the folder)")
    args = parser.parse_args()
    data = Data.load(args.folder)
    ledger = {e["id"]: e for e in json.loads((args.folder / "ledger.json").read_text())}
    by_id = {r["id"]: r for r in data.corpus}
    docs = [[lemma(w) for w in WORD.findall(r["text"])] for r in data.corpus]
    asked = {}
    if args.questions:
        asked = {q["id"]: q["text"] for q in json.loads((args.folder / "questions.json").read_text())}
    out_dir = args.folder / "second-answers"
    out_dir.mkdir(exist_ok=True)
    usage = llm.Ledger(args.usage or args.folder.parent / "usage.csv")
    prefix = usage_prefix(args.folder.name)
    owner = data.world["owner"]["name"]

    def one(key: dict[str, Any]) -> str:
        path = out_dir / file_name(key["signature"], asked.get(key["id"]) if args.questions else None)
        if path.exists():
            return f"{key['id']}: cached"
        first = ledger[key["event"]]
        subject = first.get("subject", "")
        if key["type"] == "aggregation":
            # The question is the year's total to one counterparty, not the purpose of its first payment.
            subject = f"сумма всех платежей за {first['date'][:4]} год"
        query = lemmas(subject) | lemmas(first.get("value", ""))
        for term in data.entity_terms(key["entity"]):
            query |= term
        query |= lemmas(asked.get(key["id"], ""))
        listed = set(key["evidence"]) | set(key["traps"])
        scores = bm25(docs, query)
        order = sorted(range(len(docs)), key=lambda i: -scores[i])
        # An unanswerable key fails on any answer anywhere, so it gets a wider search (data-10x-keys-4).
        top = TOP * 3 // 2 if key["type"] == "unanswerable" else TOP
        others = [data.corpus[i] for i in order if data.corpus[i]["id"] not in listed][:top]
        question = f"Question: {asked[key['id']]}\n" if key["id"] in asked else ""
        prompt = PROMPT.format(
            owner=owner,
            type=key["type"],
            meaning=MEANING[key["type"]],
            entity=key["entity"],
            subject=subject,
            question=question,
            answer=key["answer"],
            evidence="\n".join(show(by_id[r]) for r in key["evidence"]) or "(none: the key is unanswerable)",
            traps="\n".join(show(by_id[r]) for r in key["traps"]) or "(none)",
            others="\n".join(show(r) for r in others),
        )
        text = llm.claude(prompt, SYSTEM, args.model, usage, f"{prefix}second-{key['id']}", schema=SCHEMA)
        verdict = json.loads(text) | {"key": key["id"], "signature": key["signature"], "question": bool(question)}
        verdict["flag"] = bool(verdict["flag"]) or not verdict["time_order_ok"]
        path.write_text(json.dumps(verdict, ensure_ascii=False, indent=1))
        return f"{key['id']}: {'FLAG' if verdict['flag'] else 'ok'} {verdict['note'][:160]}"

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for line in pool.map(one, data.keys):
            print(line, flush=True)
    flagged = [
        json.loads(p.read_text())["key"]
        for k in data.keys
        if (p := out_dir / file_name(k["signature"], asked.get(k["id"]) if args.questions else None)).exists()
        and json.loads(p.read_text())["flag"]
    ]
    print(f"{len(flagged)} of {len(data.keys)} keys flagged: {', '.join(flagged) or 'none'}")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())

"""The paraphrase second-answer check of the stage-3 design (4.5.2), reading half: Claude reads each question's key and
the LifeBench records lb_paraphrase.py found near it, and flags a question when one of them answers it with another
value, as the archive's owner would mean it, or answers an unanswerable one.

  uv run python -I lb_paraphrase_read.py <pack.json> <verdict folder> [--workers 5] [--model sonnet] [--sealed]

One verdict per question in <verdict folder>/<question id>.json, kept across runs. With --sealed the folder and files
are mode 700 / 600 and only counts and flagged question ids are printed (the checks role); without it the note of each
flag is printed too. Claude runs on the subscription through the `claude` CLI.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm

SYSTEM = "You check benchmark data. Everything is synthetic or public. Reply with JSON by the schema only."
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["flag", "records", "note"],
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
        "note": {"type": "string"},
    },
}
PROMPT = """A memory benchmark asks an agent questions about one person's archive (chats, mail, calendar, calls,
documents, notes, tasks, payments). The archive's owner asks; "I", "me" and "my" in the question are the owner. The
archive also holds background records from other people's phones (notifications, SMS, notes, photos, assistant chats),
added as noise. Those background records belong to other people, with other names, in other cities.

Question: {question}
{answerable}Key answer: {answer}
Value forms that count as right: {forms}
Stale values that count as wrong (old values): {stale}

Evidence records (they hold the key answer):
{evidence}

Background records a search finds near this question:
{candidates}

Flag ("flag": true, list the records with a short reason) only when a careful agent could read one of the background
records as the answer to this question as the owner asked it, and give a different answer, or a second valid answer
the key lacks; or, for an unanswerable question, answer it from a background record. A background record on the same
topic that clearly belongs to someone else's life (another name, another place, another project) and does not fit the
question's details is fine. Same words with no competing answer is fine. "note" is one sentence."""


def show(record: dict[str, Any]) -> str:
    when = f" {record['timestamp']}" if record.get("timestamp") else ""
    extra = (
        f" ({record['kind']}, {record.get('source') or ''}, {record.get('author') or ''})" if "kind" in record else ""
    )
    return f"[{record['id']}{when}{extra}] {record['text']}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("pack", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--sealed", action="store_true")
    args = parser.parse_args()
    items = json.loads(args.pack.read_text())
    args.out.mkdir(parents=True, exist_ok=True)
    if args.sealed:
        args.out.chmod(0o700)
    usage = llm.Ledger(args.out / "usage.csv")

    def one(item: dict[str, Any]) -> tuple[str, bool, str]:
        path = args.out / f"{item['question_id']}.json"
        if path.exists():
            verdict = json.loads(path.read_text())
            return item["question_id"], verdict["flag"], verdict["note"]
        prompt = PROMPT.format(
            question=item["question"],
            answerable=""
            if item.get("answerable", True)
            else "This question is unanswerable: the archive has no answer.\n",
            answer=item.get("key_answer") or "(none)",
            forms="; ".join(item.get("value_forms") or []) or "(none)",
            stale="; ".join(item.get("stale_forms") or []) or "(none)",
            evidence="\n".join(show(r) for r in item["evidence"]) or "(none)",
            candidates="\n".join(show(r) for r in item["candidates"]),
        )
        text = llm.claude(prompt, SYSTEM, args.model, usage, f"s3-paraphrase-{item['question_id']}", schema=SCHEMA)
        verdict = json.loads(text) | {"question_id": item["question_id"], "set": item["set"]}
        path.write_text(json.dumps(verdict, ensure_ascii=False, indent=1))
        if args.sealed:
            path.chmod(0o600)
        return item["question_id"], verdict["flag"], verdict["note"]

    flagged: dict[str, list[str]] = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for done, (qid, flag, note) in enumerate(pool.map(one, items), 1):
            if flag:
                flagged.setdefault(next(i["set"] for i in items if i["question_id"] == qid), []).append(qid)
                if not args.sealed:
                    print(f"FLAG {qid}: {note[:300]}", flush=True)
            if done % 10 == 0:
                print(f"{done} of {len(items)} read", flush=True)
    print(json.dumps({"questions": len(items), "flagged": flagged}))
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())

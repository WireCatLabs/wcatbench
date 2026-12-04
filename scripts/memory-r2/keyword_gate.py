"""Keyword gate for a held-out set (final-v2 pre-registration, "Sets"): uv run python scripts/memory-r2/keyword_gate.py
<set folder, e.g. .../data/heldout-3/10x>

A single-fact question fails when plain BM25 over the corpus ranks one of its key's evidence records first (ties count
as first): such a question tests word overlap, not memory. Unanswerable keys skip the gate. Writes gate.json in the
folder: per key id its draw position, top score, best evidence rank and pass or fail.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

K1 = 1.2
B = 0.75
WORD = re.compile(r"\w+")
# Two choices the pre-registration left open, fixed before any data was seen.
METHOD = {
    "k1": K1,
    "b": B,
    "idf": "log(1 + (N - df + 0.5) / (df + 0.5)), never negative",
    "repeated question tokens": "each occurrence counts",
    "ids": "key ids as drawn (draw-map.json maps kept ids to them)",
}


def tokens(text: str) -> list[str]:
    words = WORD.findall(text.lower().replace("ё", "е"))
    return [w[:5] for w in words if len(w) >= 4]


class Bm25:
    def __init__(self, docs: dict[str, list[str]]) -> None:
        self.tf = {rid: Counter(words) for rid, words in docs.items()}
        self.length = {rid: len(words) for rid, words in docs.items()}
        self.avg = sum(self.length.values()) / max(1, len(docs))
        df: Counter[str] = Counter()
        for counts in self.tf.values():
            df.update(counts.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def scores(self, query: list[str]) -> dict[str, float]:
        out = {}
        for rid, counts in self.tf.items():
            norm = K1 * (1 - B + B * self.length[rid] / self.avg)
            out[rid] = sum(self.idf[t] * counts[t] * (K1 + 1) / (counts[t] + norm) for t in query if t in counts)
        return out


def gate(folder: Path) -> dict[str, Any]:
    corpus = [json.loads(line) for line in (folder / "corpus.jsonl").read_text().splitlines() if line.strip()]
    index = Bm25({r["id"]: tokens(r["text"]) for r in corpus})
    keys = json.loads((folder / "keys.json").read_text())
    asked = {q["id"]: q["text"] for q in json.loads((folder / "questions.json").read_text())}
    out: dict[str, Any] = {"_method": METHOD}
    for position, key in enumerate(keys, 1):
        row: dict[str, Any] = {"position": position, "type": key["type"]}
        if key["type"] == "unanswerable":
            out[key["id"]] = row | {"gate": "skipped"}
            continue
        scores = index.scores(tokens(asked[key["id"]]))
        top = max(scores.values())
        # Rank = 1 + records scoring strictly higher, so a tie with the top is rank 1.
        rank = min(1 + sum(s > scores[rid] for s in scores.values()) for rid in key["evidence"])
        hit = any(scores[rid] == top for rid in key["evidence"])
        out[key["id"]] = row | {
            "top_score": round(top, 4),
            "best_evidence_rank": rank,
            "gate": "fail" if hit else "pass",
        }
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    result = gate(args.folder)
    (args.folder / "gate.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    rows = {k: v for k, v in result.items() if k != "_method"}
    counts = Counter(r["gate"] for r in rows.values())
    print(json.dumps({k: {x: v[x] for x in ("position", "gate")} for k, v in rows.items()}), dict(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())

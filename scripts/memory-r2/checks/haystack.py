"""For each key, how many non-evidence records sharing its entity a plain search ranks in its top 50: a question
must need real search, not a lucky single hit. BM25 over lemmas; the entity comes from the key bank, not from a
question text (design review 2, N5). Fails only at 10x and 100x; reported at 1x."""

from __future__ import annotations

import math
from collections import Counter

from checks.common import Data, Result, lemmas


def bm25(docs: list[list[str]], query: set[str]) -> list[float]:
    n = len(docs)
    avg = sum(len(d) for d in docs) / n
    df = Counter(t for d in docs for t in set(d))
    scores = []
    for doc in docs:
        tf = Counter(doc)
        score = 0.0
        for term in query:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf[term] * 2.2 / (tf[term] + 1.2 * (0.25 + 0.75 * len(doc) / avg))
        scores.append(score)
    return scores


def check(data: Data) -> Result:
    from checks.common import WORD, lemma

    docs = [[lemma(w) for w in WORD.findall(r["text"])] for r in data.corpus]
    numbers, problems = {}, []
    for key in data.keys:
        query = lemmas(key.get("ask") or "")
        for term in data.entity_terms(key["entity"]):
            query |= term
        scores = bm25(docs, query)
        top = sorted(range(len(docs)), key=lambda i: -scores[i])[:50]
        evidence = set(key["evidence"])
        same = sum(
            1 for i in top if data.corpus[i]["id"] not in evidence and data.mentions(data.corpus[i], key["entity"])
        )
        numbers[key["id"]] = same
        if data.size != "1x" and same < 10:
            problems.append(f"{key['id']}: {same} same-entity distractors in the top 50, below 10")
    low = sum(1 for v in numbers.values() if v < 10)
    return Result(
        "haystack",
        not problems,
        f"{low} of {len(numbers)} keys below 10 distractors (reported at 1x)",
        problems,
        numbers,
        fails=data.size != "1x",
    )

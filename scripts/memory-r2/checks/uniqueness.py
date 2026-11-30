"""Record ids unique, exact duplicate texts, near-duplicates by word-shingle Jaccard within a kind."""

from __future__ import annotations

from collections import Counter, defaultdict

from checks.common import WORD, Data, Result, body

SHORT = 20  # «ок», «+», «спасибо»: real chats repeat them; not counted as duplicates
NEAR_MIN = 80
NEAR = 0.9


def shingles(text: str) -> set[tuple[str, ...]]:
    words = WORD.findall(text.lower())
    return {tuple(words[i : i + 3]) for i in range(max(1, len(words) - 2))}


def check(data: Data) -> Result:
    problems = []
    ids = Counter(r["id"] for r in data.corpus)
    if any(n > 1 for n in ids.values()):
        problems.append(f"{sum(n > 1 for n in ids.values())} duplicate record ids")
    bodies = [body(r["text"]).strip().lower() for r in data.corpus]
    long_bodies = Counter(b for b in bodies if len(b) >= SHORT)
    exact = sum(n - 1 for n in long_bodies.values() if n > 1)
    short = sum(1 for b in bodies if len(b) < SHORT)
    if exact / len(bodies) > 0.02:
        problems.append(f"exact duplicates {exact} ({exact / len(bodies):.1%}) above 2 %")
    by_kind: dict[str, list[tuple[str, set[tuple[str, ...]]]]] = defaultdict(list)
    for record, text in zip(data.corpus, bodies, strict=True):
        if len(text) >= NEAR_MIN:
            by_kind[record["kind"]].append((record["id"], shingles(text)))
    near: dict[str, int] = {}
    examples = []
    for kind, items in by_kind.items():
        hit = set()
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i][1], items[j][1]
                if len(a & b) / max(1, len(a | b)) >= NEAR:
                    hit.update((items[i][0], items[j][0]))
                    if len(examples) < 5:
                        examples.append(f"{kind}: {items[i][0]} ~ {items[j][0]}")
        near[kind] = len(hit)
        count = sum(1 for r in data.corpus if r["kind"] == kind)
        if len(hit) / count > 0.05:
            problems.append(f"near-duplicates in {kind}: {len(hit)} of {count} above 5 %")
    return Result(
        "uniqueness",
        not problems,
        f"exact duplicates {exact}, short repeats exempt {short}, near-duplicates {sum(near.values())}",
        problems + examples,
        {"exact": exact, "short_exempt": short, "near_by_kind": near},
    )

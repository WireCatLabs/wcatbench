"""Can a classifier tell planted records from noise of the same kind by their words? One writer wrote all of them
from one prompt, so it should not (RISK-27). Also the corpus size in tokens, and generator ids leaking into data."""

from __future__ import annotations

import re

import tiktoken
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict

from checks.common import Data, Result, body


def giveaway(data: Data) -> Result:
    texts, labels, groups = [], [], []
    places = {
        (r["kind"], data.bucket(r), r.get("source") if r["kind"] == "message" else "")
        for r in data.corpus
        if data.planted(r)
    }
    for record in data.corpus:
        place = (record["kind"], data.bucket(record), record.get("source") if record["kind"] == "message" else "")
        if place not in places:
            continue
        texts.append(body(record["text"]))
        labels.append(1 if data.planted(record) else 0)
        groups.append(f"mail.{data.bucket(record)}" if record["kind"] == "mail" else record["kind"])
    numbers = {}
    problems = []
    for kind in [*sorted(set(groups)), "all"]:
        idx = [i for i, g in enumerate(groups) if kind in ("all", g)]
        y = [labels[i] for i in idx]
        if sum(y) < 10 or len(y) - sum(y) < 10:
            numbers[kind] = "too few planted records to test"
            continue
        x = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), min_df=2, sublinear_tf=True).fit_transform(
            [texts[i] for i in idx]
        )
        folds = StratifiedKFold(n_splits=5, shuffle=True, random_state=7)
        proba = cross_val_predict(
            LogisticRegression(max_iter=2000, class_weight="balanced"), x, y, cv=folds, method="predict_proba"
        )[:, 1]
        auc = roc_auc_score(y, proba)
        numbers[kind] = round(float(auc), 3)
        if auc > 0.70:
            problems.append(f"{kind}: planted records told apart with AUC {auc:.2f}, above 0.70")
    return Result("style.giveaway", not problems, f"AUC all kinds {numbers.get('all')}", problems, numbers)


def tokens(data: Data) -> Result:
    enc = tiktoken.get_encoding("o200k_base")
    total = sum(len(enc.encode(r["text"])) for r in data.corpus)
    chars = sum(len(r["text"]) for r in data.corpus)
    return Result(
        "tokens",
        True,
        f"{total:,} o200k tokens, {chars:,} characters",
        [],
        {"tokens": total, "characters": chars, "rule": "fails only at 10x and 100x (design 4.6)"},
        fails=False,
    )


LEAK = re.compile(
    r"\bt\d{5}\b|\bb\d{4}\b|\b[ab]\d{2}-[et]\d\b|keys\.json|roles\.json|specs\.jsonl|\bplant\b", re.IGNORECASE
)


def leaks(data: Data) -> Result:
    keys = {k["id"] for k in data.keys}
    world_keys = (
        {p["key"] for p in data.world["people"]}
        | {p["key"] for p in data.world["projects"]}
        | {c["key"] for c in data.world["chats"]}
    )
    problems = []
    for record in data.corpus:
        visible = " ".join(
            [
                record["text"],
                record.get("source") or "",
                record.get("thread") or "",
                record.get("author") or "",
                *map(str, record["metadata"].values()),
            ]
        )
        if LEAK.search(visible):
            problems.append(f"{record['id']}: generator marker {LEAK.search(visible).group(0)!r}")
        words = set(re.findall(r"\b[a-z_]{4,}\b", visible))
        hit = sorted(words & (world_keys | keys))
        if hit and len(problems) < 30:
            problems.append(f"{record['id']}: plan key {hit[0]!r} in visible fields")
    return Result("leaks", not problems, f"{len(problems)} leaks", problems[:30])

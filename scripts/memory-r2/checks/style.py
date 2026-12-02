"""Can a classifier tell planted records from noise of the same kind by their words? One writer wrote all of them
from one prompt, so it should not (RISK-27). Also the corpus size in tokens, and generator ids leaking into data."""

from __future__ import annotations

import re

import tiktoken
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict

from checks.chatstyle import message_text
from checks.common import Data, Result, body

MEDIA_ENTRY = re.compile(r"\[[^\]]*\]")


def media_only(record: dict) -> bool:
    """A chat entry with no text of its own (a photo, a sticker, a voice note): nothing for a text classifier."""
    if record["kind"] != "message":
        return not body(record["text"]).strip()
    return not MEDIA_ENTRY.sub("", message_text(record["text"])).strip()


def group_of(data: Data, record: dict) -> str:
    return f"mail.{data.bucket(record)}" if record["kind"] == "mail" else record["kind"]


def auc_by_group(rows: list[tuple[str, str, int]]) -> dict[str, float | str]:
    numbers: dict[str, float | str] = {}
    for name in [*sorted({g for g, _, _ in rows}), "all"]:
        idx = [i for i, (g, _, _) in enumerate(rows) if name in ("all", g)]
        y = [rows[i][2] for i in idx]
        if sum(y) < 10 or len(y) - sum(y) < 10:
            numbers[name] = f"too few to test ({sum(y)} positive, {len(y) - sum(y)} negative)"
            continue
        x = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), min_df=2, sublinear_tf=True).fit_transform(
            [rows[i][1] for i in idx]
        )
        folds = StratifiedKFold(n_splits=5, shuffle=True, random_state=7)
        proba = cross_val_predict(
            LogisticRegression(max_iter=2000, class_weight="balanced"), x, y, cv=folds, method="predict_proba"
        )[:, 1]
        numbers[name] = round(float(roc_auc_score(y, proba)), 3)
    return numbers


def giveaway(data: Data) -> Result:
    """Design 14 (Amendment A1), fixed before the first measurement of the ledger data:
    - primary: evidence and traps against all other records of the same kind, AUC at most 0.70;
    - matched: evidence against non-key records of the same kind that also carry a ledger event, AUC at most 0.70;
    - media-only and empty-text records are left out of both and counted apart.
    Amendment A2 (owner, NEED-183 A): the matched form decides; the primary form is reported next to it, not gated.
    Amendment A3 (owner, NEED-184, 2026-11-30): neither form gates. Key records may differ in style, as real ones do;
    both forms are reported so a reader sees how far they stand out.
    Mail is split into human and automated mail, as both are their own kind of text."""
    primary, matched, left_out = [], [], 0
    for record in data.corpus:
        if media_only(record):
            left_out += 1
            continue
        role = data.roles[record["id"]]
        group, text = group_of(data, record), body(record["text"])
        primary.append((group, text, 1 if role["role"] != "noise" else 0))
        if role["role"] == "evidence":
            matched.append((group, text, 1))
        elif role["role"] == "noise" and role.get("events"):
            matched.append((group, text, 0))
    numbers = {
        "primary": auc_by_group(primary),
        "matched": auc_by_group(matched),
        "left out (media-only or empty text)": left_out,
    }
    above = {
        form: [
            f"{form} {group}: AUC {auc:.2f}, above 0.70"
            for group, auc in numbers[form].items()
            if isinstance(auc, float) and auc > 0.70
        ]
        for form in ("primary", "matched")
    }
    numbers["matched above 0.70 (reported, not gated: A3)"] = above["matched"]
    numbers["primary above 0.70 (reported, not gated: A2)"] = above["primary"]
    untested = sorted(
        f"{form} {group}"
        for form in ("primary", "matched")
        for group, auc in numbers[form].items()
        if isinstance(auc, str)
    )
    numbers["not tested (too few records)"] = untested
    summary = f"primary {numbers['primary'].get('all')}, matched {numbers['matched'].get('all')} (all kinds)"
    summary += f"; {len(untested)} groups not tested" if untested else ""
    return Result("style.giveaway", False, summary, [], numbers, fails=False)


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

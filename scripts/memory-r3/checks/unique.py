"""U1 duplicates (exact and MinHash near-duplicates, templated kinds exempt) and T2 at corpus level: no generator id
or internal hash in anything a contestant sees (DESIGN §8, runbook §1)."""

from __future__ import annotations

import re
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from wcatbench.datasets.memory_r3.questions.data import Round, group_of

from .common import config, load, result, write

PRIME = (1 << 61) - 1
TEXT_FILES = {".json", ".txt", ".vtt", ".md", ".csv", ".ics", ".mbox", ".eml"}
WORDS = re.compile(r"[a-z0-9]+")


def exempt(record: dict[str, Any]) -> bool:
    """Templated automated mail, calendar series and script-made rows repeat by nature (§8 U1)."""
    return group_of(record) in ("mail.auto", "calendar", "payment", "call")


def shingles(text: str) -> set[str]:
    words = WORDS.findall(text.lower())
    return {" ".join(words[i : i + 3]) for i in range(max(1, len(words) - 2))}


def minhash(items: set[str], a: np.ndarray, b: np.ndarray) -> np.ndarray:
    hashes = np.array([zlib.crc32(s.encode()) for s in items] or [0], dtype=np.uint64)
    return ((np.outer(hashes, a) + b) % PRIME).min(axis=0)


def same_family(x: dict[str, Any], y: dict[str, Any]) -> bool:
    """Version chains and declared copies are near-duplicates on purpose (S11)."""
    mx, my = x.get("metadata") or {}, y.get("metadata") or {}
    chain = mx.get("version_chain") and mx.get("version_chain") == my.get("version_chain")
    return bool(chain or mx.get("copy_of") in (y["id"], my.get("copy_of") or None) or my.get("copy_of") == x["id"])


def u1(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    rules = config()["U1"]
    problems = []
    ids = Counter(r["id"] for r in data.corpus)
    if any(n > 1 for n in ids.values()):
        problems.append(f"{sum(n > 1 for n in ids.values())} duplicate record ids")
    rows = [r for r in data.corpus if not exempt(r)]
    bodies = [str(r.get("text") or "").strip().lower() for r in rows]
    long = Counter(b for b in bodies if len(b) >= rules["short"])
    exact = sum(n - 1 for n in long.values() if n > 1)
    if rows and exact / len(rows) > rules["max_exact_share"]:
        problems.append(f"exact duplicates {exact} ({exact / len(rows):.1%}) above {rules['max_exact_share']:.0%}")
    rng = np.random.default_rng(11)
    a = rng.integers(1, PRIME, rules["num_perm"], dtype=np.uint64)
    b = rng.integers(0, PRIME, rules["num_perm"], dtype=np.uint64)
    rows_per_band = rules["num_perm"] // rules["bands"]
    by_kind: dict[str, list[int]] = defaultdict(list)
    sets: dict[int, set[str]] = {}
    buckets: dict[tuple[str, int, bytes], list[int]] = defaultdict(list)
    for i, (record, body) in enumerate(zip(rows, bodies, strict=True)):
        if len(body) < rules["near_min_chars"]:
            continue
        kind = group_of(record)
        by_kind[kind].append(i)
        sets[i] = shingles(body)
        signature = minhash(sets[i], a, b)
        for band in range(rules["bands"]):
            buckets[(kind, band, signature[band * rows_per_band : (band + 1) * rows_per_band].tobytes())].append(i)
    near: dict[str, set[int]] = defaultdict(set)
    examples = []
    checked: set[tuple[int, int]] = set()
    for (kind, _, _), members in buckets.items():
        for x in range(len(members)):
            for y in range(x + 1, len(members)):
                pair = (members[x], members[y])
                if pair in checked:
                    continue
                checked.add(pair)
                sa, sb = sets[pair[0]], sets[pair[1]]
                if len(sa & sb) / max(1, len(sa | sb)) >= rules["near_jaccard"] and not same_family(
                    rows[pair[0]], rows[pair[1]]
                ):
                    near[kind].update(pair)
                    if len(examples) < 10:
                        examples.append(f"{kind}: {rows[pair[0]]['id']} ~ {rows[pair[1]]['id']}")
    for kind, hit in near.items():
        total = sum(1 for r in rows if group_of(r) == kind)
        if hit and len(hit) / total > rules["max_near_share"]:
            problems.append(f"near-duplicates in {kind}: {len(hit)} of {total} above {rules['max_near_share']:.0%}")
    value = {
        "exact": exact,
        "near_by_kind": {k: len(v) for k, v in near.items()},
        "examples": examples,
        "exempt": len(data.corpus) - len(rows),
    }
    return write(data, result("U1", not problems, rules, value, len(rows), problems))


MARKER = re.compile(
    r"\bu-[a-z]+-\d+\b|\bwording_hint\b|\bkey_eligible\b|\bledger\.jsonl\b|\bspecs\.jsonl\b|\btags\.jsonl\b|"
    r"\bclosed-world\.json\b|\bsealed/|\bheldout\b",
    re.I,
)


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [str(value)] if value is not None else []


def internal_ids(data: Round) -> set[str]:
    """Ids only the generator knows: record ids, unit ids, fact and arc ids, world ids that carry a digit or a
    separator (a plain-word id like "kate" would match ordinary text)."""
    ids = {r["id"] for r in data.corpus} | set(data.units) | set(data.facts)
    ids |= {str(f.get("arc")) for f in data.ledger if f.get("arc")}
    ids |= {key for key in data.entities if re.search(r"[\d_]", key)}
    return {i for i in ids if len(i) >= 4}


T2_EXEMPT = frozenset({"copy_of"})
T2_SKIP_FILES = frozenset({"imports.json"})
TOKEN = re.compile(r"[A-Za-z0-9_-]{4,}")
PART = re.compile(r"[A-Za-z0-9]{4,}")


def tokens(blob: str) -> set[str]:
    """Whole tokens ("u-message-12", "f_01") and the parts between separators, so an id glued into a name
    ("budget-84d01f3b1e") is found too."""
    return set(TOKEN.findall(blob)) | set(PART.findall(blob))


def t2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    ids = internal_ids(data)
    problems = []
    for record in data.corpus:
        visible = [str(record.get("text") or ""), str(record.get("author") or ""), str(record.get("source") or "")]
        # copy_of holds a record id by lead ruling (2026-12-04): internal, never written into a native file, which
        # the scan below still covers.
        visible += _strings({k: v for k, v in (record.get("metadata") or {}).items() if k not in T2_EXEMPT})
        blob = "\n".join(visible)
        found = MARKER.search(blob)
        if found:
            problems.append(f"{record['id']}: generator marker {found.group(0)!r}")
        hit = sorted(tokens(blob) & ids)
        if hit:
            problems.append(f"{record['id']}: internal id in a visible field")
    native = data.root / "native" / data.size
    files = 0
    if native.exists():
        for path in native.rglob("*"):
            files += 1
            rel = str(path.relative_to(native))
            # imports.json is wcat-b's import manifest. The harness view (memory_r3.link_view, feat/memory-r3-harness)
            # leaves it out of what the ceiling and memory-bank-src mount, and its own test guards that.
            if rel in T2_SKIP_FILES:
                continue
            if MARKER.search(rel) or tokens(rel) & ids:
                problems.append(f"native path {rel}: generator id in the name")
            # The ceiling row mounts native/<size> whole, so every text file there is visible.
            if path.is_file() and path.suffix.lower() in TEXT_FILES and path.stat().st_size <= 50_000_000:
                body = path.read_text(errors="ignore")
                if MARKER.search(body) or tokens(body) & ids:
                    problems.append(f"native file {rel}: generator id in its content")
    value = {"internal_ids": len(ids), "native_files": files}
    return write(data, result("T2", not problems, 0, value, len(data.corpus), problems))

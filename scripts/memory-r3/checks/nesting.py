"""N1-N5, the nesting checks (DESIGN §2.2, §8): records added at 10x never state a key's subject + attribute, never
correct or cancel a key, nothing is dated after the as-of date, earlier-message neighbours stay as they were, and
closed-world answers are equal at both sizes. N1's attribute and embedding hits are candidates for the key audit at
10x (`checks/10x/N1-candidates.json`); tag and value hits fail at once."""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404  # fixed argv
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from wcatbench.datasets.memory_r3.questions import text
from wcatbench.datasets.memory_r3.questions.data import AS_OF, LONDON, Round, visible_text, when

from .answers import Index, chain_records
from .common import REPO, config, heldout_ids, load, result, write

CHANGE_WORDS = re.compile(
    r"\b(cancel+ed|cancel+ing|called off|postponed|moved to|rescheduled|pushed back|brought forward|"
    r"actually it'?s|correction|sorry,? (?:i meant|it'?s|that should)|scrap that|no longer)\b",
    re.I,
)


def added(data: Round) -> list[dict[str, Any]]:
    small = data.root / "corpus" / "1x" / "corpus.jsonl"
    old = (
        {json.loads(line)["id"] for line in small.read_text().splitlines() if line.strip()} if small.exists() else set()
    )
    return [r for r in data.corpus if r["id"] not in old]


def _need_10x(data: Round, check: str) -> dict[str, Any] | None:
    if data.size != "10x":
        return write(data, result(check, False, 0, None, 0, [], skipped="needs 10x (1x has nothing added)"))
    return None


def embedding_screen(
    queries: dict[str, str], passages: dict[str, str], rules: dict[str, Any]
) -> dict[str, list[list[Any]]]:
    """Runs embed_screen.py inside bubblewrap with no network namespace route, so the model cannot send anything."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bwrap is not installed: the embedding screen runs only with the network cut off")
    with tempfile.TemporaryDirectory(prefix="r3-embed-") as tmp:
        folder = Path(tmp)
        (folder / "in.json").write_text(
            json.dumps(
                {
                    "queries": queries,
                    "passages": passages,
                    "threshold": rules["embedding_threshold"],
                    "top_k": rules["embedding_top_k"],
                }
            )
        )
        # A fresh tmpfs over the sandbox's /tmp, not a path this process writes to.
        argv = [
            bwrap, "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp",  # noqa: S108
            "--bind", str(folder), str(folder),
            "--setenv", "ORT_DISABLE_TELEMETRY", "1",
            sys.executable, "-I", str(REPO / "scripts" / "memory-r3" / "embed_screen.py"),
            rules["model"], str(folder / "in.json"), str(folder / "out.json"),
        ]  # fmt: skip
        subprocess.run(argv, check=True, capture_output=True, timeout=7200)  # noqa: S603  # nosec B603
        return dict(json.loads((folder / "out.json").read_text()))


def n1(size_dir: Path, sealed_dir: Path, embed: bool = True) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    skip = _need_10x(data, "N1")
    if skip:
        return skip
    rules = config()["N1"]
    index = Index(data)
    new = added(data)
    new_ids = {r["id"] for r in new}
    keys = data.key_facts()
    key_pairs = {(f.get("subject"), f.get("attribute")) for f in keys}
    problems, candidates = [], []
    weak: Counter[str] = Counter()
    for rid in new_ids:
        for fid, _role in data.tags_by_record.get(rid, []):
            fact = data.facts.get(fid, {})
            if (fact.get("subject"), fact.get("attribute")) in key_pairs:
                problems.append(f"{rid}: added record tagged with {fid}, a key's subject + attribute")
    for fact in keys:
        subject = str(fact.get("subject"))
        near = index.mentioning(subject) & new_ids
        allowed = chain_records(data, fact)
        attribute = set(text.stems(str(fact.get("attribute") or "").replace("_", " ")))
        for fid in data.related_facts(fact):
            kind = (data.facts[fid].get("value") or {}).get("type")
            for forms in data.value_forms(data.facts[fid]):
                strong = [f for f in forms if not text.weak(f)]
                for rid in near - allowed:
                    if strong and index.holds(rid, strong):
                        # Amendments 2026-12-04: a status word, a date, a first name alone or "half 7" names
                        # nothing on its own (A1's rule).
                        if index.sentence_only(rid, kind, forms) and not index.same_sentence(rid, subject, strong):
                            weak[fact["fact"]] += 1
                            continue
                        problems.append(
                            f"{rid}: added record holds {forms[0]!r} with subject {subject} ({fact['fact']})"
                        )
        for rid in near - allowed:
            if attribute and attribute <= data.stems_of(data.records[rid]):
                candidates.append({"fact": fact["fact"], "record": rid, "screen": "alias+attribute"})
    embedded = "off"
    if embed and keys and new:
        queries = {
            f["fact"]: " ".join(
                [
                    data.subject_names(str(f.get("subject")))[0],
                    str(f.get("attribute") or "").replace("_", " "),
                    " / ".join(x[0] for x in data.value_forms(f)),
                ]
            )
            for f in keys
        }
        passages = {r["id"]: visible_text(r)[:2000] for r in new}
        hits = embedding_screen(queries, passages, rules)
        for fid, rows in hits.items():
            candidates += [{"fact": fid, "record": rid, "screen": "embedding", "cosine": cos} for rid, cos in rows]
        embedded = f"{len(passages)} added records against {len(queries)} key facts"
    sealed_dir = data.sealed / "checks" / data.size
    audited: dict[str, Any] = {}
    for folder in (data.checks_dir, sealed_dir):
        path = folder / "N1-audit.json"
        audited |= json.loads(path.read_text()) if path.exists() else {}
    for row in candidates:
        verdict = audited.get(f"{row['fact']}:{row['record']}")
        row["audit"] = verdict
        if verdict == "yes":
            problems.append(f"{row['record']}: the auditor found it states {row['fact']}")
    # A held-out fact paired with a record is a piece of its key: those rows go to sealed/, mode 600.
    hidden = heldout_ids(data)
    data.checks_dir.mkdir(parents=True, exist_ok=True)
    (data.checks_dir / "N1-candidates.json").write_text(
        json.dumps([c for c in candidates if c["fact"] not in hidden], indent=1)
    )
    sealed_rows = [c for c in candidates if c["fact"] in hidden]
    if sealed_rows:
        sealed_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = sealed_dir / "N1-candidates.json"
        path.write_text(json.dumps(sealed_rows, indent=1))
        path.chmod(0o600)
    value = {
        "added_records": len(new),
        "candidates_for_audit": len(candidates),
        "audited": sum(1 for c in candidates if c["audit"]),
        "embedding": embedded,
        "weak_text_hits (reported)": sum(weak.values()),
        # Per key for open facts; held-out keys show as one total (their fact ids stay sealed).
        "weak_text_hits_by_key (reported)": {f: n for f, n in sorted(weak.items()) if f not in hidden},
        "weak_text_hits_heldout (reported)": sum(n for f, n in weak.items() if f in hidden),
    }
    return write(
        data,
        result(
            "N1",
            not problems,
            {"tags": 0, "alias+value": 0, "audited yes": 0, "embedding": rules},
            value,
            len(new),
            problems,
        ),
    )


def n2(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    skip = _need_10x(data, "N2")
    if skip:
        return skip
    index = Index(data)
    new_ids = {r["id"] for r in added(data)}
    keys = data.key_facts()
    key_ids = {f["fact"] for f in keys}
    problems, words = [], 0
    for fact in data.ledger:
        links = fact.get("supersedes")
        links = links if isinstance(links, list) else [links] if links else []
        statements = [s for s in fact.get("statements") or [] if s.get("unit") in data.units]
        only_new = statements and all("1x" not in (data.units[s["unit"]].get("sizes") or []) for s in statements)
        if only_new and (
            set(links) & key_ids or (fact.get("status") in ("cancelled", "disputed") and fact["fact"] in key_ids)
        ):
            problems.append(f"{fact['fact']}: a correction or cancellation stated only in added units")
    for rid in new_ids:
        for fid, role in data.tags_by_record.get(rid, []):
            if role in ("corrects", "contradicts") and (
                fid in key_ids or set(data.related_facts(data.facts.get(fid, {"fact": fid}))) & key_ids
            ):
                problems.append(f"{rid}: added record {role} {fid}")
    for fact in keys:
        for rid in index.mentioning(str(fact.get("subject"))) & new_ids:
            if CHANGE_WORDS.search(visible_text(data.records[rid])):
                words += 1
    value = {"added_with_change_words_on_a_key_subject (reported, for the audit)": words}
    return write(data, result("N2", not problems, 0, value, len(new_ids), problems))


def n3(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    problems = [f"{r['id']}: {r['timestamp']} after the as-of date" for r in data.corpus if when(r) > AS_OF]
    for unit in data.planned_units:
        for slot in unit.get("slots") or []:
            if slot.get("time") and datetime.fromisoformat(slot["time"]) > AS_OF:
                problems.append(f"{unit['unit']}/{slot.get('slot')}: planned after the as-of date")
    return write(
        data, result("N3", not problems, AS_OF.isoformat(), {"records": len(data.corpus)}, len(data.corpus), problems)
    )


def thread_of(record: dict[str, Any]) -> str | None:
    """A real thread: a Slack thread (thread_ts) or a mail thread. Chats without threads have none."""
    native = (record.get("metadata") or {}).get("native") or {}
    if native.get("thread_ts"):
        return str(native["thread_ts"])
    if record.get("kind") == "mail" and record.get("thread"):
        return str(record["thread"])
    return None


def day_of(record: dict[str, Any]) -> str:
    return when(record).astimezone(LONDON).date().isoformat()


def n4(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    skip = _need_10x(data, "N4")
    if skip:
        return skip
    small = data.other_size("1x")
    problems = []
    by_unit_small: dict[str, set[str]] = {}
    for record in small.corpus:
        by_unit_small.setdefault(str(record.get("unit")), set()).add(record["id"])
    by_unit_big: dict[str, set[str]] = {}
    for record in data.corpus:
        by_unit_big.setdefault(str(record.get("unit")), set()).add(record["id"])
    for unit, ids in by_unit_small.items():
        if by_unit_big.get(unit, set()) != ids:
            problems.append(f"unit {unit}: records differ between 1x and 10x")
    new = added(data)
    for fact in data.key_facts():
        rids = data.records_by_fact.get(fact["fact"], [])
        sources: dict[str, list[dict[str, Any]]] = {}
        for rid in rids:
            record = data.records[rid]
            sources.setdefault(f"{record.get('sub')}/{record.get('source')}", []).append(record)
        for source, said in sources.items():
            if len(said) < 2:
                continue
            lo, hi = min(when(r) for r in said), max(when(r) for r in said)
            threads = {thread_of(r) for r in said}
            shared = next(iter(threads)) if len(threads) == 1 else None
            days = {day_of(r) for r in said}
            # Amendment 2026-12-04: only the key's own conversation counts: its thread when the statements share one,
            # else the same chat on a day a statement was made. Channel traffic on other days is ordinary 10x growth.
            between = [
                r["id"]
                for r in new
                if f"{r.get('sub')}/{r.get('source')}" == source
                and lo < when(r) < hi
                and (thread_of(r) == shared if shared else day_of(r) in days)
            ]
            if between:
                problems.append(f"{fact['fact']}: {len(between)} added records between its statements in {source}")
    return write(data, result("N4", not problems, 0, {"units_1x": len(by_unit_small)}, len(by_unit_small), problems))


def n5(size_dir: Path, sealed_dir: Path) -> dict[str, Any]:
    data = load(size_dir, sealed_dir)
    skip = _need_10x(data, "N5")
    if skip:
        return skip
    problems = []
    eligible = 0
    for fid, entry in data.closed_world.items():
        answers = entry.get("answers") or {}
        if not entry.get("eligible", True):
            continue
        eligible += 1
        if "1x" not in answers or "10x" not in answers:
            problems.append(f"{fid}: closed-world answer missing for a size")
        elif answers["1x"] != answers["10x"]:
            problems.append(f"{fid}: closed-world answer differs between 1x and 10x")
    return write(data, result("N5", not problems, 0, {"closed_world_keys": eligible}, eligible, problems))

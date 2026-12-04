"""The question pipeline, one step per command (DESIGN §6, §7.2, G9-G10):

    pick      seeded arc partition and plan of both sets (writes sealed/partition.json)
    write     question writer per set (dev: Codex, held-out: Claude)
    errors    the third call: typos, speech-to-text errors, misremembering
    gate      BM25 gate at a size, ranks before and after the error pass, rewrites up to 20 %
    audit     key audit by the other family at a size
    replace   draw spare items for questions the audit rejected (then write, errors, gate, audit again)
    finalize  questions.json, key.json, keys.json (and variants.json for dev) in the v2 shape
    seal      held-out files mode 600, their sha256 in questions/heldout-seal.json

Every step resumes: an LLM reply already on disk is reused, so a step can be run again after a stop.
"""

from __future__ import annotations

import hashlib
import json
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3.questions import audit as key_audit
from wcatbench.datasets.memory_r3.questions import gate as bm25_gate
from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions import picker, writer
from wcatbench.datasets.memory_r3.questions.data import Round, size_dir

BATCH = 20
AUDIT_WORKERS = 5


def set_dir(root: Path, part: str) -> Path:
    return root / "questions" / "dev" if part == "dev" else root / "sealed" / "heldout"


def private(part: str) -> bool:
    return part == "heldout"


def save(path: Path, value: Any, sealed: bool) -> None:
    if sealed:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str) + "\n")
    if sealed:
        path.chmod(0o600)


def load_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text()) if path.exists() else default


def round_data(root: Path, size: str = "1x") -> Round:
    return Round.load(size_dir(root, size), root / "sealed")


def ledger(root: Path) -> llm.Ledger:
    return llm.Ledger(root / "usage.csv")


def pick(root: Path, seed: int, answerable: dict[str, int] | None = None) -> dict[str, Any]:
    """`answerable` sets each set's answerable count; the held-out count is still open with the owner."""
    data = round_data(root)
    plan = picker.build(data, seed, answerable)
    save(root / "sealed" / "partition.json", plan["partition"], sealed=True)
    for part in ("dev", "heldout"):
        items = plan["sets"][part] + (plan["variants"] if part == "dev" else [])
        save(set_dir(root, part) / "plan.json", {"seed": seed, "items": items}, sealed=private(part))
    counts = {p: sum(1 for v in plan["partition"].values() if v == p) for p in ("dev", "heldout", "spare")}
    report = {
        "seed": seed,
        "answerable_asked": answerable or "design default",
        "arcs": counts,
        "shortfall": plan["shortfall"],
        "items": {p: len(plan["sets"][p]) for p in plan["sets"]},
        "variants": len(plan["variants"]),
    }
    save(root / "questions" / "pick-report.json", report, sealed=False)
    return report


def items_of(root: Path, part: str) -> list[dict[str, Any]]:
    return list(load_json(set_dir(root, part) / "plan.json", {"items": []})["items"])


def write(root: Path, part: str, style_cards: Path, caller: writer.Caller = writer.call) -> dict[str, Any]:
    data = round_data(root)
    folder = set_dir(root, part)
    items = items_of(root, part)
    drafts: dict[str, str] = load_json(folder / "draft.json", {})
    todo = [i for i in items if i["id"] not in drafts]
    style = writer.cards(style_cards, part)
    family = writer.FAMILY[part]["write"]
    for n in range(0, len(todo), BATCH):
        batch = todo[n : n + BATCH]
        prompt = writer.question_prompt(data, part, batch, style)
        got = writer.ask(
            family,
            prompt,
            ledger(root),
            f"r3-q-{part}-write",
            private(part),
            folder / "raw" / f"write-{batch[0]['id']}.txt",
            caller,
        )
        drafts |= {k: v for k, v in got.items() if k in {i["id"] for i in batch}}
        save(folder / "draft.json", drafts, private(part))
    return {"set": part, "written": len(drafts), "of": len(items), "writer": family}


def errors(root: Path, part: str, caller: writer.Caller = writer.call) -> dict[str, Any]:
    folder = set_dir(root, part)
    items = items_of(root, part)
    drafts: dict[str, str] = load_json(folder / "draft.json", {})
    final: dict[str, str] = load_json(folder / "errors.json", {})
    family = writer.FAMILY[part]["write"]
    needs = [i for i in items if i["id"] in drafts and i["id"] not in final and _has_errors(i)]
    for item in items:
        if item["id"] in drafts and item["id"] not in final and not _has_errors(item):
            final[item["id"]] = drafts[item["id"]]
    for n in range(0, len(needs), BATCH):
        batch = needs[n : n + BATCH]
        prompt = writer.error_prompt(drafts, batch)
        got = writer.ask(
            family,
            prompt,
            ledger(root),
            f"r3-q-{part}-errors",
            private(part),
            folder / "raw" / f"errors-{batch[0]['id']}.txt",
            caller,
        )
        final |= {i["id"]: got.get(i["id"], drafts[i["id"]]) for i in batch}
    save(folder / "errors.json", final, private(part))
    return {"set": part, "with_errors": len(needs), "final": len(final)}


def _has_errors(item: dict[str, Any]) -> bool:
    flags = item.get("flags") or {}
    return bool(flags.get("typo") or flags.get("misremembered") or item.get("form") == "dictation")


def build_keys(data: Round, root: Path, part: str) -> list[dict[str, Any]]:
    folder = set_dir(root, part)
    drafts: dict[str, str] = load_json(folder / "draft.json", {})
    final: dict[str, str] = load_json(folder / "errors.json", {})
    rejected = set(load_json(folder / "rejected.json", []))
    out = []
    for item in items_of(root, part):
        if item["id"] not in final or item["id"] in rejected:
            continue
        key = qkeys.unanswerable_key(data, item) if item["v3_type"] == "unanswerable" else qkeys.key_for(data, item)
        key |= {
            "text": final[item["id"]],
            "text_pre_error": drafts.get(item["id"]),
            "form": item.get("form"),
            "flags": item.get("flags"),
            "variant_of": item.get("variant_of"),
        }
        out.append(key)
    return out


def gate(root: Path, part: str, size: str, caller: writer.Caller = writer.call) -> dict[str, Any]:
    """Measure; at 1x, if the set fails, rewrite the worst questions (at most 20 % of the set, once) and measure
    again. The rewritten ids are kept and reported apart."""
    data = round_data(root, size)
    folder = set_dir(root, part)
    keys = [k for k in build_keys(data, root, part) if not k.get("variant_of")]
    result = bm25_gate.evaluate(data, keys)
    rewritten: list[str] = load_json(folder / "rewritten.json", [])
    if not result["set"]["pass"] and size == "1x" and not rewritten:
        cap = int(bm25_gate.RULES["rewrite_cap"] * len(result["questions"]))
        chosen = bm25_gate.worst(result["questions"], cap)
        if chosen:
            items = {i["id"]: i for i in items_of(root, part)}
            texts = load_json(folder / "draft.json", {})
            avoid = {q: result["questions"][q]["post"]["rare"] + result["questions"][q]["pre"]["rare"] for q in chosen}
            prompt = writer.rewrite_prompt(texts, avoid, [items[q] for q in chosen])
            got = writer.ask(
                writer.FAMILY[part]["write"],
                prompt,
                ledger(root),
                f"r3-q-{part}-rewrite",
                private(part),
                folder / "raw" / "rewrite.txt",
                caller,
            )
            texts |= {q: got[q] for q in chosen if q in got}
            save(folder / "draft.json", texts, private(part))
            final = load_json(folder / "errors.json", {})
            for q in chosen:
                final.pop(q, None)
            save(folder / "errors.json", final, private(part))
            errors(root, part, caller)
            rewritten = [q for q in chosen if q in got]
            save(folder / "rewritten.json", rewritten, private(part))
            keys = [k for k in build_keys(data, root, part) if not k.get("variant_of")]
            result = bm25_gate.evaluate(data, keys)
    kept = {q: r for q, r in result["questions"].items() if q not in rewritten}
    result["rewritten"] = {
        "ids": rewritten,
        "count": len(rewritten),
        "rest_of_set": bm25_gate.verdict(kept, bm25_gate.RULES),
        "rewritten_subset": bm25_gate.verdict(
            {q: r for q, r in result["questions"].items() if q in rewritten}, bm25_gate.RULES
        ),
    }
    save(folder / f"gate-{size}.json", result, private(part))
    totals = {"set": part, "size": size, "verdict": result["set"], "rewritten": len(rewritten)}
    if private(part):
        totals["verdict"] = {k: v for k, v in result["set"].items() if k != "problems"} | {
            "problems": len(result["set"]["problems"])
        }
    save(root / "questions" / f"{part}-gate-{size}.json", totals, sealed=False)
    return totals


def audit(root: Path, part: str, size: str, caller: writer.Caller = writer.call) -> dict[str, Any]:
    data = round_data(root, size)
    folder = set_dir(root, part)
    keys = build_keys(data, root, part)
    bm25 = bm25_gate.index(data)
    family = writer.FAMILY[part]["audit"]
    done: dict[str, Any] = load_json(folder / f"audit-{size}.json", {})

    def one(key: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        prompt, tokens = key_audit.prompt(data, bm25, key)
        raw = folder / "raw" / f"audit-{size}-{key['id']}.txt"
        if raw.exists():
            reply = raw.read_text()
        else:
            reply = caller(family, prompt, ledger(root), f"r3-q-{part}-audit-{size}", private(part))
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(reply)
            if private(part):
                raw.chmod(0o600)
        return key["id"], key_audit.verdict(reply) | {"input_tokens": tokens}

    todo = [k for k in keys if k["id"] not in done]
    with ThreadPoolExecutor(AUDIT_WORKERS) as pool:
        for qid, row in pool.map(one, todo):
            done[qid] = row
            save(folder / f"audit-{size}.json", done, private(part))
    problems = [q for q, r in done.items() if r.get("problem")]
    totals = {"set": part, "size": size, "audited": len(done), "problems": len(problems), "auditor": family}
    if size == "10x":
        totals["drop_rule"] = "held-out keys that break at 10x are dropped from the 10x analysis, never rewritten"
    save(root / "questions" / f"{part}-audit-{size}.json", totals, sealed=False)
    return totals


def replace(root: Path, part: str, seed: int) -> dict[str, Any]:
    """Questions whose 1x audit found a real second answer are rejected; a spare fact of the same type, from a spare
    arc, takes each one's place in the plan (a held-out arc never lends a fact to dev, and the reverse)."""
    data = round_data(root)
    folder = set_dir(root, part)
    verdicts = load_json(folder / "audit-1x.json", {})
    rejected = set(load_json(folder / "rejected.json", []))
    items = items_of(root, part)
    by_id = {i["id"]: i for i in items}
    bad = [
        q
        for q, r in verdicts.items()
        if r.get("problem") and not r.get("alternative_is_wrong") and q not in rejected and q in by_id
    ]
    parts = load_json(root / "sealed" / "partition.json", {})
    used = {i.get("fact") for i in items}
    pool = [c for c in picker.candidates(data) if parts.get(c["arc"]) == "spare" and c["fact"] not in used]
    rng = random.Random(seed + 9)  # noqa: S311  # nosec B311  # seeded ids, not a secret
    added = []
    for qid in bad:
        old = by_id[qid]
        match = [c for c in pool if old["v3_type"] in c["types"]]
        rejected.add(qid)
        if not match or old["v3_type"] == "unanswerable":
            continue
        cand = match[0]
        pool.remove(cand)
        new = {
            "id": f"q{rng.getrandbits(32):08x}",
            "fact": cand["fact"],
            "arc": cand["arc"],
            "v3_type": old["v3_type"],
            "form": old.get("form"),
            "flags": old.get("flags"),
            "replaces": qid,
            "profile": {k: cand[k] for k in ("evidence", "kinds", "accounts", "second", "both", "age_days")},
        }
        items.append(new)
        parts[cand["arc"]] = part
        added.append(new["id"])
    save(folder / "rejected.json", sorted(rejected), private(part))
    save(folder / "plan.json", {"seed": seed, "items": items}, private(part))
    save(root / "sealed" / "partition.json", parts, sealed=True)
    return {"set": part, "rejected": len(bad), "replaced": len(added)}


def finalize(root: Path, part: str) -> dict[str, Any]:
    data = round_data(root)
    folder = set_dir(root, part)
    keys = build_keys(data, root, part)
    verdicts = load_json(folder / "audit-1x.json", {})
    gate_rows = load_json(folder / "gate-1x.json", {}).get("questions", {})
    for key in keys:
        row = verdicts.get(key["id"]) or {}
        if row.get("problem") and row.get("alternative_is_wrong"):
            extra = [r for r in row.get("records") or [] if r in data.records and r not in key["evidence"]]
            key["traps"] += extra
            key["trap_kinds"] += ["audit"] * len(extra)
            key["judge_rules"].append(f"Wrong reading to reject: {row.get('alternative')}")
        key["bm25"] = gate_rows.get(key["id"])
    main = [k for k in keys if not k.get("variant_of")]
    variants = [k for k in keys if k.get("variant_of")]
    questions = [{"id": k["id"], "text": k["text"], "category": k["type"]} for k in main]
    answer_keys = [
        {"question_id": k["id"], "answers": [k["answer"]], "sources": k["evidence"], "stale_answers": k["stale_forms"]}
        for k in keys
    ]
    sealed = private(part)
    save(folder / "questions.json", questions, sealed)
    save(folder / "keys.json", keys, sealed)
    save(folder / "key.json", answer_keys, sealed)
    if variants:
        save(
            folder / "variants.json",
            [{"id": k["id"], "text": k["text"], "category": k["type"]} for k in variants],
            sealed,
        )
    return {
        "set": part,
        "questions": len(questions),
        "answerable": sum(1 for k in main if k["answerable"]),
        "variants": len(variants),
    }


def seal(root: Path) -> dict[str, Any]:
    """Held-out files mode 600 in a mode-700 folder; sha256 of each held-out file and of the sealed ledger files go
    to questions/heldout-seal.json, which the lead copies into the round config."""
    folder = set_dir(root, "heldout")
    sums: dict[str, str] = {}
    folder.chmod(0o700)
    (root / "sealed").chmod(0o700)
    for path in sorted([*folder.glob("*.json"), *(root / "sealed").glob("*.json*")]):
        path.chmod(0o600)
        sums[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    bad = [p for p in folder.rglob("*") if p.is_file() and p.stat().st_mode & 0o077]
    for path in bad:
        path.chmod(0o600)
    out = {"version": "v3.0-heldout", "sha256": sums, "fixed_permissions": len(bad)}
    save(root / "questions" / "heldout-seal.json", out, sealed=False)
    return out

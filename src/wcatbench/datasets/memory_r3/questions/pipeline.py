"""The question pipeline, one step per command (DESIGN §6, §7.2, G9-G10):

    pick      seeded arc partition and plan of both sets (writes sealed/partition.json)
    reprofile after a corpus rewrite, on a copied root: same picks by fact id, profiles and evidence from the new
              records (then build the keys again before gate, check_all B1 or A1)
    write     question writer per set (dev: Codex, held-out: Claude)
    errors    the third call: typos, speech-to-text errors, misremembering
    leak      answer-leak gate (IDEA-21): drop a question that holds its answer or that the other family answers
              with no archive; `replace` refills them from spares
    gate      BM25 gate at a size, ranks before and after the error pass, rewrites up to 20 %
    audit     key audit by the other family at a size
    replace   draw spare items for questions the audit rejected (then write, errors, gate, audit again)
    finalize  questions.json, key.json, keys.json (and variants.json for dev) in the v2 shape; key-fixes.json in a
              set's folder (drop, add_evidence, drop_stale per question) is applied to every key build
    seal      each held-out set's files mode 600, their sha256 in questions/<set>-seal.json

Sets and sizes come from the checks config `question_sets`: dev in questions/dev/, every held-out set (batch 1,
batch 2, the spare pool) in sealed/<set>/.

Every step resumes: an LLM reply already on disk is reused, so a step can be run again after a stop.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3.questions import audit as key_audit
from wcatbench.datasets.memory_r3.questions import gate as bm25_gate
from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions import leak as answer_leak
from wcatbench.datasets.memory_r3.questions import picker, writer
from wcatbench.datasets.memory_r3.questions import sets as qsets
from wcatbench.datasets.memory_r3.questions.data import DATA, Round, size_dir

BATCH = 20
# Lead 2026-12-04: 12 per family keeps the full write under about 1.5 h. A 429 stops the run (llm.BlockedError);
# every reply is cached under raw/, so a rerun resumes where it stopped.
AUDIT_WORKERS = 12


def set_dir(root: Path, part: str) -> Path:
    return qsets.folder(root, part)


def private(part: str) -> bool:
    return qsets.is_heldout(part)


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


def pick(root: Path, seed: int, sizes: dict[str, dict[str, int]] | None = None) -> dict[str, Any]:
    """`sizes` are the sets' answerable and unanswerable counts (default: the checks config `question_sets`)."""
    data = round_data(root)
    sizes = sizes or qsets.config()
    plan = picker.build(data, seed, sizes)
    save(root / "sealed" / "partition.json", plan["partition"], sealed=True)
    for part in plan["sets"]:
        items = plan["sets"][part] + (plan["variants"] if part == "dev" else [])
        save(set_dir(root, part) / "plan.json", {"seed": seed, "items": items}, sealed=private(part))
    counts = {p: sum(1 for v in plan["partition"].values() if v == p) for p in ("dev", "heldout", "spare")}
    report = {
        "seed": seed,
        "sizes": sizes,
        "arcs": counts,
        "shortfall": plan["shortfall"],
        "items": {p: len(plan["sets"][p]) for p in plan["sets"]},
        "variants": len(plan["variants"]),
    }
    save(root / "questions" / "pick-report.json", report, sealed=False)
    return report


def reprofile(root: Path) -> dict[str, Any]:
    """After a corpus rewrite: each plan item keeps its pick (the fact id) and gets its profile, evidence included,
    from the new records. Counts only; held-out ids that lost all evidence go to sealed/reprofile-lost.json (600)."""
    if root.resolve() == DATA.resolve():
        raise SystemExit(f"reprofile rewrites plans in place: run it on a copied root, not {DATA}")
    data = round_data(root)
    report: dict[str, Any] = {}
    sealed_lost: dict[str, list[str]] = {}
    for part in qsets.names():
        path = set_dir(root, part) / "plan.json"
        if not path.exists():
            continue
        plan = json.loads(path.read_text())
        changed, lost, lures_lost = 0, [], 0
        for item in plan["items"]:
            if item.get("fact") is None:
                lures = (item.get("unanswerable") or {}).get("lure_facts") or []
                lures_lost += bool(lures) and not any(data.value_records(f) for f in lures)
                continue
            fact = data.facts.get(item["fact"])
            profile = qkeys.profile(data, fact) if fact else {"evidence": []}
            if profile["evidence"] != (item.get("profile") or {}).get("evidence"):
                changed += 1
            if not profile["evidence"]:
                lost.append(str(item["id"]))
            item["profile"] = profile
        save(path, plan, sealed=private(part))
        report[part] = {"items": len(plan["items"]), "new evidence": changed, "lost all evidence": len(lost)}
        report[part]["unanswerable with every lure fact gone"] = lures_lost
        if private(part):
            sealed_lost[part] = lost
        elif lost:
            report[part]["lost ids"] = lost
    if any(sealed_lost.values()):
        save(root / "sealed" / "reprofile-lost.json", sealed_lost, sealed=True)
        report["held-out lost ids"] = str(root / "sealed" / "reprofile-lost.json")
    return report


def items_of(root: Path, part: str) -> list[dict[str, Any]]:
    return list(load_json(set_dir(root, part) / "plan.json", {"items": []})["items"])


def write(root: Path, part: str, style_cards: Path, caller: writer.Caller = writer.call) -> dict[str, Any]:
    data = round_data(root)
    folder = set_dir(root, part)
    items = items_of(root, part)
    drafts: dict[str, str] = load_json(folder / "draft.json", {})
    todo = [i for i in items if i["id"] not in drafts]
    style = writer.cards(style_cards, qsets.group(part))
    family = writer.FAMILY[qsets.group(part)]["write"]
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
    family = writer.FAMILY[qsets.group(part)]["write"]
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
        batch_drafts = {i["id"]: drafts[i["id"]] for i in batch}
        final |= {i["id"]: _own_rewrite(i["id"], got.get(i["id"]), batch_drafts) for i in batch}
    save(folder / "errors.json", final, private(part))
    double = sorted(
        i["id"] for i in items if i["id"] in final and i["v3_type"] not in COMPOSITE and TWO_ASKS.search(final[i["id"]])
    )
    save(folder / "two-asks.json", double, private(part))
    return {"set": part, "with_errors": len(needs), "final": len(final), "two_asks_rejected": len(double)}


# One ask per question (lead 2026-12-04). A composite type's one key covers its whole ask, so it may join parts.
COMPOSITE = {"list or aggregation", "multi-hop across sources"}
TWO_ASKS = re.compile(
    r"\?.*\w.*\?|\band (?:had|has|have|did|does|do|was|were|is|are|can|could|should|will|would|"
    r"who|when|where|what|which|how|why)\b",
    re.I,
)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{4,}", text.lower()))


def _overlap(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(1, len(wa | wb))


def _own_rewrite(qid: str, got: str | None, drafts: dict[str, str]) -> str:
    # The error pass once returned another item's question under this id (q77f0ae98 got q7f60eee4's), which paired a
    # key with the wrong question. A rewrite closer to a sibling's draft than to its own is refused.
    if not got:
        return drafts[qid]
    own = _overlap(got, drafts[qid])
    return drafts[qid] if any(_overlap(got, d) > own for k, d in drafts.items() if k != qid) else got


def _has_errors(item: dict[str, Any]) -> bool:
    flags = item.get("flags") or {}
    return bool(flags.get("typo") or flags.get("misremembered") or item.get("form") == "dictation")


def build_keys(data: Round, root: Path, part: str) -> list[dict[str, Any]]:
    folder = set_dir(root, part)
    drafts: dict[str, str] = load_json(folder / "draft.json", {})
    final: dict[str, str] = load_json(folder / "errors.json", {})
    rejected = set(load_json(folder / "rejected.json", []))
    # A question the answer-leak gate dropped leaves the keys even before `replace` lists it in rejected.json (G9:
    # two dropped questions stayed in the export).
    leaked = {base_id(q) for q, r in load_json(folder / "leaked.json", {}).items() if r.get("dropped")}
    rejected |= {i["id"] for i in items_of(root, part) if base_id(i["id"]) in leaked}
    double = {base_id(q) for q in load_json(folder / "two-asks.json", [])}
    rejected |= {q for q in final if base_id(q) in double}
    fixes: dict[str, dict[str, Any]] = load_json(folder / "key-fixes.json", {})
    rejected |= {i["id"] for i in items_of(root, part) if (fixes.get(base_id(i["id"])) or {}).get("drop")}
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
        out.append(apply_fix(key, fixes.get(base_id(item["id"]))))
    return out


def apply_fix(key: dict[str, Any], fix: dict[str, Any] | None) -> dict[str, Any]:
    """Coordinator ruling 2026-12-05: after a corpus rewrite the keys are fixed, never the question text. A fix adds
    records that state the same value as evidence, removes the stale forms when no record holds the old value, or
    sets the answer fields where the dev key audit found the ledger value wrong."""
    if not fix:
        return key
    if fix.get("add_evidence"):
        key["evidence"] = [*key["evidence"], *(r for r in fix["add_evidence"] if r not in key["evidence"])]
    if fix.get("drop_stale"):
        key["stale_forms"], key["stale_kinds"] = [], []
    unknown = set(fix.get("set") or {}) - SETTABLE
    if unknown:
        raise SystemExit(f"key-fixes: cannot set {sorted(unknown)}")
    key |= fix.get("set") or {}
    key["key_fixes"] = sorted(k for k in fix if k in ("add_evidence", "drop_stale", "set"))
    return key


SETTABLE = {"answer", "value_forms", "required", "stale_forms", "stale_kinds", "judge_rules"}


def keep_dropped(root: Path, part: str, keys: list[dict[str, Any]]) -> None:
    """Lead decision A1: each question the gate rewrites keeps its original form and key in the sealed easy stratum
    sealed/gate-dropped/<dev|heldout>.json (`questions`, `keys`, `key` in the v2 shape, each row with its set), so a
    sample can be run apart and the gate's lexical bias measured."""
    path = root / "sealed" / "gate-dropped" / f"{qsets.group(part)}.json"
    stratum = load_json(path, {"questions": [], "keys": [], "key": []})
    have = {k["id"] for k in stratum["keys"]}
    for key in keys:
        if key["id"] in have:
            continue
        stratum["questions"].append({"id": key["id"], "text": key["text"], "category": key["type"], "set": part})
        stratum["keys"].append(key | {"set": part})
        stratum["key"].append(
            {
                "question_id": key["id"],
                "answers": [key["answer"]],
                "sources": key["evidence"],
                "stale_answers": key["stale_forms"],
                "set": part,
            }
        )
    save(path, stratum, sealed=True)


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
            keep_dropped(root, part, [k for k in keys if k["id"] in chosen])
            items = {i["id"]: i for i in items_of(root, part)}
            texts = load_json(folder / "draft.json", {})
            avoid = {q: result["questions"][q]["post"]["rare"] + result["questions"][q]["pre"]["rare"] for q in chosen}
            prompt = writer.rewrite_prompt(texts, avoid, [items[q] for q in chosen])
            got = writer.ask(
                writer.FAMILY[qsets.group(part)]["write"],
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
    # Lead decision A1: the gate filters adversarially with BM25, so its thresholds and the share it rewrote are a
    # property of the set, reported with it.
    totals = {
        "set": part,
        "size": size,
        "verdict": result["set"],
        "rewritten": len(rewritten),
        "gate_property": {
            "thresholds": {k: bm25_gate.RULES[k] for k in ("max_rank1", "max_top5", "max_rare_overlap", "rewrite_cap")},
            "rewritten_share": round(len(rewritten) / len(result["questions"]), 3) if result["questions"] else 0.0,
            "easy_stratum": f"sealed/gate-dropped/{qsets.group(part)}.json",
        },
    }
    if private(part):
        totals["verdict"] = {k: v for k, v in result["set"].items() if k != "problems"} | {
            "problems": len(result["set"]["problems"])
        }
    save(root / "questions" / f"{part}-gate-{size}.json", totals, sealed=False)
    return totals


def leak(root: Path, part: str, caller: writer.Caller = writer.call) -> dict[str, Any]:
    """IDEA-21 answer-leak gate, after errors and before the BM25 gate: the script drops a question that holds its own
    answer; the other family answers each remaining question with no archive, and a right answer drops it too."""
    data = round_data(root)
    folder = set_dir(root, part)
    keys = [k for k in build_keys(data, root, part) if k.get("answerable") and not k.get("variant_of")]
    family = writer.FAMILY[qsets.group(part)]["audit"]
    done: dict[str, Any] = load_json(folder / "leaked.json", {})

    def one(key: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        held = answer_leak.in_question(key)
        if held:
            return key["id"], {"dropped": True, "by": "script", "forms": held}
        raw = folder / "raw" / f"leak-{key['id']}.txt"
        if raw.exists():
            reply = raw.read_text()
        else:
            reply = caller(family, answer_leak.prompt(key), ledger(root), f"r3-q-{part}-leak", private(part))
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(reply)
            if private(part):
                raw.chmod(0o600)
        right = answer_leak.answered(key, reply)
        return key["id"], {"dropped": right, "by": "model" if right else None, "reply": reply.strip()[:300]}

    todo = [k for k in keys if k["id"] not in done]
    with ThreadPoolExecutor(AUDIT_WORKERS) as pool:
        for qid, row in pool.map(one, todo):
            done[qid] = row
            save(folder / "leaked.json", done, private(part))
    dropped = [r for r in done.values() if r.get("dropped")]
    totals = {
        "set": part,
        "checked": len(done),
        "dropped_by_script": sum(1 for r in dropped if r["by"] == "script"),
        "dropped_by_model": sum(1 for r in dropped if r["by"] == "model"),
        "model": family,
    }
    save(root / "questions" / f"{part}-leak.json", totals, sealed=False)
    return totals


def audit(root: Path, part: str, size: str, caller: writer.Caller = writer.call) -> dict[str, Any]:
    data = round_data(root, size)
    folder = set_dir(root, part)
    keys = build_keys(data, root, part)
    bm25 = bm25_gate.index(data)
    family = writer.FAMILY[qsets.group(part)]["audit"]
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


def base_id(qid: str) -> str:
    return qid.split("-", 1)[0]


def replace(root: Path, part: str, seed: int) -> dict[str, Any]:
    """Questions whose 1x audit found a real second answer, that the answer-leak gate dropped, that ask two things
    (the error pass's two-asks.json) or that a check flagged (flagged.json) are rejected; a spare
    fact of the same type, from a spare arc, takes each one's place in the plan (a held-out arc never lends a fact to
    dev, and the reverse)."""
    data = round_data(root)
    folder = set_dir(root, part)
    verdicts = load_json(folder / "audit-1x.json", {})
    rejected = set(load_json(folder / "rejected.json", []))
    items = items_of(root, part)
    by_id = {i["id"]: i for i in items}
    leaked = load_json(folder / "leaked.json", {})
    # A flagged variant (-kw, -sent, -dict) rejects its whole question, which is replaced once: the plan lists each
    # variant as an item, and replacing variants one by one gave one bad question up to four replacements.
    flagged = {base_id(q) for q, r in verdicts.items() if r.get("problem") and not r.get("alternative_is_wrong")}
    flagged |= {base_id(q) for q, r in leaked.items() if r.get("dropped")}
    flagged |= {base_id(q) for q in load_json(folder / "two-asks.json", [])}
    # Ids a check rejected (S1: a dev key that states a held-out value), as {"id": reason}.
    flagged |= {base_id(q) for q in load_json(folder / "flagged.json", {})}
    bad = [q for q in by_id if q == base_id(q) and q in flagged and q not in rejected]
    parts = load_json(root / "sealed" / "partition.json", {})
    used = {i.get("fact") for i in items}
    pool = [c for c in picker.candidates(data) if parts.get(c["arc"]) == "spare" and c["fact"] not in used]
    rng = random.Random(seed + 9)  # noqa: S311  # nosec B311  # seeded ids, not a secret
    added = []
    for qid in bad:
        old = by_id[qid]
        match = [c for c in pool if old["v3_type"] in c["types"] and c["domain"] == old.get("domain")]
        rejected |= {q for q in by_id if base_id(q) == qid}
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
            "domain": cand["domain"],
            "profile": {k: cand[k] for k in ("evidence", "kinds", "accounts", "second", "both", "age_days")},
        }
        items.append(new)
        parts[cand["arc"]] = qsets.group(part)
        added.append(new["id"])
    save(folder / "rejected.json", sorted(rejected), private(part))
    save(folder / "plan.json", {"seed": seed, "items": items}, private(part))
    save(root / "sealed" / "partition.json", parts, sealed=True)
    return {"set": part, "rejected": len(bad), "replaced": len(added)}


def rank_bucket(rank: int | None) -> str:
    """IDEA-25: the evidence's BM25 rank at 1x in four buckets, so accuracy can be read by lexical overlap."""
    if rank == 1:
        return "1"
    if rank is not None and rank <= 5:
        return "2-5"
    if rank is not None and rank <= 30:
        return "6-30"
    return "31+ or not found"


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
        key["evidence_rank"] = ((key["bm25"] or {}).get("post") or {}).get("rank")
        key["rank_bucket"] = rank_bucket(key["evidence_rank"]) if key.get("answerable") else None
    main = [k for k in keys if not k.get("variant_of")]
    variants = [k for k in keys if k.get("variant_of")]
    questions = [{"id": k["id"], "text": k["text"], "category": k["type"]} for k in main]
    answer_keys = [
        {
            "question_id": k["id"],
            "answers": [k["answer"]],
            "sources": k["evidence"],
            "stale_answers": k["stale_forms"],
            "stale_kinds": k.get("stale_kinds", []),
            "evidence_rank": k["evidence_rank"],
            "rank_bucket": k["rank_bucket"],
        }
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
        "dropped_by_leak_gate": sum(1 for r in load_json(folder / "leaked.json", {}).values() if r.get("dropped")),
        "rank_buckets": dict(Counter(k["rank_bucket"] for k in main if k["answerable"])),
    }


def seal(root: Path) -> dict[str, Any]:
    """Each held-out set apart: its files mode 600 in a mode-700 folder. questions/heldout-seal.json lists one sha256
    per set (over its files' own hashes) and the sealed ledger files' hashes; the lead copies it into the round
    config."""
    (root / "sealed").chmod(0o700)
    ledger_files = sorted((root / "sealed").glob("*.json*"))
    for path in ledger_files:
        path.chmod(0o600)
    out: dict[str, Any] = {
        "version": "v3.0-heldout",
        "ledger": {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in ledger_files},
        "sets": {},
    }
    for part in [*qsets.heldout_names(), "gate-dropped"]:
        folder = root / "sealed" / part
        if not folder.exists():
            continue
        folder.chmod(0o700)
        bad = [p for p in folder.rglob("*") if p.is_file() and p.stat().st_mode & 0o077]
        for path in folder.rglob("*"):
            if path.is_file():
                path.chmod(0o600)
        files = {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.json"))
        }
        digest = hashlib.sha256("".join(f"{k} {v}\n" for k, v in files.items()).encode()).hexdigest()
        out["sets"][part] = {"sha256": digest, "files": files, "fixed_permissions": len(bad)}
    save(root / "questions" / "heldout-seal.json", out, sealed=False)
    return out

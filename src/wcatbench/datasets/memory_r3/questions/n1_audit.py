"""N1's second opinion (DESIGN §8, §2.2): a model reads each candidate the N1 check listed (an added 10x record near
a key fact, found by alias + attribute or by the embedding screen) and says whether the record states, corrects or
cancels that fact. Verdicts go to sealed/checks/<size>/N1-audit.json as {"<fact>:<record>": "yes" | "no"}; the N1
check then fails on every "yes".

The auditor is the other family from the record's writer (Claude for a Codex-written record, Codex for a
Claude-written one), and the remaining family when that one is blocked."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.archive_round.world import parse
from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions import writer
from wcatbench.datasets.memory_r3.questions.data import Round, size_dir, visible_text

BATCH = 20
WORKERS = 5
OTHER = {"codex": "claude", "claude": "codex"}
SYSTEM = (
    "You check a synthetic benchmark archive for leaks between its sizes. Everything is invented. "
    "Reply with one JSON object only, no prose, no Markdown fence."
)
PROMPT = """Each item pairs a fact from a fictional person's life with one message, mail or document from their
archive. Say whether the record states this fact's value for this subject, corrects it, or cancels it. Mentioning
the subject without the value, or a different subject with a similar name, is "no".

Reply: {{"verdicts": [{{"pair": "...", "states": true or false, "reason": "a few words"}}]}}

Items:
{items}
"""

Caller = Callable[[str, str, llm.Ledger, str, bool], str]


def call(family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool) -> str:
    if family == "codex":
        model, effort = writer.MODELS["codex"], writer.CODEX_EFFORT
        return llm.codex(prompt, model, effort, ledger, step, step, private=private, timeout=1800)
    return llm.claude(prompt, SYSTEM, writer.MODELS["claude"], ledger, step, timeout=1800)


def candidates(data: Round) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for folder in (data.checks_dir, data.sealed / "checks" / data.size):
        path = folder / "N1-candidates.json"
        rows += json.loads(path.read_text()) if path.exists() else []
    return rows


def item(data: Round, row: dict[str, Any]) -> dict[str, Any]:
    fact = data.facts[row["fact"]]
    record = data.records[row["record"]]
    return {
        "pair": f"{row['fact']}:{row['record']}",
        "subject": data.subject_names(str(fact.get("subject")))[0],
        "attribute": str(fact.get("attribute") or "").replace("_", " "),
        "value": qkeys.render(fact.get("value") or {}, data),
        "status": fact.get("status"),
        "record": {"kind": record["kind"], "time": record["timestamp"], "text": visible_text(record)[:3000]},
    }


def audit(root: Path, size: str = "10x", caller: Caller = call) -> dict[str, Any]:
    data = Round.load(size_dir(root, size), root / "sealed")
    folder = data.sealed / "checks" / size
    out_path = folder / "N1-audit.json"
    verdicts: dict[str, str] = json.loads(out_path.read_text()) if out_path.exists() else {}
    rows = [r for r in candidates(data) if f"{r['fact']}:{r['record']}" not in verdicts]
    rows = [r for r in rows if r["fact"] in data.facts and r["record"] in data.records]
    unique = list({f"{r['fact']}:{r['record']}": r for r in rows}.values())
    by_family: dict[str, list[dict[str, Any]]] = {"codex": [], "claude": []}
    for row in unique:
        written_by = str(data.records[row["record"]].get("writer") or "codex")
        by_family[OTHER.get(written_by, "claude")].append(row)
    batches = [(fam, part[n : n + BATCH]) for fam, part in by_family.items() for n in range(0, len(part), BATCH)]
    ledger = llm.Ledger(root / "usage.csv")
    used: dict[str, int] = {"codex": 0, "claude": 0}

    def one(job: tuple[str, list[dict[str, Any]]]) -> dict[str, str]:
        family, batch = job
        prompt = PROMPT.format(items="\n".join(json.dumps(item(data, r), ensure_ascii=False) for r in batch))
        try:
            reply = caller(family, prompt, ledger, f"r3-n1-audit-{size}", True)
        except llm.BlockedError:
            family = OTHER[family]
            reply = caller(family, prompt, ledger, f"r3-n1-audit-{size}", True)
        used[family] += 1
        found = {str(v.get("pair")): "yes" if v.get("states") else "no" for v in parse(reply).get("verdicts", [])}
        return {k: v for k, v in found.items() if k in {f"{r['fact']}:{r['record']}" for r in batch}}

    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ThreadPoolExecutor(WORKERS) as pool:
        for got in pool.map(one, batches):
            verdicts |= got
            out_path.write_text(json.dumps(verdicts, indent=1) + "\n")
            out_path.chmod(0o600)
    yes = sum(1 for v in verdicts.values() if v == "yes")
    return {"size": size, "candidates": len(unique), "audited": len(verdicts), "breaks": yes, "calls": used}

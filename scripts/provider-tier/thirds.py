"""Third reads for the provider-tier round's judge splits, blind.

`export` writes every split (the two judges disagree) as the sheet's question, key fields and the one answer under
its blind letter, with no cell, model or judge verdict. A fresh reader (Claude Sonnet 5.5, the frozen value-only
rule text) writes one verdict per letter. `import` maps the letters back through blind-map.json and writes each
set's third-reads.jsonl, which joint.py's tables read.

  python -I scripts/provider-tier/thirds.py export --plan <plan.json> --out <joint folder>
  python -I scripts/provider-tier/thirds.py import --plan <plan.json> --out <joint folder> --reads <reads.jsonl>

reads.jsonl: {"set", "question", "letter", "verdict": "correct" | "partial" | "wrong" | "no_data", "why"}
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from wcatbench.pipeline import memory_r3_judge as judge3
from wcatbench.pipeline import memory_r3_report as report3

JOINT = Path(__file__).resolve().parent / "joint.py"
spec = importlib.util.spec_from_file_location("joint_pt", JOINT)
joint = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
sys.modules["joint_pt"] = joint
spec.loader.exec_module(joint)  # type: ignore[union-attr]

READER = "claude-sonnet-5-5 (fresh subagent, blind, memory-r3-value.md)"
SHEET_FIELDS = ("question", "asked", "key", "alternates", "required", "stale_values", "rules", "key_sources", "traps")


def export(plan: dict[str, Any], out: Path) -> int:
    items = []
    for name in plan["sets"]:
        folder = out / name
        mapping = json.loads((folder / "blind-map.json").read_text())
        verdicts = joint.verdicts_of(folder, mapping)
        sheets = {s["question"]: s for s in json.loads((folder / "sheets.json").read_text())}
        letters = {(row, q): letter for q, m in mapping.items() for letter, row in m.items()}
        for row, question in report3.splits(verdicts):
            if row.startswith(judge3.PLANTED_ROW):
                continue
            letter = letters[(row, question)]
            sheet = sheets[question]
            answer = next(a["text"] for a in sheet["answers"] if a["letter"] == letter)
            items.append({"set": name, "letter": letter, **{k: sheet.get(k) for k in SHEET_FIELDS}, "answer": answer})
    target = out / "splits.json"
    target.write_text(json.dumps(items, ensure_ascii=False, indent=1))
    print(f"{len(items)} splits in {target}; rule text {judge3.VALUE_TEXT}")
    return 0


def import_(plan: dict[str, Any], out: Path, reads: Path) -> int:
    got: dict[str, list[dict[str, Any]]] = {}
    for line in reads.read_text().splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        mapping = json.loads((out / item["set"] / "blind-map.json").read_text())
        row = mapping[item["question"]][item["letter"]]
        got.setdefault(item["set"], []).append(
            {
                "row": row,
                "question": item["question"],
                "verdict": item["verdict"],
                "reader": READER,
                "why": item.get("why", ""),
            }
        )
    for name in plan["sets"]:
        lines = got.get(name, [])
        (out / name / "third-reads.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines))
        print(f"{name}: {len(lines)} third reads")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("export", "import"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reads", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    if args.step == "export":
        return export(plan, args.out)
    return import_(plan, args.out, args.reads)


if __name__ == "__main__":
    sys.exit(main())

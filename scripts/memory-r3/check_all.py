"""Run every memory-r3 data check on one size (DESIGN §8), before any store build:

    uv run python scripts/memory-r3/check_all.py --size 1x [--root DATA] [--pilot] [--only A1,B1] [--no-embed]

--pilot reads <root>/pilot. At 10x, N1's second opinion runs after this, through
`python -m wcatbench.datasets.memory_r3.questions n1-audit --size 10x`, and then N1 again (`--only N1`).

Writes DATA/checks/<size>/<id>.json per check and DATA/checks/<size>/summary.json. Each check, or each rule of a
check that counts its problems by rule, is blocking or report-only by the config's "classes" table (amendment
2026-12-05). The run prints the two apart and exits 1 only when a blocking one fails; 3 when an input is missing or a
check id has no class. A check whose n is too small says "report_only"; one that cannot run yet says "skipped";
neither fails the run. I1, T1 and N6 (stores and native files) are the export agent's.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
DATA = Path("/home/leemour/.cache/wcat-bench2/data/v3")


def load_checks() -> ModuleType:
    """This folder's `checks` package under the name `r3checks`: v2's own package is `checks`, and v2 modules
    import it by that name."""
    spec = importlib.util.spec_from_file_location(
        "r3checks", HERE / "checks" / "__init__.py", submodule_search_locations=[str(HERE / "checks")]
    )
    if spec is None or spec.loader is None:
        raise ImportError("r3checks")
    module = importlib.util.module_from_spec(spec)
    sys.modules["r3checks"] = module
    spec.loader.exec_module(module)
    importlib.import_module("r3checks.common")
    return module


def registry(embed: bool) -> dict[str, object]:
    load_checks()
    m = {
        name: importlib.import_module(f"r3checks.{name}")
        for name in (
            "volume",
            "realism",
            "giveaway",
            "grep_lift",
            "answers",
            "nesting",
            "gates",
            "pii",
            "unique",
            "domain",
            "preflight",
        )
    }
    checks: dict[str, object] = {
        "V1": m["volume"].v1,
        "V2": m["volume"].v2,
        **m["realism"].CHECKS,
        "GV-1": m["giveaway"].gv1,
        "GV-2": m["giveaway"].gv2,
        "GV-3": m["grep_lift"].gv3,
        "A1": m["answers"].a1,
        "A2": m["answers"].a2,
        "A3": m["answers"].a3,
        "A4": m["answers"].a4,
        "A5": m["answers"].a5,
        "N1": lambda s, d: m["nesting"].n1(s, d, embed=embed),
        "N2": m["nesting"].n2,
        "N3": m["nesting"].n3,
        "N4": m["nesting"].n4,
        "N5": m["nesting"].n5,
        "B1": m["gates"].b1,
        "Q1": m["gates"].q1,
        "PII-1": m["pii"].pii1,
        "PII-2": m["pii"].pii2,
        "PII-3": m["pii"].pii3,
        "U1": m["unique"].u1,
        "T2": m["unique"].t2,
        "D1": m["domain"].d1,
        "L1": m["preflight"].l1,
        "L1-prefix": m["preflight"].l1_prefix,
        "G1": m["preflight"].g1,
        "G2": m["preflight"].g2,
        "S1": m["preflight"].s1,
        "J1": m["preflight"].j1,
        "GV-4": m["preflight"].gv4,
    }
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", choices=["1x", "10x"], default="1x")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--root", type=Path, default=None, help="data root (default: the v3 data folder)")
    parser.add_argument("--only", default="")
    parser.add_argument("--no-embed", action="store_true", help="skip N1's embedding screen")
    args = parser.parse_args(argv)
    base = args.root or DATA
    root = base / "pilot" if args.pilot else base
    size_dir, sealed = root / "corpus" / args.size, root / "sealed"
    checks = registry(not args.no_embed)
    wanted = [c for c in args.only.split(",") if c] or list(checks)
    classes = sys.modules["r3checks.common"].config()["classes"]["checks"]
    unclassed = sorted(set(wanted) - set(classes))
    missing = [str(p) for p in required(root, args.size) if not p.exists()]
    if unclassed or missing:
        print(f"no class in the config for: {', '.join(unclassed) or 'none'}; missing inputs: {missing or 'none'}")
        return 3
    if not (root / "native" / args.size).exists():
        print(f"note: no {root / 'native' / args.size}, so T2 scans the corpus only", flush=True)
    rows = []
    headline: dict[str, Any] = {}
    for name in wanted:
        started = time.monotonic()
        try:
            out = checks[name](size_dir, sealed)  # type: ignore[operator]
        except Exception as error:  # noqa: BLE001  # one broken check must not hide the others
            out = {"id": name, "pass": False, "problems": [f"crashed: {type(error).__name__}: {error}"], "n": 0}
        if isinstance(out.get("value"), dict) and "all" in out["value"]:
            headline[name] = out["value"]["all"]
        for row in classify(name, out, classes[name]):
            part = f" ({', '.join(row['rules'])})" if "rules" in row else ""
            print(f"{row['state']:4}  {row['class']:11} {row['id']}{part} n={row['n']} problems={row['problems']}")
            rows.append(row)
        print(f"      ({name}: {time.monotonic() - started:.1f} s)", flush=True)
    folder = root / "checks" / args.size
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "summary.json").write_text(json.dumps(rows, indent=1) + "\n")
    for label in ("blocking", "report-only"):
        mine = [r for r in rows if r["class"] == label]
        failed = [
            r["id"] + (f" ({', '.join(r['rules'])})" if "rules" in r else "") for r in mine if r["state"] == "FAIL"
        ]
        print(f"{label.upper()}: {len(mine)} checked, {len(failed)} failing: {', '.join(failed) or 'none'}")
    notes = sys.modules["r3checks.common"].config().get("notes", {})
    for name, note in notes.items():
        if name in wanted:
            print(f"REPORT-ONLY note {name}: measured {headline.get(name)}; {note}")
    print(f"results: {folder}")
    return 1 if any(r["state"] == "FAIL" and r["class"] == "blocking" for r in rows) else 0


def required(root: Path, size: str) -> list[Path]:
    """Inputs a check would otherwise read as empty without a word: a missing world.json empties the name lists, a
    missing partition.json drops every held-out mark once questions are picked."""
    sealed = root / "sealed"
    paths = [
        root / "corpus" / size / "corpus.jsonl",
        root / "world" / "world.json",
        sealed / "ledger.jsonl",
        sealed / "tags.jsonl",
        sealed / "specs.jsonl",
    ]
    picked = (root / "questions" / "dev" / "plan.json").exists() or any(sealed.glob("*/plan.json"))
    return paths + ([sealed / "partition.json"] if picked else [])


def classify(name: str, out: dict[str, Any], kind: str | dict[str, str]) -> list[dict[str, Any]]:
    """One row per class: a check with one class gives one row; a check split by rule gives one row per class, failing
    when any rule of that class has problems. A crash fails every class of the check."""
    base = {"id": name, "n": out.get("n"), "note": out.get("skipped") or out.get("report_only")}
    held = "SKIP" if out.get("skipped") else "INFO" if out.get("report_only") else None
    if isinstance(kind, str):
        state = held or ("PASS" if out["pass"] else "FAIL")
        return [
            base | {"class": kind, "state": state, "problems": out.get("problem_count", len(out.get("problems") or []))}
        ]
    by_rule: dict[str, int] = out.get("problem_counts_by_rule") or {}
    unknown = sorted(set(by_rule) - set(kind))
    crashed = "problem_counts_by_rule" not in out and not out.get("pass") and not held
    rows = []
    for label in ("blocking", "report-only"):
        rules = [r for r, c in kind.items() if c == label]
        if not rules:
            continue
        count = sum(by_rule.get(r, 0) for r in rules) + (len(unknown) if label == "blocking" else 0)
        state = held or ("FAIL" if count or crashed else "PASS")
        rows.append(base | {"class": label, "rules": rules, "state": state, "problems": count})
    return rows


if __name__ == "__main__":
    sys.exit(main())

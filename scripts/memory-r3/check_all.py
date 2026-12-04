"""Run every memory-r3 data check on one size (DESIGN §8), before any store build:

    uv run python scripts/memory-r3/check_all.py --size 1x [--root DATA] [--pilot] [--only A1,B1] [--no-embed]

--pilot reads <root>/pilot. At 10x, N1's second opinion runs after this, through
`python -m wcatbench.datasets.memory_r3.questions n1-audit --size 10x`, and then N1 again (`--only N1`).

Writes DATA/checks/<size>/<id>.json per check and DATA/checks/<size>/summary.json, and exits 1 when any check fails.
A check whose n is too small says "report_only"; one that cannot run yet says "skipped"; neither fails the run.
I1, T1 and N6 (stores and native files) are the export agent's.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path
from types import ModuleType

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
    rows = []
    for name in wanted:
        started = time.monotonic()
        try:
            out = checks[name](size_dir, sealed)  # type: ignore[operator]
        except Exception as error:  # noqa: BLE001  # one broken check must not hide the others
            out = {"id": name, "pass": False, "problems": [f"crashed: {type(error).__name__}: {error}"], "n": 0}
        state = (
            "SKIP" if out.get("skipped") else "INFO" if out.get("report_only") else "PASS" if out["pass"] else "FAIL"
        )
        count = out.get("problem_count", len(out.get("problems") or []))
        print(f"{state:4}  {name:6} n={out.get('n')} problems={count} ({time.monotonic() - started:.1f} s)", flush=True)
        rows.append(
            {
                "id": name,
                "state": state,
                "n": out.get("n"),
                "problems": count,
                "note": out.get("skipped") or out.get("report_only"),
            }
        )
    folder = root / "checks" / args.size
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "summary.json").write_text(json.dumps(rows, indent=1) + "\n")
    failed = [r["id"] for r in rows if r["state"] == "FAIL"]
    print(f"{len(failed)} failing: {', '.join(failed) or 'none'}; {folder}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

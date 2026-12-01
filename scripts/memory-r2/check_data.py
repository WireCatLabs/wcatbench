"""Run every data check on one memory-r2 size folder: uv run --group data python scripts/memory-r2/check_data.py
/home/leemour/.cache/wcat-bench2/data/1x

Writes checks/<size>.json and checks/<size>.md inside the folder and exits 1 on any failing check. Checks that need
another size (nested) or an agent (paraphrase) or people (realism) are listed as not run, with the reason.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from checks import answers, chatstyle, distribution, haystack, pii, roles, style, uniqueness
from checks.common import Data, Result

REPO = Path(__file__).resolve().parents[2]

NOT_RUN = {
    "nested": "10x is written fresh with its own ledger and keys, not 1x plus noise (a deviation from design 4.1)",
    "paraphrase": "an agent check; runs before the stages, after the owner's review",
    "realism": "people: the owner and a reviewer read blind-sample.md",
}


def main(folder: Path) -> int:
    data = Data.load(folder)
    runs = [
        ("distribution", lambda: distribution.check(data)),
        ("uniqueness", lambda: uniqueness.check(data)),
        ("pii", lambda: pii.check(data, REPO)),
        ("roles", lambda: roles.check(data)),
        ("answers", lambda: answers.answers(data)),
        ("traps", lambda: answers.traps(data)),
        ("unanswerable", lambda: answers.unanswerable(data)),
        ("closed_world", lambda: answers.closed_world(data)),
        ("blocklist", lambda: answers.blocklist(data)),
        ("haystack", lambda: haystack.check(data)),
        ("leaks", lambda: style.leaks(data)),
        ("style.giveaway", lambda: style.giveaway(data)),
        ("tokens", lambda: style.tokens(data)),
        ("chatstyle", lambda: chatstyle.check(data)),
    ]
    results: list[Result] = []
    for name, run in runs:
        started = time.monotonic()
        result = run()
        print(
            f"{'PASS' if result.ok else 'FAIL' if result.fails else 'INFO'}  {name}: {result.summary} "
            f"({time.monotonic() - started:.1f} s)",
            flush=True,
        )
        results.append(result)
    out = folder / "checks"
    out.mkdir(exist_ok=True)
    rows = [
        {"name": r.name, "ok": r.ok, "fails": r.fails, "summary": r.summary, "details": r.details, "numbers": r.numbers}
        for r in results
    ]
    (out / f"{data.size}.json").write_text(
        json.dumps({"checks": rows, "not_run": NOT_RUN}, ensure_ascii=False, indent=1)
    )
    lines = [
        f"# Data checks, memory-r2 {data.size}",
        "",
        f"Records: {len(data.corpus)}. Keys: {len(data.keys)}.",
        "",
        "| Check | Result | Summary |",
        "|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r.name} | {'pass' if r.ok else 'FAIL' if r.fails else 'info'} | {r.summary} |")
    for name, why in NOT_RUN.items():
        lines.append(f"| {name} | not run | {why} |")
    for r in results:
        if r.details or r.numbers:
            lines += ["", f"## {r.name}", ""]
            lines += [f"- {d}" for d in r.details]
            if r.numbers:
                lines += ["", "```json", json.dumps(r.numbers, ensure_ascii=False, indent=1), "```"]
    (out / f"{data.size}.md").write_text("\n".join(lines) + "\n")
    failed = [r.name for r in results if not r.ok and r.fails]
    print(f"{len(failed)} failing: {', '.join(failed) or 'none'}; report {out / (data.size + '.md')}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))

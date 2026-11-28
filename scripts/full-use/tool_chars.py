"""Characters of tool output that reached the agent per session (Hermes tool messages in each session's state.db),
by contestant and kind (coding or question), plus memo's characters per `search all` call from calls.jsonl.
Writes tables-r2/tool-chars.json."""

import json
import os
import sqlite3
import statistics
from pathlib import Path

RUNS = Path(os.environ["WCATBENCH_FULL_USE_ROOT"]) / "wcatbench-home" / "runs"
OUT = Path(os.environ["WCATBENCH_FULL_USE_ROOT"]) / "tables-r2" / "tool-chars.json"
CHOICE = {
    "memo-full": "r2",
    "mem0-oss": "r2",
    "openviking": "r2",
    "memory-bank": "r1",
    "files-rg": "r1",
    "memo-limited": "r1",
}
out = {}
for contestant, run in CHOICE.items():
    rows = {"coding": [], "question": []}
    for trial in sorted((RUNS / run / "1x" / "trials" / contestant).glob("*.a?")):
        db = trial / "hermes-home-after" / "state.db"
        if not (trial / "result.json").exists() or not db.exists():
            continue
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        chars = con.execute("select coalesce(sum(length(content)),0) from messages where role='tool'").fetchone()[0]
        con.close()
        rows["coding" if trial.name.startswith("t") else "question"].append(chars)
    out[contestant] = {
        "run": run,
        **{k: {"sessions": len(v), "median_chars": int(statistics.median(v)) if v else None} for k, v in rows.items()},
    }
searches = []
for path in (RUNS / "r2/1x/trials/memo-full").glob("*.a?/out/calls.jsonl"):
    for line in path.read_text().splitlines():
        call = json.loads(line)
        if call.get("tool") == "memo" and call.get("args", [])[:2] == ["search", "all"]:
            searches.append(len(call.get("stdout") or ""))
out["memo-full"]["search_all"] = {"calls": len(searches), "median_chars": int(statistics.median(searches))}
OUT.write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))

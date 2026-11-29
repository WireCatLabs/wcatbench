"""Characters of tool output that reached the agent per session (Hermes tool messages in each session's state.db),
by contestant and kind (coding or question). For the three stores, also each store search: the characters of a
terminal call that ran exactly one search, and the searches per session. Writes tables-r4/tool-chars.json."""

import json
import os
import re
import sqlite3
import statistics
from pathlib import Path

RUNS = Path(os.environ["WCATBENCH_FULL_USE_ROOT"]) / "wcatbench-home" / "runs"
OUT = Path(os.environ["WCATBENCH_FULL_USE_ROOT"]) / "tables-r4" / "tool-chars.json"
CHOICE = {
    "memo-full": "r4",
    "mem0-oss": "r2",
    "openviking": "r2",
    "memory-bank": "r4",
    "files-rg": "r4",
}
# The search command of each store's tool, as the agent types it in a terminal call.
SEARCH = {
    "memo-full": re.compile(r"\bmemo\s+search\s+all\b"),
    "mem0-oss": re.compile(r"(?:^|[\s;&|(])search\s"),
    "openviking": re.compile(r"\bov\s+find\b"),
}


def searches(con: sqlite3.Connection, pattern: re.Pattern[str]) -> tuple[int, list[int]]:
    """Searches in this session, and the output size of each terminal call that ran exactly one."""
    commands = {}
    for (calls,) in con.execute("select tool_calls from messages where role='assistant' and tool_calls is not null"):
        for call in json.loads(calls):
            if call.get("function", {}).get("name") == "terminal":
                arguments = json.loads(call["function"].get("arguments") or "{}")
                commands[call["id"]] = arguments.get("command", "")
    total, single = 0, []
    for call_id, content in con.execute("select tool_call_id, content from messages where role='tool'"):
        found = len(pattern.findall(commands.get(call_id, "")))
        total += found
        if found == 1:
            single.append(len(content or ""))
    return total, single


out = {}
for contestant, run in CHOICE.items():
    rows: dict[str, list[int]] = {"coding": [], "question": []}
    per_session: list[int] = []
    sizes: list[int] = []
    for trial in sorted((RUNS / run / "1x" / "trials" / contestant).glob("*.a?")):
        db = trial / "hermes-home-after" / "state.db"
        if not (trial / "result.json").exists() or not db.exists():
            continue
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        chars = con.execute("select coalesce(sum(length(content)),0) from messages where role='tool'").fetchone()[0]
        if contestant in SEARCH:
            total, single = searches(con, SEARCH[contestant])
            per_session.append(total)
            sizes.extend(single)
        con.close()
        rows["coding" if trial.name.startswith("t") else "question"].append(chars)
    out[contestant] = {
        "run": run,
        **{k: {"sessions": len(v), "median_chars": int(statistics.median(v)) if v else None} for k, v in rows.items()},
    }
    if contestant in SEARCH:
        out[contestant]["search"] = {
            "searches": sum(per_session),
            "median_per_session": statistics.median(per_session),
            "single_search_calls": len(sizes),
            "median_chars_per_search": int(statistics.median(sizes)),
        }
OUT.write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))

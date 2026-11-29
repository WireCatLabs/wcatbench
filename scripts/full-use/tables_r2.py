"""The 1x tables after the third review: Mem0 and OpenViking from r2, memo-full and files-rg from r3 (notes carry
their author, fresh memo state), Memory Bank and memo-limited from r1, the gates from r2. Claude replication:
memo-full from r2-claude, files-rg from r1-claude2. Verdicts: the Claude judge (pre-registered as the counted one);
GPT is the second judge, reported as agreement only. The r1 rows are scored from r1-all-v2, judged under the
current mask. The note-author dataset differs from the first only in note files: key, ids and corpus are the same."""

import json
import os
from pathlib import Path

from wcatbench.config import get_settings
from wcatbench.pipeline import full_use_tables

# The operator's run folder: stores, stores-r2, blind-r2, tables-r2 and wcatbench-home live under it.
ROOT = Path(os.environ["WCATBENCH_FULL_USE_ROOT"])
OUT = ROOT / "tables-r2"
BATCHES = [
    "r1-all-v2",
    "r2-mem0-oss",
    "r2-openviking",
    "r2-claude-redo",
    "r3-memo-full",
    "r3-files-rg",
    "r3-memory-bank",
]
RUN_STORES = {
    "r1": ROOT / "stores",
    "r1-claude2": ROOT / "stores",
    "r2": ROOT / "stores-r2",
    "r2-claude": ROOT / "stores-r2",
    "r3": ROOT / "stores-r3",
}
DATASET = ROOT / "wcatbench-home/datasets/full-use-1x-180-a4c03e18"
CHOICE = {
    "answer-key": "r2",
    "none": "r2",
    "memo-full": "r3",
    "mem0-oss": "r2",
    "openviking": "r2",
    "memory-bank": "r3",
    "files-rg": "r3",
    "memo-limited": "r1",
}
CLAUDE = {"answer-key": "r2-claude", "none": "r2-claude", "memo-full": "r2-claude", "files-rg": "r1-claude2"}

verdicts = []
for batch in BATCHES:
    path = ROOT / "blind-r2" / batch / "judge-claude-sub" / "verdicts-unblinded.json"
    verdicts += json.loads(path.read_text())
runs = {name: get_settings().home / "runs" / name for name in RUN_STORES}
memo_dbs = {
    name: {"1x": root / ("1x-claude" if "claude" in name else "1x") / "memo-full" / "wirecat-state" / "wirecat.db"}
    for name, root in RUN_STORES.items()
}
rows = full_use_tables.collect(runs, {"1x": DATASET}, memo_dbs, verdicts)
final = full_use_tables.compose(rows, CHOICE, "1x-final") + full_use_tables.compose(rows, CLAUDE, "1x-final-claude")
full_use_tables.write(OUT, final)
print((OUT / "tables.md").read_text())

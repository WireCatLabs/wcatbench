"""One row per contestant store build at 1x, from the build's own files. Writes tables-r2/store-build.json."""

import json
import os
from pathlib import Path

# The operator's run folder: stores, stores-r2, blind-r2, tables-r2 and wcatbench-home live under it.
ROOT = Path(os.environ["WCATBENCH_FULL_USE_ROOT"])
OUT = ROOT / "tables-r2" / "store-build.json"
MINI = {"in": 0.25, "out": 2.0}
EMBED = 0.02
TERRA = {"in": 2.0, "cached": 0.20, "out": 12.0}

memo = json.loads((ROOT / "stores-r2/1x/memo-full/built.json").read_text())
mem0_ledger = json.loads((ROOT / "stores-r2/1x/mem0-oss/ledger.jsonl").read_text().splitlines()[0])
mem0_usage = json.loads((ROOT / "stores-r2/1x/mem0-oss/full-use/usage.jsonl").read_text().splitlines()[0])
ov_ledger = json.loads((ROOT / "stores-r2/1x/openviking/ledger.jsonl").read_text().splitlines()[0])
bank = json.loads((ROOT / "stores/1x/memory-bank/curated.json").read_text())
bu = bank["usage"]
rows = [
    {
        "contestant": "memo-full",
        "run": "r2",
        "seconds": memo["seconds"],
        "model_calls": "0 to a provider (local EmbeddingGemma)",
        "api_usd": 0.0,
        "data_goes_to": "stays on the computer",
        "source": "stores-r2/1x/memo-full/built.json",
    },
    {
        "contestant": "mem0-oss",
        "run": "r2",
        "seconds": mem0_ledger["seconds"],
        "model_calls": f"{mem0_usage['chat_calls']} gpt-5-mini, {mem0_usage['embedding_calls']} text-embedding-3-small",
        "api_usd": round(
            (
                mem0_usage["input_tokens"] * MINI["in"]
                + mem0_usage["output_tokens"] * MINI["out"]
                + mem0_usage["embedding_tokens"] * EMBED
            )
            / 1e6,
            2,
        ),
        "data_goes_to": "OpenAI",
        "source": "stores-r2/1x/mem0-oss/ledger.jsonl, full-use/usage.jsonl (first line, the ingest)",
    },
    {
        "contestant": "openviking",
        "run": "r2",
        "seconds": ov_ledger["seconds"],
        "model_calls": "not logged by OpenViking",
        "api_usd": None,
        "api_usd_estimate": 1.0,
        "data_goes_to": "OpenAI",
        "source": "stores-r2/1x/openviking/ledger.jsonl",
    },
    {
        "contestant": "memory-bank",
        "run": "r1",
        "seconds": bank["seconds"],
        "model_calls": "one agent session",
        "tokens": {
            "input_uncached": bu["input_tokens"],
            "cached": bu["cache_read_tokens"],
            "output": bu["output_tokens"],
        },
        "api_usd": 0.0,
        "api_usd_at_api_prices": round(
            (
                bu["input_tokens"] * TERRA["in"]
                + bu["cache_read_tokens"] * TERRA["cached"]
                + bu["output_tokens"] * TERRA["out"]
            )
            / 1e6,
            2,
        ),
        "data_goes_to": "OpenAI (the agent's provider, on the Codex sign-in)",
        "source": "stores/1x/memory-bank/curated.json",
    },
]
OUT.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
print(json.dumps(rows, indent=1, ensure_ascii=False))

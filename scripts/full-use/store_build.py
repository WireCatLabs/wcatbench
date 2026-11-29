"""One row per contestant store build at 1x, from the build's own files. Writes tables-r4/store-build.json.
memo and Memory Bank from r4, Mem0 and OpenViking from r2 (the same corpus)."""

import json
import os
from pathlib import Path

# The operator's run folder: stores, stores-r2, blind-r2, tables-r2 and wcatbench-home live under it.
ROOT = Path(os.environ["WCATBENCH_FULL_USE_ROOT"])
OUT = ROOT / "tables-r4" / "store-build.json"
MINI = {"in": 0.25, "out": 2.0}
EMBED = 0.02
TERRA = {"in": 2.0, "cached": 0.20, "write": 2.50, "out": 12.0}

MEMO = ROOT / "stores-r4/1x/memo-full"
memo = json.loads((MEMO / "built.json").read_text())


def megabytes(paths: list[Path]) -> float:
    return round(sum(p.stat().st_size for p in paths if p.is_file() and not p.is_symlink()) / 1e6, 1)


memo_files = [p for p in MEMO.rglob("*") if p.relative_to(MEMO).parts[0] != "inbox"]
memo_models = megabytes([p for p in memo_files if "models" in p.relative_to(MEMO).parts])
memo_store = round(megabytes(memo_files) - memo_models, 1)
mem0_ledger = json.loads((ROOT / "stores-r2/1x/mem0-oss/ledger.jsonl").read_text().splitlines()[0])
mem0_usage = json.loads((ROOT / "stores-r2/1x/mem0-oss/full-use/usage.jsonl").read_text().splitlines()[0])
ov_ledger = json.loads((ROOT / "stores-r2/1x/openviking/ledger.jsonl").read_text().splitlines()[0])
bank = json.loads((ROOT / "stores-r4/1x/memory-bank/curated.json").read_text())
bu = bank["usage"]
uncached = bu["input_tokens"] - bu["cache_read_tokens"] - bu.get("cache_write_tokens", 0)
rows = [
    {
        "contestant": "memo-full",
        "run": "r4",
        "seconds": memo["seconds"],
        "steps": memo["steps"],
        "store_mb": memo_store,
        "models_mb": memo_models,
        "model_calls": "0 to a provider (local EmbeddingGemma)",
        "api_usd": 0.0,
        "data_goes_to": "stays on the computer",
        "source": "stores-r4/1x/memo-full/built.json, file sizes",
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
        "run": "r4",
        "seconds": bank["seconds"],
        "files": bank["files"],
        "model_calls": "one agent session",
        "tokens": {
            # Hermes's usage file counts the cache inside input_tokens.
            "input_all": bu["input_tokens"],
            "input_uncached": uncached,
            "cached": bu["cache_read_tokens"],
            "output": bu["output_tokens"],
        },
        "api_usd": 0.0,
        "api_usd_at_api_prices": round(
            (
                uncached * TERRA["in"]
                + bu["cache_read_tokens"] * TERRA["cached"]
                + bu.get("cache_write_tokens", 0) * TERRA["write"]
                + bu["output_tokens"] * TERRA["out"]
            )
            / 1e6,
            2,
        ),
        "data_goes_to": "OpenAI (the agent's provider, on the Codex sign-in)",
        "source": "stores-r4/1x/memory-bank/curated.json",
    },
]
OUT.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
print(json.dumps(rows, indent=1, ensure_ascii=False))

"""Graphiti 0.32.1 for round 2, run by Graphiti's own venv (graphiti-core[falkordblite]==0.32.1), not wcatbench's.

  build    the archive's units as Graphiti episodes, through add_episode_bulk with each unit's date as reference_time
  facts    search_memory_facts' search (graphiti.search, hybrid RRF): facts with their validity and source episodes
  nodes    search_nodes' search (NODE_HYBRID_SEARCH_RRF): entities with their summaries
  episode  one episode's stored text, by uuid
  export   every episode, fact and node summary as JSON lines, for the setup gate (not a relay verb)

Graphiti ships no CLI; its MCP server is how an agent reads it. The read commands here are a thin CLI over the same
graphiti-core calls the MCP read tools make, with no write path (round config AM-18 names the deviation). The LLM is
the Codex subscription behind the owner's local CLIProxyAPI, through Graphiti's default OpenAIClient (the Responses API
with strict schemas, which Codex requires) and its default model; embeddings are bge-m3 on a local Ollama; the graph is
embedded FalkorDB Lite in the store folder. Telemetry is off.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ["GRAPHITI_TELEMETRY_ENABLED"] = "false"

from graphiti_core import Graphiti
from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.driver.falkordb_driver import FalkorDriver
from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig
from graphiti_core.llm_client.config import LLMConfig
from graphiti_core.llm_client.openai_client import OpenAIClient
from graphiti_core.nodes import EpisodeType, EpisodicNode
from graphiti_core.search.search_config_recipes import NODE_HYBRID_SEARCH_RRF
from graphiti_core.utils.bulk_utils import RawEpisode
from openai import AsyncOpenAI
from redislite.async_falkordb_client import AsyncFalkorDB

PROXY = os.environ.get("GRAPHITI_LLM_BASE_URL", "http://127.0.0.1:8317/v1")
KEY_FILE = Path("/home/leemour/.config/cliproxyapi/api-key")
EMBEDDINGS = os.environ.get("GRAPHITI_EMBEDDINGS_URL", "http://127.0.0.1:11535/v1")
# Round 3 names its own embedder (an English corpus; bge-m3 is no longer pulled on this machine); round 2 keeps these.
EMBEDDING_MODEL = os.environ.get("GRAPHITI_EMBEDDING_MODEL", "bge-m3")
EMBEDDING_DIM = int(os.environ.get("GRAPHITI_EMBEDDING_DIM", "1024"))
GROUP = "me"
CHUNK = 10
# The Codex window is shared with Hindsight, Hermes sessions and the wcat re-measure, which has priority (2026-12-03):
# a limit reply, low disk or this file stops the build at a chunk boundary; a rerun resumes after the done units.
PAUSE = Path(os.environ.get("GRAPHITI_PAUSE_FILE", "/home/leemour/.cache/wcat-bench2/rivals/PAUSE-graphiti"))
MIN_FREE = 3 * 1024**3
LIMIT = re.compile(r"(?i)\b429\b|rate.?limit|usage.?limit|quota|too many requests")


class NoRerank(CrossEncoderClient):
    """RRF search ranks without a cross-encoder; this keeps Graphiti from building its OpenAI reranker."""

    async def rank(self, query: str, passages: list[str]) -> list[tuple[str, float]]:
        return [(p, 1.0 / (n + 1)) for n, p in enumerate(passages)]


class Usage:
    def __init__(self) -> None:
        self.calls = 0
        self.failed = 0
        self.prompt = 0
        self.completion = 0

    def counted(self, call):
        async def run(*args, **kwargs):
            self.calls += 1
            try:
                response = await call(*args, **kwargs)
            except Exception:
                self.failed += 1
                raise
            usage = response.usage
            if usage:
                self.prompt += getattr(usage, "input_tokens", None) or getattr(usage, "prompt_tokens", 0) or 0
                self.completion += getattr(usage, "output_tokens", None) or getattr(usage, "completion_tokens", 0) or 0
            return response

        return run

    def wrap(self, client: AsyncOpenAI) -> AsyncOpenAI:
        client.responses.parse = self.counted(client.responses.parse)  # type: ignore[method-assign]
        client.chat.completions.create = self.counted(client.chat.completions.create)  # type: ignore[method-assign]
        return client

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "failed": self.failed,
            "prompt_tokens": self.prompt,
            "completion_tokens": self.completion,
        }


def graph(store: Path, model: str, usage: Usage | None = None, key: str = "none") -> Graphiti:
    llm = AsyncOpenAI(api_key=key, base_url=PROXY)
    if usage:
        llm = usage.wrap(llm)
    return Graphiti(
        graph_driver=FalkorDriver(falkor_db=AsyncFalkorDB(dbfilename=str(store / "graph.db"))),
        llm_client=OpenAIClient(
            config=LLMConfig(api_key=key, model=model, small_model=model, base_url=PROXY), client=llm
        ),
        embedder=OpenAIEmbedder(
            config=OpenAIEmbedderConfig(
                api_key="local", base_url=EMBEDDINGS, embedding_model=EMBEDDING_MODEL, embedding_dim=EMBEDDING_DIM
            )
        ),
        cross_encoder=NoRerank(),
        # The LLM is the owner's ChatGPT account through a proxy; 3 at a time after it answered "overloaded".
        max_coroutines=int(os.environ.get("GRAPHITI_MAX_COROUTINES", "3")),
    )


async def build(store: Path, units_file: Path, model: str, limit: int) -> dict:
    units = json.loads(units_file.read_text())[: limit or None]
    status = store / "status.csv"
    rows = [line.split(",", 2) for line in status.read_text().splitlines()[1:]] if status.exists() else []
    done = {row[0] for row in rows if row[1] == "done"}
    usage = Usage()
    g = graph(store, model, usage, KEY_FILE.read_text().strip())
    await g.build_indices_and_constraints()
    started = time.monotonic()
    todo = [u for u in units if u["id"] not in done]
    # A header is written once: a run paused before its first chunk leaves a header and no rows.
    new = not status.exists() or not status.read_text().strip()
    with status.open("a") as handle:
        if new:
            handle.write("id,status,detail,time\n")
        stopped = None
        for n in range(0, len(todo), CHUNK):
            if PAUSE.exists():
                stopped = f"paused by {PAUSE}"
            elif shutil.disk_usage(store).free < MIN_FREE:
                stopped = "under 3 GB free"
            if stopped:
                break
            chunk = todo[n : n + CHUNK]
            before = usage.as_dict()
            episodes = [
                RawEpisode(
                    name=u["id"],
                    content=u["content"],
                    source=EpisodeType.text,
                    source_description=u["kind"],
                    reference_time=datetime.fromisoformat(u["iso"]),
                )
                for u in chunk
            ]
            try:
                # add_episode_bulk saves episodes before it extracts, so a failed or killed chunk leaves them behind
                # and a redo would add them again under new uuids (review r3-more-small-codex FIND-2).
                left, _, _ = await g.driver.clone(database=GROUP).execute_query(
                    "MATCH (n:Episodic) WHERE n.name IN $names RETURN n.uuid AS uuid", names=[u["id"] for u in chunk]
                )
                for record in left:
                    await g.remove_episode(record["uuid"], group_id=GROUP)
                await g.add_episode_bulk(episodes, group_id=GROUP)
                state, detail = "done", ""
            except Exception as error:  # noqa: BLE001
                state, detail = "error", str(error)[:200].replace(",", ";").replace("\n", " ")
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            handle.writelines(f"{u['id']},{state},{detail},{stamp}\n" for u in chunk)
            handle.flush()
            spent = {k: v - before[k] for k, v in usage.as_dict().items()}
            print(
                f"episodes {n + len(chunk)}/{len(todo)} {state} chunk {spent} total {usage.as_dict()}",
                f"{time.monotonic() - started:.0f} s",
                flush=True,
            )
            # Any failed chunk stops the build: a limit reply waits for its window, and an overloaded upstream
            # (502/503, 690 failed calls on 2026-12-03 while the build ran on) is retried later; a resume redoes only
            # the units not done.
            if state == "error":
                stopped = f"{'Codex limit' if LIMIT.search(detail) else 'chunk failed'}: {detail[:120]}"
                break
    await g.close()
    result = {"units": len(units), "llm": usage.as_dict(), "seconds": round(time.monotonic() - started), "model": model}
    return result | {"stopped": stopped} if stopped else result


def when(value) -> str | None:
    return value.isoformat() if value else None


async def facts(store: Path, query: str, limit: int) -> list[dict]:
    g = graph(store, "none")
    edges = await g.search(query, group_ids=[GROUP], num_results=limit)
    await g.close()
    return [
        {
            "fact": e.fact,
            "valid_at": when(e.valid_at),
            "invalid_at": when(e.invalid_at),
            "created_at": when(e.created_at),
            "episodes": e.episodes,
            "uuid": e.uuid,
        }
        for e in edges
    ]


async def nodes(store: Path, query: str, limit: int) -> list[dict]:
    g = graph(store, "none")
    config = NODE_HYBRID_SEARCH_RRF.model_copy(deep=True)
    config.limit = limit
    found = await g.search_(query, config=config, group_ids=[GROUP])
    await g.close()
    return [{"name": n.name, "summary": n.summary, "labels": n.labels, "uuid": n.uuid} for n in found.nodes]


async def episode(store: Path, uuid: str) -> dict:
    g = graph(store, "none")
    node = await EpisodicNode.get_by_uuid(g.driver, uuid)
    await g.close()
    return {
        "name": node.name,
        "valid_at": when(node.valid_at),
        "source": node.source_description,
        "content": node.content,
    }


# `units` names the episodes (one per unit, named by the unit id) each item came from, so coverage can count a value
# only inside its own evidence records; round 2 reads `text` alone.
# `kind` separates the raw episode text Graphiti keeps from what it extracted (facts, entity summaries), so coverage
# can say which one held a value (review r3-more-small-codex FIND-5).
EXPORT = (
    "MATCH (n:Episodic) RETURN n.content AS text, [n.name] AS units, 'episode' AS kind",
    "MATCH ()-[e:RELATES_TO]->() RETURN e.fact AS text, e.episodes AS episodes, 'fact' AS kind",
    "MATCH (n:Entity) OPTIONAL MATCH (ep:Episodic)-[:MENTIONS]->(n) "
    "RETURN n.name + ': ' + coalesce(n.summary, '') AS text, collect(ep.name) AS units, 'entity' AS kind",
)


async def export(store: Path) -> int:
    """Everything the graph holds as text, one JSON line each, for the setup gate (not a relay verb)."""
    g = graph(store, "none")
    # FalkorDB keeps one graph per group id; the default database is empty.
    driver = g.driver.clone(database=GROUP)
    named, _, _ = await driver.execute_query("MATCH (n:Episodic) RETURN n.uuid AS uuid, n.name AS name")
    unit_of = {record["uuid"]: record["name"] for record in named}
    count = 0
    for query in EXPORT:
        records, _, _ = await driver.execute_query(query)
        for record in records:
            if record.get("text"):
                units = record.get("units") or [unit_of.get(uuid) for uuid in record.get("episodes") or []]
                line = {"text": record["text"], "units": [unit for unit in units if unit], "kind": record.get("kind")}
                print(json.dumps(line, ensure_ascii=False))
                count += 1
    await g.close()
    return count


def main() -> int:
    parser = argparse.ArgumentParser(prog="graphiti", description="Graphiti memory (read-only search)")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help=argparse.SUPPRESS)
    b.add_argument("--units", required=True)
    b.add_argument("--model", required=True)
    b.add_argument("--limit", type=int, default=0)
    f = sub.add_parser("facts", help="facts about the query, with when they held and their source episodes")
    f.add_argument("query")
    f.add_argument("--limit", type=int, default=10)
    n = sub.add_parser("nodes", help="people, places and things matching the query, with summaries")
    n.add_argument("query")
    n.add_argument("--limit", type=int, default=10)
    e = sub.add_parser("episode", help="the full stored text of one episode, by uuid")
    e.add_argument("uuid")
    sub.add_parser("export", help=argparse.SUPPRESS)
    args = parser.parse_args()
    store = Path(os.environ["GRAPHITI_STORE"])
    if args.command == "export":
        asyncio.run(export(store))
        return 0
    if args.command == "build":
        result = asyncio.run(build(store, Path(args.units), args.model, args.limit))
        if result.get("stopped"):
            print(json.dumps(result, ensure_ascii=False, indent=1))
            return 75
    elif args.command == "facts":
        result = asyncio.run(facts(store, args.query, args.limit))
    elif args.command == "nodes":
        result = asyncio.run(nodes(store, args.query, args.limit))
    else:
        result = asyncio.run(episode(store, args.uuid))
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

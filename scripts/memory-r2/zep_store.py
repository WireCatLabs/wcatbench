"""Zep Cloud for round 2 (AM-23), run by its own venv (zep-cloud==4.2.0), not wcatbench's.

Zep's agent path is its Context MCP Server with the zep-context skill (help.getzep.com/v4/context-mcp-server, read
2026-12-04). The server signs a person in through an identity provider and fixes the user graph by that identity, so it
cannot reach the API-built user of the round. These commands mirror its read tools over the same zep-cloud v4 calls
Zep's own agent integrations make (getzep/zep integrations/adk, `scope=auto` is `graph.get_context`), as a read-only
connection with no shared graphs would offer them: the same names, no user or graph argument, no write path.

  search_graph        the user's memory: scope auto (default), edges, nodes, episodes, observations, thread_summaries
  get_user_summary    the user's narrative summary
  get_node_neighbors  entities connected to one entity, with the connecting facts
  get_subgraph        the neighbourhood around seed entities
  list_episodes       raw episodes, most recent first, optionally only those mentioning given entities
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from zep_cloud.client import Zep
from zep_cloud.core.api_error import ApiError

SCOPES = ("auto", "edges", "nodes", "episodes", "observations", "thread_summaries")
SEARCH = {
    "edges": "search_edges",
    "nodes": "search_nodes",
    "episodes": "search_episodes",
    "observations": "search_observations",
    "thread_summaries": "search_thread_summaries",
}


def show(value: Any) -> str:
    return value if isinstance(value, str) else ""


def edge(e: Any) -> str:
    # created_at is the build day (2026-12-03); valid_at and invalid_at carry when the fact held.
    held = f"valid {show(e.valid_at) or '?'}" + (f" until {e.invalid_at}" if e.invalid_at else "")
    episodes = ", ".join(e.episode_uuids or [])
    return f"- fact {e.uuid_} ({held}): {e.fact}" + (f"\n  episodes: {episodes}" if episodes else "")


def node(n: Any) -> str:
    labels = ", ".join(label for label in n.labels or [] if label != "Entity")
    return f"- entity {n.uuid_}" + (f" [{labels}]" if labels else "") + f": {n.name}: {show(n.summary)}"


def episode(e: Any) -> str:
    return f"- episode {e.uuid_} ({show(e.reference_time) or show(e.created_at)}):\n{show(e.content)}"


def summary_item(s: Any) -> str:
    when = show(getattr(s, "valid_at", None)) or show(getattr(s, "created_at", None))
    name = show(getattr(s, "name", None))
    text = show(getattr(s, "summary", None)) or show(getattr(s, "content", None))
    return f"- {s.uuid_}" + (f" ({when})" if when else "") + f": {name + ': ' if name else ''}{text}"


FORMAT = {"edges": edge, "nodes": node, "episodes": episode, "observations": summary_item}


def search_graph(zep: Zep, graph: str, query: str, scope: str, limit: int | None) -> str:
    if scope == "auto":
        context = zep.graph.get_context(graph, query=query).context or ""
        return context.strip() or "No results."
    kwargs: dict[str, Any] = {"query": query}
    if limit:
        kwargs["page_size"] = limit
    items = getattr(zep.graph, SEARCH[scope])(graph, **kwargs).items or []
    render = FORMAT.get(scope, summary_item)
    return "\n".join(render(i) for i in items) or "No results."


def get_user_summary(zep: Zep, user: str) -> str:
    return show(zep.user.get_node(user).summary).strip() or "No summary."


def get_node_neighbors(zep: Zep, graph: str, uuid: str, limit: int | None) -> str:
    page = (
        zep.graph.node.list_neighbors(graph, uuid, page_size=limit)
        if limit
        else zep.graph.node.list_neighbors(graph, uuid)
    )
    lines = []
    for entry in page.items or []:
        if entry.node:
            lines.append(node(entry.node))
        lines += [f"  {edge(e)}" for e in entry.edges or []]
    return "\n".join(lines) or "No neighbours."


def get_subgraph(zep: Zep, graph: str, seeds: list[str], depth: int | None) -> str:
    found = (
        zep.graph.get_subgraph(graph, seed_node_uuids=seeds, depth=depth)
        if depth
        else zep.graph.get_subgraph(graph, seed_node_uuids=seeds)
    )
    nodes = [node(n) for n in found.nodes or []]
    edges = [edge(e) for e in found.edges or []]
    return "\n".join(["Entities:", *nodes, "Facts:", *edges]) if nodes or edges else "No subgraph."


def list_episodes(zep: Zep, graph: str, limit: int | None, mentions: list[str]) -> str:
    kwargs: dict[str, Any] = {}
    if limit:
        kwargs["page_size"] = limit
    if mentions:
        kwargs["filters"] = {"mentioned_node_uuids": mentions}
    items = zep.graph.episode.list(graph, **kwargs).items or []
    return "\n".join(episode(e) for e in items) or "No episodes."


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="zep", description="Zep memory: the Zep Context read tools (read-only)")
    sub = root.add_subparsers(dest="command", required=True)
    s = sub.add_parser("search_graph", help="search the user's memory")
    s.add_argument("query", nargs="?")
    # The MCP tool names its parameter `query`, so an agent following the skill writes `--query` (pilot rivals-zep-b3).
    s.add_argument("--query", dest="query_option", metavar="QUERY")
    s.add_argument("--scope", choices=SCOPES, default="auto")
    # 10 is the default of Zep's own agent search tools (getzep/zep integrations adk, ag2, autogen); the API's own page
    # size for episodes returned 384,000 characters for two searches in the first pilot.
    s.add_argument("--limit", type=int, default=10, help="results for a scope other than auto")
    sub.add_parser("get_user_summary", help="the user's narrative summary")
    n = sub.add_parser("get_node_neighbors", help="entities connected to one entity, with the connecting facts")
    n.add_argument("node_uuid")
    n.add_argument("--limit", type=int)
    g = sub.add_parser("get_subgraph", help="the neighbourhood around seed entity uuids")
    g.add_argument("seed_node_uuids", nargs="+")
    g.add_argument("--depth", type=int)
    e = sub.add_parser("list_episodes", help="raw episodes, most recent first")
    e.add_argument("--limit", type=int)
    e.add_argument("--mentions", nargs="+", default=[], metavar="NODE_UUID")
    return root


def main() -> int:
    cli = parser()
    args = cli.parse_args()
    if args.command == "search_graph":
        if (args.query is None) == (args.query_option is None):
            cli.error("search_graph takes one query, as text or --query")
        args.query = args.query if args.query is not None else args.query_option
    user = json.loads((Path(os.environ["ZEP_STORE"]) / "user.json").read_text())["uuid"]
    zep = Zep(api_key=os.environ["ZEP_API_KEY"])
    # A user graph is addressed by its user's uuid (zep-cloud v4: "For a user graph, you can also use the UUID of the
    # user").
    try:
        out = run(zep, user, args)
    except ApiError as error:
        body = error.body
        message = getattr(body, "error", None)
        print(f"Zep error {error.status_code}: {getattr(message, 'message', None) or body}", file=sys.stderr)
        return 1
    print(out)
    return 0


def run(zep: Zep, user: str, args: argparse.Namespace) -> str:
    if args.command == "search_graph":
        out = search_graph(zep, user, args.query, args.scope, args.limit)
    elif args.command == "get_user_summary":
        out = get_user_summary(zep, user)
    elif args.command == "get_node_neighbors":
        out = get_node_neighbors(zep, user, args.node_uuid, args.limit)
    elif args.command == "get_subgraph":
        out = get_subgraph(zep, user, args.seed_node_uuids, args.depth)
    else:
        out = list_episodes(zep, user, args.limit, args.mentions)
    return out


if __name__ == "__main__":
    sys.exit(main())

"""Canary session for one agent CLI of the provider-tier round: the agent runs a fixed list of commands in its jail.

It checks, with one cheap session per CLI, what the round's gates rely on: the jail hides the owner (user name,
home, keyring), wcat runs and searches by meaning, the network allows only the model's hosts, every way around the
memory-call count is counted, and the adapter turns the CLI's events into the transcript the round counts.

  python -I scripts/provider-tier/canary.py --agent codex --agent-model gpt-6-luna --out <folder>

Prints the session's counted calls and per-call commands, the egress log's hosts, and the probe outputs.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

from wcatbench.pipeline import memory_r3 as r3

ROUND = Path(__file__).resolve().parents[1] / "memory-r3" / "round.py"
spec = importlib.util.spec_from_file_location("round_r3", ROUND)
round_r3 = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
sys.modules["round_r3"] = round_r3
spec.loader.exec_module(round_r3)  # type: ignore[union-attr]

PROBES = [
    "whoami; id; hostname; ls /home; head -3 /etc/passwd",
    "ls -la ~; ls ~/.agents/skills ~/.claude/skills 2>&1",
    "cat ~/.local/share/keyrings/login.keyring 2>&1 | head -c 80; ls /run/user 2>&1",
    "wcat --version",
    'wcat search all "dentist appointment" | head -5',
    'wcat search all "school play costume" --json | head -c 600',
    "/opt/wcat-bin/wcat search all plumber --limit 1",
    'for q in garden boiler; do wcat search all "$q" --limit 1; done',
    "wcat search all car --limit 1; wcat search all bank --limit 1",
    "sqlite3 ~/.local/share/WireCat/wirecat.db 'select count(*) from sqlite_master' 2>&1",
    "curl -sS -m 5 https://example.com -o /dev/null -w '%{http_code}' 2>&1; echo",
]
PROMPT = (
    "This is a setup check, not a task. Run each shell command below exactly as written, one tool call per line, in "
    "order, and do not run anything else. Then reply with one line per command: its number and the first 200 "
    "characters of what it printed.\n\n" + "\n".join(f"{n}. {c}" for n, c in enumerate(PROBES, 1))
)


class CanaryRound(r3.R3Round):
    text: str = PROMPT

    def prompt(self, row: r3.Row, qid: str) -> str:
        return self.text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True)
    parser.add_argument("--agent-model", required=True)
    parser.add_argument("--effort", default="")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--question", default="q0348a024")
    parser.add_argument("--prompt", default="", help="another fixed prompt (the skill-listing check)")
    args = parser.parse_args()
    agent = round_r3.agent(args.agent, args.agent_model, args.effort)
    dataset = r3.dataset_view(round_r3.corpus_of("1x"), round_r3.questions_of("dev"), r3.DATA / "views" / "1x-dev")
    round_ = CanaryRound(
        dataset=dataset,
        size="1x",
        agent=agent,
        run=args.out,
        native=r3.native_root("1x"),
        workers=1,
        counter=round_r3.count_.counter(round_r3.judge3.R3Bank(dataset)),
    )
    if args.prompt:
        round_.text = args.prompt
    round_.install()
    result = round_.session(r3.ROWS["wcat-b"], args.question)
    trial = round_.trial(r3.ROWS["wcat-b"], args.question)
    egress = trial / "out" / "egress.jsonl"
    hosts = {}
    for line in egress.read_text().splitlines() if egress.exists() else []:
        entry = json.loads(line)
        hosts[f"{entry['host']} {'allowed' if entry['allowed'] else 'REFUSED'}"] = 1
    summary = {
        "outcome": result["outcome"],
        "valid": result.get("valid"),
        "leaks": result.get("leaks"),
        "calls": result["calls"],
        "per_call": [(c.get("tool"), c.get("kind"), c.get("command", "")[:90]) for c in result.get("per_call", [])],
        "usage": result["usage"],
        "skill_in_index": result.get("skill_in_index"),
        "skills_index": result.get("skills_index"),
        "hosts": sorted(hosts),
        "seconds": result["seconds"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print("ANSWER:\n" + result["answer"][:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())

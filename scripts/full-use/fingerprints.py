"""System-prompt fingerprints: the prompt Hermes sent each session (its state.db), with the parts that change by
session or provider normalized, hashed, and diffed against the first trial given.

Every contestant should match apart from the one tool line in the task prompt (which is the user message, not the
system prompt) and Memory Bank's AGENTS.md block. Run as
`uv run python scripts/full-use/fingerprints.py <trial folder> <trial folder> ...`.
"""

import difflib
import hashlib
import re
import sqlite3
import sys
from pathlib import Path

VARIABLE = (
    (re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d)?(\.\d+)?([+-]\d\d:\d\d|Z)?"), "<time>"),
    (re.compile(r"\b\d{4}-\d\d-\d\d\b"), "<date>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "<uuid>"),
    (re.compile(r"\b\d{8}_\d{6}_[0-9a-f]+\b"), "<session>"),
    (re.compile(r"(/var/tmp/wcat-dapi/hermes-home[\w-]*|/home/\S+?/hermes-home-api-w\d)"), "<hermes-home>"),
    (re.compile(r"Provider: \S+"), "Provider: <provider>"),
    (re.compile(r"Conversation started: [^\n(]+"), "Conversation started: <day> "),
)


def prompts(trial: Path) -> list[str]:
    connection = sqlite3.connect(f"file:{trial / 'hermes-home-after' / 'state.db'}?mode=ro", uri=True)
    try:
        return [row[0] for row in connection.execute("SELECT prompt FROM system_prompts ORDER BY hash")]
    finally:
        connection.close()


def normalized(text: str) -> str:
    for pattern, token in VARIABLE:
        text = pattern.sub(token, text)
    return text


trials = [Path(arg) for arg in sys.argv[1:]]
base: dict[str, str] = {}
for trial in trials:
    # Hermes stores two: the tool schemas (JSON) and the system text. Each is compared with its own kind.
    texts = {("tools" if text.lstrip().startswith("{") else "text"): normalized(text) for text in prompts(trial)}
    marks = "  ".join(
        f"{kind} {hashlib.sha256(text.encode()).hexdigest()[:12]}" for kind, text in sorted(texts.items())
    )
    print(f"{marks}  {trial}")
    for kind, text in sorted(texts.items()):
        if kind not in base:
            base[kind] = text
            continue
        for line in difflib.unified_diff(base[kind].splitlines(), text.splitlines(), lineterm="", n=0):
            if not line.startswith(("---", "+++")):
                print(f"    {kind} {line[:160]}")

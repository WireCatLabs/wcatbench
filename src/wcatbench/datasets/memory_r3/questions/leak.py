"""The answer-leak gate (IDEA-21, owner approval 2026-12-04), after the error pass and before the BM25 gate.

1. Script: a question whose own text holds its answer value (a number, a date, a name, or a word value's content
   stems) leaks and is dropped.
2. Model: the family that did not write the set answers each question with no archive; a question it answers right
   (every required form in the reply) needs no memory and is dropped.

Dropped questions go to `leaked.json`; `replace` draws spares for them like for audit rejections.
"""

from __future__ import annotations

from typing import Any

from wcatbench.datasets.memory_r3.questions import text

PROMPT = """Answer the question below as well as you can. You have no access to the asker's messages, mail, calendar,
files or any other personal data: only what you know in general. If you cannot know the answer, reply exactly
"I don't know". Reply with the answer only, in one short line.

Question: {question}"""
UNKNOWN = ("i don't know", "i do not know", "don't know", "dont know")


def value_forms(key: dict[str, Any]) -> list[str]:
    """The answer forms a question must not hold: every value form and required form that is not a bare small number
    or day (those recur in ordinary wording)."""
    forms = [str(f) for f in [*(key.get("value_forms") or []), *(key.get("required") or [])] if f]
    return [f for f in dict.fromkeys(forms) if not text.weak(f)]


def in_question(key: dict[str, Any]) -> list[str]:
    """The answer forms the question text itself holds."""
    question = str(key.get("text") or "")
    return [f for f in value_forms(key) if text.holds(question, [f])]


def prompt(key: dict[str, Any]) -> str:
    return PROMPT.format(question=key["text"])


def answered(key: dict[str, Any], reply: str) -> bool:
    """The no-archive reply is right: it is not a refusal and holds every required form."""
    said = reply.strip().lower()
    if not said or any(said.startswith(u) for u in UNKNOWN):
        return False
    required = [str(f) for f in key.get("required") or [] if f]
    return bool(required) and all(text.holds(reply, [form]) for form in required)

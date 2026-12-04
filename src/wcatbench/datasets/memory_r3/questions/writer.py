"""The question writers (DESIGN §6.1, §7.2): dev is written by Codex and audited by Claude, held-out is written by
Claude and audited by Codex, each with its own prompt text and its own half of the style cards.

The writer sees a whitelist of ledger fields (`writer_input`): subject, attribute, value, dates, status, people,
the arc's other facts, the as-of date and the persona card. Never a record's text, a statement's `wording_hint` or the
G4 wording."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.archive_round.world import parse
from wcatbench.datasets.memory_r3.questions import keys as qkeys
from wcatbench.datasets.memory_r3.questions.data import AS_OF_LINE, Round

FAMILY = {"dev": {"write": "codex", "audit": "claude"}, "heldout": {"write": "claude", "audit": "codex"}}
MODELS = {"codex": "gpt-5.6-terra", "claude": "opus"}
CODEX_EFFORT = "medium"
FACT_FIELDS = ("subject", "attribute", "value", "valid_from", "valid_to", "status")
OTHER_FACTS = 8

SYSTEM = (
    "You write test questions for a memory benchmark over a fictional person's archive. Everything is invented. "
    "Reply with one JSON object only, no prose, no Markdown fence."
)

FORM_RULES = """Forms:
- keywords: 2 to 6 words, no verb, the way people type into a search box
- dictation: one long run-on sentence with no punctuation, as speech-to-text writes it
- vague: a loose fragment or two, unsure, half a thought ("that thing with the boiler guy... when was it")
- sentence: one or two ordinary sentences
Every question asks one thing: no second question, no "and was that settled" or "and is it still on" tacked on.
Flags:
- no_source: do not name the app, chat, mailbox, file or the kind of record
- relative_date: place the time relative to today so it points to one period only ("last month", "a couple of
  weeks ago", "back in September", "about a year ago"). No seasons and no "last year" or "this year": today is late
  autumn, so "last autumn" could be either one. A month name alone only within the last 11 months; older, add the
  year ("September 2025")
- judgement: ask for a judgement on top of the fact ("am I free", "is it on track", "should I chase")
- two_meaning: use the given word in the sense of this arc ("launch", say), not its other sense
- typo, misremembered: ignore here; a later pass adds them"""

DEV_PROMPT = """{as_of}
You are {persona_name}. {persona}
Write how you would ask your AI assistant about something in your own messages, mail, calendar, documents, notes,
tasks, calls and payments. For each item below write one question in the item's form, with its flags. The answer is
the item's value: the question must lead to it, must never contain it, and must sound like you, not like a test.

{form_rules}

Ask in the first person. Never mention ids. Examples of how people ask:
{cards}

Reply: {{"questions": [{{"id": "...", "question": "..."}}]}}

Items:
{items}
"""

HELDOUT_PROMPT = """{as_of}
Speak as {persona_name} talking to an AI assistant that can search your personal archive (chats, email, calendar,
files, notes, tasks, call log, bank statements). {persona}

Each item is a fact from your life that you half remember. Write the question you would actually type or say to
find it. Use the item's form and flags. The value is the answer: lead to it without saying it, and without
repeating the exact wording a message would use. Ask as yourself, in the first person, never by id.

{form_rules}

Real people ask like this:
{cards}

Return JSON: {{"questions": [{{"id": "...", "question": "..."}}]}}

Items:
{items}
"""

ERROR_PROMPT = """Add human errors to questions people asked an AI assistant. Change only what each item's errors say
and keep the meaning, so the same answer still fits.
- typo "near-name": write the named person or project as its near-name twin would be written, or a one-letter slip
  ("Jon" for "John", "Steph" for "Stef")
- typo "mangled-name": write one name so badly it barely resembles itself, as speech-to-text does ("Shivaun" for
  "Siobhan")
- typo true: one ordinary typo or a speech-to-text slip in any word
- misremembered: get one side detail slightly wrong (the month, the weekday, who said it), never the asked value
- dictation: speech-to-text errors (a homophone, a missing word), no punctuation
Never add the answer. Return the question unchanged if it has no errors to add.

Reply: {{"questions": [{{"id": "...", "question": "..."}}]}}

Items:
{items}
"""

REWRITE_PROMPT = """These questions repeat too many of the rare words the archive itself uses, so plain keyword search
finds the answer without memory. Rewrite each one with the same meaning, form and flags, without the listed words
(no synonym-for-synonym swap of a name: keep people's names). Never add the answer.

Reply: {{"questions": [{{"id": "...", "question": "..."}}]}}

Items:
{items}
"""


def persona_card(data: Round) -> tuple[str, str]:
    owner = data.owner
    name = str(owner.get("name") or "the archive owner")
    if isinstance(data.world.get("persona"), str):
        return name, str(data.world["persona"])
    fields = {k: owner[k] for k in ("role", "employer", "city", "family", "hobbies", "summary") if owner.get(k)}
    card = "; ".join(f"{k}: {v}" for k, v in fields.items()) or "UK-based, works and has a family life"
    return name, card


def _value(data: Round, fact: dict[str, Any]) -> str:
    return qkeys.render(fact.get("value") or {}, data)


def writer_input(data: Round, item: dict[str, Any]) -> dict[str, Any]:
    """The only fields a writer sees for one item. Record text, `statements[].wording_hint` and the G4 wording never
    pass this point (tests seed sentinels into both and assert they do not reach a prompt)."""
    base: dict[str, Any] = {"id": item["id"], "form": item.get("form", "sentence"), "flags": _writer_flags(item)}
    if item.get("v3_type") == "unanswerable":
        spec = item["unanswerable"]
        base |= {
            "ask_about": f"the {str(spec['attribute']).replace('_', ' ')} of {data.subject_names(spec['subject'])[0]}",
            "never_name": spec.get("avoid", []),
        }
        if spec.get("about"):
            base["context"] = f"you know about its {str(spec['about']).replace('_', ' ')}"
        return base
    fact = data.facts[item["fact"]]
    base |= {
        "asked_as": item["v3_type"],
        "subject": data.subject_names(str(fact.get("subject")))[0],
        "attribute": str(fact.get("attribute") or "").replace("_", " "),
        "value": _value(data, fact),
        "valid_from": fact.get("valid_from"),
        "valid_to": fact.get("valid_to"),
        "status": fact.get("status"),
        "people": sorted(
            {data.subject_names(str(s.get("speaker")))[0] for s in fact.get("statements") or [] if s.get("speaker")}
        ),
    }
    if item["v3_type"] in ("latest value after a correction", "document version"):
        base["earlier_values"] = [_value(data, s) for s in qkeys.stale_facts(data, fact)]
    if item["v3_type"] == "contradiction":
        base["other_values"] = [_value(data, s) for s in qkeys.contradicting(data, fact)]
    others = [f for f in data.ledger if f.get("arc") == fact.get("arc") and f["fact"] != fact["fact"]][:OTHER_FACTS]
    base["same_matter"] = [
        {
            "subject": data.subject_names(str(f.get("subject")))[0],
            "attribute": str(f.get("attribute") or "").replace("_", " "),
            "value": _value(data, f),
            "status": f.get("status"),
        }
        for f in others
    ]
    return base


def _writer_flags(item: dict[str, Any]) -> dict[str, Any]:
    """Flags the writer applies; typo and misremembered belong to the error pass."""
    return {k: v for k, v in (item.get("flags") or {}).items() if k not in ("typo", "misremembered")}


def cards(path: Path, part: str) -> list[str]:
    """The approved style cards, one half per set: `## Dev` and `## Held-out` sections of numbered lines."""
    section = ""
    out: dict[str, list[str]] = {"dev": [], "heldout": []}
    for line in path.read_text().splitlines():
        if line.startswith("## "):
            low = line.lower()
            section = "heldout" if "held" in low else "dev" if "dev" in low else ""
            continue
        match = re.match(r"\s*\d+\.\s+(.*)", line)
        if section and match:
            out[section].append(match.group(1).strip())
    return out[part]


def call(family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool) -> str:
    if family == "codex":
        return llm.codex(prompt, MODELS["codex"], CODEX_EFFORT, ledger, step, step, private=private, timeout=1800)
    return llm.claude(prompt, SYSTEM, MODELS["claude"], ledger, step, timeout=1800)


Caller = Callable[[str, str, llm.Ledger, str, bool], str]


def ask(
    family: str, prompt: str, ledger: llm.Ledger, step: str, private: bool, raw: Path, caller: Caller = call
) -> dict[str, str]:
    """One call, its reply kept in `raw` (resume skips a call whose reply exists), parsed to {id: question}."""
    if raw.exists():
        reply = raw.read_text()
    else:
        reply = caller(family, prompt, ledger, step, private)
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(reply)
        if private:
            raw.chmod(0o600)
    return {str(q["id"]): str(q["question"]).strip() for q in parse(reply).get("questions", []) if q.get("id")}


def question_prompt(data: Round, part: str, items: list[dict[str, Any]], style: list[str]) -> str:
    name, card = persona_card(data)
    template = DEV_PROMPT if part == "dev" else HELDOUT_PROMPT
    return template.format(
        as_of=AS_OF_LINE,
        persona_name=name,
        persona=card,
        form_rules=FORM_RULES,
        cards="\n".join(f"- {c}" for c in style),
        items="\n".join(json.dumps(writer_input(data, i), ensure_ascii=False, default=str) for i in items),
    )


def error_prompt(drafts: dict[str, str], items: list[dict[str, Any]]) -> str:
    lines = []
    for item in items:
        flags = item.get("flags") or {}
        errors = {k: flags[k] for k in ("typo", "misremembered") if flags.get(k)}
        if item.get("form") == "dictation":
            errors["dictation"] = True
        lines.append(
            json.dumps({"id": item["id"], "question": drafts[item["id"]], "errors": errors}, ensure_ascii=False)
        )
    return ERROR_PROMPT.format(items="\n".join(lines))


def rewrite_prompt(texts: dict[str, str], avoid: dict[str, list[str]], items: list[dict[str, Any]]) -> str:
    lines = [
        json.dumps(
            {
                "id": i["id"],
                "question": texts[i["id"]],
                "form": i.get("form"),
                "flags": _writer_flags(i),
                "avoid_words": avoid.get(i["id"], []),
            },
            ensure_ascii=False,
        )
        for i in items
    ]
    return REWRITE_PROMPT.format(items="\n".join(lines))

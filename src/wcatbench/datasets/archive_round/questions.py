"""The question text for keys the script picked (design 14): Claude sees each key's events and its traps, and the
wording flags a seeded draw gave it (design 4.4), and writes only how the owner would ask. It never sees the corpus
and never chooses the key.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from wcatbench.core import dataset_files
from wcatbench.core.types import Question
from wcatbench.datasets.archive_round import llm, usage_prefix, world
from wcatbench.datasets.archive_round.specs import people_index

FORMS = ["keywords"] * 8 + ["dictation"] * 8 + ["mixed"] * 4 + ["sentence"] * 20
FLAGS = {"no_source": 16, "typo": 10, "two_meaning": 3, "misremembered": 3, "two_asks": 2}
SECOND = 8

SYSTEM = (
    "You write questions for a memory benchmark over a fictional person's archive. Everything is invented. Reply with "
    "one JSON object only, no prose, no Markdown fence."
)

PROMPT = """The archive owner is {owner}. He asks his AI assistant about his own archive (chats, mail, calls,
meetings, documents, notes, tasks, payments) in Russian, the way a busy person types or dictates to a phone. For each
key below, write the question he would ask. The answer is given; the question must lead to it, and must not be
answered by the traps (they are the near records that tempt a wrong answer).

Wording rules per key ("flags"):
- form "keywords": a fragment of 2–6 words, no verb («оплата корт октябрь сколько»);
- form "dictation": one long run-on sentence without punctuation, like speech-to-text;
- form "mixed": Russian with English words mixed in, as IT people talk;
- form "sentence": one or two ordinary sentences;
- "no_source": do not name the chat, the person or the kind of record where it was said;
- "typo": one name or project written with a typo or a speech-to-text error;
- "two_meaning": use one word that has another meaning elsewhere in the owner's life;
- "misremembered": get one detail slightly wrong (the month or who said it), as people do; the answer stays the same;
- "two_asks": two questions in one, both answered by this key.
Never date the question relative to now («сегодня», «вчера», «в прошлом месяце»): he asks weeks or months later,
so name the day or the month when the question needs one.
For an unanswerable key, ask exactly "ask_about": that subject for that project. Never put the answer's value in
the question or the second wording, not even as a misremembered guess («вроде 99»). Its second wording also asks
about that project only and never names the trap's project, league or chat.
He asks about himself in the first person («я перевёл», «мне писали»), never by his own name. A second wording never
names a part of the answer.
Type meanings: single = one fact; update = what is the current value (it changed); cancel = what happened with the
plan (it was cancelled); lookalike = the value for this project, not its look-alike; nearname = what this person
said, not the other person with a near name; temporal = how long between two steps; aggregation = a total over the
payments; multisource = needs both events; unanswerable = the archive has no answer for the asked project, only for
its look-alike (ask about the asked project).
Never put the answer value into the question. For "second" give a second, different wording of the same question when
asked.

JSON: {{"questions": [{{"id", "question", "second"}}]}} ("second" empty when not asked).

Keys:
{keys}
"""


def draw_flags(ids: list[str], seed: int) -> dict[str, dict[str, Any]]:
    rng = random.Random(seed + 44)  # noqa: S311  # nosec B311
    forms = list(FORMS)
    rng.shuffle(forms)
    out: dict[str, dict[str, Any]] = {i: {"form": forms[n % len(forms)], "flags": []} for n, i in enumerate(ids)}
    for flag, count in FLAGS.items():
        for key_id in rng.sample(ids, min(count, len(ids))):
            out[key_id]["flags"].append(flag)
    for key_id in rng.sample(ids, min(SECOND, len(ids))):
        out[key_id]["second"] = True
    return out


def write(
    size_dir: Path, model: str, ledger: llm.Ledger, seed: int, only: set[str] | None = None
) -> list[dict[str, Any]]:
    """Every key's question, or with `only` those keys' questions again (a changed key), the others kept."""
    plan = json.loads((size_dir.parent / "world" / "world-a1.json").read_text())
    people = people_index(plan)
    projects = {p["key"]: p["name"] for p in plan["projects"]} | {m["key"]: m["name"] for m in plan["mail_auto"]}
    keys = json.loads((size_dir / "keys.json").read_text())
    flags = draw_flags([k["id"] for k in keys], seed)
    lines = []
    for key in keys:
        if only is not None and key["id"] not in only:
            continue
        entity = key["entity"]
        name = projects.get(entity) or (people[entity]["name"] if entity in people else entity)
        item = {
            "id": key["id"],
            "type": key["type"],
            "about": name,
            "answer": key["answer"],
            "events": [s["states"] for s in key["evidence_specs"]],
            "traps": [s["states"] for s in key["trap_specs"]],
            "form": flags[key["id"]]["form"],
            "flags": flags[key["id"]]["flags"],
            "second": bool(flags[key["id"]].get("second")),
        }
        if key["type"] == "unanswerable" and key.get("subject"):
            # Without the subject the writer invented a topic of its own, which the archive may well answer
            # (review data-10x-keys-3, KEY3-3 to KEY3-8).
            item["ask_about"] = f"{key['subject']}, для «{name}», не для проекта из ловушки"
        lines.append(json.dumps(item, ensure_ascii=False))
    raw = size_dir / ("questions.raw.txt" if only is None else f"questions.raw-{'-'.join(sorted(only))}.txt")
    if raw.exists():
        text = raw.read_text()
    else:
        prompt = PROMPT.format(owner=plan["owner"]["name"], keys="\n".join(lines))
        text = llm.claude(prompt, SYSTEM, model, ledger, f"{usage_prefix(size_dir.name)}questions", timeout=2400)
        raw.write_text(text)
    got = {q["id"]: q for q in world.parse(text).get("questions", [])}
    if only is not None:
        # Each id takes its newest wording: rounds of `only` each rewrote the keys that changed at that time.
        earlier: dict[str, Any] = {}
        for path in sorted(size_dir.glob("questions.raw*.txt"), key=lambda x: x.stat().st_mtime):
            if path != raw:
                earlier |= {q["id"]: q for q in world.parse(path.read_text()).get("questions", [])}
        got = {i: q for i, q in earlier.items() if i not in only} | {i: q for i, q in got.items() if i in only}
    bank = []
    for key in keys:
        q = got.get(key["id"], {})
        key["ask"] = str(q.get("question", ""))
        key["second"] = str(q.get("second", "")) if flags[key["id"]].get("second") else ""
        key["flags"] = flags[key["id"]]
        bank.append(key)
    dataset_files.write_json(size_dir / "keys.json", bank)
    questions = [Question(id=k["id"], text=k["ask"], category=k["type"]) for k in bank if k["ask"]]
    dataset_files.write_json(
        size_dir / dataset_files.QUESTIONS, [q.model_dump(exclude_defaults=True) for q in questions]
    )
    second = [{"id": f"{k['id']}-2", "text": k["second"], "category": k["type"]} for k in bank if k["second"]]
    dataset_files.write_json(size_dir / "questions-second.json", second)
    manifest_path = size_dir / dataset_files.MANIFEST
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        dataset_files.write_json(manifest_path, manifest | {"questions": len(questions)})
    print(f"{len(questions)} questions, {len(second)} second wordings")  # noqa: T201
    return bank

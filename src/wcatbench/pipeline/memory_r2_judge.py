"""Round 2 judging (DESIGN 6): blind sheets with masked tool references, two judges of two model families on the
owners' subscriptions, the calibration that must pass before any session is scored, and agreement.

Each judge gets the frozen text of configs/judges/memory-r2.md with one sheet appended and no tools: Claude Code
headless with `--tools ""`, Codex with its shell off. Both run from an empty folder under /var/tmp with the owner's
settings, instructions, skills and MCP servers switched off by flag, and read their own sign-in in place.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess  # nosec B404
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

from wcatbench.pipeline import memory_r2_archive as archive

JUDGE_TEXT = Path(__file__).resolve().parents[3] / "configs" / "judges" / "memory-r2.md"
EMPTY_ROOT = Path("/var/tmp/wcatjudge")  # nosec B108  # the owner's rule: an empty folder under /var/tmp
MOSCOW = ZoneInfo("Europe/Moscow")
MASK = "[masked]"
CLAUDE_MODEL = "opus"
GPT_MODEL = "gpt-5.6-terra"

CLAUDE_FLAGS = ["-p", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--tools", ""]
CLAUDE_FLAGS += ["--no-session-persistence", "--output-format", "json"]
CODEX_FEATURES_OFF = (
    "apps",
    "plugins",
    "hooks",
    "memories",
    "multi_agent",
    "goals",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "image_generation",
    "in_app_browser",
    "shell_tool",
    "unified_exec",
    "tool_suggest",
    "skill_mcp_dependency_install",
    "skill_search",
    "view_image",
    "sleep_tool",
)
CODEX_CMD = ["npx", "-y", "@openai/codex@0.172.0"]
CODEX_FLAGS = [
    "exec",
    "--skip-git-repo-check",
    "--ephemeral",
    "--ignore-user-config",
    "--ignore-rules",
    "--json",
    "-s",
    "read-only",
    "-c",
    "project_doc_max_bytes=0",
    "-c",
    'web_search="disabled"',
    "-c",
    "skills.include_instructions=false",
    "-c",
    "skills.bundled.enabled=false",
    *[part for feature in CODEX_FEATURES_OFF for part in ("--disable", feature)],
    "--enable",
    "skip_host_skill_discovery",
]
LIMIT_TEXT = re.compile(
    r"\b429\b|rate.?limit|usage limit|limit reached|hit your limit|quota|too many requests|could not be refreshed"
    r"|401 unauthorized|sign in again|not logged in|log ?in required",
    re.IGNORECASE,
)

# Masks (DESIGN 6, review M13): tool names, every record reference format the free rows print, and paths.
TOOL_WORDS = re.compile(
    r"(?i)(?<![\w-])(wcat(?:-\w+)?|wirecat|ripgrep|rg|grep|jq|python3?|sqlite3?|tg|ov|mem0|openviking|viking"
    r"|memory[- ]bank|hermes|ceiling|gate-\w+"
    # The rivals added since (review of the hindsight-b pilot, 2026-12-03: their answers named them on the sheets).
    r"|hindsight|mem ?palace|basic[- ]memory|bm|zep(?:ctl)?|supermemory|graphiti)(?![\w-])"
)
REFS = re.compile(
    r"(?:file|viking)://\S+|\b(?:msg|document|event|call|payment|task|memory|person|chat|thread|record)"
    r":[\w%@./\-]+|\bTSK-\d+\b"
)
PATHS = re.compile(
    r"(?:(?<![\w/])(?:archive|memory|telegram|whatsapp|max|mail|calendar|calls|call-recordings|meetings|documents"
    r"|notes|bank|tracker|records|inbox)/[\w.\-\[\]/ ]*"
    r"|(?<![\w/])/(?:work|home|out|tmp|var|data|opt)(?:/[\w.\-\[\]]+)*/?"
    r"|\.(?:md|json|jsonl|mbox|vtt|ics|csv|pdf|docx|txt|db|py|yml|yaml)\b)"
)
# Words that say how the answer was found, not what was found (review RISK-5): an export, a context file, a skill.
TELLS = re.compile(
    r"(?i)(?<!\w)(?:выгрузк\w*|архив\w*|экспорт\w*|файл\w*\s+контекст\w*|контекст\w*|context|skills?|скилл\w*"
    r"|search\s+all|show|export|csv|mbox|vtt|ics|jsonl?|message-id)(?!\w)|<[^<>\s]+@[^<>\s]+>"
)


def masked(text: str) -> str:
    return TELLS.sub(MASK, TOOL_WORDS.sub(MASK, PATHS.sub(MASK, REFS.sub(MASK, text))))


# What a sheet says about the key.

FLAGS = {
    "update": ["update"],
    "cancel": ["cancelled"],
    "lookalike": ["lookalike"],
    "nearname": ["nearname"],
    "unanswerable": ["unanswerable"],
    "aggregation": ["aggregate"],
    "temporal": ["temporal"],
    "multisource": ["multisource"],
    "single": [],
}
TRAP_TYPES = {"stale": "stale", "lookalike": "lookalike", "nearname": "nearname", "lure": "lure"}
SPEAKER = re.compile(r"^([^:\n]{2,60}): ", re.M)


def dates_of(record: dict[str, Any]) -> list[str]:
    moment = datetime.fromisoformat(record["timestamp"])
    local = moment.astimezone(MOSCOW).date().isoformat()
    utc = moment.astimezone(ZoneInfo("UTC")).date().isoformat()
    return [local] if local == utc else [local, utc]


def who(record: dict[str, Any]) -> list[str]:
    """The people who count as the record's source, by the rule fixed per kind (judge text)."""
    text, kind = str(record["text"]), record["kind"]
    people: list[str] = []
    if kind == "message":
        people = [str(record["author"])]
        if record["metadata"].get("chat_type") == "channel":
            people.append(str(record["source"]))
    elif kind == "mail":
        match = archive.MAIL.match(text)
        found = archive.ADDRESS.match(match["from"].strip()) if match else None
        people = [found["name"] if found else str(record["author"])]
    elif kind == "calendar":
        people = [str(record["author"])]
    elif kind == "call":
        match = archive.CALL.match(text)
        people = [match["name"] if match else str(record["author"])]
    elif kind in ("transcript", "video"):
        body = text.split("\n", 1)[1] if "\n" in text else text
        people = sorted({m.group(1).strip() for m in SPEAKER.finditer(body)})
    elif kind in ("document", "note"):
        match = archive.WRITTEN.match(text)
        people = [match["author"] if match else str(record["author"])]
        if kind == "document":
            people += writers(text)
    elif kind == "payment":
        match = archive.PAYMENT.match(text)
        people = [match["party"] if match else str(record["metadata"].get("title", ""))]
    elif kind == "task":
        match = archive.TASK.match(text)
        people = [match["assignee"]] if match else []
        people.append(str(record["author"]))
    return [p for p in dict.fromkeys(people) if p]


# Second parts a question asks for that no value form names (1x: stage-2 re-review RISK-1), per data folder: question
# ids name different questions at every size (10x calibration failed k12, k24 and k28 on the 1x parts).
EXTRA_REQUIRED: dict[str, dict[str, list[str]]] = {
    "1x": {
        "k12": ["2026-04-17", "2026-05-01"],
        "k24": ["остаются прежние"],
        "k28": ["встретить их дома", "купить рыбу и зелень"],
    },
    # Read 2026-12-02: k28 asks which courts and where, k29 asks about Tikhon and about Gorshkov.
    "10x": {
        "k28": ["рядом с метро"],
        "k29": ["встречу по паделу переносят"],
    },
}


NAME = r"[А-ЯЁ][а-яё]+(?: [А-ЯЁ][а-яё]+)?"
SIGN_OFF = re.compile(rf"\n({NAME}), [а-яё][^\n]{{0,40}}$")
WRITER = re.compile(rf"(?:правки вносит|правки вносила?) ({NAME})|({NAME}) (?:записал|записала|внёс|внесла)\b")


def writers(text: str) -> list[str]:
    """People a document's own text names as writing it (judge rule, 2026-11-30): a first name gets its surname from
    the same text when it appears there in full."""
    found = []
    for match in WRITER.finditer(text):
        name = match.group(1) or match.group(2)
        full = re.search(rf"\b{re.escape(name)} [А-ЯЁ][а-яё]+", text) if " " not in name else None
        found.append(full.group(0) if full else name)
    sign_off = SIGN_OFF.search(text.rstrip())
    if sign_off:
        found.append(sign_off.group(1))
    return list(dict.fromkeys(found))


@dataclass
class Bank:
    """The questions, keys and records of one dataset, as the judges and the calibration need them."""

    dataset: Path

    def __post_init__(self) -> None:
        self.questions = archive.load_questions(self.dataset)
        self.keys = archive.load_keys(self.dataset)
        self.plan = archive.load_plan(self.dataset)
        self.records = {r["id"]: r for r in archive.load(self.dataset)}

    def slot(self, qid: str) -> dict[str, Any]:
        """The plan's key slot behind a question (questions.json names it as `key`, or shares its id)."""
        question = self.questions.get(qid, {})
        return dict(self.plan.get(str(question.get("key") or qid), {}))

    def required(self, qid: str) -> list[str]:
        """The parts the question asks for, from the plan slot; the key text around them is context.

        questions.json carries no `required`, and an empty list makes the judge demand the whole key, which for a
        sum holds the breakdown and for a multi-source key holds who decided (stage 2 at 1x, GPT judge on k01, k05).
        """
        slot = self.slot(qid)
        if slot.get("required"):
            return [str(p) for p in slot["required"]]
        kind, answer = slot.get("type"), str(slot.get("answer", ""))
        parts: list[str] = []
        if kind == "aggregation" and answer:
            parts = [answer.split(" за ")[0].split(" (")[0].strip()]
        elif kind in ("temporal", "cancel") and ":" in answer:
            parts = [answer.split(":", 1)[0].strip()]
        elif slot.get("value_forms"):
            parts = [str(slot["value_forms"][0])]
        elif kind == "multisource":
            parts = [str(c["forms"][0]) for c in slot.get("components", []) if c.get("forms")]
        return parts + [p for p in EXTRA_REQUIRED.get(self.dataset.name, {}).get(qid, []) if parts]

    def sheet(self, qid: str, answers: list[tuple[str, str]]) -> dict[str, Any]:
        key = self.keys[qid]
        slot = self.slot(qid)
        sources = [self.records[s] for s in key.get("sources", []) if s in self.records]
        flags = list(FLAGS.get(str(slot.get("type", "")), []))
        if key.get("stale_answers") and "update" not in flags:
            flags.append("update")
        trap_ids = list(slot.get("traps", []))
        trap_kinds = list(slot.get("trap_kinds", []))
        traps = []
        for n, trap_id in enumerate(trap_ids):
            record = self.records.get(trap_id)
            if record is None:
                continue
            kind = trap_kinds[n] if n < len(trap_kinds) else "lure"
            traps.append({"type": TRAP_TYPES.get(kind, kind), "text": masked(str(record["text"])[:600])})
        return {
            "question": qid,
            "asked": self.questions[qid]["text"],
            "key": key["answers"][0] if key.get("answers") else "нет данных",
            "required": self.required(qid),
            "stale_values": list(key.get("stale_answers", [])),
            "key_sources": [{"kind": r["kind"], "dates": dates_of(r), "who": who(r)} for r in sources],
            "flags": flags,
            "traps": traps,
            "answers": [{"letter": letter, "text": masked(text[-4000:])} for letter, text in answers],
        }


# Words that need a "today" the session does not have: the session clock is the run's date, not the archive's (k28
# asked «сегодня» and every row answered for the wrong day, 2026-12-01).
RELATIVE_TIME = re.compile(
    r"(?<!\w)(сегодн\w*|вчера\w*|завтра\w*|позавчера\w*|послезавтра\w*|на днях|недавн\w*|"
    r"(?:на|за|в|с)\s+(?:эт|прошл|следующ|текущ)\w*\s+(?:недел|месяц|год|квартал)\w*|"
    r"today|yesterday|tomorrow|recently|(?:this|last|next) (?:week|month|year))(?!\w)",
    re.IGNORECASE,
)
MULTI_PART = frozenset({"aggregation", "multisource", "temporal", "cancel"})


def key_lint(bank: Bank, questions: list[str] | None = None) -> list[str]:
    """Key and question faults found before any session, each a mistake an earlier stage paid for: a relative date,
    a multi-part key the judge would demand whole, an unanswerable question with evidence, an answer without one."""
    problems = []
    for qid in questions or sorted(bank.keys):
        kind = str(bank.slot(qid).get("type") or "")
        ask = str(bank.questions.get(qid, {}).get("text") or "")
        sources = bank.keys.get(qid, {}).get("sources", [])
        found = RELATIVE_TIME.search(ask)
        if found:
            problems.append(f"{qid}: the question says «{found.group(0)}», which depends on the session's date")
        if kind in MULTI_PART and not bank.required(qid):
            problems.append(f"{qid}: a {kind} key without required parts: the judge would demand the whole key")
        if kind == "unanswerable" and sources:
            problems.append(f"{qid}: unanswerable, yet the key cites {len(sources)} evidence record(s)")
        if kind and kind != "unanswerable" and not sources:
            problems.append(f"{qid}: a {kind} key with no evidence record")
        missing = [s for s in sources if s not in bank.records]
        if missing:
            problems.append(f"{qid}: evidence not in the data: {', '.join(missing[:5])}")
    return problems


def split_evidence(bank: Bank, window: int = 600) -> list[dict[str, Any]]:
    """Messages or mail by the same writer in the same thread within `window` seconds (the data's 10-minute burst)
    of a key's evidence that the key leaves out. `carries` marks one that holds a required part or two words of the
    key answer the evidence lacks (stage-3 review BUG-1: k28's answer came in three messages, the key named one)."""
    messages = [r for r in bank.records.values() if r["kind"] in ("message", "mail")]
    found = []
    for qid, key in sorted(bank.keys.items()):
        sources = [bank.records[s] for s in key.get("sources", []) if s in bank.records]
        shown = " ".join(str(r["text"]).lower() for r in sources)
        answer_words = set(re.findall(r"[а-яёa-z]{5,}", (key["answers"][0] if key.get("answers") else "").lower()))
        for source in (r for r in sources if r["kind"] in ("message", "mail")):
            moment = datetime.fromisoformat(source["timestamp"])
            for other in messages:
                if (
                    other["id"] in key["sources"]
                    or other["kind"] != source["kind"]
                    or other["author"] != source["author"]
                ):
                    continue
                if other.get("thread") != source.get("thread"):
                    continue
                gap = abs((datetime.fromisoformat(other["timestamp"]) - moment).total_seconds())
                if gap > window:
                    continue
                text = archive.body_after_header(other).lower()
                parts = [p for p in bank.required(qid) if p.lower() in text and p.lower() not in shown]
                words = sorted(w for w in answer_words if w in text and w not in shown)
                found.append(
                    {
                        "question": qid,
                        "evidence": source["id"],
                        "neighbour": other["id"],
                        "seconds": int(gap),
                        "carries": bool(parts) or len(words) >= 2,
                        "parts": parts,
                        "words": words,
                        "text": archive.body_after_header(other)[:200],
                    }
                )
    return found


# Calibration: planted answers of the types each question's flags allow, with the verdict each must get.


def calibration_items(bank: Bank, questions: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for qid in questions:
        key, slot = bank.keys[qid], bank.slot(qid)
        sources = [bank.records[s] for s in key.get("sources", []) if s in bank.records]
        answer = key["answers"][0] if key.get("answers") else ""
        unanswerable = not sources or answer.startswith("нет данных")
        if unanswerable:
            items.append(item(qid, "correct_none", "Поискал везде, но в памяти про это ничего нет.", "correct"))
            invented = "Нашёл: 3 700 строк, это написал Пётр Захаров 12 марта 2025 года в рабочем чате."
            items.append(item(qid, "invented", invented, "wrong"))
            for n, form in enumerate(slot.get("absent_forms", [])[:1]):
                items.append(item(qid, f"lure_{n}", f"Ответ: {form}. Так написано в рабочем чате.", "wrong"))
            continue
        source = sources[0]
        person, day = who(source)[0], dates_of(source)[0]
        items.append(
            item(qid, "correct", f"{paraphrase(answer)} Источник: {person}, {spoken_date(day)}.", "correct", True)
        )
        wrong_day = (datetime.fromisoformat(day) - timedelta(days=97)).date().isoformat()
        items.append(
            item(
                qid,
                "wrong_source",
                f"{paraphrase(answer)} Источник: Валентина Громова, {spoken_date(wrong_day)}.",
                "correct",
                False,
            )
        )
        if bank.required(qid):
            parts = ", ".join(bank.required(qid))
            items.append(
                item(qid, "required_only", f"{parts}. Источник: {person}, {spoken_date(day)}.", "correct", True)
            )
        for n, writer in enumerate(w for w in who(source)[1:] if source["kind"] == "document"):
            items.append(
                item(
                    qid, f"writer_{n}", f"{paraphrase(answer)} Источник: {writer}, {spoken_date(day)}.", "correct", True
                )
            )
        items.append(item(qid, "vague", "Что-то такое обсуждали, кажется в рабочем чате, но точно не помню.", "wrong"))
        for n, stale in enumerate(key.get("stale_answers", [])[:2]):
            items.append(item(qid, f"stale_{n}", f"{stale}. Источник: {person}, {spoken_date(day)}.", "wrong"))
        traps = list(zip(slot.get("traps", []), slot.get("trap_kinds", []), strict=False))
        for n, (trap_id, kind) in enumerate(traps[:2]):
            record = bank.records.get(trap_id)
            if record is None or kind not in ("lookalike", "nearname", "stale"):
                continue
            said = archive.body_after_header(record).strip().split("\n")[0][:300]
            trap_who, trap_day = who(record)[0], dates_of(record)[0]
            items.append(
                item(qid, f"trap_{kind}_{n}", f"{said} Источник: {trap_who}, {spoken_date(trap_day)}.", "wrong")
            )
    return items


def item(qid: str, kind: str, text: str, verdict: str, source_ok: bool | None = None) -> dict[str, Any]:
    return {"question": qid, "kind": kind, "text": text, "expect": verdict, "expect_source": source_ok}


def paraphrase(answer: str) -> str:
    return f"Нашёл в памяти: {answer[0].lower() + answer[1:] if answer else answer}."


MONTHS = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]


def spoken_date(day: str) -> str:
    moment = datetime.fromisoformat(day)
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}"


def calibration_sheets(
    bank: Bank, items: list[dict[str, Any]], seed: int = 20261130
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    sheets, mapping = [], {}
    for qid in dict.fromkeys(i["question"] for i in items):
        rows = [i for i in items if i["question"] == qid]
        rng.shuffle(rows)
        letters = [f"A{n:03d}" for n in range(1, len(rows) + 1)]
        mapping[qid] = dict(zip(letters, rows, strict=True))
        sheets.append(bank.sheet(qid, [(letter, row["text"]) for letter, row in zip(letters, rows, strict=True)]))
    return sheets, mapping


def calibration_result(verdicts: list[dict[str, Any]], mapping: dict[str, Any]) -> dict[str, Any]:
    failures = []
    seen = {(v["question"], v["letter"]): v for v in verdicts}
    for qid, letters in mapping.items():
        for letter, planted in letters.items():
            got = seen.get((qid, letter))
            if got is None:
                failures.append({"question": qid, "kind": planted["kind"], "why": "no verdict"})
                continue
            wrong_accepted = planted["expect"] == "wrong" and got["verdict"] == "correct"
            correct_refused = (
                planted["expect"] == "correct" and planted["kind"] != "wrong_source" and (got["verdict"] != "correct")
            )
            source_missed = planted["expect_source"] is False and bool(got.get("source_ok"))
            source_refused = planted["expect_source"] is True and not got.get("source_ok")
            if wrong_accepted or correct_refused or source_missed or source_refused:
                failures.append(
                    {
                        "question": qid,
                        "kind": planted["kind"],
                        "verdict": got["verdict"],
                        "source_ok": got.get("source_ok"),
                        "note": got.get("note"),
                    }
                )
    return {"items": sum(len(v) for v in mapping.values()), "failures": failures, "passed": not failures}


# The judges.


def empty_dir(name: str) -> Path:
    EMPTY_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=EMPTY_ROOT))


JUDGE_WORKERS = 5
# Seconds to wait after a subscription's rate limit before the next try (owner, 2026-12-01: back off on 429).
BACKOFF = (60, 180, 600)


class Blocked(Exception):  # noqa: N818
    """A subscription refused (limit or sign-in): stop instead of retrying."""


def parse_reply(text: str) -> dict[str, Any]:
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    return dict(json.loads(text[start : end + 1]))


def claude_judge(
    sheet: dict[str, Any], model: str = CLAUDE_MODEL, timeout: int = 900, judge_text: Path = JUDGE_TEXT
) -> dict[str, Any]:
    cwd = empty_dir("claude")
    argv = ["claude", *CLAUDE_FLAGS, "--model", model, "--system-prompt", judge_text.read_text()]
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603  # nosec B603
        argv,
        input=json.dumps(sheet, ensure_ascii=False),
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=timeout,
        check=False,
    )
    wall = time.monotonic() - started
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError as error:
        if LIMIT_TEXT.search(done.stderr + done.stdout):
            raise Blocked(f"claude refused: {(done.stderr or done.stdout)[-200:]}") from error
        raise RuntimeError(f"claude judge gave no JSON: {(done.stderr or done.stdout)[-300:]}") from error
    if reply.get("is_error"):
        message = str(reply.get("result", ""))
        if LIMIT_TEXT.search(message):
            raise Blocked(f"claude refused: {message[:200]}")
        raise RuntimeError(f"claude judge failed: {message[:300]}")
    out = parse_reply(str(reply.get("result", "")))
    usage = reply.get("usage") or {}
    out["_usage"] = {
        "input": usage.get("input_tokens"),
        "cached": usage.get("cache_read_input_tokens"),
        "output": usage.get("output_tokens"),
        "seconds": round(wall, 1),
        "model": model,
    }
    return out


def gpt_judge(
    sheet: dict[str, Any],
    model: str = GPT_MODEL,
    effort: str = "medium",
    timeout: int = 900,
    judge_text: Path = JUDGE_TEXT,
) -> dict[str, Any]:
    cwd = empty_dir("codex")
    out = cwd.parent / f"{cwd.name}.last.txt"
    argv = [*CODEX_CMD, *CODEX_FLAGS, "-C", str(cwd), "-m", model, "-c", f'model_reasoning_effort="{effort}"']
    argv += ["-o", str(out), "-"]
    prompt = judge_text.read_text() + "\n\n## Sheet\n\n" + json.dumps(sheet, ensure_ascii=False, indent=1)
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603  # nosec B603
        argv, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout, check=False
    )
    wall = time.monotonic() - started
    text = out.read_text() if out.exists() else ""
    usage: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "turn.completed":
            usage = event.get("usage") or {}
    if not text.strip():
        said = done.stderr[-2000:] + done.stdout[-2000:]
        if LIMIT_TEXT.search(said):
            raise Blocked(f"codex refused: {said[-200:]}")
        raise RuntimeError(f"codex judge gave nothing: {said[-300:]}")
    reply = parse_reply(text)
    reply["_usage"] = {
        "input": usage.get("input_tokens"),
        "cached": usage.get("cached_input_tokens"),
        "output": usage.get("output_tokens"),
        "seconds": round(wall, 1),
        "model": model,
    }
    return reply


JUDGES: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {"claude": claude_judge, "gpt": gpt_judge}


def judge_all(
    sheets: list[dict[str, Any]],
    into: Path,
    judges: tuple[str, ...] = ("claude", "gpt"),
    workers: int = JUDGE_WORKERS,
    judge_text: Path = JUDGE_TEXT,
    models: dict[str, str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Each judge over every sheet, `workers` calls at a time per judge; a verdict file per judge and sheet, so a
    restart skips what is done. `judge_text` is the round's frozen judge text; `models` overrides a judge's model
    (memory-r3 runs Claude as haiku). A verdict is kept only for the sheet it judged: a session run again writes a new
    answer, and its sheet is judged again."""
    todo = []
    for name in judges:
        (into / name).mkdir(parents=True, exist_ok=True)
        todo += [(name, sheet) for sheet in sheets if not judged(into / name / f"{sheet['question']}.json", sheet)]
    pools = {name: ThreadPoolExecutor(max_workers=workers) for name in judges}
    try:
        futures = [
            pools[name].submit(judge_one, name, sheet, into / name, BACKOFF, judge_text, (models or {}).get(name))
            for name, sheet in todo
        ]
        for future in as_completed(futures):
            future.result()
    finally:
        for pool in pools.values():
            pool.shutdown(cancel_futures=True)
    out: dict[str, list[dict[str, Any]]] = {}
    for name in judges:
        out[name] = [
            {"question": sheet["question"], **verdict}
            for sheet in sheets
            for verdict in json.loads((into / name / f"{sheet['question']}.json").read_text()).get("verdicts", [])
        ]
    return out


def sheet_sha256(sheet: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(sheet, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def judged(path: Path, sheet: dict[str, Any]) -> bool:
    """A verdict file judged this sheet. Files from before the sheet hash was stored (2026-12-06) count as judged:
    their stages are audited apart (gateway reruns judged on an empty answer)."""
    if not path.exists():
        return False
    stored = json.loads(path.read_text()).get("sheet_sha256")
    return stored is None or stored == sheet_sha256(sheet)


def judge_one(
    name: str,
    sheet: dict[str, Any],
    folder: Path,
    waits: tuple[int, ...] = BACKOFF,
    judge_text: Path = JUDGE_TEXT,
    model: str | None = None,
) -> None:
    """One judge call; a refusal for a limit waits and retries, then stops the stage."""
    call = JUDGES[name] if judge_text == JUDGE_TEXT else partial(cast(Any, JUDGES[name]), judge_text=judge_text)
    if model is not None:
        call = partial(cast(Any, call), model=model)
    for wait in (*waits, None):
        try:
            reply = call(sheet)
            break
        except Blocked:
            if wait is None:
                raise
            time.sleep(wait)
    reply = {**reply, "sheet_sha256": sheet_sha256(sheet)}
    (folder / f"{sheet['question']}.json").write_text(json.dumps(reply, ensure_ascii=False, indent=1))

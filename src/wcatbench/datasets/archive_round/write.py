"""One writer writes every record from the specs, in small batches of one kind, all from one prompt (design 14,
Amendment A1). A spec may carry ledger events; the writer tags each record with the events it mentions. No spec is a
key when it is written: keys are picked from the ledger after the write.

Status: `batches.csv` (batch id, status, detail, time), one row per batch, flushed at once; a restart skips batches
marked done. Progress prints every 10 batches or 10 seconds. At most `workers` calls run at once. A limit
or sign-in failure stops the run at once and leaves the rest for a restart.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import threading
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm, usage_prefix
from wcatbench.datasets.archive_round.specs import PROFILE_ROW, chat_style, load_profile

# Characters of output a batch aims at, and the most specs in one batch, per kind.
BUDGET = {
    "message": (9000, 8),
    "human": (9000, 4),
    "auto": (11000, 8),
    "calendar": (4000, 15),
    "call": (1, 30),
    "transcript": (9000, 4),
    "video": (9000, 1),
    "document": (8000, 1),
    "note": (8000, 4),
    "task": (6000, 10),
    "payment": (3000, 20),
}

STYLE = """Ты пишешь архив вымышленного человека для теста поиска: его рабочие и личные переписки, письма, встречи,
документы, заметки, задачи и платежи. Всё выдумано, но должно читаться как настоящее: так пишут живые люди в России
в 2024–2026 годах. У каждого человека свой голос.

Чаты (главное):
- Длина сообщений разная, как в жизни: половина сообщений короче 60 знаков, четверть длиннее 130–160, а примерно
  каждое десятое длиннее 350 знаков. Сколько длинных (больше 350 знаков) сообщений в этом дне, указано в спецификации:
  это развёрнутое объяснение, план, жалоба, разбор ситуации или просьба с подробностями. Коротких реакций («ок», «+»,
  «спс», «ахах») примерно каждое пятое сообщение. Длинные сообщения бывают и без всяких событий: тот, кто пишет
  длинно, пишет длинно о чём угодно (рассуждение, впечатления, жалоба, история, разбор чужого вопроса), а событие
  часто проскакивает в короткой реплике. Большая часть сообщений без событий — не реакции, а обычные фразы на 60–200
  знаков: вопрос, мнение, новость, уточнение, шутка с подробностями.
- У каждого участника своя манера, она указана у него в списке участников; держись её. Опечатки бывают, но не в
  каждом сообщении. Тот, кто дробит мысль, шлёт 2–5 коротких сообщений подряд и поправляет себя следующим
  («*завтра»); тот, кто пишет длинно, пишет реже, но законченно. Примерно каждое пятое сообщение — всё строчными.
- Люди не чередуются строго: примерно в трети случаев автор шлёт два-три сообщения подряд, прежде чем ответит
  другой.
- Отвечают с цитатой: reply_to — номер (с нуля) более раннего сообщения этого же дня, на которое это ответ, иначе -1.
  В личных чатах цитатой отвечают редко (одно сообщение из двенадцати), в группах — одно из четырёх, в большой
  группе — одно из трёх.
- Эмодзи: в личных чатах примерно в одном сообщении из десяти, в рабочих группах реже, в большой группе часто.
- Фото, стикеры, голосовые, файлы, ссылки и пересылки не пиши: их добавит скрипт. Пиши только текст сообщений.
- Планы меняются на ходу («встреча сегодня в 12?» → «я заболел» → «давай завтра»), бывают непонимания («не понял»),
  ответ на старое сообщение, сообщение поздно вечером, «желательно побыстрее».
- Цифры, время и даты — примерно в четверти сообщений, суммы денег редки. Не добавляй цифры ради цифр.
- О людях пишут по имени или коротким именем, иногда именем и фамилией, если человек не из чата.
- В большой группе много авторов, которые друг друга почти не знают, шутки и эмодзи, офтоп, на вопрос отвечают
  несколько человек по-разному. Примерно каждое третье сообщение там — ответ на чужое сообщение (reply_to), часто
  спорят о ценах: аренда корта, взнос за турнир, цена ракетки или тренировки, с суммами в рублях примерно в каждом
  десятом сообщении. Если в чате есть бот, он изредка пишет служебные сообщения (author: bot).
- Посты в каналах разной длины: половина короче 130 знаков (анонс, ссылка с одной фразой, короткая новость), четверть
  длиннее 450 знаков (оформленный пост).

Письма: человеческие письма по делу, с темой как у людей, иногда с цитатой прошлого письма через «>»; длина разная,
от двух строк до развёрнутого письма. Автоматические рассылки и уведомления длинные и шаблонные, как у настоящих
сервисов.

События (event):
- У спецификации может быть список событий: что произошло или решено в жизни владельца. Каждое событие из списка
  должно прозвучать в этой переписке или записи так, как его сказал бы автор события: прямо, мимоходом, в ответе на
  вопрос, в длинном объяснении или в двух-трёх сообщениях подряд. Не копируй формулировку дословно.
- Значение события (сумма, дата, время, число, имя, название) пиши ровно как в задании хотя бы в одной записи.
- В поле events каждой записи перечисли id событий, которые в ней звучат или обсуждаются (пусто, если ни одно).
  Не повторяй значение события в записях, где этого события нет.
- Записи о событиях по длине и виду такие же, как остальные: обычная жизнь, а не объявления. У события в чате указана
  длина: держись её. Короткое событие — одна реплика без подробностей («перенёс на чт 18:00»); событие можно
  разбить на два-три коротких сообщения подряд, тогда отметь событие в каждом из них.

Ещё:
- Не пиши телефоны, адреса почты, ссылки, номера карт и паспортов: их подставит скрипт. Не упоминай реальных
  известных людей, компании и бренды: только люди и организации из задания или выдуманные.
- Ровно столько записей в спецификации, сколько указано в n.
"""

FORMAT = {
    "message": "Сообщения мессенджера одного чата за один день, по порядку. time: ЧЧ:ММ, не раньше start. author: "
    "ключ участника. В канале пишет только админ, это посты.",
    "human": "Цепочка писем, по порядку; ответы с «Re:» в теме. author и to: ключи участников.",
    "auto": 'Одно автоматическое письмо от сервиса из задания. author: ключ отправителя. to: ["owner"].',
    "calendar": "Событие календаря: title, location (кабинет, адрес без номера дома, онлайн), duration_min, "
    "description (часто пусто или одна строка).",
    "call": "Запись в журнале звонков телефона: direction (incoming, outgoing, missed) и duration_sec "
    "(медиана около 50 секунд, у пропущенного 0) и note: пометка, которую владелец оставил к звонку в "
    "телефоне. Пометка есть примерно у каждого третьего звонка (коротко: о чём говорили, что решили), "
    "у остальных пусто. Если у звонка "
    "есть вставка, её факт идёт в note.",
    "transcript": "Расшифровка телефонного разговора двух людей, сделанная распознаванием речи: без заглавных, "
    "с ошибками распознавания, «ну», «эээ», перебивания. turns: реплики по очереди, speaker: ключ.",
    "video": "Расшифровка видеовстречи (несколько человек), отрывок по делу и мимо дела, распознавание речи. "
    "title: название встречи в календаре. turns: реплики, speaker: ключ.",
    "document": "Рабочий документ (регламент, КП, протокол, ТЗ, план, договорённости, отчёт) с заголовками. "
    "title: имя файла без расширения. text: весь текст.",
    "note": "Личная заметка в Markdown: списки, обрывки мыслей, ссылки на людей. title: имя файла. text: весь текст.",
    "task": "Задача в трекере: title, status (todo, in_progress, review, done, cancelled), assignee (ключ), "
    "description и 0–3 comments.",
    "payment": "Строка банковской выписки: purpose (назначение платежа как в реальной выписке, без суммы). Получателя, "
    "сумму и направление ставит скрипт.",
}


def strings(*names: str) -> dict[str, Any]:
    return {name: {"type": "string"} for name in names}


def record_schema(kind: str) -> dict[str, Any]:
    turn = {
        "type": "object",
        "additionalProperties": False,
        "required": ["speaker", "text"],
        "properties": strings("speaker", "text"),
    }
    comment = {
        "type": "object",
        "additionalProperties": False,
        "required": ["author", "text"],
        "properties": strings("author", "text"),
    }
    props: dict[str, Any] = {
        "message": strings("author", "time", "text") | {"reply_to": {"type": "integer"}},
        "human": strings("author", "time", "subject", "text") | {"to": {"type": "array", "items": {"type": "string"}}},
        "auto": strings("author", "time", "subject", "text") | {"to": {"type": "array", "items": {"type": "string"}}},
        "calendar": strings("title", "location", "description") | {"duration_min": {"type": "integer"}},
        "call": strings("direction", "note") | {"duration_sec": {"type": "integer"}},
        "transcript": strings("title") | {"turns": {"type": "array", "items": turn}},
        "video": strings("title") | {"turns": {"type": "array", "items": turn}},
        "document": strings("title", "text"),
        "note": strings("title", "text"),
        "task": strings("title", "status", "assignee", "description")
        | {"comments": {"type": "array", "items": comment}},
        "payment": strings("purpose"),
    }[kind] | {"events": {"type": "array", "items": {"type": "string"}}}
    item = {"type": "object", "additionalProperties": False, "required": sorted(props), "properties": props}
    thread = {
        "type": "object",
        "additionalProperties": False,
        "required": ["spec", "records"],
        "properties": {"spec": {"type": "string"}, "records": {"type": "array", "items": item}},
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["threads"],
        "properties": {"threads": {"type": "array", "items": thread}},
    }


def family(spec: dict[str, Any]) -> str:
    if spec["kind"] == "message":
        return "message"
    if spec["kind"] == "mail":
        return str(spec["sub"])
    return str(spec["kind"])


def batches(specs: list[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    by_family: dict[str, list[dict[str, Any]]] = {}
    for item in specs:
        by_family.setdefault(family(item), []).append(item)
    out = []
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    for name, items in sorted(by_family.items()):
        rng.shuffle(items)
        budget, most = BUDGET[name]
        current: list[dict[str, Any]] = []
        chars = 0
        for item in items:
            cost = item["n"] * item["length"]
            if current and (chars + cost > budget or len(current) >= most):
                out.append({"family": name, "specs": current})
                current, chars = [], 0
            current.append(item)
            chars += cost
        if current:
            out.append({"family": name, "specs": current})
    for n, batch in enumerate(out):
        batch["id"] = f"b{n + 1:04d}"
    return out


def stable_batches(size_dir: Path, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep earlier batches whose specs all still exist, so a partial rebuild rewrites only what changed; batch the
    remaining specs under new ids."""
    path = size_dir / "batches.json"
    if not path.exists():
        return batches(specs, 1)
    by_id = {s["id"]: s for s in specs}
    kept = [
        {"id": b["id"], "family": b["family"], "specs": [by_id[i] for i in b["specs"]]}
        for b in json.loads(path.read_text())
        if all(i in by_id for i in b["specs"])
    ]
    covered = {s["id"] for b in kept for s in b["specs"]}
    rest = batches([s for s in specs if s["id"] not in covered], 1)
    start = max((int(b["id"][1:]) for b in kept), default=0)
    for n, batch in enumerate(rest):
        batch["id"] = f"b{start + n + 1:04d}"
    return kept + rest


MANNERS = [
    "дробит мысль на несколько коротких сообщений подряд, поправляет себя, вопросы без «?», вместо смайлов «)»",
    "пишет реже, но длинно и законченно: 2–4 предложения, объясняет решение, иногда целый абзац",
    "вежливо, на «вы», с приветствием по имени, отвечает развёрнуто и по пунктам",
    "коротко, строчными, без точек, с опечатками, часто голосовые",
    "много эмодзи и шуток, отвечает с цитатой",
    "обычно одно-два предложения, иногда фото или ссылка",
]
CHAT_KIND = {
    "work_dialog": "рабочий чат двоих: дела, деньги и сроки вперемешку, планы меняются, ссылки и файлы",
    "work_group": "рабочая группа: несколько авторов, ветки ответов, задачи, файлы",
    "large_group": "большая открытая группа: десятки незнакомых друг другу авторов, вопросы, советы, споры, офтоп",
    "personal_dialog": "личный чат двоих: быт, планы, шутки, цифр мало",
    "personal_group": "личная группа: много авторов, болтовня, офтоп, эмодзи, цифр мало",
    "channel": "канал: только посты админа",
}


def pick(key: str, n: int) -> int:
    return int(hashlib.sha256(key.encode()).hexdigest(), 16) % n


def describe_person(people: dict[str, dict[str, Any]], key: str, chat: bool = False) -> str:
    p = people.get(key)
    if not p:
        return key
    line = f"{key}: {p['name']} («{p.get('short', '')}»), {p.get('role', '')}, {p.get('org', '')}"
    return f"{line}; манера: {MANNERS[pick(key, len(MANNERS))]}" if chat else line


def has_bot(chat: dict[str, Any]) -> bool:
    return bool(chat.get("bot")) or (str(chat.get("kind", "")).endswith("group") and pick(chat["key"], 3) == 0)


PROFILE_LENGTHS: dict[str, dict[str, float]] = {}


def event_length(spec: dict[str, Any], event_id: str) -> str:
    """A length for one chat event, drawn from the owner's message lengths for that chat type and seeded by the event:
    events must be as short or as long as the messages around them (pilot: event messages ran twice as long)."""
    row = PROFILE_ROW.get(spec["sub"], "")
    if row not in PROFILE_LENGTHS:
        PROFILE_LENGTHS[row] = dict(chat_style(load_profile(), row).get("length") or {})
    cuts = PROFILE_LENGTHS[row]
    if not cuts:
        return ""
    u = random.Random(f"{spec['id']}:{event_id}").random()  # noqa: S311  # nosec B311
    if u < 0.5:
        return f", коротко: до {max(40, int(cuts['p50']))} знаков"
    if u < 0.75:
        return f", обычно: {max(60, int(cuts['p50']))}–{max(130, int(cuts['p75']))} знаков"
    return f", подробно: больше {max(130, int(cuts['p75']))} знаков"


def describe(spec: dict[str, Any], plan: dict[str, Any]) -> str:
    """The same lines for every spec; events, when a spec has them, in one list."""
    people = {p["key"]: p for p in plan["people"]} | {"owner": plan["owner"]}
    chats = {c["key"]: c for c in plan["chats"]}
    projects = {p["key"]: p for p in plan["projects"]}
    auto = {m["key"]: m for m in plan["mail_auto"]}
    lines = [
        f"spec: {spec['id']}",
        f"date: {spec['date']}, start: {spec['start']}",
        f"n: {spec['n']}",
        f"средняя длина записи: около {spec['length']} знаков" if spec["length"] else "",
        f"длинных сообщений (больше 350 знаков): {spec.get('long', 0)}" if spec["kind"] == "message" else "",
    ]
    members = list(spec["people"])
    if spec["kind"] == "message":
        chat = chats[spec["where"]]
        lines.append(
            f"чат: «{chat['title']}» ({chat['app']}, {chat['type']}): {CHAT_KIND.get(chat.get('kind', ''), '')}"
        )
        if has_bot(chat):
            lines.append(f"в чате есть бот (author: bot){': ' + chat['bot'] if chat.get('bot') else ''}")
        if len(members) > 14:
            authors = {e["author"] for e in spec.get("events", [])}
            rest = [m for m in members if m not in authors]
            keep = sorted(authors & set(members))
            members = keep + random.Random(spec["id"]).sample(rest, max(0, 14 - len(keep)))  # noqa: S311  # nosec B311
            lines.append(f"в группе {len(spec['people'])} участников; пишут сегодня в основном эти:")
    elif spec["kind"] == "mail" and spec["sub"] == "auto":
        sender = auto.get(spec["where"]) or auto.get(spec.get("sender", "")) or {}
        lines.append(
            f"отправитель: {sender.get('key', spec['where'])}: {sender.get('name', '')} ({sender.get('kind', '')})"
        )
    elif spec["kind"] == "payment" and spec.get("counterparty"):
        lines.append(f"получатель или плательщик: {spec['counterparty']}")
    if spec.get("sender") and spec["sub"] == "human":
        lines.append(f"первое письмо пишет: {spec['sender']}")
    chat_spec = spec["kind"] == "message"
    lines.append("участники:\n" + "\n".join("  " + describe_person(people, k, chat_spec) for k in members))
    lines.append(f"тема дня: {spec['topic']}")
    if spec.get("project") and spec["project"] in projects:
        project = projects[spec["project"]]
        lines.append(f"проект в фоне: {project['name']} (как называют: {', '.join(project['aliases'])})")
    for event in spec.get("events", []):
        size = event_length(spec, event["id"]) if spec["kind"] == "message" else ""
        lines.append(f"событие {event['id']} (автор {event['author']}{size}): {event['text']}")
    return "\n".join(line for line in lines if line)


def prompt(batch: dict[str, Any], plan: dict[str, Any]) -> str:
    company = plan["company"]
    owner = plan["owner"]
    head = (
        f"{STYLE}\nМир: компания «{company['name']}», {company['city']}: {company['business']}. "
        f"Владелец архива: owner: {owner['name']} («{owner['short']}»), {owner['role']}.\n\n"
        f"Формат записей этой пачки: {FORMAT[batch['family']]}\n\n"
        "Ответ: JSON по схеме, по одному thread на каждую спецификацию, spec = её id.\n\n"
    )
    return head + "\n\n".join(describe(s, plan) for s in batch["specs"])


STATUS_FIELDS = ["batch", "status", "detail", "time"]

# A pilot's batches by family, scaled to `limit`: chats and mail hold most records and most events.
PILOT_MIX = {
    "message": 7,
    "human": 3,
    "auto": 3,
    "transcript": 1,
    "document": 1,
    "task": 1,
    "payment": 1,
    "calendar": 1,
}


PILOT_PAIRS = 3


def pilot_batches(
    all_batches: list[dict[str, Any]], limit: int, seed: int, events: list[dict[str, Any]] | None = None
) -> set[str]:
    """A seeded random draw of batches. With the ledger at hand, it first takes one random pair of each relation and
    one payment series and writes every batch that holds a side of them (review RISK-1: batches drawn alone almost
    never hold both sides of a pair), then fills up to `limit` with batches drawn by family."""
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    chosen: set[str] = set()
    batch_of = {(s["id"] if isinstance(s, dict) else s): b["id"] for b in all_batches for s in b["specs"]}
    if events:
        groups: dict[str, list[list[str]]] = {}
        by_id = {e["id"]: e for e in events}
        series: dict[str, list[str]] = {}
        for event in events:
            if event.get("side") == "a" and event.get("pair") in by_id:
                pair = [*event["places"], *by_id[event["pair"]]["places"]]
                groups.setdefault(event["rel"], []).append(pair)
            if event.get("series"):
                series.setdefault(event["series"], []).extend(event["places"])
        groups["aggregation"] = list(series.values())
        for name in sorted(groups):
            # Three per relation: one pair left a type with one candidate, and the picker can reject it (pilot r1).
            for places in rng.sample(groups[name], min(PILOT_PAIRS, len(groups[name]))):
                chosen |= {batch_of[s] for s in places if s in batch_of}
    scale = max(0.0, limit - len(chosen)) / sum(PILOT_MIX.values())
    for name, count in PILOT_MIX.items():
        pool = sorted(b["id"] for b in all_batches if b["family"] == name and b["id"] not in chosen)
        chosen |= set(rng.sample(pool, min(len(pool), round(count * scale))))
    return chosen


def done_batches(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open() as handle:
        return {row["batch"] for row in csv.DictReader(handle) if row["status"] == "done"}


def readable(path: Path) -> bool:
    """A batch file that holds JSON. A crash right after a batch was marked done left five empty files at 10x."""
    try:
        json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return True


def check_reply(batch: dict[str, Any], reply: dict[str, Any]) -> str:
    """Problems that make a batch unusable; an empty string means keep it."""
    got = {t["spec"]: t["records"] for t in reply.get("threads", [])}
    problems = []
    for spec in batch["specs"]:
        records = got.get(spec["id"])
        if records is None:
            problems.append(f"{spec['id']} missing")
            continue
        if spec["kind"] in ("message", "mail") and abs(len(records) - spec["n"]) > max(1, spec["n"] // 4):
            problems.append(f"{spec['id']} has {len(records)} of {spec['n']}")
        tags = {t for r in records for t in r.get("events") or []}
        for event in spec.get("events", []):
            if event["id"] not in tags:
                problems.append(f"{spec['id']} lost event {event['id']}")
    return "; ".join(problems)


def call(writer: str, text: str, model: str, effort: str, ledger: llm.Ledger, unit: str, schema: dict[str, Any]) -> str:
    """One batch through the chosen writer. Claude gets the same prompt as its own system prompt part and the same
    schema through --json-schema; one writer serves a whole size."""
    if writer == "claude":
        return llm.claude(text, CLAUDE_SYSTEM, model, ledger, unit, schema=schema)
    return llm.codex(text, model, effort, ledger, "write", unit, schema)


CLAUDE_SYSTEM = "Ты пишешь синтетические тестовые данные по заданию. Отвечай только JSON по схеме."


def run(
    size_dir: Path,
    model: str,
    effort: str,
    workers: int,
    limit: int,
    ledger: llm.Ledger,
    writer: str = "codex",
) -> int:
    plan = json.loads((size_dir.parent / "world" / "world-a1.json").read_text())
    specs = [json.loads(line) for line in (size_dir / "specs.jsonl").read_text().splitlines()]
    all_batches = stable_batches(size_dir, specs)
    (size_dir / "batches.json").write_text(
        json.dumps(
            [{"id": b["id"], "family": b["family"], "specs": [s["id"] for s in b["specs"]]} for b in all_batches]
        )
    )
    status_path = size_dir / "batches.csv"
    print(f"status: {status_path}")  # noqa: T201
    if not status_path.exists():
        with status_path.open("w", newline="") as handle:
            csv.writer(handle).writerow(STATUS_FIELDS)
    finished = {b for b in done_batches(status_path) if readable(size_dir / "written" / f"{b}.json")}
    todo = [b for b in all_batches if b["id"] not in finished]
    if limit:
        ledger_path = size_dir / "ledger.json"
        events = json.loads(ledger_path.read_text()) if ledger_path.exists() else None
        chosen = pilot_batches(all_batches, limit, 20261130, events)
        (size_dir / "pilot.json").write_text(json.dumps(sorted(chosen)))
        todo = [b for b in todo if b["id"] in chosen]
    out = size_dir / "written"
    out.mkdir(exist_ok=True)
    prefix = usage_prefix(size_dir.name)
    lock = threading.Lock()
    progress = {"done": 0, "failed": 0, "last": time.monotonic()}

    def mark(batch_id: str, status: str, detail: str) -> None:
        with lock, status_path.open("a", newline="") as handle:
            csv.writer(handle).writerow(
                [batch_id, status, detail[:300], datetime.now(UTC).isoformat(timespec="seconds")]
            )
            handle.flush()
            progress["done" if status == "done" else "failed"] += 1
            count = progress["done"] + progress["failed"]
            if count % 10 == 0 or time.monotonic() - progress["last"] > 10:
                progress["last"] = time.monotonic()
                print(f"{count}/{len(todo)} batches, {progress['failed']} failed", flush=True)  # noqa: T201

    def one(batch: dict[str, Any]) -> None:
        schema = record_schema(batch["family"])
        problem = ""
        for attempt in (1, 2):
            try:
                text = call(
                    writer, prompt(batch, plan), model, effort, ledger, f"{prefix}{batch['id']}#{attempt}", schema
                )
            except RuntimeError as error:
                problem = str(error)
                continue
            try:
                reply = json.loads(text)
            except json.JSONDecodeError:
                problem = "reply is not JSON"
            else:
                problem = check_reply(batch, reply)
                if not problem:
                    (out / f"{batch['id']}.json").write_text(json.dumps(reply, ensure_ascii=False))
                    mark(batch["id"], "done", "")
                    return
        mark(batch["id"], "failed", problem)

    print(f"{len(todo)} batches to write, {len(finished)} already done", flush=True)  # noqa: T201
    # Owner's limits: Claude calls 5 or more at once (2026-12-01), Codex at most 3.
    with ThreadPoolExecutor(max_workers=max(1, workers) if writer == "claude" else min(workers, 3)) as pool:
        futures = [pool.submit(one, batch) for batch in todo]
        finished_futures, _ = wait(futures, return_when=FIRST_EXCEPTION)
        for future in finished_futures:
            error = future.exception()
            if error is not None:
                for pending in futures:
                    pending.cancel()
                print(f"stopped: {error}", flush=True)  # noqa: T201
                return 2
    print(f"written: {progress['done']} done, {progress['failed']} failed", flush=True)  # noqa: T201
    return 0 if not progress["failed"] else 1

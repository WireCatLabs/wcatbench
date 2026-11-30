"""Codex writes every record from the specs, in small batches of one kind, evidence, traps and noise mixed in one
batch under one prompt, so a planted record cannot stand out by style.

Status: `batches.csv` (batch id, status, detail, time), one row per batch, flushed at once; a restart skips batches
marked done. Progress prints every 10 batches or 10 seconds. At most `workers` calls run at once (owner: 3). A limit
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

from wcatbench.datasets.archive_round import llm, world
from wcatbench.datasets.archive_round.specs import no_numbers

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
- Сообщения разные, разброс длины широкий и естественный: короткие ответы и реакции («ок», «+», «да», «спс»,
  «ахах», «👍») есть, но это меньшинство; больше всего обычных сообщений в одно-два предложения; бывают длинные
  объяснения, списки и планы, и иногда длинная тирада, когда человек раздражён.
- У каждого участника своя манера, она указана у него в списке участников; держись её. Опечатки бывают, но не в
  каждом сообщении. Тот, кто дробит мысль, шлёт 3–6 коротких сообщений подряд и поправляет себя следующим
  («*завтра»); тот, кто пишет длинно, пишет реже, но законченно.
- Отвечают с цитатой: reply_to — номер (с нуля) более раннего сообщения этого же дня, на которое это ответ, иначе -1.
  Цитатой отвечают не часто: в личных чатах примерно одно сообщение из двенадцати, в группах одно из пяти.
- Отдельными сообщениями бывают «[стикер]», «[фото]», «[видео]», «[голосовое 0:24]», «[файл: смета.xlsx]», «[ссылка]»,
  «[переслано от …]», «[контакт: …]», «[звонок 3:12]», «[пропущенный звонок]».
- Планы меняются на ходу («встреча сегодня в 12?» → «я заболел» → «давай завтра»), бывают непонимания («не понял»),
  ответ на старое сообщение, сообщение поздно вечером, «желательно побыстрее».
- Цифры, время и даты встречаются примерно в четверти сообщений, чаще в рабочих и денежных разговорах; суммы денег
  редки (в обычной болтовне их пишут как «25» или «5к»). Не добавляй цифры ради цифр.
- О людях пишут по имени или коротким именем, иногда именем и фамилией, если человек не из чата.
- Если в спецификации есть «конкретика дня», в разговоре есть такая обычная деталь с точным временем, числом или
  датой: придумай её сам, она не из задания.
- В больших группах много авторов, шутки и эмодзи, офтоп, на практический вопрос отвечают несколько человек по-разному
  и не всегда согласно, кто-то пишет длинный полезный пост. Если в чате есть бот, он изредка пишет служебные
  сообщения (author: bot).
- Посты в каналах длинные и оформленные, как настоящие посты.

Письма: человеческие письма короткие и по делу, с темой как у людей, иногда с цитатой прошлого письма через «>».
Автоматические рассылки и уведомления длинные и шаблонные, как у настоящих сервисов.

Вставки (plant):
- Вставка — это факт, а не готовая фраза. Он появляется внутри обычной болтовни: в серии сообщений подряд, в ответе с
  цитатой на чей-то вопрос, в длинном объяснении — как пишет её автор. Не копируй формулировку.
- Значения факта (суммы, даты, числа, имена) пиши ровно как в задании, цифрами, без сокращений вроде «5к».
- Подача вставки указана в спецификации: reply — ответ с цитатой (reply_to) на вопрос другого участника;
  burst — 2–3 коротких сообщения автора подряд; long — одно развёрнутое сообщение; aside — мимоходом, среди другой
  болтовни. Вопрос и болтовня вокруг — обычные, без лишних цифр.
- Поставь id вставки в поле plant каждой записи, в которой есть часть этого факта. В остальных записях plant пустой.
- Записи со вставкой по длине и виду такие же, как соседние. Не повторяй значения вставки в других записях.

Ещё:
- Не пиши телефоны, адреса почты, настоящие ссылки, номера карт и паспортов: их подставит скрипт. Не упоминай
  реальных известных людей, компании и бренды: только люди и организации из задания или выдуманные.
- Длина: держись указанной средней длины записи, разброс естественный.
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
    "payment": "Строка банковской выписки: counterparty (как банк пишет получателя или плательщика), purpose "
    "(назначение платежа как в реальной выписке, без суммы), direction (debit, credit).",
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
        "payment": strings("counterparty", "purpose", "direction"),
    }[kind] | strings("plant")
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
    return str(chat.get("kind", "")).endswith("group") and pick(chat["key"], 3) == 0


def describe(spec: dict[str, Any], plan: dict[str, Any]) -> str:
    people = {p["key"]: p for p in plan["people"]} | {"owner": plan["owner"]}
    chats = {c["key"]: c for c in plan["chats"]}
    projects = {p["key"]: p for p in plan["projects"]}
    auto = {m["key"]: m for m in plan["mail_auto"]}
    lines = [
        f"spec: {spec['id']}",
        f"date: {spec['date']}, start: {spec['start']}",
        f"n: {spec['n']}",
        f"средняя длина записи: около {spec['length']} знаков" if spec["length"] else "",
    ]
    if spec["kind"] == "message":
        chat = chats[spec["where"]]
        lines.append(
            f"чат: «{chat['title']}» ({chat['app']}, {chat['type']}): {CHAT_KIND.get(chat.get('kind', ''), '')}"
        )
        if has_bot(chat):
            lines.append("в чате есть бот (author: bot)")
    elif spec["kind"] == "mail" and spec["sub"] == "auto":
        sender = auto.get(spec["where"]) or auto.get(spec.get("sender", "")) or {}
        lines.append(
            f"отправитель: {sender.get('key', spec['where'])}: {sender.get('name', '')} ({sender.get('kind', '')})"
        )
    elif spec.get("where"):
        lines.append(f"о чём: {spec['where']}")
    if spec.get("sender") and spec["sub"] == "human":
        lines.append(f"первое письмо пишет: {spec['sender']}")
    chat_spec = spec["kind"] == "message"
    lines.append("участники:\n" + "\n".join("  " + describe_person(people, k, chat_spec) for k in spec["people"]))
    lines.append(f"тема дня: {spec['topic']}")
    if spec.get("mention") and spec["mention"] in projects:
        project = projects[spec["mention"]]
        summary = project["summary"] if spec["plants"] else no_numbers(project["summary"])
        lines.append(f"проект в фоне: {project['name']} (как называют: {', '.join(project['aliases'])}): {summary}")
    if spec.get("detail"):
        lines.append(f"конкретика дня: {spec['detail']}")
    for plant in spec["plants"]:
        extra = f", сумма {plant['amount']} ₽ (её подставит скрипт, в тексте не нужна)" if plant.get("amount") else ""
        at = spec["start"] if spec["kind"] in ("message", "mail") else plant.get("time") or spec["start"]
        mode = f", подача: {plant['mode']}" if plant.get("mode") else ""
        lines.append(
            f"вставка {plant['plant']}: автор {plant['author']}, около {at}{mode}: "
            f"факт (перескажи своими словами): {plant['states']}{extra}"
        )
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


def done_batches(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open() as handle:
        return {row["batch"] for row in csv.DictReader(handle) if row["status"] == "done"}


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
        marks = {r.get("plant") for r in records} - {""}
        for plant in spec["plants"]:
            if plant["plant"] not in marks:
                problems.append(f"{spec['id']} lost plant {plant['plant']}")
            elif plant.get("mode") == "reply" and not any(
                r.get("plant") == plant["plant"] and r.get("reply_to", -1) >= 0 for r in records
            ):
                problems.append(f"{spec['id']} plant {plant['plant']} is not a reply")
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
    family_only: str = "",
) -> int:
    plan, _story, _keys = world.load(size_dir.parent / "world")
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
    finished = done_batches(status_path)
    todo = [b for b in all_batches if b["id"] not in finished]
    if family_only:
        # A pilot of one family starts with its most planted batches: they are the ones the giveaway check reads.
        todo = sorted(
            (b for b in todo if b["family"] == family_only), key=lambda b: -sum(len(s["plants"]) for s in b["specs"])
        )
        todo = todo[:limit] if limit else todo
    elif limit:
        # A pilot takes batches from every family in turn, so chats, mail and transcripts are all read, not only
        # the first family in sort order.
        by_family: dict[str, list[dict[str, Any]]] = {}
        for batch in todo:
            by_family.setdefault(batch["family"], []).append(batch)
        order = sorted(by_family, key=lambda f: (f not in ("message", "human", "transcript"), f))
        picked: list[dict[str, Any]] = []
        while len(picked) < limit and any(by_family.values()):
            for name in order:
                if by_family[name] and len(picked) < limit:
                    picked.append(by_family[name].pop(0))
        todo = picked
    out = size_dir / "written"
    out.mkdir(exist_ok=True)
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
                text = call(writer, prompt(batch, plan), model, effort, ledger, f"{batch['id']}#{attempt}", schema)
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
    # Owner's limits: at most 3 Codex calls at once, and 1 Claude call.
    with ThreadPoolExecutor(max_workers=1 if writer == "claude" else min(workers, 3)) as pool:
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

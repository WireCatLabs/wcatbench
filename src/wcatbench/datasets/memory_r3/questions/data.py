"""The memory-r3 round data as the checks and the question pipeline read it (CONTRACT.md "Data layout").

`size_dir` is `<root>/corpus/<size>`; `root` is `DATA` or `DATA/pilot`. Sealed files that do not exist yet (a check
run before G3, say) load as empty, and `missing` names them, so a check can say "not run" instead of passing on
nothing.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from wcatbench.datasets.memory_r3.questions import text

DATA = Path("/home/leemour/.cache/wcat-bench2/data/v3")
LONDON = ZoneInfo("Europe/London")
AS_OF = datetime(2026, 11, 30, 9, 30, tzinfo=LONDON)
AS_OF_LINE = "Today is Monday 30 November 2026, 09:30 in London."
SPAN_START = datetime(2024, 12, 1, tzinfo=LONDON)
# Roles that carry the fact's value; `asks` is the question half of a Q&A and holds no value.
VALUE_ROLES = frozenset({"states", "implies", "answers", "corrects", "confirms", "contradicts"})
DOMAINS = ("work", "private")
WORK_ACCOUNTS = frozenset({"work", "slack-work", "calendar-work", "zoom"})
# The ledger's shape names (memory_r3/world.py SHAPES): "version" is §4.3's "document version".
SHAPES_WITH_TRAP = frozenset({"correction", "cancellation", "contradiction", "version"})


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def read_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text()) if path.exists() else default


def size_dir(root: Path, size: str) -> Path:
    return root / "corpus" / size


@dataclass
class Round:
    root: Path
    size: str
    sealed: Path
    corpus: list[dict[str, Any]]
    specs: list[dict[str, Any]]
    ledger: list[dict[str, Any]]
    tags: list[dict[str, Any]]
    world: dict[str, Any]
    partition: dict[str, str]
    closed_world: dict[str, Any]
    missing: list[str] = field(default_factory=list)
    _stems: dict[str, set[str]] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, size_path: Path, sealed_dir: Path) -> Round:
        root = size_path.parent.parent
        missing = []
        paths = {
            "corpus": size_path / "corpus.jsonl",
            "specs": sealed_dir / "specs.jsonl",
            "ledger": sealed_dir / "ledger.jsonl",
            "tags": sealed_dir / "tags.jsonl",
            "world": root / "world" / "world.json",
        }
        for name, path in paths.items():
            if not path.exists():
                missing.append(name)
        return cls(
            root=root,
            size=size_path.name,
            sealed=sealed_dir,
            corpus=read_jsonl(paths["corpus"]),
            specs=read_jsonl(paths["specs"]),
            ledger=read_jsonl(paths["ledger"]),
            tags=read_jsonl(paths["tags"]),
            world=read_json(paths["world"], {}),
            partition=read_json(sealed_dir / "partition.json", {}),
            closed_world=read_json(sealed_dir / "closed-world.json", {}),
            missing=missing,
        )

    @property
    def pilot(self) -> bool:
        return self.root.name == "pilot"

    @property
    def checks_dir(self) -> Path:
        return self.root / "checks" / self.size

    def other_size(self, size: str) -> Round:
        return Round.load(size_dir(self.root, size), self.sealed)

    # -- indexes -------------------------------------------------------------------------------------------------

    @cached_property
    def records(self) -> dict[str, dict[str, Any]]:
        return {r["id"]: r for r in self.corpus}

    @cached_property
    def facts(self) -> dict[str, dict[str, Any]]:
        return {f["fact"]: f for f in self.ledger}

    @cached_property
    def units(self) -> dict[str, dict[str, Any]]:
        return {u["unit"]: u for u in self.specs}

    @cached_property
    def planned_units(self) -> list[dict[str, Any]]:
        """The units of this size (pilot units only in a pilot folder)."""
        return [u for u in self.specs if self.size in (u.get("sizes") or []) and (u.get("pilot") or not self.pilot)]

    @cached_property
    def tags_by_record(self) -> dict[str, list[tuple[str, str]]]:
        out: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for tag in self.tags:
            out[tag["record"]].append((tag["fact"], tag.get("role", "states")))
        return dict(out)

    @cached_property
    def records_by_fact(self) -> dict[str, list[str]]:
        """Records of this size tagged with each fact, any role."""
        out: dict[str, list[str]] = defaultdict(list)
        for tag in self.tags:
            if tag["record"] in self.records:
                out[tag["fact"]].append(tag["record"])
        return dict(out)

    def value_records(self, fact_id: str) -> list[str]:
        return [
            t["record"]
            for t in self.tags
            if t["fact"] == fact_id and t["record"] in self.records and t.get("role", "states") in VALUE_ROLES
        ]

    @cached_property
    def entities(self) -> dict[str, dict[str, Any]]:
        """Every named thing in the world by id: people, organisations, projects and other subjects."""
        out: dict[str, dict[str, Any]] = {}
        for group in ("people", "orgs", "projects", "subjects"):
            for item in self.world.get(group, []) or []:
                key = str(item.get("id") or item.get("key"))
                out[key] = item | {"group": group}
        owner = self.world.get("owner")
        if isinstance(owner, dict):
            out.setdefault(str(owner.get("id") or "owner"), owner | {"group": "people"})
        return out

    @cached_property
    def owner(self) -> dict[str, Any]:
        """world.json names the owner by person id ("owner"); an older shape inlines the person."""
        owner = self.world.get("owner")
        if isinstance(owner, dict):
            return owner
        return self.entities.get(str(owner or "owner"), {})

    @cached_property
    def two_meaning_arcs(self) -> dict[str, list[str]]:
        """Each planted two-meaning word (§4.1) to the arcs of the projects it means something in."""
        arcs_of: dict[str, list[str]] = defaultdict(list)
        for arc in self.world.get("arcs") or []:
            arcs_of[str(arc.get("matter"))].append(str(arc.get("id")))
        out: dict[str, list[str]] = {}
        for word in self.world.get("two_meaning_words") or []:
            projects = [str((word.get(side) or {}).get("project")) for side in ("work", "private")]
            out[str(word.get("word"))] = sorted({a for p in projects for a in arcs_of.get(p, [])})
        return out

    @cached_property
    def names(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for key, item in self.entities.items():
            names = [str(item.get("name") or "")] + [str(a) for a in item.get("aliases") or []]
            out[key] = [n for n in dict.fromkeys(names) if n]
        return out

    def subject_names(self, subject: str) -> list[str]:
        return self.names.get(subject) or [subject.replace("_", " ")]

    def lookalike(self, subject: str) -> list[str]:
        """Subjects of the subject's look-alike (§4.1). Look-alikes are set on projects: a subject belongs to an arc,
        the arc to a project (`matter`), and the look-alike project's arcs hold the look-alike subjects."""
        item = self.entities.get(subject) or {}
        direct = item.get("lookalike_of") or item.get("lookalike")
        if direct:
            return [str(direct)]
        arc = self.arcs.get(str(item.get("arc"))) or {}
        project = self.entities.get(str(arc.get("matter"))) or {}
        other = project.get("lookalike_of")
        if not other:
            return []
        return [str(s) for a in self.arcs.values() if a.get("matter") == other for s in a.get("subjects") or []]

    @cached_property
    def arcs(self) -> dict[str, dict[str, Any]]:
        return {str(a.get("id")): a for a in self.world.get("arcs") or []}

    @cached_property
    def person_names(self) -> set[str]:
        """Words of people's and places' names: exempt from the rare-stem rule (DESIGN §6.4, REV-10)."""
        out: set[str] = set()
        for item in self.entities.values():
            if item.get("group") == "people" or item.get("kind") == "place" or item.get("type") == "place":
                for name in [item.get("name"), *(item.get("aliases") or [])]:
                    out.update(text.stems(str(name or "")))
        for fact in self.ledger:
            if (fact.get("value") or {}).get("type") == "place":
                out.update(text.stems(str((fact.get("value") or {}).get("v") or "")))
        return out

    # -- text of a record ----------------------------------------------------------------------------------------

    def stems_of(self, record: dict[str, Any]) -> set[str]:
        rid = record["id"]
        if rid not in self._stems:
            self._stems[rid] = set(text.stems(visible_text(record)))
        return self._stems[rid]

    def mentions(self, record: dict[str, Any], subject: str) -> bool:
        """The record names the subject (a name or alias as a phrase, or all its stems), or a ledger tag ties it to a
        fact about the subject (a chat about the renovation need not name it in every line)."""
        if any(self.facts.get(f, {}).get("subject") == subject for f, _ in self.tags_by_record.get(record["id"], [])):
            return True
        body = text.norm(visible_text(record))
        have = self.stems_of(record)
        for name in self.subject_names(subject):
            if text.has_form(body, name):
                return True
            want = set(text.stems(name))
            if len(want) >= 2 and want <= have:
                return True
        return False

    def value_forms(self, fact: dict[str, Any]) -> list[list[str]]:
        return text.forms_of(fact.get("value") or {}, self.names)

    # -- groups --------------------------------------------------------------------------------------------------

    def key_facts(self) -> list[dict[str, Any]]:
        """Facts a question may ask about: key-eligible and, once the picker ran, in dev, held-out or spare."""
        out = []
        for fact in self.ledger:
            if not fact.get("key_eligible") or fact.get("partition") == "background":
                continue
            part = self.partition.get(str(fact.get("arc")))
            if self.partition and part not in ("dev", "heldout", "spare"):
                continue
            out.append(fact)
        return out

    @cached_property
    def containers(self) -> dict[str, dict[str, Any]]:
        return {str(c.get("id")): c for c in self.world.get("containers") or []}

    def arc_domain(self, arc: Any) -> str | None:
        domain = (self.arcs.get(str(arc)) or {}).get("domain")
        return str(domain) if domain in DOMAINS else None

    def domain_of(self, record: dict[str, Any]) -> str:
        """work or private (owner ruling 2026-12-04): the unit's arc, else its chat or channel, else the account
        (work mail, the work calendar and Zoom are work), else private."""
        unit = self.units.get(str(record.get("unit"))) or {}
        found = self.arc_domain(unit.get("arc"))
        if found:
            return found
        container = (self.containers.get(str(unit.get("container"))) or {}).get("domain")
        if container in DOMAINS:
            return str(container)
        account = str(unit.get("account") or record.get("account") or "")
        return "work" if account in WORK_ACCOUNTS else "private"

    def related_facts(self, fact: dict[str, Any]) -> list[str]:
        """The fact's own chain: what it supersedes and what supersedes it, both ways, transitively."""
        seen, todo = set(), [fact["fact"]]
        while todo:
            fid = todo.pop()
            if fid in seen or fid not in self.facts:
                continue
            seen.add(fid)
            item = self.facts[fid]
            for link in ("supersedes", "superseded_by"):
                value = item.get(link)
                todo += value if isinstance(value, list) else [value] if value else []
        return sorted(seen)


def visible_text(record: dict[str, Any]) -> str:
    """What a reader of the record sees: its text, its source title and the mail subject."""
    meta = record.get("metadata") or {}
    return " ".join(str(x) for x in (meta.get("subject") or "", record.get("text") or "") if x)


def native_fields(record: dict[str, Any]) -> str:
    """Structured values the exporter writes into the contestant's native file, beside the text: a payment's
    counterparty and amount (bank CSV), a call's duration (call log CSV), a task's comments (tracker file) and a
    calendar event's start (ICS)."""
    meta = record.get("metadata") or {}
    kind = record.get("kind")
    if kind == "payment":
        return " ".join(str(x) for x in (meta.get("counterparty"), meta.get("amount")) if x)
    if kind == "call" and meta.get("duration_s") is not None:
        return str(meta["duration_s"])
    if kind == "task" and meta.get("comments"):
        return "\n".join(str(c.get("text") or "") for c in meta["comments"] if isinstance(c, dict))
    if kind == "calendar" and record.get("timestamp"):
        start = datetime.fromisoformat(record["timestamp"]).astimezone(LONDON)
        return f"{start:%Y-%m-%d} {start:%H:%M}"
    return ""


def answer_text(record: dict[str, Any]) -> str:
    """What a contestant can read of the record: its visible text and the structured fields of its native file."""
    return " ".join(x for x in (visible_text(record), native_fields(record)) if x)


def group_of(record: dict[str, Any]) -> str:
    """The kind as the checks compare records: mail split into human and automated, messages by app."""
    kind = str(record.get("kind"))
    meta = record.get("metadata") or {}
    if kind == "mail":
        return f"mail.{meta.get('mail_type') or 'human'}"
    if kind == "message":
        return f"message.{str(record.get('sub') or '').split('-')[0] or 'chat'}"
    return kind


def supply_row(unit: dict[str, Any], record: dict[str, Any] | None = None) -> list[str]:
    """The §4.4 supply rows a unit (or one of its records) counts in. A fact counts once per row."""
    meta = (record or {}).get("metadata") or {}
    kind, sub = str(unit.get("kind")), str(unit.get("sub") or "")
    chat_type = meta.get("chat_type") or unit.get("chat_type")
    mail_type = meta.get("mail_type") or unit.get("mail_type")
    if kind == "mail":
        rows = ["automated mail"] if mail_type == "auto" else []
        if sub == "personal":
            rows.append("personal mail")
        elif mail_type != "auto":
            rows.append("work human mail")
        return rows
    if kind == "message":
        if sub.startswith("slack"):
            return ["Slack"]
        if sub == "whatsapp":
            return ["WhatsApp 1:1" if chat_type == "dm" else "WhatsApp groups"]
        if sub == "telegram":
            return ["Telegram dialog" if chat_type == "dm" else "Telegram large group or channel"]
    return {
        "calendar": ["calendar"],
        "document": ["documents"],
        "note": ["notes"],
        "task": ["tasks"],
        "transcript": ["meeting transcripts"],
        "call": ["call log"],
        "payment": ["payments"],
    }.get(kind, [kind])


def when(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(str(record["timestamp"]))

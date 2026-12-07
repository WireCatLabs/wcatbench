"""Setup gates: a contestant whose setup is broken is never scored.

memory-r2, 2026-12-03: the Memory Bank row held 0 of 31 answer values and still ran 93 sessions, published as 1.3 of
31; the go review had predicted about 0 and nothing blocked. Mem0's failed extraction was stopped only by hand. So,
for any round and contestant:

- coverage: the facts the questions need are in what the contestant stores (its own content, never what was sent);
- volume: the store is not empty or tiny against the corpus;
- pilot: the full stage starts only after a pilot whose automatic checks passed and whose review says GO per row.

Round-agnostic: a round gives its keys (`archive_round` key slots), its corpus and one exporter per contestant. A
held-out set's coverage is written as totals only, so a fixer never learns which key a store missed.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SPACES = re.compile(r"[\s    ]+")
# Only a thousands group: «9:40 2025-12-25» must not become «9:402025».
DIGIT_GAP = re.compile(r"(?<=\d) (?=\d{3}(?!\d))")
CLOCK = re.compile(r"(?<=\d)\.(?=\d\d(?!\d))")
WORD = re.compile(r"[0-9a-zа-я]+")
LEFT = r"(?<![0-9a-zа-я])"
# A form found in more corpus records than this is not proof of the fact alone ("52", "9:40", "отменили").
COMMON = 3
ANCHOR_WINDOW = 400
ANCHORS = 12
# An anchor is a word stem at most this many corpus records hold.
RARE = 5


def normalise(text: str) -> str:
    """Case, ё/е, every space kind, thousands groups ("22 000" = "22000"), times ("9.40" = "9:40")."""
    out = SPACES.sub(" ", text.casefold().replace("ё", "е"))
    return CLOCK.sub(":", DIGIT_GAP.sub("", out))


def stem(word: str, floor: int = 4) -> str:
    """Russian inflects the ending: «разминочной зоне» states «разминочная зона»."""
    return word if len(word) <= floor or word.isdigit() else word[: max(floor, len(word) - 2)]


def token_pattern(token: str, floor: int = 4) -> re.Pattern[str]:
    if token.isdigit():
        return re.compile(LEFT + token + r"(?![0-9])")
    return re.compile(LEFT + re.escape(stem(token, floor)) + r"[0-9a-zа-я]*")


@dataclass(frozen=True)
class Form:
    """A value as the key states it. The generator words the record in its own way («кейс по реальной расчетной
    ведомости» for «кейс по ведомости»), so a form matches when its words, inflected, stand close together."""

    text: str
    tokens: tuple[re.Pattern[str], ...]
    span: int

    @classmethod
    def of(cls, form: str) -> Form:
        text = normalise(form)
        words = WORD.findall(text)
        content = [w for w in words if len(w) >= 3 or w.isdigit()] or words
        content.sort(key=len, reverse=True)
        return cls(text, tuple(token_pattern(w) for w in content), 40 + len(text))

    def spots(self, text: str) -> list[int]:
        if not self.tokens:
            return []
        out = []
        for match in self.tokens[0].finditer(text):
            low, high = max(0, match.start() - self.span), match.end() + self.span
            if all(t.search(text, low, high) for t in self.tokens[1:]):
                out.append(match.start())
        return out


def anchored(text: str, at: int, anchors: tuple[re.Pattern[str], ...]) -> bool:
    return any(a.search(text, max(0, at - ANCHOR_WINDOW), at + ANCHOR_WINDOW) for a in anchors)


def anchors_in(text: str, anchors: tuple[re.Pattern[str], ...], needed: int) -> bool:
    spots = sorted((m.start(), n) for n, a in enumerate(anchors) for m in a.finditer(text))
    for i, (at, first) in enumerate(spots):
        near = {first} | {n for pos, n in spots[i + 1 :] if pos - at <= 2 * ANCHOR_WINDOW}
        if len(near) >= needed:
            return True
    return False


@dataclass(frozen=True)
class Component:
    """One value the answer needs. A form common in the corpus («52», «9:40», a frequent name) counts only next to
    one of its anchors: rare word stems that stand near it in its own evidence record."""

    forms: tuple[Form, ...]
    anchors: tuple[re.Pattern[str], ...] = ()

    def held(self, text: str) -> bool:
        return any(not self.anchors or anchored(text, at, self.anchors) for f in self.forms for at in f.spots(text))


@dataclass
class Needle:
    """One answerable key: every component must be stored. A key with no value form the records hold (a
    cancellation, «отменили») is held when `needed` of its anchors stand together."""

    id: str
    type: str
    components: list[Component]
    anchors: tuple[re.Pattern[str], ...] = ()
    needed: int = 0
    # Components no evidence record holds in any form: they cannot be checked, so they are left out and counted.
    dropped: int = 0

    @property
    def checkable(self) -> bool:
        return bool(self.components) or self.needed > 0

    def held(self, texts: list[str]) -> list[bool]:
        if self.components:
            return [any(c.held(t) for t in texts) for c in self.components]
        return [any(anchors_in(t, self.anchors, self.needed) for t in texts)]


def corpus_texts(corpus: Iterable[dict[str, Any]]) -> dict[str, str]:
    return {str(r["id"]): normalise(str(r.get("text", ""))) for r in corpus}


def rare_stems(corpus: dict[str, str]) -> set[str]:
    frequency: Counter[str] = Counter()
    for text in corpus.values():
        frequency.update({stem(w, 5) for w in WORD.findall(text) if len(w) >= 7 and not w.isdigit()})
    bound = max(RARE, len(corpus) // 200)
    return {s for s, n in frequency.items() if n <= bound}


def stems_near(text: str, at: int, rare: set[str]) -> set[str]:
    window = text[max(0, at - ANCHOR_WINDOW) : at + ANCHOR_WINDOW]
    return {stem(w, 5) for w in WORD.findall(window) if len(w) >= 7} & rare


def as_patterns(stems: Iterable[str]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(LEFT + re.escape(s)) for s in sorted(stems)[:ANCHORS])


def needles(plan: dict[str, dict[str, Any]], corpus: dict[str, str]) -> list[Needle]:
    """From the key slots (with the round's fixes applied) and the normalised corpus by record id. Forms and anchors
    come from what the evidence records really hold, so the raw corpus always passes (the positive control)."""
    rare = rare_stems(corpus)
    out = []
    for qid, slot in sorted(plan.items()):
        if slot.get("type") == "unanswerable":
            continue
        groups = [list(slot["value_forms"])] if slot.get("value_forms") else []
        groups = groups or [list(c.get("forms") or []) for c in slot.get("components") or [] if c.get("forms")]
        records = [corpus.get(str(r), "") for r in slot.get("evidence") or []]
        own = {stem(w, 5) for g in groups for f in g for w in WORD.findall(normalise(f))}
        components, dropped = [], 0
        for group in groups:
            forms = tuple(f for f in map(Form.of, group) if any(f.spots(r) for r in records))
            if not forms:
                dropped += 1
                continue
            common = max(sum(bool(f.spots(t)) for t in corpus.values()) for f in forms) > COMMON
            near = {s for f in forms for r in records for at in f.spots(r) for s in stems_near(r, at, rare)} - own
            components.append(Component(forms, as_patterns(near) if common else ()))
        anchors: tuple[re.Pattern[str], ...] = ()
        needed = 0
        if not components:
            # Only the stated words a record really holds: the spec is the generator's paraphrase.
            stated = {
                stem(w, 5) for s in slot.get("evidence_specs") or [] for w in WORD.findall(normalise(s["states"]))
            }
            best = max(({stem(w, 5) for w in WORD.findall(r)} & stated & rare for r in records), key=len, default=set())
            anchors, needed = as_patterns(best), min(2, len(best))
        out.append(Needle(qid, str(slot.get("type") or ""), components, anchors, needed, dropped))
    return out


@dataclass
class Exported:
    """What a contestant stores, as items (a memory, a row, a file), read from the store itself."""

    items: list[str]
    method: str
    records: int = 0

    @property
    def characters(self) -> int:
        return sum(len(i) for i in self.items)


def coverage(found: list[Needle], exported: Exported) -> list[dict[str, Any]]:
    texts = [normalise(i) for i in exported.items]
    rows = []
    for needle in found:
        hits = needle.held(texts) if needle.checkable else []
        rows.append(
            {
                "id": needle.id,
                "type": needle.type,
                "components": len(hits),
                "unchecked_components": needle.dropped,
                "checkable": needle.checkable,
                "hit": all(hits) and bool(hits),
            }
        )
    return rows


@dataclass(frozen=True)
class GateConfig:
    """A round's setup-gate file (memory-r2: configs/rounds/memory-r2-setup-gates.json)."""

    coverage_min: float = 0.9
    volume: dict[str, tuple[float, float]] = field(default_factory=dict)
    volume_default: tuple[float, float] = (0.05, 50.0)
    waivers: dict[str, dict[str, str]] = field(default_factory=dict)
    pilot_questions: int = 2
    pilot_waivers: dict[str, str] = field(default_factory=dict)
    bounds: PilotBounds = field(default_factory=lambda: PilotBounds())

    @classmethod
    def load(cls, path: Path) -> GateConfig:
        block = json.loads(path.read_text()) if path.exists() else {}
        volume = {k: (float(v[0]), float(v[1])) for k, v in (block.get("volume") or {}).items()}
        default = volume.pop("default", (0.05, 50.0))
        pilot = block.get("pilot") or {}
        return cls(
            coverage_min=float(block.get("coverage_min", 0.9)),
            volume=volume,
            volume_default=default,
            waivers={k: dict(v) for k, v in (block.get("waivers") or {}).items()},
            pilot_questions=int(pilot.get("max_questions", 2)),
            pilot_waivers={k: str(v) for k, v in (pilot.get("waived_families") or {}).items()},
            bounds=PilotBounds.from_config(pilot),
        )

    def waiver(self, row: str, gate: str) -> str:
        """A waiver names the gate and gives its reason; a bare one waives nothing."""
        entry = self.waivers.get(row) or {}
        return str(entry.get(gate) or entry.get("all") or "").strip()

    def pilot_waiver(self, family: str) -> str:
        return next((why for prefix, why in self.pilot_waivers.items() if family.startswith(prefix) and why), "")


def judge_store(
    row: str, found: list[Needle], exported: Exported | None, corpus_chars: int, config: GateConfig, why: str = ""
) -> dict[str, Any]:
    """Coverage and volume for one contestant. A store that could not be read fails both (fail closed)."""
    per_key = coverage(found, exported) if exported else []
    hits = sum(k["hit"] for k in per_key)
    checkable = sum(n.checkable for n in found)
    share = hits / checkable if checkable else 0.0
    low, high = config.volume.get(row, config.volume_default)
    ratio = exported.characters / corpus_chars if exported and corpus_chars else 0.0
    unchecked = (
        f"; {len(found) - checkable} answerable keys have no form the records hold" if checkable < len(found) else ""
    )
    gates = {
        "coverage": {
            "ok": exported is not None and checkable > 0 and share >= config.coverage_min,
            "detail": f"{hits} of {checkable} answerable keys stored ({share:.0%}, bar {config.coverage_min:.0%})"
            + unchecked
            if exported
            else f"store not read: {why or 'no exporter for this contestant'}",
        },
        "volume": {
            "ok": exported is not None and bool(exported.items) and low <= ratio <= high,
            "detail": f"{len(exported.items)} items, {exported.characters} characters, {ratio:.3f} of the corpus "
            f"(expected {low} to {high})"
            if exported
            else "store not read",
        },
    }
    for name, gate in gates.items():
        reason = config.waiver(row, name)
        if not gate["ok"] and reason:
            gate |= {"ok": True, "waived": reason}
    return {
        "row": row,
        "method": exported.method if exported else None,
        "items": len(exported.items) if exported else 0,
        "characters": exported.characters if exported else 0,
        "answerable": len(found),
        "hits": hits,
        "share": round(share, 3),
        "gates": gates,
        "passed": all(g["ok"] for g in gates.values()),
        "per_key": per_key,
    }


def write_coverage(result: dict[str, Any], path: Path, heldout: bool) -> None:
    """A held-out set keeps totals only: not even which key ids missed."""
    out = {k: v for k, v in result.items() if not (heldout and k == "per_key")}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))


def summary(result: dict[str, Any]) -> str:
    gates = "; ".join(
        f"{name} {'ok' if g['ok'] else 'FAIL'}{' (waived: ' + g['waived'] + ')' if g.get('waived') else ''}: "
        f"{g['detail']}"
        for name, g in result["gates"].items()
    )
    return f"{result['row']}: {gates}"


# Pilot checks. Shapes from memory-r2: memory-bank-b answered "not found" in all 93 sessions (HAR-2); zep-a spent its
# calls on help pages and the relay's refusals, and one error line came back 162 times (HAR-1).
NOT_FOUND = re.compile(r"^\W*(не нашел|не нашла|не найдено|нет данных|not found|no data)", re.IGNORECASE)
REFUSAL = "this benchmark allows only reading memory"
# Within a failed call's output: the line that names the failure. A memory's own text («ошибка в смете») is not one.
ERROR_LINE = re.compile(r"(?im)^\W*(error|traceback|.*not supported|.*timed out|.*hit its timeout|.*refused).*$")
LOOP_WARNING = "same_tool_failure_warning"
# grep and rg exit 1 when nothing matches, also as the last step of `pwd; rg …`: an empty search, not a failed call.
# Only when the command's last step is one of them: a memory CLI's exit 1 with a usage line still counts.
SEARCHES = {"rg", "grep", "egrep", "fgrep"}


def search_last(command: str) -> bool:
    """Whether the shell command's last step is a grep or rg, quotes respected (`rg "a|b"` is one step)."""
    try:
        lexer = shlex.shlex(command.replace("\n", ";"), posix=True, punctuation_chars=";&|")
        tokens = list(lexer)
    except ValueError:
        return False
    starts = [i + 1 for i, token in enumerate(tokens) if set(token) <= set(";&|")]
    first = tokens[max(starts, default=0)] if tokens[max(starts, default=0) :] else ""
    return first.rsplit("/", 1)[-1] in SEARCHES


# A refusal prints about 50 characters and an empty search about as few (zep-a, memory-bank-b).
EMPTY_OUTPUT = 100


@dataclass(frozen=True)
class PilotBounds:
    """Per session unless named otherwise."""

    min_sessions: int = 2
    refusals_max: int = 2
    repeated_error_max: int = 3
    error_session_share_max: float = 0.5
    over_stop_share_max: float = 0.5
    orientation_over_memory_max: float = 0.5
    free_orientation: int = 4

    @classmethod
    def from_config(cls, block: dict[str, Any]) -> PilotBounds:
        names = cls.__dataclass_fields__
        return cls(**{k: type(getattr(cls(), k))(v) for k, v in (block.get("bounds") or {}).items() if k in names})


def memory_output(session: dict[str, Any]) -> list[bool]:
    """Per memory call, whether it printed more than a refusal or an empty search does."""
    return [int(c.get("chars") or 0) > EMPTY_OUTPUT for c in session.get("per_call") or [] if c.get("memory")]


def failure(reply: str) -> str:
    """The failure one tool reply shows, or "". Hermes wraps a terminal reply as JSON with `exit_code` and `error`;
    only a failed call counts, so the word "error" inside a found memory or a help page is not an error."""
    if LOOP_WARNING in reply:
        return "Hermes: the same tool failed again (loop warning)"
    try:
        wrapped = json.loads(reply)
    except json.JSONDecodeError:
        wrapped = None
    if isinstance(wrapped, dict):
        output = str(wrapped.get("output") or "")
        if wrapped.get("error"):
            return str(wrapped["error"])
        if wrapped.get("exit_code") in (None, 0):
            return ""
        found = ERROR_LINE.search(output)
        if wrapped.get("exit_code") == 1 and not found and search_last(str(wrapped.get("command") or "")):
            return ""
        lines = [ln for ln in output.splitlines() if ln.strip()]
        return found.group(0) if found else (lines[-1] if lines else f"exit {wrapped.get('exit_code')}")
    found = ERROR_LINE.search(reply)
    return found.group(0) if found and (REFUSAL in reply or reply.lstrip()[:5].lower() == "error") else ""


def error_lines(replies: str) -> Counter[str]:
    """Failures per distinct line, with numbers and quoted values folded so one repeated error counts as one line.
    `replies` holds one tool reply per line, as `tool_activity` joins them."""
    lines: Counter[str] = Counter()
    for reply in replies.splitlines():
        found = failure(reply.strip())
        if found:
            line = re.sub(r"\d+", "N", found.strip())[:160]
            lines[re.sub(r"(['\"«]).*?(['\"»])", r"\1…\2", line)] += 1
    return lines


def pilot_checks(
    sessions: list[dict[str, Any]],
    replies: dict[str, str],
    right: dict[str, bool],
    answerable: set[str],
    bounds: PilotBounds,
) -> list[dict[str, Any]]:
    """One row's pilot. `sessions` are its results (question, answer, calls); `replies` the tools' text per question;
    `right` the judges' verdict per question (both agree it is right)."""
    asked = [s for s in sessions if s["question"] in answerable]
    found = [s for s in asked if not NOT_FOUND.search(normalise(str(s.get("answer", ""))))]
    refusals = {s["question"]: replies.get(s["question"], "").count(REFUSAL) for s in sessions}
    repeated = {s["question"]: max(error_lines(replies.get(s["question"], "")).values(), default=0) for s in sessions}
    erring = [q for q, text in replies.items() if error_lines(text)]
    over = [s for s in sessions if s["calls"].get("over_stop") or s["calls"].get("stopped")]
    tilted = [
        s for s in sessions if s["calls"].get("orientation", 0) > max(bounds.free_orientation, s["calls"]["memory"])
    ]
    empty = [s for s in sessions if not any(memory_output(s))]
    n = max(1, len(sessions))

    def check(name: str, ok: bool, detail: str) -> dict[str, Any]:
        return {"name": name, "ok": bool(ok), "detail": detail}

    return [
        check("enough pilot sessions", len(sessions) >= bounds.min_sessions, f"{len(sessions)} sessions"),
        check("the pilot asks an answerable question", bool(asked), f"{len(asked)} answerable"),
        check(
            "not every answerable question answered «not found»",
            bool(found),
            f"{len(found)} of {len(asked)} answered with something",
        ),
        check(
            "at least one answerable question judged right",
            any(right.get(s["question"]) for s in asked),
            f"{sum(bool(right.get(s['question'])) for s in asked)} of {len(asked)} right",
        ),
        check(
            "relay refusals within the bound",
            max(refusals.values(), default=0) <= bounds.refusals_max,
            f"max {max(refusals.values(), default=0)} per session (bound {bounds.refusals_max})",
        ),
        check(
            "no error repeated within a session",
            max(repeated.values(), default=0) <= bounds.repeated_error_max,
            f"max {max(repeated.values(), default=0)} repeats of one error line (bound {bounds.repeated_error_max})",
        ),
        check(
            "tool errors in few sessions",
            len(erring) / n <= bounds.error_session_share_max,
            f"{len(erring)} of {len(sessions)} sessions show an error line",
        ),
        check(
            "sessions within the call stop",
            len(over) / n <= bounds.over_stop_share_max,
            f"{len(over)} of {len(sessions)} over the stop or refused at it",
        ),
        check(
            "memory calls, not orientation, carry the session",
            len(tilted) / n <= bounds.orientation_over_memory_max,
            f"{len(tilted)} of {len(sessions)} sessions with more orientation than memory calls and no memory output",
        ),
        check(
            "memory calls return output",
            not empty,
            f"{len(empty)} sessions whose memory calls all printed nothing",
        ),
    ]


def pilot_record(
    folder: Path,
    dataset: str,
    results: list[dict[str, Any]],
    verdicts: dict[str, dict[tuple[str, str], dict[str, Any]]],
    replies: dict[tuple[str, str], str],
    answerable: set[str],
    bounds: PilotBounds,
    waived: dict[str, str] | None = None,
) -> dict[str, Any]:
    """pilot.json for a pilot stage: per row its automatic checks. An answer is right when every judge says so. A
    control row waived by the round (no memory answers «not found» by design) passes with its reason."""
    rows: dict[str, Any] = {}
    for row in dict.fromkeys(r["row"] for r in results):
        mine = [r for r in results if r["row"] == row]
        right = {
            r["question"]: bool(verdicts)
            and all((v.get((row, r["question"])) or {}).get("verdict") == "correct" for v in verdicts.values())
            for r in mine
        }
        texts = {r["question"]: replies.get((row, r["question"]), "") for r in mine}
        checks = pilot_checks(mine, texts, right, answerable, bounds)
        reason = (waived or {}).get(row, "")
        # An invalid session (a leak, a created file, no completed reply) says nothing about the row: no waiver and no
        # review exception passes it; the pilot runs again (rivals pilot, 2026-12-05: a leak still read passed).
        invalid = sorted(r["question"] for r in mine if r.get("valid") is False)
        checks.append({"name": "every session valid", "ok": not invalid, "detail": f"invalid: {invalid or 'none'}"})
        passed = not invalid and (bool(reason) or all(c["ok"] for c in checks))
        rows[row] = {"checks": checks, "passed": passed, "invalid": invalid}
        if reason:
            rows[row]["waived"] = reason
    return {"run": run_id(folder), "dataset": dataset, "rows": rows}


def run_id(folder: Path) -> str:
    """The pilot's name plus a digest of its results, so a review names this run and no other."""
    digest = hashlib.sha256((folder / "results.jsonl").read_bytes()).hexdigest()[:12]
    return f"{folder.name}@{digest}"


REVIEW_ROW = re.compile(r"(?im)^[ \t]*[-*]?[ \t]*`?([\w.-]+)`?[ \t]*:[ \t]*(GO|NO-GO)\b[ \t]*(.*)$")


def review_verdicts(text: str) -> dict[str, tuple[str, str]]:
    return {m.group(1): (m.group(2).upper(), m.group(3).strip()) for m in REVIEW_ROW.finditer(text)}


def review_problems(review: Path, pilot: dict[str, Any], rows: list[str]) -> list[str]:
    """PILOT-REVIEW.md names a reviewer, cites the pilot's run id and says GO per row. A row whose automatic checks
    failed needs `GO exception: <reason>`; the reason is copied into the stage report."""
    if not review.exists():
        return [f"no pilot review: {review} (needs `reviewer:`, `run: {pilot['run']}` and `<row>: GO` per row)"]
    text = review.read_text()
    problems = []
    if not re.search(r"(?im)^[ \t]*reviewer[ \t]*:[ \t]*\S+", text):
        problems.append(f"{review}: no `reviewer:` line")
    if pilot["run"] not in text:
        problems.append(f"{review}: does not cite the pilot run {pilot['run']}")
    verdicts = review_verdicts(text)
    for row in rows:
        verdict, rest = verdicts.get(row, ("", ""))
        passed = (pilot["rows"].get(row) or {}).get("passed")
        invalid = (pilot["rows"].get(row) or {}).get("invalid")
        if invalid:
            problems.append(f"{row}: invalid pilot sessions {', '.join(invalid)}: run the pilot again")
        elif verdict != "GO":
            problems.append(f"{row}: the pilot review says {verdict or 'nothing'}, not GO")
        elif not passed and not re.match(r"(?i)exception\s*:\s*\S", rest):
            problems.append(f"{row}: automatic pilot checks failed and the review gives no `GO exception: <reason>`")
    return problems


def pilot_problems(pilot_file: Path, rows: list[str], dataset: str) -> tuple[list[str], dict[str, str]]:
    """Before a full stage: the pilot exists, ran these rows on this dataset, and its review says GO per row.
    Returns the problems and the exceptions the review granted (for the report)."""
    if not pilot_file.exists():
        return [f"no pilot for this full stage: {pilot_file} (run the pilot stage first)"], {}
    pilot = json.loads(pilot_file.read_text())
    problems = []
    if Path(str(pilot.get("dataset"))).resolve() != Path(dataset).resolve():
        problems.append(f"the pilot ran on {pilot.get('dataset')}, not {dataset}")
    missing = [r for r in rows if r not in pilot.get("rows", {})]
    if missing:
        problems.append(f"rows missing from the pilot {pilot['run']}: {', '.join(missing)}")
    review = pilot_file.parent / "PILOT-REVIEW.md"
    problems += review_problems(review, pilot, [r for r in rows if r not in missing])
    exceptions = {
        row: rest
        for row, (verdict, rest) in (review_verdicts(review.read_text()) if review.exists() else {}).items()
        if verdict == "GO" and row in rows and not (pilot["rows"].get(row) or {}).get("passed")
    }
    return problems, exceptions

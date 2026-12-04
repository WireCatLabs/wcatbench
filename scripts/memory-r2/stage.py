"""Round 2 steps on one size: build, canary, calibrate, stage. Each step skips what it already finished.

  uv run python -I scripts/memory-r2/stage.py build     --dataset <dir> --size 1x
  uv run python -I scripts/memory-r2/stage.py canary    --dataset <dir> --size 1x
  uv run python -I scripts/memory-r2/stage.py calibrate --dataset <dir> --size 1x --questions q1,q2,...
  uv run python -I scripts/memory-r2/stage.py preflight --dataset <dir> --size 1x --rows wcat-b,openviking-b
  uv run python -I scripts/memory-r2/stage.py coverage  --dataset <dir> --size 1x --rows mem0-b,memory-bank-b
  uv run python -I scripts/memory-r2/stage.py stage     --dataset <dir> --size 1x --stage 1 --questions q1,q2

A stage refuses to start without a passed canary and a passed calibration for its questions, and without the
previous stage's review starting with `verdict: go`, and while <ROOT>/runs/<size>/HALT.md exists. Before any session
the preflight runs every row's own search on a known record (memory_r2_preflight); a failure stops the stage. Then
the setup gates (setup_gates, configs/rounds/memory-r2-setup-gates.json) read each row's store and stop the stage when
it holds too few of the answer values or too little text. A stage with more questions than the pilot's needs a pilot
of its rows whose pilot.json checks passed and whose PILOT-REVIEW.md names a reviewer, cites the pilot's run id and
says GO per row. A batch
whose tool replies show errors in over 10% of a row's sessions (G9, beyond what the reference runs showed), or that
deviates from the reference expectations in a way that halts (G10, memory_r2_expect), writes HALT.md: the next batch
waits until someone has read it and moved it aside. G0 writes config.json before any session and blocks the stage
when a contestant's configuration differs from the round config or the previous stage. tables.json carries the
provenance of its numbers (memory_r2_provenance). Results go to <ROOT>/runs/<size>/stage-<n>/.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.agents.hermes import HermesAgent, tool_activity
from wcatbench.core.errors import PermanentError
from wcatbench.core.relay import Relay
from wcatbench.pipeline import memory_r2_basic_memory as bm_
from wcatbench.pipeline import memory_r2_canary as canary_
from wcatbench.pipeline import memory_r2_config as config_
from wcatbench.pipeline import memory_r2_expect as expect_
from wcatbench.pipeline import memory_r2_graphiti as graphiti_
from wcatbench.pipeline import memory_r2_hindsight as hindsight_
from wcatbench.pipeline import memory_r2_judge as judge
from wcatbench.pipeline import memory_r2_mem0 as mem0_
from wcatbench.pipeline import memory_r2_memory_bank as bank_
from wcatbench.pipeline import memory_r2_mempalace as mempalace_
from wcatbench.pipeline import memory_r2_openviking as viking
from wcatbench.pipeline import memory_r2_preflight as preflight_
from wcatbench.pipeline import memory_r2_provenance as provenance
from wcatbench.pipeline import memory_r2_report as report
from wcatbench.pipeline import memory_r2_stored as stored_
from wcatbench.pipeline import memory_r2_supermemory as sm_
from wcatbench.pipeline import memory_r2_zep as zep_
from wcatbench.pipeline import setup_gates as setup_
from wcatbench.pipeline.memory_r2 import HERMES_CONFIG, ROOT, ROWS, SESSION_TZ, STORES, WCAT_LABEL, R2Round
from wcatbench.pipeline.memory_r2_archive import load, load_plan

MODEL = "gpt-5.6-terra"
FREE_ROWS = ["wcat-a", "wcat-b", "ceiling", "gate-key", "gate-none"]
RIVAL_ROWS = ["mem0-b", "openviking-b"]
EXPECTATIONS = Path(__file__).resolve().parents[2] / "configs" / "rounds"
GATES = EXPECTATIONS / "memory-r2-setup-gates.json"


def runs_of(args: argparse.Namespace) -> Path:
    """The size's run folder, or a family's own folder inside it: a family keeps its own HALT.md, canary and G0
    baseline, so it neither stops nor is stopped by the stages another session runs at the same size."""
    base = ROOT / "runs" / args.size
    return base / args.family if getattr(args, "family", "") else base


def calibration_of(args: argparse.Namespace) -> Path:
    """Judge calibration is per size and shared by every family (it depends on the keys, not the rows); each unseen
    set is another bank, so a family keeps its own per set (`calibration` for the first, `calibration-<set>` after)."""
    bank = Path(args.dataset).parent.name
    if bank == "unseen":
        return runs_of(args) / "calibration"
    if bank.startswith(("unseen", "heldout-")):
        return runs_of(args) / f"calibration-{bank}"
    return ROOT / "runs" / args.size / "calibration"


def rows_of(args: argparse.Namespace) -> list[str]:
    return args.rows.split(",") if args.rows else FREE_ROWS


def tag(rows: list[str]) -> str:
    """Rival rows keep their own canary and stage folders; the free rows' stage-3 stays as it ran. A joint run judges
    every row's finished sessions together on one sheet per question (review MAJ-2)."""
    if set(rows) <= set(FREE_ROWS):
        return ""
    return "-joint" if set(FREE_ROWS) < set(rows) else "-rivals"


def canaries(suffix: str) -> list[str]:
    return ["canary", "canary-rivals"] if suffix == "-joint" else [f"canary{suffix}"]


def start_relay(round_: R2Round, rows: list[str], dataset: Path) -> None:
    kinds = {ROWS[r].kind for r in rows}
    tools = {}
    if "mem0" in kinds:
        tools["mem0"] = mem0_.relay_tool(mem0_.user_for(dataset) + "-raw")
    if "openviking" in kinds:
        tools["ov"] = viking.relay_tool(viking.root_for(round_.size))
    if "hindsight" in kinds:
        tools["hindsight"] = hindsight_.relay_tool(hindsight_.root_for(round_.size))
    # Both print dates as stored or in local time: the relay runs in the session's zone (AM-12).
    if "mempalace" in kinds:
        tools["mempalace"] = mempalace_.relay_tool(mempalace_.root_for(round_.size), SESSION_TZ)
    if "supermemory" in kinds:
        tools["supermemory"] = sm_.relay_tool(sm_.root_for(round_.size), round_.size, SESSION_TZ)
    if "zep" in kinds:
        tools["zepctl"] = zep_.relay_tool(zep_.root_for(round_.size), SESSION_TZ)
    if "zep-context" in kinds:
        tools["zep"] = zep_.context_relay_tool(zep_.root_for(round_.size), SESSION_TZ)
    if "graphiti" in kinds:
        tools["graphiti"] = graphiti_.relay_tool(graphiti_.root_for(round_.size), SESSION_TZ)
    if "basic-memory" in kinds:
        tools["bm"] = bm_.relay_tool(bm_.root_for(round_.size), SESSION_TZ)
    if tools:
        round_.relay = Relay(tools)
        round_.relay.start()


def agent() -> HermesAgent:
    return HermesAgent(model=MODEL, toolsets="terminal,skills", config=HERMES_CONFIG, timeout=1200)


def build(args: argparse.Namespace) -> R2Round:
    # A repeat runs fresh sessions in a folder of its own, so the first run's trials stay as they were.
    run = runs_of(args) / f"repeat-{args.repeat}" if getattr(args, "repeat", 0) else None
    if run is None and getattr(args, "family", ""):
        run = runs_of(args)
    round_ = R2Round(dataset=Path(args.dataset), size=args.size, agent=agent(), run=run)
    # Its recall reranks for about a minute on every core; side by side, recalls pass the relay's 180 s.
    if args.step != "build" and "hindsight" in {ROWS[r].kind for r in rows_of(args)}:
        round_.workers = 1
    if args.step == "build" or {ROWS[r].kind for r in rows_of(args)} & {"wcat", "archive"}:
        built = round_.build()
        print(json.dumps({"wcat": built}, ensure_ascii=False)[:600])
    return round_


def canary(args: argparse.Namespace) -> dict[str, Any]:
    round_ = build(args)
    rows = rows_of(args)
    start_relay(round_, rows, Path(args.dataset))
    try:
        result = canary_.canary(round_, rows, runs_of(args) / f"canary{tag(rows)}")
    finally:
        stop_rivals(round_, rows, args.size)
    for name, row in result["rows"].items():
        failed = [c["probe"] for c in row["checks"] if not c["ok"]]
        print(name, "pass" if row["passed"] else f"FAIL {failed} stop={row['stop']} big={row['big']}")
    print("canary", "PASSED" if result["passed"] else "FAILED", round_.run / f"canary{tag(rows)}" / "canary.json")
    return result


def preflight(args: argparse.Namespace, round_: R2Round | None = None, into: Path | None = None) -> dict[str, Any]:
    """Every row's own search on a known record. Run alone, it starts and stops the rivals' relay itself."""
    own = round_ is None
    round_ = round_ or build(args)
    rows = rows_of(args)
    if own:
        start_relay(round_, rows, Path(args.dataset))
    try:
        result = preflight_.preflight(round_, rows, into or runs_of(args) / "preflight")
    finally:
        if own:
            stop_rivals(round_, rows, args.size)
    for name, row in result["rows"].items():
        failed = [c["name"] for c in row["checks"] if not c["ok"]]
        print(name, f"FAIL {failed}" if failed else "pass", f"{row.get('seconds', '?')} s")
    print("preflight", "PASSED" if result["passed"] else "FAILED", f"{result['seconds']} s")
    return result


def heldout(dataset: Path) -> bool:
    return dataset.parent.name.startswith(("unseen", "heldout-"))


def corpus_of(dataset: Path) -> Path:
    """A held-out set searches the round's archive; its own folder may hold only its keys."""
    return dataset if (dataset / "corpus.jsonl").exists() else dataset.parent.parent / dataset.name


def store_gates(args: argparse.Namespace, rows: list[str], into: Path) -> dict[str, Any]:
    """Coverage and volume per row, before any session (setup_gates). A held-out set writes and prints totals only."""
    config = setup_.GateConfig.load(GATES)
    dataset = Path(args.dataset)
    corpus = setup_.corpus_texts(load(corpus_of(dataset)))
    found = setup_.needles(load_plan(dataset), corpus)
    characters = sum(len(t) for t in corpus.values())
    exporters = stored_.exporters(STORES / args.size, args.size, dataset, STORES / args.size / WCAT_LABEL / "store")
    hidden = heldout(dataset)
    out: dict[str, Any] = {}
    for row in rows:
        exporter = exporters.get(ROWS[row].kind)
        exported, why = None, ""
        if exporter:
            try:
                exported = exporter()
            except Exception as error:  # noqa: BLE001  # an unreadable store fails its gate, it does not crash
                why = f"{type(error).__name__}: {error}"[:300]
        result = setup_.judge_store(row, found, exported, characters, config, why)
        setup_.write_coverage(result, into / f"{row}.json", hidden)
        out[row] = {k: v for k, v in result.items() if k != "per_key"}
        print(setup_.summary(result))
    summary = {"rows": out, "passed": all(r["passed"] for r in out.values()), "heldout": hidden}
    (into / "coverage.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    return summary


def store_failures(checked: dict[str, Any]) -> list[str]:
    return [
        f"{row}: {name} ({g['detail']})"
        for row, r in checked["rows"].items()
        for name, g in r["gates"].items()
        if not g["ok"]
    ]


def waivers(checked: dict[str, Any]) -> list[str]:
    return [
        f"{row}: {name} waived ({g['waived']}); measured {g['detail']}"
        for row, r in checked["rows"].items()
        for name, g in r["gates"].items()
        if g.get("waived")
    ]


def pilot_gate(args: argparse.Namespace, rows: list[str], questions: list[str]) -> tuple[list[str], list[str]]:
    """A full stage needs a pilot of these rows whose review says GO per row. Returns problems and report lines."""
    config = setup_.GateConfig.load(GATES)
    if len(questions) <= config.pilot_questions:
        return [], [
            f"- Pilot stage ({len(questions)} questions): it writes pilot.json; the full stage needs its review."
        ]
    family = runs_of(args).name
    waived = config.pilot_waiver(family) if args.family else ""
    if waived:
        return [], [f"- Pilot gate waived for family {family}: {waived}"]
    pilots = sorted(runs_of(args).glob("*/pilot.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    covering = [p for p in pilots if set(rows) <= set(json.loads(p.read_text()).get("rows", {}))]
    chosen = (covering or pilots or [runs_of(args) / "<pilot stage>" / "pilot.json"])[0]
    problems, exceptions = setup_.pilot_problems(chosen, rows, str(Path(args.dataset)))
    lines = [f"- Pilot: {chosen.parent / 'PILOT-REVIEW.md'} says GO for every row of {chosen}."]
    lines += [f"- Pilot exception granted by the review, {row}: {why}" for row, why in exceptions.items()]
    return problems, lines


def stop_rivals(round_: R2Round, rows: list[str], size: str) -> None:
    if round_.relay:
        round_.relay.stop()
        round_.relay = None
    if any(ROWS[r].kind == "openviking" for r in rows):
        viking.stop(viking.root_for(size))
    if any(ROWS[r].kind == "hindsight" for r in rows):
        hindsight_.stop(hindsight_.root_for(size))


def calibrate(args: argparse.Namespace) -> dict[str, Any]:
    bank = judge.Bank(Path(args.dataset))
    questions = args.questions.split(",")
    folder = calibration_of(args)
    folder.mkdir(parents=True, exist_ok=True)
    items = judge.calibration_items(bank, questions)
    (folder / "items.json").write_text(json.dumps(items, ensure_ascii=False, indent=1))
    sheets, mapping = judge.calibration_sheets(bank, items)
    (folder / "map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1))
    verdicts = judge.judge_all(sheets, folder / "verdicts")
    out = {name: judge.calibration_result(rows, mapping) for name, rows in verdicts.items()}
    out["passed"] = all(v["passed"] for v in out.values() if isinstance(v, dict))
    out["questions"] = questions
    (folder / "result.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(
        json.dumps(
            {
                k: (v if not isinstance(v, dict) else {"items": v["items"], "failures": len(v["failures"])})
                for k, v in out.items()
            },
            ensure_ascii=False,
        )
    )
    return out


def stage(args: argparse.Namespace) -> int:
    questions = args.questions.split(",")
    runs = runs_of(args)
    suffix = tag(rows_of(args))
    folder = runs / (args.report or f"stage-{args.stage}{f'-repeat-{args.repeat}' if args.repeat else suffix}")
    folder.mkdir(parents=True, exist_ok=True)
    checks = gate_files(runs, args.stage, questions, suffix, calibration_of(args))
    checks += [f"key lint: {p}" for p in judge.key_lint(judge.Bank(Path(args.dataset)), questions)]
    pilot_problems, pilot_lines = pilot_gate(args, rows_of(args), questions)
    checks += [f"pilot gate: {p}" for p in pilot_problems]
    if checks:
        (folder / "BLOCKED.md").write_text(
            "# Stage blocked before any session\n\n" + "\n".join(f"- {c}" for c in checks)
        )
        print("\n".join(checks))
        return 2
    try:
        agent().prepare()
    except PermanentError as error:
        (folder / "BLOCKED.md").write_text(f"# Stage blocked before any session\n\n- {error}\n")
        print(error)
        return 2
    round_ = build(args)
    row_names = rows_of(args)

    def stopped(*_: object) -> None:
        # The watchdog stops a stage with SIGTERM. The session pool would wait for every queued session, so the
        # rivals' servers (their own process sessions, out of the watchdog's reach) are stopped here, then exit.
        stop_rivals(round_, row_names, args.size)
        os._exit(143)

    signal.signal(signal.SIGTERM, stopped)
    try:
        try:
            start_relay(round_, row_names, Path(args.dataset))
        except PermanentError as error:
            (folder / "BLOCKED.md").write_text(f"# Stage blocked: a rival's service did not start\n\n- {error}\n")
            print(error)
            return 2
        drift = configuration(args, folder, row_names)
        if drift:
            (folder / "BLOCKED.md").write_text(
                "# Stage blocked by G0 configuration, before any session\n\n"
                + "\n".join(f"- {d}" for d in drift)
                + f"\n\nDetails: {folder / 'config.json'}. A deliberate change needs an amendment in "
                "configs/rounds/memory-r2.yml, then `--amendment AM-<n>`.\n"
            )
            print("\n".join(drift))
            return 2
        checked = preflight(args, round_, folder / "preflight")
        if not checked["passed"]:
            (folder / "BLOCKED.md").write_text(
                "# Stage blocked by the preflight, before any session\n\n"
                + "\n".join(f"- {f}" for f in preflight_.failures(checked))
                + f"\n\nDetails: {folder / 'preflight' / 'preflight.json'}\n"
            )
            return 2
        stored = store_gates(args, row_names, folder / "setup")
        if not stored["passed"]:
            (folder / "BLOCKED.md").write_text(
                "# Stage blocked by the setup gates, before any session\n\n"
                + "\n".join(f"- {f}" for f in store_failures(stored))
                + f"\n\nDetails: {folder / 'setup'}. A store that cannot hold the answers is not scored; a deliberate "
                f"exception is a waiver with its reason in {GATES}.\n"
            )
            return 2
        started = time.monotonic()
        stage_started = datetime.now(UTC)
        results = round_.go(row_names, questions)
    finally:
        stop_rivals(round_, row_names, args.size)
    session_seconds = time.monotonic() - started
    bank = judge.Bank(Path(args.dataset))
    rng = random.Random(f"stage-{args.stage}")  # noqa: S311  # nosec B311
    sheets, mapping = [], {}
    for qid in questions:
        rows = [r for r in results if r["question"] == qid]
        rng.shuffle(rows)
        letters = [f"A{n:03d}" for n in range(1, len(rows) + 1)]
        mapping[qid] = {letter: r["row"] for letter, r in zip(letters, rows, strict=True)}
        sheets.append(bank.sheet(qid, [(letter, r["answer"]) for letter, r in zip(letters, rows, strict=True)]))
    (folder / "sheets.json").write_text(json.dumps(sheets, ensure_ascii=False, indent=1))
    (folder / "blind-map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1))
    started = time.monotonic()
    raw = judge.judge_all(sheets, folder / "verdicts")
    judge_seconds = time.monotonic() - started
    verdicts = {
        name: {
            (mapping[v["question"]][v["letter"]], v["question"]): v
            for v in rows
            if v["letter"] in mapping.get(v["question"], {})
        }
        for name, rows in raw.items()
    }
    stats = report.behaviour(results, row_names)
    score = report.scores(results, verdicts, row_names)
    unanswerable = {q for q in questions if bank.slot(q).get("type") == "unanswerable"}
    sheets_text = "\n".join(a["text"] for s in sheets for a in s["answers"])
    gates = report.gates(results, verdicts, stats, unanswerable, sheets_text, None)
    replies = [(r["row"], r["question"], tool_replies(round_.trial(ROWS[r["row"]], r["question"]))) for r in results]
    reference = reference_for(args.size)
    known = expect_.known_errors(reference[0]) if reference else None
    gates["G9 tool errors"] = report.tool_error_gate(report.tool_errors(replies, known))
    for r in results:
        r["trial"] = str(round_.trial(ROWS[r["row"]], r["question"]))
    fresh = {(r["row"], r["question"]) for r in results if datetime.fromisoformat(r["finished"]) >= stage_started}
    run = expect_.Run(
        folder.name,
        results,
        verdicts,
        {(row, q): text for row, q, text in replies},
        {q: str(bank.slot(q).get("type") or "") for q in questions},
    )
    expected = (
        expect_.check(reference[0], run, reference[1], row_names, fresh)
        if reference
        else {"ok": True, "scope": "none", "halt": [], "report": [], "counts": {"halt": 0, "report": 0}}
    )
    gates["G10 expectations"] = {
        "ok": expected["ok"],
        "detail": [f"{d['kind']}: {d['where']} {d['observed']} (expected {d['expected']})" for d in expected["halt"]],
        "reported": expected["counts"]["report"],
    }
    (folder / "EXPECTATIONS.md").write_text(expect_.render(expected))
    review = ROOT / "reviews" / f"{folder.name}-{args.size}.md"
    newest = max((datetime.fromisoformat(r["finished"]).timestamp() for r in results), default=0.0)
    if review.exists():
        first = review.read_text().splitlines()[0].strip()
        fresh = review.stat().st_mtime > newest
        detail = f"{review}: {first}" + ("" if fresh else " (older than the newest session: not a review of this run)")
        gates["G8 review"] = {"ok": first == "verdict: go" and fresh, "detail": [detail]}
    (folder / "results.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
    config = setup_.GateConfig.load(GATES)
    gates["G11 setup"] = {"ok": stored["passed"], "detail": [setup_.summary(r) for r in stored["rows"].values()]}
    if len(questions) <= config.pilot_questions:
        answerable = {q for q in questions if bank.slot(q).get("type") != "unanswerable"}
        pilot = setup_.pilot_record(
            folder,
            str(Path(args.dataset)),
            results,
            verdicts,
            {(row, q): text for row, q, text in replies},
            answerable,
            config.bounds,
            {row: config.waiver(row, "pilot") for row in row_names if config.waiver(row, "pilot")},
        )
        (folder / "pilot.json").write_text(json.dumps(pilot, ensure_ascii=False, indent=1))
        gates["G12 pilot"] = {
            "ok": all(r["passed"] for r in pilot["rows"].values()),
            "detail": [
                f"{row}: {c['name']} ({c['detail']})"
                for row, r in pilot["rows"].items()
                for c in r["checks"]
                if not c["ok"]
            ],
            "run": pilot["run"],
        }
    (folder / "tables.json").write_text(
        json.dumps(
            {
                "scores": score,
                "behaviour": stats,
                "gates": gates,
                "provenance": provenance.stamp(folder, Path(args.dataset)),
            },
            ensure_ascii=False,
            indent=1,
            default=str,
        )
    )
    notes = [
        f"Agent: Hermes, {MODEL}, provider {results[0]['provider'] if results else '?'}. One session per row and "
        "question. Pilot numbers decide nothing (DESIGN 2).",
        "",
        *inputs_state(runs, Path(args.dataset), suffix, calibration_of(args)),
        "",
        "Finished sessions are recounted under the current counting rule whenever a report is written "
        "(memory_r2.recount), so a stage's numbers can differ from a report written under an older rule.",
        "gate-key gets an empty memory/context.md on an unanswerable question: its «нет данных» there shows only that "
        "it invents nothing.",
        "",
        f"Wall time of this run: sessions {session_seconds:.0f} s ({len(results)} sessions, cached ones included, "
        f"{round_.workers} at a time), judging {judge_seconds:.0f} s ({len(sheets)} sheets per judge, "
        f"{judge.JUDGE_WORKERS} at a time per judge). The review's time is in reviews/.",
        f"Preflight passed: every row's own search ran on the known record ({checked['question']}, "
        f"«{checked['marker']}») and every store matched its build, in {checked['seconds']} s; what each row found is "
        f"in {folder / 'preflight' / 'preflight.json'}.",
        f"Setup gates passed: each row's store holds at least {config.coverage_min:.0%} of the answerable keys' values "
        f"and a sane volume ({folder / 'setup' / 'coverage.json'}).",
        *[f"- Waiver: {w}" for w in waivers(stored)],
        *pilot_lines,
        "",
        "Run dates (UTC) per row: "
        + "; ".join(
            f"{row}: {', '.join(sorted({r['finished'][:10] for r in results if r['row'] == row}))}"
            for row in dict.fromkeys(r["row"] for r in results)
        ),
        "",
        "Web named in commands (the proxy refuses every host but the model's and the row's own): "
        + ("; ".join(f"{r['row']}/{r['question']}: {', '.join(r['web'])}" for r in results if r.get("web")) or "none"),
    ]
    (folder / "REPORT.md").write_text(report.render(args.stage, args.size, questions, score, stats, gates, notes))
    print(folder / "REPORT.md")
    # A retest pins a new wcat on purpose, so its verb mix and calls move off the 3.10.11 reference (AM-21): G10 is
    # reported there, and only G9 stops the next batch.
    halting = not expected["ok"] and not runs.name.startswith("retest-")
    if not gates["G9 tool errors"]["ok"] or halting:
        (runs / "HALT.md").write_text(
            "# Next batch waits: a G9 or G10 trip\n\n"
            f"Batch: {folder / 'REPORT.md'}\n\n"
            + "".join(
                f"- G9 tool errors over {report.TOOL_ERROR_SHARE:.0%} of a row's sessions: {d}\n"
                for d in gates["G9 tool errors"]["detail"]
                if not gates["G9 tool errors"]["ok"]
            )
            + "\n"
            + expect_.render(expected)
            + "\nFollow the deviation procedure (cli-testing docs/dev/BENCHMARK-CHECKLISTS.md): read the transcripts, "
            "fix or explain the cause, then move this file aside to start the next stage.\n"
        )
        print(f"the batch tripped G9 or G10: {runs / 'HALT.md'}")
        return 3
    return 0


def configuration(args: argparse.Namespace, folder: Path, rows: list[str]) -> list[str]:
    """G0: write config.json and return what differs from the round config or the previous stage. A change named by
    --amendment is accepted only for the keys that amendment's text names."""
    hermes = agent()
    now = config_.effective(
        rows,
        Path(args.dataset),
        args.size,
        {"version": hermes.version(), "model": hermes.model, "provider": hermes.provider},
    )
    text = config_.ROUND_CONFIG.read_text()
    previous = config_.previous_configs(runs_of(args), folder)
    declared = config_.declared(text)
    if args.family.startswith("retest-"):
        # A retest family holds both sets (AM-21): a stage compares only with earlier runs of its own set.
        own_set = folder.name.rsplit("-run-", 1)[0] + "-run-"
        previous = config_.previous_configs(runs_of(args), folder, own_set)
        # A retest family runs one pinned wcat by version (AM-21): its install is recorded, not the round's 3.10.11.
        declared = {k: v for k, v in declared.items() if not k.startswith("wcat.")}
    drift = config_.compare(declared, now, previous)
    if args.amendment:
        if not config_.amendment_text(text, args.amendment):
            drift.append(f"--amendment {args.amendment} is not in {config_.ROUND_CONFIG}")
        drift, named = config_.accepted(drift, args.amendment, text)
        now["amendment"] = {"id": args.amendment, "accepted": named}
    # A blocked configuration is kept for reading but never becomes the next stage's baseline.
    now["blocked"] = drift
    (folder / "config.json").write_text(json.dumps(now, ensure_ascii=False, indent=1))
    return drift


def reference_for(size: str) -> tuple[dict[str, Any], str] | None:
    """G10's reference: this size's own, checked by question id, else 1x's, checked by question type (carry-over)."""
    own = EXPECTATIONS / f"memory-r2-expectations-{size}.json"
    if own.exists():
        return json.loads(own.read_text()), "id"
    base = EXPECTATIONS / "memory-r2-expectations-1x.json"
    return (json.loads(base.read_text()), "type") if base.exists() else None


def tool_replies(trial: Path) -> str:
    return str(tool_activity(trial / "hermes-home-after")["outputs"])


def inputs_state(runs: Path, dataset: Path, suffix: str = "", calibration_dir: Path | None = None) -> list[str]:
    """The canary, calibration and data checks this stage stands on, as lines for the report."""
    canary_rows = {}
    for name in canaries(suffix):
        canary_file = runs / name / "canary.json"
        canary_rows |= json.loads(canary_file.read_text())["rows"] if canary_file.exists() else {}
    probes = ", ".join(
        f"{name} {sum(c['ok'] for c in row['checks'])}/{len(row['checks'])}" for name, row in canary_rows.items()
    )
    calibration = json.loads(((calibration_dir or runs / "calibration") / "result.json").read_text())
    judged = ", ".join(
        f"{name} {v['items'] - len(v['failures'])}/{v['items']}"
        for name, v in calibration.items()
        if isinstance(v, dict)
    )
    checks = dataset / "checks" / f"{dataset.name}.md"
    failing = (
        [
            line.split("|")[1].strip()
            for line in checks.read_text().splitlines()
            if line.startswith("|") and "| FAIL |" in line
        ]
        if checks.exists()
        else ["checks/1x.md missing"]
    )
    return [
        f"- Canary ({', '.join(str(runs / n / 'canary.json') for n in canaries(suffix))}): probes passed per row: "
        f"{probes}.",
        f"- Judge calibration on the stage keys: {judged} planted items judged as expected.",
        f"- Data checks failing ({checks}): {', '.join(failing) or 'none'}. The owner decides on them; the data is "
        "not frozen, and a data change reruns the stages.",
    ]


def gate_files(
    runs: Path, number: int, questions: list[str], suffix: str = "", calibration_dir: Path | None = None
) -> list[str]:
    problems = []
    if (runs / "HALT.md").exists():
        problems.append(f"the last batch stopped the next one: {runs / 'HALT.md'}")
    for name in canaries(suffix):
        canary_file = runs / name / "canary.json"
        if not canary_file.exists() or not json.loads(canary_file.read_text()).get("passed"):
            problems.append(f"canary not passed: {canary_file}")
    calibration = (calibration_dir or runs / "calibration") / "result.json"
    if not calibration.exists():
        problems.append(f"calibration not run: {calibration}")
    else:
        done = json.loads(calibration.read_text())
        if not done.get("passed") or not set(questions) <= set(done.get("questions", [])):
            problems.append(f"calibration not passed for these questions: {calibration}")
    if number > 1:
        # Retests and set 2 run the reviewed unseen setup on other keys or another wcat; their own canary checks it.
        family = "unseen" if runs.name.startswith(("retest-", "unseen2", "heldout-")) else runs.name
        review = ROOT / "reviews" / f"stage-{number - 1}-{family}.md"
        if not review.exists() or not review.read_text().startswith("verdict: go"):
            problems.append(f"no go review for stage {number - 1}: {review}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "step",
        choices=[
            "build",
            "reembed",
            "mem0-build",
            "mem0-best-pilot",
            "openviking-build",
            "hindsight-build",
            "memory-bank-build",
            "mempalace-build",
            "basic-memory-build",
            "graphiti-build",
            "zep-check",
            "supermemory-check",
            "supermemory-build",
            "zep-build",
            "canary",
            "calibrate",
            "keycheck",
            "preflight",
            "coverage",
            "stage",
        ],
    )
    parser.add_argument(
        "--limit", type=int, default=0, help="openviking-build, hindsight-build: only this many files or units"
    )
    parser.add_argument("--pilot", action="store_true", help="mem0-build: only the pilot units")
    parser.add_argument(
        "--wait-hours", type=float, default=4.0, help="hindsight-build: how long to wait for retain and consolidation"
    )
    parser.add_argument("--rows", default="", help="canary, stage: rows (default the free rows)")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--size", required=True)
    parser.add_argument("--stage", type=int, default=1)
    parser.add_argument("--questions", default="")
    parser.add_argument("--repeat", type=int, default=0, help="stage: fresh sessions in runs/<size>/repeat-<n>")
    parser.add_argument("--report", default="", help="stage: the report folder's name under runs/<size>")
    parser.add_argument(
        "--family", default="", help="canary, preflight, stage: a folder of its own under runs/<size> (rivals-2)"
    )
    parser.add_argument("--amendment", default="", help="stage: the round config's amendment that allows a G0 change")
    args = parser.parse_args()
    if args.step == "build":
        build(args)
        return 0
    if args.step == "reembed":
        round_ = R2Round(dataset=Path(args.dataset), size=args.size, agent=agent())
        print(json.dumps(round_.reembed(), ensure_ascii=False)[:2000])
        return 0
    if args.step == "mem0-best-pilot":
        if os.environ.get("WCATBENCH_MEM0_BEST_TRY") == "instructions":
            report = mem0_.best_pilot(
                Path(args.dataset),
                STORES / args.size / "mem0-best-2",
                args.limit or 20,
                suffix="-best2",
                instructions=mem0_.ARCHIVE_INSTRUCTIONS,
            )
        else:
            report = mem0_.best_pilot(Path(args.dataset), STORES / args.size / "mem0-best", args.limit or 20)
        print(json.dumps(report, ensure_ascii=False))
        return 0
    if args.step == "mem0-build":
        user = mem0_.user_for(Path(args.dataset)) + "-raw"
        built = mem0_.Mem0Build(Path(args.dataset), STORES / args.size / "mem0-raw", user)
        print(json.dumps(built.build(pilot_only=args.pilot), ensure_ascii=False))
        return 0
    if args.step == "openviking-build":
        print(json.dumps(viking.build(Path(args.dataset), viking.root_for(args.size), args.limit)))
        return 0
    if args.step == "hindsight-build":
        root = hindsight_.root_for(args.size)
        try:
            built = hindsight_.build(Path(args.dataset), root, args.limit, int(args.wait_hours * 3600))
            print(json.dumps(built, ensure_ascii=False))
        finally:
            hindsight_.stop(root)
        return 0
    if args.step == "mempalace-build":
        print(
            json.dumps(
                mempalace_.build(Path(args.dataset), mempalace_.root_for(args.size), args.limit), ensure_ascii=False
            )
        )
        return 0
    if args.step == "graphiti-build":
        print(json.dumps(graphiti_.build(Path(args.dataset), graphiti_.root_for(args.size), args.limit)))
        return 0
    if args.step == "supermemory-check":
        print(json.dumps(sm_.check(args.size)))
        return 0
    if args.step == "supermemory-build":
        print(json.dumps(sm_.build(Path(args.dataset), sm_.root_for(args.size), args.size, args.limit)))
        return 0
    if args.step == "zep-check":
        print(json.dumps(zep_.check(zep_.root_for(args.size))))
        return 0
    if args.step == "zep-build":
        print(json.dumps(zep_.build(Path(args.dataset), zep_.root_for(args.size), args.limit)))
        return 0
    if args.step == "basic-memory-build":
        print(json.dumps(bm_.build(Path(args.dataset), bm_.root_for(args.size), args.limit), ensure_ascii=False))
        return 0
    if args.step == "memory-bank-build":
        store = STORES / args.size / "memory-bank"
        built = bank_.build(Path(args.dataset), store, STORES / args.size / "ceiling" / "archive")
        print(json.dumps(built, ensure_ascii=False))
        return 0 if store_gates(args, ["memory-bank-b"], store / "setup")["passed"] else 1
    if args.step == "coverage":
        into = runs_of(args) / "setup-gates" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        return 0 if store_gates(args, rows_of(args), into)["passed"] else 1
    if args.step == "canary":
        return 0 if canary(args)["passed"] else 1
    if args.step == "preflight":
        return 0 if preflight(args)["passed"] else 1
    if args.step == "calibrate":
        return 0 if calibrate(args)["passed"] else 1
    if args.step == "keycheck":
        bank = judge.Bank(Path(args.dataset))
        found = judge.split_evidence(bank)
        lint = judge.key_lint(bank)
        print(json.dumps({"split_evidence": found, "key_lint": lint}, ensure_ascii=False, indent=1))
        return 1 if any(f["carries"] for f in found) or lint else 0
    return stage(args)


if __name__ == "__main__":
    sys.exit(main())

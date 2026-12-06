"""The writer queue (design §7.3, contract "Writer queue"): one queue of batches; Codex workers pull; a BlockedError
from Codex pauses the Codex pool (a probe every 10 minutes) and starts Claude workers, which pull only while Codex is
blocked. The writer is recorded per batch. A batch with a valid output file is skipped on restart. Every pull checks
that /home has 3 GB free.

Status: one CSV row per batch (batch, status, writer, detail, time), flushed at once; progress every 10 batches or
10 seconds.
"""

from __future__ import annotations

import csv
import json
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wcatbench.datasets.archive_round import llm
from wcatbench.datasets.memory_r3 import disk_ok

CLAUDE_SYSTEM = "You write synthetic test data exactly as the task says. Reply only with JSON that fits the schema."
REPROBE_SECONDS = 600


@dataclass
class Batch:
    id: str
    step: str
    prompt: str
    schema: dict[str, Any]
    out: Path
    check: Callable[[dict[str, Any]], str]
    meta: dict[str, Any] = field(default_factory=dict)


def done(batch: Batch) -> bool:
    try:
        reply = json.loads(batch.out.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(reply, dict) and "reply" in reply


@dataclass
class Settings:
    codex_model: str = "gpt-5.6-terra"
    effort: str = "low"
    claude_model: str = "sonnet"
    codex_workers: int = 12
    claude_workers: int = 6
    attempts: int = 2


class Runner:
    def __init__(self, batches: list[Batch], ledger: llm.Ledger, settings: Settings, status: Path) -> None:
        self.todo = [b for b in batches if not done(b)]
        self.skipped = len(batches) - len(self.todo)
        self.ledger = ledger
        self.settings = settings
        self.status = status
        self.jobs: queue.Queue[Batch] = queue.Queue()
        for batch in self.todo:
            self.jobs.put(batch)
        self.lock = threading.Lock()
        self.blocked = threading.Event()
        self.stop = threading.Event()
        self.finished = 0
        self.failed = 0
        self.by_writer: dict[str, int] = {"codex": 0, "claude": 0}
        self.last_print = time.monotonic()
        self.claude_started = False
        self.threads: list[threading.Thread] = []
        self.limit_text = ""
        if not status.exists():
            status.parent.mkdir(parents=True, exist_ok=True)
            with status.open("w", newline="") as handle:
                csv.writer(handle).writerow(["batch", "status", "writer", "detail", "time"])

    def mark(self, batch: Batch, status: str, writer: str, detail: str) -> None:
        with self.lock, self.status.open("a", newline="") as handle:
            csv.writer(handle).writerow(
                [batch.id, status, writer, detail[:300], datetime.now(UTC).isoformat(timespec="seconds")]
            )
            handle.flush()
            if status in ("done", "failed"):
                self.finished += 1
                self.failed += status == "failed"
                self.by_writer[writer] = self.by_writer.get(writer, 0) + (status == "done")
            if self.finished % 10 == 0 or time.monotonic() - self.last_print > 10:
                self.last_print = time.monotonic()
                print(  # noqa: T201
                    f"{self.finished}/{len(self.todo)} batches, {self.failed} failed, "
                    f"writers {self.by_writer}, codex blocked: {self.blocked.is_set()}",
                    flush=True,
                )

    def call(self, batch: Batch, writer: str, attempt: int) -> str:
        unit = f"{batch.id}#{attempt}"
        if writer == "claude":
            return llm.claude(
                batch.prompt, CLAUDE_SYSTEM, self.settings.claude_model, self.ledger, unit, schema=batch.schema
            )
        return llm.codex(
            batch.prompt, self.settings.codex_model, self.settings.effort, self.ledger, batch.step, unit, batch.schema
        )

    def work(self, batch: Batch, writer: str) -> bool:
        """True when the batch is finished (done or failed); False when it went back to the queue (blocked)."""
        problem = ""
        for attempt in range(1, self.settings.attempts + 1):
            try:
                text = self.call(batch, writer, attempt)
            except llm.BlockedError as error:
                self.limit_text = str(error)[:300]
                self.jobs.put(batch)
                self.mark(batch, "requeued", writer, str(error))
                if writer == "codex":
                    self.block()
                return False
            except (RuntimeError, OSError) as error:
                problem = str(error)
                continue
            try:
                reply = json.loads(llm.strip_fence(text))
            except json.JSONDecodeError:
                problem = "reply is not JSON"
                continue
            problem = batch.check(reply)
            if not problem or (attempt == self.settings.attempts and problem.startswith("soft:")):
                batch.out.parent.mkdir(parents=True, exist_ok=True)
                tmp = batch.out.with_suffix(".tmp")
                tmp.write_text(
                    json.dumps(
                        {
                            "batch": batch.id,
                            "writer": writer,
                            "meta": batch.meta,
                            "soft_problems": problem,
                            "reply": reply,
                        },
                        ensure_ascii=False,
                    )
                )
                tmp.replace(batch.out)
                self.mark(batch, "done", writer, problem)
                return True
        self.mark(batch, "failed", writer, problem)
        return True

    def block(self) -> None:
        if self.blocked.is_set():
            return
        self.blocked.set()
        print(f"codex blocked: {self.limit_text}; claude workers take over", flush=True)  # noqa: T201
        threading.Thread(target=self.reprobe, daemon=True).start()
        if not self.claude_started:
            self.claude_started = True
            for _ in range(self.settings.claude_workers):
                thread = threading.Thread(target=self.worker, args=("claude",), daemon=True)
                thread.start()
                self.threads.append(thread)

    def reprobe(self) -> None:
        while self.blocked.is_set() and not self.stop.is_set():
            time.sleep(REPROBE_SECONDS)
            try:
                llm.codex(
                    "Reply with the word ok.", self.settings.codex_model, "low", self.ledger, "reprobe", "reprobe"
                )
            except (llm.BlockedError, RuntimeError):
                continue
            self.blocked.clear()
            print("codex is back", flush=True)  # noqa: T201

    def worker(self, writer: str) -> None:
        while not self.stop.is_set():
            if (writer == "codex") == self.blocked.is_set():
                if self.finished >= len(self.todo):
                    return
                time.sleep(2)
                continue
            if not disk_ok():
                print("stopped: /home has under 3 GB free", flush=True)  # noqa: T201
                self.stop.set()
                return
            try:
                batch = self.jobs.get(timeout=2)
            except queue.Empty:
                if self.finished >= len(self.todo):
                    return
                continue
            self.work(batch, writer)

    def run(self) -> dict[str, Any]:
        started = time.monotonic()
        print(  # noqa: T201
            f"{len(self.todo)} batches to write, {self.skipped} already done; status {self.status}",
            flush=True,
        )
        for _ in range(max(1, self.settings.codex_workers)):
            thread = threading.Thread(target=self.worker, args=("codex",), daemon=True)
            thread.start()
            self.threads.append(thread)
        while self.finished < len(self.todo) and not self.stop.is_set():
            time.sleep(1)
        self.stop.set()
        return {
            "batches": len(self.todo),
            "skipped": self.skipped,
            "failed": self.failed,
            "by_writer": self.by_writer,
            "wall_seconds": round(time.monotonic() - started, 1),
            "limit_text": self.limit_text,
            "ok": self.failed == 0 and self.finished >= len(self.todo),
        }


def run(batches: list[Batch], ledger: llm.Ledger, settings: Settings, status: Path) -> dict[str, Any]:
    return Runner(batches, ledger, settings, status).run()

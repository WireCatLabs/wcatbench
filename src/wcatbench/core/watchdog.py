"""Run a long step and stop it when it stops making progress.

Progress is a new line of output or a change under one of the given paths (a run folder, a status CSV). A step with
neither for the idle limit is stopped with its whole process group, and STALLED.md says what it printed last, so a
hung writer or a looping build does not sit unnoticed for hours.
"""

from __future__ import annotations

import collections
import contextlib
import os
import signal
import subprocess  # nosec B404
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

STALLED = 124
GRACE_SECONDS = 30


def newest_change(paths: list[Path]) -> float:
    """The latest modification time under the paths; a missing path counts as no change."""
    newest = 0.0
    for path in paths:
        if not path.exists():
            continue
        newest = max(newest, path.stat().st_mtime)
        if path.is_dir():
            for root, _dirs, files in os.walk(path):
                for name in files:
                    try:
                        newest = max(newest, (Path(root) / name).stat().st_mtime)
                    except OSError:
                        continue
    return newest


def watch(
    argv: list[str],
    idle_seconds: float,
    progress: list[Path],
    report: Path,
    poll_seconds: float = 10.0,
    tail_lines: int = 40,
    max_seconds: float = 0.0,
) -> int:
    """Run argv, echo its output, and stop it after idle_seconds without output or a change under progress, or after
    max_seconds in all (a loop that keeps printing is progress forever). Returns the step's exit code, or STALLED."""
    started = time.time()
    tail: collections.deque[str] = collections.deque(maxlen=tail_lines)
    last = {"output": started}
    with subprocess.Popen(  # noqa: S603  # nosec B603
        argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True
    ) as child:

        def pump() -> None:
            assert child.stdout is not None  # noqa: S101  # nosec B101  # Popen was given PIPE
            for line in child.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                tail.append(line.rstrip("\n"))
                last["output"] = time.time()

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        seen = newest_change(progress)
        last_change = started
        while child.poll() is None:
            time.sleep(poll_seconds)
            changed = newest_change(progress)
            if changed > seen:
                seen, last_change = changed, time.time()
            idle = time.time() - max(last["output"], last_change)
            over = bool(max_seconds) and time.time() - started >= max_seconds
            if idle >= idle_seconds or over:
                stop(child)
                reader.join(timeout=5)
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_text(stalled_text(argv, child.pid, idle, time.time() - started, progress, list(tail)))
                return STALLED
        reader.join(timeout=5)
        return child.returncode


def stop(child: subprocess.Popen[str]) -> None:
    """SIGTERM to the step's own process group, SIGKILL after a grace period. Never by name."""
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(timeout=GRACE_SECONDS)
    # Children that ignore SIGTERM outlive the leader: the group gets SIGKILL either way.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGKILL)
    child.wait()


def stalled_text(argv: list[str], pid: int, idle: float, total: float, progress: list[Path], tail: list[str]) -> str:
    lines = [
        "# Step stopped by the watchdog: no progress, or over its time budget",
        "",
        f"- When: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"- Command: `{' '.join(argv)[:400]}`",
        f"- Process group: {pid}, stopped after {idle:.0f} s without output or a change under the progress paths "
        f"({total:.0f} s in all)",
        f"- Progress paths: {', '.join(str(p) for p in progress) or 'none (output only)'}",
        "",
        "Before a rerun: read the last lines, find the step that hung or looped, and fix or explain it. A rerun skips "
        "what the step already finished.",
        "",
        "## Last output",
        "",
        "```text",
        *tail,
        "```",
        "",
    ]
    return "\n".join(lines)

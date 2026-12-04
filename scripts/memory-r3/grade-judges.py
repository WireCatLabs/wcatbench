"""The owner's judge check for memory-r3: grade 10 answers blind, one key each.

Each item shows the question, the key answer with its source, and one system's answer. It never shows which system
answered or what the judges said. Press Enter if the answer is correct, Esc if it is wrong, Ctrl-C to stop. Every
grade is written to the CSV at once; a restart skips the items already graded.

Run: python3 /home/leemour/.cache/wcat-bench2/tools/grade-judges.py
"""

from __future__ import annotations

import csv
import json
import select
import shutil
import sys
import termios
import textwrap
import tty
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

INPUT = Path("/home/leemour/.cache/wcat-bench2/runs/v3/human-agreement/sheet.jsonl")
OUTPUT = Path("/home/leemour/.cache/wcat-bench2/runs/v3/human-agreement/grades.csv")

ENTER = ("\r", "\n")
ESC = "\x1b"
CTRL_C = "\x03"
FIELDS = ["id", "grade", "time"]


def read_key() -> str:
    """One key press, without Enter. An arrow key also starts with Esc: its other bytes are read and ignored."""
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        key = sys.stdin.read(1)
        if key == ESC:
            while select.select([sys.stdin], [], [], 0.05)[0]:
                sys.stdin.read(1)
                key = ""
        return key or "other"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def load_items(path: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def graded_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(newline="") as handle:
        return {row["id"] for row in csv.DictReader(handle)}


def show(item: dict[str, str], number: int, total: int) -> str:
    width = min(100, shutil.get_terminal_size().columns)

    def block(label: str, text: str) -> str:
        body = "\n".join(textwrap.fill(p, width - 2) for p in str(text).splitlines() if p.strip()) or "(empty)"
        return f"{label}\n{textwrap.indent(body, '  ')}"

    return "\n\n".join(
        [
            f"Item {number} of {total} ({item['id']})",
            block("Question:", item["asked"]),
            block("Key answer:", item["key"]),
            block("Source of the key:", item.get("source") or "(none)"),
            block("Answer to grade:", item["answer"]),
            "Enter = correct    Esc = wrong    Ctrl-C = stop",
        ]
    )


def grade(key: str) -> str | None:
    if key in ENTER:
        return "correct"
    if key == ESC:
        return "wrong"
    return None


def run(
    items_path: Path = INPUT,
    grades_path: Path = OUTPUT,
    key_of: Callable[[], str] = read_key,
    say: Callable[[str], None] = print,
) -> int:
    say(f"Grades are written to {grades_path}")
    items = load_items(items_path)
    done = graded_ids(grades_path)
    new_file = not grades_path.exists()
    with grades_path.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
            handle.flush()
        for number, item in enumerate(items, 1):
            if item["id"] in done:
                continue
            say("\n" + "=" * 40 + "\n" + show(item, number, len(items)))
            while True:
                key = key_of()
                if key == CTRL_C:
                    say(f"Stopped. {len(done)} of {len(items)} graded; run again to go on.")
                    return 1
                chosen = grade(key)
                if chosen:
                    break
                say("Press Enter (correct) or Esc (wrong).")
            writer.writerow({"id": item["id"], "grade": chosen, "time": datetime.now(UTC).isoformat()})
            handle.flush()
            done.add(item["id"])
            say(f"{chosen}. Progress: {len(done)} of {len(items)} graded.")
    say(f"All {len(items)} items graded. Grades: {grades_path}")
    return 0


if __name__ == "__main__":
    sys.exit(run())

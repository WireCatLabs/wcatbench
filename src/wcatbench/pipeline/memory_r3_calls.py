"""memory-r3 call counting on top of round 2's, which stays byte for byte as it was: its file's hash is round 2's
counting hash (memory_r2_provenance.counting_sha), so every v3 difference lives here.

- slk and zm are memory CLIs: wcat-b may run the CLIs its store was built with, read verbs as shipped (lead,
  2026-12-04; kept at the 3.10.24 freeze, which put Slack into `wcat search all`). Their shims log and stop them like
  any memory CLI.
- A read of the row's own guide files by any reader (awk, python3, a shell loop) is orientation, and its output adds
  no pages in the big-output form, as a Hermes skill page does not (Memory Bank audit DEBT-1).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from wcatbench.pipeline.memory_r2_calls import (
    FREE_ORIENTATION,
    GUIDE_ARG,
    HELP_WORDS,
    MEMORY_CLIS,
    READERS,
    RECURSIVE,
    SCRIPT_RUNNERS,
    SHELLS,
    SHIM,
    WORKDIR,
    MemoryView,
    absolute,
    split_top,
    words_of,
    write_executable,
)

# CALLS-1 (coordinator, 2026-12-05): the shim's live stop is a runaway guard at 30 counted calls for every row. The
# dev pilot showed the shim misses reads done by a script on stdin (`python3 - <<PY`): it saw 10 and 4 calls where the
# transcript holds 17 and 11, so a stop at 10 cut only the rows whose calls it sees. The budget of 10 is scored from
# the transcript count (memory_r3_count), the same for every row.
GUARD = 30


def stop_message(stop: int) -> str:
    return f"The memory call limit is reached ({stop}). Answer from what you have already found."


STOP_MESSAGE = stop_message(GUARD)
# qmd and basic-memory joined with the extra rivals (lead, 2026-12-05). Round 2's static parser does not know them; a
# call's count then rests on the shim's execs (Call.memory takes the larger of the two).
R3_MEMORY_CLIS = MEMORY_CLIS | {"slk", "zm", "wcat-slk", "wcat-zm", "qmd", "basic-memory"}
R3_GUIDE_READERS = READERS | SHELLS

# CALLS-1, batch-1 (2026-12-05): bash 5.1+ sends a small heredoc through a pipe, and round 2's shim reads stdin only
# when it is a regular file, so `python3 - <<PY` over raw/ ran free and three sessions passed 30 transcript calls with
# no stop. A script runner whose program comes on stdin reads the pipe whole, classifies it and hands it on.
_R2_STDIN = '''def stdin_text():
    """A heredoc or a redirected file is a regular file: read it in place, so the program still gets all of it."""
    try:
        if stat.S_ISREG(os.fstat(0).st_mode):
            return os.pread(0, 200000, 0).decode(errors="replace")
    except OSError:
        pass
    return ""
'''
_R3_STDIN = '''PIPED = None


def stdin_text():
    """A heredoc or a redirected file is a regular file: read it in place, so the program still gets all of it. A
    program on a pipe (a heredoc under bash 5.1+) is read whole and handed on."""
    global PIPED
    try:
        mode = os.fstat(0).st_mode
        if stat.S_ISREG(mode):
            return os.pread(0, 200000, 0).decode(errors="replace")
        named = [a for a in args if not a.startswith("-")]
        if stat.S_ISFIFO(mode) and (not named or args[:1] == ["-"]) and "-c" not in args and "-m" not in args:
            PIPED = sys.stdin.buffer.read()
            return PIPED[:200000].decode(errors="replace")
    except OSError:
        pass
    return ""
'''
_R2_RUN = "done = subprocess.run([REAL, *args], env=env, capture_output=True)"
_R3_RUN = "done = subprocess.run([REAL, *args], env=env, capture_output=True, input=PIPED)"
if _R2_STDIN.replace("{", "{{").replace("}", "}}") not in SHIM or _R2_RUN not in SHIM:
    raise RuntimeError("round 2's shim changed: memory_r3_calls patches it by its exact text")
R3_SHIM = SHIM.replace(_R2_STDIN.replace("{", "{{").replace("}", "}}"), _R3_STDIN).replace(_R2_RUN, _R3_RUN)


def shim_text(name: str, real: str, stop: int = GUARD) -> str:
    return R3_SHIM.format(
        name=name,
        real=real,
        memory_clis=sorted(R3_MEMORY_CLIS),
        recursive=sorted(RECURSIVE),
        script_runners=sorted(SCRIPT_RUNNERS),
        help_words=sorted(HELP_WORDS),
        hard_stop=stop,
        free=FREE_ORIENTATION,
        guide_readers=sorted(R3_GUIDE_READERS),
        guide_arg=GUIDE_ARG,
        stop=stop_message(stop),
    )


def install_shims(
    folder: Path, cli_bin: str, real: dict[str, str], readers_bin: str = "/usr/bin", stop: int = GUARD
) -> list[str]:
    """Round 2's shim folder with v3's CLI set, guide readers and English stop (memory_r2_calls.install_shims)."""
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    for name in sorted(R3_MEMORY_CLIS):
        write_executable(folder / name, shim_text(name, real.get(name, f"{cli_bin}/{name}"), stop))
        names.append(name)
    for name in sorted(READERS):
        # /usr/bin/awk is a link into /etc/alternatives, which the jail does not mount: point at the program itself.
        default = os.path.realpath(f"{readers_bin}/{name}") if Path(f"{readers_bin}/{name}").exists() else ""
        write_executable(folder / name, shim_text(name, real.get(name, default or f"{readers_bin}/{name}"), stop))
        names.append(name)
    return names


def guide_read(words: list[str], view: MemoryView, cwd: str) -> bool:
    """A read of the row's own instructions only (the files its managed block names), by any reader."""
    if not words or not view.guides or Path(words[0]).name not in R3_GUIDE_READERS:
        return False
    named = [w for w in words[1:] if not w.startswith("-") and not re.fullmatch(GUIDE_ARG, w)]
    return bool(named) and all(absolute(w, cwd) in view.guides for w in named)


def guide_only(command: str, view: MemoryView, cwd: str = WORKDIR) -> bool:
    """Every piece of a terminal call is a guide read: its output is instructions, not the store."""
    pieces = split_top(command)
    return bool(pieces) and all(guide_read(words_of(p), view, cwd) for p in pieces)


def adjusted(per_call: list[dict[str, Any]], view: MemoryView) -> list[dict[str, Any]]:
    """Round 2's per-call counts with a guide-only call moved from memory to orientation. Round 2 reads `awk
    AGENTS.md` as a read inside the memory roots; v3's shim already logs it as orientation, the static count did not."""
    out = []
    for call in per_call:
        command = str(call.get("command") or "")
        if call.get("tool") == "terminal" and view.guides and guide_only(command, view):
            call = {**call, "memory": 0, "orientation": 1, "guide": True}
        out.append(call)
    return out

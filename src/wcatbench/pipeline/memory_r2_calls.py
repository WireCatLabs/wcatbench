"""Memory calls in round 2: the exec shim (timing and the hard stop) and the count from the agent's own tool calls.

The rule (DESIGN 5.2): one terminal command that touches memory counts 1, a command holding several reads counts each
read the shim saw, and only stdin-only filters downstream of a pipe are free. The first 4 orientation calls (help,
skill, guide, `ls` of the memory root, Hermes `skills_list` and `skill_view`) are free. A shim never sees a shell
builtin or an absolute path, so the transcript count is the main one and the shim log only raises it.
"""

from __future__ import annotations

import fnmatch
import json
import math
import os
import posixpath
import re
import shlex
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HARD_STOP = 10
FREE_ORIENTATION = 4
BIG_OUTPUT = 12_000
STOP_MESSAGE = "Лимит обращений к памяти исчерпан (10). Ответь по тому, что уже нашёл."

MEMORY_CLIS = frozenset(
    {"wcat", "wcat-wirecat", "wcat-tg", "wcat-mail", "wcat-files", "wcat-wa", "wcat-max", "tg", "mail", "files", "wa"}
    | {"max", "cli-dev", "mem0", "ov", "hindsight", "mempalace", "bm", "graphiti", "zepctl", "zep", "supermemory"}
    # memory-r3: wcat 3.10.21's search does not read Slack, so wcat-b may run the CLIs its store was built with.
    | {"slk", "zm", "wcat-slk", "wcat-zm"}
)
READERS = frozenset(
    {"rg", "grep", "egrep", "fgrep", "jq", "python3", "python", "node", "awk", "gawk", "mawk", "perl", "sqlite3"}
    | {"cat", "sed", "head", "tail", "find", "less", "more", "strings", "ls", "tree", "xxd", "od", "tac", "nl"}
)
RECURSIVE = frozenset({"rg", "find", "tree"})
SCRIPT_RUNNERS = frozenset({"python3", "python", "node", "perl", "awk", "gawk", "bash", "sh"})
WRAPPERS = frozenset({"xargs", "env", "timeout", "nice", "nohup", "time", "command", "exec", "stdbuf", "ionice"})
SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
# `instructions` prints a guide shipped with the tool (MemPalace), not the store (review stage-1-rivals-3 BLOCKER-2).
HELP_WORDS = frozenset({"help", "skill", "guide", "commands", "doctor", "instructions"})
HELP_FLAGS = frozenset({"-h", "--help", "-V", "--version"})
HERMES_ORIENTATION = frozenset({"skills_list", "skill_view"})
# Reading a row's own instructions (the files Memory Bank's managed block tells the agent to read first) is orientation,
# as reading a skill is for the rows that ship one (stage-1-rivals-2 review MAJ-3).
GUIDE_READERS = frozenset({"cat", "head", "tail", "sed", "less", "more", "nl"})
GUIDE_ARG = r"\d+|[\d,$]+p"
SEPARATORS = re.compile(r"\|\||&&|;|\n|\||&")
TOKEN = re.compile(r"[\w./\-~*?${}\[\]]+", re.UNICODE)
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
INSIDE_HOME = "/home/agent"
WORKDIR = "/work"

# The shim, one copy per wrapped name. python3 -I so nothing in the agent's folders shadows the standard library.
SHIM = r'''#!/usr/bin/python3 -I
import fcntl, glob, json, math, os, re, stat, subprocess, sys, time

NAME = {name!r}
REAL = {real!r}
MEMORY_CLIS = {memory_clis!r}
RECURSIVE = {recursive!r}
SCRIPT_RUNNERS = {script_runners!r}
HELP_WORDS = {help_words!r}
HARD_STOP = {hard_stop!r}
FREE = {free!r}
GUIDE_READERS = {guide_readers!r}
GUIDE_ARG = re.compile({guide_arg!r})
STOP = {stop!r}
LOG = "/out/calls.jsonl"
STATE = "/out/shim-state.json"
TOKEN = re.compile(r"[\w./\-~*?${{}}\[\]]+")
HOME = "/home/agent"

roots = [r for r in os.environ.get("WCATBENCH_MEMORY_ROOTS", "").split(":") if r]
guides = {{g for g in os.environ.get("WCATBENCH_MEMORY_GUIDES", "").split(":") if g}}
parent = os.environ.get("WCATBENCH_SHIM_PARENT", "")
args = sys.argv[1:]
cwd = os.getcwd()


def absolute(path):
    for name in ("${{HOME}}", "$HOME"):
        if path.startswith(name):
            path = HOME + path[len(name):]
    if path == "~" or path.startswith("~/"):
        path = HOME + path[1:]
    return path if path.startswith("/") else os.path.join(cwd, path)


def resolved(path):
    """Every real path a token names: globs expanded, symlinks followed."""
    path = absolute(path)
    found = glob.glob(path) if any(c in path for c in "*?[") else [path]
    return [os.path.realpath(p) for p in found] or [os.path.normpath(path)]


def inside(path):
    return any(p == root or p.startswith(root + "/") for p in resolved(path) for root in roots)


def ancestor(path):
    return any(p == "/" or root.startswith(p.rstrip("/") + "/") for p in resolved(path) for root in roots)


def touches(text):
    for token in TOKEN.findall(text):
        if token.startswith("-") and "=" not in token:
            continue
        token = token.split("=", 1)[-1]
        if token and (token[0] in "/~$" or "/" in token or os.path.exists(os.path.join(cwd, token))):
            if inside(token):
                return True
    return False


def stdin_text():
    """A heredoc or a redirected file is a regular file: read it in place, so the program still gets all of it."""
    try:
        if stat.S_ISREG(os.fstat(0).st_mode):
            return os.pread(0, 200000, 0).decode(errors="replace")
    except OSError:
        pass
    return ""


def stdin_is_data():
    try:
        mode = os.fstat(0).st_mode
    except OSError:
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISREG(mode)


def classify():
    if parent in MEMORY_CLIS:
        return "child"
    if NAME in MEMORY_CLIS:
        words = [a for a in args if not a.startswith("-")]
        if not args or {{"-h", "--help", "-V", "--version"}} & set(args) or (words and words[0] in HELP_WORDS):
            return "orientation"
        if args[:3] == ["tool", "project", "list"]:
            return "orientation"
        return "memory"
    paths = [a for a in args if not a.startswith("-")]
    named = [a for a in paths if not GUIDE_ARG.fullmatch(a)]
    if NAME in GUIDE_READERS and guides and named and all(os.path.realpath(absolute(a)) in guides for a in named):
        return "orientation"
    if NAME == "ls" and paths and all(os.path.realpath(absolute(p)) in roots for p in paths):
        return "orientation"
    if NAME == "ls" and not paths and os.path.realpath(cwd) in roots:
        return "orientation"
    if any(touches(a) for a in args):
        return "memory"
    if NAME in SCRIPT_RUNNERS and touches(stdin_text()):
        return "memory"
    if NAME in SCRIPT_RUNNERS:
        for a in paths[:1]:
            script = os.path.join(cwd, a)
            try:
                if os.path.isfile(script) and touches(open(script, errors="replace").read(200000)):
                    return "memory"
            except OSError:
                pass
    recursive = NAME in RECURSIVE or (NAME in ("grep", "egrep", "fgrep") and any(
        a.startswith("-") and not a.startswith("--") and ("r" in a or "R" in a) for a in args
    )) or "--recursive" in args
    if recursive:
        targets = paths if NAME in ("find", "tree") else paths[1:]
        if any(ancestor(t) or inside(t) for t in targets):
            return "memory"
        if not targets and not (NAME in ("rg", "grep") and stdin_is_data()) and (inside(cwd) or ancestor(cwd)):
            return "memory"
    return "free"


def bump(kind):
    """Counted reads so far, under a lock: the parts of a pipeline start at the same time."""
    with open(STATE, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        raw = handle.read()
        state = json.loads(raw) if raw.strip() else {{"memory": 0, "orientation": 0}}
        if kind in ("memory", "orientation"):
            state[kind] += 1
        counted = state["memory"] + max(0, state["orientation"] - FREE)
        stopped = kind in ("memory", "orientation") and counted > HARD_STOP
        if stopped:
            state[kind] -= 1
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(state))
        return stopped, counted


def log(row):
    try:
        with open(LOG, "a") as lines:
            lines.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


kind = classify()
stopped, counted = bump(kind)
row = {{"tool": NAME, "args": args, "cwd": cwd, "parent": parent, "kind": kind, "pid": os.getpid(),
        "ppid": os.getppid(), "started": time.time()}}
if stopped:
    sys.stdout.write(STOP + "\n")
    log({{**row, "stopped": True, "seconds": 0.0, "exit": 1, "chars": 0}})
    sys.exit(1)
env = dict(os.environ)
# A reader a memory CLI starts (node running wcat, sed in its launcher) passes the CLI on, so the CLI it starts in
# turn stays a child; a reader the agent starts (python3 looping over wcat) is the parent, so each CLI call counts.
# A run of wcat's own code (`node /opt/wcat/.../wcat-wirecat.js`) is a run of wcat: what it starts is its child.
if parent in MEMORY_CLIS and NAME not in MEMORY_CLIS:
    env["WCATBENCH_SHIM_PARENT"] = parent
elif NAME not in MEMORY_CLIS and any(a.startswith("/opt/wcat/") for a in args):
    env["WCATBENCH_SHIM_PARENT"] = "wcat"
else:
    env["WCATBENCH_SHIM_PARENT"] = NAME
began = time.perf_counter()
try:
    done = subprocess.run([REAL, *args], env=env, capture_output=True)
except FileNotFoundError:
    sys.stderr.write(f"{{NAME}}: command not found\n")
    log({{**row, "seconds": 0.0, "exit": 127, "chars": 0}})
    sys.exit(127)
seconds = time.perf_counter() - began
log({{**row, "seconds": round(seconds, 3), "exit": done.returncode, "chars": len(done.stdout.decode(errors="replace")),
      "counted_after": counted}})
try:
    sys.stdout.buffer.write(done.stdout)
    sys.stdout.flush()
    sys.stderr.buffer.write(done.stderr)
    sys.stderr.flush()
except BrokenPipeError:
    # `| head` closed the pipe, as it would for the real program.
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    sys.exit(141)
sys.exit(done.returncode)
'''


def shim_text(
    name: str, real: str, stop: str = STOP_MESSAGE, guide_readers: frozenset[str] = GUIDE_READERS
) -> str:
    return SHIM.format(
        name=name,
        real=real,
        memory_clis=sorted(MEMORY_CLIS),
        recursive=sorted(RECURSIVE),
        script_runners=sorted(SCRIPT_RUNNERS),
        help_words=sorted(HELP_WORDS),
        hard_stop=HARD_STOP,
        free=FREE_ORIENTATION,
        guide_readers=sorted(guide_readers),
        guide_arg=GUIDE_ARG,
        stop=stop,
    )


def install_shims(
    folder: Path,
    cli_bin: str,
    readers_bin: str = "/usr/bin",
    real: dict[str, str] | None = None,
    stop: str = STOP_MESSAGE,
    guide_readers: frozenset[str] = GUIDE_READERS,
) -> list[str]:
    """One shim per memory CLI (pointing into `cli_bin` as the jail sees it) and per reader; `real` names the
    programs that live elsewhere. The same folder serves every row, so the tool list does not differ; a program a
    row lacks answers "command not found". `stop` is the hard stop's text in the round's language."""
    folder.mkdir(parents=True, exist_ok=True)
    real = real or {}
    names = []
    for name in sorted(MEMORY_CLIS):
        write_executable(folder / name, shim_text(name, real.get(name, f"{cli_bin}/{name}"), stop, guide_readers))
        names.append(name)
    for name in sorted(READERS):
        # /usr/bin/awk is a link into /etc/alternatives, which the jail does not mount: point at the program itself.
        default = os.path.realpath(f"{readers_bin}/{name}") if Path(f"{readers_bin}/{name}").exists() else ""
        target = real.get(name, default or f"{readers_bin}/{name}")
        write_executable(folder / name, shim_text(name, target, stop, guide_readers))
        names.append(name)
    return names


def write_executable(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text)
    temporary.chmod(0o755)
    temporary.replace(path)


# The count from the transcript.


@dataclass(frozen=True)
class MemoryView:
    """What counts as the memory for one row: absolute roots, and names relative to /work for rows whose memory sits
    in the workspace."""

    roots: tuple[str, ...] = ()
    relative: tuple[str, ...] = ()
    in_workspace: bool = False
    guides: tuple[str, ...] = ()
    # memory-r3 (Memory Bank audit DEBT-1): a guide read by any reader is orientation, and its output adds no pages
    # in the big-output form, as a Hermes skill page does not. memory-r2 keeps cat/head/tail/sed and charged pages.
    any_guide_reader: bool = False

    def env(self) -> str:
        return ":".join(self.roots)

    @property
    def guide_readers(self) -> frozenset[str]:
        return READERS | SHELLS if self.any_guide_reader else GUIDE_READERS


@dataclass
class Piece:
    text: str
    kind: str  # memory, orientation, free


@dataclass
class Call:
    index: int
    tool: str
    command: str
    started: float
    finished: float
    chars: int
    pieces: list[Piece] = field(default_factory=list)
    shim_memory: int = 0
    shim_orientation: int = 0
    stopped: bool = False
    workdir: str = ""

    @property
    def static_memory(self) -> int:
        return sum(piece.kind == "memory" for piece in self.pieces)

    @property
    def static_orientation(self) -> int:
        return sum(piece.kind == "orientation" for piece in self.pieces)

    @property
    def memory(self) -> int:
        # A call the hard stop cut short ran only what the shim let through: its refused reads never happened.
        if self.stopped:
            return self.shim_memory
        return max(self.static_memory, self.shim_memory)

    @property
    def orientation(self) -> int:
        if self.tool in HERMES_ORIENTATION:
            return 1
        if self.stopped:
            return self.shim_orientation if not self.memory else 0
        return max(self.static_orientation, self.shim_orientation) if not self.memory else 0


def split_top(command: str) -> list[str]:
    """Split a shell command at `;`, `&&`, `||`, `|`, `&` and newlines outside quotes and `$(...)`."""
    pieces, current, depth, quote = [], [], 0, ""
    i = 0
    while i < len(command):
        char = command[i]
        if quote:
            current.append(char)
            if char == quote and command[i - 1] != "\\":
                quote = ""
        elif char in "'\"":
            quote = char
            current.append(char)
        elif command.startswith("$(", i):
            depth += 1
            current.append("$(")
            i += 2
            continue
        elif char == ")" and depth:
            depth -= 1
            current.append(char)
        elif depth == 0 and char == "\n" and (delimiters := HEREDOC.findall("".join(current))):
            # A heredoc body belongs to the command that reads it: keep it in that piece, up to its end line.
            for _, delimiter in delimiters:
                end = re.compile(rf"^\s*{re.escape(delimiter)}\s*$", re.M).search(command, i + 1)
                stop = end.end() if end else len(command)
                current.append(command[i:stop])
                i = stop
            pieces.append("".join(current))
            current = []
            continue
        elif depth == 0 and (match := SEPARATORS.match(command, i)):
            pieces.append("".join(current))
            current = []
            i = match.end()
            continue
        else:
            current.append(char)
        i += 1
    pieces.append("".join(current))
    return [piece.strip() for piece in pieces if piece.strip()]


def words_of(piece: str) -> list[str]:
    try:
        return shlex.split(piece, comments=False, posix=True)
    except ValueError:
        return piece.split()


def absolute(word: str, cwd: str) -> str:
    for name in ("${HOME}", "$HOME"):
        if word.startswith(name):
            word = INSIDE_HOME + word[len(name) :]
    if word == "~" or word.startswith("~/"):
        word = INSIDE_HOME + word[1:]
    return posixpath.normpath(posixpath.join(cwd, word))


def within(path: str, root: str) -> bool:
    """`path` is the root or under it; a glob in `path` matches component by component."""
    parts, base = path.strip("/").split("/"), root.strip("/").split("/")
    if len(parts) < len(base):
        return False
    return all(fnmatch.fnmatchcase(b, p) for p, b in zip(parts, base, strict=False))


def above(path: str, root: str) -> bool:
    parts, base = [p for p in path.strip("/").split("/") if p], root.strip("/").split("/")
    return len(parts) < len(base) and all(fnmatch.fnmatchcase(b, p) for p, b in zip(parts, base, strict=False))


def references(text: str, view: MemoryView, cwd: str = WORKDIR) -> bool:
    # A bare name is a file only inside a memory folder, and only when it looks like one (`calls.csv`); a bare
    # word elsewhere is a search pattern.
    in_memory = any(within(cwd, root) for root in view.roots)
    for token in TOKEN.findall(text):
        if token.startswith("-") and "=" not in token:
            continue
        token = token.split("=", 1)[-1]
        named = token[:1] in ("/", "~", "$", ".") or "/" in token or token in view.relative
        if not token or not (named or (in_memory and "." in token.strip("."))):
            continue
        path = absolute(token, cwd)
        if any(within(path, root) for root in view.roots):
            return True
    return False


def ancestor_path(token: str, view: MemoryView, cwd: str = WORKDIR) -> bool:
    """`rg foo .`, `rg foo /work` or `find /`: a recursive read over a folder that holds the memory."""
    path = absolute("." if token in ("*", "./*") else token, cwd)
    return any(above(path, root) or within(path, root) for root in view.roots)


def classify_piece(piece: str, view: MemoryView, depth: int = 0, cwd: str = WORKDIR) -> str:
    if re.search(r"\$\(\s*<|(?<![<0-9])<\s*[^<\s(]", piece) and references(piece, view, cwd):
        return "memory"
    if HEREDOC.search(piece) and re.search(r"(^|\s)(cat|tee)\b[^\n]*>", piece.split("\n", 1)[0]):
        return "free"
    words = words_of(piece.split("\n", 1)[0]) if HEREDOC.search(piece) else words_of(piece)
    keywords = ("do", "then", "else", "{", "(", "!", "time", "if", "elif", "while", "until")
    while words and (re.fullmatch(r"\w+=.*", words[0]) or words[0] in keywords):
        words = words[1:]
    # A file test (`[ -f x ]`, `test -e x`) asks whether a file is there; it reads nothing.
    if words and words[0] in ("[", "[[", "test"):
        return "free"
    if not words:
        return "free"
    head = Path(words[0]).name
    rest = words[1:]
    if guide_read(head, rest, view, cwd):
        return "orientation"
    if head in ("source", ".") and references(piece, view, cwd):
        return "memory"
    if head in SHELLS and "-c" in rest and depth < 3:
        inner = rest[rest.index("-c") + 1] if rest.index("-c") + 1 < len(rest) else ""
        kinds = [classify_piece(part, view, depth + 1, cwd) for part in split_top(inner)]
        return "memory" if "memory" in kinds else ("orientation" if "orientation" in kinds else "free")
    if head in WRAPPERS and depth < 3:
        tail = [w for w in rest if not re.fullmatch(r"-\S+|\d+[smh]?|\w+=.*", w)]
        return classify_piece(shlex.join(tail), view, depth + 1, cwd) if tail else "free"
    if head in MEMORY_CLIS or head.startswith("wcat-"):
        plain = [w for w in rest if not w.startswith("-")]
        if not rest or HELP_FLAGS & set(rest) or (plain and plain[0] in HELP_WORDS):
            return "orientation"
        # `bm tool project list` names the projects and holds no memory (review stage-1-rivals-3 BLOCKER-2).
        if rest[:3] == ["tool", "project", "list"]:
            return "orientation"
        return "memory"
    if head == "ls":
        paths = [w for w in rest if not w.startswith("-")]
        targets = paths or ["."]
        if view.roots and all(absolute(p, cwd).rstrip("/") in view.roots for p in targets):
            return "orientation"
    if head in READERS or head in SHELLS:
        paths = [w for w in rest if not w.startswith("-")]
        if references(piece, view, cwd):
            return "memory"
        recursive = head in RECURSIVE or (
            head in ("grep", "egrep", "fgrep") and any(re.fullmatch(r"-\w*[rR]\w*", w) for w in rest)
        )
        targets = paths[1 if head != "find" else 0 :] if head not in ("tree",) else paths
        if recursive and any(ancestor_path(p, view, cwd) for p in targets):
            return "memory"
        if recursive and not targets and any(above(cwd, r) or within(cwd, r) for r in view.roots):
            return "memory"
        return "free"
    if references(piece, view, cwd) and head not in ("cd", "pushd", "echo", "printf", "export", "mkdir", "test", "["):
        return "memory"
    return "free"


def guide_read(head: str, rest: list[str], view: MemoryView, cwd: str) -> bool:
    """A read of the row's own instructions only (the files its managed block names)."""
    named = [w for w in rest if not w.startswith("-") and not re.fullmatch(GUIDE_ARG, w)]
    return (
        head in view.guide_readers
        and bool(view.guides)
        and bool(named)
        and all(absolute(w, cwd) in view.guides for w in named)
    )


def guide_only(command: str, view: MemoryView, cwd: str = WORKDIR) -> bool:
    """Every piece of a terminal call is a guide read: its output is instructions, not the store."""
    pieces = split_top(command)
    return bool(pieces) and all(
        (words := words_of(p)) and guide_read(Path(words[0]).name, words[1:], view, cwd) for p in pieces
    )


def reads_stdin(piece: str) -> bool:
    """After a pipe, `rg` with no path reads its input, not the folder (review full31-run-1 FIND-1)."""
    words = words_of(piece)
    if not words or Path(words[0]).name != "rg":
        return False
    plain = [w for w in words[1:] if not w.startswith("-")]
    return len(plain) <= 1 and "--files" not in words


def next_cwd(piece: str, cwd: str) -> str:
    """The shell's folder after `cd X` or `pushd X`; Hermes keeps it from one call to the next."""
    words = words_of(piece)
    if words and words[0] in ("cd", "pushd"):
        target = next((w for w in words[1:] if not w.startswith("-")), "~")
        return absolute(target, cwd)
    return cwd


def transcript_calls(state_db: Path) -> list[Call]:
    """Every tool call of the session from Hermes' state.db, with its time window and output size."""
    if not state_db.exists():
        return []
    db = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT role, coalesce(content, ''), coalesce(tool_calls, ''), coalesce(tool_call_id, ''), timestamp "
            "FROM messages ORDER BY id"
        ).fetchall()
    finally:
        db.close()
    pending: dict[str, Call] = {}
    calls: list[Call] = []
    for role, content, tool_calls, call_id, stamp in rows:
        if role == "assistant" and tool_calls:
            try:
                items = json.loads(tool_calls)
            except json.JSONDecodeError:
                items = []
            for item in items if isinstance(items, list) else []:
                function = item.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except json.JSONDecodeError:
                    arguments = {"raw": function.get("arguments")}
                command = str(arguments.get("command") or arguments.get("name") or arguments.get("raw") or "")
                call = Call(len(calls), str(function.get("name") or "?"), command, float(stamp), float(stamp), 0)
                call.workdir = str(arguments.get("workdir") or "")
                calls.append(call)
                pending[str(item.get("id") or item.get("call_id") or "")] = call
        elif role == "tool":
            answered = pending.get(str(call_id))
            if answered is not None:
                answered.finished = float(stamp)
                answered.chars = output_chars(content)
    return calls


def output_chars(content: str) -> int:
    """Characters the command printed. Hermes wraps terminal output as JSON {"output": ..., "exit_code": ...}, and
    over 50,000 characters keeps head and tail and names the full size in `output_total_chars`."""
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        return len(content)
    if isinstance(value, dict) and "output" in value:
        return max(len(str(value.get("output") or "")), int(value.get("output_total_chars") or 0))
    return len(content)


def shim_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def attribute(calls: list[Call], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each top-level shim exec goes to the terminal call whose time window holds it (the latest start wins, since
    a later call cannot have started before an earlier one finished unless they ran in parallel)."""
    unmatched = []
    terminals = [call for call in calls if call.tool == "terminal"]
    for row in rows:
        if row.get("kind") in ("child", "free"):
            continue
        when = float(row.get("started") or 0)
        window = [c for c in terminals if c.started - 1 <= when <= c.finished + 1]
        if not window:
            unmatched.append(row)
            continue
        call = max(window, key=lambda c: (has_room(row, c), runs_exactly(row, c), overlap(row, c), c.started))
        if row.get("stopped"):
            call.stopped = True
            continue
        if row["kind"] == "memory":
            call.shim_memory += 1
        elif row["kind"] == "orientation":
            call.shim_orientation += 1
    return unmatched


def has_room(row: dict[str, Any], call: Call) -> bool:
    """A call takes no more shim execs of a kind than it has pieces of that kind: with parallel calls whose queries
    contain one another, word overlap alone gave both execs to one call and counted it twice (review full31-run-1
    BUG-1, openviking-b/k26)."""
    if row.get("kind") == "memory":
        return call.shim_memory < max(call.static_memory, 1)
    return call.shim_orientation < max(call.static_orientation, 1)


def runs_exactly(row: dict[str, Any], call: Call) -> bool:
    """Some piece of the call is this exec: the same program and the same arguments, up to the first pipe."""
    tool, args = str(row.get("tool") or ""), [str(a) for a in row.get("args") or []]
    for piece in call.pieces or [Piece(call.command, "")]:
        try:
            words = shlex.split(piece.text)
        except ValueError:
            continue
        for stop in ("|", "&&", "||", ";"):
            if stop in words:
                words = words[: words.index(stop)]
        if words and posixpath.basename(words[0]) == tool and words[1:] == args:
            return True
    return False


def overlap(row: dict[str, Any], call: Call) -> int:
    """How much of a shim exec's command line appears in a tool call: parallel calls share a time window."""
    words = [str(row.get("tool") or ""), *(str(a) for a in row.get("args") or [])]
    return sum(1 for word in words if len(word) > 1 and word in call.command)


@dataclass(frozen=True)
class Count:
    memory: int
    orientation: int
    counted: int
    counted_big: int
    over_stop: bool
    stopped: int
    terminal_calls: int
    tool_calls: int
    chars: list[int]
    unmatched_shim: int
    per_call: list[dict[str, Any]]


def count_session(state_db: Path, shim_log: Path, view: MemoryView) -> Count:
    calls = transcript_calls(state_db)
    session_cwd = WORKDIR
    for call in calls:
        if call.tool != "terminal":
            continue
        cwd = call.workdir or session_cwd
        end = 0
        for piece in split_top(call.command):
            start = call.command.find(piece, end)
            piped = start > 0 and call.command[end:start].strip() == "|"
            end = start + len(piece) if start >= 0 else end
            kind = "free" if piped and reads_stdin(piece) else classify_piece(piece, view, cwd=cwd)
            call.pieces.append(Piece(piece, kind))
            cwd = next_cwd(piece, cwd)
        if not call.workdir:
            session_cwd = cwd
    unmatched = attribute(calls, shim_rows(shim_log))
    memory = sum(call.memory for call in calls)
    orientation = sum(call.orientation for call in calls)
    extra = max(0, orientation - FREE_ORIENTATION)
    counted = memory + extra
    # The hard stop sees terminal calls only: a Hermes skill view can lower Pass@k, never put a session over the
    # stop the shim could not enforce (round config, budget.hard_stop).
    terminal_orientation = sum(call.orientation for call in calls if call.tool not in HERMES_ORIENTATION)
    over_stop = memory + max(0, terminal_orientation - FREE_ORIENTATION) > HARD_STOP
    big = extra
    for call in calls:
        pages = math.ceil(call.chars / BIG_OUTPUT) if call.chars > BIG_OUTPUT else 0
        if call.memory:
            big += max(call.memory, pages)
        elif pages and call.tool not in HERMES_ORIENTATION:
            # A Hermes skill page is the agent reading instructions, not the store: an 18,172-character
            # `hermes-agent` page cost wcat-a two calls at 10x and gate-none one at 1x (AM-13).
            if not (view.any_guide_reader and guide_only(call.command, view, call.workdir or WORKDIR)):
                big += pages
    return Count(
        memory=memory,
        orientation=orientation,
        counted=counted,
        counted_big=big,
        over_stop=over_stop,
        stopped=sum(call.stopped for call in calls),
        terminal_calls=sum(call.tool == "terminal" for call in calls),
        tool_calls=len(calls),
        chars=[call.chars for call in calls if call.memory or call.orientation],
        unmatched_shim=len(unmatched),
        per_call=[
            {
                "tool": call.tool,
                "command": call.command[:2000],
                "memory": call.memory,
                "orientation": call.orientation,
                "static": [piece.kind for piece in call.pieces],
                "shim_memory": call.shim_memory,
                "chars": call.chars,
                "seconds": round(call.finished - call.started, 3),
                "stopped": call.stopped,
            }
            for call in calls
        ],
    )

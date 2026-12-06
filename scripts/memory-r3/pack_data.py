"""Pack the memory-r3 data (corpus v3-rw, its native export and every question set with its keys) for publication.

    uv run python -I scripts/memory-r3/pack_data.py --source DATA --stage DIR --tar FILE [--terms FILE]

1. Copies into DIR the files a rerun needs, in the layout the harness reads (`WCATBENCH_R3_DATA`).
2. Scans every shipped file, Office and PDF text included: the v2/v3 PII rules (`checks.pii.scan_ids`: emails, links
   and phones outside the reserved ranges, card numbers, IBANs, the owner's git and package identifiers), Cyrillic,
   local paths, extra owner terms from `--terms` (one `kind<TAB>term` per line, kept outside git) and gitleaks.
   A hit prints the file and the kind, never the value. Exit 1 on any hit.
3. Writes MD5SUMS and a tar.gz with no owner names, a fixed time and sorted entries, so the same data gives the
   same md5.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess  # nosec B404  # fixed argv
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
README = HERE.parents[1] / "docs" / "datasets" / "memory-r3.md"
MTIME = 1796515200  # 2026-12-06 00:00 UTC
SETS = {
    "questions/dev": ["questions", "key", "keys", "variants"],
    "sealed/heldout-1": ["questions", "key", "keys", "key-latest", "keys-latest", "key-reviewed", "keys-reviewed",
                         "variants"],
    "sealed/heldout-2": ["questions", "key", "keys", "key-latest", "keys-latest", "key-reviewed", "keys-reviewed",
                         "variants"],
    "sealed/heldout-3": ["questions", "key", "keys", "key-latest", "keys-latest", "key-reviewed", "keys-reviewed",
                         "variants"],
    "sealed/unans-1": ["questions", "key", "keys"],
}  # fmt: skip
OFFICE = {".docx", ".pptx", ".xlsx", ".zip"}
CYRILLIC = re.compile(r"[Ѐ-ӿ]")
LOCAL_PATH = re.compile(r"/home/|/Users/|/var/tmp/|\.cache/wcat|[A-Z]:\\\\Users")
TAG = re.compile(r"<[^>]+>")
# Digit runs that look like phone or card numbers but are generated ids: Gmail thread ids, MIME boundaries, mbox
# From lines, all-digit record ids, WhatsApp's "28/04/2025, 19:30:00" stamps and its attachment names
# ("00000123-PHOTO-2025-04-28-19-30-00.jpg"), found on the first scans (2026-12-06).
ID_KEYS = {"id", "thread", "thrid", "gmail_id", "record", "records", "reply_to"}
ID_LINE = re.compile(r"^(?:--=+\d+=*(?:--)?|.*boundary=\"=+\d+=*\"|X-GM-THRID: \d+|From \S+ .*)$", re.MULTILINE)
CHAT_STAMP = re.compile(r"\b\d{2}/\d{2}/\d{2,4},? \d{1,2}:\d{2}(?::\d{2})?\b|\d{4}(?:-\d{2}){5}")


def r3checks() -> Any:
    spec = importlib.util.spec_from_file_location(
        "r3checks", HERE / "checks" / "__init__.py", submodule_search_locations=[str(HERE / "checks")]
    )
    if spec is None or spec.loader is None:
        raise ImportError("r3checks")
    module = importlib.util.module_from_spec(spec)
    sys.modules["r3checks"] = module
    spec.loader.exec_module(module)
    import r3checks.common  # noqa: F401  # puts v2's `checks` on the path
    import r3checks.pii as pii

    return pii


def stage(source: Path, into: Path) -> list[str]:
    if into.exists():
        raise SystemExit(f"{into} exists: give a new folder")
    missing = []
    copies = [("corpus/1x/corpus.jsonl", "corpus/1x/corpus.jsonl"), ("world/roster.json", "world/roster.json")]
    for folder, names in SETS.items():
        for name in names:
            rel = f"{folder}/{name}.json"
            if (source / rel).exists():
                copies.append((rel, rel))
            elif "reviewed" in name:
                missing.append(rel)
    for rel, target in copies:
        (into / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, into / target)
    shutil.copytree(source / "native" / "1x", into / "native" / "1x", copy_function=shutil.copyfile)
    ready = json.loads((source / "READY.json").read_text())
    corpus_md5 = md5(into / "corpus" / "1x" / "corpus.jsonl")
    if corpus_md5 != ready["md5"]["corpus/1x/corpus.jsonl"]:
        raise SystemExit("corpus.jsonl differs from the md5 READY.json froze")
    clean = {k: ready[k] for k in ("written", "sizes", "records", "records_per_kind")}
    clean["what"] = "memory-r3 corpus v3-rw: one person's two years, synthetic, written for the benchmark"
    clean["md5"] = {"corpus/1x/corpus.jsonl": corpus_md5}
    (into / "READY.json").write_text(json.dumps(clean, indent=1) + "\n")
    shutil.copyfile(README, into / "README.md")
    return missing


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()


def units(path: Path) -> list[tuple[str, str]]:
    """(part, text) pairs to scan: JSON string values one by one, Office XML as text, PDF text and info."""
    suffix = path.suffix.lower()
    if suffix in OFFICE:
        return zipped(path.read_bytes(), "")
    if suffix == ".pdf":
        text = run(["pdftotext", "-q", str(path), "-"])
        info = run(["pdfinfo", str(path)])
        return [("text", text), ("info", info)]
    return texts(path.name, path.read_bytes())


def zipped(data: bytes, prefix: str) -> list[tuple[str, str]]:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.namelist():
            body = archive.read(member)
            name = f"{prefix}{member}"
            out.append((f"{name} (name)", member))
            if member.lower().endswith(tuple(OFFICE)):
                out += zipped(body, f"{name}!")
            elif member.lower().endswith(".xml") or member.lower().endswith(".rels"):
                raw = body.decode("utf-8", errors="replace")
                out.append((f"{name} (raw)", raw if LOCAL_PATH.search(raw) else ""))
                out.append((name, TAG.sub(" ", raw)))
            else:
                out += texts(name, body)
    return out


def texts(name: str, body: bytes) -> list[tuple[str, str]]:
    text = body.decode("utf-8", errors="replace")
    if name.endswith(".json"):
        try:
            return [(name, s) for s in strings(json.loads(text))]
        except json.JSONDecodeError:
            return [(name, text)]
    if name.endswith(".jsonl"):
        return [(f"{name}:{i}", s) for i, line in enumerate(text.splitlines(), 1) for s in strings(json.loads(line))]
    if name.endswith(".ics"):
        text = re.sub(r"\r?\n[ \t]", "", text)  # RFC 5545 line folding splits addresses across lines
    return [(name, text)]


def strings(value: Any, key: str = "") -> list[str]:
    if isinstance(value, dict):
        return [str(k) for k in value] + [s for k, v in value.items() for s in strings(v, str(k))]
    if isinstance(value, list):
        return [s for v in value for s in strings(v, key)]
    if value is None or (key in ID_KEYS and re.fullmatch(r"[0-9a-f]+", str(value))):
        return []
    return [str(value)]


def run(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, check=False).stdout  # noqa: S603  # nosec B603


def owner_terms(path: Path | None) -> list[tuple[str, re.Pattern[str]]]:
    terms = [("host", socket.gethostname()), ("user", os.environ.get("USER", ""))]
    if path:
        terms += [tuple(line.split("\t", 1)) for line in path.read_text().splitlines() if "\t" in line]  # type: ignore[misc]
    return [
        (kind, re.compile(rf"(?<![a-z0-9]){re.escape(term.strip().lower())}(?![a-z])"))
        for kind, term in terms
        if len(term.strip()) >= 4
    ]


def scan(root: Path, terms_file: Path | None) -> dict[str, Any]:
    pii = r3checks()
    ids = pii.owner_identifiers(pii.REPO)
    sort_ok = re.compile(pii.config()["PII"]["sort_code_allowed"])
    terms = owner_terms(terms_file)
    # scan_ids sees the text with id lines removed; the owner's git identifiers are also checked on the raw text.
    terms += [("git identifier", re.compile(re.escape(term))) for term in ids["email"] + ids["name"] if term]
    hits: dict[str, int] = {}
    where: list[str] = []
    hosts: dict[str, int] = {}
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.name not in {"README.md", "MD5SUMS"})
    for path in files:
        rel = str(path.relative_to(root))
        for part, text in units(path):
            if not text:
                continue
            plain = ID_LINE.sub(" ", text) if path.suffix == ".mbox" else text
            found = pii.scan_ids(CHAT_STAMP.sub(" ", plain), ids, sort_ok)
            low = text.lower()
            found += [f"owner term ({kind})" for kind, pattern in terms if pattern.search(low)]
            if CYRILLIC.search(text):
                found.append("Cyrillic")
            if LOCAL_PATH.search(text):
                found.append("local path")
            for match in pii.URL.finditer(text):
                host = (match.group(1) or match.group(2) or "").lower().rstrip(".,)")
                if not pii.RESERVED.search(host):
                    owner = any(pattern.search(host) for _, pattern in terms) or any(
                        e and e in host for e in ids["email"] + ids["name"]
                    )
                    label = "owner-related host" if owner else host
                    hosts[label] = hosts.get(label, 0) + 1
            for kind in found:
                hits[kind] = hits.get(kind, 0) + 1
                if len(where) < 200:
                    where.append(f"{rel} [{part}]: {kind}")
    leaks = subprocess.run(  # noqa: S603  # nosec B603
        ["gitleaks", "dir", str(root), "--no-banner", "--redact", "--max-archive-depth", "3"],  # noqa: S607
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if leaks.returncode != 0:
        hits["gitleaks"] = 1
        where.append("gitleaks reported findings (values redacted)")
    return {
        "files": len(files),
        "owner identifiers checked": {k: len(v) for k, v in ids.items()} | {"extra terms": len(terms)},
        "hits": hits,
        "real-domain hosts": hosts,
        "where": where,
    }


def sums(root: Path) -> None:
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != "MD5SUMS")
    lines = [f"{md5(p)}  {p.relative_to(root)}" for p in files]
    (root / "MD5SUMS").write_text("\n".join(lines) + "\n")


def pack(root: Path, out: Path, top: str) -> None:
    def info(path: Path) -> tarfile.TarInfo:
        entry = tarfile.TarInfo(f"{top}/{path.relative_to(root)}" if path != root else top)
        entry.mtime, entry.uid, entry.gid, entry.uname, entry.gname = MTIME, 0, 0, "", ""
        if path.is_dir():
            entry.type, entry.mode = tarfile.DIRTYPE, 0o755
        else:
            entry.size, entry.mode = path.stat().st_size, 0o644
        return entry

    with (
        out.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for path in [root, *sorted(root.rglob("*"))]:
            entry = info(path)
            if path.is_file():
                with path.open("rb") as body:
                    tar.addfile(entry, body)
            else:
                tar.addfile(entry)


def main() -> int:
    parser = argparse.ArgumentParser(prog="pack_data")
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--tar", type=Path, required=True)
    parser.add_argument("--terms", type=Path)
    parser.add_argument("--allow-host", action="append", default=[], help="a real-domain host ruled harmless")
    args = parser.parse_args()
    missing = stage(args.source, args.stage)
    report = scan(args.stage, args.terms)
    allowed = set(args.allow_host)
    report["missing reviewed keys"] = missing
    blocked = {k: v for k, v in report["hits"].items() if not (k == "url on a real domain" and allowed)}
    if allowed:
        report["unallowed hosts"] = sorted(h for h in report["real-domain hosts"] if h not in allowed)
        if report["unallowed hosts"]:
            blocked["url on a real domain"] = len(report["unallowed hosts"])
    print(json.dumps(report, indent=1))
    if blocked or missing:
        print(f"NOT PACKED: {sorted(blocked) or 'missing reviewed keys'}")
        return 1
    sums(args.stage)
    pack(args.stage, args.tar, args.tar.name.removesuffix(".tar.gz"))
    digest = hashlib.sha256(args.tar.read_bytes()).hexdigest()
    args.tar.with_name(args.tar.name + ".sha256").write_text(f"{digest}  {args.tar.name}\n")
    print(json.dumps({"tar": str(args.tar), "bytes": args.tar.stat().st_size, "sha256": digest, "md5": md5(args.tar)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

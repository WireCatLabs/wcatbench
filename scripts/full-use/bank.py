"""The curated Memory Bank at 1x against the template it was curated into: files added and edited, and how many of the
live rule sources keep a person next to their date (the same line, or the same Markdown section). Both curations of
r4 are counted: the first (its prompt did not ask for the ADR fields) and the one the tables use.
Writes tables-r4/bank.json."""

import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path

from wcatbench.datasets.company_round import content
from wcatbench.pipeline import memory_bank

ROOT = Path(os.environ["WCATBENCH_FULL_USE_ROOT"])
STORE = ROOT / "stores-r4/1x/memory-bank"
OUT = ROOT / "tables-r4" / "bank.json"
TEMPLATE_PARTS = ("flows/templates", "dna/")


def authors(source: dict) -> set[str]:
    if "messages" in source:
        return {m[0] for m in source["messages"]}
    if "cues" in source:
        return {c[0] for c in source["cues"]}
    return {source["author"]}


def first_date(source: dict) -> str:
    stamp = re.compile(r"\d{4}-\d\d-\d\dT")
    stamps = [next(x for x in m if isinstance(x, str) and stamp.match(x)) for m in source.get("messages", [])]
    return sorted(stamps or [source["at"]])[0][:10]


def stems(key: str) -> tuple[str, str]:
    """First name and surname less their last letter, so Russian case endings still match. Лапин and Лаптев differ."""
    first, last = content.PEOPLE[key][0].split()
    return first[:-1], last[:-1]


def sections(bank: Path) -> list[list[str]]:
    out = []
    for path in sorted(bank.rglob("*.md")):
        if any(part in str(path.relative_to(bank)) for part in TEMPLATE_PARTS):
            continue
        block: list[str] = []
        for line in [*path.read_text().splitlines(), "# end"]:
            if re.match(r"#{1,6} ", line) and block:
                out.append(block)
                block = []
            block.append(line)
    return out


def people_near_dates(bank: Path) -> dict:
    live = [s for s in content.SOURCES if not s.get("deleted") and not s.get("revoked")]
    blocks = sections(bank)
    on_line, in_section, missing = 0, 0, []
    for source in live:
        date, people = first_date(source), [stem for key in authors(source) for stem in stems(key)]
        lines = [line for block in blocks for line in block if date in line]
        near = [block for block in blocks if any(date in line for line in block)]
        on_line += any(any(p in line for p in people) for line in lines)
        hit = any(any(p in "\n".join(block) for p in people) for block in near)
        in_section += hit
        if not hit:
            missing.append(source["id"])
    return {
        "live_sources": len(live),
        "person_on_date_line": on_line,
        "person_in_date_section": in_section,
        "missing": missing,
    }


def against_template(bank: Path) -> dict:
    with tempfile.TemporaryDirectory() as scratch:
        memory_bank.install(Path(scratch))
        template = Path(scratch) / "memory-bank"
        before = {p.relative_to(template): p.read_bytes() for p in template.rglob("*.md")}
    after = {p.relative_to(bank): p.read_bytes() for p in bank.rglob("*.md")}
    added = sorted(str(p) for p in after.keys() - before.keys())
    edited = sorted(str(p) for p in after.keys() & before.keys() if after[p] != before[p])
    return {
        "template_files": len(before),
        "bank_files": len(after),
        "added": len(added),
        "added_by_folder": dict(Counter(p.split("/")[0] for p in added)),
        "edited": edited,
        "removed": len(before.keys() - after.keys()),
    }


rows = {
    name: {**against_template(STORE / folder / "memory-bank"), **people_near_dates(STORE / folder / "memory-bank")}
    for name, folder in (("r4", "curated"), ("r4-first", "curated.r4-first"))
}
OUT.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
print(json.dumps(rows, indent=1, ensure_ascii=False))

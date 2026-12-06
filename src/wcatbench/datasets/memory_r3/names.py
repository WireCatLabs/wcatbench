"""The English name pool (design §8, PII-1): first names from US SSA baby-name files and UK ONS baby names, surnames
from the US Census 2010 surname list and the ONS top 500 surnames of England and Wales. The raw files are untrusted
downloads: they are read as data only (zip, CSV, xlsx XML, HTML table cells), never executed. `names.json` is what the
world plan draws from and what the PII check reads.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import re
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree  # nosec B405  # expat >= 2.4 refuses entity expansion attacks

LISTS = Path("/home/leemour/.cache/wcat-bench2/data/v3-lists")
RAW = LISTS / "raw"
NAMES = LISTS / "names.json"

SOURCES = {
    "ssa": {
        "url": "https://www.ssa.gov/oact/babynames/names.zip",
        "fetched_from": "https://web.archive.org/web/2025id_/https://www.ssa.gov/oact/babynames/names.zip",
        "note": "ssa.gov answered 403 to scripted downloads on 2026-12-04; the Wayback Machine copy was used",
        "licence": "US government work, public domain (17 U.S.C. 105)",
        "file": "ssa/names.zip",
    },
    "ons": {
        "url": "https://www.ons.gov.uk/peoplepopulationandcommunity/birthsdeathsandmarriages/livebirths/datasets/"
        "babynamesinenglandandwalesfrom1996",
        "licence": "Open Government Licence v3.0",
        "attribution": "Contains public sector information licensed under the Open Government Licence v3.0 (ONS).",
        "file": "ons/babynames1996to2025.xlsx",
    },
    "census2010": {
        "url": "https://www2.census.gov/topics/genealogy/2010surnames/names.zip",
        "licence": "US government work, public domain (17 U.S.C. 105)",
        "file": "census2010/names.zip",
    },
    "uk_surnames": {
        "url": "https://one-name.org/modern-british-surnames/statistics/top-surnames/england-wales/top-500-names/",
        "origin": "ONS, NHS Central Register 1991 to May 2000 (England, Wales, Isle of Man), as the page states",
        "licence": "no licence stated on the page; used only as a list of common surnames, not redistributed",
        "file": "uk-surnames/top-500-names.html",
    },
}

# Adults in the persona's world were born 1955-1995; ONS covers the children and young adults (born 1996-2025).
SSA_YEARS = range(1955, 1996)
SSA_FLOOR = 8000
ONS_FLOOR = 300
SURNAME_FLOOR = 8000
IRISH_O = {
    "OBRIEN": "O'Brien",
    "OCONNOR": "O'Connor",
    "ONEILL": "O'Neill",
    "ODONNELL": "O'Donnell",
    "OCONNELL": "O'Connell",
    "OROURKE": "O'Rourke",
    "OHARA": "O'Hara",
    "OSULLIVAN": "O'Sullivan",
    "OKEEFE": "O'Keefe",
    "OLEARY": "O'Leary",
    "ONEAL": "O'Neal",
    "OMALLEY": "O'Malley",
    "ODONNEL": "O'Donnel",
    "OSHEA": "O'Shea",
    "ODONOVAN": "O'Donovan",
    "OCALLAGHAN": "O'Callaghan",
    "OHAIR": "O'Hair",
}


def title(name: str) -> str | None:
    """Census and SSA spellings in proper case; Mac names are dropped because MACK and MACKENZIE do not follow one
    rule."""
    upper = name.upper()
    if upper in IRISH_O:
        return IRISH_O[upper]
    if upper.startswith("MC") and len(upper) > 3:
        return "Mc" + upper[2:].capitalize()
    if upper.startswith("MAC") and len(upper) > 4:
        return None
    if not re.fullmatch(r"[A-Z]+(-[A-Z]+)?", upper):
        return None
    return "-".join(part.capitalize() for part in upper.split("-"))


def ssa_first(path: Path) -> dict[str, Counter[str]]:
    counts: dict[str, Counter[str]] = {"F": Counter(), "M": Counter()}
    with zipfile.ZipFile(path) as archive:
        for member in archive.namelist():
            found = re.fullmatch(r"yob(\d{4})\.txt", member)
            if not found or int(found.group(1)) not in SSA_YEARS:
                continue
            for row in csv.reader(io.StringIO(archive.read(member).decode("ascii", "replace"))):
                if len(row) == 3 and row[1] in counts and row[2].isdigit():
                    counts[row[1]][row[0]] += int(row[2])
    return counts


def xlsx_rows(path: Path, sheet: str) -> list[list[str]]:
    """Cell values of one sheet, read from the xlsx XML without a spreadsheet library."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    with zipfile.ZipFile(path) as archive:
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))  # noqa: S314  # nosec B314
            for item in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in item.iter(f"{{{ns['m']}}}t")))
        book = ElementTree.fromstring(archive.read("xl/workbook.xml"))  # noqa: S314  # nosec B314
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))  # noqa: S314  # nosec B314
        targets = {r.get("Id"): r.get("Target") for r in rels}
        rid = next(s.get(rel_ns) for s in book.iter(f"{{{ns['m']}}}sheet") if s.get("name") == sheet)
        target = str(targets[rid]).lstrip("/")
        target = target if target.startswith("xl/") else f"xl/{target}"
        root = ElementTree.fromstring(archive.read(target))  # noqa: S314  # nosec B314
    rows = []
    for row in root.iter(f"{{{ns['m']}}}row"):
        cells: list[str] = []
        for cell in row.findall("m:c", ns):
            col = re.match(r"[A-Z]+", cell.get("r", "A"))
            index = 0
            for char in col.group(0) if col else "A":
                index = index * 26 + ord(char) - 64
            while len(cells) < index - 1:
                cells.append("")
            value = cell.find("m:v", ns)
            inline = cell.find("m:is", ns)
            text = value.text if value is not None and value.text else ""
            if cell.get("t") == "s" and text:
                text = shared[int(text)]
            elif inline is not None:
                text = "".join(t.text or "" for t in inline.iter(f"{{{ns['m']}}}t"))
            cells.append(text)
        rows.append(cells)
    return rows


def ons_first(path: Path) -> dict[str, Counter[str]]:
    """Two tables, one per sex (named in each table's title row): a name column, then rank and count per year.
    Counts are summed over years."""
    counts: dict[str, Counter[str]] = {"M": Counter(), "F": Counter()}
    for sheet in ("Table_1", "Table_2"):
        rows = xlsx_rows(path, sheet)
        sex = "F" if "girls" in rows[0][0].lower() else "M"
        header_at = next(i for i, r in enumerate(rows) if r and r[0].strip().lower() == "name")
        header = [h.strip().lower() for h in rows[header_at]]
        count_cols = [i for i, h in enumerate(header) if "count" in h]
        for row in rows[header_at + 1 :]:
            if not row or not row[0].strip():
                continue
            total = 0
            for i in count_cols:
                cell = row[i] if i < len(row) else ""
                total += int(float(cell)) if re.fullmatch(r"\d+(\.0+)?", cell.strip()) else 0
            counts[sex][row[0].strip()] += total
    return counts


def census_surnames(path: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    with zipfile.ZipFile(path) as archive:
        text = archive.read("Names_2010Census.csv").decode("ascii", "replace")
    for row in csv.DictReader(io.StringIO(text)):
        if row["name"] == "ALL OTHER NAMES" or not row["count"].isdigit():
            continue
        counts[row["name"]] = int(row["count"])
    return counts


def uk_surnames(path: Path) -> list[str]:
    """Surnames in rank order from the page's table rows (rank cell, then an upper-case surname cell)."""
    text = path.read_text(encoding="utf-8", errors="replace")
    rows = re.findall(r"<td>\s*(\d+)\s*</td>\s*<td>\s*([^<]*?)\s*</td>", text)
    out = []
    for _, cell in sorted(rows, key=lambda r: int(r[0])):
        proper = title(re.sub("['\N{RIGHT SINGLE QUOTATION MARK}]", "", html.unescape(cell)))
        if proper and proper not in out:
            out.append(proper)
    return out


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(raw: Path = RAW, out: Path = NAMES) -> dict[str, Any]:
    ssa = ssa_first(raw / SOURCES["ssa"]["file"])
    ons = ons_first(raw / SOURCES["ons"]["file"])
    first: dict[str, list[dict[str, Any]]] = {"female": [], "male": []}
    for sex, label in (("F", "female"), ("M", "male")):
        merged: dict[str, dict[str, Any]] = {}
        for name, count in ssa[sex].items():
            proper = title(name)
            if proper and count >= SSA_FLOOR:
                merged.setdefault(proper, {"name": proper, "us": 0, "uk": 0, "cohort": []})["us"] = count
        for name, count in ons[sex].items():
            proper = title(name)
            if proper and count >= ONS_FLOOR:
                merged.setdefault(proper, {"name": proper, "us": 0, "uk": 0, "cohort": []})["uk"] = count
        for entry in merged.values():
            entry["cohort"] = [c for c, ok in (("adult", entry["us"] > 0), ("young", entry["uk"] > 0)) if ok]
        first[label] = sorted(merged.values(), key=lambda e: -(e["us"] + e["uk"] * 10))
    surnames = []
    for name, count in census_surnames(raw / SOURCES["census2010"]["file"]).most_common():
        proper = title(name)
        if proper and count >= SURNAME_FLOOR:
            surnames.append({"name": proper, "count": count})
    british = uk_surnames(raw / SOURCES["uk_surnames"]["file"])
    built = datetime.now(UTC).isoformat(timespec="seconds")
    sources = [
        {
            "id": key,
            **{k: v for k, v in meta.items() if k != "file"},
            "sha256": sha256(raw / meta["file"]),
            "downloaded": "2026-12-04",
        }
        for key, meta in SOURCES.items()
    ]
    pool = {
        "version": "v3-names-1",
        "built": built,
        "sources": sources,
        "rules": {
            "ssa_years": [SSA_YEARS.start, SSA_YEARS.stop - 1],
            "ssa_floor": SSA_FLOOR,
            "ons_years": [1996, 2025],
            "ons_floor": ONS_FLOOR,
            "surname_floor": SURNAME_FLOOR,
            "dropped": "Mac* surnames (no single case rule, also in the UK list), names with characters other than A-Z "
            "and one hyphen",
        },
        "first": sorted({e["name"] for entries in first.values() for e in entries}),
        "last": list(dict.fromkeys([*(s["name"] for s in surnames), *british])),
        "first_by_sex": first,
        "surnames": surnames,
        "surnames_uk": british,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(pool, indent=2) + "\n")
    return pool


def load(path: Path = NAMES) -> dict[str, Any]:
    return dict(json.loads(path.read_text()))

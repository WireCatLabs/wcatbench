"""The name pool built from the four downloads (names.build): year range and count floors, sex split, cohorts, the
surname case rules, and the xlsx reader's shared, inline and skipped cells."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from wcatbench.datasets.memory_r3 import names

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def zipped(path: Path, members: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    path.write_bytes(buffer.getvalue())


def sheet(rows: list[list[str]], shared: list[str]) -> str:
    """Strings go to the shared table, except a cell written as `inline:<text>`; an empty cell is left out, so the
    reader has to place the next one by its reference."""
    out = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if value == "":
                continue
            if value.startswith("inline:"):
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{value[7:]}</t></is></c>')
            elif value.replace(".", "").isdigit():
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                shared.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    return f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(out)}</sheetData></worksheet>'


def ons_xlsx(path: Path) -> None:
    shared: list[str] = []
    boys = sheet(
        [
            ["Table 1: boys' names"],
            ["Name", "2020 Rank", "2020 Count", "2021 Rank", "2021 Count"],
            ["OLIVER", "1", "200", "1", "150.0"],
            ["inline:Noah", "2", "100", "", "50"],
            ["Rare", "9", "10", "9", "x"],
        ],
        shared,
    )
    girls = sheet([["Table 2: girls' names"], ["Name", "2020 Count"], ["AMELIA", "400"], ["", ""]], shared)
    strings = "".join(f"<si><t>{s}</t></si>" for s in shared)
    zipped(
        path,
        {
            "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
            '<sheet name="Table_1" r:id="rId1"/><sheet name="Table_2" r:id="rId2"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            'relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/></Relationships>',
            "xl/worksheets/sheet1.xml": boys,
            "xl/worksheets/sheet2.xml": girls,
            "xl/sharedStrings.xml": f'<sst xmlns="{MAIN}">{strings}</sst>',
        },
    )


def raw_lists(raw: Path) -> None:
    zipped(
        raw / "ssa/names.zip",
        {
            "yob1960.txt": "MARY,F,6000\nJOHN,M,9000\nRARE,F,5\nbad row\n",
            "yob1990.txt": "MARY,F,3000\nOLIVER,M,8000\n",
            "yob2000.txt": "JAYDEN,M,90000\n",
            "readme.txt": "not a year file",
        },
    )
    ons_xlsx(raw / "ons/babynames1996to2025.xlsx")
    zipped(
        raw / "census2010/names.zip",
        {
            "Names_2010Census.csv": "name,rank,count\nSMITH,1,9000\nOBRIEN,2,8500\nMCDONALD,3,8200\n"
            "MACKENZIE,4,8100\nO'HARA-X,5,8050\nRARE,6,10\nALL OTHER NAMES,0,99999\nODD,7,(S)\n"
        },
    )
    page = raw / "uk-surnames/top-500-names.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "<table><tr><td>2</td><td>JONES</td></tr><tr><td>1</td><td>SMITH</td></tr>"
        "<tr><td>3</td><td>O&#8217;NEILL</td></tr><tr><td>4</td><td>SMITH</td></tr>"
        "<tr><td>5</td><td>MACDONALD</td></tr></table>"
    )


def test_pool_keeps_the_birth_years_floors_and_case_rules(tmp_path: Path) -> None:
    raw, out = tmp_path / "raw", tmp_path / "names.json"
    raw_lists(raw)

    pool = names.build(raw, out)

    assert json.loads(out.read_text()) == pool
    female = {e["name"]: e for e in pool["first_by_sex"]["female"]}
    male = {e["name"]: e for e in pool["first_by_sex"]["male"]}
    # SSA counts sum over 1955-1995 only (Jayden is 2000) and need 8000; ONS counts sum over years and need 300.
    assert female == {
        "Mary": {"name": "Mary", "us": 9000, "uk": 0, "cohort": ["adult"]},
        "Amelia": {"name": "Amelia", "us": 0, "uk": 400, "cohort": ["young"]},
    }
    assert male["Oliver"] == {"name": "Oliver", "us": 8000, "uk": 350, "cohort": ["adult", "young"]}
    assert set(male) == {"Oliver", "John"}
    assert [e["name"] for e in pool["first_by_sex"]["male"]] == ["Oliver", "John"]
    assert pool["first"] == ["Amelia", "John", "Mary", "Oliver"]
    # Census: Irish O' and Mc spellings fixed, Mac and other characters dropped, the floor and the total row skipped.
    assert [s["name"] for s in pool["surnames"]] == ["Smith", "O'Brien", "McDonald"]
    assert pool["surnames_uk"] == ["Smith", "Jones", "O'Neill"]
    assert pool["last"] == ["Smith", "O'Brien", "McDonald", "Jones", "O'Neill"]
    assert [s["id"] for s in pool["sources"]] == ["ssa", "ons", "census2010", "uk_surnames"]
    assert all(len(s["sha256"]) == 64 and "file" not in s for s in pool["sources"])
    assert names.load(out) == pool


def test_xlsx_reader_places_cells_by_reference(tmp_path: Path) -> None:
    path = tmp_path / "book.xlsx"
    ons_xlsx(path)

    rows = names.xlsx_rows(path, "Table_1")

    assert rows[1] == ["Name", "2020 Rank", "2020 Count", "2021 Rank", "2021 Count"]
    assert rows[3] == ["Noah", "2", "100", "", "50"]

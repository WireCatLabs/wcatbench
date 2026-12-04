"""Render a writer's Markdown into the office formats people keep: .docx, .xlsx, text-layer .pdf and .pptx.

Each renderer keeps every word of the source (headings, paragraphs, list items, table cells), so I1 can compare the
text a store extracts with the source. Created and modified times are the record's time, as the file's mtime is.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

INLINE = [
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"),
    (re.compile(r"(\*\*|__)(.+?)\1"), r"\2"),
    (re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)"), r"\1"),
    (re.compile(r"`([^`]+)`"), r"\1"),
]
RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
OFFICE_PDF = "Microsoft Word for Microsoft 365"
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def plain(text: str) -> str:
    for pattern, repl in INLINE:
        text = pattern.sub(repl, text)
    return text


@dataclass
class Block:
    kind: str  # h, p, li, table
    text: str = ""
    level: int = 0
    rows: list[list[str]] | None = None


def blocks(markdown: str) -> list[Block]:
    out: list[Block] = []
    lines = markdown.splitlines()
    i = 0
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(Block("p", plain(" ".join(s.strip() for s in para))))
            para.clear()

    while i < len(lines):
        line = lines[i]
        if not line.strip() or re.fullmatch(r"\s*(-{3,}|\*{3,})\s*", line):
            flush()
        elif line.lstrip().startswith("#"):
            flush()
            level = len(line.lstrip()) - len(line.lstrip().lstrip("#"))
            out.append(Block("h", plain(line.strip().lstrip("#").strip()), level=min(level, 4)))
        elif line.strip().startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                if not RULE.match(lines[i]):
                    rows.append([plain(c.strip()) for c in lines[i].strip().strip("|").split("|")])
                i += 1
            width = max(len(r) for r in rows)
            out.append(Block("table", rows=[r + [""] * (width - len(r)) for r in rows]))
            continue
        elif BULLET.match(line):
            flush()
            out.append(Block("li", plain(BULLET.sub("", line).strip())))
        else:
            para.append(line)
        i += 1
    flush()
    return out


def title_of(markdown: str, fallback: str) -> str:
    for block in blocks(markdown):
        if block.kind == "h":
            return block.text
    return fallback


def docx(markdown: str, title: str, author: str, when: datetime) -> bytes:
    from docx import Document

    document = Document()
    props = document.core_properties
    props.title, props.author, props.last_modified_by, props.comments = title, author, author, ""
    props.created = props.modified = when.replace(tzinfo=None)
    for block in blocks(markdown):
        if block.kind == "h":
            document.add_heading(block.text, level=block.level)
        elif block.kind == "li":
            document.add_paragraph(block.text, style="List Bullet")
        elif block.kind == "table" and block.rows:
            width = len(block.rows[0])
            table = document.add_table(rows=0, cols=width)
            table.style = "Table Grid"
            # Row by row: table.cell(r, c) rescans the whole table per call, which hangs on the large appendices.
            for row in block.rows:
                cells = table.add_row().cells
                for c, cell in enumerate(row[:width]):
                    cells[c].text = cell
        else:
            document.add_paragraph(block.text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def number(cell: str) -> Any:
    """A cell that reads as a number is stored as one, as a person typing it into a sheet gets."""
    raw = cell.strip()
    return int(raw) if re.fullmatch(r"-?[1-9]\d{0,14}|0", raw) else cell


def xlsx(markdown: str, title: str, author: str, when: datetime) -> bytes:
    """Written with XlsxWriter, which lays the package out as Excel does. openpyxl's absolute relationship targets
    (`/xl/worksheets/sheet1.xml`) are valid OPC, but files-cli 0.6.6's xlsx reader refuses them (observed
    2026-12-04), and a real person's sheets come from Excel or Google Sheets."""
    import xlsxwriter

    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True, "strings_to_numbers": False})
    book.set_properties({"title": title, "author": author, "created": when.replace(tzinfo=None)})
    sheets: list[tuple[str, list[list[Any]]]] = [("Sheet1", [])]
    pending: list[str] = []
    used = False
    for block in blocks(markdown):
        if block.kind != "table":
            pending.append(block.text)
            continue
        if used:
            name = re.sub(r"[\[\]:*?/\\]", "", (pending[-1] if pending else "Sheet"))[:28] or "Sheet"
            while name in {n for n, _ in sheets}:
                name = f"{name[:26]}_{len(sheets)}"
            sheets.append((name, []))
        rows = sheets[-1][1]
        rows += [[text] for text in pending] + ([[]] if pending else [])
        pending = []
        rows += [[number(c) for c in row] for row in block.rows or []]
        used = True
    if pending:
        if used:
            sheets.append(("Notes", []))
        sheets[-1][1].extend([text] for text in pending)
    for name, rows in sheets:
        sheet = book.add_worksheet(name)
        for r, row in enumerate(rows):
            sheet.write_row(r, 0, row)
    book.close()
    return buffer.getvalue()


def pdf(markdown: str, title: str, author: str, when: datetime) -> bytes:
    from reportlab import rl_config
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    rl_config.invariant = 1
    styles = getSampleStyleSheet()
    story: list[Any] = []

    def esc(text: str) -> str:
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    for block in blocks(markdown):
        if block.kind == "h":
            story.append(Paragraph(esc(block.text), styles[f"Heading{min(block.level, 3)}"]))
        elif block.kind == "li":
            story.append(ListFlowable([ListItem(Paragraph(esc(block.text), styles["BodyText"]))], bulletType="bullet"))
        elif block.kind == "table" and block.rows:
            cells = [[Paragraph(esc(c), styles["BodyText"]) for c in row] for row in block.rows]
            table = Table(cells, repeatRows=1)
            table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey)]))
            story += [table, Spacer(1, 8)]
        else:
            story.append(Paragraph(esc(block.text), styles["BodyText"]))
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, title=title, author=author, subject="", creator=OFFICE_PDF, producer=OFFICE_PDF
    )
    offset = when.utcoffset() or timedelta(0)
    minutes = int(offset.total_seconds() // 60)
    stamp = f"D:{when:%Y%m%d%H%M%S}{'+' if minutes >= 0 else '-'}{abs(minutes) // 60:02d}'{abs(minutes) % 60:02d}'"

    def dated(canvas: Any, _doc: Any) -> None:
        canvas.setDateFormatter(lambda *_: stamp)

    document.build(story or [Paragraph(" ", styles["BodyText"])], onFirstPage=dated, onLaterPages=dated)
    return buffer.getvalue()


def pptx(markdown: str, title: str, author: str, when: datetime) -> bytes:
    """A slide per heading; the blocks under it are its body, a table its own shape."""
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    props = deck.core_properties
    props.title, props.author, props.last_modified_by, props.comments = title, author, author, ""
    props.created = props.modified = when.replace(tzinfo=None)
    slides: list[tuple[str, list[Block]]] = []
    for block in blocks(markdown):
        if block.kind == "h" or not slides:
            slides.append((block.text if block.kind == "h" else title, [] if block.kind == "h" else [block]))
        else:
            slides[-1][1].append(block)
    for heading, body in slides:
        slide = deck.slides.add_slide(deck.slide_layouts[5 if any(b.kind == "table" for b in body) else 1])
        slide.shapes.title.text = heading
        texts = [b.text for b in body if b.kind != "table"]
        tables = [b for b in body if b.kind == "table" and b.rows]
        if len(slide.placeholders) > 1 and texts:
            slide.placeholders[1].text_frame.text = "\n".join(texts)
        elif texts:
            box = slide.shapes.add_textbox(Inches(0.5), Inches(1.4), Inches(9), Inches(1))
            box.text_frame.text = "\n".join(texts)
        for n, table in enumerate(tables):
            rows = table.rows or []
            shape = slide.shapes.add_table(
                len(rows), len(rows[0]), Inches(0.5), Inches(2.5 + n), Inches(9), Inches(0.3 * len(rows))
            )
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    shape.table.cell(r, c).text = cell
    buffer = io.BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


RENDERERS = {"docx": docx, "xlsx": xlsx, "pdf": pdf, "pptx": pptx}


def words_of(text: str) -> list[str]:
    """The text's words, without Markdown or table syntax: what I1 compares on both sides."""
    return re.findall(r"[^\W_]+", text.lower())

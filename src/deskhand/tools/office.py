"""Create and edit real Office files.

The model writes plain Markdown, rows and bullet points. This module supplies the design, so output
looks finished without asking a small model to reason about fonts or coordinates.
"""

import re
import shutil
from copy import copy
from typing import Annotated, Literal

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pptx import Presentation
from pptx.dml.color import RGBColor as PColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR
from pptx.util import Emu, Inches
from pptx.util import Pt as PPt
from pydantic import BaseModel, Field

from ..registry import Context, ToolError, tool
from .files import find_file, launch, new_file

INK, ACCENT, TINT = "1B2A41", "1F5FA8", "EEF3F9"
FONT = "Arial"  # present on every Mac and PC, so files look the same for whoever receives them
OPEN = Annotated[bool, Field(description="Open the file when finished")]

# ------------------------------------------------------------------ Word


def _runs(par, text: str) -> None:
    for part in re.split(r"(\*\*.+?\*\*|(?<!\*)\*[^*\s][^*]*\*(?!\*))", text):
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            par.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            par.add_run(part[1:-1]).italic = True
        elif part:
            par.add_run(part)


def _shade(cell, color: str) -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), color)
    cell._tc.get_or_add_tcPr().append(shd)


def _word_table(doc, lines: list[str]) -> None:
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in lines]
    rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c) for c in r)]
    if not rows:
        return
    table = doc.add_table(rows=len(rows), cols=max(map(len, rows)))
    margins = OxmlElement("w:tblCellMar")
    for side, width in (("top", 80), ("left", 120), ("bottom", 80), ("right", 120)):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:w"), str(width))
        edge.set(qn("w:type"), "dxa")
        margins.append(edge)
    props = table._tbl.tblPr
    look = props.find(qn("w:tblLook"))  # Word requires this element order
    props.append(margins) if look is None else look.addprevious(margins)
    for i, row in enumerate(rows):
        for j, text in enumerate(row):
            cell = table.cell(i, j)
            par = cell.paragraphs[0]
            par.paragraph_format.space_after = Pt(0)
            _runs(par, text)
            body = [r[j] for r in rows[1:] if j < len(r) and r[j]]
            if body and all(re.fullmatch(r"[$€£]?-?[\d,.]+%?", v) for v in body):
                par.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            if i == 0:
                _shade(cell, ACCENT)
                for run in par.runs:
                    run.bold, run.font.color.rgb = True, RGBColor(255, 255, 255)
            elif i % 2 == 0:
                _shade(cell, TINT)
    doc.add_paragraph()


def write_markdown(doc, markdown: str, title: str = "") -> None:
    table: list[str] = []
    for raw in [*markdown.replace("\\n", "\n").splitlines(), ""]:
        line = raw.strip()
        if line.startswith("|"):
            table.append(line)
            continue
        if table:
            _word_table(doc, table)
            table = []
        if not line or re.fullmatch(r"[-*_]{3,}", line):
            continue
        if m := re.match(r"(#{1,4})\s+(.*)", line):
            text = m[2].strip("* ")
            if text.lower() != title.lower():  # models often repeat the title as the first heading
                doc.add_heading(text, level=min(len(m[1]), 3))
        elif m := re.match(r"[-*•]\s+(.*)", line):
            _runs(doc.add_paragraph(style="List Bullet"), m[1])
        elif m := re.match(r"\d+[.)]\s+(.*)", line):
            _runs(doc.add_paragraph(style="List Number"), m[1])
        elif line.startswith(">"):
            _runs(doc.add_paragraph(style="Intense Quote"), line.lstrip("> "))
        else:
            _runs(doc.add_paragraph(), line)


@tool(effect="create", toolset="office",
      keywords="word docx write letter report essay memo proposal resume cv minutes contract draft document")
def create_word_document(
    title: str,
    content: Annotated[str, Field(description="The full document in Markdown: ## headings, - bullets, "
                                              "1. numbered lists, **bold**, | tables |")],
    open_when_done: OPEN = True,
):
    """Write a formatted Microsoft Word document (.docx) and save it."""
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = FONT, Pt(10.5)
    normal.paragraph_format.space_after, normal.paragraph_format.line_spacing = Pt(8), 1.15
    for name in ("List Bullet", "List Number"):
        doc.styles[name].paragraph_format.space_after = Pt(3)
    for name, size, color in (("Title", 24, INK), ("Heading 1", 16, ACCENT), ("Heading 2", 13, ACCENT),
                              ("Heading 3", 11, INK)):
        style = doc.styles[name]
        style.font.name, style.font.size, style.font.color.rgb = FONT, Pt(size), RGBColor.from_string(color)
        style.paragraph_format.space_before, style.paragraph_format.space_after = Pt(14), Pt(5)
        fonts = style.element.get_or_add_rPr().find(qn("w:rFonts"))
        for attr in ("w:asciiTheme", "w:hAnsiTheme"):  # theme fonts would win over the name set above
            if fonts is not None and fonts.get(qn(attr)):
                del fonts.attrib[qn(attr)]
    doc.add_heading(title, level=0).alignment = WD_ALIGN_PARAGRAPH.LEFT
    doc.core_properties.title, doc.core_properties.author = title, ""
    write_markdown(doc, content, title)
    path = new_file(title, ".docx")
    doc.save(path)
    if open_when_done:
        launch(path)
    return {"status": "created", "path": str(path), "words": len(content.split())}


# ------------------------------------------------------------------ Excel

# An allow-list. Functions such as WEBSERVICE or HYPERLINK could send cell contents to a website.
SAFE_FUNCTIONS = set("""SUM AVERAGE MIN MAX COUNT COUNTA COUNTIF COUNTIFS SUMIF SUMIFS AVERAGEIF IF IFERROR AND OR NOT
ROUND ROUNDUP ROUNDDOWN ABS MEDIAN STDEV RANK PRODUCT SUMPRODUCT VLOOKUP XLOOKUP INDEX MATCH TODAY DATE YEAR MONTH
DAY EOMONTH DATEDIF CONCAT TEXT LEFT RIGHT MID LEN TRIM UPPER LOWER PMT FV PV NPV IRR POWER SQRT MOD INT LARGE
SMALL""".split())
Cell = float | str | None


def clean_cell(value: Cell):
    if not isinstance(value, str):
        return int(value) if isinstance(value, float) and value.is_integer() else value
    text = value.strip()
    if text.startswith("="):
        used = set(re.findall(r"([A-Za-z_.][\w.]*)\s*\(", text))
        bad = sorted(f for f in used if f.upper() not in SAFE_FUNCTIONS)
        if bad or re.search(r"[|\[\]]|://", text):
            raise ToolError(f"formula not allowed: {text[:60]}")
        return text
    if m := re.fullmatch(r"([$€£]?)(-?\d{1,3}(?:,\d{3})+|-?\d+)(\.\d+)?(%?)", text):
        if re.fullmatch(r"0\d+", m[2]) or len(m[2]) > 15:  # phone numbers, IDs, postcodes
            return text
        number = float(m[2].replace(",", "") + (m[3] or ""))
        return number / 100 if m[4] else int(number) if number.is_integer() else number
    return text


def _format_for(header: str, samples: list) -> str | None:
    if not any(isinstance(v, (int, float)) for v in samples):
        return None
    h = header.lower()
    if "%" in h or "percent" in h:
        return "0.0%" if all(abs(v) <= 1.5 for v in samples if isinstance(v, (int, float))) else "0.0"
    if re.search(r"year|\bid\b|qty|quantity|count|units|number", h):
        return "0"
    if re.search(r"price|cost|amount|total|revenue|sales|budget|spent|profit|salary|expense|[$€£]", h):
        return "#,##0.00"
    return "#,##0.##" if any(isinstance(v, float) for v in samples) else "#,##0"


def _style_table(ws, headers: list[str], first: int, last: int) -> None:
    edge = Side(style="thin", color="D5DDE8")
    for c, header in enumerate(headers, 1):
        cell = ws.cell(first, c)
        cell.font, cell.fill = Font(FONT, 11, bold=True, color="FFFFFF"), PatternFill("solid", fgColor=ACCENT)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        values = [ws.cell(r, c).value for r in range(first + 1, last + 1)]
        fmt = _format_for(header, values)
        for r in range(first + 1, last + 1):
            body = ws.cell(r, c)
            body.border, body.font = Border(bottom=edge), Font(FONT, 11)
            if fmt:
                body.number_format = fmt
        width = max([len(header) + 4, *(len(str(v)) + 2 for v in values if not str(v).startswith("="))])
        ws.column_dimensions[get_column_letter(c)].width = min(max(width, 11), 48)
    ws.row_dimensions[first].height = 22


@tool(effect="create", toolset="office",
      keywords="excel xlsx spreadsheet workbook budget table tracker chart graph rows columns invoice expenses sheet")
def create_spreadsheet(
    title: str,
    headers: Annotated[list[str], Field(min_length=1, max_length=40)],
    rows: Annotated[list[list[Cell]], Field(description="One list per row, in header order. Formulas like '=B2*C2' "
                                                        "are allowed; data starts in row 2", max_length=2000)],
    total_row: Annotated[bool, Field(description="Add a row that sums the numeric columns")] = False,
    chart: Annotated[Literal["none", "bar", "line", "pie"],
                     Field(description="Chart the numeric columns against the first column")] = "none",
    open_when_done: OPEN = True,
):
    """Create a formatted Microsoft Excel workbook (.xlsx), with optional totals and a chart."""
    wide = next((i for i, r in enumerate(rows, 1) if len(r) > len(headers)), None)
    if wide:
        raise ToolError(f"row {wide} has more values than there are headers ({len(headers)})")
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", "", title)[:31] or "Sheet1"
    ws.append(headers)
    for row in rows:
        ws.append([clean_cell(v) for v in row])
    last = len(rows) + 1
    _style_table(ws, headers, 1, last)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last}"

    def numeric(c):
        vals = [ws.cell(r, c).value for r in range(2, last + 1)]
        vals = [v for v in vals if v not in (None, "")]
        return bool(vals) and all(isinstance(v, (int, float)) or str(v).startswith("=") for v in vals)

    cols = [c for c in range(1, len(headers) + 1) if numeric(c)]
    if total_row and rows:
        ws.cell(last + 1, 1, "Total").font = Font(FONT, 11, bold=True)
        for c in cols:
            if c == 1 or re.search(r"price|rate|%|percent|year|\bid\b|average", headers[c - 1].lower()):
                continue  # adding up unit prices or years is meaningless
            letter = get_column_letter(c)
            cell = ws.cell(last + 1, c, f"=SUM({letter}2:{letter}{last})")
            cell.font, cell.number_format = Font(FONT, 11, bold=True), ws.cell(last, c).number_format
            cell.border = Border(top=Side(style="medium", color=INK))
    series = [c for c in cols if c > 1]
    if chart != "none" and rows:
        if not series:
            raise ToolError("a chart needs at least one numeric column after the first column")
        shape = {"bar": BarChart, "line": LineChart, "pie": PieChart}[chart]()
        shape.title, shape.height, shape.width = title, 9, 17
        for c in series[:1] if chart == "pie" else series[:6]:
            shape.add_data(Reference(ws, min_col=c, min_row=1, max_row=last), titles_from_data=True)
        shape.set_categories(Reference(ws, min_col=1, min_row=2, max_row=last))
        if chart != "pie":
            shape.x_axis.delete = shape.y_axis.delete = False
            if len(series) == 1:
                shape.legend = None
                shape.series[0].graphicalProperties.solidFill = ACCENT
                shape.series[0].graphicalProperties.line.solidFill = ACCENT
        ws.add_chart(shape, f"{get_column_letter(len(headers) + 2)}2")
    path = new_file(title, ".xlsx")
    wb.save(path)
    if open_when_done:
        launch(path)
    return {"status": "created", "path": str(path), "rows": len(rows), "columns": headers, "chart": chart}


def _locate(ws, text: str) -> str:
    """Tell the model where a label is, so it can retry with the right cell."""
    for row in ws.iter_rows(max_row=5000):
        if any(text.strip().lower() in str(c.value or "").lower() for c in row):
            cells = [f"{c.coordinate} ({ws.cell(1, c.column).value}) = {c.value}" for c in row if c.value is not None]
            return "That row is: " + ", ".join(cells[:12])
    return "Use references like 'B2'."


def _preview_update(args: dict, ctx: Context) -> str:
    path = find_file(args.get("path", ""), {".xlsx"}, writable=True)
    lines = [f"Change {path.name} (a backup copy is kept)"]
    lines += [f"Add row: {', '.join(map(str, r))}" for r in (args.get("append_rows") or [])[:12]]
    lines += [f"Set {k} to {v}" for k, v in list((args.get("set_cells") or {}).items())[:12]]
    return "\n".join(lines)


@tool(effect="act", toolset="office", preview=_preview_update,
      keywords="excel spreadsheet add row edit change update cell append existing workbook")
def update_spreadsheet(
    path: Annotated[str, Field(description="Name of an .xlsx file in the workspace")],
    append_rows: Annotated[list[list[Cell]] | None, Field(description="Rows to add at the end")] = None,
    set_cells: Annotated[dict[str, Cell] | None, Field(description="Cells to change, e.g. {\"B2\": 1200}")] = None,
    sheet: str | None = None,
):
    """Add rows to, or change cells in, an existing Excel workbook."""
    target = find_file(path, {".xlsx"}, writable=True)
    if not append_rows and not set_cells:
        raise ToolError("give append_rows or set_cells")
    wb = load_workbook(target)
    if len(wb.sheetnames) == 1:
        sheet = None  # only one choice, so a wrong name does no harm
    if sheet and sheet not in wb.sheetnames:
        raise ToolError(f"no sheet '{sheet}', sheets are {wb.sheetnames}")
    ws = wb[sheet] if sheet else wb.active
    for ref, value in (set_cells or {}).items():
        if not re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,6}", ref):
            raise ToolError(f"'{ref}' is not a cell reference. {_locate(ws, ref)}")
        ws[ref.upper()] = clean_cell(value)
    for row in append_rows or []:
        last = ws.max_row
        total = str(ws.cell(last, 1).value or "").strip().lower() == "total"
        if total:  # keep the totals row at the bottom, covering the new row
            ws.insert_rows(last)
        at = last if total else last + 1
        for c, value in enumerate(row, 1):
            cell = ws.cell(at, c, clean_cell(value))
            if at > 2:
                above = ws.cell(at - 1, c)
                cell.number_format, cell.border, cell.font = above.number_format, copy(above.border), copy(above.font)
        if total:
            for c in range(1, ws.max_column + 1):
                cell = ws.cell(at + 1, c)
                if m := re.fullmatch(r"=SUM\(([A-Z]+)2:\1\d+\)", str(cell.value or "")):
                    cell.value = f"=SUM({m[1]}2:{m[1]}{at})"
    backups = target.parent / ".backups"
    backups.mkdir(exist_ok=True)
    shutil.copy2(target, backups / target.name)
    wb.save(target)
    return {"status": "updated", "path": str(target), "rows_added": len(append_rows or []),
            "cells_changed": len(set_cells or {})}


# ------------------------------------------------------------------ PowerPoint


class Slide(BaseModel):
    title: str
    bullets: list[str] = Field(description="3 to 5 short points")
    notes: str | None = Field(None, description="What the presenter says")


def _place(shape, x, y, w, h):
    shape.left, shape.top, shape.width, shape.height = (Inches(v) for v in (x, y, w, h))


def _set_text(par, text: str, size: int, color: str, bold=False) -> None:
    for part in re.split(r"(\*\*.+?\*\*)", text):
        if not part:
            continue
        strong = part.startswith("**") and len(part) > 4
        run = par.add_run()
        run.text = part[2:-2] if strong else part
        run.font.size, run.font.bold = PPt(size), bold or strong
        run.font.name, run.font.color.rgb = FONT, PColor.from_string(color)


@tool(effect="create", toolset="office",
      keywords="powerpoint pptx slides slide deck presentation pitch talk keynote slideshow")
def create_presentation(
    title: str,
    slides: Annotated[list[Slide], Field(min_length=1, max_length=30)],
    subtitle: str | None = None,
    open_when_done: OPEN = True,
):
    """Create a designed Microsoft PowerPoint deck (.pptx). A title slide is added automatically."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.background.fill.solid()
    cover.background.fill.fore_color.rgb = PColor.from_string(INK)
    head, sub = cover.shapes.title, cover.placeholders[1]
    _place(head, 0.9, 2.2, 11.5, 2.1)
    _place(sub, 0.9, 4.5, 11.5, 1)
    head.text_frame.vertical_anchor, head.text_frame.word_wrap = MSO_ANCHOR.BOTTOM, True
    _set_text(head.text_frame.paragraphs[0], title, 48 if len(title) < 45 else 38, "FFFFFF", True)
    if subtitle:
        _set_text(sub.text_frame.paragraphs[0], subtitle, 22, "B9CBE3")
    else:
        sub._element.getparent().remove(sub._element)
    for shape in cover.placeholders:
        for par in shape.text_frame.paragraphs:
            par.alignment = 1
    for number, item in enumerate(slides, 1):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(0), Emu(0), Inches(0.28), prs.slide_height)
        bar.fill.solid()
        bar.fill.fore_color.rgb = PColor.from_string(ACCENT)
        bar.line.fill.background()
        head, body = slide.shapes.title, slide.placeholders[1]
        _place(head, 0.9, 0.55, 11.5, 1.1)
        _place(body, 0.9, 1.95, 11.5, 4.7)
        head.text_frame.word_wrap, head.text_frame.vertical_anchor = True, MSO_ANCHOR.MIDDLE
        _set_text(head.text_frame.paragraphs[0], item.title, 34 if len(item.title) < 50 else 27, INK, True)
        head.text_frame.paragraphs[0].alignment = 1
        chars = sum(map(len, item.bullets))
        size = 24 if len(item.bullets) <= 5 and chars < 420 else 20 if chars < 750 else 16
        for i, bullet in enumerate(item.bullets):
            par = body.text_frame.paragraphs[0] if i == 0 else body.text_frame.add_paragraph()
            _set_text(par, re.sub(r"^[-*•]\s+", "", bullet), size, "2F3B4C")
            par.space_after = PPt(14)
        box = slide.shapes.add_textbox(Inches(12.1), Inches(6.85), Inches(0.8), Inches(0.4))
        box.text_frame.paragraphs[0].alignment = 3
        _set_text(box.text_frame.paragraphs[0], str(number + 1), 12, "6B7A90")
        if item.notes:
            slide.notes_slide.notes_text_frame.text = item.notes
    path = new_file(title, ".pptx")
    prs.save(path)
    if open_when_done:
        launch(path)
    return {"status": "created", "path": str(path), "slides": len(slides) + 1}

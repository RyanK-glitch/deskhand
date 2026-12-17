"""Read documents, and answer questions about spreadsheets with SQL."""

import csv
import re
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

from docx import Document
from docx.table import Table
from openpyxl import load_workbook
from pptx import Presentation
from pydantic import Field
from pypdf import PdfReader

from ..registry import ToolError, tool
from .files import find_file

PAGE = 6000  # characters per read; fits comfortably in the model's context


def _docx(path: Path) -> str:
    out = []
    for block in Document(path).iter_inner_content():
        if isinstance(block, Table):
            out += [" | ".join(c.text.strip() for c in row.cells) for row in block.rows]
        elif block.text.strip():
            level = re.match(r"Heading (\d)", block.style.name or "")
            out.append(("#" * int(level[1]) + " " if level else "") + block.text)
    return "\n".join(out)


def _pptx(path: Path) -> str:
    out = []
    for i, slide in enumerate(Presentation(path).slides, 1):
        out.append(f"## Slide {i}")
        out += [s.text_frame.text for s in slide.shapes if s.has_text_frame and s.text_frame.text.strip()]
        if slide.has_notes_slide:
            out.append("Notes: " + slide.notes_slide.notes_text_frame.text)
    return "\n".join(out)


def _tables(path: Path) -> dict[str, list[list]]:
    if path.suffix.lower() == ".csv":
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            return {"data": [row for _, row in zip(range(200_000), csv.reader(f), strict=False)]}
    wb = load_workbook(path, data_only=True, read_only=True)
    tables = {ws.title: [list(r) for _, r in zip(range(200_000), ws.iter_rows(values_only=True), strict=False)]
              for ws in wb.worksheets}
    wb.close()
    return tables


def extract_text(path: Path) -> str:
    kind = path.suffix.lower()
    if kind == ".docx":
        return _docx(path)
    if kind == ".pptx":
        return _pptx(path)
    if kind == ".pdf":
        return "\n\n".join((p.extract_text() or "") for p in PdfReader(path).pages[:300])
    if kind in (".xlsx", ".csv"):
        return "\n".join(f"## {name}\n" + "\n".join(
            " | ".join("" if v is None else str(v) for v in row) for row in rows) for name, rows in _tables(path).items())
    return path.read_text(encoding="utf-8", errors="replace")


@tool(toolset="documents", private=True, untrusted=True,
      keywords="read summarize summarise summary open contents what does it say pdf word docx pptx slides report file")
def read_document(path: Annotated[str, Field(description="File name or path")],
                  page: Annotated[int, Field(description="Next part of a long document", ge=1)] = 1):
    """Read the text of a Word, Excel, PowerPoint, PDF, CSV or text file."""
    target = find_file(path)
    try:
        text = extract_text(target)
    except Exception as e:  # damaged or password-protected files fail in many library-specific ways
        raise ToolError(f"could not read {target.name}: {type(e).__name__}") from None
    if not text.strip():
        raise ToolError(f"{target.name} has no readable text. It may be a scan.")
    pages = -(-len(text) // PAGE)
    if page > pages:
        raise ToolError(f"{target.name} has only {pages} page(s)")
    return {"file": target.name, "page": page, "pages": pages, "text": text[(page - 1) * PAGE : page * PAGE]}


def _identifier(name, i: int, taken: set[str]) -> str:
    base = re.sub(r"\W+", "_", str(name or "").strip().lower()).strip("_") or f"col{i}"
    base = f"_{base}" if base[0].isdigit() else base
    out, n = base, 2
    while out in taken:
        out, n = f"{base}_{n}", n + 1
    taken.add(out)
    return out


def _value(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()[:10] if not isinstance(v, datetime) or v.time() == datetime.min.time() else v.isoformat()
    if isinstance(v, str):
        text = v.strip()
        plain = re.sub(r"[$€£,]", "", text)
        if re.fullmatch(r"-?(0|[1-9]\d*)(\.\d+)?", plain):
            return float(plain) if "." in plain else int(plain)
        return text
    return v


def load_sql(path: Path) -> tuple[sqlite3.Connection, dict[str, list[str]]]:
    conn, schema, names = sqlite3.connect(":memory:"), {}, set()
    for sheet, rows in _tables(path).items():
        rows = [r for r in rows if any(v not in (None, "") for v in r)]
        if not rows:
            continue
        table, taken = _identifier(sheet, 1, names), set()
        cols = [_identifier(h, i, taken) for i, h in enumerate(rows[0], 1)]
        conn.execute(f'CREATE TABLE "{table}" ({", ".join(chr(34) + c + chr(34) for c in cols)})')
        body = [[_value(v) for v in (list(r) + [None] * len(cols))[: len(cols)]] for r in rows[1:]]
        body = [r for r in body if str(r[0] or "").strip().lower() != "total"]  # would be counted twice
        conn.executemany(f'INSERT INTO "{table}" VALUES ({",".join("?" * len(cols))})', body)
        schema[table] = cols
    if not schema:
        raise ToolError(f"{path.name} is empty")
    return conn, schema


@tool(toolset="documents", private=True, untrusted=True,
      keywords="excel csv spreadsheet data analyze analyse total average highest lowest top sum group by filter how many "
               "which compare sales expenses")
def query_spreadsheet(
    path: Annotated[str, Field(description="An .xlsx or .csv file name or path")],
    sql: Annotated[str | None, Field(description="SQLite SELECT to run. Leave out to see the tables and columns")] = None,
):
    """Answer questions about spreadsheet data with SQL. Each sheet is a table."""
    target = find_file(path, {".xlsx", ".csv"})
    conn, schema = load_sql(target)
    tables = {t: {"columns": c, "rows": conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]}
              for t, c in schema.items()}
    if not sql:
        first = next(iter(schema))
        return {"file": target.name, "tables": tables,
                "sample": [list(r) for r in conn.execute(f'SELECT * FROM "{first}" LIMIT 3')]}
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
    conn.set_authorizer(lambda action, a, b, *_: sqlite3.SQLITE_OK if action in allowed
                        and b != "load_extension" else sqlite3.SQLITE_DENY)
    deadline = time.monotonic() + 5
    conn.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchmany(51)
    except sqlite3.Error as e:
        raise ToolError(f"SQL error: {e}. Tables: { {t: c for t, c in schema.items()} }") from None
    return {"file": target.name, "columns": [d[0] for d in cur.description], "rows": [list(r) for r in rows[:50]],
            "more_rows": len(rows) > 50}

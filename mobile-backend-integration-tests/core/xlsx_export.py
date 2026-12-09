"""Minimal .xlsx writer built on the standard library.

The dashboard has no spreadsheet dependency, so this writes the few parts an Excel file needs:
one or more sheets, a bold frozen header row, an auto filter, sensible column widths and text or
number cells. Values that are not text or numbers (lists, dicts) are written as JSON text so no
detail is lost.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Any, Dict, Iterable, List

MAX_CELL_CHARS = 32767
MAX_SHEET_NAME = 31
MAX_COLUMN_WIDTH = 60
MIN_COLUMN_WIDTH = 8
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def column_letter(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _clean(text: str) -> str:
    return _ILLEGAL_XML.sub("", text)[:MAX_CELL_CHARS]


def _escape(text: str) -> str:
    return _clean(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _as_text(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf")


def sheet_name(raw: Any, used: Iterable[str] = ()) -> str:
    """Excel sheet names: 1-31 characters, none of []:*?/\\, unique ignoring case."""
    name = _BAD_SHEET_CHARS.sub(" ", str(raw or "")).strip().strip("'") or "Sheet"
    name = name[:MAX_SHEET_NAME]
    taken = {item.lower() for item in used}
    candidate, counter = name, 2
    while candidate.lower() in taken:
        suffix = f" ({counter})"
        candidate = name[: MAX_SHEET_NAME - len(suffix)] + suffix
        counter += 1
    return candidate


def _cell(ref: str, value: Any, style: int = 0) -> str:
    if value is None or value == "":
        return ""
    s = f' s="{style}"' if style else ""
    if _is_number(value):
        return f'<c r="{ref}"{s}><v>{value!r}</v></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{_escape(_as_text(value))}</t></is></c>'


def _widths(columns: List[str], rows: List[List[Any]]) -> List[int]:
    widths = []
    for index, title in enumerate(columns):
        longest = len(str(title))
        for row in rows[:200]:
            if index < len(row) and row[index] is not None:
                text = _as_text(row[index])
                longest = max(longest, max((len(part) for part in text.split("\n")), default=0))
        widths.append(max(MIN_COLUMN_WIDTH, min(MAX_COLUMN_WIDTH, longest + 2)))
    return widths


def _sheet_xml(columns: List[str], rows: List[List[Any]]) -> str:
    width = max(len(columns), 1)
    last_col = column_letter(width - 1)
    cols = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(_widths(columns, rows))
    )
    body = []
    header_cells = "".join(_cell(f"{column_letter(i)}1", title, style=1) for i, title in enumerate(columns))
    body.append(f'<row r="1">{header_cells}</row>')
    for r_index, row in enumerate(rows, start=2):
        cells = "".join(_cell(f"{column_letter(c)}{r_index}", value) for c, value in enumerate(row[:width]))
        body.append(f'<row r="{r_index}">{cells}</row>')
    last_row = len(rows) + 1
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_col}{last_row}"/>'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{cols}</cols>"
        f"<sheetData>{''.join(body)}</sheetData>"
        f'<autoFilter ref="A1:{last_col}{last_row}"/>'
        "</worksheet>"
    )


_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts>'
    '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/><bgColor indexed="64"/></patternFill></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1">'
    '<alignment vertical="center"/></xf></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>"
)


def normalize_sheets(sheets: Any) -> List[Dict[str, Any]]:
    """Validate the sheet payload. Each sheet is {name, columns: [text], rows: [[value, ...]]}."""
    if not isinstance(sheets, list) or not sheets:
        raise ValueError("Send at least one sheet to export.")
    out: List[Dict[str, Any]] = []
    for raw in sheets:
        if not isinstance(raw, dict):
            raise ValueError("Each sheet must be an object with a name, columns and rows.")
        columns = raw.get("columns")
        rows = raw.get("rows", [])
        if not isinstance(columns, list) or not columns:
            raise ValueError("Each sheet needs a list of column titles.")
        if not isinstance(rows, list):
            raise ValueError("Sheet rows must be a list.")
        clean_rows = [list(row) if isinstance(row, (list, tuple)) else [row] for row in rows]
        out.append(
            {
                "name": sheet_name(raw.get("name"), [item["name"] for item in out]),
                "columns": [str(title) for title in columns],
                "rows": clean_rows,
            }
        )
    return out


def build_xlsx(sheets: Any) -> bytes:
    """Return the bytes of an .xlsx workbook for the given sheets."""
    items = normalize_sheets(sheets)
    count = len(items)
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, count + 1)
        )
        + "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
        + "".join(f'<sheet name="{_escape(item["name"])}" sheetId="{i}" r:id="rId{i}"/>' for i, item in enumerate(items, start=1))
        + "</sheets></workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, count + 1)
        )
        + f'<Relationship Id="rId{count + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", _STYLES)
        for i, item in enumerate(items, start=1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(item["columns"], item["rows"]))
    return buffer.getvalue()


def safe_filename(raw: Any, default: str = "export.xlsx") -> str:
    """A download name with no path characters and an .xlsx extension."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "")).strip("._") or default
    if not name.lower().endswith(".xlsx"):
        name += ".xlsx"
    return name[:120]

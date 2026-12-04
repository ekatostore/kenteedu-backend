"""Read the first sheet of an .xlsx file, or a CSV file, into rows of text. Pure Python
(standard library only): enough for imports, without an Excel library.

.xlsx files are zip archives of XML. The first worksheet's cells refer to a shared-strings
table; numbers stay numbers (as text) and dates arrive as Excel serial numbers, which
apps.people.importing turns back into dates for the date columns.
"""

import csv
import io
import re
import zipfile
from xml.etree import ElementTree

MAX_ROWS = 5000
MAX_BYTES = 5 * 1024 * 1024
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_COLUMN = re.compile(r"^([A-Z]+)")


class SpreadsheetError(ValueError):
    pass


def read(data: bytes, filename: str = "") -> list[list[str]]:
    if not data:
        raise SpreadsheetError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise SpreadsheetError("Use a file under 5 MB.")
    if data[:2] == b"PK":
        rows = _read_xlsx(data)
    elif filename.lower().endswith((".xls",)):
        raise SpreadsheetError("Save the file as .xlsx or .csv first (Excel: File → Save As).")
    else:
        rows = _read_csv(data)
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if len(rows) > MAX_ROWS + 1:
        raise SpreadsheetError(f"Import at most {MAX_ROWS:,} rows at a time.")
    if not rows:
        raise SpreadsheetError("No rows found in the file.")
    width = max(len(row) for row in rows)
    return [row + [""] * (width - len(row)) for row in rows]


def _read_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 decodes almost anything
        raise SpreadsheetError("We couldn’t read this file. Save it as CSV (UTF-8).")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]


def _parse(data: bytes):
    """Spreadsheet XML never needs a DOCTYPE; refusing one blocks entity-expansion and
    external-entity tricks (what defusedxml guards against) without the extra package."""
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise SpreadsheetError("This Excel file contains something we can’t read safely.")
    return ElementTree.fromstring(data)  # noqa: S314 (checked above)


def _column_index(reference: str) -> int:
    letters = _COLUMN.match(reference).group(1)
    index = 0
    for letter in letters:
        index = index * 26 + (ord(letter) - 64)
    return index - 1


def _read_xlsx(data: bytes) -> list[list[str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise SpreadsheetError("This doesn’t look like an Excel (.xlsx) file.") from error
    with archive:
        names = set(archive.namelist())
        if sum(info.file_size for info in archive.infolist()) > 50 * MAX_BYTES:
            raise SpreadsheetError("This file is too large once unpacked.")
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = _parse(archive.read("xl/sharedStrings.xml"))
            for item in root.findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in item.iter(f"{{{_NS['m']}}}t")))
        sheet = _first_sheet(archive, names)
        root = _parse(archive.read(sheet))
    rows = []
    for row in root.iter(f"{{{_NS['m']}}}row"):
        cells: dict[int, str] = {}
        for cell in row.findall("m:c", _NS):
            kind = cell.get("t", "n")
            value = cell.find("m:v", _NS)
            if kind == "s" and value is not None:
                text = shared[int(value.text)]
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in cell.iter(f"{{{_NS['m']}}}t"))
            elif kind == "b" and value is not None:
                text = "TRUE" if value.text == "1" else "FALSE"
            else:
                text = value.text if value is not None and value.text else ""
                if text.endswith(".0"):
                    text = text[:-2]
            reference = cell.get("r")
            index = _column_index(reference) if reference else len(cells)
            cells[index] = text.strip()
        if cells:
            width = max(cells) + 1
            rows.append([cells.get(i, "") for i in range(width)])
        if len(rows) > MAX_ROWS + 1:
            break
    return rows


def _first_sheet(archive: zipfile.ZipFile, names: set[str]) -> str:
    """The first sheet in workbook order (not always sheet1.xml)."""
    try:
        workbook = _parse(archive.read("xl/workbook.xml"))
        first = workbook.find("m:sheets/m:sheet", _NS)
        rel_id = first.get(_REL_NS) if first is not None else None
        rels = _parse(archive.read("xl/_rels/workbook.xml.rels"))
        for rel in rels:
            if rel.get("Id") == rel_id:
                target = rel.get("Target").lstrip("/")
                return target if target.startswith("xl/") else f"xl/{target}"
    except (KeyError, ElementTree.ParseError, AttributeError):
        pass
    if "xl/worksheets/sheet1.xml" in names:
        return "xl/worksheets/sheet1.xml"
    raise SpreadsheetError("This Excel file has no worksheet.")

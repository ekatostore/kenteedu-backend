"""CSV exports that are safe to open in Excel or Google Sheets.

A cell starting with = + - @ (or a tab / carriage return) is treated as a formula by
spreadsheets, which an attacker could use through a school name like "=HYPERLINK(...)".
Such cells get a leading apostrophe. Rows are streamed, so big exports don't use memory.
"""

import csv
from collections.abc import Iterable, Iterator
from typing import Any

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    return f"'{text}" if text.startswith(_FORMULA_STARTS) else text


class _Echo:
    def write(self, value: str) -> str:
        return value


def csv_rows(header: list[str], rows: Iterable[Iterable[Any]]) -> Iterator[str]:
    """Yield CSV lines (with a BOM first, so Excel reads UTF-8 names correctly)."""
    writer = csv.writer(_Echo())
    yield "﻿"
    yield writer.writerow(header)
    for row in rows:
        yield writer.writerow([safe_cell(cell) for cell in row])

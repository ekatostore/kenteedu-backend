"""Pure rules: no database."""

import io
import zipfile
from datetime import date

import pytest

from apps.people import importing, spreadsheets


def _xlsx(rows: list[list[str]]) -> bytes:
    """A minimal .xlsx, built the way Excel stores text (shared strings)."""
    strings, index = [], {}
    sheet_rows = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if value.isdigit():
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                index.setdefault(value, len(strings))
                if index[value] == len(strings):
                    strings.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{index[value]}</v></c>')
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook {ns} xmlns:r="http://schemas.openxml'
            'formats.org/officeDocument/2006/relationships"><sheets><sheet '
            'name="Pupils" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships"><Relationship '
            'Id="rId1" Target="worksheets/pupils.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/worksheets/pupils.xml",
            f"<worksheet {ns}><sheetData>{''.join(sheet_rows)}</sheetData></worksheet>",
        )
        archive.writestr(
            "xl/sharedStrings.xml",
            f"<sst {ns}>{''.join(f'<si><t>{s}</t></si>' for s in strings)}</sst>",
        )
    return buffer.getvalue()


ROWS = [
    ["Name", "DOB", "Sex", "Class", "Parent", "Parent Tel", "House"],
    ["Kwame Asante", "12/03/2015", "M", "P5 A", "Akosua Asante", "0551207781", "Aggrey"],
    ["Efua Boateng", "42075", "F", "JHS 2B", "Grace Boateng", "024 410 2209", ""],
]


def test_reads_xlsx_and_csv():
    assert spreadsheets.read(_xlsx(ROWS)) == ROWS
    csv_rows = spreadsheets.read(b"Name;Class\nKwame;P5 A\n\n", "pupils.csv")
    assert csv_rows == [["Name", "Class"], ["Kwame", "P5 A"]]
    with pytest.raises(spreadsheets.SpreadsheetError, match=r"xlsx or \.csv"):
        spreadsheets.read(b"\xd0\xcf\x11\xe0old excel", "pupils.xls")
    with pytest.raises(spreadsheets.SpreadsheetError, match="empty"):
        spreadsheets.read(b"")


def test_guesses_columns():
    assert importing.guess_mapping(ROWS[0]) == [
        "full_name",
        "date_of_birth",
        "gender",
        "class",
        "guardian_name",
        "guardian_phone",
        "house",
    ]
    assert importing.guess_mapping(["Surname", "Name", "Phone"]) == [
        "last_name",
        "first_name",
        "guardian_phone",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12/03/2015", date(2015, 3, 12)),
        ("2015-03-12", date(2015, 3, 12)),
        ("12 Mar 2015", date(2015, 3, 12)),
        ("42075", date(2015, 3, 12)),  # Excel serial
        ("31/02/2015", None),
        ("soon", None),
    ],
)
def test_dates(text, expected):
    assert importing.parse_date(text) == expected


def test_names_and_classes():
    assert importing.split_name("Kwame  Yeboah Asante") == ("Kwame", "Yeboah", "Asante")
    assert importing.split_name("Asante, Kwame") == ("Kwame", "", "Asante")
    assert importing.class_key("P5 A") == importing.class_key("Primary 5A") == "p5a"
    assert importing.class_key("Basic 5A") == "p5a"
    assert importing.class_key("JHS1B") == importing.class_key("JHS 1B")


def test_check_rows():
    classes = {
        importing.class_key("Primary 5A"): (1, "Primary 5A"),
        importing.class_key("JHS 2B"): (2, "JHS 2B"),
    }
    existing = {(importing.name_key("Efua Boateng"), date(2015, 3, 12)): "NB-2024-0193"}
    rows = [*ROWS[1:], ["Ama Mensah", "", "F", "P5 D", "", "", ""]]
    records = importing.check_rows(
        rows,
        importing.guess_mapping(ROWS[0]),
        classes=classes,
        existing=existing,
        admission_numbers=set(),
    )
    kwame, efua, ama = records
    assert kwame.problems == [] and kwame.class_id == 1
    assert kwame.guardian_phone == "+233551207781" and kwame.extra == {"house": "Aggrey"}
    assert efua.problems == ["Possible duplicate"] and efua.duplicate_of == "NB-2024-0193"
    assert ama.problems == ["Missing date of birth", "Class not found"]
    assert ama.row == 4

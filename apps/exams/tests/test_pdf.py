"""The report card PDF, drawn from plain data (no database)."""

from datetime import date
from types import SimpleNamespace

from reportlab.platypus import Spacer

from apps.exams.services import pdf


def _card(status="published", positions=True):
    subjects = [
        {
            "subject": SimpleNamespace(name=name),
            "class_part": c,
            "exam_part": e,
            "total": c + e,
            "grade": g,
            "position": p if positions else None,
            "remark": r,
        }
        for name, c, e, g, p, r in [
            ("Mathematics", 27.0, 64.0, "1", "1st", "Excellent work"),
            ("English Language", 26.0, 62.0, "1", "2nd=", "Very good"),
            ("Ghanaian Language (Twi)", 27.0, 60.0, "1", "2nd=", "Excellent"),
        ]
    ]
    return {
        "school": {
            "name": "Northbridge Academy",
            "address": "14 Lagos Avenue, East Legon",
            "phone": "030 222 4580",
            "motto": "Knowledge · Character",
            "primary_colour": "#123B2A",
            "accent_colour": "#E3A72F",
            "footer": "",
        },
        "term": {"name": "Term 1", "year": "2026/2027"},
        "student": SimpleNamespace(
            full_name="Efua Akosua Boateng", admission_number="NB-2024-0193", house="Aggrey"
        ),
        "school_class": SimpleNamespace(name="JHS 2B"),
        "card": SimpleNamespace(
            conduct="Respectful & punctual <always>",
            interests="Choir",
            class_teacher_remark="Efua has worked consistently.",
            head_remark="",
            promoted_to="",
        ),
        "status": status,
        "position": "3rd of 38",
        "average": 84.8,
        "attendance": {"label": "58 of 59 days"},
        "next_term_begins": date(2027, 1, 12),
        "subjects": subjects,
        "weights": {"class": 30, "exam": 70},
        "grading_key": [
            {"grade": "1", "low": 80, "high": 100, "interpretation": "Highest"},
            {"grade": "2", "low": 70, "high": 79, "interpretation": "Higher"},
        ],
        "signatures": {
            "class_teacher": "K. Mensah",
            "head_title": "Head of school",
            "head_name": "A. Owusu",
        },
    }


def test_a_class_of_report_cards_is_one_pdf(monkeypatch):
    monkeypatch.setattr(pdf, "_logo", lambda styles, name: Spacer(18, 18))
    data = pdf.render([_card(), _card(status="draft", positions=False)])
    assert data.startswith(b"%PDF-")
    assert data.count(b"/Type /Page\n") + data.count(b"/Type /Page ") >= 2 or b"/Count 2" in data

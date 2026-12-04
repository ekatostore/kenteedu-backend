# Phase 8: Exams, results and report cards

Status: implemented. Tests are in `apps/exams/tests/`.
Screens:
- Academics 06/06 (Exams & assessments), 06/07 (Gradebook), 06/08 (Report cards),
  06/14 (Exam timetable) and 06/16 (Results approval)
- Teacher dashboard: Grading progress

## 1. Where it lives

| What | Model | Database |
| --- | --- | --- |
| An exam, test, project or homework | `Assessment` (term, classes, subject or all, counts toward, max score, weight) | The school's |
| A student's score | `Score` (assessment × student × subject; a value, absent or exempt) | The school's |
| What teachers submit and the head approves | `GradeSheet` (class × subject × term; remarks) | The school's |
| A student's report card | `ReportCard` (student × term; conduct, interests, remarks, promotion, published) | The school's |
| The exam timetable | `ExamPaper` (subject, levels, date, times, venue, invigilators) | The school's |
| How cards look | `ReportSettings` (head's title and name, show positions, show attendance) | The school's |

New dependency: `reportlab`, for report card PDFs. It installs on Windows from a
ready-made package.

Out of scope:

| Item | Comes in |
| --- | --- |
| Promoting students at year end ("Promoted to" is typed for now) | Year end |
| Report card templates other than the Kente design | If schools ask |
| Cumulative (whole-year) report cards | If schools ask |
| Grading rules per subject (one scale per level for now) | If schools ask |

## 2. Endpoints (all under `/api/v1/exams/`, school addresses only)

| Screen | Endpoint | Permission |
| --- | --- | --- |
| 06/06 | `GET options/`, `GET/POST assessments/`, `GET/PATCH/DELETE assessments/<id>/` | `exams.view` / `create` / `edit` / `delete` |
| 06/07 | `GET gradebook/classes/`, `GET/PUT gradebook/`, `POST gradebook/submit/`, `POST gradebook/import/`, `GET gradebook/export/` | `exams.view` / `edit` / `export` |
| Teacher dashboard | `GET progress/` | `exams.view` |
| 06/16 | `GET approval/?tab=`, `POST approval/approve/`, `POST approval/<sheet>/return/`, `POST approval/remind/` | `exams.view` / `edit`, plus whole-school scope |
| 06/08 | `GET report-cards/?school_class=`, `GET/PATCH report-cards/<student>/`, `GET report-cards/<student>/pdf/`, `GET report-cards/pdf/?school_class=` | `report_cards.view` / `edit` |
| Publishing | `POST report-cards/publish/`, `POST report-cards/unpublish/` | `report_cards.edit`, plus whole-school scope |
| Parent portal | `GET report-cards/mine/` | `report_cards.view` |
| 06/14 | `GET/POST assessments/<id>/papers/`, `PATCH/DELETE papers/<id>/`, `POST assessments/<id>/publish-timetable/` | `exams.view` / `edit`, plus whole-school scope for changes |
| Settings | `GET/PUT settings/` | `report_cards.view` / `settings.edit` |

## 3. How a total is made (`exams/rules.py`, pure and tested)

1. The class's grading scale sets the split, for example class score 30 and exam 70. The
   scale is the level's, otherwise the school's default.
2. Each assessment counts toward one part, or doesn't count at all (homework, mock exams).
3. **Inside a part:**
   - An assessment with its own weight (such as "Class test 3 · 10%") keeps it.
   - Assessments without one share the rest equally.
   - If the given weights don't add up to the part, they're scaled to fit.
4. A student gets score ÷ maximum × share from each assessment. The gradebook shows the class
   score, the exam score and the total out of 100.
5. **Special scores:**
   - "Absent" counts as 0.
   - "Exempt" is left out, and the part's other assessments share its weight.
   - A score above the maximum counts as the maximum, but it's flagged, and the sheet can't
     be submitted until it's fixed.
   - A missing score leaves the total incomplete: no grade, remark "Incomplete".
6. The total is rounded as the scale says. The grade and remark come from its bands; a
   teacher can type their own remark instead.

**Positions:** standard competition ranking, so ties share a place, shown as "2nd=", and
the next place is skipped. The overall position ranks the average of a student's subject
totals. A school that doesn't rank pupils turns positions off in the report card settings.

## 4. Decisions

**Who enters what.**
- Scores are entered by the subject's teacher (from the class–subject assignment) or by
  someone who sees the whole school.
- Teachers can set assessments for their own classes, and change only the ones they set.
- The exam timetable is set by the exams office or an admin (whole-school scope).

**The approval flow (one class × subject sheet).**

```
Not submitted → (Submit for approval) → Waiting → (Approve) → Approved, locked
                                               ↘ (Send back + note) → Sent back → (Submit) …
```

- **Submitting:** it needs no score above the maximum. Missing scores are allowed, and show
  as a flag for the head.
- **Approving:** it needs `exams.edit` and a whole-school data scope. Teachers have
  `exams.edit` for their own gradebooks, but only someone who sees the whole school can
  approve.
- **Reopening:** an approved sheet can be sent back. If the class's report cards are
  published, they must be unpublished first.
- **Reminders:** "Not submitted" includes class–subjects that have no sheet yet. "Reminder
  sent" emails each teacher one list of what's outstanding, at most once a day.

**Report cards.**
- **What's on them:** they're built from the gradebooks, with subject totals, grades,
  positions and remarks, plus the overall average and position.
- **Attendance:** "58 of 59 days" counts submitted morning registers. Present, late and
  excused all count as present.
- **Next term begins:** the next term's start date.
- **The class teacher's part:** conduct, interests, their remark and "Promoted to". The head
  teacher's remark needs whole-school scope.
- **Publishing** needs every subject of the class approved (`results_not_approved` lists the
  ones that aren't). After that:
  - Parents and students can see the cards.
  - The cards are locked (`card_published`).
  - Optionally, each primary guardian gets one SMS per card, ever.
- **Unpublishing** hides the cards again, for corrections.
- **Before publishing:** staff can preview cards and PDFs at any time. Unpublished PDFs say
  "Draft — not yet published".

**PDFs** are drawn with reportlab (`exams/services/pdf.py`): A4, one card per page.
- **Layout:** the Kente band, the school header (PNG logo, or the school's initial), the
  details grid, the subjects table, remarks, signature lines and the grading key.
- **Downloads:** one student, or the whole class in one file for printing.

**The exam timetable.**
- Papers are placed by date, time and levels, with a venue and invigilators. Rows are grouped
  by date and time, with a column per level of the chosen stage (JHS, Primary…).
- **Clash check:** a level, or an invigilator, with two papers that overlap. Back-to-back
  papers don't clash.
- Publishing is refused while there are clashes. Parents and students see the timetable once
  it's published.

**Assessment status** (06/06) is worked out, not stored:

| Status | When |
| --- | --- |
| Draft | Hidden from gradebooks |
| Scheduled | It starts after today |
| Grading | Results are being entered |
| Published | Every class–subject sheet it covers is approved |

Progress is scores entered ÷ (students × subjects).

## 5. Testing

- **`apps/exams/tests/test_rules.py`** (no database):
  - shares and weights
  - the totals from the design (91, 57, incomplete)
  - over-max, absent and exempt scores, and scaling an exam out of 100
  - grades, ordinals and tied positions
  - the warning sentence and exam clashes
- **`apps/exams/tests/test_pdf.py`** (no database): a two-card PDF.
- **`apps/exams/tests/test_api.py`:**
  - assessments, progress and who may set them
  - the gradebook end to end: totals, grades, warnings, submission rules, locking
  - subject-teacher-only entry, and importing and exporting
  - approval: sending back, approving and reminders
  - report cards: positions, remarks, publishing with SMS, parents, PDFs, unpublishing
  - deleting assessments that have scores
  - the exam timetable's clash check and publishing

# Phase 12: Term and year end

Status: implemented. Tests are in `apps/people/tests/test_yearend_rules.py` (pure) and
`apps/people/tests/test_yearend_api.py`.
Screens: Academics 06/12 (Close term & new academic year), People 05/08 (Promote students),
05/12 (Student ID cards).

## 1. Where it lives

| What | Where |
| --- | --- |
| A term's closed state | `Term.closed_at`, `Term.closed_by` (academics) |
| The lock | `apps/academics/services/terms.ensure_open(term)`, called by attendance `check_date` (save, mark all present), exams gradebook `_editable` (save, submit, import), assessments create/update/delete, approval approve/send back, report card remarks |
| Checks, close, reopen | `apps/academics/services/closing.py`, `apps/academics/closing_views.py` |
| School days in a term | `apps/attendance/rules.school_days_in` (pure) |
| Promotion rules | `apps/people/promotion_rules.py` (pure) |
| Promotion | `apps/people/services/promotion.py`, job `apps/people/tasks.run_promotion` |
| Records | `PromotionMark`, `PromotionRun`, `PromotionEntry` (people, each school's database) |
| ID card layout and QR token | `apps/people/idcard_rules.py` (pure) |
| ID card drawing | `apps/people/idcards_pdf.py` (reportlab, from plain dicts) |
| ID cards from the database | `apps/people/services/idcards.py` |
| Texts | `student_promoted`, `student_graduated` message templates (SMS) |

Out of scope:

| Item | When |
| --- | --- |
| Photos on ID cards | Once a file store is chosen (photos are too big for the database) |
| Staff ID cards | Not in the designs |
| A gate check-in app | The check endpoint is ready for it |
| "Reset library loans due dates" | With the Library module |

## 2. Endpoints

| Screen | Endpoint | Permission |
| --- | --- | --- |
| 06/12 | `GET academics/terms/<id>/close/`: checks, next term, defaults | `academic_setup.edit`, whole school |
| 06/12 | `POST academics/terms/<id>/close/` `{force, starts_on, ends_on, keep_timetable, keep_teachers, next_year}` | same |
| 06/12 | `POST academics/terms/<id>/reopen/` | same |
| 05/08 | `GET students/promotion/?from_year&to_year&rule&pass_mark`: class by class and the summary | `students.edit`, whole school |
| 05/08 | `POST students/promotion/` `{from_year, to_year, rule, pass_mark, targets, include, keep_class_teachers, notify_guardians}` (202) | same |
| 05/08 | `GET students/promotion/<id>/`, `POST students/promotion/<id>/undo/` | same |
| 05/08 | `GET/PUT students/promotion/marks/` | `students.edit` (own scope) |
| 05/12 | `GET students/id-cards/?class&layout=a4\|card&side=front\|back\|both&qr=1\|0` (PDF) | `students.export`; teachers their own classes |
| 05/12 | `POST students/id-cards/check/ {token}` | `students.view` |

## 3. Closing a term

**Checks** ("Before you close"). Warnings don't block: "Close term anyway" sends
`force: true`.

| Check | Done when |
| --- | --- |
| All registers submitted | Every school day so far (weekdays of the school day, outside the mid-term break) has a submitted register per class with students, per session |
| Grades submitted | Every class's subjects are approved; how many classes are waiting is shown |
| Report cards published | Every student in every class has a published card |
| Fees invoices for the next term | (Fees module on, not the last term) the next term has invoices |
| Attendance & results locked | Always shown: will lock / locked since |

**Close:**
- Terms close in order. Only the current year's terms can be closed.
- The next term's dates can be changed; they're checked with the year's other terms.
- The year's last term needs `next_year`: an existing draft year, or a new one (name,
  dates, terms). It becomes current, and the old year becomes read-only.
- Published timetables are copied as the next term's published version, unless that class
  already has one there.
- `keep_teachers: false` clears every class teacher and subject teacher.

**Reopen:** a School Admin, while the year is current, the latest closed term first.

## 4. Promotion

- **Targets:** each class goes to the next grade level that has classes, into the class with
  the same section letter. If there's none, it goes to the only class there, else the first
  one, for staff to check. The top level graduates. Staff can change any target.
- **Outcomes:**
  - a mark wins (`repeat`, `leave`, or `promote` as an override);
  - with the "by results" rule, an average below the pass mark (the last term's report
    average) repeats;
  - otherwise the student is promoted, or graduates from the top level.
- **Run** (a background job, once per year; a database constraint allows one live run):
  - The year's last term must be closed.
  - Promoted and repeating students get the new year's enrollment.
  - Graduates become `graduated`, and leavers `withdrawn` ("Left at the end of the year").
    Both get the year's last day as their last day, and guardians with no other child lose
    portal access once that day has passed.
  - "Keep class teachers with their class" moves each class teacher with their students.
- **Records:** every change is a `PromotionEntry`.
  - Undo is possible until the new year has a register or a score.
  - It removes the new enrollments and restores statuses and class teachers. Portal
    accounts suspended for leavers stay suspended, so reinstate those by hand if needed.
- **Messages:** "promoted to JHS 3B for 2027/28" and "graduated" SMS go to the primary
  guardian. Repeating students get none.

## 5. ID cards

- **Size and layout:** CR80, 85.6 × 54 mm. 8 per A4 sheet (2 × 4, 6 mm apart) or one per
  page for a card printer.
- **Front and back:** "both" prints each sheet of fronts, then its backs mirrored
  left-right, so a long-edge duplex flip lines them up.
- **Front:** the school band (logo or initial), the Kente stripe, an initials disc, name
  (first + last if the full name won't fit), admission number, class, the primary
  guardian's phone, and "Valid to" (the year's end).
- **QR or barcode:** a signed QR code, or a Code 128 barcode of the admission number.
- **QR token:** `KE1:<school>:<admission no>:<year>:<signature>`, an HMAC-SHA256 with a key
  derived from `SECRET_KEY`. The check endpoint confirms it's genuine and this school's,
  and that the student is enrolled that year.
- **Back:** "If found, please return to" the school's address and phone, and a head
  teacher signature line.

## 6. Decisions

| Decision | Why |
| --- | --- |
| Closing a term locks it, rather than closing the year only | The design promises "attendance & results locked"; results that change after report cards go home are a real complaint |
| Report cards can still be published after closing | Publishing late is common; it changes no results |
| Promotion only after the last term is closed | The results it may use are final, as the design notes |
| No automatic SMS for repeating students | A sensitive message the school should deliver itself |
| QR token signed, not just the admission number | A gate scanner can tell a real card from a copied or typed-up one |

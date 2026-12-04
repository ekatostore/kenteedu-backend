# Phase 6: Students, staff, guardians and subjects

Status: implemented. Tests are in `apps/people/tests/` and `apps/academics/tests/`.
Screens: People 05/01–05/07, 05/09–05/11 · Academics 06/03 (subjects & assignment).

## 1. Where it lives

| App | What | Database |
| --- | --- | --- |
| `people` (new) | Students, enrollments, health, guardians and links, staff, imports | The school's |
| `academics` | `Subject` and `ClassSubject` (who teaches what, where) | The school's |
| `access` | `SchoolAccount.extra_permissions` / `removed_permissions` (per-person tweaks) | The school's |

Out of scope:

| Item | Comes in |
| --- | --- |
| Promote students at year end (05/08) | Year end |
| Student ID cards (05/12) | Year end |
| Attendance average on the Students list (`null` for now) | Phase 7 |
| Fees, documents and attendance tabs on the student profile | Their modules |
| Student portal accounts | With the student portal |

## 2. Endpoints (all under `/api/v1/`, school addresses only)

| Screen | Endpoint | Permission |
| --- | --- | --- |
| 05/01 Students | `GET students/`, `GET students/stats/` | `students.view` |
| 05/03 Enrollment | `POST students/` (`"draft": true` → Pending) | `students.create` |
| 05/03 class picker | `GET students/class-options/` (free places) | `students.view` |
| 05/02 Profile | `GET/PATCH students/<id>/` | `students.view` / `edit` |
| 05/09 Transfer / withdraw | `POST students/<id>/leave/`, `POST .../restore/` | `students.edit` |
| Guardians tab | `GET/POST students/<id>/guardians/`, `PATCH/DELETE .../<link>/` | `guardians.*` |
| 05/06 Guardians | `GET guardians/`, `GET guardians/stats/`, `GET/PATCH guardians/<id>/` | `guardians.view` / `edit` |
| 05/11 Add guardian | `POST guardians/` (with `students: [...]`) | `guardians.create` |
| Parent portal | `POST guardians/invite/` | `guardians.edit` |
| 05/04 Staff | `GET staff/?tab=`, `GET staff/counts/` | `staff.view` |
| 05/05 Add staff | `POST staff/` (a `role` invites them) | `staff.create` (+ `users.create` for a role) |
| 05/10 Staff profile | `GET/PATCH staff/<id>/`, `POST .../status/`, `POST .../account/` | `staff.*`, `users.create` |
| 06/03 Subjects | `GET/POST subjects/`, `POST subjects/template/`, `GET/PATCH/DELETE subjects/<id>/` | `subjects.*` |
| Assignments | `GET/PUT subjects/assignments/`, `GET subjects/teachers/` | `subjects.view` / `edit` |
| 05/07 Import | `students/import/` (see §5) | `students.create` |
| Export buttons | `GET students/export/`, `staff/export/`, `guardians/export/` | `*.export` |

## 3. Decisions

**Data scopes decide which records, for every view and export** (`people/services/scope.py`).

| Scope | Sees |
| --- | --- |
| Whole school | Everyone |
| Own classes | Students in classes the person is class teacher of or teaches a subject in, this year, and those students' guardians |
| Own children | Their children and themselves |
| Self | Their own record |

A record outside the scope answers 404, not 403, so its existence isn't revealed.

**Enrollment is per academic year.** `Enrollment(student, year, class)` is unique per student
and year, so a student's class history is kept for promotion and report cards. Enrolling or
importing needs a current year (`no_current_year`). A full class answers 409 `class_full`
unless `allow_over_capacity` is set.

**Students are never deleted.** Leaving sets Transferred or Withdrawn and closes the
enrollment. The profile becomes read-only (`read_only`), and Restore undoes it.

**One guardian per phone number.** Siblings share it. On the last day at school, a
guardian's portal account is suspended if no other active child is linked to them. Inviting
them again (e.g. for a new sibling) reactivates it.

**Parent portal invitations** reuse Phase 4 invitations with the Parent role. They go by SMS,
plus email when the guardian has one. If the phone already belongs to a school account (e.g.
a teacher who is also a parent), that account is linked instead.

**Staff and accounts are separate.** A staff record (HR details) may have a `SchoolAccount`
(sign-in). Adding staff with a role sends the Phase 4 invitation.

- **Per-person permissions:** `extra_permissions` are added to the role and
  `removed_permissions` are taken away. Removing `view` drops the whole module. Changing them
  ends the person's sessions.
- **Former staff:** the account is suspended, pending invitations are revoked and sessions
  end. Making them active again brings the account back.

**Sensitive fields.** Health details, Ghana Card and SSNIT numbers are encrypted at rest.
Health is shown only with the Health module on and `health.view`. Ghana Card and SSNIT
numbers are masked unless the reader can edit staff.

**Subjects.**

- A subject has grade levels. Every class at those levels gets a `ClassSubject` row, with the
  teacher still to choose. A class added later gets its level's subjects, and "Copy
  subjects and teachers from …" (`copy_from` on a new class) copies the teachers too.
- The GES templates only add subjects; they never delete. Levels are compared on the
  Ghana ladder (KG → Primary → JHS → SHS, and "Basic 7" = JHS 1), so Social Studies
  "from Primary 4" still reaches Primary 5 at a school with no Primary 4.
- "Needs attention" lists assignments with no teacher, or with a teacher on leave.

**Classes with students can't be deleted** (`has_students`). Neither can their level, and the
class template can't be re-applied while any class has students.

**Error format:** a subject's `code` field used to clash with the error's own `code`. Field
messages for a field named `code` or `detail` now go under `field_errors`, e.g.
`{"code": "code_taken", "detail": "…", "field_errors": {"code": ["…"]}}`. The website reads
them as ordinary field errors. This also fixed the console's authenticator-setup error.

## 4. Numbers

- Admission numbers look like `NB-2026-0416`: two letters of the school's short name, the
  admission year, then a counter. Staff IDs look like `ST-085`. Both come from per-school
  counters that are safe under concurrent requests. Typed numbers are allowed and must be
  unique.

## 5. The import (05/07)

1. `POST students/import/` with the file uploads it (`.xlsx` or `.csv`, up to 5 MB and 5,000
   rows; `.xls` is refused). The response is the summary: rows found, ready, need a fix and
   new guardians. It also lists the columns with our guess, an example and a status
   (`matched`, `check` with a row count, or `skipped`), plus the rows to fix.
2. `PUT students/import/<id>/` with `{"mapping": [...]}` sets one field per column. Each
   field can be used once.
3. `POST students/import/<id>/` with `{"fixes": [{row, column, value}], "skip_rows": [...]}`
   edits cells or drops rows. Rows are numbered as Excel shows them (header = 1).
4. `POST students/import/<id>/run/` answers 202. A Celery job imports the ready rows, each
   with its guardian. Poll `GET students/import/<id>/` until `status` is `imported`. Rows
   that went wrong in between, such as a class that filled up, are listed in
   `result.skipped`.

**What the check catches:**

- names, dates of birth and gender
- the class, matched loosely: "P5 A", "Primary 5A" and "Basic 5A" are the same
- admission numbers already used
- guardian phones that aren't Ghana numbers
- likely duplicates, by name and date of birth, against the school and within the file
- classes that would go over capacity

**Dates** are read in Ghana's day/month order. Excel date cells, ISO dates and "12 Mar 2015"
are understood too.

**Storage:** the reader uses only Python's standard library. XML entity declarations are
refused, and files older than 30 days are deleted.

## 6. Testing

- `apps/people/tests/test_rules.py` has no database. It covers the xlsx/CSV reader, column
  guessing, dates, names, class matching and the row checks.
- `apps/academics/tests/test_rules.py` covers which levels take a template subject.
- `apps/people/tests/test_api.py` runs against the test school database. It covers:
  - enrollment and capacity
  - siblings, linking and unlinking
  - portal invitations, leaving and restoring
  - teacher and parent scopes
  - staff invitations, per-person permissions and former staff
  - subject templates and assignments
  - class deletion rules
  - the import end to end
  - CSV exports (including formula neutralising)

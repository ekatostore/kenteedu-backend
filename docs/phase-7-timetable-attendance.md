# Phase 7: Timetable and attendance

Status: implemented. Tests are in `apps/timetable/tests/` and `apps/attendance/tests/`.
Screens:
- Academics 06/04 (timetable builder), 06/05 (take attendance) and 06/13 (attendance
  reports)
- Teacher dashboard: today's lessons, "Present in my class" and "Take attendance"
- Class detail: attendance this term

## 1. Where it lives

| App | What | Database |
| --- | --- | --- |
| `timetable` (new) | The school day (days + periods), timetables per class and term, lessons | The school's |
| `attendance` (new) | Settings, registers (class × date × session), marks | The school's |

Out of scope:

| Item | Comes in |
| --- | --- |
| Server-made timetable PDF (Print / Export PDF use the browser for now) | With report cards |
| Exam timetable (06/14) | Phase 8, exams |
| Holidays other than the mid-term break | When a school calendar is added |
| "Contact guardian" sending a message (the API returns the guardian's name and phone) | Messages, Phase 9 |
| Lesson-by-lesson registers (one per lesson rather than per session) | If schools ask |

## 2. Endpoints (all under `/api/v1/`, school addresses only)

| Screen | Endpoint | Permission |
| --- | --- | --- |
| Bell schedule | `GET/PUT timetable/school-day/` | `timetable.view` / `edit` |
| Class picker | `GET timetable/overview/` (published / draft version per class) | `timetable.view` |
| 06/04 Class view | `GET timetable/classes/<id>/` (published), `?version=current` (draft, editors) | `timetable.view` |
| Builder | `POST .../edit/`, `.../lessons/`, `.../auto-fill/`, `.../clear/`, `.../publish/`, `.../discard/` | `timetable.edit` |
| Drag a lesson | `PATCH/DELETE timetable/lessons/<id>/` | `timetable.edit` |
| Teacher view | `GET timetable/teachers/<staff id>/` | `timetable.view` |
| Teacher dashboard | `GET timetable/today/` | signed in |
| 06/05 Register | `GET/PUT attendance/register/`, `POST attendance/register/mark-all-present/` | `attendance.view` / `create` (+ `edit` to change a submitted one) |
| Class picker | `GET attendance/classes/` (with sessions and the SMS default) | `attendance.view` |
| History | `GET attendance/history/?school_class=` | `attendance.view` |
| Teacher dashboard | `GET attendance/today/` | `attendance.view` |
| 06/13 Reports | `GET attendance/reports/`, `GET attendance/reports/export/` (CSV) | `attendance.view` / `export` |
| Student profile, parent dashboard | `GET attendance/students/<id>/` | `attendance.view` |
| Class detail | `GET attendance/classes/<id>/` (rate + per student) | `attendance.view` |
| Settings | `GET/PUT attendance/settings/` | `attendance.view` / `settings.edit` |

## 3. Timetable decisions

**One school day for the whole school.**
- It sets the days the school meets and its periods: lessons, break, lunch, assembly.
- The default matches the design: 08:00–13:30, with six 45-minute lessons, a 20-minute
  break and lunch.
- Changing it removes lessons in removed days or periods, so the API asks first
  (`lessons_affected`; send again with `confirm`).

**A timetable belongs to one class and one term, and has versions.**
- Editing works on a draft. Publishing makes it what everyone reads and archives the
  previous version.
- Editing a published timetable copies it into the next version's draft.
- Discarding a draft leaves the published version as it was. There is at most one draft and
  one published version per class and term.

**What a lesson is.** A lesson places a class–subject assignment (Phase 6) in a day and
period. The teacher comes from the assignment, so changing who teaches a subject updates
every lesson.

**Clashes are checked against the other classes' current timetables** (their draft if they
have one, otherwise the published version).

| Situation | Result |
| --- | --- |
| The teacher already teaches another class then | Refused (`teacher_busy`) |
| A named room is already used then | Refused (`room_busy`). A blank room means the class's own room. |
| The slot already has a lesson | Refused (`slot_taken`). Moving onto another lesson of the class swaps the two. |
| The subject already has its periods per week | Refused (`too_many_lessons`) |
| A lesson has no teacher, or the teacher is on leave | A warning in the Lessons panel |
| A teacher became double-booked after a reassignment | A conflict; it blocks publishing (`has_clashes`) |

**Auto-fill** (`timetable/rules.py`, pure and tested):
- It places every unscheduled lesson. Subjects with the most lessons left go first.
- Each lesson goes on the day with the fewest of that subject so far, at the earliest free
  period with the teacher free. A subject gets at most two lessons a day, unless the week is
  too short for that.
- It never moves lessons already placed. Anything it can't place stays in the Lessons panel.

**Who reads timetables.**
- Teachers, parents and students read published timetables only.
- Parents and students see only their children's (or their own) classes.
- The teacher dashboard lists today's published lessons, marked done, now or upcoming, with
  the room.

## 4. Attendance decisions

**A register is one class, one date and one session.**
- The session is morning, or afternoon if the school takes two registers a day (a setting).
- Marks are Present, Absent, Late or Excused, each with a note.
- "Save draft" can leave students unmarked; "Submit register" needs every student marked.

**Which dates are allowed** (the check is in the pure rules):
- days in a term, not in the mid-term break
- on a school day (from the timetable's school day)
- not in the future

**Who takes registers.**
- Teachers take registers for the classes they lead or teach (the Phase 6 data scope), and
  admins for any class.
- The teacher dashboard shows the class teacher's own classes first.

**Changing a submitted register.**
- It needs `attendance.edit`, and is allowed within the change window (7 days by default).
- After that, only someone who sees the whole school can change it (`register_locked`).
- Changes are recorded in the audit log, with a count of what changed.

**The absence SMS.**
- When a register is submitted with the box ticked (default: the school's setting), each
  absent student's primary guardian gets one SMS through Arkesel.
- The message has the school's short name, the student's name, the session and the school's
  phone number. Plain characters, one SMS.
- The message key is per register and student, so correcting and resubmitting never texts a
  guardian twice. A student marked absent only in the correction is texted then.

**The figures.**
- **Rate:** (present + late) ÷ (present + late + absent). Excused marks are left out.
- **Days lost:** absences, halved for schools with two registers a day.
- **Weeks:** W1 is the week the term starts, as on the header.
- Only submitted registers count.

**Reports (06/13)** can be filtered by level, class and period (this week, this month, this
term, or custom dates). They show:
- the average against the target (95%)
- days lost and late arrivals, with the weekday most of them happen on
- the number of students below the follow-up line (90%)
- weekly and weekday rates
- the students below the line, with their class and primary guardian

The CSV export has every student's counts and rate. Teachers see their own classes only.

**Elsewhere:** the Students list's average attendance (Phase 6) and the class detail figure
now come from these registers.

## 5. Testing

- **Pure rules:**
  - `apps/timetable/tests/test_rules.py`: the school day, unscheduled counts, auto-fill
    spreading, teacher clashes, shortfalls and doubling up.
  - `apps/attendance/tests/test_rules.py`: allowed dates, the change window, rates, days
    lost, term weeks, the report summary and the SMS text.
- **`apps/timetable/tests/test_api.py`:**
  - the school day and confirming removals
  - placing lessons and every refusal
  - swapping lessons
  - auto-fill, publishing, the next version and discarding it
  - publishing blocked by a double-booking
  - the teacher view and today's lessons
  - parents' scope
- **`apps/attendance/tests/test_api.py`** (the term is built around today, so these tests
  run on any date):
  - submitting with one SMS, and no repeat after a correction
  - mark all present, and the unmarked check
  - refused dates and sessions, and the settings
  - teachers' own classes, and the change window
  - reports, a student's figures, class figures, the Students list figure and the export
  - history

# Phase 13: Dashboards and reports

Status: implemented. Tests are in `apps/dashboards/tests/` (rules, plus API tests with the
calendar and reports).
Screens: 04/01 Admin dashboard (all modules on), 04/02 (core modules only), 04/03 Teacher,
04/04 Parent, 04/05 Student, 04/06 Reports & analytics.

## 1. Where it lives

| What | Where |
| --- | --- |
| Wording and arithmetic (greetings, "4 lessons and one register", next lesson, fee buckets) | `apps/dashboards/rules.py` (pure) |
| The four dashboards | `apps/dashboards/services.py`, `GET /api/v1/dashboard/` |
| School calendar | `CalendarEvent` (academics), `apps/academics/services/calendar.py`, `academics/events/` |
| Report registry and builders | `apps/reports/registry.py` |
| Catalogue, running, scheduling | `apps/reports/services.py`, `apps/reports/views.py` |
| Class list PDF | `apps/reports/pdf.py` |
| Scheduled reports | `ScheduledReport` (each school's database), job `apps/reports/tasks.send_scheduled_reports` (06:35) |
| Email attachments | `messaging.services.send_email(attachments=...)` |

Out of scope:

| Item | When |
| --- | --- |
| Library overdue, health alerts, behaviour widgets | With the Library, Health and Discipline modules |
| "Documents due" / "Interview" admission statuses | With an admissions workflow; recent admissions show the student's status |
| Charts drawn by the server | The app draws them from the numbers |

## 2. Which dashboard

| Who | Dashboard |
| --- | --- |
| A parent | Parent: their children, one at a time (`?child=`) |
| A student | Student |
| Staff whose role sees the whole school | Admin |
| Other staff | Teacher |

The response is `{kind, date, term, greeting, summary, actions, widgets}`. A widget is left
out (not sent empty) when the role lacks its permission or its module is off.

## 3. What each shows

**Admin:**
- **Greeting:** "Akwaaba, Madam Owusu." (Mrs/Ms/Miss → Madam), then "1,203 of 1,248
  students are in school today" (from morning registers).
- **Students:** the count, and "+N this term" (admitted since the term began).
- **Present today:** the rate (present + late out of those marked), with absent and late.
- **Fees** (module on): collected and expected, and students paid in full / part paid /
  not paid. With Fees off: classes and grade levels.
- **Staff:** the count and how many are on leave.
- **Attendance by level:** this week, grouped by the levels' stage (Kindergarten, Lower
  Primary…).
- **Recent admissions:** the 4 newest, with class and primary guardian.
- **Coming up:** the next 3 calendar items.
- **Core modules only:**
  - Academic tasks: results submitted (% of class-subjects), report cards published (% of
    students), and timetable conflicts (double-bookings in live timetables).
  - "Add more when ready": the optional modules with their on/off state.

**Teacher:**
- **Greeting:** "Good morning, Mr. Mensah.", then "You have 4 lessons today and one
  register to take."
- **Today's lessons:** each one done / now / upcoming, or *attendance taken* once its
  class's register is in.
- **Headline figures:**
  - my students and classes;
  - present in my class (the class teacher's register);
  - to grade (the assessment with the most scores missing);
  - remarks due (report cards without the class teacher's remark), due by the term's end.
- **Grading progress:** each assessment's "18 of 40 scored".
- **My classes:** with my role and the average of my scores this term.
- **Announcements:** the latest 3.

**Parent:**
- **Greeting:** by first name ("Good evening, Grace"); guardians have no title on record.
- **Children:** a switcher.
- **Attendance:** this term, with days absent.
- **Results:** the latest *published* report card (average, position, each subject's class
  score / exam / grade). Nothing is shown before results are published.
- **School fees:** the latest invoice's balance, total, paid and due date.
- **School calendar:** items for parents.
- **Latest message from school:** from the messaging module.

**Student:**
- **Greeting:** "Hi Efua!", then "English with Mrs. Ofori starts in 10 minutes in Room 14."
- **Today:** lessons marked done / now / next / later.
- **Figures and lists:** attendance, latest published results, the next 3 exam papers for
  their level, and announcements.

## 4. School calendar

`CalendarEvent`: title, date (optionally to an end date), time, place, note and audience
(everyone / staff / parents / students). Only staff who see the whole school add, change or
remove events. The list merges events with:
- term starts, mid-term breaks and term ends;
- the first paper of each published exam timetable ("End-of-term exams begin").

## 5. Reports

| Section | Report | Needs | Formats |
| --- | --- | --- | --- |
| Students | Enrolment summary (level, class, boys/girls, capacity) | `students.export` | CSV |
| Students | New admissions & leavers (term or `period=year`) | `students.export` | CSV |
| Students | Class lists (guardian phones; PDF with blank M–F columns) | `students.export` | PDF, CSV |
| Academics | Class performance (per subject: average, highest, lowest, top student) | `exams.export` | CSV |
| Academics | Subject analysis (grade distribution by subject and teacher) | `exams.export` | CSV |
| Academics | Broadsheet (one class: every subject's total, average, position) | `exams.export` | CSV |
| Attendance | Attendance summary (per student this term) | `attendance.export` | CSV |
| Attendance | Chronic absence (below the follow-up line, 90%) | `attendance.export` | CSV |
| Finance | Fee collection (daily, by method and class) | `fees.export`, whole school | CSV |
| Finance | Defaulters | `fees.export`, whole school | CSV |
| Finance | Cash book (all payments with receipt numbers) | `fees.export`, whole school | CSV |

Builders use the reader's data scope: a teacher's lists only have their classes. CSVs use the
export helper that guards against spreadsheet formulas. Every download is audited.

**Scheduled reports:**
- **When:** weekly (a weekday) or monthly (day 1–28), to up to 10 addresses, always for the
  current term.
- **How:** sent at 06:35 as a CSV attachment (UTF-8 with BOM, for Excel), once a day at most.
- **Who:** at each run, the owner must still be active and still allowed to see the
  report, or it isn't sent and the error is shown.
- **Visibility:** staff see their own schedules; whole-school staff see everyone's.

## 6. Tests

- `test_rules.py` (pure): greetings, the summary lines, the next-lesson line, percentages,
  week bounds, fee buckets, lesson states.
- `test_api.py`, at a fixed moment (Monday 23 November 2026, 09:35):
  - the admin, teacher, parent (with the switcher) and student dashboards, and the
    endpoint;
  - calendar events and their audiences, including that teachers can't add school events;
  - the report catalogue for admin, teacher and parent, every download, scopes and refusals;
  - scheduled reports: send now, due days, once a day, permissions.

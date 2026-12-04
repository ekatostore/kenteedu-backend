# Phase 5 — Setup wizard and academic structure

Status: implemented and tested (`apps/school/tests/`, `apps/academics/tests/`) · Screens:
Setup 03–08 · Academics 06/01, 06/02, 06/10, 06/15 · Settings 01 (Modules), 02 (General).

## 1. Where it lives

| App | What | Database |
| --- | --- | --- |
| `school` | Profile, logo, wizard progress, modules | The school's |
| `academics` (new) | Years and terms, grading scales, grade levels, classes, departments | The school's |
| `tenancy` | The platform's copy of the name, contacts and enabled modules | The platform's |

**Modules belong to the school.** The platform's `School.allowed_modules` holds the
school's enabled optional modules. The KenteEdu team sets the first choice from the join
request; after that the school changes it in the wizard or in Settings → Modules.

- It's the one list the middleware reads, so roles, permissions (`module_off`) and `/me`
  follow a change straight away.
- Data and role permissions for a module that's off are kept.

**Profile fields the platform also keeps** (name, type, region, town, email, phone) are
written to both databases on save.

Out of scope:

| Item | Comes in |
| --- | --- |
| Subjects and teacher assignment, "Copy subjects from JHS 1A" | Phase 6 |
| Enrolled counts (the "38/40" bars, students per year) | Phase 6 (0 until then) |
| Close term & roll over, new-year wizard, promotion rules | With promotion (needs students) |
| Campuses, "Import from Excel" for the team | Multi-campus / imports |
| Data export buttons on Settings → General | With the people phase |

## 2. The wizard (screens 03–08)

| Step | Endpoint | Saves into |
| --- | --- | --- |
| 1 Profile | `GET/PUT /setup/profile/` | `SchoolProfile` (+ platform copy) |
| 2 Academic year | `GET/PUT /setup/academic-year/` | `AcademicYear` + `Term`s; a grading scale from a preset |
| 3 Modules | `GET/PUT /setup/modules/` | platform `School.allowed_modules` |
| 4 Classes | `/academics/levels/…` + `PUT /setup/classes/` (departments) | `GradeLevel`, `SchoolClass`, `Department` |
| 5 Team | `GET/PUT /setup/team/` | `SetupProgress.team` (not invited yet) |
| 6 Review | `GET /setup/review/`, `POST /setup/launch/` | invitations, `launched_at` |

- **Every step saves real records.** `"draft": true` (Save as draft) skips the step's
  required checks and leaves it unticked.
- **Launch:**
  - needs the confirmation box, plus a name, email and phone, a current year with terms,
    a grading scale and at least one class
  - invites the team through the Phase 4 invitation flow (email and/or SMS), reporting each
    person's result
  - marks the school launched
- **The setup flag:** until launch, `/me` returns `setup.required: true` for anyone allowed
  to edit settings.

## 3. Rules

- **Years:**
  - `2026/2027` (consecutive years).
  - The first year becomes current. Making another current closes the previous one, and
    closed years are read-only.
  - Terms are saved by number, so Term 1 keeps its id when edited.
- **Terms:** they must be in order, inside the year and must not overlap. A mid-term break
  must be inside its term, with both dates or neither.
- **Grading:**
  - The grades must cover 0–100 exactly once, and the class-score and exam weights must add
    up to 100.
  - Rounding is nearest whole number, up, down, or one decimal place.
  - Presets:
    - GES Basic (1–6), used by Primary and JHS
    - KG descriptive, used by Kindergarten
    - WAEC (A1–F9), used by SHS
  - Grade levels follow the scale for their stage; the default scale covers the rest.
- **Structure:**
  - Templates: Ghana Basic (KG–JHS), Senior High, Primary only, Pre-school and Blank. They
    work only before launch.
  - Class names: "JHS 1" + "A" → "JHS 1A"; longer sections read "SHS 1 Science".
  - Class teachers and department heads must be staff.
- **The header:** `/me` includes `calendar`, for example "2026/27 · Term 1 · Week 12". Week 1
  is the week the term starts, counted from Monday. Between terms it shows the next term.
- **Logo:**
  - A square PNG of at least 512 px, or an SVG without scripts, event handlers or external
    links, up to 1 MB.
  - It's stored in the school's database and served with `nosniff` and a sandboxing
    Content-Security-Policy.

## 4. API (school address)

- `/api/v1/setup/` (state) · `profile/` · `academic-year/` · `modules/` · `classes/` · `team/`
  · `review/` · `launch/` (`settings.edit`)
- `/api/v1/settings/general/` (GET/PATCH) · `modules/` (GET/PUT) · `logo/` (POST multipart
  `logo`, DELETE)
- `/api/v1/school/logo/` (public image; `/auth/school/` gives its URL, motto and colours)
- `/api/v1/academics/`:
  - `calendar/`
  - `years/` (+ `{id}/`, `{id}/make-current/`)
  - `grading/presets/`, `grading/scales/` (+ `{id}/`)
  - `levels/` (+ `template/`, `reorder/`, `{id}/`)
  - `classes/` (`group`, `q`; + `{id}/`)
  - `staff-options/`
  - `departments/` (+ `{id}/`)

Permissions:

- Years, terms, grading and departments use `academic_setup` view/edit.
- Levels and classes use `classes` view/create/edit/delete.

## 5. Decisions

| Date | Decision | Why |
| --- | --- | --- |
| 26 Nov 2026 | Schools turn their own optional modules on and off | The designs give them the toggle; pricing doesn't depend on it |
| 26 Nov 2026 | The logo lives in the school's database (≤ 1 MB) | No file-storage service chosen yet; one small image per school |
| 26 Nov 2026 | Wizard steps save real records; the team waits until launch | Matches the Review screen ("3 invitations ready to send") |

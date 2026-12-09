# School platform — API

Django REST API for the multi-tenant school management platform. Built so far:
**Phase 0 (foundation)**, **Phase 1 (public website endpoints)** and **Phase 2 (platform
console)**. Phase 1 added:

- `POST /api/v1/onboarding/requests/`: the website's "Request to join" form.
- `POST /api/v1/contact/messages/`: the Contact page form.

Both save the request, record it in the audit log, and email the platform team. Join
requests also get a confirmation SMS (Arkesel) and email (Resend).

> The product name and domain aren't final. The name is the `PRODUCT_NAME` setting
> (default "KenteEdu"); domains are set with environment variables.

**Stack:** Python 3.13 · Django 6.1 · Django REST Framework · PostgreSQL · Celery + Redis ·
Arkesel (SMS, single and bulk) · Resend (email, transactional and promotional) · hosted
on Render.

---

## 1. Install the tools (once)

| Tool | Where | Notes |
| --- | --- | --- |
| Python 3.13 | python.org/downloads (Windows installer, 64-bit) | Tick **"Add python.exe to PATH"**. Check with `py -3.13 --version`. |
| PostgreSQL 18 | postgresql.org/download/windows (EDB installer) | Remember the password you choose for the `postgres` user. pgAdmin is included. |
| Git | git-scm.com | |

Redis is **not** needed for everyday development (see section 6).

## 2. Set up the project

Open **PowerShell** in the project folder:

```powershell
# Create and activate the virtual environment
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
```

If PowerShell says running scripts is disabled, run this once and try again:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
In **Command Prompt** use `.venv\Scripts\activate.bat` instead. The prompt starts with
`(.venv)` when the environment is active. Activate it in every new terminal.

```powershell
# Install the packages
python -m pip install --upgrade pip
pip install -r requirements-dev.txt

# Your local settings
copy .env.example .env
```

Open `.env` and set the password in `DATABASE_URL`
(`postgres://postgres:YOUR_PASSWORD@localhost:5432/school_platform`).
Also put your own email address in `ONBOARDING_ALERT_EMAILS`.

Create the database. Use pgAdmin (right-click **Databases → Create → Database**, name it
`school_platform`), or run:

```powershell
& "C:\Program Files\PostgreSQL\18\bin\createdb.exe" -U postgres school_platform
```

Create the tables and your admin account:

```powershell
python manage.py makemigrations   # first time only: creates the migration files. Commit them.
python manage.py migrate
python manage.py createsuperuser  # asks for email, full name and password
```

> **Why `makemigrations`?** The migration files are generated on your machine the first
> time, from the models. Commit the new `apps/*/migrations/0001_initial.py` files. After
> that, run `makemigrations` only when you change a model. CI fails if you forget.

## 3. Run it

```powershell
python manage.py runserver
```

| Address | What |
| --- | --- |
| http://localhost:8000/api/docs/ | Interactive API docs (try the endpoints here) |
| http://localhost:8000/admin/ | Admin: join requests, contact messages, message log, audit log (on locally; off in production unless `DJANGO_ADMIN_ENABLED=true`, section 34) |
| http://localhost:8000/api/health/ | Health check |

In development, **SMS and emails are printed in the terminal** instead of being sent, and
background jobs run straight away. Send a join request from the docs page and watch the
terminal: you'll see the SMS and both emails.

Try it from PowerShell:

```powershell
$body = @{
  full_name = "Kofi Mensah"; reply_to = "024 813 5520"; topic = "pricing"
  message = "How does the yearly plan work for 400 students?"
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/contact/messages/ `
  -ContentType "application/json" -Body $body
```

## 4. Connect the website

In the Next.js project's `.env.local`:

```
NEXT_PUBLIC_API_URL=http://localhost:8000/api
NEXT_PUBLIC_API_MOCKS=false
```

Restart `bun run dev`. The join and contact forms now send to this API. With
`NEXT_PUBLIC_API_MOCKS` unset, local development and the website's tests keep using the
built-in stand-ins, so the website still works without the API running.

## 5. Tests and checks

```powershell
pytest                    # all tests (needs PostgreSQL running)
pytest -m "not tenant_db" # skip the slower tests that create real school databases
ruff check .              # lint
ruff format .             # format
python manage.py check
```

GitHub Actions runs the same checks on every push (`.github/workflows/ci.yml`), plus
"migrations are committed" and Django's production deploy checks.

## 6. Background jobs (Celery and Redis)

Locally, `CELERY_TASK_ALWAYS_EAGER` is on, so jobs run inside the request. You don't need
Redis or a worker. To run them the way production does:

1. Install Redis on Windows. Either:
   - **Memurai** (memurai.com): a Redis-compatible Windows service. The Developer edition
     is free.
   - **WSL**: `wsl --install`, then inside Ubuntu run `sudo apt install redis-server` and
     `sudo service redis-server start`.
2. In `.env`, set `REDIS_URL=redis://localhost:6379/0` and `CELERY_TASK_ALWAYS_EAGER=false`.
3. In a second terminal (with the virtual environment active):

   ```powershell
   python -m celery -A config worker --loglevel info --pool solo
   ```

   `--pool solo` is required on Windows. Celery's default pool doesn't work there.
   Render runs on Linux and uses the normal pool.

**Scheduled jobs (Celery beat).** Scheduled announcements are sent by a job that runs every
minute. On Render the worker starts with `--beat` (see `render.yaml`): keep exactly one worker
instance, or scheduled jobs run twice. Locally, run the job by hand when you want it:

```powershell
python manage.py send_due_announcements
```

Or, to have beat run the timed jobs for you, start it in a **third terminal** (on Windows
`--beat` can't be added to the worker; on Render's Linux it can):

```powershell
python -m celery -A config beat --loglevel info
```

If `celery` itself says "Fatal error in launcher", the `.venv` was made in another folder and
moved: use `python -m celery …` as above, or make the `.venv` again.

## 7. SMS and email

| What | Local default | Production |
| --- | --- | --- |
| SMS (single and bulk) | Printed in the terminal | **Arkesel** |
| Transactional email (confirmations, alerts, invitations, password resets) | Printed in the terminal | **Resend** |
| Promotional and bulk email (announcements, newsletters; Phase 8) | Printed in the terminal | **Resend** (Broadcasts / batch sending) |

Every SMS and email is recorded in **Admin → Message log**, with its status. Each message
has an idempotency key, so a retried job never sends the same message twice. Failures caused
by network problems or provider outages retry 6 times (from 30 seconds up to 16 minutes
apart). Errors that can't be fixed by retrying are logged and not retried: a bad API key,
no credit, or an unapproved sender ID.

To send real messages locally, fill in the Arkesel or Resend lines in `.env`, then:

```powershell
python manage.py send_test_sms "024 123 4567"
python manage.py send_test_email you@example.com
```

**Arkesel:** create an API key and register a **sender ID** (up to 11 characters) in the
Arkesel dashboard. Sender IDs need network approval, which can take a few days, so start
early. Messages are cleaned to the plain SMS character set (straight quotes, "GHS" for ₵),
which keeps them to one SMS where possible.

**Resend:** add and verify your sending domain (DNS records) in Resend, then set
`DEFAULT_FROM_EMAIL` to an address on that domain, e.g. `KenteEdu <onboarding@yourdomain.com>`.
Set `SUPPORT_EMAIL` to a monitored inbox: it's the Reply-To on emails to schools.

## 8. Deploy to Render

The full go-live order (Vercel, DNS, Resend, Arkesel, Paystack, checks) is in
[`docs/deploy-checklist.md`](docs/deploy-checklist.md). This section covers Render alone.

`render.yaml` describes everything:

- the web service (gunicorn)
- the Celery worker
- PostgreSQL 18
- Key Value (Redis)

All four go in the **Frankfurt** region, the closest Render region to Ghana.

1. Push this project to its own GitHub repository.
2. In Render: **New → Blueprint**, choose the repository. Render asks for
   `ARKESEL_API_KEY` and `RESEND_API_KEY` for each of the two services.
3. Open **Env Groups → api-shared** and replace every `CHANGE_ME`:
   - addresses: `SITE_URL`, `API_PUBLIC_URL`, `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`,
     `TENANT_ROOT_DOMAIN`
   - who gets alerts: `ONBOARDING_ALERT_EMAILS`, `SUPPORT_EMAIL`
   - senders: `ARKESEL_SENDER_ID`, `DEFAULT_FROM_EMAIL`

   Render doesn't allow asked-for values in a shared group, so they start as `CHANGE_ME`.
   The first deploy fails until they're filled in: the error names every value that's
   left. Redeploy after saving.
4. Pick instance plans. Database migrations run in the **pre-deploy** step
   (`migrate`, then `migrate_schools` for every school database), which needs a paid web
   service plan. On a free plan, run both from the service's **Shell** tab after each
   deploy that changes models.
5. After the first deploy, open the web service's **Shell** and run:

   ```bash
   python manage.py create_platform_admin
   python manage.py send_test_sms "024 123 4567"
   python manage.py send_test_email you@example.com
   ```

6. Custom domain: add `api.yourdomain.com` under the web service's **Settings → Custom
   Domains** and create the DNS record it shows.
7. In Vercel, set `NEXT_PUBLIC_API_URL=https://api.yourdomain.com/api` and
   `NEXT_PUBLIC_API_MOCKS=false` for Production, then redeploy the website.

Production refuses to start if a required value is missing or still `CHANGE_ME`: secret
key, hosts, Redis, Arkesel, Resend or the from-address. It shows a message naming what's
missing.

## 9. How it's put together

```
config/            settings (base, development, test, production), URLs, Celery
apps/core/         base models (timestamps, soft delete, public ids), reference numbers,
                   error format, health checks, Ghana phone and date helpers, anti-spam
apps/accounts/     the user model (email or phone sign-in; no usernames)
apps/tenancy/      which school a request is for, and which database it uses
apps/audit/        audit log (who did what, when; never edited or deleted)
apps/messaging/    SMS (Arkesel) and email (Resend) with a message log and retries
apps/onboarding/   "Request to join" endpoint, model, confirmation SMS/emails, team alert
apps/contact/      Contact page endpoint, model, team alert
apps/console/      platform console: staff, roles, sign-in + authenticator, team, settings
apps/notifications/ in-app notifications and per-person email/SMS preferences
templates/emails/  email templates (text and HTML)
```

**One database per school.** The platform database holds the platform's own data:
schools, plans, join requests, contact messages and platform staff. From Phase 3, each
school gets its own database on the same PostgreSQL server (Render allows several databases
in one instance). `apps/tenancy/router.py` sends each app's tables to the right place, using
the lists in settings:

- `PLATFORM_APP_LABELS`: only in the platform database.
- `TENANT_APP_LABELS`: only in school databases.
- `SHARED_APP_LABELS`: in both. Users, the audit log and the message log are shared, so
  each school has its own.

`apps/tenancy/middleware.py` reads the school from the address
(`northbridge.yourdomain.com` → `northbridge`) and runs the whole request against that
school's database. The console API is never served on a school's address.

**Error format** (what the website's API client reads):

```json
{
  "code": "validation_error",
  "detail": "Please check the highlighted fields.",
  "contact": { "phone": ["Enter a Ghana phone number, like 024 813 5520."] }
}
```

Field errors are nested like the request body. Other errors have `code` and `detail` only
(`throttled`, `not_found`, `method_not_allowed`, `server_error`, ...).

**Spam protection on the public forms:**

- A hidden honeypot field and a minimum fill time: bots get a normal-looking reference,
  and nothing is saved or sent.
- Per-address rate limits: 5 join requests and 10 contact messages an hour, adjustable
  with `THROTTLE_ONBOARDING` and `THROTTLE_CONTACT`.
- A repeat join request from the same email for the same school within 24 hours returns
  the first reference and sends nothing new.

**Soft deletes.** Models built on `BaseModel` are hidden, not removed, when deleted
(`.delete()`); `.restore()` brings them back and `all_objects` sees everything. This
is what Settings → Recycle bin uses (section 23).

## 10. The platform console API (Phase 2)

The console's API is everything under `/api/v1/console/`:

- sign-in with a password and an authenticator code
- the onboarding pipeline (owners, stages, notes, demos, activity, export)
- notifications
- team & access
- the audit log
- platform settings

The design, security decisions and endpoint table are in
[`docs/phase-2-console.md`](docs/phase-2-console.md). Try the endpoints at `/api/docs/`.

**After updating the code**, create the new tables:

```powershell
python manage.py makemigrations   # new: console, notifications; changes: audit, onboarding
python manage.py migrate
```

**Create the first console user**, a Platform Super Admin. You need an authenticator app
on your phone: Google Authenticator, Microsoft Authenticator, 1Password or similar.

```powershell
python manage.py create_platform_admin
```

It asks for your details and a password, then shows a link and a key. Add them to the app
by scanning the link as a QR code, or by typing the key in. Then enter the 6-digit code to
confirm. Everyone else joins through **Team & access → Invite**, which emails them a setup
link.

**Locked out?** Both commands also work in Render's Shell:

- `python manage.py unlock_staff you@yourdomain.com` clears a lockout after failed
  sign-ins.
- `python manage.py reset_staff_two_step you@yourdomain.com` handles a lost phone: it prints
  a fresh setup link.

**Calling it from the console frontend:**

- The console forwards `/api/*` to this API, so cookies stay first-party.
- Send `X-CSRFToken` (from the `csrftoken` cookie, or from `GET auth/csrf/`) on every POST,
  PATCH, PUT and DELETE, including sign-in.
- Sign-in returns a fresh `csrf_token`. Use it from then on.

## 11. Schools and their databases (Phase 3)

Every school gets its own PostgreSQL database, `tenant_<subdomain>`, on the same server as
the platform database. Staff create schools from the console API; the background worker
creates the database, migrates it, seeds it and invites the school's first admin. The
design notes are in `docs/phase-3-schools.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: tenancy and school apps, audit summary field
python manage.py migrate
python manage.py migrate_schools  # brings every school database up to date
pytest
```

**Try it** at <http://localhost:8000/api/docs/> after signing in to the console API
(section 10) as a Developer or Super Admin:

1. `GET /api/v1/console/schools/options/` for the plans and choices.
2. `GET /api/v1/console/schools/check-subdomain/?slug=temaintl`.
3. `POST /api/v1/console/schools/` with `"draft": false`. Locally the job runs straight
   away, so the response already shows the finished setup. pgAdmin now lists a
   `tenant_temaintl` database, and the console prints the admin's invitation email.
4. Open `http://temaintl.localhost:8000/api/health/` in the browser: the request goes to
   that school. Suspend it (`POST .../suspend/`) and the same address answers
   `school_suspended`.

**Good to know:**

- **The database user must be allowed to create databases.** The local `postgres` user
  is. On Render, the first school you create shows a clear error at "Database created" if
  the user isn't; fix the permission and press Retry.
- **School addresses:** `<slug>.TENANT_ROOT_DOMAIN`. In production every subdomain is
  allowed automatically (`ALLOWED_HOSTS` gets `.yourdomain.com`). Point a wildcard DNS
  record (`*.yourdomain.com`) at the school app. Invitation links use
  `SCHOOL_URL_TEMPLATE`.
- **Accepting the invitation** (setting a password) is in the school API (section 12).
- **Changing models later:** migrations run on every school database at each deploy.
  Old code keeps serving while that happens, so change schemas in two steps: first add
  (new nullable columns, new tables), deploy; then remove what's no longer used in a later
  deploy. Never rename a column in one go.
- **A school whose migration failed** isn't served (it answers `school_updating`) until
  **Retry failed** succeeds: `POST /api/v1/console/databases/rollouts/<id>/retry-failed/`.
  `migrate_schools --strict` makes a deploy fail instead.
- **Backups:** Render's point-in-time recovery covers the whole server, so every school
  database. Per-school backups, restore and archiving were added in Phase 11 (§19).
- **Removing a school** isn't possible from the API, on purpose. Suspend it, then archive it
  (§19).

## 12. School sign-in, users and roles (Phase 4)

Each school's accounts, roles and sessions live in that school's own database, and the
school API (`/api/v1/auth/`, `/api/v1/me/`, `/api/v1/settings/`) only answers on the
school's address. The design notes are in `docs/phase-4-sign-in.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the access app, invitation fields, optional user email
python manage.py migrate
python manage.py migrate_schools  # adds the new tables to every school database
python manage.py seed_schools     # default roles, and an account for each school's first admin
pytest
```

`pytest` now also creates a second test database (`test_school_platform_school`) for the
school API tests, so your database user needs to be allowed to create databases (the local
`postgres` user is).

**Try it locally.** School addresses work in the browser as `<slug>.localhost:8000`, and
the API docs are served there too, so "Try it out" talks to that school:

1. Create a school in the console API (section 11). The admin's invitation email is printed
   in the terminal: copy the token at the end of its link.
2. Open `http://<slug>.localhost:8000/api/docs/` and run `GET /api/v1/auth/csrf/`, then
   `POST /api/v1/auth/invitation/accept/` with the token, a password (at least 10
   characters, with a number and a symbol) and `"accept_terms": true`. You're signed in.
3. Try `GET /api/v1/me/`, `GET /api/v1/settings/users/` and `POST
   /api/v1/settings/users/invitations/`. Sign out and back in with
   `POST /api/v1/auth/sign-in/`: if the admin has a phone number, you get a two-step code
   first (printed in the terminal), entered at `POST /api/v1/auth/two-step/verify/`.

**Good to know:**

- **Passwords:** at least 10 characters with a number and a symbol, not one of your last
  5, not too common and not too like your name or email. Changing it signs out your other
  devices.
- **Lockout:** 5 wrong tries for the same email or phone locks it for 15 minutes, whether
  or not the account exists. SMS codes: one per 30 seconds and 5 per hour per number.
- **Two-step verification** is required for Super Admins and School Admins (and for anyone
  whose invitation asked for it). With a phone number it's by SMS; without one, they're
  asked to set up an authenticator app after signing in.
- **What the logs keep:** codes and one-time links are never stored in the message log.
- **The school app** (the screens on each school's address) isn't built yet. The marketing
  site's sign-in page now finds real schools (with `NEXT_PUBLIC_API_MOCKS=false`) and hands
  over to the school's address once the school app exists.

## 13. Setup wizard and academic structure (Phase 5)

When a School Admin first signs in, `/api/v1/me/` says `setup.required: true` and the school
app opens the six-step wizard (design screens 03–08). The design notes are in
`docs/phase-5-setup.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the academics app, school profile fields, logo, wizard
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it locally** at `http://<slug>.localhost:8000/api/docs/`, signed in as the school's
admin (section 12):

1. `GET /api/v1/setup/` shows the steps. Work through `PUT /api/v1/setup/profile/`,
   `/academic-year/`, `/modules/`, then `POST /api/v1/academics/levels/template/` with
   `{"template": "ghana_basic"}` and `PUT /api/v1/setup/classes/`, then `/team/`.
2. `GET /api/v1/setup/review/` is the Review screen. `POST /api/v1/setup/launch/` with
   `{"confirm": true}` sends the team's invitations and finishes setup.
3. Add `"draft": true` to any step's body for "Save as draft": it saves without ticking the
   step off.

**Good to know:**

- **Modules are the school's choice** (wizard step 3 and Settings → Modules). Turning one off
  hides it and its roles straight away; its data and permissions are kept.
- **Logos** (PNG at least 512 × 512, or SVG; up to 1 MB) are kept in the school's database
  and served at `/api/v1/school/logo/`. SVGs with scripts or links are refused.
- **The SMS sender name** is saved for when Arkesel approves it; until then texts use the
  platform's sender ID.
- **Templates** for grade levels and classes are for setting up only. After launch, classes
  are changed one at a time (they'll hold students).
- **Profile changes** (name, type, contacts, region, town) are copied to the platform's
  record too, so the console and emails stay in step.

## 14. Students, staff, guardians and subjects (Phase 6)

The people screens (design 05/01–05/11) and subjects & teaching assignments (06/03). The
design notes are in `docs/phase-6-people.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the people app, subjects, per-person permissions
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it locally** at `http://<slug>.localhost:8000/api/docs/`, signed in as the school's
admin, after setting a current academic year and classes (section 13):

1. `POST /api/v1/students/` enrolls a student with their guardians. `GET /api/v1/students/`
   and `/students/stats/` are the list and its figures.
2. `POST /api/v1/students/import/` (an .xlsx or .csv) starts an import. Then `PUT` the
   column choices, `POST` fixes, and `POST .../run/` imports the ready rows in the
   background. `GET /api/v1/students/import/template/` downloads a template.
3. `POST /api/v1/staff/` adds a staff member. Give a `role` to invite them to sign in.
4. `POST /api/v1/subjects/template/` with `{"key": "ghana_basic"}` adds the GES subjects.
   `GET/PUT /api/v1/subjects/assignments/` is the class–subject–teacher table.
5. `POST /api/v1/guardians/invite/` texts guardians a link to the parent portal.

**Good to know:**

- **Who sees what follows the role's data scope.** Teachers see their own classes (the ones
  they are class teacher of or teach in). Parents see their own children, and students see
  only themselves. This applies to every list, profile and export.
- **Records are never deleted.** A transferred or withdrawn student stays, read-only, and can
  be restored. Their guardians lose the parent portal on the last day, unless they still
  have another child at the school.
- **Siblings share guardians:** a guardian is matched by phone number.
- **Health details** (allergies, conditions, doctor) are encrypted. They are only shown with
  the Health module on and the `health.view` permission.
- **Ghana Card and SSNIT numbers** are encrypted. They are masked for anyone who can't edit
  staff.
- **Imports run as a background job** on Render, so a big file can't time out a request.
  Locally, jobs run inside the request (section 6). Files can be up to 5 MB and 5,000 rows.
  Old `.xls` files are refused: save them as .xlsx first.
- **A class with students can't be deleted,** and neither can its level. Move the students
  first.

## 15. Timetable and attendance (Phase 7)

The timetable builder (design 06/04), taking attendance (06/05), attendance reports (06/13),
and the teacher dashboard's lessons and registers. The design notes are in
`docs/phase-7-timetable-attendance.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the timetable and attendance apps
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it locally** at `http://<slug>.localhost:8000/api/docs/`, signed in as the school's
admin. You need a current year, classes, and subjects with teachers first (sections 13–14).

1. `GET /api/v1/timetable/school-day/` shows the bell schedule: Monday to Friday, six
   lessons, break and lunch. Change it with `PUT`.
2. `POST /api/v1/timetable/classes/<class>/auto-fill/` fills a class's week, or place lessons
   one by one with `POST .../lessons/`. Then `POST .../publish/`.
3. `GET /api/v1/attendance/register/?school_class=<class>&date=<today>` is the register.
   `PUT /api/v1/attendance/register/` saves it; `"submit": true` submits it, which texts
   the guardians of absent students.
4. `GET /api/v1/attendance/reports/` is the reports page.

**Good to know:**

- **Teachers are never double-booked.** A lesson is refused if the teacher, or a named room
  such as "Lab 2", is already used by another class at that time.
  - A subject with no teacher, or a teacher on leave, is only a warning.
  - A double-booking found later (after a teacher change) blocks publishing until it's fixed.
- **Published timetables are what teachers, parents and students see.** Editing one starts
  the next version as a draft. Publishing that draft replaces the old version, and
  "Discard" throws the draft away.
- **The absence SMS goes once per student per register,** even if the register is corrected
  and submitted again. It goes to the primary guardian through Arkesel, with the school's
  phone number from its profile.
- **Registers can be corrected for 7 days** (a setting) by people with the
  `attendance.edit` permission. After that, only someone who sees the whole school (an
  admin) can change them.
- **How the rate is counted:** (present + late) ÷ (present + late + absent). Excused marks
  don't count for or against a student.

## 16. Exams, results and report cards (Phase 8)

Exams & assessments (design 06/06), the gradebook (06/07), report cards (06/08), the exam
timetable (06/14) and results approval (06/16). The design notes are in
`docs/phase-8-exams.md`.

**After updating the code, run on your PC:**

```powershell
pip install -r requirements-dev.txt   # new: reportlab, for report card PDFs
python manage.py makemigrations       # new: the exams app
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it locally** at `http://<slug>.localhost:8000/api/docs/`, signed in as the school's
admin. You need a grading scale, classes, subjects with teachers, and students first
(sections 13–14).

1. `POST /api/v1/exams/assessments/` adds an assessment, for example
   `{"name": "Class test 1", "kind": "class_test", "component": "class", "max_score": 10,
   "levels": ["<JHS 1 id>"]}`.
2. `GET /api/v1/exams/gradebook/?school_class=<id>&subject=<id>` is the gradebook. `PUT`
   saves scores, and `POST .../gradebook/submit/` sends them for approval.
3. `GET /api/v1/exams/approval/` is the approval list. `POST .../approval/approve/`
   approves sheets.
4. Once every subject is approved, `POST /api/v1/exams/report-cards/publish/` publishes the
   class's report cards. `GET /api/v1/exams/report-cards/pdf/?school_class=<id>` gives
   them as one PDF.

**Good to know:**

- **How totals are worked out:**
  - Each assessment counts toward the class score (30% on the GES scale), the exam (70%),
    or nothing.
  - Inside each part, assessments share its weight equally, unless one has its own weight.
  - "Absent" counts as 0. "Exempt" is left out.
  - A missing score leaves the total incomplete (no grade).
  - The grade and remark come from the class's grading scale.
- **Approved results are locked.** To change them, the head teacher sends the sheet back.
  If the class's report cards are published, they have to be unpublished first.
- **Who does what:**
  - Teachers enter scores only for the subjects they teach.
  - The class teacher writes the report card remarks.
  - Approving, publishing, and setting up the exam timetable need someone who sees the
    whole school (the head teacher or an admin).
- **Parents and students** see report cards and exam timetables only once they're
  published. Publishing can text each primary guardian (Arkesel), once per card.
- **Report card settings** (`/api/v1/exams/settings/`) set the head's title and name, and
  whether positions and attendance are printed.

## 17. Announcements, notifications, messages and templates (Phase 9)

Announcements (design 07/01, 07/02), the notifications centre (07/03), messages and group
chat (07/04, 07/05), and SMS & email templates (07/06). The design notes are in
`docs/phase-9-communication.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the communication app; notification events
python manage.py migrate
python manage.py migrate_schools
pytest
```

**On Render:** the worker's start command now includes `--beat`. A Blueprint sync picks this
up; otherwise set it under the worker's Settings → Start Command. Keep one worker instance.

**Try it locally** at `http://<slug>.localhost:8000/api/docs/`, signed in as the school's
admin:

1. `POST /api/v1/announcements/estimate/` shows how many people an audience reaches and the
   SMS credits it needs. `POST /api/v1/announcements/` with `"delivery": "now"` sends it.
   Use `"schedule"` with `scheduled_for` to schedule it.
2. `GET /api/v1/notifications/` is the bell. `GET/PUT /api/v1/notifications/preferences/`
   is "My notification settings".
3. `GET /api/v1/message-templates/` lists the automatic texts ("Student absent", "Report card
   ready"). Change them with `PATCH`, and use `POST .../test/` to send yourself a test.
4. Messages need the optional **Messaging** module (Settings → Modules). Then
   `POST /api/v1/messages/` starts a conversation and `GET /api/v1/messages/<id>/?after=<last
   message id>` fetches new messages.

**Good to know:**

- **Who can send what:**
  - The office (anyone who sees the whole school) can announce to anyone, by app, SMS or
    email.
  - Teachers can post to their own classes, in the app only.
  - Students and parents don't post announcements.
- **SMS go through Arkesel's bulk sending, and email through Resend batches.** Everyone gets
  their own copy, and nothing is sent twice even if a job is retried. The Reach panel shows
  the Arkesel balance, checked at most every 10 minutes.
- **Absence and report-card SMS now use the templates.** The school can change the wording,
  or turn "Send automatically" off.
  - A guardian with a portal account gets the channels they chose.
  - A guardian without one gets an SMS.
- **Who can message whom:**
  - Staff can message anyone.
  - Parents can message their children's teachers and the office, but never other parents.
  - Students can message their teachers.
  - Group chats are started by staff, and "Only admins can post" makes them one-way.
- **New messages come by polling:** the app asks for messages after the last one it has,
  every few seconds. Live push can come later.

## 18. Fees and payments (Phase 10)

Fee structures (design 08/11), term invoices (08/12), recording payments and receipts (08/02),
discounts and scholarships (08/13), defaulters (08/14) and the fees overview (08/01). Fees is
an optional module: turn it on in Settings → Modules. The design notes are in
`docs/phase-10-fees.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the fees app
python manage.py migrate
python manage.py migrate_schools
pytest
```

**On Render:** nothing new to set up. The daily late-fee job runs on the existing worker
(it already starts with `--beat`).

**Try it locally** at `http://<slug>.localhost:8000/api/docs/`, signed in as the school's
admin or an Accountant:

1. `POST /api/v1/fees/structures/` makes a fee structure for some grade levels and a term,
   with its items (tuition, ICT, PTA levy, feeding, bus). Set `"status": "active"` to use it.
   `POST .../copy/` copies it to another term.
2. `POST /api/v1/fees/discounts/` adds a sibling, staff-child or early-payment rule, or a
   scholarship for chosen students.
3. `GET /api/v1/fees/invoices/preview/` shows what generating would bill.
   `POST /api/v1/fees/invoices/generate/` makes the invoices in the background and texts each
   guardian.
4. `POST /api/v1/fees/payments/` records a payment. The guardian gets an SMS receipt, and
   `GET /api/v1/fees/payments/<id>/receipt/` is the PDF.
5. `GET /api/v1/fees/defaulters/` lists who owes. `POST /api/v1/fees/defaulters/remind/`
   texts them, and `PUT /api/v1/fees/invoices/<id>/plan/` records a promise to pay.

**Good to know:**

- **Money is exact:** amounts are stored and sent as decimals (`"1450.00"`), never floats.
  The app shows GH₵; SMS and PDFs say "GHS", because the cedi sign isn't a plain SMS
  character and isn't in the PDF font.
- **Generating is safe to repeat:** a student gets one live invoice per term, so running it
  again only bills students who were missed (new admissions, say).
- **Earlier balances move forward:** with "carry balances" on, what a student still owes from
  an earlier term becomes a "Balance brought forward" line, and the old invoice is marked
  carried. Cancelling the new invoice puts the debt back on the old one.
- **Siblings:** children who share a guardian are one family. The eldest pays the
  once-per-family items (PTA levy) and full fees, and younger siblings get the sibling
  discount.
- **Payments are reversed, never deleted.** A Mobile Money or bank reference can only be
  recorded once.
- **Receipts by SMS:** a guardian without a portal account gets an SMS (and an email if they
  have an address). A parent with an account gets the channels they chose, with SMS on by
  default.
- **Late fees:** if a structure has one, it's added once, the morning after the due date.
- **Online payments (a parent paying by MoMo in the app) are not built yet.** Payments are
  recorded by the school. The provider (Paystack, Hubtel…) is still to be chosen, and the
  payment code has a single place to plug it in.

## 19. Backups, restore and archiving (Phase 11)

Encrypted backups of every school database and the platform database, restores you can undo,
a weekly restore drill, archiving schools, and keeping the audit log for 7 years (console
screen 09). The design notes are in `docs/phase-11-backups.md`.

**After updating the code, run on your PC:**

```powershell
pip install -r requirements-dev.txt   # new: boto3 (for S3 / Cloudflare R2)
python manage.py makemigrations       # new: the backups app; the "restoring" status
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it locally.** Backups go to the `backups\` folder next to `manage.py`, encrypted with
a built-in development key. Nothing to set up:

```powershell
python manage.py backup_now --all        # every school and the platform
python manage.py backup_drill             # restores one into a scratch database, checks it
```

In the console API (`/api/docs/`): `GET /api/v1/console/backups/`, then
`POST /api/v1/console/backups/<id>/restore/` with `{"confirm_slug": "<subdomain>"}` (signed in
as a Platform Super Admin). Watch `GET /api/v1/console/restores/<id>/`, and undo it with
`POST .../undo/` within 7 days.

**On Render, before the next deploy** (production won't start until this is done):

1. **Create the bucket** (Cloudflare R2, free tier then ~US$0.015 per GB a month):
   Cloudflare dashboard → R2 → Create bucket → name `kenteedu-backups`, location hint
   *Europe*. Keep it private (no public access).
2. **Create an API token:** R2 → Manage API tokens → Create → *Object Read & Write*, for that
   bucket only. Copy the Access Key ID, the Secret Access Key, and the endpoint
   (`https://<account id>.r2.cloudflarestorage.com`).
3. **Render → Env Groups → api-shared:** set `BACKUP_S3_BUCKET` and
   `BACKUP_S3_ENDPOINT_URL`. `BACKUP_ENCRYPTION_KEY` is generated for you. **Copy it into
   your password manager now.** Without it, no backup can ever be read.
4. **Both services (web and worker) → Environment:** add `BACKUP_S3_ACCESS_KEY_ID` and
   `BACKUP_S3_SECRET_ACCESS_KEY`. A Blueprint sync asks for them.
5. **After the deploy:** console → Databases → "Backup all" (or
   `python manage.py backup_now --all` in the Render shell), then
   `python manage.py backup_drill`. If both succeed, nightly backups are working.

**Good to know:**

- **When things run:** nightly backups at 02:00 Ghana time. Housekeeping (retention, and
  dropping databases replaced by restores) runs at 05:40. The restore drill runs Sundays at
  04:10, and audit retention on the 1st of each month.
- **How long backups are kept:** the newest backup of each of the last 14 days, 8 weeks
  and 12 months. Manual and pre-restore backups are kept for 30 days. A school's final
  archive backup is kept until it's purged.
- **No `pg_dump` needed:** backups are made in Python, so they work the same on Windows and
  Render, whatever PostgreSQL version Render runs.
- **What a restore does:** puts the school in maintenance (503 "We're updating…"), takes a
  safety backup, and loads the chosen backup into a *new* database. It checks every
  table's row count, brings the database up to the current release, then switches the
  school over. Everyone signs in again. The old database stays for 7 days so you can
  undo.
- **Archiving** needs the school suspended first. It takes a final backup, restores it
  into a scratch database to prove it works, and only then drops the database. Unarchive
  brings the school back, still suspended, so you reactivate it on purpose. Purging
  deletes its backups for good, and only 90 days or more after archiving.
- **Disaster recovery** (the platform database itself is lost): see
  `docs/phase-11-backups.md` §6. `python manage.py restore_backup` loads any backup file
  into a new database without the console.
- **Render's point-in-time recovery stays on** as a second, independent safety net.

## 20. Term and year end (Phase 12)

Closing a term and starting the next (screen 06/12), promoting students at year end (05/08)
and printing student ID cards (05/12). The design notes are in `docs/phase-12-year-end.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: a term's closed date; promotion records
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it** in `/api/docs/`, signed in as the school's admin:

1. `GET /api/v1/academics/terms/<id>/close/` shows the checks: registers, grades, report
   cards, next term's fees invoices.
2. `POST` the same address with `{"force": true}` closes the term anyway. For the last term
   of the year, also send `next_year` (an existing draft year's `id`, or its name, dates and
   terms). The new year becomes current and the old one read-only.
3. `GET /api/v1/students/promotion/` previews class by class. Mark students with
   `PUT /api/v1/students/promotion/marks/` (`repeat`, `leave` or `promote`), then
   `POST /api/v1/students/promotion/` to run it.
4. `GET /api/v1/students/id-cards/?class=<id>` downloads the cards (PDF).

**Good to know:**

- **Closing locks the term:** its registers, scores, assessments, results approval and
  report card remarks can't change any more (409 `term_closed`). Publishing report cards
  still works. A School Admin can reopen the term while its year is current.
- **Carry over:** the next term's dates can be adjusted. Published timetables are copied
  into the next term, unless that class already has one there. "Keep class and subject
  teachers" is on by default; turning it off clears every teacher assignment so they can be
  redone.
- **Promotion runs once per year**, after the year's last term is closed.
  - Each class moves to the next grade level's class with the same section letter, and the
    top level graduates.
  - Repeating and leaving students are marked first. The "by results" rule makes
    students below a pass mark repeat, unless they're marked "promote".
  - Guardians get an SMS for promoted and graduated students, but not for repeating ones:
    the school tells those families itself.
  - **Undo** works until the new year has any attendance or results.
- **ID cards** are CR80 size, 8 to an A4 sheet or one per page for a card printer. Front,
  back, or both: backs are mirrored for duplex printing.
  - The QR code holds a signed token: `POST /api/v1/students/id-cards/check/` tells a real
    card from a copied or made-up one, for gate check-in later.
  - There are no photos yet (initials instead), until a file store is chosen.

## 21. Dashboards and reports (Phase 13)

The admin, teacher, parent and student dashboards (screens 04/01–05), a school calendar, and
Reports & analytics with scheduled reports (04/06). The design notes are in
`docs/phase-13-dashboards-reports.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: calendar events; scheduled reports
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it** in `/api/docs/`:

- `GET /api/v1/dashboard/` gives each person their own dashboard: admin (staff who see
  the whole school), teacher (other staff), parent (`?child=<id>` to switch child) or
  student.
- `GET /api/v1/academics/events/` shows what's coming up. Whole-school staff add events with
  `POST`.
- `GET /api/v1/reports/` lists the reports you may download. Then
  `GET /api/v1/reports/<key>/?term=<id>&class=<id>&output=csv|pdf` downloads one.
- `POST /api/v1/reports/scheduled/` emails a report weekly or monthly.
  `POST .../send-now/` sends it straight away, so you can check it.

**Good to know:**

- **Widgets follow permissions:** a widget only appears when the person's role may see it and
  its module is on.
  - With no optional modules on, the admin dashboard shows the "Core modules only" banner,
    academic tasks and "Add more when ready".
  - Library, health and behaviour widgets come with those modules.
- **The calendar fills itself in:** term starts, mid-term breaks, term ends and published
  exam timetables ("End-of-term exams begin") appear without being added. Each event has an
  audience: everyone, staff, parents or students.
- **Reports follow the role and its scope:**
  - Each report needs its module's *export* permission.
  - A teacher's class lists and attendance only cover their own classes.
  - Finance reports are for whole-school staff.
  - Every download is in the audit log.
- **Scheduled reports go out at 06:35** as a CSV attachment through Resend. The CSV is
  marked UTF-8, so Excel opens it cleanly. Each run checks again that whoever set it up may
  still see the report.

## 22. Platform billing (Phase 14)

What KenteEdu charges schools: Plans & pricing (02/07), Subscriptions & invoices (02/08),
invoice detail and Record a payment (02/14), the school's Settings → Subscription page
(09/07), Renew or change plan (09/08), and read-only mode (09/09). Schools pay online by
**Mobile Money or card through Paystack**, or by bank transfer. The design notes are in
`docs/phase-14-billing.md`.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: the billing app; plan and subscription fields
python manage.py migrate
python manage.py migrate_schools
pytest
```

**Try it** in `/api/docs/`:

- **Console:**
  - `GET /api/v1/console/billing/pricing/` shows the plans, the after-grace policy and the
    add-ons; `PUT` saves them ("Save pricing").
  - `GET /api/v1/console/billing/invoices/` lists invoices with the four cards.
  - `GET .../invoices/<number>/` shows one invoice. `POST .../payments/` records a payment
    (multipart, with an optional `proof` file). There's also `.../remind/`, `.../void/` and
    `.../pdf/`.
  - `GET /api/v1/console/billing/subscriptions/` lists subscriptions. `GET .../payments/`
    lists payments. `GET .../renewals/?from=&to=` is the renewal calendar.
  - `python manage.py shell -c "from apps.billing.tasks import run_billing; print(run_billing())"`
    runs the daily billing job by hand.
- **A school's address:**
  - `GET /api/v1/billing/` is Settings → Subscription.
  - `GET /api/v1/billing/quote/?plan=yearly&students=1248` is the order summary.
  - `POST /api/v1/billing/checkout/` pays (`method`: `momo`, `card` or `bank`). For Mobile
    Money and card it returns Paystack's `authorization_url` (or `access_code` for the
    Paystack popup). Afterwards, `POST /api/v1/billing/checkout/<reference>/verify/`.
  - Locally, payments are pretended: every checkout succeeds when it's verified.

**How billing works:**

- **A period is a term (Term plan) or three terms (Yearly plan),** taken from the school's
  own calendar. Its last day is the renewal date ("Renews 18 Dec").
- **The next invoice goes out 14 days before renewal.** It counts the students enrolled that
  day, attaches the PDF, and is due on the renewal date.
  - Reminders (SMS and email) go 7 days and 1 day before.
  - After the plan's grace period (14 or 30 days), the policy on 02/07 applies: read-only
    (the default), locked, or a reminder only.
- **Read-only** means everyone can still sign in, view, download report cards and export.
  - Every change answers 403 `school_read_only`, except renewing (`/api/v1/billing/`).
  - Scheduled announcements, scheduled reports and late fees pause.
  - `GET /api/v1/me/` carries `school.read_only` and a `billing_notice` for the banner.
- **Paying gives full access back at once.** Paystack payments count only after Paystack's
  verify API confirms the amount in GHS. The webhook and the browser's return only trigger
  that check, and every 15 minutes a job checks any checkout nobody came back from.
- **Switching plan** happens at renewal ("Switch at renewal"). A school paying late on
  another plan switches straight away. Anything already paid becomes a credit on the new
  invoice.
- **Money** is Decimal and goes out as strings. Invoices are `KE-2026-0315` and receipts
  `KR-2026-0042`.

**Paystack setup (when you're ready to take real payments):**

1. Open a Paystack Ghana business account and finish its compliance steps.
2. In Render, set `PAYSTACK_SECRET_KEY` and `PAYSTACK_PUBLIC_KEY` (test keys first:
   `sk_test_…`, `pk_test_…`).
3. In the Paystack dashboard (Settings → API Keys & Webhooks), set the webhook URL to
   `https://<your API address>/api/v1/billing/paystack/webhook/`.
4. In the console, add your bank details and company address under Plans & pricing, so
   bank-transfer invoices say where to pay.

Without a key, online payment is off: schools choose bank transfer and your team records
the payment in the console.

## 23. Settings: audit log, recycle bin and integrations

The last three Settings tabs on a school's address. Nothing new to migrate.

**After updating the code, run on your PC:**

```powershell
pytest apps/school/tests/test_settings_extras.py
```

**Try it** in `/api/docs/` (School · audit log, School · settings):

- **Audit log (09/05)** needs the `audit_log` permission (School Admins have it).
  - `GET /api/v1/settings/audit-log/?q=&who=&category=&since=&until=` lists events,
    newest first. `who` is a user's id or `system`; `category` is one of the `categories`
    the list returns. Addresses are always partly hidden (`102.176.x.x`).
  - `GET .../audit-log/people/` is the User filter. `GET .../audit-log/export/` downloads
    the same list as CSV (`audit_log.export`); the download is itself recorded.
- **Recycle bin (09/06)** is for staff who see the whole school with `settings` view (to
  look) and edit (to act).
  - `GET /api/v1/settings/recycle-bin/?q=&type=` lists what was deleted in the last 30 days:
    grade levels, classes, departments, subjects, grading scales, calendar events, roles,
    assessments, exam papers, fee structures, discounts, announcements and message
    templates. Item ids look like `class:<uuid>`.
  - `POST .../recycle-bin/restore/` and `.../purge/` take `{"items": [...]}` and answer
    `{"restored" | "deleted": [...], "failed": [{"id", "message"}]}`, so one bad item
    doesn't stop the rest.
  - A grade level comes back with the classes deleted with it. A class whose level is
    still deleted says "Restore its grade level, … first". A name that's been used again
    since says so. A scheduled announcement comes back as a draft.
  - Deleting for good refuses anything other records still use (a class with students'
    history, say), and never takes live records with it.
  - Every morning at 04:50 the worker deletes for good what's been in the bin 30 days
    (`apps.school.tasks.empty_recycle_bins`, in the beat schedule).
- **Integrations (09/12)**: `GET /api/v1/settings/integrations/` reports the Arkesel sender
  ID, this billing period's SMS credits and this month's SMS, the Resend sender, and that
  parents' online payments and Google/Microsoft sign-in aren't available yet.
  `POST .../integrations/test-sms/` (`settings` edit) sends a test SMS to you or to
  `{"phone": "024…"}`, at most one a minute.

## 24. Parents pay fees online

Parents pay an invoice by **Mobile Money or card through Paystack**, from their fees page.
The money goes through KenteEdu's Paystack account but is **split to the school's own
Paystack subaccount**, so it settles straight to the school's bank or Mobile Money account.

**After updating the code, run on your PC:**

```powershell
python manage.py makemigrations   # new: online payment setup and checkouts; Payment.online
python manage.py migrate
python manage.py migrate_schools
pytest apps/fees apps/school apps/billing
```

**Try it** (locally every payment is pretended, like platform billing):

1. As a School Admin, Settings → Integrations → Mobile Money & cards → Set up. Choose
   Mobile Money or a bank, the network or bank (`GET /api/v1/settings/integrations/payments/banks/?type=mobile_money`),
   the number and your password (`PUT /api/v1/settings/integrations/payments/`). That
   creates the school's Paystack subaccount; changing it later updates the same one, and
   every School Admin is told. `DELETE` turns online payment off.
2. As a parent, open an invoice: `GET /api/v1/fees/invoices/<id>/pay-online/` lists what
   can be paid (the balance, an early-payment price, the next instalment of a payment plan,
   or another amount when part payments are allowed). `POST` with `amount` and `method`
   (`momo` or `card`) returns Paystack's `authorization_url`.
3. Paystack sends the parent back to `/parent/fees/<invoice>?checkout=<reference>`, which
   calls `POST /api/v1/fees/online/<reference>/verify/`.

**How it works:**

- A payment counts only after Paystack's verify API confirms it in GHS. The parent's return,
  the webhook (the same URL as platform billing: references starting `KF-<school id>-` are
  routed to that school) and an hourly job (`apps.fees.tasks.check_online_payments`, at :20)
  all trigger the check; the payment is recorded once, with a receipt number and the usual
  SMS receipt, marked "paid online".
- Money that arrives for an invoice that can't take it (cancelled, or already paid at the
  office) is never dropped: the checkout is marked "needs the fees office", the fees staff
  are told, and it shows on the invoice and on Settings → Integrations.
- `FEE_PAYMENTS_PLATFORM_PERCENT` (default 0) is KenteEdu's share of each payment;
  `FEE_PAYMENTS_BEARER` (default `subaccount`) means the school pays Paystack's fee.

**Before going live:** your Paystack business must be approved for live payments in Ghana,
with split payments (subaccounts) available. Test with the test keys first; Paystack's
test Mobile Money numbers are in its documentation.

## 25. Class teachers and subject teachers

How Ghanaian schools work, now built in. A **class teacher** leads a class day to day and
takes its registers; a **subject teacher** teaches a subject in one or more classes. One
teacher can be both (class teacher of 6A, Maths teacher of 6B), and in understaffed schools
class teacher of more than one class. Each class has one class teacher (Classes → the
class's dialog).

| | Class teacher (of that class) | Subject teacher (in that class) | Whole-school staff |
| --- | --- | --- | --- |
| Sees the class, its list and timetable | Yes | Yes | Every class |
| Student profiles and guardians | Yes | Yes | Yes |
| Takes and corrects registers, sees attendance | Yes | No | Yes, standing in |
| Gradebooks | Every subject (enters only their own) | Their own subjects | All |
| Report cards and the class's results | Yes (writes the remarks) | No | Yes |

- Teachers see only the classes they lead or teach in: `GET academics/classes/` (each row
  with `mine`: class teacher, subjects taught), `GET academics/levels/` (only the levels
  that hold their classes), a class's page and its timetable. A class's page answers `access` (`class_teacher`,
  `subjects_taught`, `attendance`, `results`), and a student's profile `access`
  (`attendance`, `results`); the app shows tabs from it.
- A subject teacher opening a register gets 403 `not_class_teacher`, naming the class
  teacher. When whole-school staff take a register, it shows `stand_in: true` and the
  class teacher's name.
- Reports follow the same split: attendance, class performance, subject analysis and the
  broadsheet cover the classes a teacher leads; class lists and enrolment, the classes they
  lead or teach.

Tests: `pytest apps/attendance apps/exams apps/people/tests/test_class_teachers.py apps/timetable`.

## 26. Documents (M6)

Student files, staff files and the school library. The files live in their **own private
bucket** (not the backups one); the database only says what each file is and who may see
it. Downloads from the bucket are signed links that last 5 minutes
(`DOCUMENTS_LINK_SECONDS`), so a copied link stops working.

- **Locally:** nothing to set. Files go to `media/documents/` next to `manage.py` (not
  committed).
- **On Render, before turning on Documents for a school:**
  1. Cloudflare → R2 → Create bucket → `kenteedu-documents`, location hint *Europe*,
     private (no public access, no custom domain).
  2. Use the backups token if it covers both buckets, or create one more *Object Read &
     Write* token for this bucket.
  3. **Render → Env Groups → api-shared:** `DOCUMENTS_STORAGE=s3`,
     `DOCUMENTS_S3_BUCKET=kenteedu-documents`. The endpoint, region and keys default to the
     `BACKUP_S3_*` ones; set `DOCUMENTS_S3_ACCESS_KEY_ID` and
     `DOCUMENTS_S3_SECRET_ACCESS_KEY` only for a separate token.
- **Files allowed:** PDF, PNG, JPEG, Word, Excel and PowerPoint (checked from the file's
  first bytes), up to 10 MB (`DOCUMENTS_MAX_MB`).
- **Deleting:** a deleted document goes to Settings → Recycle bin; its file is removed from
  the bucket when the bin is emptied (30 days) or it's deleted for good.
- **Expiry reminders:** every morning at 07:35, 30 days before and on the day.
- **Photos** (students and staff, on profiles and ID cards) use the same storage, whether
  or not the Documents module is on: JPEG or PNG up to 5 MB, saved as a 480 px square JPEG.

Tests: `pytest apps/documents apps/people/tests/test_photos.py`.

## 27. Multi-Campus (M7)

For one school with several sites (Main, Kasoa, the Annex): one database, one
subscription, one academic year, grading and settings. Turn on **Multi-Campus** in the
console and Settings → Modules, then **Settings → Campuses**:

1. **Add the main campus first.** Every class goes on it.
2. **Add the other campuses and move their classes** (the Classes list on the same page).
   Class names must differ between campuses (JHS 1A at Main, JHS 1K at Kasoa): a class's
   students belong to its campus.
3. **Who sees which campus:** limit a campus head, its teachers and office to their campus.
   They then see only that campus's students, guardians, classes, staff, fees, registers,
   results, figures and reports. Everyone else sees the whole school.

- **The campus switcher** (top bar) narrows every page to one campus. It's a `campus`
  cookie the API reads on each request; "All campuses" clears it. Limited staff can only
  switch between their own campuses.
- **Fee structures** can be for one campus: a level has one active structure per campus
  each term (a structure for every campus can't sit beside a campus's own). Term invoices
  for every campus are made by the main office.
- **Announcements** can go to one campus's staff, parents and students. Limited staff can
  only post to their campuses.
- **Dashboards and reports** follow the campuses in force (the switcher, or the person's
  limits). Scheduled reports use the owner's limits.
- **Not campus-aware yet:** the optional modules (library, transport, hostel, inventory,
  documents, discipline, health) still show the whole school to the people who run them,
  and each campus has the same school day and term dates.

Tests: `pytest apps/campuses`.

## 28. Live updates and timetable PDFs (G2)

**Live updates.** New chat messages and notifications reach open browsers at once, over a
WebSocket, instead of waiting for the next poll.

- The school app's `/api` forwarding can't carry WebSockets, so the browser asks
  `GET /api/v1/live/ticket/` for a one-minute, single-use ticket and connects straight to
  `wss://api.<domain>/ws/live/?ticket=…`. Only the schools' addresses may connect
  (`LIVE_ALLOWED_ORIGINS`).
- A push only says *what changed* (`{"kind": "message", "conversation": 12}`); the browser
  then refetches over HTTP, so every permission check stays in the normal views.
- If the socket drops, the app reconnects with backoff and keeps polling (more slowly while
  connected), so nothing is lost when it's down.
- **Locally on Windows:** `python manage.py runserver` serves WebSockets too (Daphne is
  installed and listed first in `INSTALLED_APPS`). Without `REDIS_URL` pushes use an
  in-memory layer, which works while Celery runs eagerly in the same process. With a real
  worker, set `REDIS_URL` so the worker's pushes reach the web process.
- **On Render:** the web service now starts with
  `gunicorn config.asgi:application -k uvicorn_worker.UvicornWorker …` (see `render.yaml`),
  and `REDIS_URL` must be set on both the web service and the worker. Render's web
  services accept WebSockets with no extra setting; if you put Cloudflare in front of the
  API, keep WebSockets switched on there.
- To turn it off: `LIVE_ENABLED=false` (the ticket then has no address and the app just
  polls).

**Timetable PDF.** `GET /api/v1/timetable/pdf/` makes an A4 landscape PDF:

| Query | What you get |
|---|---|
| `?class=<id>` | one class's week |
| `?teacher=<id>` | one teacher's week |
| `?all=classes` / `?all=teachers` | every class or every teacher, one page each (whole-school staff only) |

Add `&term=<id>` for another term. Campus limits apply. In the app it's the **Print** menu
on the Timetable page.

Tests: `pytest apps/live apps/timetable/tests/test_pdf.py`.

## 29. Newsletters (G2b)

Schools write newsletters to their parents and staff (**Communication → Newsletters**, the
`newsletters` permission; sending is for whole-school staff), and KenteEdu writes to the
schools' admins from the console (**Communication → Newsletters**, `newsletters.view` /
`newsletters.manage`). Both use the same builder: heading, text (`**bold**`, `[links](…)`,
`- lists`), picture, button and divider blocks, a live preview, test sends, scheduling and a
report (sent, delivered, opened, clicked, bounced, unsubscribed, top links, who got it).

**Set up in Resend before sending (once):**

1. **A sending subdomain just for newsletters**, e.g. `news.yourdomain.com` (Resend →
   Domains → Add). Add the DNS records Resend shows (SPF, DKIM, and the MX for bounces).
   Promotional mail then never affects the delivery of password resets and invitations from
   your main domain. Make sure your root domain has a DMARC record (`_dmarc`, at least
   `v=DMARC1; p=none;`): Gmail and Yahoo require one for bulk senders.
2. **Turn on open and click tracking for that subdomain only** (Domains → the subdomain →
   Configuration). Keep it off for the transactional domain, so reset links aren't rewritten.
3. **A webhook** (Resend → Webhooks → Add endpoint):
   `https://api.yourdomain.com/api/v1/newsletters/resend/webhook/`, with the events
   *delivered, opened, clicked, bounced, complained, failed, suppressed*. Copy its signing
   secret (`whsec_…`).
4. **On Render** set `NEWSLETTER_FROM_EMAIL=news@news.yourdomain.com` (web service and worker)
   and `RESEND_WEBHOOK_SECRET=whsec_…` (web service). The production settings refuse a
   newsletter address on the same domain as `DEFAULT_FROM_EMAIL`.

Without `NEWSLETTER_FROM_EMAIL` newsletters can be written and previewed but not sent; without
the webhook secret they send, but the report has no opens, clicks or bounces.

**How it works:**

- Each copy is its own email with its own unsubscribe link, sent through Resend's batch API
  100 at a time (with an idempotency key per chunk, so a retried job never sends anyone a
  second copy). Each has `List-Unsubscribe` and `List-Unsubscribe-Post` headers, so Gmail's
  and Yahoo's own Unsubscribe button works in one click.
- The unsubscribe page is on the API's address (`/api/v1/newsletters/unsubscribe/<token>/`):
  it asks before unsubscribing (link checkers open links), offers "Subscribe again", and works
  whatever state the school's app is in. Unsubscribes are per sender: leaving one school's
  newsletter doesn't affect another's, nor KenteEdu's. Hard bounces and spam complaints are
  added to the same list. Newsletters only: account, fee and school-day messages still go.
- Pictures are uploaded to the documents storage (`DOCUMENTS_STORAGE`, R2 in production),
  made at most 1200 px wide, and served publicly at a random address so inboxes can load them.
- A school's newsletter shows the school's name, logo (PNG logos only: most mail apps don't
  show SVG), colours, address and reply-to (the school's email). It's sent from
  `School name <news@news.yourdomain.com>`.
- Scheduled newsletters go out from the worker's beat (every minute): restart the worker
  with `--beat` after deploying. A send that stops (Resend down for long) carries on by
  itself within half an hour.
- Locally every copy prints in the terminal like other emails; nothing needs setting up.

Tests: `pytest apps/newsletters`.

## 30. Console extras (G3)

Four tools on a school's page in the console (**Schools → a school**):

**Support sign-in** (`support.sign_in`: Super Admin and Support; only Super Admins when the
platform setting says so). Support writes why they need to look. With "Support sign-in needs
school approval" on (the default), the school's School Admins and Super Admins get the
request in the app and by email and answer it in **Settings → Support access**; an
unanswered request lapses after 2 hours. Approval gives one hour. **Open the school** makes a
one-time link (2 minutes) that signs that browser in to the school as
"Name (KenteEdu support)":

- **View only.** The support account sees what a School Admin sees, but anything other than
  reading is refused (`support_view_only`), and it can't export lists.
- A banner across the top says who it is and until when, with **Leave the school**.
- The school's admins can **End now** at any time, and so can support from the console.
- Every step is in both audit logs: the platform's and the school's.
- The account lives in the school's database only while a session is open. Between sessions
  it's hidden, so it never shows up in Users, staff lists, chats or notifications, and nobody
  can sign in to it.
- Settings → Support access also works while the school is read-only.

**School admins** lists the school's School Admins and Super Admins. **Reset password**
(`schools.reset_admin_password`: Super Admin and Support) sends them a link by email and SMS
(whichever they have) to set a new password within an hour, and signs them out everywhere at
once. KenteEdu never sees a password. Only do it when they've asked.

**Usage** shows:

- SMS this billing period against its allowance;
- students on roll against the number billed;
- staff, parent and student sign-ins (active, invited, used in the last 30 days);
- files (documents, photos, newsletter pictures, attachments) and the database size.

It's counted at most every 10 minutes; **Count again** recounts.

**Extend trial / grace** (on the Subscription card, `billing.manage`) adds 1–30 days, with a
reason, to either:

- the trial (its end date, the renewal date and the GH₵ 0 trial invoice move with it); or
- every unpaid subscription invoice's "pay by" date.

A school that billing made read-only or locked gets full access back at once. It all goes in
the invoice history and the audit log.

A beat task every 5 minutes closes finished support sessions: restart the worker with
`--beat`.

Tests: `pytest apps/support`.

## 31. Launch readiness (L1)

**The step-by-step guide to going live is [`docs/deploy-checklist.md`](docs/deploy-checklist.md)**:
accounts, buckets, Render, Vercel, DNS, Resend, Arkesel, Paystack, the first Super Admin,
the checks, the demo school and Sentry, in the order they depend on each other.

**Error monitoring (Sentry).** Off until `SENTRY_DSN` is set (web service and worker; the
worker also has `SENTRY_SERVICE=worker`). Errors from requests and background jobs are
sent with the service, the environment (`SENTRY_ENVIRONMENT`, default `production` on
Render) and the school's address where there is one. Nothing personal goes: no IP
addresses, cookies, request bodies or signed-in user, sensitive headers are dropped, and
tokens are cut out of addresses. Performance tracing is off unless
`SENTRY_TRACES_SAMPLE_RATE` is above 0. The three Next.js apps have their own DSN
(`NEXT_PUBLIC_SENTRY_DSN`, see the frontend's README).

**Check a deployment:**

```powershell
python manage.py check_deploy           # settings, databases, jobs, storage, the platform
python manage.py check_deploy --probe   # also tries the Resend, Arkesel and Paystack keys and the buckets
```

Each line is ✓, ! (works, but look at it) or ✗ (fix before launch), with what to do. It
exits with an error while anything is ✗, so it can run in a pipeline. The same list is in
the console at **Platform → System health** (`settings.view`), with "Try the providers'
keys" for the probes (kept for 5 minutes). "The worker's beat is running" turns ✓ within a
minute or two of the worker starting with `--beat`.

**Demo school:**

```powershell
python manage.py seed_demo                                  # Akwaaba Demo School at akwaaba-demo.<domain>
python manage.py seed_demo --slug demo-2 --name "Second Demo School" --students 200
```

A Ghanaian basic school (KG 1 to JHS 3) with students and guardians, staff, published
timetables, a month of registers, class tests and projects, this term's fees with part
payments, calendar events and announcements. It prints the sign-ins and their password:
`Akwaaba#Demo2026` on your own computer, a random one anywhere else (or your `--password`).
Demo sign-ins have no phone number, so they're never asked for a texted code. Every demo phone number starts `+23320000`
and every demo email ends `@example.com`: SMS, emails and newsletters to those are **never
sent** (the message log says "demo (not sent)"), wherever the demo data is used.

Tests: `pytest apps/core apps/school/tests/test_demo.py`.

## 32. Phone notifications and offline (P1)

The school app is now an installable app (a PWA): "Install" in Chrome, Edge and Samsung
Internet, or Share → **Add to Home Screen** on iPhone and iPad. It's named after the school,
with the school's colour and first letter as its icon.

**Phone notifications (Web Push)** are a fourth channel next to in-app, SMS and email:

- Everyone chooses **Phone** per event in *My notification settings* (it follows in-app
  until they change it), and turns it on for each device with **Turn on for this device**.
  On iPhone and iPad it only works in the app opened from the Home Screen (iOS 16.4+).
- notify() sends a push for every in-app notification whose settings say Phone, as a
  background job (`communication.tasks.send_push`, 100 people a job). Chat messages and
  announcements push too; a newer chat message replaces the older one on the phone.
  Absences, the bus, exeats, sick bay and chat wake the phone at once; the rest wait for a
  good moment.
- A subscription belongs to the device's sign-in (`PushSubscription.device`), so signing out
  stops it, and the next person on a shared phone gets nothing until they turn it on.
  Subscriptions the push service says are gone are deleted; others after 5 failures.
- The API only posts to the real push services (Google, Mozilla, Apple, Microsoft) over
  https. Payloads carry the title, a short body, the page to open and the school's name.
- Set up once:

  ```powershell
  python manage.py generate_push_keys
  ```

  Put the printed `WEB_PUSH_PRIVATE_KEY` in `.env` (and on Render: web service **and**
  worker), and keep a copy in your password manager. Never replace it once people use push:
  every phone would have to turn it on again. `WEB_PUSH_CONTACT` defaults to
  `mailto:` + `SUPPORT_EMAIL`. `check_deploy` shows whether push can be sent.
- `GET/POST/DELETE /api/v1/notifications/push/` (this device's status, turn on, turn off) and
  `POST notifications/push/test/` (3 tests per 10 minutes). Both work while read-only.

**Offline registers and scores.** Teachers can take registers and enter gradebook scores
with no connection:

- The app keeps, per person, in the browser's own storage (IndexedDB): who's signed in,
  today's register for each class they take (and so the class list for other days), and
  their gradebooks. It's refreshed once a day while online.
- Saving without a connection keeps the register or the scores on the phone and sends them
  when the connection is back (on start, when back online, when the app comes to the front,
  and every minute while something waits). **Changes on this phone** (`/changes`) lists them.
- Registers send `base_updated_at` (the register as the phone last saw it): if someone else
  changed it meanwhile, the API answers 409 `register_changed` and the teacher chooses
  **Keep mine** (sent again with `force`) or **Keep the school's**. A resend of what's
  already there changes nothing and texts nobody twice. A register taken offline for an
  earlier day sends no absence SMS.
- Scores send `base_value`/`base_mark` for each cell: a cell someone else changed comes back
  in `conflicts` (not saved) and the teacher picks per cell; the others are saved.
- **Sign-out deletes** everything kept on the device for that person (after a warning when
  something hasn't been sent), and so does not opening the app on that device for 7 days.
  The API is never cached by the service worker; it only keeps the app's code and the pages
  that open offline (registers, gradebook, changes, dashboard).

Run `python manage.py makemigrations notifications communication` for the new
`NotificationPreference.push` and `PushSubscription`, then `migrate` and `migrate_schools`.

Tests: `pytest apps/communication/tests/test_push.py apps/attendance apps/exams`.

## 33. Closing the gaps (G4)

**The console's "2-step for school admins" now applies.** While it's on (the default),
School Admins and Super Admins need two-step verification at every school, whatever the
school's roles say. While it's off, each school decides per role: **Settings → Roles &
permissions → Require two-step verification** (`requires_two_step` on `PATCH
settings/roles/<key>/`; a role's `two_step_forced` says when KenteEdu's rule holds it on,
and turning it off then answers 409 `two_step_forced`). The rule is read from the platform
database and cached for a minute (`apps/access/platform_rules.py`); if it can't be read,
two-step is required. The Super Admin role can't be changed, so it always needs two-step.

**One person's permissions.** On a staff member's **Access & role** tab, "Change what they
can do" gives or takes away single permissions on top of their role (`extra_permissions`
and `removed_permissions` on `PATCH staff/<id>/`, which the API already kept). It needs
both Users (edit) and Roles & permissions (edit); nobody changes their own, and the Super
Admin's can't be changed. It applies from the person's next page: they're no longer signed
out.

**Students list.** Each row now has this term's **attendance** rate (with
`attendance.view`) and **fees owing** on issued invoices (whole-school staff with
`fees.view`, Fees on); the list's `columns` says which the person gets. The office can tick
students and **Message guardians**: it opens New announcement for a new audience,
`guardians` (the guardians of chosen students, up to 500; `students` on the announcement),
with the usual channels, estimate, scheduling and record. Only whole-school staff can send
it, and only for students they can see.

**Multi-Campus in the optional modules.** For a campus-limited office (or with the campus
switcher), the records about people now follow the campuses in force:

| Module | Limited to the campus | Stays the school's |
| --- | --- | --- |
| Discipline | records | incident types |
| Health | sick-bay visits, alerts | |
| Library | loans, the borrower search | the catalogue and copies |
| Transport | riders (the crew still sees its whole bus) | routes, vehicles |
| Hostel | boarders, exeats (house staff still see their house) | hostels, rooms |
| Inventory | issues to students and staff, staff requests | stock, assets |
| Documents | student files, staff files | the library |

The dashboard's tiles count the same way. A member of staff belongs to a campus when their
sign-in is limited to it; staff with no limit (or no sign-in) show at every campus.

Run `python manage.py makemigrations communication` (the announcement's `students`), then
`migrate` and `migrate_schools`.

Tests: `pytest apps/access apps/people apps/communication apps/campuses`.

## 34. Security review (3 Dec 2026)

A review of the whole codebase. What it changed, and why:

| Area | Before | Now |
| --- | --- | --- |
| Permissions per HTTP method | A view that listed permissions for some methods let **anyone signed in** use a method it didn't list. `PATCH students/<id>/guardians/` (a handler inherited from the student view) changed a student without `students.edit`. | An unlisted method answers **405** for everyone (`apps/core/methods.py`, used by the school and console permission classes). A test walks every route and checks the lists. |
| Django admin | On at `/admin/` everywhere, with a password alone: no authenticator code, no lockout. A Platform Super Admin's password was enough for the whole database. | Off unless `DJANGO_ADMIN_ENABLED=true` (on by default locally). To use it in production, also set `ADMIN_URL` to a path nobody would guess, and turn it off again afterwards. |
| CORS | Cross-origin calls from the website's origin could carry cookies. | `CORS_ALLOW_CREDENTIALS` is off: the website's forms need no session. The console and school apps call `/api` on their own address, so they're unaffected. The frontend client now sends cookies to its own origin only. |
| API answers | No caching or CSP headers. | `Cache-Control: no-store` unless a view chooses otherwise, and JSON carries `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` (`apps/core/middleware.py`). |
| Photos and newsletter pictures | A small file claiming to be enormous could use up the server's memory when decoded. | Checked from the header before decoding: JPEG or PNG only, at most 40 megapixels (`apps/core/files.py`). |
| Downloaded file names | Written into the header as typed. | `Content-Disposition` is built by Django (quotes, accents and other scripts encoded the standard way); documents open in the browser only when they're a PDF or a picture. |
| SVG logos | A list of forbidden parts that an encoded spelling (`&#106;avascript:`) could get past. (They were, and are, also served with a sandboxing CSP.) | The check also runs on the decoded text and covers entity tricks, stylesheets, external `url(...)` and animations that rewrite a link. |
| Attachments | Any uploaded file's id could be attached to a message or announcement. | Only by the person who uploaded it. |
| Phone notifications | A link starting `//` counted as "inside the app". | Only single-slash paths, checked by the API and again by the service worker, which never opens another site. |
| Demo school | One published password; the head's two-step code went to a made-up number, so the head could never sign in. | A random password outside `DEBUG` (printed once), and demo sign-ins have no phone number. |
| Unsubscribe page | No CSP. | Nothing may load or run, no framing, the signed link is never sent on as a referrer. |
| Background jobs | Serializer left to Celery's default. | JSON only, stated in the settings. |
| Production start-up | Any `SECRET_KEY` accepted. | Refuses a short or development key. |
| CI | Default token permissions. | `contents: read` only (both repositories). |

Checked and left as they were, because they were already right: constant-time comparisons
for codes, tokens and webhook signatures; one-time links stored as hashes; CSRF on every
sign-in step; rate limits and lockouts; SQL built with identifiers, never string
formatting; every PDF's text escaped; CSV exports safe against formula injection; spreadsheet
imports that refuse a DOCTYPE and oversized archives; session keys cycled at sign-in.

**Known and accepted for now:** the three Next.js apps' `script-src` allows inline scripts,
because Next.js needs a per-request nonce to do without them, which makes every page
dynamic. It should be tightened with nonces, tested in a real build, before launch.

Tests: `pytest apps/core apps/school/tests/test_logos.py apps/people apps/communication`.

**Fix (4 Dec 2026): live updates dropping every few seconds with Redis.** With `REDIS_URL`
set, the log filled with `redis.exceptions.TimeoutError: Timeout reading from localhost:6379`
and each WebSocket reconnected about every 5 seconds. redis-py 8 gives every connection a
5-second read timeout, and channels_redis waits on Redis for exactly 5 seconds at a time, so
the read gave up just as Redis answered. The channel layer now sets its own read timeout of
30 seconds (`LIVE_REDIS_SOCKET_TIMEOUT`), with a health check every 25. The same fault would
have hit Render, where Redis is always on.

## 35. Chat like a chat app (C1)

Messages now behave the way people expect from WhatsApp and the like. Everything stays inside
the school's own database, and the rules about who may message whom haven't changed.

| Feature | How it works |
| --- | --- |
| Typing… | The browser says "typing" over the live connection at most every 3 seconds; the API passes it only to people in that conversation, at most once every 2 seconds (`apps/live/consumers.py`). Nothing is stored. |
| Ticks | One grey tick: the API has it. Two grey: it reached their app (any fetch of the list or the counts). Two green: they opened the conversation (chosen 4 Dec 2026; WhatsApp uses blue). Groups show "Read by 2 of 5". |
| Online and last seen | Each live ping (25 s) or opened conversation marks you as seen; online means seen in the last 70 seconds (`services/chat_people.py`). |
| Privacy | My profile → Chat: read receipts and last seen, on until turned off. Turning one off also hides other people's from you. |
| Instant sending | The message shows at once with a clock. With no connection it waits in the offline outbox and goes when the connection is back. `client_id` makes a retried send harmless. |
| Reply, edit, delete | Reply quotes the message. Edit for 15 minutes ("edited" shows). Delete for everyone for 24 hours; a group's admins can remove any message. **The original text is kept in the audit log** (`communication.message_edited` / `message_deleted`). |
| Reactions | 8 emoji, one per person per message. |
| @mentions | In groups. A mention reaches you even in a muted group. |
| Forward, copy, pin | Forward to up to 5 conversations (only ones you can post in). One pinned message per conversation: a group's admins, or either person in a direct chat. |
| Photos and voice notes | Photos show in the chat (a 480 px JPEG copy is made on upload; tap for full size). Choosing a photo (attach, paste or drop) shows a preview above the box, which becomes "Add a caption…"; the caption is the message's text and can be edited for 15 minutes ("Edit caption"). Voice notes are recorded in the browser (WebM/Opus, or MP4 on iPhone), up to 2 minutes and 2 MB. |
| Link previews | The title and description of the first link, fetched by a background job (`tasks.fetch_link_preview`). Public web pages only: http/https on ports 80/443, every address the name resolves to must be public, the connection goes to the checked address, at most 3 redirects (each checked), 4-second timeouts, 512 KB, no pictures (`services/links.py`). Schools can turn it off. |
| Search | In a conversation, and across all of them from the list's search box. A result opens the conversation at that message. |
| Mute, archive | Mute for 8 hours, a week or always: no notices, and it leaves the Messages badge. Archived conversations come back when someone writes, unless muted. |
| Quiet hours | 21:00–06:00 unless you change it. Chat doesn't buzz your phone or send SMS/email then (the bell still updates). Messages from the office (staff who see the whole school) still come through. |
| "New messages" | A line where you'd read up to, and a "jump to latest" button with a count when you've scrolled up. |
| Message requests | A parent's or student's **first** message to a member of staff waits under **Message requests**. The sender sees one grey-then-two-grey ticks, never green, until it's accepted. Replying accepts it. Declined: the family can't write again in it, but the member of staff can. |
| Report to the school | Any message from someone else. Staff with **Messages: delete** (School Admins by default) get it in Messages → Reports, see it with five messages either side, and remove it or close it. Opening and reviewing a report is audited. |
| Office hours | Settings → Chat. Families see them in their conversations with staff. |
| Retention | Settings → Chat, 2 years unless changed (or keep everything). Nightly at 03:10 (`purge_old_messages`), older messages go, with files no longer attached to anything and reviewed reports. Messages with an open report stay. |

**New API addresses** (all under `/api/v1/messages/`): `search/`, `preferences/`,
`settings/`, `reports/`, `reports/<id>/`, and per conversation `settings/` (mute, archive),
`request/` (accept, decline), `pin/`, `presence/`, `search/`, and per message `/` (PATCH
edit, DELETE delete), `reactions/`, `forward/`, `report/`. Attachments: `kind=voice` with
`duration`; `?size=thumb` for a photo's small copy.

**New database tables and fields** (run `makemigrations communication notifications`, then
`migrate` and `migrate_schools`): `MessageReaction`, `MessageReport`, `ChatPreference`,
`ChatSettings`; reply, mentions, client id, edit and delete times and link preview on
messages; status, requester and pinned message on conversations; delivered, muted and
archived on participants; size, thumbnail and duration on attachments.

**Frontend:** `apps/school/src/features/messages/` (`conversation.tsx`, `bubble.tsx`,
`composer.tsx`, `sending.ts`, `voice.ts`, `message-dialogs.tsx`, `reports-page.tsx`),
`features/live/` (typing), My profile → Chat, Settings → Chat. The school app's CSP allows
`media-src 'self' blob:` and its Permissions-Policy allows the microphone on its own address.

**Restart the worker with `--beat`**: two new jobs (link previews, retention).

Tests: `pytest apps/communication apps/live`.

**Also fixed while running the whole test suite for the first time (4 Dec 2026):**

- Fees: confirming an online payment failed on PostgreSQL (`FOR UPDATE cannot be applied
  to the nullable side of an outer join`). The checkout row alone is locked now.
- Discipline: adding an incident type before anyone opened the list stopped the default
  types being created.
- Support access: approving KenteEdu's request failed looking up the staff member's name in
  the school's database.
- Roles: turning off "requires two-step" for School Admins wasn't refused when KenteEdu
  requires it and the box was already off.
- Four tests expected the wrong error code or header (`validation_error`, never-cache), and
  the console newsletter test signed in against the wrong database.

## 36. Group notices and each school's own SMS sender ID (7 Dec 2026)

### Being added to a group chat

People now hear about a group the moment they're put in it, not only when the first message
arrives: **"Ama Owusu added you to JHS 2 Parents"** on the bell and the phone (and SMS or
email if they've turned those on for New message). It's sent when a group is started and when
someone is added later, to the people added only, never to the person who added them.

- It's a **New message** notice for the group, so it follows the same setting, and the
  group's next message updates it in place rather than adding a second line. Opening the
  group clears it.
- A first message typed while starting the group goes in the same notice ("added you" with
  the message under it).
- Quiet hours keep it to the bell, unless the office (whole-school staff) added them.
- Someone added back after leaving gets a fresh notice, and their old mute and archive are
  cleared, so the group isn't hidden from them.
- Everyone's open app refreshes the conversation list straight away (the live connection).

Code: `apps/communication/services/chat.py` (`start_group`, `add_people`, `_tell_added`).
Tests: `apps/communication/tests/test_group_notices.py`.

### Each school's own SMS sender ID

Parents see the school's name on its texts ("AKWAABA SCH") instead of the platform's
(`ARKESEL_SENDER_ID`, e.g. "KENTEEDU"). Ghana's networks (MTN first) only deliver from
sender IDs registered on the SMS account, and Arkesel has no API for registering one, so:

1. **The school asks.** Settings → Integrations → SMS sender ID (School Admins). A name is
   suggested from the school's ("Akwaaba Demo School" → "AKWAABA SCH"). 3–11 letters,
   numbers and spaces, at least one letter; not a network's, the government's, a bank's,
   the platform's or another school's (compared without spaces and in capitals).
2. **The platform team registers it on Arkesel's dashboard**, waits for the networks
   (usually a few working days), then approves it in the console: **Communication → SMS
   sender IDs** (`schools.manage`; the sidebar counts what's waiting). Or says why not;
   the school sees the reason. The team is told about each request (New: "SMS sender ID
   requests", on the bell); the school's admins are told about each answer (bell and email).
3. **From then on, every SMS sent for the school uses its name**: notifications, absence and
   fee texts, announcements, sign-in codes and the test SMS. Platform messages (invoices,
   onboarding, invitations) keep the platform's.

**A text is never lost to a sender problem.** Until a name is approved, after it's withdrawn,
and whenever Arkesel refuses it while sending, the platform's name is used. If Arkesel
refuses an approved name (deregistered, blocked by a network), the same message goes again at
once under the platform's name, the school's name is **paused**, and the team and the school
are told. The team resumes it in the console once it's fixed on Arkesel. Each SMS in the
message log now records the sender it went out under (`MessageLog.sender`).

To change its name, a school asks again: the old one keeps working until the new one is
approved. It can also go back to the platform's name any time.

The **SMS sender name** box in Settings → General is gone: it was saved but never used for
sending, and nothing checked it with the networks. A school that had typed one there asks in
Integrations.

| Where | Address |
| --- | --- |
| School | `GET`/`POST /api/v1/settings/integrations/sms-sender/`, `DELETE …/request/` (withdraw), `DELETE …/current/` (back to the platform's) |
| Console | `GET /api/v1/console/sender-ids/?status=pending\|paused\|approved\|rejected\|all&q=`, `GET …/summary/`, `POST …/<id>/approve/`, `…/reject/` (`note`), `…/resume/` |

Code: `apps/tenancy/sender_ids.py` (rules and workflow), `apps/tenancy/sender_id_views.py`,
`apps/messaging/services.py` (`send_sms(sender=, on_sender_refused=)`), and the school's
`send_school_sms` job and announcements, which now send through `send_for_school`.
Frontend: `apps/school/src/features/settings/sender-id-card.tsx`,
`apps/console/src/features/sender-ids/`. Tests: `apps/school/tests/test_sender_ids.py`.

**Database changes** (run on your PC, then commit the migration files):

```powershell
python manage.py makemigrations tenancy messaging school
python manage.py migrate
python manage.py migrate_schools
```

New: `tenancy.SenderId`. Changed: `MessageLog.sender` (both databases); `SchoolProfile`
loses `sms_sender_name` (school databases).

## 37. Chat wallpapers (7 Dec 2026)

As on WhatsApp, every chat has a picture behind its messages, and people can change it.

- **Defaults.** Everyone sees **School doodles** (books, pencils, stars in faint lines on
  cream) until they choose. A School Admin can pick another default for the whole school in
  **Settings → Chat → Default wallpaper**.
- **Choices.** 4 patterns (School doodles, Kente, Waves, Dots), 9 colours (Sand, Mint, Sky,
  Lilac, Blush, Sage, Slate, Night, Plain) and **your own photo** (JPEG or PNG up to 10 MB;
  the API scales it to 1920 px and re-encodes it, which also drops the camera's location
  data). Only its owner ever sees their photo.
- **For all my chats** in **My profile → Chat → Chat wallpaper**, or **for one chat** from
  its ⋮ menu → **Wallpaper**. A chat shows its own, else the person's default, else the
  school's. **Darken the wallpaper** (0–60 %) applies to all their chats.
- Names, times and ticks drawn on the wallpaper switch to light text on dark colours, on a
  photo and when darkened 35 % or more. "New messages", "No messages yet" and "Show earlier
  messages" sit on white pills so they read on any wallpaper.
- Removing the photo puts every chat that showed it back to the default.

| Where | Address |
| --- | --- |
| Mine | `GET`/`PUT /api/v1/messages/preferences/` (`wallpaper`, `wallpaper_dim`; read-only `wallpaper_photo`, `school_wallpaper`) |
| My photo | `GET`/`POST`/`DELETE /api/v1/messages/preferences/wallpaper/photo/` |
| One chat | `PATCH /api/v1/messages/<id>/settings/` (`wallpaper`; `""` = my default) |
| School | `GET`/`PUT /api/v1/messages/settings/` (`default_wallpaper`) |

The app draws the patterns (`apps/school/src/features/messages/wallpapers.ts`); the API
keeps only the choices (`apps/communication/services/wallpapers.py`, `rules.WALLPAPERS`). A
new pattern goes in both lists. Tests: `apps/communication/tests/test_wallpapers.py`.

**Database changes**: `ChatPreference.wallpaper`, `ChatPreference.wallpaper_dim`,
`Participant.wallpaper`, `ChatSettings.default_wallpaper` and the new `ChatWallpaperPhoto`
(school databases):

```powershell
python manage.py makemigrations communication
python manage.py migrate_schools
```

Also fixed: the sender ID dialog (Settings → Integrations → **Use your school's name**)
couldn't scroll on a short desktop window. Every dialog now passes the height through a
form placed directly inside it, so the same mistake can't recur.

## 38. What's next

- Launch: work through `docs/deploy-checklist.md`, then watch Sentry and System health.
- Before launch: nonce-based `script-src` in the three apps (section 34).

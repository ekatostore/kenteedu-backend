# KenteEdu API

KenteEdu is a school management platform built for schools in Ghana. A school signs up and gets its own address (`yourschool.kenteedu.com`). Head teachers, teachers, the bursar, parents and students all sign in there, each seeing what their role allows.

The platform covers the everyday running of a school:

- **Students, staff and guardians**: admissions, class lists, Excel import, ID cards and parent accounts.
- **Timetable and attendance**: a timetable builder that won't double-book a teacher, morning registers, and an automatic SMS to parents when a child is absent.
- **Exams and report cards**: gradebooks with GES grading, approval by the head, positions and remarks, and printable report cards.
- **Fees**: fee structures, invoices, discounts, receipts and defaulter lists. Parents can pay with Mobile Money or card through Paystack.
- **Communication**: announcements by SMS (Arkesel) and email (Resend), WhatsApp-style chat between staff and parents, newsletters and phone notifications.
- **Optional modules**: library, transport, hostel, inventory, discipline, sick bay, documents and multiple campuses. Each school turns on the ones it needs.
- **The platform console**, for the KenteEdu team: join requests, setting up new schools, billing per student per term, backups and restores, support sign-in and schools' SMS sender IDs.

This repository is the backend: a Django REST API that serves all of the above. The three web apps (the marketing site, the school app and the console) live in the [frontend repository](https://github.com/ekatostore/kenteedu-frontend).

## How it's put together

- **One API, many schools.** The platform has one database of its own (schools, plans, billing, the team). **Each school gets its own PostgreSQL database**, created automatically when the school is set up. The API works out which school a request is for from the address it came in on, then runs the whole request against that school's database.
- **Background jobs** (sending SMS and email, generating invoices, nightly backups, reminders) run on Celery with Redis. On your own computer they run straight away inside the request, so you don't need either.
- **Live updates** (chat messages, typing, notifications) go over a WebSocket served by Django Channels.

**Stack:** Python 3.13, Django 6.1, Django REST Framework, PostgreSQL, Celery and Redis, Channels, Arkesel (SMS), Resend (email), Paystack (payments). Hosted on Render.

## Running it on your computer

You'll need:

- **Python 3.13**. On Windows, use the python.org installer and tick "Add python.exe to PATH".
- **PostgreSQL 16 or newer**. On Windows, the EDB installer includes pgAdmin; remember the password you give the `postgres` user. On a Mac, `brew install postgresql@17` works well.
- **Git**.

Redis isn't needed for everyday development.

The commands below are for PowerShell on Windows. On macOS or Linux, the differences are noted.

### 1. Get the code and make a virtual environment

```powershell
git clone https://github.com/ekatostore/kenteedu-backend.git school-platform-api
cd school-platform-api
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
```

On macOS or Linux: `python3.13 -m venv .venv` and `source .venv/bin/activate`.

If PowerShell says running scripts is disabled, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once and try again. Your prompt starts with `(.venv)` when the environment is active. Activate it in every new terminal.

### 2. Install the packages

```powershell
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

### 3. Settings

```powershell
copy .env.example .env
```

(`cp .env.example .env` on macOS or Linux.)

Open `.env` and change two things:

- `DATABASE_URL`: put in your PostgreSQL password, e.g. `postgres://postgres:YOUR_PASSWORD@localhost:5432/school_platform`. With Homebrew on a Mac it's usually your Mac username and no password: `postgres://YOUR_USERNAME@localhost:5432/school_platform`.
- `ONBOARDING_ALERT_EMAILS`: your own email address.

Everything else already works locally. The comments in `.env.example` explain each setting.

### 4. Create the database

In pgAdmin, right-click **Databases → Create → Database** and name it `school_platform`. Or from a terminal:

```powershell
& "C:\Program Files\PostgreSQL\17\bin\createdb.exe" -U postgres school_platform
```

(`createdb school_platform` on macOS or Linux. Change `17` to your version.)

The database user in `DATABASE_URL` must be allowed to create databases, because each school gets its own. The `postgres` user can.

### 5. Create the tables

```powershell
python manage.py migrate
```

### 6. Create your console account

This is your sign-in for the platform console, the team's side of the app:

```powershell
python manage.py create_platform_admin
```

It asks for your email, name and password, then shows a key. Add the key to an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password…) and type in the 6-digit code it shows, to prove it's set up. The console asks for a fresh code each time you sign in.

### 7. Add a demo school (recommended)

```powershell
python manage.py seed_demo
```

This takes a few minutes. It sets up **Akwaaba Demo Academy** at the subdomain `akwaaba-demo`, with its own database, 420 students with guardians, staff, timetables, a month of attendance, test scores, fees and payments. Every demo account uses the password `Akwaaba#Demo2026`. When it finishes, it lists the accounts it made, for example:

| Role | Email |
| --- | --- |
| Head teacher | `akua.quaye@example.com` |
| Parent | `aba.amoah@example.com` |

The demo's phone numbers and email addresses are made up, and nothing is ever sent to them, even after you connect real SMS and email.

### 8. Start the API

```powershell
python manage.py runserver
```

| Address | What's there |
| --- | --- |
| http://localhost:8000/api/docs/ | Interactive API documentation: browse and try every endpoint |
| http://localhost:8000/api/health/ | Health check |
| http://localhost:8000/admin/ | Django admin (only on your own computer) |

That's the backend running. To see the actual apps, start the frontend: follow the README in the [frontend repository](https://github.com/ekatostore/kenteedu-frontend). Then open:

- http://localhost:3001 for the console, signing in with the account from step 6;
- http://akwaaba-demo.localhost:3002 for the demo school.

Locally, **SMS and emails are printed in the terminal** instead of being sent, and payments always succeed (a pretend gateway). You can try every flow without spending anything.

## Day to day

```powershell
pytest                       # the whole test suite (needs PostgreSQL running)
pytest apps/fees             # one app's tests
pytest -m "not tenant_db"    # skip the slower tests that create real school databases
ruff check .                 # lint
ruff format .                # format
```

The full suite can take up to half an hour on a laptop, because some tests create and drop real school databases.

**Changing a model?** Run `python manage.py makemigrations`, then `python manage.py migrate` for the platform database and `python manage.py migrate_schools` for every school's database. Commit the new migration files with your change. CI fails if you forget.

**Code style:** the code carries no comments or docstrings, by choice. Explanations live in the docs (see below), so keep new code that way too.

## Optional extras

**A real background worker.** If you want jobs to run the way they do in production, install Redis (on Windows, [Memurai](https://www.memurai.com/) or Redis inside WSL). Then set `REDIS_URL=redis://localhost:6379/0` and `CELERY_TASK_ALWAYS_EAGER=false` in `.env`, and start a worker in a second terminal:

```powershell
python -m celery -A config worker --loglevel info --pool solo
```

`--pool solo` is needed on Windows. Scheduled jobs (announcements set for later, reminders) need `python -m celery -A config beat --loglevel info` in a third terminal.

**Real SMS and email.** Fill in the Arkesel and Resend lines in `.env`, then check them:

```powershell
python manage.py send_test_sms "024 123 4567"
python manage.py send_test_email you@example.com
```

**Phone notifications.** Run `python manage.py generate_push_keys` and put the key it prints in `.env` as `WEB_PUSH_PRIVATE_KEY`.

## Where things are

```
config/            settings (base, development, test, production), URLs, Celery, ASGI
apps/
  tenancy/         schools, their databases, plans, the demo school, SMS sender IDs
  access/          school sign-in, accounts, roles and permissions, two-step verification
  console/         the platform team: sign-in, roles, authenticator codes
  onboarding/      join requests from the website, demos
  people/          students, guardians, staff, enrolment, promotion, ID cards
  academics/       years, terms, classes, departments, grading scales
  timetable/  attendance/  exams/  lesson_notes/
  fees/            fee structures, invoices, payments, online payments
  billing/         schools paying for the platform
  communication/   announcements, notifications, chat, templates, phone notifications
  messaging/       sending SMS and email (Arkesel, Resend), the message log
  newsletters/  dashboards/  backups/  audit/  support/  live/
  library/  transport/  hostel/  inventory/  discipline/  health/  documents/  campuses/
templates/         emails and PDF layouts
docs/              design notes and references
```

## Troubleshooting

- **`connection refused` or `password authentication failed`**: PostgreSQL isn't running, or the password in `DATABASE_URL` is wrong.
- **`permission denied to create database`** when adding a school: the database user needs the "create databases" right. Use `postgres`, or run `ALTER ROLE youruser CREATEDB;`.
- **`Fatal error in launcher`** when running `celery` or `pytest`: the `.venv` was created in another folder and moved. Use `python -m celery …` / `python -m pytest`, or delete `.venv` and create it again.
- **A school page says the school is "updating"**: a migration hasn't reached that school's database yet. Run `python manage.py migrate_schools`.
- **Locked out of the console after losing your phone**: `python manage.py reset_staff_two_step you@example.com` lets you set up the authenticator again.

## Going live

The API runs on Render (web service, worker, PostgreSQL and Redis, all in `render.yaml`). The frontends run on Vercel. [docs/deploy-checklist.md](docs/deploy-checklist.md) walks through going live in order: accounts, storage buckets, DNS, Resend, Arkesel, Paystack, the first admin, and a test of everything. Before a release, `python manage.py check_deploy --probe` checks the settings and calls each provider.

## Further reading

- [docs/features.md](docs/features.md): how each part works, feature by feature (fees, backups, chat, billing, security…), plus background jobs, messaging and deployment in detail.
- `docs/phase-*.md`: the original design notes for each area.

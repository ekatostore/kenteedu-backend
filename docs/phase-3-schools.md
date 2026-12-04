# Phase 3 — Schools and their databases

Status: implemented and tested (`apps/tenancy/tests/`) · Screens: Platform console 03, 04, 05, 06, 09, 15 · School sign-in
lookup.

## 1. Goal

A Developer or Super Admin creates a school in the console. The platform then, in the
background:

1. creates the school's own PostgreSQL database
2. brings it up to the current schema
3. seeds its defaults
4. starts its subscription (trial)
5. creates the first school admin
6. invites that admin by email and SMS

The provisioning screen follows each step live. After that, staff can:

- see every school and its database
- suspend and reactivate a school
- roll schema changes out to every school database

Out of scope:

| Item | Comes in |
| --- | --- |
| Accepting the admin invitation | Phase 4 (school sign-in) |
| Roles and permissions, GES grading and class-template seeds | Phases 4–7 |
| Invoices | Phase 9 |
| Per-school backup and restore (decided 26 Nov 2026) | Phase 11 |

Until Phase 11, every school database is covered by Render's server-level point-in-time
recovery.

## 2. Model (platform database, app `tenancy`)

- **`DatabaseServer`**: where school databases live ("cluster" on screen 09).
  - Stores a name, a label, a region, and the **name of the environment variable** that
    holds its connection URL. No credentials are stored in the database.
  - The default server `primary` uses `DATABASE_URL`, so it's the same Render Postgres
    instance as the platform. Render allows many databases per instance.
  - Adding a server later needs a new env var and a row; no code change.
- **`School`**: the tenant record.
  - Identity: tenant code `tn_0007`, name, subdomain (slug), and contact details.
  - Lifecycle and settings: status, allowed optional modules, and the request it came from.
  - Database: name `tenant_<slug>`, server, status, schema version and fingerprint.
- **`Plan`**: Term (GH₵ 25 per student per term, 14-day grace) and Yearly (GH₵ 65 per
  student per year, 30-day grace).
- **`Subscription`**: one per school.
  - Fields: plan, status (`trial`, `active`, `read_only`, `cancelled`), trial end,
    discount, estimated students, start date.
  - Phase 9 adds invoices and periods.
- **`ProvisioningRun`**: the steps with their states, a live log, the error and timings.
  Each run is resumable.
- **`MigrationRollout`** with one **`MigrationResult`** per school: screen 09's "Migration
  v2026.11.2 rollout · 41 / 42".

### School statuses

| Status | Who can use it | What happens |
| --- | --- | --- |
| `draft` | nobody | Saved from the form but not created ("Save as draft") |
| `provisioning` | nobody | The database is being set up |
| `failed` | nobody | A step failed; Retry carries on from that step |
| `trial` / `active` | everyone | Normal use |
| `read_only` | everyone, read only | Changes are refused (`403 school_read_only`); signing in still works |
| `suspended` | nobody | Everyone is signed out, and the sign-in page shows the message staff wrote. **No data is deleted.** |
| `archived` | nobody | Kept for records; no longer served |

## 3. One database per school

| Part | How it works |
| --- | --- |
| Name | `tenant_<slug>`, with hyphens turned into underscores (e.g. `tenant_tema_hills`). Strictly checked before it's used in SQL, and always quoted as an identifier. |
| Connection | Registered at run time under the alias `school_<id>`, copied from the server's settings with the database name swapped. Connections to school databases aren't kept open between requests by default (`TENANT_DB_CONN_MAX_AGE=0`), which keeps the total under Render's limit as schools grow. |
| Routing | Unchanged from Phase 0. `TENANT_APP_LABELS = {"school"}` is new: the school profile and invitations. Shared apps (users, sessions, audit log, message log, notifications) get their own tables in every school database. |
| Finding the school | The middleware looks up the address `<slug>.<root>`, using a 60-second cache that's cleared whenever the School row changes. If the school is usable, the whole request runs inside `use_school_database(alias)`. Unknown schools get `404 school_not_found`; suspended schools get `403 school_suspended` with the message; a failed migration gives `503 school_updating`. |

## 4. Provisioning (screen 05)

`POST /console/schools/` saves the School and a run, then queues
`provision_school(run_id)`. These are the steps:

| Step | What it does | Safe to repeat? |
| --- | --- | --- |
| `database` | `CREATE DATABASE`, skipped if it already exists | yes |
| `migrations` | `migrate --database=<alias>`; output streams into the log | yes |
| `seed` | Runs the registered seeders (Phase 3: the school profile; later phases add roles, GES grading and class templates) | yes (each seeder is idempotent) |
| `subscription` | Creates the trial or active subscription | yes (one per school) |
| `admin` | Creates the first admin user in the school database, without a password, plus an invitation | yes (found by email) |
| `invitation` | Emails and texts the invitation link (Resend and Arkesel; the link isn't kept in the message log) | yes (idempotency keys) |

**Failures and retries:**

- A step that fails marks the run and school `failed`, with the error in the log.
- **Retry** starts from the failed step. Nothing is ever dropped automatically.
- A failure needs a person to look at it, so it isn't retried by itself.

**When provisioning succeeds:**

- The school moves to `trial`, or `active` if there's no trial.
- If it came from a join request, that request moves to School created (the system-only
  transition).
- The audit log records each milestone.

## 5. Schema changes for every school (screen 09)

A **fingerprint** of the latest migration of every app that lives in school databases
tells us whether a school is up to date. It's exact; no version string is needed for that.
The `APP_RELEASE` label (e.g. `v2026.11.2`) is only for display.

**On every deploy,** the pre-deploy command is:

```bash
python manage.py migrate && python manage.py migrate_schools
```

`migrate_schools` migrates every live school database in turn. It records a rollout with
a result per school and carries on past failures.

**A school whose migration failed:**

- is marked `migration_failed`
- isn't served (it gets `503 school_updating`) until **Retry failed** succeeds, so new code
  never runs against an old schema
- appears on screen 09 and alerts the people who get "Migration or backup failed"
  notifications

**Migrations must be backward compatible** ("expand, then contract"):

- Add columns as nullable or with defaults.
- Backfill the data in a later deploy.
- Only then remove or rename anything.

This is what makes per-school rollout safe.

## 6. API

**Console API** (session and CSRF; the permissions are from Phase 2):

| Screen | Endpoint | Permission |
| --- | --- | --- |
| 03 | `GET schools/` (`q`, `status`, `plan`, `region`, page) | schools.view |
| 04 | `GET schools/check-subdomain/?slug=` · `POST schools/` (`draft: true` saves without creating) | schools.view / schools.manage |
| 05 | `GET schools/{id}/provisioning/` · `POST schools/{id}/provision/` (start or retry) | schools.view / schools.manage |
| 06 | `GET schools/{id}/` · `PATCH schools/{id}/` (details, allowed modules) | schools.view / schools.manage |
| 06 | `POST schools/{id}/run-migration/` | databases.manage |
| 15 | `POST schools/{id}/suspend/` (reason, message, until, `confirm_slug`, notify) · `POST schools/{id}/reactivate/` | schools.manage |
| 09 | `GET databases/` · `GET databases/servers/` · `POST databases/rollouts/` · `GET databases/rollouts/latest/` · `POST databases/rollouts/{id}/retry-failed/` | databases.manage |
| 12 | `GET onboarding/requests/{id}/school-draft/` prefills the form; then `POST schools/` with `onboarding_request` | schools.manage |

**Public:** `GET /api/v1/schools/lookup/?slug=northbridge` or `?q=north`. Both return
`{"results": [{slug, name, town, region}]}`, with at most 8 results.

- Only schools people can sign in to are listed: trial, active and read-only.
- Rate-limited per address.
- It feeds step 1 of the website's sign-in.

## 7. Decisions

| Date | Decision | Why |
| --- | --- | --- |
| 26 Nov 2026 | Render's server-level backups for now; per-school backup and restore in Phase 11 | No extra storage service yet |
| 26 Nov 2026 | School databases share the platform's Postgres instance at first | `DatabaseServer` rows allow spreading them out later without code changes |
| 26 Nov 2026 | School migrations run before each deploy goes live (pre-deploy); one failing school doesn't stop the deploy, but isn't served until retried (`--strict` stops the deploy instead) | No school runs new code on an old schema |

## 8. Tests

- `test_naming_and_pricing.py`, `test_hosts.py`: pure rules (names, addresses, prices).
- `test_router.py`: which database each app's tables go to.
- `test_schools_api.py`: the console screens, the public lookup and the middleware's
  answers for each school status.
- `test_provisioning_db.py` (marker `tenant_db`): really creates, migrates, seeds and drops
  school databases. Covers a full setup, retrying from a failed step, `migrate_schools`,
  and a failed rollout being retried. Skip with `pytest -m "not tenant_db"`.

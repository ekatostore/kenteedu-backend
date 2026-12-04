# Phase 2 — Platform console (backend)

Status: implemented · Owner: platform team · Screens: Platform console 01, 02, 10–13, 16–18

## 1. Goal

Give platform staff a secure console to work through join requests from the website:

- sign in with a password **and** an authenticator code
- see, assign and move requests through the pipeline (New → Contacted → Demo booked →
  Approved → School created, or Declined)
- book demos
- get notified
- manage the team, review the audit log and change platform settings

School creation itself (the "Approve & create school" button) is Phase 3. In this phase,
approving a request only moves it to Approved.

Non-goals: the console frontend (a separate Next.js app, built against this API),
billing, schools and databases (Phases 3 and 9).

## 2. How the console reaches the API

The console frontend lives at `console.<domain>` and forwards `/api/*` to this API, the
same pattern as the school app. So the browser sees one origin:

- Cookies are first-party (`SameSite=Lax`, `Secure`, `HttpOnly` for the session).
- No CORS is needed for the console.
- Django's CSRF protection works as designed: the frontend reads the `csrftoken` cookie,
  or the token from `GET /auth/csrf/`, and sends it as `X-CSRFToken` on every unsafe
  request, including sign-in.

## 3. Security model

| Concern | Decision |
| --- | --- |
| Authentication | Django session after **password + TOTP** (RFC 6238, 30 s, 6 digits, SHA-1 for authenticator-app compatibility). One form, one request, matching screen 01. |
| Replay | The last accepted time step is stored per account; a code can't be used twice. A clock-skew window of ±1 step is allowed. |
| Brute force | Per-IP rate limit on sign-in (10/min) plus per-account lockout after N failures (N in platform settings, default 5) for 15 minutes. The error message never says which part was wrong. |
| Secrets at rest | TOTP secrets are encrypted with Fernet (AES-128-CBC + HMAC) using `FIELD_ENCRYPTION_KEY`. Old keys can be listed for rotation. |
| One-time links | Invitation and 2-step-reset links carry a 256-bit random token. Only its SHA-256 is stored. Links expire after 72 hours and work once. The token travels in the POST body, never in an API URL, so it doesn't end up in access logs. |
| Revocation | Each account has a `credentials_version`, which is copied into the session at sign-in. Deactivating someone, resetting their 2-step or signing out everywhere bumps it, which ends every session they have at once. |
| Sessions | Expire 8 hours after sign-in (`CONSOLE_SESSION_HOURS`). The session id rotates at sign-in. |
| Authorisation | Roles map to fixed permission sets in code (`apps/console/roles.py`), so they're reviewable in a pull request. Every endpoint declares the permission it needs, per HTTP method. Denied by default. |
| Audit | Every console change and every sign-in (successful or not) writes an audit event with the actor, IP and user agent. Events can't be edited or deleted. |
| Ids | Public UUIDs in URLs; database ids never leave the API (except audit event ids). |
| Exports | CSV cells starting with `= + - @` are prefixed with `'` (spreadsheet formula injection). Every export is itself audited. |
| IP display | The audit log shows `41.66.x.x`. Only the Super Admin sees full addresses. |

## 4. Roles

| Role | Can do (screen 10) | Key permissions |
| --- | --- | --- |
| Platform Super Admin | All | everything |
| Developer | Create schools, databases, migrations | onboarding (view, manage, export), audit (view), team (view), settings (view), schools*, databases* |
| Support | View schools, sign in as support (logged) | onboarding (view, manage, export), team (view), schools (view)*, support sign-in* |
| Billing | Plans, invoices, payments | onboarding (view), team (view), billing* |

\* Permissions that later phases will use; they're defined now so the role table is complete.

Guard rails:
- Only the Super Admin manages the team and settings.
- You can't change your own role or deactivate yourself.
- The last active Super Admin can't be demoted or deactivated.

## 5. Data model (platform database)

- `console.StaffAccount`: one per staff user.
  - Fields: role, active flag, encrypted TOTP secret, last TOTP step, failed sign-ins,
    lock-until time, credentials version, last seen, requests last seen.
- `console.StaffSetupLink`: an invitation or 2-step reset.
  - Fields: purpose, email, name, role, token hash, pending TOTP secret, expiry, used and
    revoked times.
- `console.PlatformSettings`: a single row.
  - Company details, onboarding alert emails, lockout threshold, support-sign-in policy,
    "require 2-step for school admins", custom-domain add-on flag.
- `notifications.Notification` and `notifications.NotificationPreference`.
  - Shared app: each school database will have its own notification centre later.
- `onboarding.OnboardingRequest` gains:
  - owner
  - a timestamp for each stage
  - decline reason
- New onboarding models:
  - `OnboardingNote`: internal notes.
  - `Demo`: method, start, duration, host, meeting link, status.
- `audit.AuditEvent` gains `summary`: the human sentence shown under "Details" and
  "Activity".

## 6. Pipeline state machine

```
new ──► contacted ──► demo_booked ──► approved ──► school_created (Phase 3, system only)
 │  ╲________________╱    ▲  │           │
 │         ╲              │  ▼           ▼
 └──────────► declined ◄──┴─────────────┘      declined ──► contacted (reopen)
```

| Rule | Detail |
| --- | --- |
| Allowed moves | `apps/onboarding/stages.py`. Anything else returns `400 invalid_transition`. |
| Concurrency | Stage changes send the stage the person was looking at (`expected_stage`). If someone else moved the request in the meantime, the API returns `409 stage_changed` with the current stage, instead of overwriting their change. The row is locked during the change. |
| Declining | Needs a reason, which is kept on the request and in the audit log. |
| Booking a demo | Can move the request to Demo booked in the same step (checkbox on screen 16). |

## 7. API (all under `/api/v1/console/`, session + CSRF)

| Screen | Method & path | Permission |
| --- | --- | --- |
| 01 | `GET auth/csrf/` · `POST auth/sign-in/` · `POST auth/sign-out/` · `GET auth/me/` | public / staff |
| 01 | `POST auth/setup/inspect/` · `POST auth/setup/complete/` (invitation or 2-step reset) | public, token in body |
| 02 | `GET overview/` | overview.view |
| 10 | `GET team/` · `PATCH team/{id}/` · `POST team/{id}/deactivate/` · `POST team/{id}/reactivate/` · `POST team/{id}/reset-two-step/` | team.view / team.manage |
| 10 | `POST team/invitations/` · `POST team/invitations/{id}/resend/` · `DELETE team/invitations/{id}/` | team.manage |
| 11 | `GET onboarding/requests/` (stage, q, owner=me\|none\|{id}, received_after/before, ordering, page) · `GET onboarding/requests/summary/` · `POST onboarding/requests/mark-seen/` · `GET onboarding/requests/export/` | onboarding.view / .export |
| 12 | `GET onboarding/requests/{id}/` · `POST …/{id}/assign/` · `POST …/{id}/transition/` · `GET/POST …/{id}/notes/` · `GET …/{id}/activity/` | onboarding.view / .manage |
| 16 | `GET/POST onboarding/requests/{id}/demos/` · `POST onboarding/demos/{id}/cancel/` · `GET onboarding/hosts/` | onboarding.manage |
| 13 | `GET notifications/` · `POST notifications/{id}/read/` · `POST notifications/read-all/` · `GET/PUT notifications/preferences/` | any staff |
| 17 | `GET audit-log/` (who, category, q, since, until, page) · `GET audit-log/export/` | audit.view / audit.export |
| 18 | `GET settings/` · `PATCH settings/` | settings.view / settings.manage |

**Lists** are paginated as follows. `total_pages` drives the page numbers, and `count`
drives "Showing 1–6 of 14":

```json
{ "count": 14, "page": 1, "page_size": 6, "total_pages": 3, "results": [] }
```

**Errors** use the Phase 1 format (`code`, `detail`, field errors). The new codes are:

- `invalid_credentials`
- `account_locked` (with `retry_after_seconds`)
- `stage_changed` (409, with `current_stage`)
- `invalid_transition`
- `host_unavailable` (409)
- `link_invalid`
- `last_super_admin`
- `cannot_change_self`

## 8. Notifications

`notify(event, …)` picks the recipients: active staff whose role has the event's audience
permission. For a new request that's `onboarding.manage`: Super Admin, Developer and
Support. Then, per recipient and per their preferences:

- **In-app:** a row is created, de-duplicated per event and target.
- **Email or SMS:** queued as separate Celery jobs. Each job retries on its own and is
  idempotent through the message log, so one bad address doesn't block the others.

The "Also email" addresses (a shared inbox) come from platform settings, falling back to
`ONBOARDING_ALERT_EMAILS`. The audit log records "Notified team · In-app to 3 people ·
email to 4", which is what screen 12's activity shows.

| Event | In-app | Email | SMS |
| --- | --- | --- | --- |
| New onboarding request | ✓ | ✓ | – |
| Payment received | ✓ | – | – |
| Invoice overdue | ✓ | ✓ | – |
| Migration or backup failed | ✓ | ✓ | ✓ |
| Trial ending | ✓ | – | – |

These are the defaults; each person can change them on screen 13. Only "new onboarding
request" fires in this phase. The others are defined for Phases 3 and 9.

## 9. Operations

| Command | What it's for |
| --- | --- |
| `python manage.py create_platform_admin` | The first Super Admin: asks for the details, shows the authenticator QR link and checks a code. |
| `python manage.py reset_staff_two_step <email>` | Prints a fresh setup link. For a lost phone when no Super Admin can do it from the console. |
| `python manage.py unlock_staff <email>` | Clears a lockout. |

**New settings:**

- `CONSOLE_URL`: the address used in invitation links.
- `FIELD_ENCRYPTION_KEY`: required in production; Render generates it.
- `FIELD_ENCRYPTION_OLD_KEYS`: optional, for key rotation.
- `CONSOLE_SESSION_HOURS`: how long a console session lasts.
- `THROTTLE_CONSOLE_SIGN_IN`: the sign-in rate limit.

**Audit retention:** the screen promises 7 years. Nothing is deleted today. A retention job
(archive, then purge) comes with the Phase 11 hardening.

## 10. Testing

- Pure modules have unit tests that don't need Django: TOTP (the RFC 6238 test vectors), the
  stage machine, demo slot rules, estimates, IP masking, CSV safety and encryption.
- API tests cover sign-in (success, wrong code, replay, lockout, deactivated, revoked
  session), permissions per role, every pipeline action including conflicts, demos with host
  clashes, notifications fan-out and preferences, team guard rails, settings changes and
  audit exports.

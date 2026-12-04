# Phase 4 — School sign-in, users and roles

Status: implemented and tested (`apps/access/tests/`) · Screens: Sign-in 02, 09, 10, 11,
12, 14, 15 · Settings 03 (Users), 04 (Roles & permissions), 10 (My profile), 11 (Invite
users).

## 1. Where it lives

- **App `access`** (in `TENANT_APP_LABELS`): roles, school accounts, SMS codes, reset links,
  trusted devices, signed-in devices and password history. Every table is in the school's
  own database, next to that school's users and sessions.
- **The school API** answers only on a school's address (`<slug>.<TENANT_ROOT_DOMAIN>`),
  which the tenancy middleware already maps to the school's database. On the platform's
  own address these endpoints return 404, and the console is never served on a school's
  address.
- **Sessions** are Django sessions in the school's database, with a cookie for that
  school's address only. A session for one school means nothing at another.
- **Users** (`apps.accounts.User`) now have an optional email: parents, students and
  drivers may only have a phone number. Platform staff always have an email.

Out of scope:

| Item | Comes in |
| --- | --- |
| The school app (the screens) | Its own frontend project |
| Setup wizard after the first admin joins (`redirect_to: "/setup"`) | Phase 5 |
| Linking an account to a staff record; campuses on invitations | Phases 5 and 6 |
| "Import from Excel" on Invite users | With the student/staff imports (Phase 6) |
| Profile photos | With file uploads |
| Location on "Signed-in devices" (needs an IP-to-city service) | Not planned yet |

## 2. Accounts and roles

- **`SchoolAccount`**: user, role and status (`invited`, `active` or `suspended`). It also
  keeps the display title, two-step settings, lockout counters and a credentials version
  (bumping it ends every session).
- **`Role`**: a name, a data scope and the permission map
  (`{"students": ["view", "export"], ...}`). Data scopes are whole school, own classes,
  own children and own record; later phases filter their queries by them.
- **The catalogue** (`apps/access/permissions.py`): 24 modules × view / create / edit /
  delete / export. Optional modules (fees, library, transport...) only count while the
  school has them on. Their permissions are kept while a module is off.

| Default role | Notes |
| --- | --- |
| Super Admin | System role: everything, can't be edited or deleted |
| School Admin | Can't be deleted; always keeps Users, Roles, Settings and the Audit log |
| Teacher, Accountant, Librarian, School Nurse, Driver, Parent, Student | Editable starting points |

Super and School Admins need two-step verification. Roles are seeded at provisioning
(seeder `roles`) and by `seed_schools` for schools that already exist.

**Checks for later phases:** a view sets `permission_required = ("students", "view")` (or
a map per method). If the module is off, the answer is `403 module_off` (screen 15). If
the role lacks the permission, it's `403 permission_denied` (screen 14).

## 3. Signing in

| Way | Flow |
| --- | --- |
| Password (02) | Email or phone + password → `signed_in`, or `two_step_required` with `{method, sent_to, expires_in_seconds, resend_after_seconds, alternatives}` |
| Two-step (12) | SMS code or authenticator app. "Trust this device for 30 days" sets an httpOnly cookie tied to the account's credentials version. |
| SMS code (02) | Phone → 6-digit code → `signed_in`. Not for accounts with two-step: they get `403 password_required`. |
| Keep me signed in | 30 days; otherwise until the browser closes |

**Safety:**

- Wrong details always get `401 invalid_credentials`.
- After 5 failures for the same email or phone, it's locked for 15 minutes
  (`429 too_many_attempts`), whether or not an account exists.
- Suspended accounts are told so only after the right password.
- SMS codes last 5 minutes, allow 5 tries and work once. Only an HMAC is stored.
- Per phone number: one code per 30 seconds and 5 per hour, applied the same to unknown
  numbers. IP rate limits come on top.
- Codes and one-time links are never kept in the message log.

## 4. Invitations (09) and password reset (10, 11)

- **Inviting** (Settings → Invite users) creates the user and an `invited` account. A link
  goes out by email and/or SMS; it works once and lasts 72 hours. Resending replaces it.
  "Several (paste a list)" invites each row separately and reports the rows that failed.
- **Accepting** checks the terms box and the password rules, sets the name and password,
  activates the account and signs the person in. Admins go on to `/setup`.
- **Phase 3's invitation** for the first admin works the same way (its account is created
  at provisioning, or when the link is first opened).
- **Forgot password:**
  - Email: a link that lasts 60 minutes.
  - SMS: a code that gives a 15-minute token for the "set a new password" step.
  - The request always answers `202`, with the same body whether or not an account
    matches.
- **Set a new password:** the checklist comes from
  `POST /auth/password-reset/check/`, which includes "not used before".
  - Saving it signs out every device. Django ties sessions to the password, so the "sign
    me out of all other devices" box can't keep them; it's accepted for clarity.
  - It also forgets trusted devices and emails a "your password was changed" notice.

**Password rules:**

- at least 10 characters, a number and a symbol
- not one of your last 5 passwords
- Django's validators: not too common, not too like your name or email

## 5. API

**Public, on the school's address** (`/api/v1/auth/`, CSRF-protected):
`csrf/` · `school/` · `sign-in/` · `two-step/verify/` · `two-step/resend/` ·
`code/request/` · `code/verify/` · `sign-out/` · `invitation/inspect/` ·
`invitation/accept/` · `password-reset/` (+ `verify-code/`, `inspect/`, `check/`,
`complete/`)

**Signed in** (`/api/v1/me/`):
`GET /` (account, role, effective permissions, enabled modules, two-step state) ·
`PATCH profile/` (email and phone changes need the current password) · `POST password/` ·
`POST password/check/` · `two-step/` (+ `sms/start|confirm`,
`authenticator/start|confirm`, `disable/`) · `devices/` · `DELETE devices/{id}/` ·
`POST devices/sign-out-others/`

**Settings → Users** (`/api/v1/settings/users/`, `users.*` permissions):
list (`q`, `role`, `status`, `two_step`, page) · `stats/` · `invitations/` ·
`invitations/bulk/` · `{id}/` (role) · `{id}/suspend|reactivate|reset-password|reset-two-step|resend-invitation/` ·
`bulk/` (suspend, reactivate, reset_password, resend_invitation)

These rules always apply:

- Nobody suspends themselves or changes their own role.
- Only a Super Admin acts on a Super Admin.
- The last active admin can't be suspended or demoted.
- Suspending or changing a role signs the person out everywhere.

**Roles & permissions** (`/api/v1/settings/roles/`, `roles.*` permissions):
list (with user counts and whether each role's module is on) · `catalogue/` · create
(optionally `copy_from`) · `{key}/` get, patch, delete (only when nobody has the role).

## 6. Decisions

| Date | Decision | Why |
| --- | --- | --- |
| 26 Nov 2026 | Sign-in happens on the school's own address, not on the marketing site | Matches the designs; cookies stay per school; the marketing site only finds the school |
| 26 Nov 2026 | Accounts, roles and sessions live in each school's database | One school's data never shares a table with another's |
| 26 Nov 2026 | Two-step by SMS by default, authenticator app optional | Most staff have phones; SMS needs no app |
| 26 Nov 2026 | Password rules follow screen 11 (10+ characters, a number, a symbol, not reused) | Matches the design |

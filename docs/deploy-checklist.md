# Going live: step by step

The order matters: a step often needs an address or a key from the one before it. Tick each
box as you go. `yourdomain.com` stands for the real domain throughout.

When you're done, `python manage.py check_deploy --probe` (step 11) and **Console → System
health** should show no ✗.

**Where things run**

| Address | What | Where |
| --- | --- | --- |
| `yourdomain.com`, `www.yourdomain.com` | The website (`apps/web`) | Vercel |
| `console.yourdomain.com` | The platform console (`apps/console`) | Vercel |
| `*.yourdomain.com` (e.g. `northbridge.yourdomain.com`) | Each school's app (`apps/school`) | Vercel |
| `api.yourdomain.com` | The API, worker, PostgreSQL, Key Value | Render (Frankfurt) |
| `news.yourdomain.com` | Newsletter sending only (DNS records, no website) | Resend |

---

## 1. Accounts to open first (some take days)

- [ ] **Arkesel:** an account with credit, an API key, and a **sender ID** (up to 11
      characters). Networks approve sender IDs, which can take a few days: apply first.
- [ ] **Resend:** an account and an API key with sending access.
- [ ] **Paystack:** a Ghana business account approved for **live** payments (business
      documents and the settlement account). Until then, test keys work.
- [ ] **Cloudflare R2** (or any S3-compatible storage): an account.
- [ ] **Sentry:** an organisation, then two projects: one **Django** project (the API and
      worker) and one **Next.js** project (all three apps; errors are tagged `web`,
      `console` or `school`).
- [ ] **Render** and **Vercel** accounts linked to GitHub, and the two repositories pushed
      (the API, and the frontend monorepo).

## 2. Storage buckets (Cloudflare R2)

- [ ] Create two **private** buckets: `kenteedu-backups` and `kenteedu-documents`. No public
      access on either: documents are only ever served through short signed links.
- [ ] Create an R2 API token with **Object Read & Write** on both buckets. Note the access key
      ID, secret, and the endpoint `https://<account id>.r2.cloudflarestorage.com`.

## 3. Render (the API)

- [ ] **New → Blueprint**, pick the API repository. It reads `render.yaml`: web service,
      worker, PostgreSQL 18 and Key Value, all in **Frankfurt**.
- [ ] Render asks for the secret values of each service. Fill in what you have now; empty is
      allowed for the optional ones (they keep that feature off):

  | Value | Web | Worker | Where it comes from |
  | --- | --- | --- | --- |
  | `ARKESEL_API_KEY` | ✓ | ✓ | Arkesel → API keys |
  | `RESEND_API_KEY` | ✓ | ✓ | Resend → API keys |
  | `NEWSLETTER_FROM_EMAIL` | ✓ | ✓ | `news@news.yourdomain.com` (step 6) |
  | `RESEND_WEBHOOK_SECRET` | ✓ | | Resend → Webhooks (step 6); fill in later |
  | `SENTRY_DSN` | ✓ | ✓ | Sentry → the Django project → Client Keys (DSN) |
  | `WEB_PUSH_PRIVATE_KEY` | ✓ | ✓ | `python manage.py generate_push_keys` on your PC (step 13b) |
  | `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY` | ✓ | ✓ | Paystack → Settings → API keys |
  | `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY` | ✓ | ✓ | The R2 token (step 2) |

- [ ] **Env Groups → api-shared:** replace every `CHANGE_ME`:
  - `SITE_URL=https://www.yourdomain.com`, `API_PUBLIC_URL=https://api.yourdomain.com`,
    `CONSOLE_URL=https://console.yourdomain.com`
  - `ALLOWED_HOSTS=api.yourdomain.com`, `TENANT_ROOT_DOMAIN=yourdomain.com`
  - `CORS_ALLOWED_ORIGINS=https://www.yourdomain.com,https://yourdomain.com`
  - `ONBOARDING_ALERT_EMAILS`, `SUPPORT_EMAIL` (a monitored inbox)
  - `ARKESEL_SENDER_ID`, `DEFAULT_FROM_EMAIL=KenteEdu <onboarding@yourdomain.com>`
  - `BACKUP_S3_BUCKET=kenteedu-backups`, `DOCUMENTS_S3_BUCKET=kenteedu-documents`,
    `BACKUP_S3_ENDPOINT_URL` (step 2)
  - Change `TRUSTED_PROXY_COUNT` to `2`: the school and console apps reach the API through
    Vercel, so there are two proxies in front of Django.
- [ ] **Copy `BACKUP_ENCRYPTION_KEY` and `FIELD_ENCRYPTION_KEY`** (Env Groups → api-shared)
      into your password manager now. Lose the first and the backups can't be opened; lose the
      second and every authenticator app has to be connected again. Never regenerate either.
- [ ] Pick plans. The pre-deploy step (`migrate`, `migrate_schools`, `seed_schools`) needs a
      paid web service plan. Keep **exactly one** worker instance: it also runs the clock
      (`--beat`) for scheduled jobs, and two would run every job twice.
- [ ] Deploy. If it stops at start-up, the log names every value still missing or still
      `CHANGE_ME`: fix them in the group and redeploy.
- [ ] Check `https://<service>.onrender.com/api/health/` answers `{"status": "ok"}`.

On a free web plan there is no pre-deploy step: after every deploy that changes models, run
these from the web service's **Shell** tab:

```bash
python manage.py migrate && python manage.py migrate_schools && python manage.py seed_schools
```

## 4. Vercel (the three apps)

Create three projects from the frontend repository. For each: **Root Directory** as below,
Node.js **24.x**. Vercel finds the workspace root and installs with Bun from `bun.lock`.

| Project | Root Directory | Domains |
| --- | --- | --- |
| Website | `apps/web` | `yourdomain.com`, `www.yourdomain.com` |
| Console | `apps/console` | `console.yourdomain.com` |
| School | `apps/school` | `*.yourdomain.com` |

Environment variables (Production, and Preview where it makes sense):

| Variable | Website | Console | School |
| --- | --- | --- | --- |
| `NEXT_PUBLIC_SITE_URL=https://www.yourdomain.com` | ✓ | | ✓ |
| `NEXT_PUBLIC_API_URL=https://api.yourdomain.com/api` | ✓ | | |
| `NEXT_PUBLIC_API_MOCKS=false` | ✓ | | |
| `API_ORIGIN=https://api.yourdomain.com` | | ✓ | ✓ |
| `NEXT_PUBLIC_TENANT_ROOT_DOMAIN=yourdomain.com` | ✓ | ✓ | ✓ |
| `NEXT_PUBLIC_SENTRY_DSN` (the Next.js project's DSN) | ✓ | ✓ | ✓ |
| `SENTRY_ORG`, `SENTRY_PROJECT`, `SENTRY_AUTH_TOKEN` | ✓ | ✓ | ✓ |

The three `SENTRY_*` values upload source maps at build time, so errors show the real file
and line. The auth token comes from Sentry → Settings → Auth Tokens (an organisation token).
Leave them out and the build still works; errors just point at minified code. Leave out
`NEXT_PUBLIC_SENTRY_DSN` and Sentry stays off.

- [ ] Deploy all three. Open each project's deployment URL to check it builds.

## 5. DNS

At your DNS provider (Cloudflare DNS works well; keep the Vercel and Render records
**DNS only**, not proxied):

- [ ] `api` → the CNAME Render shows under the web service's **Settings → Custom Domains**
      (add `api.yourdomain.com` there first).
- [ ] Apex and `www` → the records Vercel shows for the Website project.
- [ ] `console` → the CNAME Vercel shows for the Console project.
- [ ] `*` (wildcard) → the record Vercel shows for the School project. Vercel needs its
      nameservers or a TXT record to issue the wildcard certificate: follow what it asks.
- [ ] Resend's records for `yourdomain.com` and `news.yourdomain.com` (step 6).
- [ ] DMARC on the root domain: a TXT record `_dmarc` with at least
      `v=DMARC1; p=none; rua=mailto:dmarc@yourdomain.com`. Gmail and Yahoo require it for
      bulk email.

The words `www`, `api`, `console` and `news` are reserved: no school can take them as its
address.

## 6. Resend (email)

- [ ] **Domains → Add** `yourdomain.com` (transactional: sign-in, invitations, receipts).
      Add its DNS records and wait for **Verified**. Leave open and click tracking **off**,
      so reset and invitation links aren't rewritten.
- [ ] **Domains → Add** `news.yourdomain.com` (newsletters). Add its records, wait for
      **Verified**, then turn **on** open and click tracking for this domain only.
- [ ] **Webhooks → Add endpoint**:
      `https://api.yourdomain.com/api/v1/newsletters/resend/webhook/`, events
      delivered, opened, clicked, bounced, complained, failed and suppressed. Copy the signing secret (`whsec_…`) into `RESEND_WEBHOOK_SECRET`
      on the Render web service.
- [ ] Set `NEWSLETTER_FROM_EMAIL=news@news.yourdomain.com` on the web service and worker if
      you left it empty. (Production refuses a newsletter address on the same domain as
      `DEFAULT_FROM_EMAIL`, to keep promotional sending away from your sign-in emails.)

## 7. Arkesel (SMS)

- [ ] Wait for the sender ID to show **Approved**, then make sure `ARKESEL_SENDER_ID` matches
      it exactly (case matters).
- [ ] Top up enough credit for launch week. Every school's SMS is counted in its usage
      (Console → the school → Usage).

## 8. Paystack (billing and fee payments)

- [ ] Switch the dashboard to **Live** and copy the live keys into `PAYSTACK_SECRET_KEY` and
      `PAYSTACK_PUBLIC_KEY` (web service and worker).
- [ ] **Settings → API Keys & Webhooks → Live webhook URL:**
      `https://api.yourdomain.com/api/v1/billing/paystack/webhook/`. One URL carries both
      school subscriptions and parents' fee payments.
- [ ] Callback URL: leave empty (each payment sends its own).

## 9. The first Super Admin

From the Render web service's **Shell** tab:

```bash
python manage.py create_platform_admin
```

It asks for the name and email, shows a link for your authenticator app and checks a code.
Then sign in at `https://console.yourdomain.com`.

- [ ] Signed in to the console with the authenticator code.
- [ ] **Billing → Plans & pricing:** the plans and prices are right.
- [ ] **Settings:** support phone and email (shown to schools), who hears about join
      requests.
- [ ] **Team & access:** invite the rest of the team with the roles they need. Give at least one
      other person Super Admin, so one lost phone doesn't lock everyone out.

- [ ] The Django admin (`/admin/`) is **off** in production: it signs in with a password
      alone. Leave it off. If you ever need it, set `DJANGO_ADMIN_ENABLED=true` and
      `ADMIN_URL` to a path nobody would guess, redeploy, do the job, then remove both.

## 10. Send one of everything

From the Shell:

```bash
python manage.py send_test_sms "024 123 4567"
python manage.py send_test_email you@yourdomain.com
```

- [ ] The SMS arrived from your sender ID.
- [ ] The email arrived in the inbox (not spam), from `DEFAULT_FROM_EMAIL`.

## 11. Check everything

```bash
python manage.py check_deploy --probe
```

It lists every area (core settings, databases, background jobs, messages, payments,
storage, monitoring, the platform) with ✓, ! (works, but look at it) or ✗ (fix before
launch), and what to do for each. `--probe` also tries the Resend, Arkesel and Paystack keys
and checks that both buckets answer. It exits with an error while anything is ✗.

The same list is in **Console → System health** (Super Admins and anyone with "View
settings"). "Try the providers' keys" runs the probes; their results are kept for five
minutes.

- [ ] No ✗. Every ! is understood.
- [ ] "The worker's beat is running" is ✓. It turns ✓ a minute or two after the
      worker starts. If it stays !, check the worker's log and that it runs with `--beat`.
- [ ] Backups: from the Shell, `python manage.py backup_now --platform`, then
      `python manage.py backup_drill --platform` (it restores that backup into a scratch
      database, checks it and drops it). The backup shows in **Console → Backups**.

## 12. The demo school (for sales calls and training)

```bash
python manage.py seed_demo
```

It creates **Akwaaba Demo School** at `akwaaba-demo.yourdomain.com`: a Ghanaian basic
school (KG 1 to JHS 3), about 420 students with guardians, staff, published timetables,
a month of registers, class tests, this term's fees with part payments, calendar events and
announcements. It prints the sign-ins (head teacher, bursar, a teacher, a parent) and one
random password for all of them (or pass your own with `--password`). Write it down: it isn't
shown again.

- Every phone number in it starts `+23320000` and every email ends `@example.com`. Messages to
  those are **never sent**: they're logged as "demo (not sent)", so nobody real gets an SMS
  or email from the demo school, and it costs no credit.
- Run it again with `--slug` and `--name` for a second demo school. It refuses an address
  that already exists.
- The demo school is a normal school with a trial subscription: extend its trial from
  **Console → the school → Subscription → Extend**, or suspend it from the console when you no longer need it.

## 13. Sentry

- [ ] Trigger a test error: Sentry → the Django project → **Verify** shows how. Or, from the
      Shell: `python -c "import django; django.setup(); import sentry_sdk; sentry_sdk.capture_message('KenteEdu launch check')"`
      with `DJANGO_SETTINGS_MODULE` already set (it is on Render).
- [ ] Set **Alerts** to email the team on new issues, for both projects.
- [ ] Each event is tagged with the app (`web`, `console`, `school`), the service (`web` or
      `worker`) and, where there is one, the school's address. Nothing personal is sent: no
      IP addresses, cookies, request bodies or signed-in user, and tokens are cut out of
      addresses.

## 13b. Phone notifications (Web Push)

- [ ] On your PC (virtual environment active): `python manage.py generate_push_keys`.
- [ ] Put the `WEB_PUSH_PRIVATE_KEY` it prints on the web service **and** the worker, and in
      your password manager. Never replace it once people use push.
- [ ] `WEB_PUSH_CONTACT` is optional: it defaults to `mailto:` + `SUPPORT_EMAIL`.
- [ ] On a phone: open the demo school, install it (Android: the Install prompt; iPhone:
      Share → Add to Home Screen, then open it from there), **Notifications → Turn on for this
      device**, then **Send a test**.

## 14. Launch day

- [ ] Website: the join form sends you an alert email and the school a confirmation SMS and
      email.
- [ ] Console: approve the first real school; its admin gets the invitation and can sign in
      at its own address.
- [ ] Watch Sentry and **System health** for the first few days.

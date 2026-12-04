# Phase 14 — Platform billing

What KenteEdu charges schools (not the schools' own fees, which are Phase 10).

Screens:
- Console: 02/07 Plans & pricing, 02/08 Subscriptions & invoices, 02/14 Invoice detail &
  record payment, and the billing cards on 02/02 Overview.
- School: 09/07 Settings → Subscription, 09/08 Renew or change plan, 09/09 Subscription
  ended (read-only).

Decided 27 Nov 2026.

## Where things live

All billing data is in the **platform database**: the `billing` app (new) and the plans and
subscriptions in `tenancy`. A school's own database is only read, for three things:
- its terms (to find billing periods);
- how many students are active (to count students on an invoice);
- how many SMS it sent (the SMS allowance).

The code reads these through `apps/billing/school_data.py`, which works both inside a
school's request and from a job.

Billing emails, SMS and audit events always go to the platform database
(`use_platform_database()`). Billing staff see them in the console, never in a school's log.

| Model | What it is |
|---|---|
| `tenancy.Plan` | Price per student, cycle (term/year), minimum charge per invoice, grace days, free SMS credits, "optional modules included", "available for new schools", on/off |
| `tenancy.Subscription` | The school's plan, status, current period (`period_starts_on` – `renews_on`), `next_plan` (switch at renewal), students billed, `held` (read-only/lock put on by billing) |
| `billing.BillingPolicy` | One row: what happens after the grace period, reminders on/off, company address, bank details, tax lines |
| `billing.AddOn` / `SubscriptionAddOn` | Extra SMS bundles, storage, custom domain, data migration; what each school has |
| `billing.BillingProfile` | The school's billing contact, TIN, preferred payment method, Mobile Money number |
| `billing.Invoice` / `InvoiceLine` / `InvoiceEvent` | KE-2026-0315, its lines, and its History |
| `billing.Payment` | KR-2026-0042: recorded by staff (with an optional proof file) or confirmed from Paystack; reversed, never deleted |
| `billing.Checkout` | One Paystack attempt |

## Periods and dates

The rules are pure Python, in `apps/billing/rules.py` (tests in `tests/test_rules.py`).

- **A period** is the next term (Term plan) or the next three terms (Yearly plan), from the
  school's own calendar.
  - It starts the day after the current period ends, so the holiday before a term belongs
    to it.
  - Usually a yearly period is one academic year ("2026/27"). Switching mid-year gives
    "Term 2 2026/27 – Term 1 2027/28".
  - If the school hasn't set up those terms yet, the period is estimated (121 days, or 365)
    and labelled "Next term". Its invoice waits for the renewal date instead of going out
    two weeks early.
- **Renewal date** is the current period's last day ("Renews 18 Dec").
- **Issued 14 days before renewal**, counting the students active that day ("students
  enrolled on 4 Dec").
- **Due on the renewal date.** An invoice issued later (a new school, a late job) is due the
  day it's issued.
- **Reminders** go 14, 7 and 1 days before renewal, by SMS and email. The 14-day one is the
  invoice email itself. A job that missed a day sends only the most recent reminder.
- **Grace period** (14 or 30 days, per plan) after the due date. After it, the policy
  applies once per invoice:
  - **Read-only** (default): school status `read_only`.
  - **Lock**: the school is suspended with reason "unpaid", and everyone is signed out.
  - **Remind**: an overdue email and SMS only.
- **The subscription moves to the next period on its first day,** paid or not. A grace
  period is running if it isn't paid. A trial school becomes active then.

**The bill**, in order:
1. students × price;
2. the subscription's discount (early adopter 10%, sister school 15%);
3. the school's add-ons (per term × terms covered; per year when the period covers a
   Term 1; one-offs once);
4. a top-up to the plan's minimum charge;
5. tax lines (none by default: VAT only if you're registered, set on 02/07);
6. any credit (what was paid on an invoice this one replaces).

The bill is never below zero.

## The daily job (06:05)

`apps.billing.tasks.run_billing` runs `services/lifecycle.run(today)` for every school that
is servable, or that billing itself locked:

1. a trial gets its GH₵ 0 "Trial" row and its period; staff hear 7 days before it ends;
2. the next period's invoice is issued (14 days ahead);
3. the subscription moves to the next period when the current one is over (and takes on
   any plan switch);
4. reminders;
5. the grace policy;
6. full access comes back if nothing overdue is left.

Every step is safe to repeat. `reconcile_checkouts` runs every 15 minutes.

## Read-only mode (09/09)

- **The middleware** (Phase 3) refuses every change on a read-only school: 403
  `school_read_only`. It still allows `/api/v1/auth/` (sign in and out) and now
  `/api/v1/billing/` (renewing).
- **Background jobs** that change data or send messages skip read-only schools: scheduled
  announcements, scheduled reports and late fees (`statuses.WRITABLE`). Backups still run.
- **`GET /api/v1/me/`** returns:
  - `school.status` and `school.read_only`;
  - `billing_notice` for the banner (`read_only`, `overdue`, `due_soon` or `trial_ending`),
    with the design's wording: "Your Term plan ended on 18 Dec 2026 and the 14-day grace
    period is over."
- **Payment** gives full access back at once, when no other unpaid invoice is past its
  grace period.
- **"Restore full access now"** (02/14) gives it back even with a balance left. The unpaid
  invoices get a new grace period, so the next morning's job doesn't take it away again.
- **Re-issuing an invoice for the same period** (switching plan, changing the student
  count) keeps the original due date and grace end. Switching can't buy time.

## Paystack

- **Paystack's own checkout** is used: a redirect to `authorization_url`, or the Inline
  popup with `access_code` and `PAYSTACK_PUBLIC_KEY`. Card numbers and Mobile Money
  approvals never touch our servers.
  - `channels` is `["mobile_money"]` or `["card"]`, from the school's choice.
  - The amount is the invoice balance in pesewas, and the currency is GHS.
- **The reference** is `KE-2026-0315-<8 hex>`. It is used once, and becomes the payment's
  reference.
- **A payment counts only after `GET /transaction/verify/:reference`** says `success` for an
  amount above zero in GHS. That check runs from three places:
  - the browser's return (`POST /billing/checkout/<ref>/verify/`);
  - the webhook (`charge.success`, with an HMAC-SHA512 signature using the secret key);
  - the 15-minute job.
  Whichever comes first records it. The checkout row is locked and the reference is unique,
  so a payment is never recorded twice.
- A success in another currency is marked failed and logged; it's never counted.
- **A checkout whose invoice was replaced meanwhile** pays the replacement. If staff voided
  it, the money is logged for staff to sort out by hand.
- **The webhook** (`/api/v1/billing/paystack/webhook/`) answers only on the platform's
  address. It answers 400 for a bad signature, 200 when it's done or has nothing to do, and
  503 when Paystack couldn't be reached, so Paystack tries again.
- **`PAYMENTS_GATEWAY`:**
  - `paystack` needs `PAYSTACK_SECRET_KEY`.
  - `fake` is for local work and tests: `FakeGateway`. Production refuses to start with it.
  - Empty turns online payment off. Schools pay by bank transfer and staff record it.

## The school's flows

- **Settings → Subscription** shows the current plan and period, the next invoice (issued,
  or estimated from today's count), the plan cards, billing history, billing details, and
  SMS used against the allowance.
- **Renew or change plan.** The school pays for its "target":
  - the oldest unpaid subscription invoice, if any (renewing from read-only);
  - otherwise the next period, invoiced now if it isn't yet ("Pay next term early").

  Choosing another plan or student count replaces that invoice; anything paid becomes
  "Credit for unused Term plan". Paying for the next period on another plan sets "switch
  at renewal". Paying late for the period under way on another plan switches now. The
  student count can't be lower than the active count today.
- **Bank transfer (invoice)** emails the invoice, and the answer carries the bank details
  from 02/07.

## Console

All under `/api/v1/console/billing/`. `billing.view` is needed to look and `billing.manage`
to change; Super Admin and Billing have both.

- `pricing/`: GET, and PUT for "Save pricing" (plans and policy together). Changes apply to
  invoices issued from then on. At least one plan must stay on.
- `plans/` (POST), `addons/` (GET/POST), `addons/<id>/` (PATCH/DELETE). An add-on a school
  has can only be switched off, not deleted.
- `invoices/`: GET has filters (`q`, `plan`, `status`, `school`), the four cards and paging.
  POST creates one: `next_period`, or `custom` with add-ons and lines.
- `invoices/export/` (CSV, audited), `invoices/send-reminders/` (at most one reminder per
  invoice per day).
- `invoices/<number>/`, then `payments/` (multipart, `proof` a PDF, PNG or JPEG up to 5 MB,
  `restore_access`, `email_receipt`), `remind/`, `void/` (only without payments) and `pdf/`.
- `payments/`, `payments/<id>/reverse/`, `payments/<id>/proof/`.
- `subscriptions/`, `subscriptions/<school id>/`: PATCH sets `next_plan` and `discount`. An
  unpaid next-period invoice is re-issued on the new plan.
- `subscriptions/<school id>/addons/`.
- `renewals/?from=&to=`.

The four cards on 02/08:
- **Billed this term:** invoices for periods under way today.
- **Collected:** what has been paid on those, and the percentage.
- **Outstanding:** everything unpaid, and how many schools.
- **Yearly plan revenue.**

The console overview (02/02) gets `billing`: revenue this term, renewals in 30 days,
upcoming renewals, the plan mix and students billed.

## Where the designs disagreed, and what was chosen

- **02/14 shows "Issued 8 Sep, Due 22 Sep"; 09/07 and 02/02 show an invoice sent before the
  renewal date.** Invoices go out 14 days before renewal and are due on it. This matches
  "Send reminders 14, 7 and 1 days before renewal" (02/07) and the 09/09 banner.
- **09/07's footnote says students are counted "on the first day of each billing period".**
  They're counted when the invoice is issued, two weeks before. The footnote returned by
  the API says so.
- **02/14 shows a GH₵ 0 "Extra SMS bundle · 0" line.** Lines with nothing to charge are left
  out.
- **The term plan's card on 02/07 has an on/off toggle and "Available for new schools".**
  Off: no school can start on the plan or switch to it, but schools already on it keep
  renewing on it. "Available for new schools" off: existing schools may still switch to it.
- **Students on 09/08 is editable.** It can only be the active count or more.

## Not built yet

- Parents' fee payments through Paystack (the webhook ignores references that aren't ours,
  ready for that).
- Prorating a school's first, partial term. It pays the full term; staff can void the
  invoice and issue a custom one.
- Stopping sends once a school uses up its SMS allowance. Usage is shown, not enforced.
- Moving an estimated period's dates when the school sets up its terms later.

# Phase 10: Fees and payments

Status: implemented. Tests are in `apps/fees/tests/`.
Screens: Fees 08/01 (Overview), 08/02 (Record payment), 08/11 (Fee structures),
08/12 (Invoices), 08/13 (Discounts & scholarships) and 08/14 (Defaulters).
Fees is an optional module (`fees`): every endpoint answers 403 `module_off` while it's off.

## 1. Where it lives

| What | Where | Database |
| --- | --- | --- |
| Pure rules: money, billing, families, status, payment checks, plans | `apps/fees/rules.py` (no Django) | none |
| Models | `apps/fees/models.py` | The school's (`fees` is in `TENANT_APP_LABELS`) |
| Services | `apps/fees/services/`: `common`, `structures`, `discounts`, `invoices`, `payments`, `reports`, `reminders`, `plans`, `pdf` | The school's |
| Jobs | `apps/fees/tasks.py`: `generate_invoices` (on request), `add_late_fees` (beat, daily 06:15) | Each school's, in turn |
| Texts | `payment_received`, `fee_reminder`, `invoice_issued` message templates (07/06), shown only while Fees is on | The school's |
| Guardian messages | `communication/services/outbox.tell_guardian`: one place that sends a template to a student's primary guardian | |

Out of scope:

| Item | Comes in |
| --- | --- |
| Parents paying online (MoMo/card in the portal, provider webhooks) | When the provider is chosen (Paystack or Hubtel) |
| Promoting students and closing the term | Year end |
| Transport routes (who rides the bus) | The transport module; until then the bus fee is an opt-in |

## 2. Endpoints (all under `/api/v1/fees/`, school addresses only)

| Screen | Endpoint | Permission |
| --- | --- | --- |
| 08/01 | `GET overview/?term=` | `fees.view`, whole school |
| 08/11 | `GET structures/?term=`, `GET structures/<id>/` | `fees.view` |
| 08/11 | `POST structures/`, `POST structures/<id>/copy/` | `fees.create` |
| 08/11 | `PATCH structures/<id>/`, `POST opt-ins/` | `fees.edit` |
| 08/11 | `DELETE structures/<id>/` (only without invoices) | `fees.delete` |
| 08/13 | `GET discounts/?term=`, `GET discounts/<id>/` | `fees.view`, whole school |
| 08/13 | `POST discounts/`, `PATCH/DELETE discounts/<id>/`, `POST discounts/<id>/approve/` (School Admin) | `fees.create` / `edit` / `delete` |
| 08/12 | `GET invoices/?term=&status=&class=&q=`, `GET invoices/<id>/`, `GET invoices/<id>/pdf/` | `fees.view` (parents: their children) |
| 08/12 | `GET invoices/preview/?term=`, `POST invoices/generate/` (202, background) | `fees.create`, whole school |
| 08/12 | `POST invoices/<id>/cancel/` | `fees.delete` |
| 08/12 | `GET invoices/export/` | `fees.export` |
| 08/02 | `POST payments/` | `fees.create`, whole school |
| 08/02 | `GET payments/?method=&from=&to=&state=&q=`, `GET payments/<id>/`, `GET payments/<id>/receipt/` | `fees.view` (parents: their children) |
| 08/02 | `POST payments/<id>/resend/` | `fees.create` |
| 08/02 | `POST payments/<id>/reverse/` | `fees.delete` |
| 08/02 | `GET payments/export/` | `fees.export` |
| 08/14 | `GET defaulters/?term=&class=&min_owed=&days_late=&promised=&q=` (with `summary`) | `fees.view`, whole school |
| 08/14 | `POST invoices/<id>/remind/`, `POST defaulters/remind/`, `PUT invoices/<id>/plan/` | `fees.edit` |
| 08/14 | `GET defaulters/export/` | `fees.export` |
| Parent portal | `GET children/` (each child's balance, invoices, receipts) | `fees.view` |

"Whole school" means the role's data scope is "all"; parents (own children) get 403 there.

## 3. Rules

- **Money:** `Decimal`, two places, rounded half up; sent as strings. GH₵ on screen,
  "GHS" in SMS and PDFs.
- **Who pays an item:** `all` (everyone), `family` (the eldest child of a family only),
  `opted_in` (feeding: students who opted in), `transport` (the bus: opted in until the
  transport module knows who rides).
- **Families:** students who share any guardian, joined up (union-find). The eldest by date of
  birth (then by record) is the family's first child.
- **Discounts:** each worked out on the fees, not on each other, and together never below
  zero. Sibling (younger siblings; the structure can switch it off), staff child (a guardian
  who is staff: same account or phone), scholarships and bursaries for chosen students
  (approved straight away, or by a School Admin when "needs approval" is on). Percent or a
  fixed amount, on all fees or tuition only, for a range of terms.
- **Early payment:** "5% before 15 Jan" comes off when a payment clears the rest of the
  balance in time: the payment must be exactly the balance less the discount. It's added as
  an invoice line, and removed again if that payment is reversed.
- **Status:** `paid` (nothing owing), `overdue` (past due with money owing), `part_paid`,
  `unpaid`, plus `cancelled` and `carried`.
- **Payments:** above zero, not more than the balance, the full balance when the structure
  doesn't allow part payments. MoMo needs the network. MoMo, bank, card and cheque need a
  reference, and a reference can be recorded only once (reversed payments don't count).
  Payment dates can't be in the future.
- **Plans:** instalments in date order, one per date, none in the past, at most the
  structure's maximum, adding up to the balance. A new plan replaces the old one.
- **Reminders:** an SMS to the primary guardian, once a day per invoice.
- **Late fee:** once per invoice, the morning after the due date, if money is still owed.

## 4. Decisions

| Decision | Why |
| --- | --- |
| Totals (`total`, `paid`) are kept on the invoice and recomputed from lines and payments after each change | Lists, the overview and defaulters filter and add up without joining lines |
| One live invoice per student per term (a partial unique constraint) | Generating twice, or two people pressing the button, can't double-bill |
| Generation runs in a Celery job (202 Accepted) | A school of 1,200 students makes 1,200 invoices and texts their guardians |
| Carried balances close the old invoice (state `carried`) instead of leaving two debts | The guardian sees one number to pay; cancelling the new invoice reopens the old one |
| Payments are reversed, never deleted; receipts keep their numbers | The cash book must balance, and receipt numbers must never be reused |
| Invoice and receipt numbers: `INV-2026-0001`, `RC-2026-0001` from the per-school counter | Readable, per year, no gaps from deleted rows |
| "Payment received" defaults to SMS on (in-app, email and SMS) | In Ghana a text receipt is what parents expect. Staff alerts carry no SMS text, so staff aren't texted |
| No online payments yet | The provider isn't chosen. `payments.record()` is the single place a webhook will call |

## 5. Tests

- `test_rules.py` (pure): billing with family items, opt-ins and discounts, families and
  eldest, status, payment problems, early discount, plans.
- `test_api.py`: structures (clash, copy, delete), scholarship approval, preview and
  generation (siblings, opt-ins, SMS, idempotent), payments (checks, receipt SMS, staff
  notification, duplicate reference, PDF, reverse), early payment, part payments off,
  defaulters/reminders/plans/CSV, late fees, carry-over and cancel, overview, the parent view,
  and the module switch.

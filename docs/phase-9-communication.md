# Phase 9: Announcements, notifications, messages and templates

Status: implemented. Tests are in `apps/communication/tests/`.
Screens: Communication 07/01 (Announcements), 07/02 (Compose), 07/03 (Notifications),
07/04 (Messages), 07/05 (New message / group chat) and 07/06 (Message templates).

## 1. Where it lives

| What | Where | Database |
| --- | --- | --- |
| In-app notifications and preferences | `notifications` (shared app): the existing `Notification` and `NotificationPreference`, with school events in `SCHOOL_EVENTS` | The school's |
| Templates, announcements, attachments, chat | `communication` (new) | The school's |
| Sending | `messaging`: `send_sms` (Arkesel bulk), new `send_bulk_email` (Resend batches), new `balance()` on SMS backends | The school's message log |
| Scheduled sending | Celery beat (every minute) → `communication.tasks.send_due_announcements` | Each school's, in turn |

The school events are kept apart from the console's, so the console's settings screen doesn't
change. Their channel defaults follow the design: student absent goes in-app and by SMS;
grades published goes by all three.

Out of scope:

| Item | Comes in |
| --- | --- |
| "Payment received", "Fee reminder" templates and events | Phase 10, fees |
| "Document uploaded", "Library overdue" events (listed, not yet sent) | Their modules |
| Attendance summary ("45 students absent this morning") | With the dashboards |
| Push notifications to phones, live chat (WebSocket) | With the mobile app |
| Welcome-to-portal template (invitations keep their own text: it has a one-time link) | Later |
| Promotional email list management (unsubscribe) | Before any marketing email |

## 2. Endpoints (all under `/api/v1/`, school addresses only)

| Screen | Endpoint | Permission |
| --- | --- | --- |
| 07/03 | `GET notifications/?filter=&category=`, `GET notifications/counts/`, `POST notifications/<id>/read/`, `POST notifications/read-all/`, `GET/PUT notifications/preferences/` | signed in |
| 07/01 | `GET announcements/?audience=&q=`, `GET announcements/side/` (scheduled & drafts, Reach), `POST announcements/<id>/read/`, `GET announcements/<id>/attachment/` | `announcements.view` |
| 07/02 | `GET announcements/options/`, `POST announcements/estimate/`, `POST announcements/`, `PATCH/DELETE announcements/<id>/`, `POST attachments/` | `announcements.create` |
| 07/06 | `GET message-templates/`, `POST message-templates/preview/` | `announcements.view` |
| 07/06 | `POST message-templates/`, `PATCH/DELETE message-templates/<id>/`, `POST message-templates/<id>/test/` | `settings.edit` |
| 07/04 | `GET messages/?tab=&q=`, `GET messages/<id>/?before=&after=`, `POST messages/<id>/read/`, `GET messages/<id>/messages/<m>/attachment/` | `messages.view` (Messaging module) |
| 07/05 | `POST messages/` (direct or group), `GET messages/contacts/`, `GET messages/quick-groups/`, `POST messages/<id>/` (send), `POST messages/<id>/people/`, `DELETE messages/<id>/people/<account>/` | `messages.create` |

## 3. Decisions

**Notifications.**
- Each event has defaults, and each person can change in-app, SMS and email per event.
- People only see events for their kind of account (staff, parent or student) and for modules
  that are on.
- **New announcement:** SMS and email are locked, because the sender chose those channels.
  The person can only switch off the in-app bell.
- **New message:** the bell keeps one unread notice per conversation and updates it, rather
  than adding one per message. Opening the conversation clears it.
- **Duplicates:** a notice that might repeat (a resubmitted register, a retried job) has a
  key, so it's created once.

**What sends them now:**

| Event | Who gets it | When |
| --- | --- | --- |
| Student absent | The primary guardian's portal account | A register is submitted |
| Results submitted | Approvers (head teacher, admins) | A teacher submits a gradebook |
| Grades published | The primary guardian and the student | Report cards are published |
| New announcement | Everyone it reaches | An announcement is sent |
| New message | The other people in the conversation | A message is posted |
| New staff joined | Admins | A staff invitation is accepted |

**Message templates.**
- **Student absent** and **Report card ready** are system templates, created with default
  wording the first time they're needed. Schools change the SMS, email and app text, choose
  channels, and can turn "Send automatically" off. System templates can't be deleted.
- **Placeholders:** only those listed for each template are accepted, so an unknown
  `{placeholder}` is refused on save. Text is filled with the student's and the school's
  details; the school's short name and phone come from its profile.
- **The editor:** the preview uses sample values (Yaw, JHS 2B, 23 Nov 2026). The SMS length
  counts parts after swapping typographic and Ghanaian characters (’ ₵ ɛ ɔ) for plain ones,
  as sent.
- **"Send test to me"** goes to your own phone or email.
- **Schools' own templates** (such as Emergency closure) can use the school placeholders.
  They're offered on the announcement form.

**Absence and report-card messages (changed from Phases 7 and 8).**
- They use the templates.
- A guardian with a portal account gets the channels they chose: in-app, SMS, email.
- A guardian without one gets an SMS.
- The register's "Send SMS to guardians" box still decides SMS and email. The in-app notice
  always goes.
- **Fix:** with two guardians, the absence SMS used to go to the last one linked rather than
  the primary. It now goes to the primary.

**Announcements.**
- **Audiences:**
  - **Everyone:** all of the below.
  - **All staff:** active staff accounts, plus staff with no account who have a phone or
    email.
  - **All parents:** guardians of active students, whether or not they have an account.
  - **Students:** student portal accounts.
  - **Specific classes:** their students, plus their parents and class teachers if ticked.
  - People are counted once, so a teacher who is also a parent gets one copy.
- **Channels:**
  - **In-app:** for account-holders.
  - **SMS:** goes to everyone with a phone, as one Arkesel bulk request per 100 numbers. The
    text is "{school}: {title}" then the message.
  - **Email:** goes to everyone with an email, through Resend's batch API in 100s. Each
    person gets their own copy.
  - **Attachments** aren't emailed (Resend's batch API doesn't take them). The email says to
    open the announcement in the portal.
- **The estimate:** it shows people, in-app recipients, SMS recipients and parts, credits
  (recipients × parts) and email recipients.
- **Who can send:**
  - The office (whole-school scope) can send to any audience, by any channel, and pin.
  - Teachers send to their own classes, in-app only, with no pinning.
- **Delivery:**
  - Save draft, send now (a background job), or schedule up to 90 days ahead.
  - Celery beat checks every minute. The job records recipients once; SMS and email chunks
    have their own keys, so a retry never sends twice.
- **Feed:** pinned first, then newest.
  - The office sees every sent announcement; others see the ones they received or wrote.
  - "Read by X of Y" counts account-holders who opened it. Only the office and the author
    see it.
- **Reach:** sent this month, average read rate, and SMS credits from Arkesel (cached for
  10 minutes).
  - **The balance check:** Arkesel's `GET /api/v2/clients/balance-details` is read
    defensively. If it fails, the figure shows as unknown, and sending isn't affected.

**Attachments.** A PDF, PNG or JPEG up to 10 MB, checked from the file's first bytes rather
than its name.
- They're kept in the school's database, like the logo, until a file store is chosen.
- Downloads check that you can see the announcement or are in the conversation.
- Filenames are cleaned before being put in download headers.

**Messages & chat.**
- **Who can message whom:**
  - Staff can message anyone.
  - Parents can message staff who lead or teach their children's classes, plus the office.
  - Students can message their teachers.
  - Nobody else.
- **Conversations:**
  - **Direct:** one conversation per pair. Starting again reopens it.
  - **Groups:** created by staff, with the creator as admin. "Only admins can post" makes a
    group one-way. Admins add and remove people; anyone can leave.
  - **System lines** ("Kojo added Kwesi") don't count as unread.
  - **Header:** "Parent of Efua (JHS 2B) and Kofi (P4A)" for parents; role and position for
    staff.
- **Quick add:** "All JHS 2 teachers" (class teachers and subject teachers of the level),
  "JHS 2B parents" (guardians with portal accounts) and "Heads of department". Each lists only
  people you're allowed to message.
- **Updates:** the app polls with `?after=<last message id>`. Opening a conversation marks it
  read.
- **The module:** chat is the optional Messaging module. When it's off, these endpoints
  answer `module_off`.

## 4. Testing

- **`apps/communication/tests/test_rules.py`** (no database):
  - placeholders and rendering
  - the default absence SMS fitting one message
  - SMS parts and character sets
  - channels and credits
  - who may message whom
  - snippets
- **`apps/messaging/tests/test_arkesel.py`:** reading the balance defensively.
- **`apps/communication/tests/test_api.py`:**
  - the notification centre: dedupe, categories, settings, locked channels
  - a staff member joining notifies the admins
  - templates: placeholders, preview, turning off, test send, own templates
  - announcements:
    - to everyone by all channels: one bulk SMS, separate emails, feed, read receipts, Reach
    - teachers limited to their classes and to in-app
    - scheduling, then sending when due
    - attachments
  - messaging: off as a module, then a parent–teacher chat (unread, bell, polling, one
    conversation per pair) and group chats (admins-only, leaving)
- **Updated earlier tests:** the absence SMS now asserts the template's words.

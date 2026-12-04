# Phase 11: Backups, restore and archiving

Status: implemented. Tests are in `apps/backups/tests/`.
Screens: Platform console 09 (Tenant databases: "Backup all", "Last backup", Archived), and the
school detail's backups. It also covers the audit log's 7-year retention promised in Phase 2.

## 1. Where it lives

| What | Where | Database |
| --- | --- | --- |
| Encryption (AES-256-GCM in 1 MiB chunks) | `apps/backups/crypto.py` (pure) | none |
| The file inside: manifest + one COPY file per table | `apps/backups/archive.py` (pure) | none |
| Which backups to keep | `apps/backups/retention.py` (pure) | none |
| Storage: a folder (local) or S3-compatible (R2, S3, B2) | `apps/backups/storage.py` | none |
| Making and loading snapshots | `apps/backups/engine.py` | the one backed up or restored |
| Backups, restores, drills, archive, purge, housekeeping | `apps/backups/jobs.py` | platform (records) |
| Records | `Backup`, `Restore` (`apps/backups/models.py`) | platform |
| Audit retention | `apps/backups/audit_retention.py` | each |
| Jobs and schedule | `apps/backups/tasks.py`, `CELERY_BEAT_SCHEDULE` | |
| Console API | `apps/backups/console_views.py` | platform |
| Commands | `backup_now`, `backup_drill`, `restore_backup` | |

Database helpers were added to `apps/tenancy/databases.py`: `connect`, `create_named`,
`drop_named`, `exists_named`, `sizes`, `register_alias`. `register()` now re-points a school's
connection alias when its database changes (after a restore), but only for aliases it set up
itself. `statuses.DB_RESTORING` makes a school answer 503 while it's restored.

Out of scope:

| Item | Why / when |
| --- | --- |
| Downloading a backup from the console | Backups hold every pupil's records; download happens only through the bucket's own access controls |
| Restoring a single record or table | A whole-school restore into a new database is safe and undoable; partial restores come if schools need them |
| Point-in-time (to the minute) per school | Render's server-level PITR still covers that |
| A second worker just for backups | Add one if nights get long; see §7 |

## 2. Why not pg_dump

Render's native Python runtime has a `pg_dump`, but its version isn't tied to the database's,
and `pg_dump` refuses to dump a newer server. Render's own backup template gets around this
with Docker, which this project doesn't use. So backups are made in Python, with the same
guarantees:

- **One consistent moment:** the whole read is one `REPEATABLE READ READ ONLY`
  transaction, so every table is read at the same instant (`pg_dump` does the same).
- **Streamed, not loaded:** each table goes out with `COPY ... TO STDOUT` to a temp file.
  Memory stays flat however large a school is.
- **Exactly the same data back:** PostgreSQL's COPY text format round-trips every type we
  use (text with tabs and newlines, bytea, JSON, numbers, dates). Each line is one row, so
  rows are counted as they're written.
- **Schema by migrations:** the manifest records the migrations applied at that moment.
  A restore migrates a new database to exactly that state, loads the data, then migrates
  forward to the current release. Old backups therefore restore into new code, with data
  migrations running as they would have live.

## 3. The file

```
backup.kebk  =  encrypt( gzip( tar( manifest.json, tables/0001.copy, tables/0002.copy, … ) ) )
```

- **The manifest records:** format version, kind, database, school, time, server version,
  the app release, migrations per app, and per table its columns (explicitly, so dropped
  and generated columns don't matter) and row count.
- **Reading is strict:** only the manifest and the table files it names are opened, by
  exact name. Table and column names are checked against a strict pattern and quoted.
- **Encryption, the STREAM construction:**
  - The header is `KEBK`, a version, an 8-byte key id and a 7-byte random nonce prefix.
  - Each 1 MiB chunk is sealed with AES-256-GCM. Its nonce is the prefix, the chunk
    number and a last-chunk flag, and the header is authenticated with every chunk.
  - So a reader detects a changed byte, reordered chunks, a file cut short, or bytes added
    at the end.
- **The key:** derived from `BACKUP_ENCRYPTION_KEY` with HKDF-SHA256. The key id lets old
  keys (`BACKUP_ENCRYPTION_OLD_KEYS`) read old backups after a rotation.
- **Integrity:** the stored file's SHA-256 is kept on the `Backup` record and checked
  before every restore.
- **Names in storage:**
  - `schools/<subdomain>/YYYY/MM/DD/<time>-<kind>-<id>.kebk`
  - `platform/YYYY/MM/DD/…`
  - `audit/<database>/<YYYY-MM>.jsonl.gz.kebk`

  You can find the newest platform backup by name, even with no platform database.

## 4. Restore, step by step

1. **Who:** a Platform Super Admin, who types the school's subdomain to confirm
   (`POST console/backups/<id>/restore/`).
2. **Maintenance:** the school's database status becomes `restoring`, so the school
   answers 503 "We're updating…".
3. **Safety backup** of the current database (kind `pre_restore`). If it fails, the
   restore stops. A Super Admin can skip it (`"safety_backup": false`) when the current
   database is too broken to read.
4. **Load:**
   - Create `tenant_<subdomain>_r<n>`, download the backup, check the SHA-256, decrypt.
   - Migrate to the backup's migrations.
   - In one transaction: TRUNCATE, then COPY every table in. Django's foreign keys are
     `DEFERRABLE INITIALLY DEFERRED`, so the order doesn't matter, and
     `SET CONSTRAINTS ALL IMMEDIATE` checks every link before committing.
   - Move each id sequence past the highest id, and compare row counts with the manifest.
   - Migrate forward, and clear sessions.
5. **Switch:** in one platform transaction, the school's `database_name` points at the
   new database and its status is healthy again. Each running process re-points its
   connection on its next request.
6. **Undo:** the replaced database is kept for `RESTORE_UNDO_DAYS` (7).
   `POST console/restores/<id>/undo/` switches back. Housekeeping then drops whichever
   database is no longer used.

**If any step fails:** the new database is dropped, the school goes back to its own
untouched database and status, and the console team is alerted. A restore whose worker
died is cleaned up the same way by housekeeping after 6 hours.

**A database is only ever dropped by name after checking** that no school, and not the
platform, uses it.

## 5. Archive, unarchive, purge

- **Archive** (`POST console/schools/<id>/archive/`, Super Admin, school suspended):
  1. Take a final backup (kind `archive`).
  2. Run a drill of it: restore into a scratch database, check it, drop the scratch.
  3. The school becomes `archived`, and its database is dropped.

  If the backup or the drill fails, nothing is removed.
- **Unarchive:** restores the final backup into a new database. The school comes back
  **suspended**, so a person reactivates it deliberately.
- **Purge:** for archived schools only, at least `ARCHIVE_PURGE_AFTER_DAYS` (90) after
  archiving. It deletes all of the school's backups from storage and soft-deletes the
  school record. The audit log keeps the event.

## 6. Disaster recovery

| What's lost | What to do |
| --- | --- |
| One school's data is wrong (mistake, bad import) | Console → restore that school from a backup before the mistake; undo if it was the wrong one |
| A school database is gone or unreadable | Same: restore its latest backup, with `"safety_backup": false` (there's nothing left to save first) |
| The whole Render Postgres instance | Prefer Render's point-in-time recovery. If that's unavailable: create a new Postgres, then `restore_backup --platform` the newest `platform/…` backup into it, point `DATABASE_URL` at it, redeploy, then restore each school from its newest `schools/<subdomain>/…` backup with `restore_backup` and set each school's database name |
| The encryption key | Nothing can be done: this is why it goes in your password manager |

```powershell
python manage.py restore_backup --platform --into platform_restored --key platform/2026/11/27/20261127T020000Z-scheduled-ab12cd34.kebk
python manage.py restore_backup --into tenant_northbridge_r9 --key schools/northbridge/2026/11/27/...kebk
```

`restore_backup` never changes or drops an existing database. It only needs the server's
URL, not the platform database.

## 7. Operations

- **Schedule (Africa/Accra):**
  - Nightly backups at 02:00. One job per database: the platform first, then every school
    that's live or suspended.
  - Housekeeping at 05:40: retention, databases replaced by restores, dead jobs.
  - The drill on Sundays at 04:10: the least recently checked latest backup.
  - Audit retention on the 1st of the month at 03:30.
- **Alerts:** any failed backup, restore, drill or archive notifies everyone with
  `databases.manage`, through the existing "Migration or backup failed" event (in-app,
  email, SMS).
- **Capacity:** the worker runs 2 jobs at a time, so nightly backups queue up and a
  school's SMS may wait a few minutes around 02:00. When nights get long, add a second
  worker for a `backups` queue.
- **Costs:** a school is a few hundred MB uncompressed and much less gzipped. 34 backups
  per school at R2's US$0.015/GB-month is pennies a school.
- **Key rotation:** set a new `BACKUP_ENCRYPTION_KEY` and put the old one in
  `BACKUP_ENCRYPTION_OLD_KEYS`. Keep it there until the last backup made with it has
  expired (13 months).

## 8. Audit retention

Events older than `AUDIT_RETENTION_YEARS` (7) are written out, a month per file, encrypted,
to storage. The stored size is checked first; only then are those rows deleted. Each database
(platform and every school) is done separately. `AuditEvent.delete()` still refuses
one-off deletes, so retention is the only way rows ever leave.

## 9. Tests

- `test_pure.py` (no database):
  - Encryption round-trips at chunk edges.
  - Tampering, truncation, reordering, extra bytes and wrong or old keys are caught.
  - The archive round-trips and refuses odd names.
  - Migration targets, and the retention policy.
- `test_console_api.py`: permissions (Super Admin only for restore and archive), typed
  confirmations, "not set up", busy databases, archive and purge guard rails.
- `test_backups_db.py` (`tenant_db`, real databases):
  - Back up, restore through the API, check the data and ids, undo, then housekeeping
    drops the unused database.
  - A drill, then archive (the database is dropped), purge refused, unarchive.
  - A platform backup and its drill.
  - A failed restore leaves the school untouched.
- The SQL the engine relies on was checked against PostgreSQL 16: the catalog queries,
  COPY of tabs, newlines, bytea and JSON, a child loaded before its parent, a
  self-reference, the deferred-constraint failure rolling everything back, and the
  sequences.

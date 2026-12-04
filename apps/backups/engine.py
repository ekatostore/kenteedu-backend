"""Making and loading database snapshots, without pg_dump.

Snapshot: one read-only REPEATABLE READ transaction (so every table is read at the same
moment, like pg_dump does), each table streamed out with COPY ... TO STDOUT into a temp file,
then everything packed (archive.py) and encrypted (crypto.py). Memory use stays flat however
big a school gets. The migrations applied at that moment are recorded in the manifest.

Load, into a new, empty database:
1. migrate it to exactly the migrations the snapshot recorded (so its tables match);
2. in one transaction: empty every table, COPY each table back in (Django's foreign keys are
   DEFERRABLE INITIALLY DEFERRED, so the order doesn't matter), then check the constraints;
3. move each id sequence past the highest id;
4. count the rows against the manifest;
5. migrate forward to the current code (data migrations run, as they would have live);
6. clear sessions, so everyone signs in again.
"""

import io
import logging
import os
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from psycopg import IsolationLevel, sql

from apps.tenancy import databases, schema

from . import archive, crypto

logger = logging.getLogger(__name__)
SKIP_TABLES = {"django_migrations"}  # recreated by migrate, from the manifest
COPY_BLOCK = 1024 * 1024


class RestoreError(Exception):
    pass


@dataclass
class Snapshot:
    path: str  # the encrypted file
    manifest: dict
    size_bytes: int
    sha256: str
    rows: int = 0
    tables: dict[str, int] = field(default_factory=dict)


@contextmanager
def workdir():
    base = settings.BACKUP_WORK_DIR or None
    if base:
        os.makedirs(base, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kenteedu-backup-", dir=base) as path:
        yield path


def current_key() -> bytes:
    return crypto.derive_key(settings.BACKUP_ENCRYPTION_KEY)


def all_keys() -> dict[bytes, bytes]:
    return crypto.keyring([settings.BACKUP_ENCRYPTION_KEY, *settings.BACKUP_ENCRYPTION_OLD_KEYS])


# --- snapshot --------------------------------------------------------------------------------


def _tables(cursor) -> list[str]:
    cursor.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition "
        "ORDER BY c.relname"
    )
    return [row[0] for row in cursor.fetchall() if row[0] not in SKIP_TABLES]


def _columns(cursor, table: str) -> list[str]:
    cursor.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 "
        "AND NOT attisdropped AND attgenerated = '' ORDER BY attnum",
        [f'public."{table}"'],
    )
    return [row[0] for row in cursor.fetchall()]


def snapshot(
    server,
    database: str,
    *,
    kind: str,
    school: dict | None,
    folder: str,
    log: Callable[[str], None] = logger.info,
) -> Snapshot:
    """Read the whole database into an encrypted file in folder."""
    files: list[tuple[str, str]] = []
    entries: list[dict] = []
    counts: dict[str, int] = {}
    with databases.connect(server, database) as connection:
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        connection.read_only = True
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            server_version = cursor.fetchone()[0]
            cursor.execute("SELECT app, name FROM django_migrations ORDER BY id")
            applied = [(app, name) for app, name in cursor.fetchall()]
            for index, table in enumerate(_tables(cursor), start=1):
                archive.check_identifier(table)
                columns = [archive.check_identifier(c) for c in _columns(cursor, table)]
                name = archive.table_file(index)
                target = os.path.join(folder, f"{index:04d}.copy")
                rows = 0
                statement = sql.SQL("COPY {} ({}) TO STDOUT").format(
                    sql.Identifier("public", table),
                    sql.SQL(", ").join(sql.Identifier(c) for c in columns),
                )
                with open(target, "wb") as out, cursor.copy(statement) as copy:
                    for block in copy:
                        data = bytes(block)
                        rows += data.count(b"\n")  # COPY text: one line per row
                        out.write(data)
                files.append((name, target))
                entries.append({"name": table, "file": name, "columns": columns, "rows": rows})
                counts[table] = rows
    manifest = {
        "format": archive.FORMAT,
        "kind": kind,
        "database": database,
        "school": school,
        "created_at": timezone.now().isoformat(),
        "server_version": server_version,
        "release": schema.current_release(),
        "migrations": archive.migration_targets(applied),
        "applied": applied,
        "tables": entries,
    }
    packed = os.path.join(folder, "backup.tar.gz")
    archive.write(packed, manifest, files)
    for _, path in files:
        os.remove(path)
    sealed = os.path.join(folder, "backup.kebk")
    size = crypto.encrypt_file(packed, sealed, current_key())
    os.remove(packed)
    total = sum(counts.values())
    log(f"Backed up {len(counts)} tables, {total} rows ({size} bytes encrypted).")
    return Snapshot(sealed, manifest, size, crypto.sha256_file(sealed), total, counts)


# --- load ------------------------------------------------------------------------------------


def unpack(sealed: str, folder: str) -> str:
    """Decrypt a downloaded backup; returns the inner archive's path."""
    packed = os.path.join(folder, "restore.tar.gz")
    try:
        crypto.decrypt_file(sealed, packed, all_keys())
    except crypto.BackupCryptoError as error:
        raise RestoreError(str(error)) from error
    return packed


def _migrate_to(alias: str, targets: dict[str, str], log) -> None:
    connection = connections[alias]
    executor = MigrationExecutor(connection)
    graph = executor.loader.graph
    apps_with_migrations = {app for app, _ in graph.nodes}
    missing = [f"{a}.{n}" for a, n in targets.items() if (a, n) not in graph.nodes]
    if missing:
        raise RestoreError(
            "This backup was made by a release whose migrations no longer exist here: "
            + ", ".join(sorted(missing))
        )
    plan_targets = [(app, targets.get(app)) for app in sorted(apps_with_migrations)]
    plan = executor.migration_plan(plan_targets)
    log(f"Preparing the tables as they were ({len(plan)} migrations).")
    executor.migrate(plan_targets, plan=plan)


def _raw(alias: str):
    """The psycopg connection behind a Django alias (autocommit, like Django's)."""
    connections[alias].ensure_connection()
    return connections[alias].connection


def _copy_in(alias: str, reader: archive.Reader, log) -> None:
    raw = _raw(alias)
    tables = reader.manifest["tables"]
    if not tables:
        raise RestoreError("The backup has no tables.")
    with raw.transaction(), raw.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        cursor.execute(
            sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(
                sql.SQL(", ").join(sql.Identifier("public", t["name"]) for t in tables)
            )
        )
        for entry in tables:
            statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
                sql.Identifier("public", entry["name"]),
                sql.SQL(", ").join(sql.Identifier(c) for c in entry["columns"]),
            )
            source = reader.table(entry)
            with cursor.copy(statement) as copy:
                for block in iter(lambda s=source: s.read(COPY_BLOCK), b""):
                    copy.write(block)
        try:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # check the links now
        except Exception as error:
            raise RestoreError(f"The backup's data doesn’t fit together: {error}") from error
    log(f"Loaded {len(tables)} tables.")


def _reset_sequences(alias: str, tables: list[dict]) -> None:
    raw = _raw(alias)
    with raw.transaction(), raw.cursor() as cursor:
        for entry in tables:
            for column in entry["columns"]:
                cursor.execute(
                    "SELECT pg_get_serial_sequence(%s, %s)",
                    [f'public."{entry["name"]}"', column],
                )
                sequence = cursor.fetchone()[0]
                if not sequence:
                    continue
                cursor.execute(
                    sql.SQL(
                        "SELECT setval(%s::regclass, COALESCE(MAX({c}), 1), "
                        "MAX({c}) IS NOT NULL) FROM {t}"
                    ).format(c=sql.Identifier(column), t=sql.Identifier("public", entry["name"])),
                    [sequence],
                )


def _count(alias: str, tables: list[dict]) -> dict[str, int]:
    raw = _raw(alias)
    found = {}
    with raw.cursor() as cursor:
        for entry in tables:
            cursor.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("public", entry["name"]))
            )
            found[entry["name"]] = cursor.fetchone()[0]
    return found


def load(
    packed: str,
    alias: str,
    *,
    log: Callable[[str], None] = logger.info,
    migrate_forward: bool = True,
) -> dict:
    """Load an unpacked backup into the (new, empty) database behind alias. Returns the
    manifest."""
    with archive.open_archive(packed) as reader:
        manifest = reader.manifest
        _migrate_to(alias, manifest["migrations"], log)
        _copy_in(alias, reader, log)
    _reset_sequences(alias, manifest["tables"])
    counted = _count(alias, manifest["tables"])
    wrong = [t["name"] for t in manifest["tables"] if counted.get(t["name"]) != t["rows"]]
    if wrong:
        raise RestoreError("Row counts don’t match the backup for: " + ", ".join(wrong))
    log(f"Checked {sum(counted.values())} rows in {len(counted)} tables.")
    if migrate_forward:
        output = io.StringIO()
        call_command(
            "migrate", database=alias, interactive=False, verbosity=1, stdout=output, no_color=True
        )
        applied = [ln.strip() for ln in output.getvalue().splitlines() if "Applying" in ln]
        log(f"Brought up to date ({len(applied)} newer migrations).")
    raw = _raw(alias)
    with raw.transaction(), raw.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.django_session')")
        if cursor.fetchone()[0]:
            cursor.execute("TRUNCATE django_session")  # everyone signs in again
    connections[alias].close()
    return manifest

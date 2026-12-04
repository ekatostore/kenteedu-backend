"""Pure tests (no database): stream encryption, the archive format, retention, names."""

import io
import os
from datetime import UTC, date, datetime, timedelta

import pytest

from apps.backups import archive, crypto, retention

SECRET = "x" * 40
OTHER = "y" * 40


def _roundtrip(data: bytes, *, chunk: int = 16) -> bytes:
    key = crypto.derive_key(SECRET)
    sealed = io.BytesIO()
    crypto.encrypt_stream(io.BytesIO(data), sealed, key, chunk=chunk)
    out = io.BytesIO()
    crypto.decrypt_stream(io.BytesIO(sealed.getvalue()), out, crypto.keyring([SECRET]))
    return out.getvalue()


@pytest.mark.parametrize("size", [0, 1, 15, 16, 17, 32, 100])
def test_encrypt_then_decrypt(size):
    data = os.urandom(size)
    assert _roundtrip(data) == data


def _sealed(data: bytes, chunk: int = 16) -> bytes:
    out = io.BytesIO()
    crypto.encrypt_stream(io.BytesIO(data), out, crypto.derive_key(SECRET), chunk=chunk)
    return out.getvalue()


def _open(blob: bytes, secrets=(SECRET,)):
    crypto.decrypt_stream(io.BytesIO(blob), io.BytesIO(), crypto.keyring(secrets))


def test_tampering_truncation_and_wrong_keys_are_caught():
    blob = _sealed(b"a" * 50)  # four chunks of up to 16 bytes
    changed = bytearray(blob)
    changed[30] ^= 1
    with pytest.raises(crypto.BackupCryptoError, match="changed"):
        _open(bytes(changed))
    with pytest.raises(crypto.BackupCryptoError):
        _open(blob[:-5])
    # Dropping whole chunks off the end: the new last chunk isn't marked last.
    chunk_size = 4 + 16 + crypto.TAG_SIZE
    with pytest.raises(crypto.BackupCryptoError, match="cut short"):
        _open(blob[: crypto.HEADER_SIZE + 2 * chunk_size])
    with pytest.raises(crypto.BackupCryptoError, match="extra bytes"):
        _open(blob + b"!")
    with pytest.raises(crypto.BackupCryptoError, match="key we don’t have"):
        _open(blob, secrets=(OTHER,))
    with pytest.raises(crypto.BackupCryptoError, match="isn’t an encrypted backup"):
        _open(b"PK\x03\x04 not ours")
    # Old keys still read old backups.
    _open(blob, secrets=(OTHER, SECRET))


def test_chunks_cant_be_reordered():
    blob = _sealed(b"a" * 16 + b"b" * 16 + b"c" * 8)
    head, rest = blob[: crypto.HEADER_SIZE], blob[crypto.HEADER_SIZE :]
    size = 4 + 16 + crypto.TAG_SIZE
    first, second, third = rest[:size], rest[size : 2 * size], rest[2 * size :]
    with pytest.raises(crypto.BackupCryptoError):
        _open(head + second + first + third)


def test_short_keys_are_refused():
    with pytest.raises(ValueError):
        crypto.derive_key("too short")


def test_archive_roundtrip(tmp_path):
    table = tmp_path / "t.copy"
    table.write_bytes(b"1\tAma\n2\tKofi\n")
    manifest = {
        "format": archive.FORMAT,
        "kind": "school",
        "database": "tenant_northbridge",
        "created_at": "2026-11-27T02:00:00+00:00",
        "migrations": {"people": "0004_x"},
        "tables": [
            {
                "name": "people_student",
                "file": archive.table_file(1),
                "columns": ["id", "name"],
                "rows": 2,
            }
        ],
    }
    path = str(tmp_path / "b.tar.gz")
    archive.write(path, manifest, [(archive.table_file(1), str(table))])
    with archive.open_archive(path) as reader:
        assert reader.manifest["database"] == "tenant_northbridge"
        assert reader.table(reader.manifest["tables"][0]).read() == b"1\tAma\n2\tKofi\n"


def test_archive_refuses_odd_names(tmp_path):
    bad = {
        "format": archive.FORMAT,
        "kind": "school",
        "database": "x",
        "created_at": "now",
        "migrations": {},
        "tables": [{"name": "people; DROP", "file": "tables/0001.copy", "columns": []}],
    }
    with pytest.raises(archive.ArchiveError):
        archive.check_manifest(bad)
    bad["tables"][0].update(name="ok", file="../../etc/passwd")
    with pytest.raises(archive.ArchiveError):
        archive.check_manifest(bad)
    with pytest.raises(archive.ArchiveError):
        archive.check_manifest({**bad, "format": 99})


def test_migration_targets_take_each_apps_last():
    applied = [("people", "0001"), ("fees", "0001"), ("people", "0002"), ("fees", "0002")]
    assert archive.migration_targets(applied) == {"people": "0002", "fees": "0002"}


def _nightly(days_ago: int, today: date, n: int) -> retention.Item:
    moment = datetime.combine(today - timedelta(days=days_ago), datetime.min.time(), UTC)
    return retention.Item(n, moment.replace(hour=2), retention.SCHEDULED)


def test_retention_keeps_daily_weekly_monthly():
    today = date(2026, 11, 27)
    items = [_nightly(d, today, d) for d in range(400)]  # a backup every night for 400 days
    kept = retention.keep(items, today=today)
    assert set(range(14)) <= kept  # the last 14 days
    assert len(kept) <= 14 + 8 + 12
    assert 399 not in kept  # older than 12 months
    # A week ago-ish and a few months ago are still covered.
    assert any(20 <= d < 28 for d in kept)
    assert any(150 <= d < 190 for d in kept)


def test_retention_other_kinds():
    today = date(2026, 11, 27)
    old = datetime(2026, 9, 1, tzinfo=UTC)
    recent = datetime(2026, 11, 20, tzinfo=UTC)
    items = [
        retention.Item(1, old, "manual"),
        retention.Item(2, recent, "manual"),
        retention.Item(3, old, "archive"),
        retention.Item(4, old, "pre_restore"),
    ]
    assert retention.to_delete(items, today=today) == {1, 4}
    # The newest nightly backup is always kept, however old.
    lone = [retention.Item(9, datetime(2020, 1, 1, tzinfo=UTC), retention.SCHEDULED)]
    assert retention.to_delete(lone, today=today) == set()


def test_backup_names_pass_the_storage_check():
    pytest.importorskip("django")
    from apps.backups.storage import StorageError, check_key

    for key in (
        "schools/te0cf7d9673/2026/11/27/20261127T025628Z-manual-1480b577.kebk",
        "platform/2026/11/27/20261127T020000Z-scheduled-c4dfa7f7.kebk",
        "audit/tenant_northbridge/2019-11.jsonl.gz.kebk",
    ):
        assert check_key(key) == key
    for bad in ("../etc/passwd", "/abs/path.kebk", "schools/x/../../y", "a b.kebk"):
        with pytest.raises(StorageError):
            check_key(bad)

"""Where backup files are kept: a folder (local development) or an S3-compatible bucket
(Cloudflare R2, AWS S3, Backblaze B2). Files are already encrypted before they get here."""

import os
import re
import shutil
from pathlib import Path

from django.conf import settings

_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,250}$")  # e.g. …/20261127T020000Z-…kebk


class StorageError(Exception):
    pass


class NotConfigured(StorageError):
    pass


def check_key(key: str) -> str:
    if not _KEY.match(key) or ".." in key or key.startswith("/"):
        raise StorageError(f"Unexpected backup name {key!r}.")
    return key


class FileStorage:
    """For your own computer: files under BACKUP_DIR."""

    name = "file"

    def __init__(self, root: str):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        return self.root / check_key(key)

    def put(self, key: str, source: str) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".part")
        shutil.copyfile(source, partial)
        os.replace(partial, target)  # never a half-written file under the real name

    def get(self, key: str, target: str) -> None:
        source = self._path(key)
        if not source.exists():
            raise StorageError(f"The backup file {key} is missing from storage.")
        shutil.copyfile(source, target)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def size(self, key: str) -> int | None:
        path = self._path(key)
        return path.stat().st_size if path.exists() else None


class S3Storage:
    """Any S3-compatible bucket. Large files go up in parts (boto3 handles it)."""

    name = "s3"

    def __init__(
        self, *, bucket: str, endpoint_url: str, region: str, access_key: str, secret_key: str
    ):
        import boto3
        from boto3.s3.transfer import TransferConfig
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region or None,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                retries={"max_attempts": 8, "mode": "standard"}, signature_version="s3v4"
            ),
        )
        self.transfer = TransferConfig(
            multipart_threshold=64 * 1024 * 1024, multipart_chunksize=64 * 1024 * 1024
        )

    def _call(self, action, *args, **kwargs):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return action(*args, **kwargs)
        except (BotoCoreError, ClientError) as error:
            raise StorageError(f"Backup storage: {error}") from error

    def put(self, key: str, source: str) -> None:
        self._call(
            self.client.upload_file, source, self.bucket, check_key(key), Config=self.transfer
        )

    def get(self, key: str, target: str) -> None:
        self._call(
            self.client.download_file, self.bucket, check_key(key), target, Config=self.transfer
        )

    def delete(self, key: str) -> None:
        self._call(self.client.delete_object, Bucket=self.bucket, Key=check_key(key))

    def _head(self, key: str):
        from botocore.exceptions import ClientError

        try:
            return self.client.head_object(Bucket=self.bucket, Key=check_key(key))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise StorageError(f"Backup storage: {error}") from error

    def exists(self, key: str) -> bool:
        return self._head(key) is not None

    def size(self, key: str) -> int | None:
        head = self._head(key)
        return int(head["ContentLength"]) if head else None


def configured() -> bool:
    return settings.BACKUP_STORAGE in ("file", "s3") and bool(settings.BACKUP_ENCRYPTION_KEY)


def get_storage():
    if not configured():
        raise NotConfigured(
            "Backups aren’t set up: set BACKUP_STORAGE and BACKUP_ENCRYPTION_KEY "
            "(docs/phase-11-backups.md)."
        )
    if settings.BACKUP_STORAGE == "file":
        return FileStorage(settings.BACKUP_DIR)
    return S3Storage(
        bucket=settings.BACKUP_S3_BUCKET,
        endpoint_url=settings.BACKUP_S3_ENDPOINT_URL,
        region=settings.BACKUP_S3_REGION,
        access_key=settings.BACKUP_S3_ACCESS_KEY_ID,
        secret_key=settings.BACKUP_S3_SECRET_ACCESS_KEY,
    )


def describe() -> str:
    if not configured():
        return "Not set up (Render point-in-time recovery only)"
    if settings.BACKUP_STORAGE == "file":
        return f"Folder: {settings.BACKUP_DIR}"
    where = settings.BACKUP_S3_ENDPOINT_URL or "AWS S3"
    return f"Bucket {settings.BACKUP_S3_BUCKET} ({where})"

"""Where document files are kept: a folder (local development) or a private S3-compatible
bucket (Cloudflare R2), separate from backups. Each school's files are under its own
prefix. Downloads from the bucket are short-lived signed links; from the folder, the API
sends the file itself."""

import os
import re
from pathlib import Path

from django.conf import settings

_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,250}$")


class StorageError(Exception):
    pass


class NotConfigured(StorageError):
    pass


def check_key(key: str) -> str:
    if not _KEY.match(key) or ".." in key or key.startswith("/"):
        raise StorageError(f"Unexpected document name {key!r}.")
    return key


class FileStorage:
    name = "file"

    def __init__(self, root: str):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        return self.root / check_key(key)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".part")
        partial.write_bytes(data)
        os.replace(partial, target)

    def read(self, key: str) -> bytes:
        path = self._path(key)
        if not path.exists():
            raise StorageError("The file is missing from storage.")
        return path.read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def link(self, key: str, *, filename: str, content_type: str) -> str | None:
        return None  # the API sends the file itself


class S3Storage:
    name = "s3"

    def __init__(self):
        import boto3
        from botocore.config import Config

        self.bucket = settings.DOCUMENTS_S3_BUCKET
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.DOCUMENTS_S3_ENDPOINT_URL or None,
            region_name=settings.DOCUMENTS_S3_REGION or None,
            aws_access_key_id=settings.DOCUMENTS_S3_ACCESS_KEY_ID,
            aws_secret_access_key=settings.DOCUMENTS_S3_SECRET_ACCESS_KEY,
            config=Config(
                retries={"max_attempts": 5, "mode": "standard"}, signature_version="s3v4"
            ),
        )

    def _call(self, action, **kwargs):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return action(**kwargs)
        except (BotoCoreError, ClientError) as error:
            raise StorageError(f"Document storage: {error}") from error

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._call(
            self.client.put_object,
            Bucket=self.bucket,
            Key=check_key(key),
            Body=data,
            ContentType=content_type,
        )

    def read(self, key: str) -> bytes:
        found = self._call(self.client.get_object, Bucket=self.bucket, Key=check_key(key))
        return found["Body"].read()

    def delete(self, key: str) -> None:
        self._call(self.client.delete_object, Bucket=self.bucket, Key=check_key(key))

    def link(self, key: str, *, filename: str, content_type: str) -> str | None:
        return self._call(
            self.client.generate_presigned_url,
            ClientMethod="get_object",
            Params={
                "Bucket": self.bucket,
                "Key": check_key(key),
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
                "ResponseContentType": content_type,
            },
            ExpiresIn=settings.DOCUMENTS_LINK_SECONDS,
        )


def configured() -> bool:
    return settings.DOCUMENTS_STORAGE in ("file", "s3")


def get_storage():
    if not configured():
        raise NotConfigured("Document uploads aren’t set up (DOCUMENTS_STORAGE).")
    if settings.DOCUMENTS_STORAGE == "file":
        return FileStorage(settings.DOCUMENTS_DIR)
    return S3Storage()

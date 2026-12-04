"""The backup's inner file: a gzipped tar with manifest.json first, then one file per table
holding PostgreSQL COPY text. Pure Python.

Reading never extracts to disk by the names inside the file: only the manifest and the table
files it lists are opened, by exact name, so a crafted file can't write anywhere.
"""

import io
import json
import re
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

FORMAT = 1
MANIFEST = "manifest.json"
_TABLE_FILE = re.compile(r"^tables/\d{4}\.copy$")
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_$]{0,62}$")


class ArchiveError(Exception):
    pass


def table_file(index: int) -> str:
    return f"tables/{index:04d}.copy"


def check_identifier(name: str) -> str:
    """Table and column names go into SQL (quoted, but checked anyway)."""
    if not _IDENTIFIER.match(name):
        raise ArchiveError(f"Unexpected name in the backup: {name!r}")
    return name


def check_manifest(manifest: dict) -> dict:
    if manifest.get("format") != FORMAT:
        raise ArchiveError(f"Unknown backup format {manifest.get('format')!r}.")
    for key in ("kind", "database", "created_at", "tables", "migrations"):
        if key not in manifest:
            raise ArchiveError(f"The backup's manifest has no {key!r}.")
    for table in manifest["tables"]:
        check_identifier(table["name"])
        for column in table["columns"]:
            check_identifier(column)
        if not _TABLE_FILE.match(table["file"]):
            raise ArchiveError(f"Unexpected file in the backup: {table['file']!r}")
    return manifest


def write(path: str, manifest: dict, files: list[tuple[str, str]]) -> None:
    """files: [(name in the archive, path on disk)], in the manifest's order."""
    check_manifest(manifest)
    with tarfile.open(path, "w:gz", compresslevel=6) as tar:
        body = json.dumps(manifest, indent=1, default=str).encode("utf-8")
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
        for name, source in files:
            tar.add(source, arcname=name, recursive=False)


@contextmanager
def open_archive(path: str) -> Iterator["Reader"]:
    try:
        tar = tarfile.open(path, "r:gz")  # noqa: SIM115 (closed below; open errors mapped)
    except (tarfile.TarError, OSError, EOFError) as error:
        raise ArchiveError("The backup's contents can’t be read.") from error
    try:
        yield Reader(tar)
    finally:
        tar.close()


class Reader:
    def __init__(self, tar: tarfile.TarFile):
        self._tar = tar
        self.manifest = check_manifest(json.loads(self._member(MANIFEST).read().decode("utf-8")))

    def _member(self, name: str) -> BinaryIO:
        try:
            member = self._tar.getmember(name)
        except KeyError as error:
            raise ArchiveError(f"The backup is missing {name}.") from error
        if not member.isfile():
            raise ArchiveError(f"{name} in the backup isn’t a file.")
        handle = self._tar.extractfile(member)
        if handle is None:
            raise ArchiveError(f"{name} in the backup can’t be read.")
        return handle

    def table(self, entry: dict) -> BinaryIO:
        return self._member(entry["file"])


def migration_targets(applied: list[tuple[str, str]]) -> dict[str, str]:
    """{app: its last applied migration}, from django_migrations rows in id order."""
    targets: dict[str, str] = {}
    for app, name in applied:
        targets[app] = name
    return targets

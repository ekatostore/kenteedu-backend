"""Encrypting backup files: AES-256-GCM in 1 MiB chunks (the STREAM construction). Pure
Python, with the cryptography package only.

A file is a header, then chunks. Each chunk is sealed with a nonce made of a random prefix
(the same for the whole file), the chunk's number and a "last chunk" flag, and the header is
authenticated with every chunk. So a reader detects any change to a chunk, chunks in the
wrong order, a file cut short, or extra bytes after the end, without holding the whole file
in memory.

    header = b"KEBK" | version (1) | key id (8) | nonce prefix (7)      (20 bytes)
    chunk  = length of the sealed chunk (4, big-endian) | sealed chunk
    nonce  = nonce prefix (7) | chunk number (4, big-endian) | last (1)

Keys come from a secret string (BACKUP_ENCRYPTION_KEY) through HKDF-SHA256. The key id is
the start of the key's SHA-256, so old keys can still read old backups after a rotation.
"""

import hashlib
import os
import struct
from collections.abc import Iterable
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"KEBK"
VERSION = 1
CHUNK = 1024 * 1024
HEADER_SIZE = 4 + 1 + 8 + 7
TAG_SIZE = 16
MIN_SECRET_LENGTH = 32


class BackupCryptoError(Exception):
    """The file can't be read: wrong key, changed, cut short, or not a backup."""


def derive_key(secret: str) -> bytes:
    if len(secret) < MIN_SECRET_LENGTH:
        raise ValueError(f"The backup key must be at least {MIN_SECRET_LENGTH} characters.")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"kenteedu-backups",
        info=b"backup-encryption-v1",
    ).derive(secret.encode("utf-8"))


def key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:8]


def keyring(secrets: Iterable[str]) -> dict[bytes, bytes]:
    """{key id: key} for the current key and any old ones."""
    keys = [derive_key(s) for s in secrets if s]
    return {key_id(k): k for k in keys}


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    return prefix + struct.pack(">I", counter) + (b"\x01" if last else b"\x00")


def _read_exact(reader: BinaryIO, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        part = reader.read(size - len(data))
        if not part:
            break
        data += part
    return bytes(data)


def encrypt_stream(reader: BinaryIO, writer: BinaryIO, key: bytes, *, chunk: int = CHUNK) -> int:
    """Encrypt everything from reader into writer. Returns the bytes written."""
    prefix = os.urandom(7)
    header = MAGIC + bytes([VERSION]) + key_id(key) + prefix
    writer.write(header)
    written = len(header)
    aead = AESGCM(key)
    counter = 0
    current = _read_exact(reader, chunk)
    while True:
        following = _read_exact(reader, chunk) if len(current) == chunk else b""
        last = not following
        sealed = aead.encrypt(_nonce(prefix, counter, last), current, header)
        writer.write(struct.pack(">I", len(sealed)) + sealed)
        written += 4 + len(sealed)
        if last:
            return written
        counter += 1
        if counter >= 2**32:
            raise BackupCryptoError("The file is too large to encrypt.")
        current = following


def decrypt_stream(reader: BinaryIO, writer: BinaryIO, keys: dict[bytes, bytes]) -> int:
    """Decrypt into writer, checking every chunk. Returns the bytes written."""
    header = _read_exact(reader, HEADER_SIZE)
    if len(header) != HEADER_SIZE or header[:4] != MAGIC:
        raise BackupCryptoError("This isn’t an encrypted backup file.")
    if header[4] != VERSION:
        raise BackupCryptoError(f"Unknown backup file version {header[4]}.")
    key = keys.get(header[5:13])
    if key is None:
        raise BackupCryptoError(
            "This backup was encrypted with a key we don’t have. Add the old key to "
            "BACKUP_ENCRYPTION_OLD_KEYS."
        )
    prefix = header[13:20]
    aead = AESGCM(key)
    counter = 0
    written = 0
    while True:
        size_bytes = _read_exact(reader, 4)
        if len(size_bytes) != 4:
            raise BackupCryptoError("The backup file is cut short.")
        (size,) = struct.unpack(">I", size_bytes)
        if size < TAG_SIZE or size > CHUNK + TAG_SIZE:
            raise BackupCryptoError("The backup file is damaged.")
        sealed = _read_exact(reader, size)
        if len(sealed) != size:
            raise BackupCryptoError("The backup file is cut short.")
        for last in (False, True):
            try:
                plain = aead.decrypt(_nonce(prefix, counter, last), sealed, header)
                break
            except InvalidTag:
                plain = None
        if plain is None:
            raise BackupCryptoError("The backup file was changed or the key is wrong.")
        writer.write(plain)
        written += len(plain)
        if last:
            if reader.read(1):
                raise BackupCryptoError("The backup file has extra bytes after its end.")
            return written
        counter += 1


def encrypt_file(source: str, target: str, key: bytes) -> int:
    with open(source, "rb") as reader, open(target, "wb") as writer:
        return encrypt_stream(reader, writer, key)


def decrypt_file(source: str, target: str, keys: dict[bytes, bytes]) -> int:
    with open(source, "rb") as reader, open(target, "wb") as writer:
        return decrypt_stream(reader, writer, keys)


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()

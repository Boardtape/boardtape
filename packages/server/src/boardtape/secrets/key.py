# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The secrets key: the file in the data directory that unlocks stored secrets (CFG-6, SEC-9).

The key is 32 random bytes, kept in ``<data_dir>/secrets.key`` as one line of
URL-safe base64. It is never in the database, so a copy of the database alone
reveals no secret; a backup of the data directory holds both (OPS-4).

``load_or_create_key(data_dir)`` reads the key, or creates it the first time
(``load_key`` only reads it, for a command that must change nothing):

- **Created private.** The file is created ``0600`` with
  ``boardtape.private_files.create_private_file``, written in full under a
  temporary name, then linked into place. A crash leaves either no key file or
  a whole one, and two servers starting at once on one data directory end up
  with the same key: the second link fails and that server reads the first
  one's key.
- **Never replaced.** A key file that exists but cannot be read, or is not a
  key, stops the server with ``SecretsKeyError``. Creating a new key over it
  would make every stored secret unreadable.

``SecretsKey.key_id`` is a short, stable name for the key, derived from it
one way, which ``secrets.key_id`` stores beside each value (revision
``0003``). It reveals nothing about the key.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import BoardtapeError
from ..private_files import create_private_file, make_private_dir

__all__ = ["KEY_BYTES", "KEY_FILE", "SecretsKey", "SecretsKeyError", "load_or_create_key"]

#: The key file's name in the data directory.
KEY_FILE = "secrets.key"
#: The key's length: AES-256.
KEY_BYTES = 32
#: Hashed with the key to make its id, so the id is not a plain hash of the key.
_KEY_ID_LABEL = b"boardtape secrets key id\x00"
#: The longest key file read: a key is 44 characters and a newline.
_MAX_FILE_BYTES = 1024


class SecretsKeyError(BoardtapeError):
    """The secrets key file exists but cannot be used."""

    code = "secrets.key_unusable"


@dataclass(frozen=True)
class SecretsKey:
    """The key's bytes and its id. ``repr`` never shows the bytes."""

    material: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.material) != KEY_BYTES:
            raise ValueError(f"a secrets key is {KEY_BYTES} bytes, not {len(self.material)}")

    @property
    def key_id(self) -> str:
        """16 hex digits that name the key, stored with each secret it encrypts."""
        return hashlib.sha256(_KEY_ID_LABEL + self.material).hexdigest()[:16]

    @classmethod
    def generate(cls) -> SecretsKey:
        return cls(secrets.token_bytes(KEY_BYTES))

    def encoded(self) -> bytes:
        """The key as the key file holds it: one line of URL-safe base64."""
        return base64.urlsafe_b64encode(self.material) + b"\n"

    @classmethod
    def decode(cls, text: bytes) -> SecretsKey:
        """The key in a key file's contents. Raises ``ValueError`` if it is not one."""
        try:
            material = base64.urlsafe_b64decode(text.strip())
        except (binascii.Error, ValueError) as exc:
            raise ValueError("it is not base64") from exc
        return cls(material)


def load_or_create_key(data_dir: Path) -> SecretsKey:
    """The key in ``data_dir``, created there (``0600``) if it has none yet."""
    path = data_dir / KEY_FILE
    if not path.exists() and not path.is_symlink():
        make_private_dir(data_dir)
        _create(path)
    return _read(path)


def load_key(data_dir: Path) -> SecretsKey | None:
    """The key in ``data_dir``, or None if it has none yet. Never creates one (``doctor``)."""
    path = data_dir / KEY_FILE
    if not path.exists() and not path.is_symlink():
        return None
    return _read(path)


def _create(path: Path) -> None:
    """Write a new key to ``path`` unless one appears there first."""
    staging = path.with_name(f".{path.name}.{secrets.token_hex(8)}.new")
    create_private_file(staging)
    try:
        with staging.open("wb") as file:
            file.write(SecretsKey.generate().encoded())
            file.flush()
            os.fsync(file.fileno())
        with contextlib.suppress(FileExistsError):  # another process put a key there first
            os.link(staging, path)
        _fsync_directory(path.parent)
    finally:
        staging.unlink(missing_ok=True)


def _fsync_directory(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:  # a platform that cannot open a directory
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _read(path: Path) -> SecretsKey:
    hint = (
        f"Restore {path.name} from the backup of the data directory it came with. Delete it "
        "only to start again: every stored plugin secret then has to be set again."
    )
    try:
        with path.open("rb") as file:
            text = file.read(_MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise SecretsKeyError(
            f"Cannot read the secrets key {path}: {exc.strerror or exc}", hint=hint
        ) from exc
    try:
        if len(text) > _MAX_FILE_BYTES:
            raise ValueError("it is too long")
        return SecretsKey.decode(text)
    except ValueError as exc:
        raise SecretsKeyError(f"The secrets key {path} is not a key: {exc}.", hint=hint) from None

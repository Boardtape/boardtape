# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Plugin secrets, encrypted in the ``secrets`` table with AES-256 in GCM mode (CFG-6).

Each value of a secret field of a plugin instance is one ``secrets`` row:

- ``ciphertext`` is a format byte (``1``), a random 12-byte nonce, and the
  value encrypted and authenticated with AES-256-GCM under the secrets key
  (``secrets.key``). The associated data names the instance and the field, so
  a ciphertext copied into another row does not decrypt.
- ``key_id`` names the key that encrypted it (``SecretsKey.key_id``). A value
  written with another key is *unreadable*: it is reported as a secret to set
  again, never as a decryption error with details.

Every value this module decrypts or writes is registered with the job log's
redactor (``boardtape.jobs.redact.REDACTOR``), so it is replaced with
``[redacted]`` wherever it would be logged or stored afterwards (SEC-7). A
value that stops being used stays registered until the server restarts:
redacting it a little longer is harmless.

Nothing here commits: the caller's unit of work does.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Secret
from ..jobs.redact import REDACTOR
from .key import SecretsKey

__all__ = [
    "StoredSecrets",
    "UnreadableSecret",
    "clear_secret",
    "load_secrets",
    "open_value",
    "seal_value",
    "secret_fields_of",
    "set_secret",
]

#: The first byte of a ciphertext: its format.
FORMAT_V1 = 1
NONCE_BYTES = 12


class UnreadableSecret(Exception):
    """A stored value that this server's key cannot decrypt. Its message names no value."""


def _associated_data(instance_id: int, field_name: str) -> bytes:
    return b"boardtape secret v1\x00%d\x00%s" % (instance_id, field_name.encode())


def seal_value(key: SecretsKey, instance_id: int, field_name: str, value: str) -> bytes:
    """``value``, encrypted for ``field_name`` of plugin instance ``instance_id``."""
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key.material).encrypt(
        nonce, value.encode("utf-8"), _associated_data(instance_id, field_name)
    )
    return bytes([FORMAT_V1]) + nonce + sealed


def open_value(key: SecretsKey, instance_id: int, field_name: str, ciphertext: bytes) -> str:
    """The value ``seal_value`` encrypted. Raises ``UnreadableSecret`` if it cannot."""
    if len(ciphertext) < 1 + NONCE_BYTES or ciphertext[0] != FORMAT_V1:
        raise UnreadableSecret("the stored value is in a format this version does not know")
    nonce, sealed = ciphertext[1 : 1 + NONCE_BYTES], ciphertext[1 + NONCE_BYTES :]
    try:
        plain = AESGCM(key.material).decrypt(
            nonce, sealed, _associated_data(instance_id, field_name)
        )
        return plain.decode("utf-8")
    except (InvalidTag, UnicodeDecodeError):
        raise UnreadableSecret("the stored value does not decrypt with this key") from None


@dataclass(frozen=True)
class StoredSecrets:
    """The secret values of one plugin instance, decrypted, and those that would not."""

    #: Field name to value. Never log or return these.
    values: Mapping[str, str] = field(default_factory=dict, repr=False)
    #: Field name to why it cannot be read, for a person.
    unreadable: Mapping[str, str] = field(default_factory=dict)

    def get(self, name: str) -> str | None:
        """The value of ``name``, or None: the ``SecretStore`` a plugin reads."""
        return self.values.get(name)

    @property
    def names(self) -> frozenset[str]:
        """Every field that has a stored value, readable or not."""
        return frozenset(self.values) | frozenset(self.unreadable)


async def load_secrets(db: AsyncSession, key: SecretsKey, instance_id: int) -> StoredSecrets:
    """Decrypt every stored secret of ``instance_id``, registering each with the redactor."""
    rows = await db.execute(
        select(Secret.field, Secret.ciphertext, Secret.key_id).where(
            Secret.plugin_instance_id == instance_id
        )
    )
    values: dict[str, str] = {}
    unreadable: dict[str, str] = {}
    for name, ciphertext, key_id in rows:
        if key_id != key.key_id:
            unreadable[name] = (
                "It was stored with another secrets key, which this server does not have."
            )
            continue
        try:
            value = open_value(key, instance_id, name, ciphertext)
        except UnreadableSecret as exc:
            unreadable[name] = f"It cannot be read: {exc}."
            continue
        REDACTOR.add(value)
        values[name] = value
    return StoredSecrets(values, unreadable)


async def secret_fields_of(
    db: AsyncSession, instance_ids: Iterable[int]
) -> dict[int, frozenset[str]]:
    """Which secret fields have a stored value, per instance, without decrypting anything."""
    ids = list(instance_ids)
    found: dict[int, set[str]] = {instance_id: set() for instance_id in ids}
    if ids:
        rows = await db.execute(
            select(Secret.plugin_instance_id, Secret.field).where(
                Secret.plugin_instance_id.in_(ids)
            )
        )
        for instance_id, name in rows:
            found[instance_id].add(name)
    return {instance_id: frozenset(names) for instance_id, names in found.items()}


async def set_secret(
    db: AsyncSession,
    key: SecretsKey,
    instance_id: int,
    field_name: str,
    value: str,
    *,
    created_by: int | None = None,
) -> None:
    """Store ``value`` as ``field_name`` of ``instance_id``, replacing any value it had."""
    REDACTOR.add(value)
    ciphertext = seal_value(key, instance_id, field_name, value)
    row = await db.scalar(
        select(Secret).where(Secret.plugin_instance_id == instance_id, Secret.field == field_name)
    )
    if row is None:
        db.add(
            Secret(
                plugin_instance_id=instance_id,
                field=field_name,
                ciphertext=ciphertext,
                key_id=key.key_id,
                created_by=created_by,
            )
        )
    else:
        row.ciphertext = ciphertext
        row.key_id = key.key_id
    await db.flush()


async def clear_secret(db: AsyncSession, instance_id: int, field_name: str) -> None:
    """Remove the stored value of ``field_name`` of ``instance_id``, if it has one."""
    await db.execute(
        delete(Secret).where(Secret.plugin_instance_id == instance_id, Secret.field == field_name)
    )

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Secrets at rest (CFG-6, SEC-9): the secrets key, and plugin secrets encrypted with it.

``key`` keeps the key in ``<data_dir>/secrets.key``, created private; ``store``
encrypts each secret field of a plugin instance into the ``secrets`` table.
The database never holds the key, so a copy of the database alone reveals no
secret.
"""

from .key import KEY_FILE, SecretsKey, SecretsKeyError, load_key, load_or_create_key
from .store import (
    StoredSecrets,
    UnreadableSecret,
    clear_secret,
    load_secrets,
    open_value,
    seal_value,
    secret_fields_of,
    set_secret,
)

__all__ = [
    "KEY_FILE",
    "SecretsKey",
    "SecretsKeyError",
    "StoredSecrets",
    "UnreadableSecret",
    "clear_secret",
    "load_key",
    "load_or_create_key",
    "load_secrets",
    "open_value",
    "seal_value",
    "secret_fields_of",
    "set_secret",
]

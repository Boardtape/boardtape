# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Password rules and hashing (AUTH-1, AUTH-2; ADR-0003).

A password is 12 to 1,024 characters, with no composition rules (AUTH-2).
Characters are counted after Unicode NFKC normalisation, which is also what is
hashed, so the same password typed on two keyboards that compose an accented
letter differently is one password. Nothing else is changed: spaces, including
leading and trailing ones, are part of the password.

Hashes are Argon2id through ``pwdlib`` with its default parameters (ADR-0003),
so a stored password cannot be recovered from the database (AUTH-1).
``verify_password`` takes ``None`` for a user with no password, or no user at
all, and still spends the time of a real check, so a failed sign-in takes as
long whether or not the username exists.

Hashing is deliberately slow (tens of milliseconds) and holds the CPU: call
these from a thread in an async route, for example with
``starlette.concurrency.run_in_threadpool``.
"""

from __future__ import annotations

import unicodedata
from functools import cache
from typing import Final, NamedTuple

from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError
from pwdlib.hashers.argon2 import Argon2Hasher

from ..errors import BoardtapeError

__all__ = [
    "MAX_PASSWORD_LENGTH",
    "MIN_PASSWORD_LENGTH",
    "PasswordRejected",
    "PasswordTooLong",
    "PasswordTooShort",
    "Verification",
    "check_password",
    "hash_password",
    "normalize_password",
    "verify_password",
]

MIN_PASSWORD_LENGTH: Final = 12
MAX_PASSWORD_LENGTH: Final = 1024

#: What the setup and change-password forms say before submission (AUTH-2).
PASSWORD_RULE: Final = (
    f"Use at least {MIN_PASSWORD_LENGTH} characters and at most {MAX_PASSWORD_LENGTH:,}."
)


class PasswordRejected(BoardtapeError):
    """A new password breaks AUTH-2's length rule. A route answers it with a 422."""

    code = "auth.password_rejected"


class PasswordTooShort(PasswordRejected):
    code = "auth.password_too_short"

    def __init__(self) -> None:
        super().__init__(
            f"The password is shorter than {MIN_PASSWORD_LENGTH} characters.", hint=PASSWORD_RULE
        )


class PasswordTooLong(PasswordRejected):
    code = "auth.password_too_long"

    def __init__(self) -> None:
        super().__init__(
            f"The password is longer than {MAX_PASSWORD_LENGTH:,} characters.", hint=PASSWORD_RULE
        )


class Verification(NamedTuple):
    """The result of ``verify_password``."""

    #: Whether the password matches.
    ok: bool
    #: A new hash to store in place of the old one, when the password matched and
    #: the stored hash uses older parameters; None otherwise.
    new_hash: str | None = None


def normalize_password(password: str) -> str:
    """``password`` as it is counted and hashed: NFKC, nothing stripped."""
    return unicodedata.normalize("NFKC", password)


def check_password(password: str) -> str:
    """The normalised ``password`` if AUTH-2 allows it as a new password.

    Raises ``PasswordTooShort`` or ``PasswordTooLong``.
    """
    normalized = normalize_password(password)
    if len(normalized) < MIN_PASSWORD_LENGTH:
        raise PasswordTooShort()
    if len(normalized) > MAX_PASSWORD_LENGTH:
        raise PasswordTooLong()
    return normalized


@cache
def _hasher() -> PasswordHash:
    return PasswordHash((Argon2Hasher(),))


@cache
def _dummy_hash() -> str:
    """A hash no password is checked against for real: it only costs the same time."""
    return _hasher().hash("no user has this password: it only takes time")


def hash_password(password: str) -> str:
    """The Argon2id hash to store for a new ``password``; checks AUTH-2 first."""
    return _hasher().hash(check_password(password))


def verify_password(password: str, password_hash: str | None) -> Verification:
    """Whether ``password`` matches ``password_hash``, in the same time either way.

    ``password_hash`` is None for a user who has no password, and should be
    passed as None when no user has the username, so that the answer takes as
    long as a real check. A password longer than AUTH-2 allows never matches. A
    stored hash that cannot be read never matches either; it does not raise.
    """
    normalized = normalize_password(password)
    if password_hash is None or len(normalized) > MAX_PASSWORD_LENGTH:
        _verify(normalized[:MAX_PASSWORD_LENGTH], _dummy_hash())
        return Verification(False)
    return _verify(normalized, password_hash)


def _verify(password: str, password_hash: str) -> Verification:
    try:
        ok, new_hash = _hasher().verify_and_update(password, password_hash)
    except (PwdlibError, ValueError):  # unknown or malformed hash
        return Verification(False)
    return Verification(ok, new_hash if ok else None)

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""API keys (AUTH-7): a credential for scripts and other clients of the API.

A key is ``bt_`` and 43 URL-safe characters (256 random bits), shown once, in
the answer that creates it. The ``api_keys`` row holds only its SHA-256
(``key_hash``), so a copy of the database authenticates nobody and the key
cannot be shown again. As with session tokens, the key's entropy is why a
fast hash is enough. The ``bt_`` prefix lets a secret scanner, or a person,
recognise a key that has leaked into a file or a log.

A client sends it in the ``Authorization`` header::

    Authorization: Bearer bt_...

``api_key_actor`` is the actor source for it, after the session cookie in
``api.deps.actor_sources``. A key acts as its user, with that user's role and
nothing more (ADR-0003). It never works through Home Assistant's Ingress,
whose requests are Home Assistant's to authenticate (ADR-0023 decision 13),
nor on the routes of the browser session itself (signing out, changing the
password, ending sessions) or on the routes that manage keys: those check
``actor.via`` (``api.v1.auth``).

A request whose ``Authorization`` header has another scheme (``Basic``, from a
proxy in front of Boardtape) is not a key request, and this source ignores
it. A ``Bearer`` value that is not a live key (malformed, unknown or revoked)
is ``401 auth.unauthenticated``, unless a session cookie has already signed
the request in: a client that sends a key means to use it.

Revoking a key sets ``revoked_at`` and keeps the row, so the audit entries it
made still name it. Like a session's, a key's ``last_used_at`` moves only when
it is more than a minute old, so a busy client does not write on every request.
None of these functions commit, except the actor source, which must (see
``api.deps``). Like the session source, it ends its lookup's read before it
records the use, in a transaction that begins with that write: on SQLite a
read request's deferred transaction that has read cannot then write while
another connection holds the write lock (``api.deps.get_db``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import secrets
from types import MappingProxyType
from typing import Final, NamedTuple

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from ..api.errors import NotSignedIn
from ..api.ingress import ingress_of
from ..db.models import ApiKey, User, utcnow
from .authorize import Actor, Via

__all__ = [
    "KEY_PREFIX",
    "LAST_USE_RESOLUTION",
    "ActiveKey",
    "InvalidApiKey",
    "api_key_actor",
    "create_key",
    "hash_key",
    "new_key",
    "presented_key",
    "resolve_key",
    "revoke_key",
]

#: Every key starts with this.
KEY_PREFIX: Final = "bt_"
#: ``last_used_at`` is moved only when it is older than this.
LAST_USE_RESOLUTION: Final = dt.timedelta(minutes=1)

_KEY_BYTES: Final = 32
#: What ``new_key`` makes, with room to change its length; anything else is refused unhashed.
_KEY_SHAPE: Final = re.compile(rf"{KEY_PREFIX}[A-Za-z0-9_-]{{32,128}}")


class InvalidApiKey(NotSignedIn):
    """A ``Bearer`` credential that is not a live API key: ``401``, never saying which way."""

    default_message = "The API key is not valid."
    default_hint = "Check the key, or create a new one in Settings."
    default_headers = MappingProxyType(
        {"WWW-Authenticate": 'Bearer realm="Boardtape", error="invalid_token"'}
    )


class ActiveKey(NamedTuple):
    """A key that ``resolve_key`` accepted, and its user."""

    key: ApiKey
    user: User


def new_key() -> str:
    """A new random API key, as the client sends it."""
    return KEY_PREFIX + secrets.token_urlsafe(_KEY_BYTES)


def hash_key(key: str) -> str:
    """What ``api_keys.key_hash`` stores for ``key``: its SHA-256, hex."""
    return hashlib.sha256(key.encode("ascii")).hexdigest()


async def create_key(
    db: AsyncSession, user_id: int, name: str, *, now: dt.datetime | None = None
) -> tuple[str, ApiKey]:
    """A new key for ``user_id``: the key itself, to show once, and its row (flushed).

    The caller commits, and never stores, logs or shows the key anywhere else.
    """
    key = new_key()
    row = ApiKey(
        user_id=user_id,
        name=name,
        key_hash=hash_key(key),
        created_at=now or utcnow(),
        created_by=user_id,
    )
    db.add(row)
    await db.flush()
    return key, row


async def resolve_key(
    db: AsyncSession, key: str, *, now: dt.datetime | None = None
) -> ActiveKey | None:
    """The live key ``key`` is, and its user; None if malformed, unknown or revoked.

    Records the use in ``last_used_at`` (see ``LAST_USE_RESOLUTION``). The caller commits.
    """
    found = await _look_up(db, key)
    if found is None:
        return None
    now = now or utcnow()
    if _use_to_record(found.key, now):
        found.key.last_used_at = now
        await db.flush()
    return found


async def _look_up(db: AsyncSession, key: str) -> ActiveKey | None:
    """The live key ``key`` is, and its user; only reads."""
    if not _KEY_SHAPE.fullmatch(key):
        return None
    row = (
        await db.execute(
            select(ApiKey, User)
            .join(User, User.id == ApiKey.user_id)
            .where(ApiKey.key_hash == hash_key(key), ApiKey.revoked_at.is_(None))
        )
    ).one_or_none()
    return None if row is None else ActiveKey(row[0], row[1])


def _use_to_record(key: ApiKey, now: dt.datetime) -> bool:
    return key.last_used_at is None or now - key.last_used_at > LAST_USE_RESOLUTION


async def revoke_key(
    db: AsyncSession, user_id: int, key_id: int, *, now: dt.datetime | None = None
) -> ApiKey | None:
    """Revoke ``user_id``'s live key ``key_id``; None if they have none. The caller commits."""
    row = await db.scalar(
        select(ApiKey).where(
            ApiKey.id == key_id, ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None)
        )
    )
    if row is None:
        return None
    row.revoked_at = now or utcnow()
    await db.flush()
    return row


def presented_key(request: Request) -> str | None:
    """The ``Bearer`` credential the request carries, or None: no header, or another scheme.

    Always None through Ingress. An empty or blank ``Bearer`` value is ``""``,
    which is not a key: the request means to use one.
    """
    if ingress_of(request.scope) is not None:
        return None
    header = request.headers.get("authorization")
    if header is None:
        return None
    scheme, _, value = header.strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip()


async def api_key_actor(request: Request, db: AsyncSession) -> Actor | None:
    """The actor source for API keys: the key's user, None without one (``api.deps``).

    Raises ``InvalidApiKey`` for a ``Bearer`` value that is not a live key.
    Commits the last use.
    """
    key = presented_key(request)
    if key is None:
        return None
    found = await _look_up(db, key)
    await db.commit()  # end the read: the write below begins its own transaction
    if found is None:
        raise InvalidApiKey()
    key_id = found.key.id
    now = utcnow()
    if _use_to_record(found.key, now):
        # Guarded, as another request may have recorded a use since the read.
        await db.execute(
            update(ApiKey)
            .where(
                ApiKey.id == key_id,
                or_(ApiKey.last_used_at.is_(None), ApiKey.last_used_at < now - LAST_USE_RESOLUTION),
            )
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    return Actor.of(found.user, Via.API_KEY, key_id)

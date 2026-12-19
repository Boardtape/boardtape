# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Server-side sessions and the session cookie (AUTH-4, AUTH-5).

A session is a row in the ``sessions`` table of schema 0001. The browser holds
a random token in a cookie; the row holds only its SHA-256 (``token_hash``), so
a copy of the database signs nobody in. The token has 256 bits from
``secrets``, which is why a fast hash is enough here, unlike for passwords. A
row holds nothing else about the browser: no address and no user agent.

A session ends 30 days after it was created (``expires_at``, never extended),
or 7 days after it was last used (``last_used_at``), whichever comes first.
``resolve_session`` is the one lookup: it refuses an ended session, deletes its
row, and records the use. To keep a busy page from writing on every request,
the last use is moved only when it is more than a minute old.

None of these functions commit: the caller's unit of work does, and a lookup's
change to ``last_used_at`` is lost if the caller does not commit it.

The cookie (``SESSION_COOKIE``) is:

- ``HttpOnly``: no script in the page can read it;
- ``SameSite=Lax``: a browser does not send it with a ``POST``, ``PUT``,
  ``PATCH`` or ``DELETE`` that another site starts, nor with another site's
  ``fetch``; it still sends it when a person follows a link to Boardtape, so the
  link opens signed in. Writes are refused from other sites anyway
  (``api.guards.CSRFGuard``);
- ``Secure`` when the instance is reached over HTTPS: the request's scheme is
  ``https`` (directly, or from a trusted proxy's ``X-Forwarded-Proto``), or
  ``server.base_url`` is ``https`` and the request is for its host, which
  covers a TLS proxy whose forwarded headers are not trusted;
- scoped to the path prefix the instance is served under (``Path=/`` at the
  root), with no ``Domain``, so it goes to this host only.

A request that came through Home Assistant's Ingress never gets or uses a
Boardtape session (ADR-0023 decisions 13 and 16): ``session_token`` ignores
the cookie on one, and ``set_session_cookie`` refuses to set it.

``session_actor`` is the actor source for the cookie, the first in
``api.deps.actor_sources``. Unlike the functions above it commits, as an
actor source that writes must: it runs before the route has changed anything,
and a read-only route never commits, so the last use would otherwise be lost.
It also ends its lookup's read before it writes, and writes in a transaction
that begins with the write. A read request's transactions begin deferred, and
on SQLite a deferred transaction that has read cannot then write while another
connection holds the write lock: it fails at once with ``database is locked``,
without waiting for the busy timeout (``api.deps.get_db``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import secrets
from typing import Final, NamedTuple
from urllib.parse import urlsplit

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import Response

from ..api.ingress import ingress_of
from ..api.ui import url_prefix
from ..db.models import Session, User, utcnow
from .authorize import Actor, Via

__all__ = [
    "LAST_USE_RESOLUTION",
    "SESSION_COOKIE",
    "SESSION_IDLE_TIMEOUT",
    "SESSION_LIFETIME",
    "ActiveSession",
    "clear_session_cookie",
    "cookie_path",
    "cookie_secure",
    "create_session",
    "end_session",
    "end_sessions",
    "hash_token",
    "new_token",
    "purge_ended_sessions",
    "resolve_session",
    "session_actor",
    "session_token",
    "set_session_cookie",
]

#: The session cookie's name.
SESSION_COOKIE: Final = "boardtape_session"
#: A session ends this long after it was created, however much it is used (AUTH-4).
SESSION_LIFETIME: Final = dt.timedelta(days=30)
#: A session ends this long after its last use (AUTH-4).
SESSION_IDLE_TIMEOUT: Final = dt.timedelta(days=7)
#: ``last_used_at`` is moved only when it is older than this.
LAST_USE_RESOLUTION: Final = dt.timedelta(minutes=1)

#: 32 random bytes, URL-safe base64 without padding: 43 characters.
_TOKEN_BYTES: Final = 32
#: What ``new_token`` makes, with room to change its length; anything else is refused unhashed.
_TOKEN_SHAPE: Final = re.compile(r"[A-Za-z0-9_-]{32,128}")


class ActiveSession(NamedTuple):
    """A session that ``resolve_session`` accepted, and its user."""

    session: Session
    user: User


def new_token() -> str:
    """A new random session token, as the cookie carries it."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def hash_token(token: str) -> str:
    """What ``sessions.token_hash`` stores for ``token``: its SHA-256, hex."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return utcnow()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be an aware datetime")
    return now.astimezone(dt.UTC)


def _ended(session: Session, now: dt.datetime) -> bool:
    return now >= session.expires_at or now - session.last_used_at >= SESSION_IDLE_TIMEOUT


async def create_session(
    db: AsyncSession, user_id: int, *, now: dt.datetime | None = None
) -> tuple[str, Session]:
    """Start a session for ``user_id``: the token for the cookie, and the new row.

    The row is flushed, so it has its id; the caller commits.
    """
    now = _now(now)
    token = new_token()
    session = Session(
        user_id=user_id,
        token_hash=hash_token(token),
        created_at=now,
        last_used_at=now,
        expires_at=now + SESSION_LIFETIME,
    )
    db.add(session)
    await db.flush()
    return token, session


async def resolve_session(
    db: AsyncSession, token: str | None, *, now: dt.datetime | None = None
) -> ActiveSession | None:
    """The session ``token`` belongs to and its user, or None.

    None when the token is missing, malformed or unknown, or its session has
    ended; an ended session's row is deleted. Otherwise the use is recorded in
    ``last_used_at`` (see ``LAST_USE_RESOLUTION``). The caller commits.
    """
    now = _now(now)
    found = await _look_up(db, token)
    if found is None:
        return None
    if _ended(found.session, now):
        await db.delete(found.session)
        await db.flush()
        return None
    if _use_to_record(found.session, now):
        found.session.last_used_at = now
        await db.flush()
    return found


async def _look_up(db: AsyncSession, token: str | None) -> ActiveSession | None:
    """The session ``token`` belongs to and its user, ended or not; only reads."""
    if not token or not _TOKEN_SHAPE.fullmatch(token):
        return None
    row = (
        await db.execute(
            select(Session, User)
            .join(User, User.id == Session.user_id)
            .where(Session.token_hash == hash_token(token))
        )
    ).one_or_none()
    return None if row is None else ActiveSession(row[0], row[1])


def _use_to_record(session: Session, now: dt.datetime) -> bool:
    return now - session.last_used_at > LAST_USE_RESOLUTION


async def end_session(db: AsyncSession, session_id: int) -> bool:
    """End one session (signing out). Whether it existed. The caller commits."""
    result = await db.execute(delete(Session).where(Session.id == session_id))
    return bool(getattr(result, "rowcount", 0))


async def end_sessions(db: AsyncSession, user_id: int, *, except_id: int | None = None) -> int:
    """End every session of ``user_id`` but ``except_id``; how many ended (AUTH-5).

    Changing a password keeps the current session (``except_id``); resetting
    one from the command line, where there is none, ends them all. The caller
    commits.
    """
    statement = delete(Session).where(Session.user_id == user_id)
    if except_id is not None:
        statement = statement.where(Session.id != except_id)
    result = await db.execute(statement)
    return int(getattr(result, "rowcount", 0) or 0)


async def purge_ended_sessions(db: AsyncSession, *, now: dt.datetime | None = None) -> int:
    """Delete every session that has ended; how many. The caller commits."""
    now = _now(now)
    result = await db.execute(
        delete(Session).where(
            or_(Session.expires_at <= now, Session.last_used_at <= now - SESSION_IDLE_TIMEOUT)
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def session_actor(request: Request, db: AsyncSession) -> Actor | None:
    """The actor source for the session cookie: its user, or None (``api.deps``).

    None for a request with no cookie, through Ingress, or whose session is
    unknown or has ended; another source may still find an actor. Commits the
    lookup's change (the last use, or the deletion of an ended session).
    """
    token = session_token(request)
    if token is None:
        return None
    now = _now(None)
    found = await _look_up(db, token)
    await db.commit()  # end the read: each write below begins its own transaction
    if found is None:
        return None
    session_id = found.session.id
    if _ended(found.session, now):
        await db.execute(delete(Session).where(Session.id == session_id))
        await db.commit()
        return None
    if _use_to_record(found.session, now):
        # Guarded, as another request may have recorded a use since the read.
        await db.execute(
            update(Session)
            .where(Session.id == session_id, Session.last_used_at < now - LAST_USE_RESOLUTION)
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    return Actor.of(found.user, Via.SESSION, session_id)


# ---- The cookie ------------------------------------------------------------------


def session_token(request: Request) -> str | None:
    """The session token the request carries, or None; always None through Ingress."""
    if ingress_of(request.scope) is not None:
        return None
    return request.cookies.get(SESSION_COOKIE) or None


def cookie_path(request: Request) -> str:
    """The cookie's ``Path``: the prefix the instance is served under, ending in ``/``."""
    return f"{url_prefix(request.scope)}/"


def _base_url(request: Request) -> str | None:
    settings = getattr(request.app.state, "settings", None) if "app" in request.scope else None
    return settings.server.base_url if settings is not None else None


def cookie_secure(request: Request) -> bool:
    """Whether the instance is reached over HTTPS for this request (see the module docs)."""
    if request.url.scheme == "https":
        return True
    base_url = _base_url(request)
    if not base_url:
        return False
    base = urlsplit(base_url)
    if base.scheme != "https" or not base.hostname:
        return False
    host = (request.url.hostname or "").lower()
    return host == base.hostname.lower()


def set_session_cookie(
    response: Response,
    request: Request,
    token: str,
    expires_at: dt.datetime,
    *,
    now: dt.datetime | None = None,
) -> None:
    """Put ``token`` in the session cookie on ``response``, until ``expires_at``.

    Raises ``RuntimeError`` on a response to an Ingress request (ADR-0023
    decision 16).
    """
    if ingress_of(request.scope) is not None:
        raise RuntimeError("no Boardtape session cookie on a request through Ingress")
    max_age = max(0, int((expires_at - _now(now)).total_seconds()))
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        path=cookie_path(request),
        secure=cookie_secure(request),
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    """Tell the browser to drop the session cookie (signing out)."""
    if ingress_of(request.scope) is not None:
        return
    response.delete_cookie(
        SESSION_COOKIE,
        path=cookie_path(request),
        secure=cookie_secure(request),
        httponly=True,
        samesite="lax",
    )

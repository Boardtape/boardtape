# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Home Assistant's sign-in, for requests that really come through Ingress (ADR-0023).

``api.ingress.IngressGate`` has already decided which requests are Ingress
requests, and removed Home Assistant's headers from every other (decision 3,
HA-9). This module reads the identity that stays on an Ingress request:

- **Administrators only** (decision 14, PD-12). ``X-Remote-User-Groups``, read
  as a comma-separated list, must contain ``system-admin``. Anything else is
  refused with ``403 auth.home_assistant_admin_required``:
  ``api.guards.HomeAssistantAdminGuard`` refuses it before any route runs, and
  the actor source below refuses it again.
- **One Boardtape user per Home Assistant user** (decision 15). The first
  Ingress request from a Home Assistant user id creates a ``users`` row with
  that ``home_assistant_user_id``, the administrator role, no username and no
  password. Its ``display_name`` is ``X-Remote-User-Display-Name``, treated as
  untrusted text of at most 255 characters, and kept up to date. Nothing else
  is stored. Creating it writes an audit entry, ``users.create_admin`` with
  ``{"via": "home_assistant"}``, with the new user as the actor.
- **Authenticated by that identity only** (decisions 13 and 16).
  ``home_assistant_actor`` is the first actor source in app mode. Every Ingress
  request carries a well-formed user id (``IngressGate`` checks it), so on an
  Ingress request it either finds the actor or refuses: the session and API
  key sources after it are never asked, and no cookie is set.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Final

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.types import Scope

from ..api.errors import HomeAssistantAdminRequired, NotSignedIn
from ..api.ingress import ingress_of
from ..db.models import Role, User
from . import audit
from .authorize import Actor, Via

__all__ = [
    "ADMIN_GROUP",
    "DISPLAY_NAME_LENGTH",
    "HomeAssistantIdentity",
    "find_or_create_user",
    "home_assistant_actor",
    "identity_of",
]

#: The Home Assistant group whose members may open Boardtape (decision 14).
ADMIN_GROUP: Final = "system-admin"

#: The most of ``X-Remote-User-Display-Name`` that is kept (decision 15).
DISPLAY_NAME_LENGTH: Final = 255


@dataclass(frozen=True, slots=True)
class HomeAssistantIdentity:
    """Who an Ingress request says it is, from the Supervisor's headers."""

    #: ``X-Remote-User-Id``: 32 lowercase hexadecimal digits (``IngressGate`` checked it).
    user_id: str
    #: ``X-Remote-User-Display-Name``, cleaned; None when absent or blank.
    display_name: str | None
    #: ``X-Remote-User-Groups`` contains ``system-admin``.
    is_admin: bool


def _values(scope: Scope, name: bytes) -> list[bytes]:
    return [value for key, value in scope.get("headers", ()) if key.lower() == name]


def _single(scope: Scope, name: bytes) -> bytes | None:
    values = _values(scope, name)
    return values[0] if len(values) == 1 else None


def clean_display_name(raw: bytes | None) -> str | None:
    """The display name as stored: UTF-8, no control characters, trimmed, at most 255 characters.

    The header is the Home Assistant user's own text, so nothing about it is
    trusted beyond that: invalid UTF-8 is replaced, control and format
    characters are dropped, and a blank result is None.
    """
    if raw is None:
        return None
    text = raw.decode("utf-8", errors="replace")
    text = " ".join(text.split())  # runs of white space, tabs and newlines included, to one space
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))
    text = text[:DISPLAY_NAME_LENGTH].strip()
    return text or None


def groups_of(raw: bytes | None) -> frozenset[str]:
    """``X-Remote-User-Groups`` as a set of group ids; empty when absent."""
    if raw is None:
        return frozenset()
    return frozenset(part.strip() for part in raw.decode("latin-1").split(",") if part.strip())


def identity_of(scope: Scope) -> HomeAssistantIdentity | None:
    """The Home Assistant identity of an Ingress request; None for every other request.

    A repeated ``X-Remote-User-Groups`` counts as no groups, so it is refused.
    """
    if ingress_of(scope) is None:
        return None
    user_id = _single(scope, b"x-remote-user-id")
    if user_id is None:  # IngressGate requires one; never trust a scope built elsewhere
        return None
    return HomeAssistantIdentity(
        user_id=user_id.decode("ascii"),
        display_name=clean_display_name(_single(scope, b"x-remote-user-display-name")),
        is_admin=ADMIN_GROUP in groups_of(_single(scope, b"x-remote-user-groups")),
    )


async def find_or_create_user(db: AsyncSession, identity: HomeAssistantIdentity) -> User:
    """The Boardtape user linked to ``identity``, created on its first request.

    Updates the display name when it has changed. A visit that changes nothing
    only reads. A write commits at once, in a transaction of its own: on SQLite
    a transaction that has read cannot write once another has committed since,
    so the read is ended first. Two first requests at once (the UI loads
    several things together) both end with the one row: the loser's insert
    fails on the unique column, and it reads the winner's. The returned user
    is read after the last commit.
    """
    user = await _linked(db, identity.user_id)
    renamed = (
        user is not None
        and identity.display_name is not None
        and user.display_name != identity.display_name
    )
    if user is not None and not renamed:
        return user
    user_id = user.id if user is not None else None
    await db.rollback()  # end the read before writing
    if user_id is None:
        try:
            created = User(
                home_assistant_user_id=identity.user_id,
                display_name=identity.display_name,
                role=Role.ADMIN,
            )
            db.add(created)
            await db.flush()
            # In the insert's own transaction, so only the request that wins
            # the race writes it; the new user is the actor (decision 15, AUTH-8).
            by = audit.AuditActor(audit.ActorKind.USER, created.id)
            await audit.record(
                db,
                by,
                audit.ADMIN_CREATE,
                audit.Target.user(created.id),
                details={"via": str(Via.HOME_ASSISTANT)},
            )
            await db.commit()
        except IntegrityError:  # another request created it first
            await db.rollback()
    else:
        await db.execute(
            update(User).where(User.id == user_id).values(display_name=identity.display_name)
        )
        await db.commit()
    user = await _linked(db, identity.user_id)
    if user is None:  # the row that won was deleted in between
        raise RuntimeError("the Home Assistant user could not be created")
    return user


async def _linked(db: AsyncSession, home_assistant_user_id: str) -> User | None:
    return await db.scalar(
        select(User).where(User.home_assistant_user_id == home_assistant_user_id)
    )


async def home_assistant_actor(request: Request, db: AsyncSession) -> Actor | None:
    """The actor source for Home Assistant's identity (``api.deps.actor_sources``).

    None for a request that is not an Ingress request. On an Ingress request it
    returns the linked user, creating it on the first visit, or raises
    ``HomeAssistantAdminRequired`` for a user who is not a Home Assistant
    administrator. Commits its own change, as every writing source does, and
    ends its read.
    """
    if ingress_of(request.scope) is None:
        return None
    identity = identity_of(request.scope)
    if identity is None:  # cannot happen through IngressGate; refuse rather than fall through
        raise NotSignedIn()
    if not identity.is_admin:
        raise HomeAssistantAdminRequired()
    actor = Actor.of(await find_or_create_user(db, identity), Via.HOME_ASSISTANT)
    await db.commit()  # end the lookup's read, so the route starts afresh
    return actor

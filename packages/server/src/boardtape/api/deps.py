# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Route dependencies: the database session, the actor, and the authorization check.

**How a route declares its check (AUTH-6).** Every route that is not on the
public list in ``tests/test_authz_coverage.py`` depends on ``require(action,
resource)``. It finds the actor, answers ``401 auth.unauthenticated`` if
there is none, then calls ``authorize()``, which answers ``403
auth.forbidden`` unless the actor may::

    @router.get("/settings", dependencies=[require(SETTINGS_READ)])
    async def get_settings() -> ...

    # When the route needs the actor:
    @router.post("/libraries/{library_id}/jobs")
    async def start_job(
        actor: Annotated[Actor, require(JOBS_START, library_in_path)], db: DbSession
    ) -> ...

``resource`` is a dependency that returns the ``Resource`` the action is on:
``instance`` (the default) for anything instance-wide, ``library_in_path``
for a route under ``/libraries/{library_id}``, or a route's own function,
which may use ``DbSession`` (for example to load a job and return
``InLibrary(job.library_id)``). The actor is resolved before the resource,
so a caller who is not signed in learns nothing about what exists.
``tests/test_authz_coverage.py`` fails on a route with no ``require()``,
including one that only depends on ``current_actor``: being signed in is not
being authorized.

**Where the actor comes from.** ``actor_sources(settings)`` is an ordered
tuple of ``ActorSource`` functions, kept in ``app.state.actor_sources``. Each
takes the request and the database session and returns an ``Actor`` if the
request carries its kind of credential, or ``None`` if it does not; the first
``Actor`` wins. A source that finds its credential present but not valid (an
API key that does not exist, say) may raise ``NotSignedIn`` itself to stop
the search. ``get_db`` leaves committing to the route, so a source that writes
(a session's or a key's last use) commits its own change: it runs before the
route has changed anything. The session source
(``auth.sessions.session_actor``, work package 2.1) and the API key source
(``auth.keys.api_key_actor``, 2.4) come after Home Assistant's
(``auth.home_assistant.home_assistant_actor``, 2.10, app mode only).

**Transactions on SQLite (ADR-0002).** On SQLite a deferred transaction that
has read cannot then write while another connection holds the write lock: it
fails at once with ``database is locked``, without waiting for the busy
timeout. The job worker takes that lock for every lease, heartbeat and
progress update, so a route that reads and then writes would fail now and
then while a job runs. So every transaction that writes either begins
``IMMEDIATE``, taking the lock before its first read and waiting for it, or
begins with its write:

- a request with any method but ``GET``, ``HEAD`` and ``OPTIONS`` gets a
  session whose every transaction begins ``IMMEDIATE`` (``get_db``). Such a
  route must not keep a transaction open while it waits for something slow,
  such as a plugin: it would hold the lock the worker needs. It commits first,
  as ``PluginInstances.check_health`` does before it waits for the plugin;
- a read request's transactions begin deferred, so it never takes the lock
  for its reads. Only the actor sources write on one, and each ends its read
  before it writes, in a transaction that begins with the write.

PostgreSQL needs none of this: its writers lock rows, not the database.
"""

# No ``from __future__ import annotations``: FastAPI reads the signature of the
# check that require() builds, and a string annotation could not name the
# closure's ``resource``.

from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any, Protocol

from fastapi import Depends, Path, Request
from fastapi.dependencies.models import Dependant
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ..auth.authorize import INSTANCE, Action, Actor, InLibrary, Instance, Resource, authorize
from ..auth.home_assistant import home_assistant_actor
from ..auth.keys import api_key_actor
from ..auth.sessions import session_actor
from ..config import Settings
from ..db.engine import immediate
from .errors import NotSignedIn

__all__ = [
    "READ_METHODS",
    "ActorSource",
    "CurrentActor",
    "DbSession",
    "actor_sources",
    "checks_of",
    "current_actor",
    "get_db",
    "instance",
    "library_in_path",
    "require",
    "resolve_actor",
]


#: The methods whose requests only read, but for an actor source's own writes.
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """A database session for this request, on the app's engine. The route commits.

    On SQLite, a request with any other method than ``READ_METHODS`` gets a
    session on a connection of its own, whose every transaction begins
    ``IMMEDIATE``: see *Transactions on SQLite* above.
    """
    engine: AsyncEngine = request.app.state.engine
    if request.method in READ_METHODS or engine.dialect.name != "sqlite":
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
        return
    async with engine.connect() as conn:
        await immediate(conn)
        async with AsyncSession(bind=conn, expire_on_commit=False) as session:
            yield session


#: A route parameter: ``db: DbSession``. One session per request, shared with the actor sources.
DbSession = Annotated[AsyncSession, Depends(get_db)]


class ActorSource(Protocol):
    """Finds the actor from one kind of credential; ``None`` when the request has none."""

    async def __call__(self, request: Request, db: AsyncSession, /) -> Actor | None: ...


def actor_sources(settings: Settings) -> tuple[ActorSource, ...]:
    """The actor sources, in the order they are tried. ``create_app`` keeps them in app state.

    In app mode (``home_assistant.enabled``), Home Assistant's identity on an
    Ingress request comes first (2.10). On an Ingress request it always
    answers, with an actor or a refusal, so no source after it is asked: an
    Ingress request is authenticated by its Home Assistant identity only
    (ADR-0023 decision 13). On every other request it gives None. Then the
    session cookie (2.1), then an API key (2.4).
    """
    home_assistant: tuple[ActorSource, ...] = (
        (home_assistant_actor,) if settings.home_assistant.enabled else ()
    )
    return (*home_assistant, session_actor, api_key_actor)


async def resolve_actor(request: Request, db: AsyncSession) -> Actor | None:
    """The request's actor from the first source that finds one, or ``None``.

    For a long-lived response, such as the event stream, to check again that
    its actor is still signed in (HA-8).
    """
    sources: tuple[ActorSource, ...] = request.app.state.actor_sources
    for source in sources:
        actor = await source(request, db)
        if actor is not None:
            return actor
    return None


async def current_actor(request: Request, db: DbSession) -> Actor:
    """The request's actor; ``401 auth.unauthenticated`` if it has none.

    Not an authorization check on its own: a route depends on ``require()``.
    """
    actor = await resolve_actor(request, db)
    if actor is None:
        raise NotSignedIn()
    return actor


#: A dependency's parameter: ``actor: CurrentActor``.
CurrentActor = Annotated[Actor, Depends(current_actor)]


def instance() -> Instance:
    """The resource of an instance-wide action: ``require()``'s default."""
    return INSTANCE


def library_in_path(library_id: Annotated[int, Path()]) -> InLibrary:
    """The resource of an action on the library in the route's ``{library_id}``."""
    return InLibrary(library_id)


#: Every check ``require()`` has made, and its action: what ``checks_of`` looks for.
_CHECKS: dict[Callable[..., Any], Action] = {}


def require(action: Action, resource: Callable[..., Any] = instance) -> Any:
    """The dependency that authorizes ``action`` on ``resource`` and gives the ``Actor``.

    Use it in ``dependencies=[...]`` or as ``Annotated[Actor, require(...)]``.
    """

    async def check(actor: CurrentActor, target: Annotated[Resource, Depends(resource)]) -> Actor:
        authorize(actor, action, target)
        return actor

    check.__name__ = check.__qualname__ = f"require[{action}]"
    _CHECKS[check] = action
    return Depends(check)


def checks_of(dependant: Dependant | None) -> list[Action]:
    """The actions a route's ``require()`` dependencies check, at any depth.

    ``dependant`` is the route's as FastAPI serves it, with an included
    router's dependencies: ``APIRoute.dependant`` where FastAPI copies the
    router's routes into ``app.routes`` (0.135), or the dependant of the
    route's ``fastapi.routing.iter_route_contexts`` entry where it does not.
    """
    found: list[Action] = []

    def walk(node: Dependant) -> None:
        for sub in node.dependencies:
            if sub.call is not None and sub.call in _CHECKS:
                found.append(_CHECKS[sub.call])
            walk(sub)

    if dependant is not None:
        walk(dependant)
    return found

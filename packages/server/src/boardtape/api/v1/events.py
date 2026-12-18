# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``GET /api/v1/events``: the live stream of job changes, as server-sent events.

The Activity screen reads it (ACT-4, PERF-1). Each stream is one subscription
to the app's ``EventBus`` (``boardtape.jobs.events``); a job's change reaches
it from memory as soon as its write commits.

**The events,** each an SSE ``event:`` name with a JSON ``data:`` line:

- ``ready`` (``StreamReady``), first and once: the stream is subscribed, and
  nothing published from now on is missed. A client fetches its snapshot (the
  job list) after this event, not before it, so a change between the two is
  never lost. ``ends_within`` is how many seconds the stream has left.
- ``job`` (``JobSummary``): a job's state after a change: queued, leased,
  progress, finished, cancelled, retried. Several changes to one job that
  wait behind a slow reader arrive as its latest state only. A heartbeat is
  not a change. The job's payload, result and lease token are never sent.
- ``reconnect`` (``StreamReconnect``), last: the server is ending the stream,
  and the client should open a new one and fetch a fresh snapshot. ``reason``
  is ``expired`` (the stream's time is up), ``signed_out`` (its actor is no
  longer signed in, or no longer allowed), ``lagged`` (the reader fell too far
  behind and events were dropped) or ``closed`` (the server is shutting down).

FastAPI sends a ``: ping`` comment after 15 seconds without an event, which
keeps proxies from timing the stream out. No event has an ``id:``, and the
server ignores ``Last-Event-ID``: nothing is kept to replay, so a client
catches up from a snapshot, never from the stream.

**A stream holds no database connection.** ``require()`` finds the actor
through the request's database session, which the route closes before it
waits for anything. Each later check of the actor opens a session of its own
and closes it at once. Any number of open streams therefore leaves the pool to
the rest of the API (ACT-4).

**Every stream ends from the server** within ``MAX_STREAM_AGE`` (4 minutes) of
opening, in app mode or not, with ``reconnect`` (ADR-0023 decision 20). The
reconnection is a new request, which ``require()`` checks again, and which
Home Assistant's Supervisor checks against its Ingress session. A stream open
when its user signs out of Home Assistant therefore ends within 4 minutes,
inside HA-8's 5, and its client's reconnection is refused. In between, every
``RECHECK_EVERY`` (1 minute) the stream also resolves its actor again and ends
with ``signed_out`` if there is none or it is no longer allowed, which catches
a Boardtape session that was signed out or ended (AUTH-9) sooner. Through
Ingress that check cannot see Home Assistant's sign-out, since the request's
headers do not change; the 4-minute end is what bounds it.

The UI does its own reconnecting, not ``EventSource``'s (ADR-0023 decision 21):
on ``reconnect``, on an error, or on finding the stream closed, it opens a new
one and fetches a fresh snapshot; a ``401`` or ``403`` stops it.
"""

# No ``from __future__ import annotations``: FastAPI reads the stream's item type
# from the endpoint's return annotation.

import asyncio
import datetime as dt
import time
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from fastapi import APIRouter, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette

from ...auth.authorize import EVENTS_READ, INSTANCE, is_permitted
from ...jobs.backend import JobRecord
from ...jobs.events import Event, EventBus, JobChanged, Subscription
from ..deps import DbSession, require, resolve_actor
from ..errors import ApiError

__all__ = [
    "MAX_STREAM_AGE",
    "RECHECK_EVERY",
    "JobError",
    "JobSummary",
    "StreamClock",
    "StreamPolicy",
    "StreamReady",
    "StreamReconnect",
    "event_bus",
    "router",
    "stream_policy",
]

#: The longest a stream stays open (ADR-0023 decision 20; HA-8 allows 5 minutes).
MAX_STREAM_AGE = dt.timedelta(minutes=4)
#: How often an open stream checks that its actor is still signed in and allowed.
RECHECK_EVERY = dt.timedelta(minutes=1)

router = APIRouter(tags=["events"])


# ------------------------------------------------------------------ the events


class JobError(BaseModel):
    """Why a job failed, or why its last attempt did: the job's stored error."""

    code: str
    message: str
    hint: str | None
    retryable: bool


class JobSummary(BaseModel):
    """A job's state, as the Activity screen shows it. The ``job`` event's data."""

    id: int
    kind: str
    #: A plain string, not an enum, so new statuses don't break generated clients.
    status: str = Field(
        description="queued, running, cancelling, succeeded, failed or cancelled. More "
        "values may be added within v1; clients should show an unknown one as it is."
    )
    library_id: int | None
    performance_id: int | None
    subscription_id: int | None
    depends_on_id: int | None
    priority: int
    attempts: int
    max_attempts: int
    progress: dict[str, Any] | None = Field(
        description="What the job last reported, as its plugin wrote it; null before any report."
    )
    error: JobError | None
    worker: str | None = Field(
        description="The worker that holds the job's lease while it runs; null otherwise."
    )
    run_after: dt.datetime
    created_at: dt.datetime
    started_at: dt.datetime | None
    finished_at: dt.datetime | None
    updated_at: dt.datetime

    @classmethod
    def of(cls, job: JobRecord) -> "JobSummary":
        # The lease token is "<worker>:<random>"; only the worker is shown.
        worker = job.lease_owner.rpartition(":")[0] if job.lease_owner else None
        return cls(
            id=job.id,
            kind=job.kind,
            status=job.status,
            library_id=job.library_id,
            performance_id=job.performance_id,
            subscription_id=job.subscription_id,
            depends_on_id=job.depends_on_id,
            priority=job.priority,
            attempts=job.attempts,
            max_attempts=job.max_attempts,
            progress=job.progress,
            error=None if job.error is None else JobError(**job.error),
            worker=worker,
            run_after=job.run_after,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
        )


class StreamReady(BaseModel):
    """The ``ready`` event's data: the stream is subscribed; fetch the snapshot now."""

    ends_within: int = Field(description="Seconds until the server ends this stream.")


class StreamReconnect(BaseModel):
    """The ``reconnect`` event's data: the stream ends here; open a new one."""

    reason: str = Field(
        description="expired, signed_out, lagged or closed. More values may be added "
        "within v1; a client reconnects whatever the reason."
    )


#: What a stream's events carry, for the OpenAPI schema and the generated client.
type EventData = StreamReady | JobSummary | StreamReconnect


def _event(name: str, data: BaseModel) -> EventData:
    # FastAPI sends a ServerSentEvent as it is; the endpoint's annotation names
    # the data models, which is what documents them in the OpenAPI schema.
    return cast(EventData, ServerSentEvent(event=name, data=data))


# ------------------------------------------------------------------ the policy


class StreamClock(Protocol):
    """The time a stream reads, and how it waits: tests give a fake one."""

    def monotonic(self) -> float: ...

    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


@dataclass(frozen=True, slots=True)
class StreamPolicy:
    """How long a stream lasts, how often it checks its actor, and its clock.

    The app uses the defaults; a test puts its own in ``app.state.event_stream_policy``.
    """

    max_age: dt.timedelta = MAX_STREAM_AGE
    recheck_every: dt.timedelta = RECHECK_EVERY
    clock: StreamClock = field(default_factory=SystemClock)

    def __post_init__(self) -> None:
        if not dt.timedelta(0) < self.max_age <= MAX_STREAM_AGE:
            raise ValueError(f"max_age must be positive and at most {MAX_STREAM_AGE}")
        if self.recheck_every <= dt.timedelta(0):
            raise ValueError("recheck_every must be positive")


def event_bus(app: Starlette) -> EventBus:
    """The app's event bus, made on first use and kept on ``app.state.event_bus``.

    The streams subscribe to it; the job backend the app runs publishes to it
    (``DatabaseJobBackend(engine, on_change=event_bus(app).job_changed)``).
    """
    bus: EventBus | None = getattr(app.state, "event_bus", None)
    if bus is None:
        bus = app.state.event_bus = EventBus()
    return bus


def stream_policy(app: Starlette) -> StreamPolicy:
    """``app.state.event_stream_policy`` if set, else the defaults."""
    policy: StreamPolicy | None = getattr(app.state, "event_stream_policy", None)
    return policy or _DEFAULT_POLICY


_DEFAULT_POLICY = StreamPolicy()


# ------------------------------------------------------------------ the route

_JSON_ERROR: dict[str, Any] = {
    "description": "Error",
    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
}


@router.get(
    "/events",
    operation_id="events_stream",
    response_class=EventSourceResponse,
    dependencies=[require(EVENTS_READ)],
    # The errors are JSON, not events: without this, FastAPI would list the
    # router's default ErrorResponse under the route's text/event-stream.
    responses={"default": _JSON_ERROR},
)
async def events(request: Request, db: DbSession) -> AsyncIterator[EventData]:
    """Live job events, as server-sent events: ``ready``, then ``job`` events, then ``reconnect``.

    ``ready`` comes first: fetch the job list after it. Each ``job`` event is a
    job's new state. The server ends every stream within 4 minutes with a
    ``reconnect`` event; open a new stream then, and fetch the list again.
    Events have no ids and are not replayed.
    """
    # require() found the actor through this request's session. Close it, so
    # that the stream holds no connection from here on.
    await db.close()
    policy = stream_policy(request.app)
    clock = policy.clock
    opened = clock.monotonic()
    ends_at = opened + policy.max_age.total_seconds()
    check_at = opened + policy.recheck_every.total_seconds()
    with event_bus(request.app).subscribe() as subscription:
        yield _event("ready", StreamReady(ends_within=int(policy.max_age.total_seconds())))
        while True:
            for job in _latest(subscription.drain()):
                yield _event("job", JobSummary.of(job))
            reason: str | None = None
            if subscription.lagged:
                reason = "lagged"
            elif subscription.closed:
                reason = "closed"
            elif clock.monotonic() >= ends_at:
                reason = "expired"
            elif clock.monotonic() >= check_at:
                if not await _still_allowed(request):
                    reason = "signed_out"
                check_at = clock.monotonic() + policy.recheck_every.total_seconds()
            if reason is not None:
                yield _event("reconnect", StreamReconnect(reason=reason))
                return
            await _wait(subscription, clock, min(ends_at, check_at) - clock.monotonic())


def _latest(events: Iterable[Event]) -> list[JobRecord]:
    """Each job's latest state, in the order the jobs first appear."""
    latest: dict[int, JobRecord] = {}
    for event in events:
        if isinstance(event, JobChanged):
            latest[event.job.id] = event.job
    return list(latest.values())


async def _still_allowed(request: Request) -> bool:
    """Whether the request's actor is still signed in and allowed, on a session of its own."""
    async with AsyncSession(request.app.state.engine, expire_on_commit=False) as db:
        try:
            actor = await resolve_actor(request, db)
        except ApiError:  # a source that refuses its credential outright
            return False
    return actor is not None and is_permitted(actor, EVENTS_READ, INSTANCE)


async def _wait(subscription: Subscription, clock: StreamClock, seconds: float) -> None:
    """Return when an event is waiting, or after ``seconds`` by ``clock``."""
    if seconds <= 0:
        return
    news = asyncio.ensure_future(subscription.wait())
    timer = asyncio.ensure_future(clock.sleep(seconds))
    try:
        await asyncio.wait((news, timer), return_when=asyncio.FIRST_COMPLETED)
    finally:
        news.cancel()
        timer.cancel()

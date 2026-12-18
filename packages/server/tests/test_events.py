# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""In-process job events and the SSE route (work package 3.3; ACT-4, PERF-1, HA-8).

The streams are read through the ASGI interface directly, as they arrive:
``TestClient`` would wait for a stream's whole body. Time comes from a fake
clock, so no test waits four minutes. Tests that need the database run on
SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names one. All
data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from sqlalchemy import Table, delete, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.pool import QueuePool
from starlette.types import Message

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.deps import DbSession, require
from boardtape.api.errors import NotSignedIn
from boardtape.api.v1.events import (
    MAX_STREAM_AGE,
    RECHECK_EVERY,
    JobSummary,
    StreamPolicy,
    event_bus,
)
from boardtape.auth.authorize import EVENTS_READ, Actor, Via
from boardtape.auth.sessions import SESSION_COOKIE, create_session, end_session, session_actor
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, JobLog, JobStatus, Role, User
from boardtape.errors import BoardtapeError
from boardtape.jobs import DatabaseJobBackend, JobRecord, JobSpec, LeaseLostError
from boardtape.jobs.events import EventBus, JobChanged

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
START = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC)
ADMIN = Actor(user_id=1, role=Role.ADMIN, via=Via.SESSION, credential_id=10)
VIEWER = Actor(user_id=2, role=Role.VIEWER, via=Via.SESSION, credential_id=20)
jobs = cast(Table, Job.__table__)


# ---------------------------------------------------------------- doubles


class StreamClock:
    """A monotonic clock whose sleepers wake only when a test advances it."""

    def __init__(self) -> None:
        self.now = 1000.0
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        entry = (self.now + seconds, asyncio.get_running_loop().create_future())
        self._sleepers.append(entry)
        try:
            await entry[1]
        finally:
            self._sleepers.remove(entry)

    def advance(self, by: dt.timedelta) -> None:
        self.now += by.total_seconds()
        for due, waker in list(self._sleepers):
            if due <= self.now and not waker.done():
                waker.set_result(None)

    async def sleeping(self) -> None:
        """Return once something is asleep on this clock, until a time still to come:
        a stream waiting for news, not one that a past ``advance`` has woken."""
        for _ in range(1000):
            if any(due > self.now for due, _ in self._sleepers):
                return
            await asyncio.sleep(0.001)
        raise AssertionError("nothing went to sleep on the clock")


class Source:
    """A fake actor source. ``query`` makes it use the database, as a real one does,
    and leave its connection checked out, as a source that only reads may."""

    def __init__(self, actor: Actor | None = ADMIN, *, query: bool = False) -> None:
        self.actor = actor
        self.query = query
        self.error: Exception | None = None
        self.calls = 0

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        self.calls += 1
        if self.query:
            await db.execute(text("SELECT 1"))
        if self.error is not None:
            raise self.error
        return self.actor


class Exchange:
    """One HTTP request to the app over ASGI, its body read as it arrives."""

    def __init__(self, app: FastAPI, path: str, *, cookie: str | None = None) -> None:
        self.app = app
        self.path = path
        self.cookie = cookie
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self._started = asyncio.Event()
        self._chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._buffer = b""
        self._asked = False
        self._gone = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def open(self) -> Exchange:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": self.path,
            "raw_path": self.path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"localhost"), (b"accept", b"text/event-stream")]
            + ([(b"cookie", self.cookie.encode())] if self.cookie else []),
            "client": ("127.0.0.1", 50000),
            "server": ("localhost", 80),
        }
        self._task = asyncio.create_task(self.app(scope, self._receive, self._send))
        started = asyncio.create_task(self._started.wait())
        await asyncio.wait((started, self._task), timeout=5, return_when=asyncio.FIRST_COMPLETED)
        started.cancel()
        if self._task.done():
            self._task.result()  # raise what the app raised
        assert self.status is not None, "no response started"
        return self

    async def _receive(self) -> Message:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            self._started.set()
        elif message["type"] == "http.response.body":
            if message.get("body"):
                await self._chunks.put(message["body"])
            if not message.get("more_body", False):
                await self._chunks.put(None)

    async def _more(self, within: float) -> bool:
        chunk = await asyncio.wait_for(self._chunks.get(), within)
        if chunk is None:
            return False
        self._buffer += chunk
        return True

    async def body(self, within: float = 5) -> bytes:
        while await self._more(within):
            pass
        return self._buffer

    async def event(self, within: float = 5) -> tuple[str | None, Any]:
        """The next event (name, parsed data), skipping keep-alive comments."""
        while True:
            while b"\n\n" not in self._buffer:
                if not await self._more(within):
                    raise EOFError(f"the stream ended; left over: {self._buffer!r}")
            block, self._buffer = self._buffer.split(b"\n\n", 1)
            name: str | None = None
            data: list[str] = []
            for line in block.decode().split("\n"):
                key, _, value = line.partition(": ")
                if key == "event":
                    name = value
                elif key == "data":
                    data.append(value)
                elif key == "id":
                    raise AssertionError(f"events carry no id, got {line!r}")
            if name is not None or data:
                return name, json.loads("\n".join(data)) if data else None

    async def nothing_yet(self) -> None:
        """No event is waiting, after letting the stream run for a moment."""
        for _ in range(20):
            await asyncio.sleep(0)
        assert b"\n\n" not in self._buffer and self._chunks.empty()

    async def ended(self, within: float = 5) -> None:
        """The response is complete: the server ended it."""
        assert self._task is not None
        assert not await self._more(within), f"more after the end: {self._buffer!r}"
        await asyncio.wait_for(self._task, within)

    async def disconnect(self) -> None:
        assert self._task is not None
        self._gone.set()
        await asyncio.wait_for(self._task, 5)


def record(job_id: int = 1, **values: Any) -> JobRecord:
    fields: dict[str, Any] = {
        "id": job_id,
        "kind": "synthetic",
        "status": JobStatus.QUEUED,
        "priority": 0,
        "attempts": 0,
        "max_attempts": 5,
        "run_after": START,
        "dedupe_key": None,
        "depends_on_id": None,
        "payload": {"secret_ish": "never on the stream"},
        "progress": None,
        "result": None,
        "error": None,
        "lease_owner": None,
        "lease_expires_at": None,
        "heartbeat_at": None,
        "library_id": 3,
        "performance_id": None,
        "subscription_id": None,
        "created_by": None,
        "created_at": START,
        "started_at": None,
        "finished_at": None,
        "updated_at": START,
    }
    return JobRecord(**(fields | values))


def pool(engine: AsyncEngine) -> QueuePool:
    """The engine's pool: a queue pool, on SQLite files and PostgreSQL alike."""
    assert isinstance(engine.pool, QueuePool)
    return engine.pool


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'events.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """A migrated database with a small pool, which fails fast when it runs dry."""
    engine = create_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=1)
    try:
        await migrate.upgrade_async(engine)
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(cast(Table, JobLog.__table__)))
            await conn.execute(delete(jobs))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def clock() -> StreamClock:
    return StreamClock()


@pytest.fixture
def source() -> Source:
    return Source(ADMIN, query=True)


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    clock: StreamClock,
    source: Source,
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    # What the lifespan would have done, with the small pool instead.
    app.state.engine = engine
    app.state.actor_sources = (source,)
    app.state.event_stream_policy = StreamPolicy(clock=clock)

    @app.get("/api/v1/test/probe", dependencies=[require(EVENTS_READ)])
    async def probe(db: DbSession) -> dict[str, int | None]:
        """Any route that reads the database: what streams must leave room for."""
        return {"one": (await db.execute(text("SELECT 1"))).scalar()}

    return app


async def stream(app: FastAPI) -> Exchange:
    """An open event stream that has sent its ``ready`` event."""
    exchange = await Exchange(app, "/api/v1/events").open()
    assert exchange.status == 200, await exchange.body()
    assert exchange.headers["content-type"].startswith("text/event-stream")
    assert await exchange.event() == ("ready", {"ends_within": 240})
    return exchange


# ---------------------------------------------------------------- the bus


def test_every_subscriber_gets_each_event_in_order():
    bus = EventBus()
    with bus.subscribe() as first, bus.subscribe() as second:
        assert bus.subscribers == 2
        bus.job_changed(record(1))
        bus.publish(JobChanged(record(2)))
        assert [e.job.id for e in first.drain()] == [1, 2]
        assert [e.job.id for e in second.drain()] == [1, 2]
        assert first.drain() == []
    assert bus.subscribers == 0
    bus.job_changed(record(3))  # no one is listening: gone


async def test_a_subscriber_wakes_for_news():
    bus = EventBus()
    with bus.subscribe() as subscription:
        waiting = asyncio.create_task(subscription.wait())
        await asyncio.sleep(0)
        assert not waiting.done()
        bus.job_changed(record())
        await asyncio.wait_for(waiting, 1)
        assert len(subscription.drain()) == 1
        waiting = asyncio.create_task(subscription.wait())
        await asyncio.sleep(0)
        assert not waiting.done()  # drained: nothing more to wake for
        waiting.cancel()


def test_a_subscriber_that_falls_behind_is_lagged():
    bus = EventBus(buffer=2)
    with bus.subscribe() as subscription:
        for job_id in (1, 2, 3, 4):
            bus.job_changed(record(job_id))
        assert subscription.lagged
        assert subscription.drain() == []  # dropped: start again from a snapshot


def test_closing_the_bus_closes_every_subscription():
    bus = EventBus()
    with bus.subscribe() as subscription:
        bus.close()
        assert subscription.closed
        bus.job_changed(record())
        assert subscription.drain() == []
    with bus.subscribe() as later:
        assert later.closed


def test_the_bus_needs_room():
    with pytest.raises(ValueError, match="buffer"):
        EventBus(buffer=0)


# ---------------------------------------------------------------- the backend's hook


class Hook:
    """``on_change``: records each job it gets, and whether the write's connection was back."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.seen: list[tuple[int, str]] = []
        self.connections_out: list[int] = []

    def __call__(self, job: JobRecord) -> None:
        self.seen.append((job.id, job.status))
        self.connections_out.append(pool(self.engine).checkedout())

    def take(self) -> list[tuple[int, str]]:
        seen, self.seen = self.seen, []
        return seen


class FakeTime:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> dt.datetime:
        return self.now


class Transient(BoardtapeError):
    code = "test.transient"
    retryable = True


async def test_the_backend_reports_each_change_once_committed(engine: AsyncEngine):
    hook, now = Hook(engine), FakeTime()
    backend = DatabaseJobBackend(engine, clock=now, on_change=hook)
    spec = JobSpec(kind="synthetic", dedupe_key="synthetic:1")

    job = (await backend.enqueue(spec)).job
    assert hook.take() == [(job.id, JobStatus.QUEUED)]
    await backend.enqueue(spec)  # the dedupe key was taken: nothing changed
    assert hook.take() == []

    taken = await backend.lease("worker-a")
    assert taken is not None
    assert hook.take() == [(job.id, JobStatus.RUNNING)]
    lease = await backend.heartbeat(taken.lease)
    assert hook.take() == []  # not a change anyone watches
    await backend.progress(lease, {"done": 1, "total": 2})
    assert hook.take() == [(job.id, JobStatus.RUNNING)]
    await backend.fail(lease, Transient("synthetic"), retry_at=now.now)
    assert hook.take() == [(job.id, JobStatus.QUEUED)]

    taken = await backend.lease("worker-a")
    assert taken is not None
    await backend.release(taken.lease)
    assert hook.take() == [(job.id, JobStatus.RUNNING), (job.id, JobStatus.QUEUED)]
    taken = await backend.lease("worker-a")
    assert taken is not None
    await backend.complete(taken.lease, {"ok": True})
    assert hook.take() == [(job.id, JobStatus.RUNNING), (job.id, JobStatus.SUCCEEDED)]
    with pytest.raises(LeaseLostError):
        await backend.progress(taken.lease, {"late": True})
    assert hook.take() == []  # rolled back: nothing to report

    # Every call came after the write's connection went back: it had committed.
    assert set(hook.connections_out) == {0}


async def test_a_cancel_reports_every_job_it_cancelled(engine: AsyncEngine):
    hook = Hook(engine)
    backend = DatabaseJobBackend(engine, clock=FakeTime(), on_change=hook)
    first = (await backend.enqueue(JobSpec(kind="synthetic"))).job
    second = (await backend.enqueue(JobSpec(kind="synthetic", depends_on=first.id))).job
    third = (await backend.enqueue(JobSpec(kind="synthetic", depends_on=second.id))).job
    hook.take()

    await backend.cancel(first.id)
    assert hook.take() == [
        (first.id, JobStatus.CANCELLED),
        (second.id, JobStatus.CANCELLED),
        (third.id, JobStatus.CANCELLED),
    ]
    await backend.cancel(first.id)  # already cancelled: unchanged
    assert hook.take() == []
    await backend.retry(first.id)
    assert hook.take() == [(first.id, JobStatus.QUEUED)]


async def test_a_lease_reports_the_expired_leases_it_settled(engine: AsyncEngine):
    hook, now = Hook(engine), FakeTime()
    backend = DatabaseJobBackend(engine, clock=now, on_change=hook)
    job = (await backend.enqueue(JobSpec(kind="synthetic"))).job
    assert await backend.lease("worker-a") is not None
    await backend.cancel(job.id)
    hook.take()

    now.now += dt.timedelta(minutes=5)  # the worker went away; its lease ran out
    assert await backend.lease("worker-b") is None
    assert hook.take() == [(job.id, JobStatus.CANCELLED)]


async def test_a_failing_hook_is_logged_and_the_write_stands(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
):
    def broken(job: JobRecord) -> None:
        raise RuntimeError("synthetic hook failure")

    backend = DatabaseJobBackend(engine, clock=FakeTime(), on_change=broken)
    with caplog.at_level(logging.ERROR, logger="boardtape.jobs.db_backend"):
        job = (await backend.enqueue(JobSpec(kind="synthetic"))).job
    assert "the job change hook failed for job" in caplog.text
    assert (await backend.get(job.id)) is not None


# ---------------------------------------------------------------- the stream


async def test_a_job_change_reaches_an_open_stream(app: FastAPI, engine: AsyncEngine):
    """PERF-1: from the backend's commit to the stream, through memory."""
    backend = DatabaseJobBackend(engine, on_change=event_bus(app).job_changed)
    exchange = await stream(app)

    job = (await backend.enqueue(JobSpec(kind="synthetic", library_id=None))).job
    name, data = await exchange.event(within=2)
    assert name == "job"
    assert data["id"] == job.id
    assert data["status"] == "queued"
    assert data["worker"] is None

    taken = await backend.lease("worker-a")
    assert taken is not None
    name, data = await exchange.event(within=2)
    assert (name, data["status"], data["worker"], data["attempts"]) == (
        "job",
        "running",
        "worker-a",
        1,
    )
    await backend.progress(taken.lease, {"done": 1, "total": 4})
    assert (await exchange.event(within=2))[1]["progress"] == {"done": 1, "total": 4}
    await backend.fail(taken.lease, Transient("synthetic failure", hint="Try again."))
    name, data = await exchange.event(within=2)
    assert data["status"] == "failed"
    assert data["error"] == {
        "code": "test.transient",
        "message": "synthetic failure",
        "hint": "Try again.",
        "retryable": True,
    }
    await exchange.disconnect()


async def test_the_job_event_is_the_summary_without_payload_or_token(app: FastAPI):
    exchange = await stream(app)
    job = record(7, status=JobStatus.RUNNING, lease_owner="worker-b:0123456789abcdef")
    event_bus(app).job_changed(job)
    name, data = await exchange.event()
    assert name == "job"
    assert data == json.loads(JobSummary.of(job).model_dump_json())
    assert data["worker"] == "worker-b"
    assert "payload" not in data and "result" not in data and "lease_owner" not in data
    assert "0123456789abcdef" not in json.dumps(data)
    await exchange.disconnect()


async def test_changes_waiting_behind_a_slow_reader_collapse_to_the_latest(app: FastAPI):
    exchange = await stream(app)
    bus = event_bus(app)
    for done in (1, 2, 3):  # all before the stream gets to run again
        bus.job_changed(record(1, progress={"done": done}))
    bus.job_changed(record(2))
    assert await exchange.event() == (
        "job",
        json.loads(JobSummary.of(record(1, progress={"done": 3})).model_dump_json()),
    )
    assert (await exchange.event())[1]["id"] == 2
    await exchange.disconnect()


async def test_a_stream_ends_with_reconnect_within_four_minutes(
    app: FastAPI, clock: StreamClock, source: Source
):
    """ADR-0023 decision 20, HA-8: the server ends the stream, on the fake clock."""
    exchange = await stream(app)
    await clock.sleeping()
    clock.advance(MAX_STREAM_AGE - dt.timedelta(seconds=1))
    await clock.sleeping()
    await exchange.nothing_yet()
    clock.advance(dt.timedelta(seconds=1))
    assert await exchange.event() == ("reconnect", {"reason": "expired"})
    await exchange.ended()
    assert event_bus(app).subscribers == 0
    # Checked when it opened, and again on the way (the fake source is still signed in).
    assert source.calls == 2


async def test_a_stream_ends_when_its_actor_signs_out(
    app: FastAPI, clock: StreamClock, source: Source
):
    exchange = await stream(app)
    await clock.sleeping()
    clock.advance(RECHECK_EVERY)
    await clock.sleeping()
    await exchange.nothing_yet()  # still signed in: it goes on
    source.actor = None
    clock.advance(RECHECK_EVERY)
    assert await exchange.event() == ("reconnect", {"reason": "signed_out"})
    await exchange.ended()


@pytest.mark.parametrize("change", ["refused", "not_allowed"])
async def test_a_stream_ends_when_its_actor_is_refused(
    app: FastAPI, clock: StreamClock, source: Source, change: str
):
    exchange = await stream(app)
    if change == "refused":
        source.error = NotSignedIn("That session has ended.")
    else:
        source.actor = VIEWER
    await clock.sleeping()
    clock.advance(RECHECK_EVERY)
    assert await exchange.event() == ("reconnect", {"reason": "signed_out"})
    await exchange.ended()


async def test_a_real_session_that_ends_ends_its_stream(
    app: FastAPI, engine: AsyncEngine, clock: StreamClock
):
    """With the session cookie's own source (2.1): signing out ends the stream (AUTH-9)."""
    app.state.actor_sources = (session_actor,)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        user = User(
            username=f"events-admin-{secrets.token_hex(4)}",
            password_hash="$argon2id$synthetic",
            role=Role.ADMIN,
        )
        db.add(user)
        await db.flush()
        token, session = await create_session(db, user.id)
        await db.commit()

    exchange = await Exchange(app, "/api/v1/events", cookie=f"{SESSION_COOKIE}={token}").open()
    assert exchange.status == 200
    assert (await exchange.event())[0] == "ready"
    await clock.sleeping()
    clock.advance(RECHECK_EVERY)
    await clock.sleeping()
    await exchange.nothing_yet()  # still signed in
    assert pool(engine).checkedout() == 0

    async with AsyncSession(engine) as db:
        assert await end_session(db, session.id)
        await db.commit()
    clock.advance(RECHECK_EVERY)
    assert await exchange.event() == ("reconnect", {"reason": "signed_out"})
    await exchange.ended()
    assert pool(engine).checkedout() == 0
    no_cookie = await Exchange(app, "/api/v1/events", cookie=f"{SESSION_COOKIE}={token}").open()
    assert no_cookie.status == 401  # the reconnection is refused


async def test_a_lagging_stream_is_told_to_reconnect(app: FastAPI):
    app.state.event_bus = EventBus(buffer=2)
    exchange = await stream(app)
    for job_id in (1, 2, 3):
        event_bus(app).job_changed(record(job_id))
    assert await exchange.event() == ("reconnect", {"reason": "lagged"})
    await exchange.ended()


async def test_closing_the_bus_ends_every_stream(app: FastAPI):
    streams = [await stream(app), await stream(app)]
    event_bus(app).close()
    for exchange in streams:
        assert await exchange.event() == ("reconnect", {"reason": "closed"})
        await exchange.ended()


async def test_a_client_that_goes_away_unsubscribes(app: FastAPI):
    exchange = await stream(app)
    assert event_bus(app).subscribers == 1
    await exchange.disconnect()
    assert event_bus(app).subscribers == 0


async def test_streams_hold_no_connection(app: FastAPI, engine: AsyncEngine):
    """ACT-4: more streams than the pool has connections, and the API still answers.

    The pool has two connections and waits at most a second for one. The fake
    actor source leaves its connection checked out, as a source that only
    reads would, so a stream that kept its request's session would keep it.
    """
    pool_size = pool(engine).size()
    streams = [await stream(app) for _ in range(pool_size * 3)]
    assert pool(engine).checkedout() == 0
    probe = await Exchange(app, "/api/v1/test/probe").open()
    assert (probe.status, json.loads(await probe.body())) == (200, {"one": 1})
    event_bus(app).job_changed(record())
    for exchange in streams:
        assert (await exchange.event())[0] == "job"
        await exchange.disconnect()


async def test_a_stream_needs_a_signed_in_actor(app: FastAPI, source: Source):
    source.actor = None
    exchange = await Exchange(app, "/api/v1/events").open()
    assert exchange.status == 401
    assert exchange.headers["content-type"] == "application/json"
    assert json.loads(await exchange.body())["code"] == "auth.unauthenticated"
    source.actor = VIEWER
    exchange = await Exchange(app, "/api/v1/events").open()
    assert exchange.status == 403
    assert event_bus(app).subscribers == 0


def test_a_stream_may_not_outlive_four_minutes():
    with pytest.raises(ValueError, match="max_age"):
        StreamPolicy(max_age=MAX_STREAM_AGE + dt.timedelta(seconds=1))
    with pytest.raises(ValueError, match="recheck_every"):
        StreamPolicy(recheck_every=dt.timedelta(0))


def test_the_openapi_entry_names_the_events(app: FastAPI):
    schema = app.openapi()
    operation = schema["paths"]["/api/v1/events"]["get"]
    assert operation["operationId"] == "events_stream"
    item = operation["responses"]["200"]["content"]["text/event-stream"]["itemSchema"]
    assert item["properties"]["data"]["contentSchema"] == {"$ref": "#/components/schemas/EventData"}
    assert {
        ref["$ref"].rsplit("/", 1)[1]
        for ref in schema["components"]["schemas"]["EventData"]["anyOf"]
    } == {
        "StreamReady",
        "JobSummary",
        "StreamReconnect",
    }
    assert set(operation["responses"]["default"]["content"]) == {"application/json"}


async def test_the_bus_belongs_to_the_app(app: FastAPI):
    assert event_bus(app) is event_bus(app)
    assert event_bus(create_app(Settings())) is not event_bus(app)

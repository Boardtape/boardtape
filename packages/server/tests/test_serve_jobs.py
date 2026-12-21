# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The worker and the scheduler inside ``serve``, and health (work package 3.6; OPS-3).

``create_app``'s lifespan starts the engine, plugin discovery, the job backend,
the worker and the scheduler, in that order, and stops them in reverse. Tests
that need the database run on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import uvicorn
from anyio.from_thread import BlockingPortal
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import Table, delete, insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape import __version__, cli
from boardtape.api import app as app_module
from boardtape.api import ui
from boardtape.api.app import (
    SCHEDULER_GRACE,
    WORKER_CANCEL_WAIT,
    WORKER_GRACE,
    begin_shutdown,
    create_app,
)
from boardtape.api.job_deps import JobBackendDep, SchedulerDep, WorkerDep
from boardtape.api.v1 import system
from boardtape.api.v1.events import event_bus
from boardtape.auth.authorize import Actor, Via
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, JobLog, JobStatus, Role, Schedule
from boardtape.jobs import JobRecord, JobSpec, Scheduler, Worker, WorkerState
from boardtape.jobs.events import EventBus
from boardtape_sdk import JobContext

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
ADMIN = Actor(user_id=1, role=Role.ADMIN, via=Via.SESSION, credential_id=10)
KIND = "test.fake"


def local_client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://localhost")


def portal(client: TestClient) -> BlockingPortal:
    """The running client's event loop, which the app's worker and scheduler run on."""
    assert client.portal is not None, "the client's lifespan is not running"
    return client.portal


async def _clear(url: str) -> None:
    engine = create_engine(url)
    try:
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            for model in (JobLog, Job, Schedule):
                await conn.execute(delete(cast(Table, model.__table__)))
    finally:
        await engine.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, database_url: str) -> Settings:
    """Settings on a migrated, empty database, as ``serve`` leaves it before the server starts."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    (tmp_path / "data").mkdir()
    settings = Settings(data_dir=tmp_path / "data", database=DatabaseSettings(url=database_url))
    migrate.upgrade("head", settings)
    asyncio.run(_clear(database_url))
    return settings


@pytest.fixture
def sqlite_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    (tmp_path / "data").mkdir()
    url = f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
    settings = Settings(data_dir=tmp_path / "data", database=DatabaseSettings(url=url))
    migrate.upgrade("head", settings)
    return settings


async def _succeed(job: JobRecord, context: JobContext) -> dict[str, Any]:
    return {"ran": job.id}


# ---------------------------------------------------------------- start and stop order


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the lifespan starts and stops, in order, each step still doing its work."""
    calls: list[str] = []

    def sync(owner: object, name: str, label: str) -> None:
        real: Callable[..., Any] = getattr(owner, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            calls.append(label)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    def coroutine(owner: type, name: str, label: str) -> None:
        real = getattr(owner, name)

        async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            calls.append(label)
            return await real(self, *args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    sync(app_module, "create_engine", "engine created")
    sync(app_module, "load_plugins", "plugins discovered")
    sync(app_module, "DatabaseJobBackend", "job backend created")
    coroutine(Worker, "start", "worker started")
    coroutine(Scheduler, "start", "scheduler started")
    sync(EventBus, "close", "event streams ended")
    coroutine(Scheduler, "stop", "scheduler stopped")
    coroutine(Worker, "stop", "worker stopped")
    coroutine(AsyncEngine, "dispose", "engine disposed")
    return calls


def test_the_lifespan_starts_in_order_and_stops_in_reverse(
    sqlite_settings: Settings, calls: list[str]
):
    app = create_app(sqlite_settings)
    with local_client(app):
        assert calls == [
            "engine created",
            "plugins discovered",
            "job backend created",
            "worker started",
            "scheduler started",
        ]
        worker: Worker = app.state.worker
        scheduler: Scheduler = app.state.scheduler
        assert worker.state is WorkerState.RUNNING
        assert scheduler.running
        calls.clear()
    assert calls == [
        "event streams ended",
        "scheduler stopped",  # first, so nothing new is queued during the worker's grace
        "worker stopped",
        "engine disposed",  # last: the worker and the scheduler write until they stop
    ]
    assert worker.state is WorkerState.STOPPED
    assert not scheduler.running


def test_the_worker_and_the_scheduler_stop_with_their_graces(
    sqlite_settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    seen: dict[str, Any] = {}
    real_worker_stop, real_scheduler_stop = Worker.stop, Scheduler.stop

    async def worker_stop(self: Worker, grace: dt.timedelta, **kwargs: Any) -> None:
        seen["worker"] = (grace, kwargs)
        await real_worker_stop(self, grace, **kwargs)

    async def scheduler_stop(self: Scheduler, grace: dt.timedelta) -> None:
        seen["scheduler"] = grace
        await real_scheduler_stop(self, grace)

    monkeypatch.setattr(Worker, "stop", worker_stop)
    monkeypatch.setattr(Scheduler, "stop", scheduler_stop)
    with local_client(create_app(sqlite_settings)):
        pass
    assert seen == {
        "worker": (WORKER_GRACE, {"cancel_wait": WORKER_CANCEL_WAIT}),
        "scheduler": SCHEDULER_GRACE,
    }


def test_shutdown_fits_in_the_servers_graceful_timeout():
    """A second Ctrl-C bounds the app's shutdown by it, and Docker waits 10 s after SIGTERM."""
    total = SCHEDULER_GRACE + WORKER_GRACE + WORKER_CANCEL_WAIT
    assert total <= dt.timedelta(seconds=cli.GRACEFUL_SHUTDOWN_TIMEOUT)


def test_a_failed_start_stops_what_had_started(
    sqlite_settings: Settings, calls: list[str], monkeypatch: pytest.MonkeyPatch
):
    async def refuse(self: Scheduler) -> None:
        calls.append("scheduler refused")
        raise RuntimeError("synthetic start failure")

    monkeypatch.setattr(Scheduler, "start", refuse)
    app = create_app(sqlite_settings)
    with pytest.raises(RuntimeError, match="synthetic start failure"), local_client(app):
        pass
    assert calls[calls.index("scheduler refused") :] == [
        "scheduler refused",
        "worker stopped",
        "engine disposed",
    ]


def test_the_work_directory_is_made_private(sqlite_settings: Settings):
    with local_client(create_app(sqlite_settings)):
        assert sqlite_settings.work_dir.stat().st_mode & 0o777 == 0o700


# ---------------------------------------------------------------- one backend, shared


def test_routes_get_the_shared_backend_worker_and_scheduler(sqlite_settings: Settings):
    app = create_app(sqlite_settings)

    @app.get("/api/v1/test/jobs-machinery")
    async def machinery(
        backend: JobBackendDep, worker: WorkerDep, scheduler: SchedulerDep, request: Request
    ) -> dict[str, bool]:
        state = request.app.state
        return {
            "backend": backend is state.job_backend,
            "worker": worker is state.worker,
            "scheduler": scheduler is state.scheduler,
        }

    with local_client(app) as client:
        got = client.get("/api/v1/test/jobs-machinery").json()
    assert got == {"backend": True, "worker": True, "scheduler": True}


def test_without_the_lifespan_the_dependencies_say_so(sqlite_settings: Settings):
    app = create_app(sqlite_settings)

    @app.get("/api/v1/test/backend")
    async def backend_route(backend: JobBackendDep) -> None:
        return None

    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=True)
    with pytest.raises(RuntimeError, match="lifespan has not started"):
        client.get("/api/v1/test/backend")


def test_a_queued_job_runs_at_once_and_its_changes_reach_the_event_bus(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    """Queued through the shared backend, the job wakes the worker (no 2 s poll) and every
    change is published for the live streams (ACT-4, PERF-1)."""
    # A worker that polls once an hour runs the job in time only if it is woken.
    monkeypatch.setattr(app_module, "Worker", partial(Worker, poll_every=dt.timedelta(hours=1)))
    app = create_app(settings)
    app.state.job_handlers = {KIND: _succeed}

    async def queue_and_watch() -> list[str]:
        statuses: list[str] = []
        with event_bus(app).subscribe() as subscription:
            await app.state.job_backend.enqueue(JobSpec(kind=KIND))
            async with asyncio.timeout(30):
                while JobStatus.SUCCEEDED not in statuses:
                    await subscription.wait()
                    statuses += [event.job.status for event in subscription.drain()]
            return statuses

    with local_client(app) as client:
        statuses = portal(client).call(queue_and_watch)
    assert statuses[0] == JobStatus.QUEUED
    assert JobStatus.RUNNING in statuses
    assert statuses[-1] == JobStatus.SUCCEEDED


def test_the_scheduler_catch_up_tick_queues_a_run_that_the_worker_runs(settings: Settings):
    async def add_due_schedule() -> None:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    insert(cast(Table, Schedule.__table__)).values(
                        kind=KIND,
                        cron="0 3 * * *",
                        timezone="UTC",
                        enabled=True,
                        payload={},
                        next_run_at=dt.datetime(2026, 1, 1, 3, tzinfo=dt.UTC),  # long past
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(add_due_schedule())
    app = create_app(settings)
    app.state.job_handlers = {KIND: _succeed}

    async def the_run() -> list[str]:
        async with asyncio.timeout(10):
            while True:
                async with AsyncSession(app.state.engine) as db:
                    jobs = (await db.execute(Job.__table__.select())).all()
                if jobs and all(job.status == JobStatus.SUCCEEDED for job in jobs):
                    return [job.kind for job in jobs]
                await asyncio.sleep(0.05)

    with local_client(app) as client:
        assert portal(client).call(the_run) == [KIND]  # one run, however long the outage


# ---------------------------------------------------------------- health


def test_health_reports_the_database_the_worker_and_the_scheduler(settings: Settings):
    with local_client(create_app(settings)) as client:
        r = client.get("/api/v1/system/health")
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "version": __version__,
        "database": "ok",
        "worker": "running",
        "scheduler": "running",
    }


def test_health_is_degraded_when_the_database_does_not_answer(
    sqlite_settings: Settings, tmp_path: Path
):
    app = create_app(sqlite_settings)
    nowhere = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'missing' / 'dir' / 'x.db'}")
    with local_client(app) as client:
        app.state.engine, engine = nowhere, app.state.engine
        try:
            body = client.get("/api/v1/system/health").json()
        finally:
            app.state.engine = engine
            portal(client).call(nowhere.dispose)
    assert body["status"] == "degraded"
    assert body["database"] == "unreachable"
    assert set(body) == {"status", "version", "database", "worker", "scheduler"}  # no reason


def test_health_is_degraded_when_the_worker_has_stopped(sqlite_settings: Settings):
    app = create_app(sqlite_settings)
    with local_client(app) as client:
        portal(client).call(app.state.worker.stop)
        body = client.get("/api/v1/system/health").json()
    assert (body["status"], body["worker"]) == ("degraded", "stopped")


def test_health_before_the_lifespan_is_degraded_not_an_error(sqlite_settings: Settings):
    client = TestClient(create_app(sqlite_settings), base_url="http://localhost")
    body = client.get("/api/v1/system/health").json()
    assert body == {
        "status": "degraded",
        "version": __version__,
        "database": "unreachable",
        "worker": "stopped",
        "scheduler": "stopped",
    }


def test_health_asks_the_database_at_most_once_a_second(
    sqlite_settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    asked: list[AsyncEngine] = []
    real = system._select_one

    async def counting(engine: AsyncEngine) -> bool:
        asked.append(engine)
        return await real(engine)

    monkeypatch.setattr(system, "_select_one", counting)
    with local_client(create_app(sqlite_settings)) as client:
        for _ in range(5):
            assert client.get("/api/v1/system/health").json()["database"] == "ok"
    assert len(asked) == 1


def _scheduler(*, running: bool = True, last: dt.datetime | None = None) -> Scheduler:
    return cast(
        Scheduler,
        SimpleNamespace(running=running, last_tick_at=last, interval=dt.timedelta(seconds=30)),
    )


NOW = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("scheduler", "started_ago", "expected"),
    [
        (None, None, "stopped"),
        (_scheduler(running=False, last=NOW), 0, "stopped"),
        (_scheduler(last=NOW - dt.timedelta(seconds=89)), 3600, "running"),
        (_scheduler(last=NOW - dt.timedelta(seconds=91)), 3600, "late"),
        (_scheduler(), 10, "running"),  # its first tick is still under way
        (_scheduler(), 91, "late"),  # no tick has finished since it started
    ],
)
def test_the_scheduler_is_late_after_three_intervals_without_a_good_tick(
    scheduler: Scheduler | None, started_ago: int | None, expected: str
):
    started = None if started_ago is None else NOW - dt.timedelta(seconds=started_ago)
    assert system.scheduler_state(scheduler, started, NOW) == expected


def test_a_new_worker_is_starting():
    worker = cast(Worker, SimpleNamespace(state=WorkerState.NEW))
    assert system.worker_state(worker) == "starting"
    assert system.worker_state(None) == "stopped"


# ---------------------------------------------------------------- shutdown under serve


async def _admin(request: Request, db: AsyncSession) -> Actor:
    return ADMIN


@pytest.fixture
def served(sqlite_settings: Settings) -> Iterator[tuple[uvicorn.Server, tuple[str, int]]]:
    """The app under ``serve``'s own server class, on a free local port."""
    app = create_app(sqlite_settings)
    app.state.actor_sources = (_admin,)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    options = cli.server_options(sqlite_settings, "127.0.0.1", 0)
    config = uvicorn.Config(app, log_level="critical", **options)
    server = cli.server_class()(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    try:
        yield server, sock.getsockname()
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()
        assert not thread.is_alive()


def _read_until(conn: socket.socket, marker: bytes, seconds: float) -> bytes:
    conn.settimeout(seconds)
    received = b""
    deadline = time.monotonic() + seconds
    while marker not in received:
        assert time.monotonic() < deadline, received
        chunk = conn.recv(65536)
        if not chunk:
            break
        received += chunk
    return received


def test_shutdown_ends_open_event_streams_at_once(
    served: tuple[uvicorn.Server, tuple[str, int]],
):
    """uvicorn waits for open connections before the lifespan's shutdown: without
    ``begin_shutdown`` a stream held it for the whole graceful timeout (10 s)."""
    server, address = served
    with socket.create_connection(address) as conn:
        conn.sendall(b"GET /api/v1/events HTTP/1.1\r\nHost: localhost\r\n\r\n")
        head = _read_until(conn, b"event: ready", 5)
        assert head.startswith(b"HTTP/1.1 200"), head[:200]
        started = time.monotonic()
        server.should_exit = True
        rest = b""
        conn.settimeout(8)
        while chunk := conn.recv(65536):
            rest += chunk
        took = time.monotonic() - started
    assert b"event: reconnect" in rest
    assert b'"reason":"closed"' in rest
    assert took < cli.GRACEFUL_SHUTDOWN_TIMEOUT / 2


def test_begin_shutdown_leaves_other_apps_alone():
    begin_shutdown(object())  # a bare ASGI callable, as in the server tests

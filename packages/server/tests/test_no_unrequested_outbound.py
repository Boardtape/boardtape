# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Nothing reaches out until someone asks (PRD-0001 SEC-6, work package 8.5).

SEC-6: Boardtape collects no telemetry and contacts no project-run service.
``test_default_instances.py`` shows that startup makes no outbound request.
These tests show that nothing after it does either, until an operator asks:

- a real app, with its lifespan, so its job worker, scheduler, job retention,
  staging sweep and trash sweep all run, is set up and used through its API
  as the UI uses it: the setup wizard and the first library (or Home
  Assistant's Ingress, in app mode), signing out and in, every read-only page
  the UI calls but the two that are themselves checks (below), the event
  stream, and edits that name no remote service. Its background loops run
  on intervals shortened to a fraction of a second, and are given scheduled
  and swept work to run, and then a few seconds more. In all that time it
  opens no connection, looks up no name, sends no HTTP request and starts no
  program but a version print, to anything but the test database;
- then, as the contrast, what an operator does ask for is what makes it reach
  out: a plugin instance's health check, the YouTube source's *What it
  downloads with* (CFG-8), and the search for Music Assistant inside Home
  Assistant (PLY-6).

Every attempt to reach out is refused by the test, never let through: a
connection is refused, a name is not found, an HTTP request fails to connect,
and a program that is not a version print is not started. No test uses the
network.

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. All names and paths are synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import functools
import os
import socket
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipeline_harness import clear
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import app as app_module
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS
from boardtape.api.v1.events import StreamPolicy
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import Performance, PerformanceState, Schedule
from boardtape.jobs import JobRetention, Scheduler, Worker
from boardtape.pipeline.sweep import StagingSweep
from boardtape.pipeline.trash import TrashSweep

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
API = "/api/v1"

INGRESS_PREFIX = "/api/hassio_ingress/Synthetic_Token-0123456789"
INGRESS_HEADERS = {
    "X-Ingress-Path": INGRESS_PREFIX,
    "X-Remote-User-Id": "0123456789abcdef0123456789abcdef",
    "X-Remote-User-Name": "synthetic-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
    "X-Forwarded-Prefix": INGRESS_PREFIX,
}

#: How often the background loops run here, in place of every 2 s to 6 h.
SHORT = dt.timedelta(milliseconds=200)
#: How long the server is left running, idle, after it has been used.
LEFT_RUNNING = 3.0
#: The longest the scheduled and swept jobs get to finish.
JOBS_WAIT = 20.0

pytestmark = pytest.mark.usefixtures("not_set_up")


# ---------------------------------------------------------------- fixtures


def _clear(url: str) -> None:
    """Empty every table of the shared PostgreSQL database."""

    async def run() -> None:
        engine = create_engine(url)
        try:
            await migrate.upgrade_async(engine)
            await clear(engine, accounts=True)
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    if request.param == "sqlite":
        yield f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
        return
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    _clear(PG_URL)
    yield PG_URL
    _clear(PG_URL)


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


@pytest.fixture(autouse=True)
def short_intervals(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's worker, scheduler, retention and sweeps, each running every ``SHORT``."""
    monkeypatch.setattr(app_module, "Worker", functools.partial(Worker, poll_every=SHORT))
    monkeypatch.setattr(app_module, "Scheduler", functools.partial(Scheduler, interval=SHORT))
    monkeypatch.setattr(app_module, "JobRetention", functools.partial(JobRetention, every=SHORT))
    monkeypatch.setattr(
        app_module,
        "StagingSweep",
        functools.partial(StagingSweep, after_start=SHORT, every=SHORT),
    )
    monkeypatch.setattr(app_module, "TrashSweep", functools.partial(TrashSweep, every=SHORT))


class Outbound:
    """Every attempt to reach out, but to the test database: recorded, then refused.

    Only the PostgreSQL test database's host may be looked up and connected
    to. Anything else is written to ``seen`` and refused. A program may start
    only to print its version; any other is written to ``seen`` and not
    started, since what a program does on the network cannot be seen here.
    """

    def __init__(self, database_url: str) -> None:
        host = httpx.URL(database_url.replace("+psycopg", "")).host if "://" in database_url else ""
        self.allowed = {host} if database_url.startswith("postgresql") else set()
        self.seen: list[str] = []
        self.versions: list[list[str]] = []

    def connect(self, address: Any) -> None:
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in self.allowed:
            self.seen.append(f"connect {address!r}")
            raise ConnectionRefusedError(errno.ECONNREFUSED, f"refused by the test: {address!r}")

    def lookup(self, kind: str, host: Any) -> None:
        if host is not None and host not in self.allowed:
            self.seen.append(f"{kind} {host!r}")
            raise socket.gaierror(socket.EAI_NONAME, f"refused by the test: {host!r}")

    def http(self, request: httpx.Request) -> None:
        self.seen.append(f"http {request.method} {request.url}")
        raise httpx.ConnectError("refused by the test", request=request)

    def launch(self, args: Any) -> None:
        argv = [os.fspath(a) for a in args] if isinstance(args, (list, tuple)) else [str(args)]
        if argv[-1:] in (["-version"], ["--version"]):
            self.versions.append(argv)
            return
        self.seen.append(f"run {argv!r}")
        raise PermissionError(errno.EACCES, f"refused by the test: {argv[0]!r}")


@pytest.fixture
def outbound(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Outbound:
    """Socket connections, name lookups, httpx requests and new processes, refused."""
    seen = Outbound(database_url)
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_gethostbyname = socket.gethostbyname
    real_gethostbyname_ex = socket.gethostbyname_ex
    real_sync_send = httpx.Client.send
    real_popen_init = subprocess.Popen.__init__

    def connect(self: socket.socket, address: Any) -> None:
        seen.connect(address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        try:
            seen.connect(address)
        except ConnectionRefusedError:
            return errno.ECONNREFUSED
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kw: Any) -> Any:
        seen.lookup("lookup", host)
        return real_getaddrinfo(host, *args, **kw)

    def gethostbyname(host: str) -> str:
        seen.lookup("gethostbyname", host)
        return real_gethostbyname(host)

    def gethostbyname_ex(host: str) -> Any:
        seen.lookup("gethostbyname_ex", host)
        return real_gethostbyname_ex(host)

    async def send(self: httpx.AsyncClient, request: httpx.Request, **kw: Any) -> httpx.Response:
        seen.http(request)
        raise AssertionError("unreachable")

    def sync_send(self: httpx.Client, request: httpx.Request, **kw: Any) -> httpx.Response:
        if isinstance(self, TestClient):  # the test's own requests, which reach the app in memory
            return real_sync_send(self, request, **kw)
        seen.http(request)
        raise AssertionError("unreachable")

    def popen_init(self: subprocess.Popen[Any], args: Any, *rest: Any, **kw: Any) -> None:
        seen.launch(args)
        real_popen_init(self, args, *rest, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "gethostbyname", gethostbyname)
    monkeypatch.setattr(socket, "gethostbyname_ex", gethostbyname_ex)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx.Client, "send", sync_send)
    monkeypatch.setattr(subprocess.Popen, "__init__", popen_init)
    return seen


# ---------------------------------------------------------------- the server


def make_app(tmp_path: Path, url: str, *, app_mode: bool) -> FastAPI:
    """A new app on the database at ``url``, migrated to head."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    settings = Settings(
        data_dir=data,
        work_dir=tmp_path / "work",
        database=DatabaseSettings(url=url),
        home_assistant=HomeAssistantSettings(enabled=app_mode),
    )
    migrate.upgrade("head", settings)
    app = create_app(settings)
    # Streams end after a second, so a plain GET reads one to its end.
    app.state.event_stream_policy = StreamPolicy(
        max_age=dt.timedelta(seconds=1), recheck_every=dt.timedelta(milliseconds=300)
    )
    return app


def client_for(app: FastAPI, *, app_mode: bool) -> TestClient:
    """The app's test client: through Ingress in app mode, as the Supervisor sends it."""
    if not app_mode:
        return TestClient(app, base_url="http://localhost")
    client = TestClient(app, base_url="http://localhost", client=(SUPERVISOR_ADDRESS, 50000))
    client.headers.update(INGRESS_HEADERS)
    return client


def in_db[T](url: str, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run ``work(db)`` on the database at ``url``, outside any request, and commit."""

    async def run() -> T:
        engine = create_engine(url)
        try:
            async with engine.connect() as conn:
                await immediate(conn)  # SQLite: read, then write, beside the app's writers
                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    result = await work(db)
                    await db.commit()
                    return result
        finally:
            await engine.dispose()

    return asyncio.run(run())


def ok(response: httpx.Response) -> Any:
    assert response.is_success, f"{response.request.method} {response.request.url}: {response.text}"
    return response.json() if response.content else None


def get(client: TestClient, path: str, **params: Any) -> Any:
    return ok(client.get(API + path, params=params))


def wizard(client: TestClient, app: FastAPI) -> None:
    """The setup wizard's first step, then signing out and in again."""
    assert "password_rule" in get(client, "/setup")  # setup is open: the form
    token = app.state.setup.issue_token()
    made = client.post(
        f"{API}/setup", json={"token": token, "username": USERNAME, "password": PASSWORD}
    )
    assert made.status_code == 201, made.text
    ok(client.post(f"{API}/auth/sign-out"))
    assert client.get(f"{API}/auth/session").status_code == 401
    ok(client.post(f"{API}/auth/sign-in", json={"username": USERNAME, "password": PASSWORD}))


def first_library(client: TestClient, root: Path, name: str) -> tuple[int, int]:
    """The wizard's second step, as the UI makes it: a local storage instance, then the library."""
    root.mkdir(parents=True, exist_ok=True)
    storage = ok(
        client.post(
            f"{API}/plugins/instances",
            json={
                "kind": "storage",
                "plugin": "local",
                "name": name,
                "config": {"root": str(root)},
            },
        )
    )
    library = ok(
        client.post(f"{API}/libraries", json={"name": name, "storage_instance_id": storage["id"]})
    )
    return storage["id"], library["id"]


def seed_performances(url: str, library_id: int) -> tuple[int, int]:
    """A published performance to browse, and one deleted 31 days ago for the trash sweep."""

    async def work(db: AsyncSession) -> tuple[int, int]:
        shown = Performance(
            library_id=library_id,
            state=PerformanceState.PUBLISHED,
            title="Synthetic Set",
            performer="Synthetic Performer",
            performed_on=dt.date(2026, 1, 2),
        )
        old = dt.datetime.now(dt.UTC) - dt.timedelta(days=31)
        trashed = Performance(
            library_id=library_id, state=PerformanceState.DELETED, title="Old", deleted_at=old
        )
        db.add_all([shown, trashed])
        await db.flush()
        return shown.id, trashed.id

    return in_db(url, work)


def make_schedules_due(url: str) -> None:
    """Every enabled schedule due now, so the scheduler queues it at its next tick."""

    async def work(db: AsyncSession) -> None:
        past = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
        await db.execute(update(Schedule).where(Schedule.enabled).values(next_run_at=past))

    in_db(url, work)


def wait_for_jobs(client: TestClient, kinds: set[str]) -> list[dict[str, Any]]:
    """The jobs, once one of each kind has finished, and nothing is queued or running."""
    deadline = time.monotonic() + JOBS_WAIT
    while True:
        jobs = get(client, "/jobs", limit=100)["items"]
        finished = {j["kind"] for j in jobs if j["status"] not in ("queued", "running")}
        active = [j for j in jobs if j["status"] in ("queued", "running")]
        if kinds <= finished and not active:
            return jobs
        assert time.monotonic() < deadline, f"jobs still to finish: {jobs}"
        time.sleep(0.1)


def use(client: TestClient, url: str, tmp_path: Path, *, app_mode: bool) -> None:
    """Use the server as the UI does, asking for nothing that reaches out."""
    storage_id, library_id = first_library(client, tmp_path / "library", "Synthetic Sets")
    shown, _ = seed_performances(url, library_id)

    # Every read-only page the UI calls, but the two that are checks of their own.
    get(client, "/system/health")
    get(client, "/system/diagnostics")
    assert client.get(f"{API}/setup").status_code == 404  # done, or none in app mode
    get(client, "/auth/session")
    get(client, "/auth/keys")
    get(client, "/audit-log")
    get(client, "/settings")
    # Made from a template the build may not have written: either way, a file read.
    client.get(f"{API}/bookmarklet", params={"origin": "http://localhost"})
    get(client, "/plugins")
    instances = get(client, "/plugins/instances")["items"]
    assert {i["plugin"] for i in instances} == {"youtube", "local"}
    for instance in instances:
        get(client, f"/plugins/instances/{instance['id']}")
    if not app_mode:  # outside Home Assistant it looks nowhere; inside, it is a search
        assert get(client, "/plugins/music-assistant/found") == {"searched": False, "items": []}
    get(client, "/libraries")
    library = get(client, f"/libraries/{library_id}")
    get(client, f"/libraries/{library_id}/check-schedule")
    get(client, "/ingest/import-roots")
    get(client, "/subscriptions")
    get(client, "/performances")
    get(client, "/performances", q="Synthetic", sort="performed")
    get(client, f"/performances/{shown}")
    get(client, f"/performances/{shown}/tracklists")
    assert client.get(f"{API}/performances/{shown}/artwork").status_code == 404
    ok(client.get(f"{API}/openapi.json"))
    stream = client.get(f"{API}/events", headers={"Accept": "text/event-stream"})
    assert stream.status_code == 200, stream.text
    assert "event: ready" in stream.text

    # Edits that name no remote service.
    key = ok(client.post(f"{API}/auth/keys", json={"name": "Synthetic key"}))
    ok(client.delete(f"{API}/auth/keys/{key['id']}"))
    ok(client.patch(f"{API}/plugins/instances/{storage_id}", json={"name": "Synthetic Storage"}))
    ok(client.patch(f"{API}/libraries/{library_id}", json={"name": "Synthetic Sets Renamed"}))
    ok(client.post(f"{API}/libraries/layout-preview", json={"path_layout": library["path_layout"]}))
    ok(
        client.put(
            f"{API}/libraries/{library_id}/check-schedule",
            json={"enabled": True, "cron": "0 4 * * *", "timezone": "UTC"},
        )
    )
    ok(client.patch(f"{API}/performances/{shown}", json={"title": "Synthetic Set, Edited"}))
    first_library(client, tmp_path / "second", "Synthetic Second")

    # Work for the worker: the scheduled check, and the purge the trash sweep queues.
    make_schedules_due(url)
    jobs = wait_for_jobs(client, {"library.check", "performance.purge"})
    assert {(j["kind"], j["status"]) for j in jobs} >= {
        ("library.check", "succeeded"),
        ("performance.purge", "succeeded"),
    }
    for job in jobs:
        get(client, f"/jobs/{job['id']}")
        ok(client.get(f"{API}/jobs/{job['id']}/log"))
    get(client, "/audit-log")
    get(client, "/system/diagnostics")


# ---------------------------------------------------------------- nothing unasked


@pytest.mark.parametrize("app_mode", [False, True], ids=["standalone", "home-assistant"])
def test_a_server_set_up_used_and_left_running_reaches_out_to_nothing(
    tmp_path: Path, database_url: str, outbound: Outbound, app_mode: bool
):
    app = make_app(tmp_path, database_url, app_mode=app_mode)
    with client_for(app, app_mode=app_mode) as client:
        if not app_mode:
            wizard(client, app)
        use(client, database_url, tmp_path, app_mode=app_mode)
        time.sleep(LEFT_RUNNING)  # the worker, the scheduler and the sweeps, idle
        assert get(client, "/system/health")["status"] == "ok"
        # The source's health check never ran: the library check ran the storage's (ARC-5).
        assert get(client, f"/plugins/instances/{_youtube(client)}")["health"] is None
    assert outbound.seen == []


# ---------------------------------------------------------------- what is asked for


def _youtube(client: TestClient) -> int:
    (source,) = get(client, "/plugins/instances", kind="source")["items"]
    assert source["plugin"] == "youtube"
    return source["id"]


def _health_check(client: TestClient) -> None:
    result = ok(client.post(f"{API}/plugins/instances/{_youtube(client)}/health"))
    assert result["health"]["status"] != "ok", result  # the sidecar did not answer


def _downloader(client: TestClient) -> None:
    parts = get(client, f"/plugins/instances/{_youtube(client)}/downloader")["items"]
    (sidecar,) = [p for p in parts if p["id"] == "pot-sidecar"]
    assert sidecar["status"] != "ok", sidecar


def _music_assistant(client: TestClient) -> None:
    assert get(client, "/plugins/music-assistant/found") == {"searched": True, "items": []}


#: What an operator asks for, the mode it is asked in, and what it reaches out to.
ASKED = {
    "health-check": (_health_check, False, "http GET http://127.0.0.1:4416/ping"),
    "downloads-with": (_downloader, False, "http GET http://127.0.0.1:4416/ping"),
    "music-assistant": (_music_assistant, True, "http GET http://172.30.32.1:8095/info"),
}


@pytest.mark.parametrize("asked", list(ASKED))
def test_what_an_operator_asks_for_is_what_reaches_out(
    tmp_path: Path, database_url: str, outbound: Outbound, asked: str
):
    ask, app_mode, reaches = ASKED[asked]
    app = make_app(tmp_path, database_url, app_mode=app_mode)
    with client_for(app, app_mode=app_mode) as client:
        if not app_mode:
            wizard(client, app)
        first_library(client, tmp_path / "library", "Synthetic Sets")
        assert outbound.seen == []
        ask(client)
        assert reaches in outbound.seen

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Requests while another connection holds SQLite's write lock (#164, ADR-0002).

The job worker takes the write lock for every lease, heartbeat, progress
update and completion. On SQLite a deferred transaction that has read cannot
then write while another connection holds that lock: it fails at once with
``database is locked``, without waiting for the busy timeout. So a request
must either take the lock before it reads (a write request's ``IMMEDIATE``
transactions) or end its read before it writes (an actor source on a read
request), and in both cases wait for the lock rather than fail.

Each test holds the lock from a connection of its own, as the worker would,
and releases it after ``HOLD`` seconds, well within the 5 s busy timeout. A
request that writes must wait and then succeed; one that has nothing to write
must answer without waiting. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.setup import create_administrator
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine

USERNAME = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
#: How long another connection holds the write lock.
HOLD = 0.6
#: A request that waited for the lock took at least this long.
WAITED = HOLD - 0.15


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    (tmp_path / "data").mkdir()
    return tmp_path / "data" / "boardtape.db"


@pytest.fixture
def app(tmp_path: Path, database: Path) -> FastAPI:
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{database}")
    )
    migrate.upgrade("head", settings)

    async def administrator() -> None:
        engine = create_engine(settings.database_url)
        try:
            async with AsyncSession(engine) as db:
                await create_administrator(db, USERNAME, PASSWORD)
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.run(administrator())
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="http://localhost") as c:
        yield c


@contextmanager
def lock_held(database: Path, seconds: float = HOLD) -> Iterator[None]:
    """Hold the database's write lock from a connection of its own, for ``seconds``.

    The lock is taken before the block runs and released from another thread
    while it runs, so a request in the block that waits for the lock gets it.
    """
    conn = sqlite3.connect(database, timeout=5, isolation_level=None, check_same_thread=False)
    conn.execute("BEGIN IMMEDIATE")
    released = threading.Timer(seconds, lambda: conn.execute("COMMIT"))
    released.start()
    try:
        yield
    finally:
        released.join()
        conn.close()


def run(database: Path, sql: str, *params: object) -> list[tuple[object, ...]]:
    with sqlite3.connect(database, timeout=5) as conn:
        return conn.execute(sql, params).fetchall()


def an_hour_ago() -> str:
    """An ``updated_at``-style UTC time an hour back, as the schema stores it."""
    then = dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
    return then.replace(tzinfo=None).isoformat(sep=" ")


def sign_in(client: TestClient) -> None:
    r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 204, r.text


def timed(call):
    began = time.monotonic()
    response = call()
    return response, time.monotonic() - began


def test_a_write_request_waits_for_the_lock_instead_of_failing(client: TestClient, database: Path):
    """Signing in reads the user, then writes a session: it begins IMMEDIATE and waits."""
    with lock_held(database):
        r, took = timed(
            lambda: client.post(
                "/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD}
            )
        )
    assert r.status_code == 204, r.text
    assert took >= WAITED, "the sign-in did not wait for the lock"
    assert run(database, "SELECT count(*) FROM sessions") == [(1,)]


def test_a_read_request_that_records_a_sessions_use_waits_for_the_lock(
    client: TestClient, database: Path
):
    sign_in(client)
    run(database, "UPDATE sessions SET last_used_at = ?", an_hour_ago())
    (before,) = run(database, "SELECT last_used_at FROM sessions")
    with lock_held(database):
        r, took = timed(lambda: client.get("/api/v1/auth/session"))
    assert r.status_code == 200, r.text
    assert took >= WAITED, "the use was recorded without waiting for the lock"
    (after,) = run(database, "SELECT last_used_at FROM sessions")
    assert after > before


def test_a_read_request_that_records_a_keys_use_waits_for_the_lock(
    client: TestClient, database: Path
):
    sign_in(client)
    r = client.post("/api/v1/auth/keys", json={"name": "synthetic script"})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    client.cookies.clear()
    with lock_held(database):
        r, took = timed(
            lambda: client.get("/api/v1/libraries", headers={"Authorization": f"Bearer {key}"})
        )
    assert r.status_code == 200, r.text
    assert took >= WAITED, "the use was recorded without waiting for the lock"
    assert run(database, "SELECT count(*) FROM api_keys WHERE last_used_at IS NOT NULL") == [(1,)]


def test_a_read_request_with_nothing_to_record_takes_no_lock(client: TestClient, database: Path):
    """The session was used just now, so the request only reads: it does not wait."""
    sign_in(client)
    with lock_held(database, seconds=3):
        r, took = timed(lambda: client.get("/api/v1/auth/session"))
    assert r.status_code == 200, r.text
    assert took < 2, "a read waited for the write lock"


def test_an_ended_session_is_deleted_once_the_lock_is_free(client: TestClient, database: Path):
    sign_in(client)
    run(database, "UPDATE sessions SET expires_at = ?", an_hour_ago())
    with lock_held(database):
        r, took = timed(lambda: client.get("/api/v1/auth/session"))
    assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated")
    assert took >= WAITED
    assert run(database, "SELECT count(*) FROM sessions") == [(0,)]

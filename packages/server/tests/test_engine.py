# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""ADR-0002 SQLite connection policy, the UTC column type (ADR-0017), hidden parameters (SEC-7)."""

import ast
import asyncio
import logging
import os
import threading
import time
import traceback
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError, StatementError
from sqlalchemy.ext.asyncio import create_async_engine

from boardtape.db import engine as engine_module
from boardtape.db.engine import (
    BUSY_TIMEOUT_MS,
    SQLITE_PRAGMAS,
    create_engine,
    ensure_sqlite_parent_dir,
    immediate,
    is_write_lock_error,
    sqlite_file,
)
from boardtape.db.types import UTCDateTime


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path / 'policy.db'}"


async def test_pragmas_applied(db_url: str):
    engine = create_engine(db_url)
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
            assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar() == 5000
            assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 1
    finally:
        await engine.dispose()


async def test_foreign_keys_enforced(db_url: str):
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE p (id INTEGER PRIMARY KEY)"))
            await conn.execute(
                text("CREATE TABLE c (id INTEGER PRIMARY KEY, p_id INTEGER REFERENCES p(id))")
            )
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            async with engine.begin() as conn:
                await conn.execute(text("INSERT INTO c (id, p_id) VALUES (1, 42)"))
    finally:
        await engine.dispose()


async def test_begin_immediate_takes_write_lock_up_front(db_url: str):
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, owner TEXT)"))
            await conn.execute(text("INSERT INTO jobs (id) VALUES (1)"))

        async with engine.connect() as first:
            first = await immediate(first)
            async with first.begin():
                # Only a read so far, but BEGIN IMMEDIATE already holds the write lock ...
                await first.execute(text("SELECT id FROM jobs WHERE owner IS NULL"))
                async with engine.connect() as second:
                    await second.execute(text("PRAGMA busy_timeout=50"))
                    await second.commit()  # the PRAGMA autobegan a deferred transaction
                    second = await immediate(second)
                    # ... so a second leaser waits, then fails cleanly before reading.
                    with pytest.raises(OperationalError, match="locked"):
                        async with second.begin():
                            pass
                    # Deferred readers are never blocked (WAL).
                    async with engine.connect() as reader:
                        rows = (await reader.execute(text("SELECT count(*) FROM jobs"))).scalar()
                        assert rows == 1
                await first.execute(text("UPDATE jobs SET owner = 'w1' WHERE id = 1"))
    finally:
        await engine.dispose()


async def test_only_a_lock_error_is_a_write_lock_error(db_url: str):
    """Told apart by SQLite's result code: other errors share the class ``OperationalError``."""
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE t (id INTEGER)"))
        insert = text("INSERT INTO t VALUES (1)")
        async with engine.connect() as holder, engine.connect() as waiter:
            await waiter.execute(text("PRAGMA busy_timeout=50"))
            await waiter.commit()
            await immediate(holder)
            async with holder.begin():
                with pytest.raises(OperationalError) as waited_out:
                    await waiter.execute(insert)
        async with engine.connect() as reader:
            await reader.execute(text("SELECT id FROM t"))
            async with engine.begin() as writer:
                await writer.execute(insert)
            with pytest.raises(OperationalError) as stale:  # SQLITE_BUSY_SNAPSHOT
                await reader.execute(insert)
        async with engine.connect() as conn:
            with pytest.raises(OperationalError) as no_table:
                await conn.execute(text("SELECT id FROM missing"))
    finally:
        await engine.dispose()
    assert is_write_lock_error(waited_out.value)
    assert is_write_lock_error(stale.value)
    assert not is_write_lock_error(no_table.value)
    # Another driver's error, whatever its text, and an error from no database.
    assert not is_write_lock_error(OperationalError("", None, Exception("database is locked")))
    assert not is_write_lock_error(RuntimeError("database is locked"))


async def test_concurrent_leases_never_double_claim(db_url: str):
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, owner TEXT)"))
            for i in range(40):
                await conn.execute(text("INSERT INTO jobs (id) VALUES (:i)"), {"i": i})

        async def worker(name: str) -> list[int]:
            claimed: list[int] = []
            while True:
                async with engine.connect() as conn:
                    conn = await immediate(conn)
                    async with conn.begin():
                        row = (
                            await conn.execute(
                                text("SELECT id FROM jobs WHERE owner IS NULL ORDER BY id LIMIT 1")
                            )
                        ).first()
                        if row is None:
                            return claimed
                        await conn.execute(
                            text("UPDATE jobs SET owner = :o WHERE id = :i"),
                            {"o": name, "i": row[0]},
                        )
                        claimed.append(row[0])

        results = await asyncio.gather(*(worker(f"w{n}") for n in range(4)))
        flat = [job for claimed in results for job in claimed]
        assert sorted(flat) == list(range(40))  # every job exactly once
    finally:
        await engine.dispose()


async def test_immediate_marks_sqlite_connections():
    engine = create_engine("sqlite+aiosqlite://")
    try:
        async with engine.connect() as conn:
            marked = await immediate(conn)
            assert marked.sync_connection is not None
            assert marked.sync_connection.get_execution_options()["sqlite_begin"] == "IMMEDIATE"
    finally:
        await engine.dispose()


async def test_immediate_sticks_for_every_later_transaction(db_url: str):
    """immediate() marks the connection, not just its next transaction."""
    engine = create_engine(db_url)
    try:
        statements = _record_statements(engine)
        async with engine.connect() as conn:
            conn = await immediate(conn)
            for n in range(1, 3):
                async with conn.begin():
                    pass
                assert conn.sync_connection is not None
                assert conn.sync_connection.get_execution_options()["sqlite_begin"] == "IMMEDIATE"
                # What actually reached SQLite, not just the option we set.
                assert [s for s in statements if s.startswith("BEGIN")] == ["BEGIN IMMEDIATE"] * n
    finally:
        await engine.dispose()


async def test_vacuum_under_autocommit(db_url: str):
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY)"))
        async with engine.connect() as conn:
            auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await auto.execute(text("VACUUM"))  # fails inside BEGIN
        # the policy still applies to ordinary connections afterwards
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO t (id) VALUES (1)"))
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM t"))).scalar() == 1
    finally:
        await engine.dispose()


def _record_statements(engine) -> list[str]:
    statements: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record(_conn, _cursor, statement, *_args) -> None:
        statements.append(statement.strip().upper())

    return statements


async def test_engine_wide_autocommit_sends_no_begin(db_url: str):
    """create_engine(isolation_level="AUTOCOMMIT") is detected without an execution option.

    _is_autocommit reads a private SQLAlchemy attribute for this case; this test
    fails if an upgrade renames it.
    """
    engine = create_engine(db_url, isolation_level="AUTOCOMMIT")
    statements = _record_statements(engine)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY)"))
            await conn.execute(text("VACUUM"))  # fails inside BEGIN
            assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 1
    finally:
        await engine.dispose()
    assert "VACUUM" in statements
    assert not [s for s in statements if s.startswith("BEGIN")]

    # Control: the same listener does see the policy's BEGIN on an ordinary engine.
    engine = create_engine(db_url)
    statements = _record_statements(engine)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()
    assert "BEGIN" in statements


async def _dbapi_isolation_level(conn) -> object:
    raw = await conn.get_raw_connection()
    assert raw.dbapi_connection is not None
    return raw.dbapi_connection.isolation_level


async def test_isolation_level_none_on_every_checkout(db_url: str):
    """The driver must never emit its own implicit BEGIN, even on a reused connection."""
    engine = create_engine(db_url, pool_size=1, max_overflow=0)
    try:
        async with engine.connect() as conn:
            assert await _dbapi_isolation_level(conn) is None
            await conn.execute(text("SELECT 1"))
            await conn.commit()
        # Returned to the pool: SQLAlchemy resets the DBAPI isolation level ("").
        for options in ({}, {"isolation_level": "AUTOCOMMIT"}, {}):
            async with engine.connect() as conn:
                conn = await conn.execution_options(**options)
                assert await _dbapi_isolation_level(conn) is None
                await conn.execute(text("SELECT 1"))
                await conn.commit()
    finally:
        await engine.dispose()


async def test_foreign_keys_off_engine(db_url: str):
    engine = create_engine(db_url, foreign_keys=False)
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 0
            assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
    finally:
        await engine.dispose()


def test_ensure_sqlite_parent_dir(tmp_path: Path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'a' / 'b' / 'x.db'}"
    assert sqlite_file(url) == tmp_path / "a" / "b" / "x.db"
    ensure_sqlite_parent_dir(url)
    assert (tmp_path / "a" / "b").is_dir()
    for url in ("sqlite+aiosqlite://", "sqlite+aiosqlite:///:memory:", "postgresql+psycopg://h/db"):
        assert sqlite_file(url) is None
        ensure_sqlite_parent_dir(url)  # no-op


PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
async def test_postgres_engine_skips_sqlite_policy():
    engine = create_engine(PG_URL)
    statements = _record_statements(engine)
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT 1"))).scalar() == 1
            same = await immediate(conn)
            assert same is conn  # Postgres leases use SKIP LOCKED, not BEGIN IMMEDIATE
            assert conn.sync_connection is not None
            assert "sqlite_begin" not in conn.sync_connection.get_execution_options()
            await conn.commit()  # end the autobegun transaction before an explicit one
            async with conn.begin():
                await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()
    assert not [s for s in statements if s.startswith(("PRAGMA", "BEGIN"))]
    # No listeners beyond the ones SQLAlchemy itself installs on a plain engine
    # (the dialect registers its own pool "connect" hook): connect/checkout are
    # pool events, begin is an engine event.
    plain = create_async_engine(PG_URL)
    try:

        def counts(sync_engine) -> tuple[int, int, int]:
            pool = sync_engine.pool.dispatch
            return (
                len(list(pool.connect)),
                len(list(pool.checkout)),
                len(list(sync_engine.dispatch.begin)),
            )

        assert counts(engine.sync_engine) == counts(plain.sync_engine)
    finally:
        await plain.dispose()


class _FakeAsyncEngine:
    """Stands in for an AsyncEngine of any dialect (no Postgres driver is needed)."""

    def __init__(self, dialect: str) -> None:
        self.dialect = type("Dialect", (), {"name": dialect})()
        self.sync_engine = object()


@pytest.mark.parametrize(("dialect", "policy"), [("postgresql", False), ("sqlite", True)])
def test_only_sqlite_engines_get_the_policy(
    monkeypatch: pytest.MonkeyPatch, dialect: str, policy: bool
):
    """Without Postgres: create_engine() installs the policy for SQLite alone."""
    installed: list[object] = []
    fake = _FakeAsyncEngine(dialect)
    monkeypatch.setattr(engine_module, "create_async_engine", lambda *_a, **_k: fake)
    monkeypatch.setattr(engine_module, "install_sqlite_policy", lambda e, **_k: installed.append(e))
    assert create_engine(f"{dialect}://unused") is fake
    assert installed == ([fake] if policy else [])


async def test_immediate_is_a_no_op_off_sqlite():
    class Conn:
        class dialect:
            name = "postgresql"

        async def execution_options(self, **_kw):
            raise AssertionError("a non-SQLite connection must not be marked")

    conn = Conn()
    assert await immediate(conn) is conn  # type: ignore[arg-type]


# ---- connect-time pragmas ---------------------------------------------------------


class _FakeClock:
    """time.monotonic/time.sleep for engine_module: sleeping advances the clock."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds
        self.slept += seconds
        # A retry loop without a deadline would spin forever: fail fast instead.
        assert self.slept <= BUSY_TIMEOUT_MS / 1000 + 1, "retried past the busy timeout"


class _LockedCursor:
    """Raises ``database is locked`` ``locked`` times, then succeeds (or never, if None)."""

    def __init__(self, locked: int | None, message: str = "database is locked") -> None:
        self.locked = locked
        self.message = message
        self.calls: list[str] = []

    def execute(self, sql: str) -> None:
        self.calls.append(sql)
        if self.locked is None or len(self.calls) <= self.locked:
            raise OperationalError(sql, None, Exception(self.message))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    fake = _FakeClock()
    monkeypatch.setattr(engine_module, "time", fake)
    return fake


def test_pragma_retries_while_the_database_is_locked(clock: _FakeClock):
    cursor = _LockedCursor(locked=3)
    engine_module._execute_pragma(cursor, "PRAGMA journal_mode=WAL")
    assert cursor.calls == ["PRAGMA journal_mode=WAL"] * 4
    assert 0 < clock.slept < 1  # short sleeps between tries, not the whole timeout


def test_pragma_gives_up_at_the_busy_timeout(clock: _FakeClock):
    cursor = _LockedCursor(locked=None)
    with pytest.raises(OperationalError, match="database is locked"):
        engine_module._execute_pragma(cursor, "PRAGMA journal_mode=WAL")
    assert clock.slept == pytest.approx(BUSY_TIMEOUT_MS / 1000, abs=0.1)
    assert len(cursor.calls) > 10


def test_pragma_does_not_retry_other_errors(clock: _FakeClock):
    cursor = _LockedCursor(locked=None, message="disk I/O error")
    with pytest.raises(OperationalError, match="disk I/O error"):
        engine_module._execute_pragma(cursor, "PRAGMA journal_mode=WAL")
    assert len(cursor.calls) == 1 and clock.slept == 0


@pytest.mark.parametrize("foreign_keys", [True, False])
async def test_busy_timeout_is_set_before_the_other_pragmas(
    db_url: str, monkeypatch: pytest.MonkeyPatch, foreign_keys: bool
):
    """busy_timeout first, so the WAL switch (and foreign_keys) wait for the lock too."""
    executed: list[str] = []
    real = engine_module._execute_pragma

    def spy(cursor, pragma: str) -> None:
        executed.append(pragma)
        real(cursor, pragma)

    monkeypatch.setattr(engine_module, "_execute_pragma", spy)
    engine = create_engine(db_url, foreign_keys=foreign_keys)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()
    assert executed == [
        f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}",
        "PRAGMA journal_mode=WAL",
        f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}",
    ]
    assert executed[:2] == list(SQLITE_PRAGMAS)


# ---- failed connects leave no thread behind ------------------------------------------


class _SlowStopLog:
    """Stands in for aiosqlite's logger: delays the worker thread's final stop."""

    def __init__(self, delay: float) -> None:
        self.delay = delay

    def debug(self, message: str, *args: object) -> None:
        if args and getattr(args[0], "__name__", "") == "close_and_stop":
            time.sleep(self.delay)


def test_failed_sqlite_connect_finishes_its_thread_before_returning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Before: "Event loop is closed" in aiosqlite's worker thread (flaky on Linux CI).

    aiosqlite stops its thread after a failed connect without waiting for it;
    when asyncio.run() returned first, the thread could no longer report to the
    closed loop. The worker is slowed down here so the race always happens.
    """
    import aiosqlite.core

    from boardtape.db import migrate

    errors: list[BaseException | None] = []
    monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))
    monkeypatch.setattr(aiosqlite.core, "LOG", _SlowStopLog(0.2))
    (tmp_path / "a-directory.db").mkdir()  # SQLite can't open a directory
    url = f"sqlite+aiosqlite:///{tmp_path / 'a-directory.db'}"
    before = set(threading.enumerate())
    with pytest.raises(OperationalError, match="unable to open database file"):
        asyncio.run(migrate.run_migration_work(url, lambda _conn: None))
    leftover = [t for t in threading.enumerate() if t not in before and t.is_alive()]
    for thread in leftover:
        thread.join(timeout=2)
    assert not leftover, "a worker thread outlived asyncio.run()"
    assert errors == []


def test_aiosqlite_connect_hook_is_not_forced_on_callers(tmp_path: Path):
    """A caller's own async_creator_fn wins over the thread-joining one."""
    calls: list[str] = []

    def creator(*args, **kwargs):
        import aiosqlite

        calls.append("mine")
        return aiosqlite.connect(*args, **kwargs)

    async def go() -> None:
        engine = create_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'x.db'}", connect_args={"async_creator_fn": creator}
        )
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        finally:
            await engine.dispose()

    asyncio.run(go())
    assert calls == ["mine"]


# ---- PostgreSQL connect arguments (no server needed) -----------------------------------


@pytest.fixture
def engine_kwargs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    seen: list[dict] = []

    def fake(url, **kwargs):
        seen.append(kwargs)
        return _FakeAsyncEngine(make_url(url).get_backend_name())

    monkeypatch.setattr(engine_module, "create_async_engine", fake)
    monkeypatch.delenv("PGCONNECT_TIMEOUT", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    return seen


def test_postgres_gets_connect_timeout_and_keepalives(engine_kwargs: list[dict]):
    create_engine("postgresql+psycopg://bt@db/bt")
    assert engine_kwargs[-1]["connect_args"] == {
        "connect_timeout": 10,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 3,
    }


def test_postgres_connect_args_never_override_the_users(
    engine_kwargs: list[dict], monkeypatch: pytest.MonkeyPatch
):
    create_engine("postgresql+psycopg://bt@db/bt?connect_timeout=3&keepalives_idle=60")
    args = engine_kwargs[-1]["connect_args"]
    assert "connect_timeout" not in args and "keepalives_idle" not in args  # the URL's apply
    assert args["keepalives"] == 1
    create_engine("postgresql+psycopg://bt@db/bt", connect_args={"keepalives_count": 9})
    assert engine_kwargs[-1]["connect_args"]["keepalives_count"] == 9
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "4")
    create_engine("postgresql+psycopg://bt@db/bt")
    assert "connect_timeout" not in engine_kwargs[-1]["connect_args"]
    create_engine("postgresql+psycopg://bt@db/bt?service=boardtape")
    assert "connect_args" not in engine_kwargs[-1]  # pg_service.conf decides


@pytest.mark.parametrize("url", ["postgresql+asyncpg://bt@db/bt", "mysql+aiomysql://bt@db/bt"])
def test_other_drivers_get_no_libpq_arguments(engine_kwargs: list[dict], url: str):
    create_engine(url)
    assert "connect_args" not in engine_kwargs[-1]


# ---- display_url -------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://bt:hunter2@db/bt",
        "postgresql+psycopg://bt@db/bt?password=hunter2",
        "postgresql+psycopg://bt@db/bt?sslpassword=hunter2&sslmode=require",
        "postgresql+psycopg://bt@db/bt?sslkey=/run/secrets/hunter2.key",
        "postgresql+psycopg://bt@db/bt?passfile=/hunter2&PASSWORD=hunter2",
        "postgresql+psycopg://bt@db/bt?api_token=hunter2&client_secret=hunter2",
        "postgresql+psycopg://bt@db/bt?password=hunter2&password=hunter2",
    ],
)
def test_display_url_hides_every_password(url: str):
    shown = engine_module.display_url(url)
    assert "hunter2" not in shown
    assert shown.startswith("postgresql+psycopg://bt")
    assert "***" in shown


def test_display_url_keeps_harmless_query_and_makes_sqlite_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    shown = engine_module.display_url("postgresql+psycopg://bt@db/bt?sslmode=require")
    assert shown == "postgresql+psycopg://bt@db/bt?sslmode=require"
    monkeypatch.chdir(tmp_path)
    shown = engine_module.display_url("sqlite+aiosqlite:///data/boardtape.db")
    assert shown == f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
    assert engine_module.display_url("sqlite+aiosqlite://") == "sqlite+aiosqlite://"


# ---- file modes ----------------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_new_database_and_directory_are_private(tmp_path: Path):
    old = os.umask(0o022)  # the usual umask, whatever the test runner's
    try:
        url = f"sqlite+aiosqlite:///{tmp_path / 'data' / 'bt.db'}"
        ensure_sqlite_parent_dir(url)

        async def write() -> None:
            engine = create_engine(url)
            try:
                async with engine.begin() as conn:
                    await conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY)"))
                    wal = tmp_path / "data" / "bt.db-wal"
                    assert wal.exists() and wal.stat().st_mode & 0o777 == 0o600
            finally:
                await engine.dispose()

        asyncio.run(write())
    finally:
        os.umask(old)
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "data" / "bt.db").stat().st_mode & 0o777 == 0o600


def test_existing_database_file_is_left_alone(tmp_path: Path):
    db = tmp_path / "bt.db"
    db.write_bytes(b"not touched")
    ensure_sqlite_parent_dir(f"sqlite+aiosqlite:///{db}")
    assert db.read_bytes() == b"not touched"


# ---------------------------------------------------------------- UTCDateTime


def _stamped() -> tuple[sa.MetaData, sa.Table]:
    metadata = sa.MetaData()
    table = sa.Table(
        "stamped",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("at", UTCDateTime(), nullable=True),
    )
    return metadata, table


async def _round_trip(url: str, values: list[datetime | None]) -> tuple[list, list]:
    """Write ``values``, then read them back through the type and as stored."""
    metadata, table = _stamped()
    engine = create_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(metadata.drop_all)
            await conn.run_sync(metadata.create_all)
            await conn.execute(table.insert(), [{"id": n, "at": v} for n, v in enumerate(values)])
        async with engine.connect() as conn:
            typed = (await conn.execute(sa.select(table.c.at).order_by(table.c.id))).scalars()
            raw = await conn.execute(text("SELECT at FROM stamped ORDER BY id"))
            result = list(typed), [row[0] for row in raw]
        async with engine.begin() as conn:
            await conn.run_sync(metadata.drop_all)
        return result
    finally:
        await engine.dispose()


PLUS_TWO = timezone(timedelta(hours=2), "synthetic +02")


async def test_utc_datetime_reads_back_aware_in_utc_on_sqlite(db_url: str):
    """SQLite drops offsets: without the type an aware value reads back naive."""
    written = datetime(2026, 3, 1, 12, 30, 15, 123456, tzinfo=PLUS_TWO)
    typed, raw = await _round_trip(db_url, [written, None])
    assert typed == [datetime(2026, 3, 1, 10, 30, 15, 123456, tzinfo=UTC), None]
    assert typed[0].tzinfo is UTC
    assert raw == ["2026-03-01 10:30:15.123456", None]  # stored in UTC, no offset


async def test_utc_datetime_orders_by_instant_on_sqlite(db_url: str):
    """Stored text sorts in time order even when the values were written in other zones."""
    metadata, table = _stamped()
    earlier = datetime(2026, 3, 1, 11, 0, tzinfo=PLUS_TWO)  # 09:00 UTC
    later = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(metadata.create_all)
            await conn.execute(table.insert(), [{"id": 1, "at": later}, {"id": 2, "at": earlier}])
            ordered = await conn.execute(sa.select(table.c.id).order_by(table.c.at))
            assert list(ordered.scalars()) == [2, 1]
            after = await conn.execute(
                sa.select(table.c.id).where(table.c.at > datetime(2026, 3, 1, 9, 30, tzinfo=UTC))
            )
            assert list(after.scalars()) == [1]
    finally:
        await engine.dispose()


async def test_utc_datetime_refuses_naive_values(db_url: str):
    metadata, table = _stamped()
    engine = create_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(metadata.create_all)
            with pytest.raises(StatementError, match="naive datetime"):
                await conn.execute(table.insert(), {"id": 1, "at": datetime(2026, 3, 1, 12, 0)})
    finally:
        await engine.dispose()


def test_utc_datetime_is_a_timezone_column():
    """On PostgreSQL that is TIMESTAMP WITH TIME ZONE; the type caches like a plain one."""
    from sqlalchemy.dialects import postgresql

    column_type = UTCDateTime()
    assert column_type.cache_ok is True
    impl = column_type.load_dialect_impl(postgresql.dialect())
    assert isinstance(impl, sa.DateTime) and impl.timezone is True
    assert impl.compile(dialect=postgresql.dialect()) == "TIMESTAMP WITH TIME ZONE"


@pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
async def test_utc_datetime_reads_back_aware_in_utc_on_postgres():
    written = datetime(2026, 3, 1, 12, 30, 15, 123456, tzinfo=PLUS_TWO)
    typed, _raw = await _round_trip(PG_URL, [written, None])
    assert typed == [datetime(2026, 3, 1, 10, 30, 15, 123456, tzinfo=UTC), None]
    assert typed[0].tzinfo is UTC


# ---- SEC-7: query parameters stay out of logs and errors ----------------------------

PARAMETERS_HIDDEN = "[SQL parameters hidden due to hide_parameters=True]"


@pytest.fixture(params=["sqlite", "postgresql"])
def any_db_url(request: pytest.FixtureRequest, db_url: str) -> str:
    if request.param == "sqlite":
        return db_url
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


async def test_query_parameters_reach_no_log_or_error(
    any_db_url: str, caplog: pytest.LogCaptureFixture
):
    """With ``database.echo`` on, a secret sent as a parameter is in no log record or error.

    The secret goes through a statement that works (so it really was sent), one the
    database refuses (a ``DBAPIError``) and one SQLAlchemy refuses before sending,
    for a missing parameter (a plain ``StatementError``). Both errors would
    otherwise quote the parameters they were given. A password typed into the
    sign-in form's username field is sent exactly like this, in the lookup by
    username (PRD-0001 SEC-7).
    """
    secret = f"sec7-parameter-{os.urandom(9).hex()}"
    caplog.set_level(logging.DEBUG, logger="sqlalchemy")
    engine = create_engine(any_db_url, echo=True)
    errors: list[BaseException] = []
    try:
        async with engine.connect() as conn:
            echoed = await conn.execute(sa.select(sa.bindparam("v", secret, type_=sa.String)))
            assert echoed.scalar() == secret
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError) as refused:
                await conn.execute(
                    text("SELECT * FROM sec7_no_such_table WHERE name = :name"), {"name": secret}
                )
            errors.append(refused.value)
        async with engine.connect() as conn:
            with pytest.raises(StatementError) as unsent:
                await conn.execute(text("SELECT :name, :missing"), {"name": secret})
            assert not isinstance(unsent.value, DBAPIError)
            errors.append(unsent.value)
    finally:
        await engine.dispose()

    for error in errors:
        assert secret not in str(error)
        assert secret not in "".join(traceback.format_exception(error))
        assert PARAMETERS_HIDDEN in str(error)
    logged = [logging.Formatter().format(r) for r in caplog.records]
    assert [line for line in logged if secret in line] == []
    assert any(line.endswith(PARAMETERS_HIDDEN) for line in logged), "echo logged statements"


def test_create_engine_refuses_to_show_parameters():
    with pytest.raises(ValueError, match="SEC-7"):
        create_engine("sqlite+aiosqlite://", hide_parameters=False)


#: SQLAlchemy's engine factories. Only ``boardtape.db.engine`` may call one, so
#: every engine the server makes hides its parameters.
_ENGINE_FACTORIES = frozenset(
    {"create_engine", "create_async_engine", "engine_from_config", "async_engine_from_config"}
)


def test_engines_are_made_only_by_the_factory():
    """No server module but ``db/engine.py`` makes an engine from SQLAlchemy directly."""
    source = Path(engine_module.__file__).parents[1]
    offenders: list[str] = []
    for path in sorted(source.rglob("*.py")):
        if path == Path(engine_module.__file__):
            continue
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sqlalchemy"):
                names = {alias.name for alias in node.names} & _ENGINE_FACTORIES
            elif isinstance(node, ast.Attribute) and node.attr in _ENGINE_FACTORIES:
                module = ast.unparse(node.value).split(".")[0]
                names = {node.attr} if module in ("sa", "sqlalchemy") else set()
            else:
                continue
            offenders += [f"{path.relative_to(source)}:{node.lineno} {name}" for name in names]
    assert offenders == []

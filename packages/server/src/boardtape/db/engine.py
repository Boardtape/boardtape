# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Async engine factory with the SQLite connection policy from ADR-0002.

Every SQLite connection gets:

- ``busy_timeout=5000``: a writer waits up to 5 s for the lock instead of failing
  at once with ``database is locked``;
- ``journal_mode=WAL``: readers (API, SSE) never block the writer;
- ``foreign_keys=ON``: SQLite only enforces foreign keys when asked. Migrations
  use an engine made with ``foreign_keys=False`` instead (see ``db.migrate``):
  batch mode rebuilds a table by dropping the original, and with foreign keys on
  that drop would fire ``ON DELETE CASCADE`` on every child row;
- ``isolation_level = None`` on the DBAPI connection, so the driver stops emitting
  its own implicit BEGIN and the ``begin`` hook below controls it. When a
  connection that used a per-connection ``execution_options(isolation_level=...)``
  (such as ``AUTOCOMMIT``) goes back to the pool, SQLAlchemy resets the DBAPI
  isolation level to the dialect default (``""``), which would bring the implicit
  BEGIN back; so the policy is applied again on every checkout, not only on
  connect.

Transactions start with a deferred ``BEGIN``. Connections marked with
``execution_options(sqlite_begin="IMMEDIATE")`` (see ``immediate()``) take the
write lock *before* their first read. Phase 1's job lease acquisition will run on
such a connection, so two workers can never select the same job and then collide
when upgrading to a write lock; there is no job code yet. Connections with
``execution_options(isolation_level="AUTOCOMMIT")`` get no ``BEGIN`` at all, so
statements that refuse to run in a transaction (``VACUUM``, some ``PRAGMA``\\ s)
work there. PostgreSQL uses ``SELECT ... FOR UPDATE SKIP LOCKED`` instead and none
of this applies to it.

A new SQLite database file is created private (``0600``; SQLite gives its
``-wal`` and ``-shm`` files the same mode) in a directory created ``0700``, by
``boardtape.private_files`` (PRD-0001 SEC-9).

PostgreSQL connections through psycopg get libpq's ``connect_timeout=10`` and TCP
keepalives (idle 30 s, then every 10 s, dead after 3 misses) unless the URL's
query (or ``PGCONNECT_TIMEOUT``, or a ``service``) sets them: without them a
paused or partitioned server hangs ``migrate`` and the app forever.

Every engine is made with ``hide_parameters=True`` (PRD-0001 SEC-7): a statement's
parameters can hold a secret, such as a password typed into the username field of
the sign-in form, so they appear in no ``database.echo`` log line and in no
``StatementError`` or ``DBAPIError`` message. The statement text is still shown.
Every engine the server makes comes from ``create_engine()`` here; a test checks
that nothing else calls SQLAlchemy's engine factories.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Awaitable
from contextlib import suppress
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ..private_files import create_private_file, make_private_dir

BUSY_TIMEOUT_MS = 5000
SQLITE_PRAGMAS = (
    f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}",  # first, so the pragmas below wait too
    "PRAGMA journal_mode=WAL",
)
SQLITE_BEGIN_OPTION = "sqlite_begin"
_BEGIN_MODES = {"DEFERRED", "IMMEDIATE", "EXCLUSIVE"}

#: libpq connection parameters added to psycopg connections the URL doesn't set.
POSTGRES_CONNECT_DEFAULTS: dict[str, int] = {
    "connect_timeout": 10,  # seconds to establish a connection
    "keepalives": 1,
    "keepalives_idle": 30,  # seconds of silence before the first probe
    "keepalives_interval": 10,  # seconds between probes
    "keepalives_count": 3,  # missed probes before the connection is dead
}
#: Query keys never shown in a database URL (besides ones naming a password,
#: secret or token): libpq's sslpassword/sslkey/passfile, any password=.
_SECRET_QUERY_KEYS = frozenset({"password", "sslpassword", "sslkey", "passfile"})
_SECRET_QUERY_WORDS = ("password", "secret", "token")
_REDACTED = "REDACTEDb7e1"  # plain letters: render_as_string() leaves it unquoted


def _is_autocommit(conn: Any) -> bool:
    level = conn.get_execution_options().get("isolation_level")
    if level is None:
        # Engine-wide create_engine(isolation_level=...). SQLAlchemy has no public
        # accessor for it (Connection._is_autocommit_isolation() reads the same
        # attribute); test_engine covers it so an upgrade that moves it fails loudly.
        level = getattr(conn.dialect, "_on_connect_isolation_level", None)
    return level == "AUTOCOMMIT"


def _execute_pragma(cursor: Any, pragma: str) -> None:
    """Run a connect-time pragma, retrying while the database is locked.

    Switching a *new* database file to WAL needs an exclusive lock. When two
    processes open it at once (two first migrations), each can hold the shared
    lock the other needs, and SQLite reports that deadlock as ``database is
    locked`` at once instead of waiting out ``busy_timeout``. Every pragma here is
    idempotent, so retry for up to the busy timeout; once the file is in WAL mode
    this never happens again. (The sleep blocks the event loop, but only during
    that first-open race.)
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            cursor.execute(pragma)
            return
        except Exception as exc:  # the driver's OperationalError, as adapted
            if "database is locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def install_sqlite_policy(engine: AsyncEngine, *, foreign_keys: bool = True) -> None:
    """Apply the ADR-0002 policy to every connection of ``engine``.

    ``foreign_keys`` is set when the connection is opened, outside any
    transaction (SQLite ignores the pragma inside one).
    """
    pragmas = (*SQLITE_PRAGMAS, f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        try:
            for pragma in pragmas:
                _execute_pragma(cursor, pragma)
        finally:
            cursor.close()

    @event.listens_for(engine.sync_engine, "checkout")
    def _on_checkout(dbapi_connection: Any, _record: Any, _proxy: Any) -> None:
        # After a per-connection isolation_level option (e.g. AUTOCOMMIT), the
        # pool resets the DBAPI isolation level to the dialect default
        # (pysqlite: ""), which re-enables implicit BEGINs.
        if dbapi_connection.isolation_level is not None:
            dbapi_connection.isolation_level = None

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn: Any) -> None:
        if _is_autocommit(conn):
            return
        mode = str(conn.get_execution_options().get(SQLITE_BEGIN_OPTION, "DEFERRED")).upper()
        if mode not in _BEGIN_MODES:
            raise ValueError(f"unsupported {SQLITE_BEGIN_OPTION}={mode!r}")
        conn.exec_driver_sql("BEGIN" if mode == "DEFERRED" else f"BEGIN {mode}")


def is_write_lock_error(exc: BaseException) -> bool:
    """Whether ``exc`` is SQLite's ``database is locked``: a writer that did not get the lock.

    Either it waited out ``busy_timeout`` behind another writer, or its deferred
    transaction could not be upgraded. Its transaction did nothing, and may well
    succeed if it is run again from the start. SQLAlchemy raises the same class
    for a missing table or a full disk, so this reads SQLite's result code, whose
    low byte is the same for every kind of ``SQLITE_BUSY``.

    Always False on PostgreSQL, where a writer waits for a row's lock as long as
    it takes: Boardtape sets no ``lock_timeout`` and never locks with ``NOWAIT``.
    """
    if not isinstance(exc, OperationalError):
        return False
    code = getattr(exc.orig, "sqlite_errorcode", None)
    return isinstance(code, int) and code & 0xFF == sqlite3.SQLITE_BUSY


def _postgres_connect_args(url: str, connect_args: dict[str, Any]) -> dict[str, Any]:
    """``connect_args`` plus the libpq defaults the URL and environment leave unset."""
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or parsed.get_driver_name() != "psycopg":
        return connect_args  # asyncpg & co. take other arguments
    if "service" in parsed.query or os.environ.get("PGSERVICE"):
        return connect_args  # pg_service.conf may set them; keyword arguments would win
    merged = dict(connect_args)
    for key, value in POSTGRES_CONNECT_DEFAULTS.items():
        if key in parsed.query or key in merged:
            continue
        if key == "connect_timeout" and os.environ.get("PGCONNECT_TIMEOUT"):
            continue
        merged[key] = value
    return merged


def _aiosqlite_connect(*args: Any, **kwargs: Any) -> Awaitable[Any]:
    """``aiosqlite.connect`` that leaves no worker thread behind when it fails.

    On a failed connect aiosqlite queues a stop for its worker thread and
    returns without waiting. If the event loop closes first (``asyncio.run``
    returning with the error), the thread then fails to report back to it:
    "Event loop is closed" in a thread nobody awaits. SQLAlchemy calls this
    through the dialect's ``async_creator_fn`` hook.
    """
    import aiosqlite

    connection = aiosqlite.connect(*args, **kwargs)
    thread = getattr(connection, "_thread", None)  # as SQLAlchemy's dialect does
    if isinstance(thread, threading.Thread):
        thread.daemon = True
    return _connect_or_join(connection, thread)


async def _connect_or_join(connection: Any, thread: threading.Thread | None) -> Any:
    try:
        return await connection
    except BaseException:
        if thread is not None and thread.ident is not None:
            # Closing a connection that never opened: the thread is done in
            # microseconds, and needs nothing from this loop to finish.
            thread.join(timeout=5)
        raise


def create_engine(url: str, *, foreign_keys: bool = True, **kwargs: Any) -> AsyncEngine:
    """Create an async engine; SQLite engines get the connection policy.

    ``foreign_keys=False`` is only for migrations (see the module docstring).
    It has no effect on other databases. PostgreSQL (psycopg) connections get
    ``POSTGRES_CONNECT_DEFAULTS`` where nothing else sets them. Query parameters
    are always hidden from logs and errors (SEC-7); ``hide_parameters=False`` is
    refused.
    """
    if not kwargs.setdefault("hide_parameters", True):
        raise ValueError("hide_parameters=False would put query parameters in logs (SEC-7)")
    connect_args = dict(kwargs.pop("connect_args", None) or {})
    if make_url(url).get_driver_name() == "aiosqlite" and "async_creator" not in kwargs:
        connect_args.setdefault("async_creator_fn", _aiosqlite_connect)
    connect_args = _postgres_connect_args(url, connect_args)
    if connect_args:
        kwargs["connect_args"] = connect_args
    engine = create_async_engine(url, **kwargs)
    if engine.dialect.name == "sqlite":
        install_sqlite_policy(engine, foreign_keys=foreign_keys)
    return engine


def display_url(url: str) -> str:
    """``url`` for messages: no password, no secret query values, SQLite as an absolute path.

    ``render_as_string(hide_password=True)`` alone hides only the password in
    ``user:password@``; libpq also takes ``?password=`` and ``?sslpassword=``.
    """
    parsed = make_url(url)
    file = sqlite_file(url)
    if file is not None:
        parsed = parsed.set(database=str(file.absolute()))
    secret = [key for key in parsed.query if _is_secret_query_key(key)]
    if secret:
        parsed = parsed.update_query_dict(dict.fromkeys(secret, _REDACTED))
    return parsed.render_as_string(hide_password=True).replace(_REDACTED, "***")


def _is_secret_query_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SECRET_QUERY_KEYS or any(word in lowered for word in _SECRET_QUERY_WORDS)


def sqlite_file(url: str) -> Path | None:
    """The database file of a file-backed SQLite URL, else None."""
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return None
    database = parsed.database or ""
    if not database or database == ":memory:" or database.startswith("file:"):
        return None  # in-memory, or a URI filename the driver resolves itself
    return Path(database)


def ensure_sqlite_parent_dir(url: str) -> None:
    """Create the directory holding a file-backed SQLite database, and a private file.

    SQLite creates the file but not its directory; without this the first
    connection fails with ``unable to open database file``. A missing directory
    is created ``0700`` and a missing database file ``0600`` (empty, which SQLite
    reads as an empty database): left to SQLite, the file and its ``-wal``/``-shm``
    files would usually be world-readable (``0644``).
    """
    path = sqlite_file(url)
    if path is None:
        return
    make_private_dir(path.parent)
    # Best effort: if it fails, SQLite's own open reports the problem.
    with suppress(OSError):
        create_private_file(path)


async def immediate(conn: AsyncConnection) -> AsyncConnection:
    """Return ``conn`` marked so its transactions take the write lock up front.

    The option belongs to the returned ``AsyncConnection`` (the same object as
    ``conn``: SQLAlchemy sets execution options in place) and applies to *every*
    transaction it begins from then on, not just the next one, until the
    connection is closed. Use a dedicated connection for leasing, or reset it with
    ``conn.execution_options(sqlite_begin="DEFERRED")``.

    A no-op on non-SQLite databases (they lock rows with SKIP LOCKED instead).
    """
    if conn.dialect.name != "sqlite":
        return conn
    return await conn.execution_options(**{SQLITE_BEGIN_OPTION: "IMMEDIATE"})

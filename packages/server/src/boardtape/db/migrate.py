# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Programmatic Alembic entry points used by the CLI and the tests.

The app doesn't migrate at startup. Whether it should is a Phase 1 decision
(ADR-0006).

Every command runs on one connection inside one transaction (Alembic's
connection-sharing recipe), so env.py never creates its own engine here.

On SQLite the migration connection has ``foreign_keys`` off: batch mode rebuilds
a table by dropping the original, and with foreign keys on that drop would fire
``ON DELETE CASCADE`` on every child row. Because nothing is enforced during the
migration, ``PRAGMA foreign_key_check`` runs before the commit, and any violation
rolls the whole migration back.

Concurrent runs (two ``boardtape migrate`` commands at once, for example from
two containers) are serialised, not failed: the second waits for the first,
then finds the database already at the target. On SQLite the transaction starts
with ``BEGIN IMMEDIATE``, taking the write lock before Alembic reads the current
revision; the wait is bounded by ``busy_timeout`` (5 s, see ``db.engine``), so a
run that waits on a migration longer than that still fails with ``database is
locked`` and can simply be retried. On PostgreSQL the transaction first takes a
transaction-scoped advisory lock (``MIGRATION_LOCK_ID``). It is polled
(``pg_try_advisory_xact_lock`` every ``LOCK_POLL_SECONDS``) rather than awaited
in the server, so the wait never blocks the event loop and is visible: one
warning, "waiting for another migration to finish (pid N)", naming the server
process that holds it. There is no time limit, as a long data migration is
legitimate; a holder that dies releases the lock with its connection (TCP
keepalives, see ``db.engine``, notice a vanished client).

A database at a revision these scripts don't know (written by a newer
Boardtape) is refused up front with a ``MigrationError`` saying so, rather
than Alembic's "Can't locate revision".

The sync functions (``upgrade`` ...) call ``asyncio.run``; from inside a running
event loop use the ``*_async`` variants, which accept a URL, an ``AsyncEngine``
or an ``AsyncConnection``.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ..config import Settings, get_settings
from .engine import SQLITE_BEGIN_OPTION, create_engine, ensure_sqlite_parent_dir, immediate

INI = Path(__file__).with_name("alembic.ini")
SCRIPT_LOCATION = Path(__file__).with_name("alembic")

Target = str | AsyncEngine | AsyncConnection

#: pg_advisory_xact_lock key held by every migration transaction on PostgreSQL
#: (the ASCII bytes of "boardtap").
MIGRATION_LOCK_ID = 0x626F_6172_6474_6170
#: How often a waiting migration retries the PostgreSQL advisory lock.
LOCK_POLL_SECONDS = 0.5

log = logging.getLogger(__name__)


class MigrationError(RuntimeError):
    """A migration could not run, or left the database inconsistent."""


def alembic_config() -> Config:
    # Alembic's own "No new upgrade operations detected." etc. are silenced:
    # callers (the CLI) report the outcome. stdout is passed explicitly because
    # Config's default binds sys.stdout at import time.
    cfg = Config(str(INI), stdout=sys.stdout, cmd_opts=Namespace(quiet=True))
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    return cfg


# ---------------------------------------------------------------- connection plumbing


def _raw_pragma(sync_conn: Connection, sql: str) -> list[Any]:
    """Run a pragma on the DBAPI connection, bypassing the ``begin`` hook.

    Through SQLAlchemy the statement would autobegin a transaction, and SQLite
    ignores ``PRAGMA foreign_keys=...`` inside one.
    """
    dbapi = sync_conn.connection.dbapi_connection
    assert dbapi is not None
    cursor = dbapi.cursor()
    try:
        cursor.execute(sql)
        return list(cursor.fetchall())
    finally:
        cursor.close()


def _foreign_keys_on(sync_conn: Connection) -> bool:
    return bool(_raw_pragma(sync_conn, "PRAGMA foreign_keys")[0][0])


def _set_foreign_keys(sync_conn: Connection, on: bool) -> None:
    _raw_pragma(sync_conn, f"PRAGMA foreign_keys={'ON' if on else 'OFF'}")


def _check_foreign_keys(sync_conn: Connection) -> None:
    rows = sync_conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if rows:
        shown = ", ".join(
            f"{table}[rowid {rowid}] -> {parent}" for table, rowid, parent, _fk in rows[:10]
        )
        more = f" (and {len(rows) - 10} more)" if len(rows) > 10 else ""
        raise MigrationError(f"migration left foreign key violations: {shown}{more}")


_TRY_LOCK = text("SELECT pg_try_advisory_xact_lock(:key)")
#: The holder of a bigint advisory lock: classid is the key's high 32 bits,
#: objid its low 32 bits, objsubid 1.
_LOCK_HOLDER = text(
    "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted"
    " AND classid = :high AND objid = :low AND objsubid = 1 LIMIT 1"
)


async def _postgres_lock(conn: AsyncConnection) -> None:
    """Take the migration lock, waiting (with one warning) while another run holds it.

    Released by the transaction's commit or rollback, never held past it. Neither
    statement can fail on its own, which matters: an error would abort the
    transaction the migration is about to run in.
    """
    warned = False
    while not (await conn.execute(_TRY_LOCK, {"key": MIGRATION_LOCK_ID})).scalar():
        if not warned:
            holder = await conn.execute(
                _LOCK_HOLDER,
                {"high": MIGRATION_LOCK_ID >> 32, "low": MIGRATION_LOCK_ID & 0xFFFF_FFFF},
            )
            pid = holder.scalar()
            log.warning("waiting for another migration to finish%s", f" (pid {pid})" if pid else "")
            warned = True
        await asyncio.sleep(LOCK_POLL_SECONDS)


async def _on_connection[T](conn: AsyncConnection, work: Callable[[Connection], T]) -> T:
    if conn.dialect.name != "sqlite":

        async def locked_work() -> T:
            if conn.dialect.name == "postgresql":
                await _postgres_lock(conn)
            return await conn.run_sync(work)

        if conn.in_transaction():  # the caller's transaction; the caller commits
            return await locked_work()
        async with conn.begin():
            return await locked_work()

    def sqlite_work(sync_conn: Connection) -> T:
        result = work(sync_conn)
        _check_foreign_keys(sync_conn)
        return result

    if conn.in_transaction():  # already begun: the caller chose its BEGIN mode
        if await conn.run_sync(_foreign_keys_on):
            raise MigrationError(
                "SQLite migrations need foreign_keys off, which cannot change inside a "
                "transaction: pass the engine or URL instead, or a connection opened "
                "with create_engine(..., foreign_keys=False)"
            )
        return await conn.run_sync(sqlite_work)

    restore = await conn.run_sync(_foreign_keys_on)
    begin_mode = await conn.run_sync(lambda c: c.get_execution_options().get(SQLITE_BEGIN_OPTION))
    if restore:
        await conn.run_sync(_set_foreign_keys, False)
    try:
        # BEGIN IMMEDIATE: a concurrent migration waits here (see module docstring).
        conn = await immediate(conn)
        async with conn.begin():
            return await conn.run_sync(sqlite_work)
    finally:
        # The connection may be the caller's, or go back to a pool shared with the app.
        await conn.execution_options(**{SQLITE_BEGIN_OPTION: begin_mode or "DEFERRED"})
        if restore:
            await conn.run_sync(_set_foreign_keys, True)


async def run_migration_work[T](target: Target, work: Callable[[Connection], T]) -> T:
    """Run ``work`` on a migration connection for ``target`` (see module docstring)."""
    if isinstance(target, AsyncConnection):
        return await _on_connection(target, work)
    if isinstance(target, AsyncEngine):
        ensure_sqlite_parent_dir(target.url.render_as_string(hide_password=False))
        async with target.connect() as conn:
            return await _on_connection(conn, work)
    ensure_sqlite_parent_dir(target)
    engine = create_engine(target, foreign_keys=False, poolclass=pool.NullPool)
    try:
        async with engine.connect() as conn:
            return await _on_connection(conn, work)
    finally:
        await engine.dispose()


def _refuse_unknown_revisions(current: tuple[str, ...], script: ScriptDirectory) -> None:
    """MigrationError if the database is at a revision these scripts don't have."""
    for revision in current:
        try:
            known = script.get_revision(revision)
        except CommandError:  # alembic's ResolutionError ("Can't locate revision ...")
            known = None
        if known is None:
            raise MigrationError(
                f"the database is at revision {revision}, newer than this version of "
                f"Boardtape knows (its latest is {script.get_current_head() or 'base'}); "
                "upgrade Boardtape or restore a backup"
            )


def _current(sync_conn: Connection) -> tuple[str, ...]:
    return tuple(MigrationContext.configure(sync_conn).get_current_heads())


def _alembic(action: Callable[[Config], None]) -> Callable[[Connection], str]:
    def work(sync_conn: Connection) -> str:
        cfg = alembic_config()
        cfg.attributes["connection"] = sync_conn
        _refuse_unknown_revisions(_current(sync_conn), ScriptDirectory.from_config(cfg))
        action(cfg)
        heads = MigrationContext.configure(sync_conn).get_current_heads()
        return ", ".join(heads) if heads else "base"

    return work


# ---------------------------------------------------------------- public API


async def upgrade_async(target: Target, revision: str = "head") -> str:
    """Upgrade to ``revision``; returns the revision the database is now at."""
    return await run_migration_work(target, _alembic(lambda cfg: command.upgrade(cfg, revision)))


async def downgrade_async(target: Target, revision: str) -> str:
    """Downgrade to ``revision``; returns the revision the database is now at."""
    return await run_migration_work(target, _alembic(lambda cfg: command.downgrade(cfg, revision)))


async def check_async(target: Target) -> None:
    """Fail if the models and the migration head disagree (autogenerate drift)."""
    await run_migration_work(target, _alembic(command.check))


async def status_async(url: str) -> tuple[str, str]:
    """``(current, head)`` revisions of the database at ``url``, changing nothing.

    A plain read: no write lock, no advisory lock. Raises ``MigrationError`` if
    the database is at a revision this version doesn't know (a newer Boardtape
    migrated it), and the driver's errors if it can't be opened.
    """
    ensure_sqlite_parent_dir(url)
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as conn:
            current = await conn.run_sync(_current)
    finally:
        await engine.dispose()
    script = ScriptDirectory.from_config(alembic_config())
    _refuse_unknown_revisions(current, script)
    return ", ".join(current) or "base", script.get_current_head() or "base"


def _url(settings: Settings | None) -> str:
    return (settings or get_settings()).database_url


def upgrade(revision: str = "head", settings: Settings | None = None) -> str:
    return asyncio.run(upgrade_async(_url(settings), revision))


def downgrade(revision: str, settings: Settings | None = None) -> str:
    return asyncio.run(downgrade_async(_url(settings), revision))


def check(settings: Settings | None = None) -> None:
    asyncio.run(check_async(_url(settings)))


def status(settings: Settings | None = None) -> tuple[str, str]:
    return asyncio.run(status_async(_url(settings)))

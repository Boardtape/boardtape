# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Programmatic Alembic entry points used by the CLI and the tests.

``serve`` migrates SQLite at startup, after ``backup_sqlite`` has copied the
database beside it, and refuses to start on PostgreSQL while the database is
behind (ADR-0017, PRD-0001 CLI-2); the CLI does that before the app starts.

``downgrade`` refuses a full reset (``ResetRefusedError``, PRD-0001 CLI-3): a
target that would leave the database below ``SCHEMA_REVISION``, the revision
that creates every table, so ``base``, ``0000`` and ``-1`` from ``0001`` alike.
A target named outright is refused before anything runs; a relative one (``-1``)
is resolved by Alembic as it runs, so the check follows the downgrade inside its
transaction, and a refused one is rolled back. ``reset`` is the unguarded
downgrade to ``base``, for the test suite and CI only; the CLI has no way to
call it.

Every command runs on one connection inside one transaction (Alembic's
connection-sharing recipe), so env.py never creates its own engine here. The
target is a database URL or an ``AsyncEngine`` (ADR-0006 *Simplifications*):
the connection is always one this module opens, so it controls the transaction,
the SQLite pragmas and the lock from the start.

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
Boardtape) is refused up front with an ``UnknownRevisionError`` saying so,
rather than Alembic's "Can't locate revision". A database from an alpha is
refused up front too, with an ``AlphaDatabaseError`` that says what to do
instead: the alphas' revisions ``0002`` to ``0012`` were squashed into ``0001``
before ``0.1.0b1`` (work package 7.8), so a database at one of those ids
(``ALPHA_REVISIONS``, never used again), or at the alphas' own ``0001``, which
lacks what the squash added, holds a schema these scripts cannot upgrade. The
squashed revision names the column that tells the two ``0001`` apart
(``SQUASH_MARK``); revision scripts without one, such as the tests' own, are
taken at their word.

The sync functions (``upgrade`` ...) call ``asyncio.run``; from inside a running
event loop use the ``*_async`` variants, which accept a URL or an
``AsyncEngine``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import sys
from argparse import Namespace
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import Script, ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import inspect, pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ..config import Settings, get_settings
from ..errors import BoardtapeError
from ..private_files import create_private_file
from .engine import create_engine, ensure_sqlite_parent_dir, immediate

INI = Path(__file__).with_name("alembic.ini")
SCRIPT_LOCATION = Path(__file__).with_name("alembic")

#: What a migration runs against: a database URL, or an engine (the app's own,
#: for the startup migration). Never a connection: see the module docstring.
Target = str | AsyncEngine

#: pg_advisory_xact_lock key held by every migration transaction on PostgreSQL
#: (the ASCII bytes of "boardtap").
MIGRATION_LOCK_ID = 0x626F_6172_6474_6170
#: How often a waiting migration retries the PostgreSQL advisory lock.
LOCK_POLL_SECONDS = 0.5
#: The revision that creates the schema. Below it (``0000``, the empty baseline,
#: or ``base``) the database has no tables, so ``downgrade`` refuses to go there.
SCHEMA_REVISION = "0001"
#: The alphas' revisions, squashed into ``0001`` before ``0.1.0b1`` (work package
#: 7.8). No revision uses these ids again, so a database at one is an alpha's:
#: ``0002`` to ``0004`` shipped in ``0.1.0a2``, up to ``0010`` in ``0.1.0a3``, and
#: ``0011`` and ``0012`` only in development builds.
ALPHA_REVISIONS = frozenset(f"{n:04d}" for n in range(2, 13))
#: How many startup backups ``backup_sqlite`` keeps beside the database (CLI-2).
KEEP_BACKUPS = 3

log = logging.getLogger(__name__)


class MigrationError(BoardtapeError):
    """A migration could not run, or left the database inconsistent."""

    code = "db.migration_failed"


class UnknownRevisionError(MigrationError):
    """The database is at a revision this version doesn't know: a newer Boardtape wrote it."""

    code = "db.unknown_revision"


class AlphaDatabaseError(MigrationError):
    """The database is an alpha's, whose schema no revision upgrades (see the module docstring)."""

    code = "db.alpha_database"


class ResetRefusedError(BoardtapeError):
    """A downgrade would drop every table; only ``reset`` (tests and CI) may do that."""

    code = "db.reset_refused"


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
    """Run ``work`` in one migration transaction on ``conn``, freshly checked out."""
    if conn.dialect.name != "sqlite":
        async with conn.begin():
            if conn.dialect.name == "postgresql":
                await _postgres_lock(conn)
            return await conn.run_sync(work)

    def sqlite_work(sync_conn: Connection) -> T:
        result = work(sync_conn)
        _check_foreign_keys(sync_conn)
        return result

    # An app engine's connection has foreign keys on; switched off before BEGIN,
    # since SQLite ignores the pragma inside a transaction.
    restore = await conn.run_sync(_foreign_keys_on)
    if restore:
        await conn.run_sync(_set_foreign_keys, False)
    try:
        # BEGIN IMMEDIATE: a concurrent migration waits here (see module docstring).
        # The mark belongs to this AsyncConnection, which is closed after the work.
        conn = await immediate(conn)
        async with conn.begin():
            return await conn.run_sync(sqlite_work)
    finally:
        # The pragma belongs to the DBAPI connection, which goes back to the
        # engine's pool: the app's pool, for the startup migration.
        if restore:
            await conn.run_sync(_set_foreign_keys, True)


async def run_migration_work[T](target: Target, work: Callable[[Connection], T]) -> T:
    """Run ``work`` on a migration connection for ``target`` (see module docstring)."""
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


def _alpha_database(revision: str) -> AlphaDatabaseError:
    return AlphaDatabaseError(
        f"the database is at revision {revision}, from an alpha of Boardtape, and an "
        "alpha's database cannot be upgraded: keep it as a backup, and start with a fresh "
        "data directory, or on PostgreSQL an empty database; a library folder you keep "
        "needs its .boardtape-library file removed once, before you create the library "
        "again (docs/database.md)",
        hint='See "A database from an alpha" in docs/database.md.',
    )


def _lacks_squash_mark(revision: Script, sync_conn: Connection) -> bool:
    """Whether a database at ``revision`` lacks the column its script says it has.

    True only at the alphas' ``0001``: the squashed one names ``SQUASH_MARK``,
    a column that revision never had. A script without one is taken at its word.
    """
    mark: tuple[str, str] | None = getattr(revision.module, "SQUASH_MARK", None)
    if mark is None:
        return False
    table, column = mark
    try:
        columns = inspect(sync_conn).get_columns(table)
    except NoSuchTableError:
        return True
    return column not in {c["name"] for c in columns}


def _refuse_unupgradable(sync_conn: Connection, script: ScriptDirectory) -> tuple[str, ...]:
    """The database's revisions, unless these scripts cannot upgrade it.

    ``AlphaDatabaseError`` for an alpha's database, ``UnknownRevisionError`` for
    one at a revision these scripts don't have (see the module docstring).
    """
    current = _current(sync_conn)
    for revision in current:
        try:
            known = script.get_revision(revision)
        except CommandError:  # alembic's ResolutionError ("Can't locate revision ...")
            known = None
        if known is None and revision in ALPHA_REVISIONS:
            raise _alpha_database(revision)
        if known is None:
            raise UnknownRevisionError(
                f"the database is at revision {revision}, newer than this version of "
                f"Boardtape knows (its latest is {script.get_current_head() or 'base'}); "
                "upgrade Boardtape or restore a backup"
            )
        if _lacks_squash_mark(known, sync_conn):
            raise _alpha_database(revision)
    return current


def _current(sync_conn: Connection) -> tuple[str, ...]:
    return tuple(MigrationContext.configure(sync_conn).get_current_heads())


def _alembic(
    action: Callable[[Config], None],
    after: Callable[[tuple[str, ...], ScriptDirectory], None] | None = None,
) -> Callable[[Connection], str]:
    """Migration work running ``action``; ``after`` sees the new heads before the commit."""

    def work(sync_conn: Connection) -> str:
        cfg = alembic_config()
        cfg.attributes["connection"] = sync_conn
        script = ScriptDirectory.from_config(cfg)
        _refuse_unupgradable(sync_conn, script)
        action(cfg)
        heads = _current(sync_conn)
        if after is not None:
            after(heads, script)  # raising rolls the whole migration back
        return ", ".join(heads) if heads else "base"

    return work


def _below_schema(script: ScriptDirectory) -> set[str]:
    """The revisions below ``SCHEMA_REVISION``: a database at one of them has no tables.

    Every revision, if these scripts have no ``SCHEMA_REVISION`` (then no
    revision creates a table).
    """
    try:
        script.get_revision(SCHEMA_REVISION)
    except CommandError:
        return {rev.revision for rev in script.walk_revisions()}
    # SCHEMA_REVISION and everything below it, down to the root.
    with_floor = {rev.revision for rev in script.iterate_revisions(SCHEMA_REVISION, "base")}
    return with_floor - {SCHEMA_REVISION}


def _reset_refused(revision: str, landed: str | None = None) -> ResetRefusedError:
    where = f"{revision!r}" + (f" (revision {landed})" if landed else "")
    return ResetRefusedError(
        f"refusing to downgrade to {where}: that would drop every table and all their "
        "data. To start again with an empty database, delete it (SQLite) or drop and "
        "create it (PostgreSQL), then run `boardtape migrate`"
    )


def _refuse_reset_target(revision: str) -> None:
    """Refuse, before connecting, a downgrade target named outright below the schema."""
    if revision == "base":
        raise _reset_refused(revision)
    script = ScriptDirectory.from_config(alembic_config())
    try:
        named = script.get_revision(revision)
    except CommandError:
        return  # relative (-1), or unknown: Alembic resolves or rejects it as it runs
    if named is not None and named.revision in _below_schema(script):
        raise _reset_refused(revision)


def _refuse_reset_result(revision: str) -> Callable[[tuple[str, ...], ScriptDirectory], None]:
    def after(heads: tuple[str, ...], script: ScriptDirectory) -> None:
        below = _below_schema(script)
        if all(head in below for head in heads):  # no heads at all: base
            raise _reset_refused(revision, ", ".join(heads) or "base")

    return after


# ---------------------------------------------------------------- public API


async def upgrade_async(target: Target, revision: str = "head") -> str:
    """Upgrade to ``revision``; returns the revision the database is now at."""
    return await run_migration_work(target, _alembic(lambda cfg: command.upgrade(cfg, revision)))


async def downgrade_async(target: Target, revision: str) -> str:
    """Downgrade to ``revision``; returns the revision the database is now at.

    Raises ``ResetRefusedError``, changing nothing, if that would drop every
    table (see the module docstring); ``reset_async`` does that.
    """
    _refuse_reset_target(revision)
    return await run_migration_work(
        target,
        _alembic(lambda cfg: command.downgrade(cfg, revision), _refuse_reset_result(revision)),
    )


async def reset_async(target: Target) -> str:
    """Downgrade to ``base``, dropping every table. For the test suite and CI only."""
    return await run_migration_work(target, _alembic(lambda cfg: command.downgrade(cfg, "base")))


async def check_async(target: Target) -> None:
    """Fail if the models and the migration head disagree (autogenerate drift)."""
    await run_migration_work(target, _alembic(command.check))


async def status_async(url: str) -> tuple[str, str]:
    """``(current, head)`` revisions of the database at ``url``, changing nothing.

    A plain read: no write lock, no advisory lock. Raises ``UnknownRevisionError`` if
    the database is at a revision this version doesn't know (a newer Boardtape
    migrated it), ``AlphaDatabaseError`` if an alpha wrote it, and the driver's
    errors if it can't be opened.
    """
    ensure_sqlite_parent_dir(url)
    script = ScriptDirectory.from_config(alembic_config())
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as conn:
            current = await conn.run_sync(_refuse_unupgradable, script)
    finally:
        await engine.dispose()
    return ", ".join(current) or "base", script.get_current_head() or "base"


# ---------------------------------------------------------------- startup backups


def backup_name(database: Path, at: datetime) -> str:
    """The name of a backup of ``database`` taken ``at``: ``boardtape.db.backup-<UTC time>``.

    Fixed width, so the names sort in the order the backups were taken.
    """
    return f"{database.name}.backup-{at.astimezone(UTC):%Y%m%dT%H%M%S.%fZ}"


def _backup_pattern(database: Path) -> re.Pattern[str]:
    return re.compile(re.escape(database.name) + r"\.backup-\d{8}T\d{6}\.\d{6}Z")


def backups(database: Path) -> list[Path]:
    """The startup backups of ``database`` beside it, oldest first."""
    pattern = _backup_pattern(database)
    found = [p for p in database.parent.iterdir() if pattern.fullmatch(p.name) and p.is_file()]
    return sorted(found, key=lambda p: p.name)


def backup_sqlite(database: Path, *, keep: int = KEEP_BACKUPS) -> Path:
    """Copy the SQLite ``database`` to a new backup beside it; keep the newest ``keep``.

    ``VACUUM INTO`` writes a consistent single-file snapshot, the ``-wal`` file's
    changes included, in rollback-journal mode, so the backup is one file a
    person can put back in place. The file is created ``0600`` first, like the
    database itself (``boardtape.private_files``, SEC-9): it holds password
    hashes and secrets. A failed backup is
    removed and raised (``sqlite3.Error`` or ``OSError``); older backups are
    pruned only after the new one is complete.
    """
    if keep < 1:
        raise ValueError("keep at least the new backup")
    backup = database.with_name(backup_name(database, datetime.now(UTC)))
    create_private_file(backup)  # VACUUM INTO keeps the empty file's mode
    try:
        source = sqlite3.connect(database)
        try:
            source.execute("VACUUM INTO ?", (str(backup),))
        finally:
            source.close()
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    for old in backups(database)[:-keep]:
        old.unlink(missing_ok=True)
    return backup


# ---------------------------------------------------------------- sync wrappers


def _url(settings: Settings | None) -> str:
    return (settings or get_settings()).database_url


def upgrade(revision: str = "head", settings: Settings | None = None) -> str:
    return asyncio.run(upgrade_async(_url(settings), revision))


def downgrade(revision: str, settings: Settings | None = None) -> str:
    return asyncio.run(downgrade_async(_url(settings), revision))


def reset(settings: Settings | None = None) -> str:
    """Drop every table (``reset_async``). For the test suite and CI only."""
    return asyncio.run(reset_async(_url(settings)))


def check(settings: Settings | None = None) -> None:
    asyncio.run(check_async(_url(settings)))


def status(settings: Settings | None = None) -> tuple[str, str]:
    return asyncio.run(status_async(_url(settings)))

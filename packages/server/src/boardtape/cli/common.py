# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What more than one command needs: one-line failures, settings, directories, the database.

And for the commands that set a password: the username rule and reading the password;
for ``import-dir`` and ``doctor``: asking the running server's health route.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import typer

from ..private_files import make_private_dir

if TYPE_CHECKING:
    from pydantic import ValidationError
    from sqlalchemy.ext.asyncio import AsyncSession

    from ..config import Settings
    from ..errors import BoardtapeError


def fail(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(1)


def validation_summary(exc: ValidationError) -> str:
    """Every error on one line: ``server.port: Input should be ...; databse: unknown setting``.

    Built from the structured errors without their input, so a database URL's
    password never reaches the terminal.
    """
    parts = []
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        where = ".".join(str(part) for part in error["loc"]) or "settings"
        what = "unknown setting" if error["type"] == "extra_forbidden" else error["msg"]
        parts.append(f"{where}: {what}")
    return "; ".join(parts)


def load_settings() -> Settings:
    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    from ..config import get_settings

    try:
        return get_settings()
    except ValidationError as exc:
        fail(f"invalid configuration: {validation_summary(exc)}")
    except SettingsError as exc:
        fail(f"invalid configuration: {exc}")


def _whoami() -> str:
    if not hasattr(os, "getuid"):
        return "this user"
    return f"uid:gid {os.getuid()}:{os.getgid()}"


def _owner(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    return f" (owner {st.st_uid}:{st.st_gid})" if hasattr(os, "getuid") else ""


def _chown_hint() -> str:
    if not hasattr(os, "getuid"):
        return "give this user write access to it"
    return f"chown it to {os.getuid()}:{os.getgid()} (PUID:PGID in Docker)"


def check_writable_dir(path: Path, what: str) -> None:
    """Create ``path`` (``0700``) if missing; one-line failure unless we can write in it.

    A real file is created and removed, rather than trusting ``os.access``: a
    read-only bind mount, root squash, SELinux labels and ACLs all show up.
    """
    try:
        make_private_dir(path)
    except FileExistsError:
        fail(f"{what} {path} is not a directory")
    except OSError as exc:
        fail(f"cannot create {what} {path}: {exc.strerror or exc} (running as {_whoami()})")
    try:
        fd, probe = tempfile.mkstemp(dir=path, prefix=".boardtape-write-test-")
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        reason = "is not writable" if isinstance(exc, PermissionError) else "cannot be written"
        detail = "" if isinstance(exc, PermissionError) else f": {exc.strerror or exc}"
        fail(f"{what} {path} {reason} by {_whoami()}{_owner(path)}{detail}; {_chown_hint()}")


#: SQLite's errors that need a pointer to what to do about them.
_SQLITE_HINTS = {
    "unable to open database file": "check that the file's directory exists and is writable",
    "attempt to write a readonly database": "the database file or its directory is read-only",
    "disk I/O error": "check free disk space and the disk; SQLite needs a local filesystem, "
    "not a network share",
    "database disk image is malformed": "the database file is damaged; restore a backup",
    "file is not a database": "that file is not a SQLite database; check database.url",
    "database is locked": "another process is writing to it; try again",
}


def first_line(text: str) -> str:
    """The first line of ``text`` that is not blank, stripped; empty if there is none."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def database_failure(where: str, exc: BaseException) -> NoReturn:
    """One line for a driver error, with a hint for the common SQLite ones.

    The driver's own message comes first. If it is empty, SQLAlchemy's first line
    (which names the driver's exception type) stands in, then the type's name.
    """
    orig = getattr(exc, "orig", None)
    message = (
        (first_line(str(orig)) if orig is not None else "")
        or first_line(str(exc))
        or type(orig if orig is not None else exc).__name__
    )
    hint = next((h for key, h in _SQLITE_HINTS.items() if key in message), None)
    if hint is not None and "writ" in hint:
        hint = f"{hint} (running as {_whoami()})"
    fail(f"database {where}: {message}" + (f" ({hint})" if hint else ""))


@contextmanager
def migration_logs() -> Iterator[None]:
    """Alembic's warnings, and "waiting for another migration", on stderr while migrating.

    Alembic's INFO chatter is left out: the caller reports the outcome in one line.
    """
    from ..db import migrate as m

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s [%(name)s] %(message)s"))
    alembic_log = logging.getLogger("alembic")
    alembic_log.addHandler(handler)
    alembic_log.setLevel(logging.WARNING)
    # "waiting for another migration to finish (pid N)", as a plain line.
    waiting = logging.StreamHandler(sys.stderr)
    waiting.setFormatter(logging.Formatter("%(message)s"))
    migrate_log = logging.getLogger(m.__name__)
    migrate_log.addHandler(waiting)
    migrate_log.propagate = False
    try:
        yield
    finally:
        alembic_log.removeHandler(handler)
        migrate_log.removeHandler(waiting)
        migrate_log.propagate = True


def check_sqlite_dir(settings: Settings) -> None:
    from ..db.engine import sqlite_file

    database = sqlite_file(settings.database_url)
    if database is not None:
        check_writable_dir(database.parent, "database directory")


def require_current_schema(settings: Settings, where: str) -> None:
    """One-line failure unless the database is at this version's schema.

    For commands that read and write rows: they never migrate. ``serve``
    migrates SQLite at startup; ``migrate`` does it on request.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from ..db import migrate as m

    try:
        current, head = m.status(settings)
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    except m.MigrationError as exc:
        fail(str(exc))
    except OSError as exc:
        database_failure(where, exc)
    if current != head:
        fail(
            f"the database {where} is at revision {current}, not {head}; run "
            "`boardtape migrate` (or start `boardtape serve` once), then try again"
        )


def run_in_session[T](settings: Settings, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run ``work`` in one database session on an engine of its own, then close it.

    ``work`` commits. Raises the driver's errors: the caller turns them into
    ``database_failure``.

    On SQLite every transaction of the session begins ``IMMEDIATE`` (ADR-0002):
    a running server's job worker, scheduler and retention take the write lock
    now and then, and a deferred transaction that has read cannot then write
    while they hold it, or once they have written: it fails at once with
    ``database is locked``, without waiting for the busy timeout. Taking the
    lock first makes ``reset-password``, which reads the user and then writes,
    wait for it instead. ``work`` must do anything slow, such as hashing a
    password, before its first statement, while the lock is not yet held.
    """
    import asyncio

    from sqlalchemy import pool
    from sqlalchemy.ext.asyncio import AsyncSession

    from ..db.engine import create_engine, immediate

    async def run() -> T:
        engine = create_engine(settings.database_url, poolclass=pool.NullPool)
        try:
            async with engine.connect() as conn:
                await immediate(conn)
                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    return await work(db)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def check_username(username: str) -> str:
    """``username`` without leading and trailing spaces; a usage error if blank or too long.

    The same rule as the setup wizard's, so the two agree on what a username is.
    """
    from ..db.models import Name

    name = username.strip()
    if not name:
        raise typer.BadParameter("must not be blank", param_hint="USERNAME")
    limit = Name.length or 255
    if len(name) > limit:
        raise typer.BadParameter(f"must be at most {limit} characters", param_hint="USERNAME")
    return name


def read_password(*, from_stdin: bool) -> str:
    """The new password: the first line of standard input, or a hidden prompt, twice.

    Never an argument and never echoed (CLI-4). From standard input, only the
    line ending is removed, so ``docker compose exec -T`` and scripts can pipe
    it in; spaces are part of the password.
    """
    if from_stdin:
        line = sys.stdin.readline()
        if not line:
            fail("no password on standard input (--password-stdin reads its first line)")
        return line.removesuffix("\n").removesuffix("\r")
    return typer.prompt(
        "New password", hide_input=True, confirmation_prompt=True, show_default=False
    )


def password_refused(exc: BoardtapeError) -> NoReturn:
    """One line for a password that breaks the rule, with the rule (AUTH-2)."""
    fail(f"{exc.message} {exc.hint}" if exc.hint else exc.message)


#: How long the check for a running server waits for it to answer.
SERVE_CHECK_TIMEOUT = 1.0


def _loopback(host: str) -> str:
    if host in ("", "0.0.0.0"):
        return "127.0.0.1"
    if host == "::":
        return "[::1]"
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def server_address(settings: Settings) -> str | None:
    """Where ``boardtape serve`` answers on this machine; None when ``server.port`` is 0."""
    if settings.server.port == 0:
        return None
    return f"http://{_loopback(settings.server.host)}:{settings.server.port}"


def server_health(settings: Settings) -> object | None:
    """What ``/api/v1/system/health`` answers at ``server_address``, parsed; None if nothing does.

    Asks this machine only, for at most ``SERVE_CHECK_TIMEOUT`` seconds. It
    contacts nothing else. An answer is Boardtape's only if it says so: the
    caller checks its fields.
    """
    import urllib.error
    import urllib.request

    address = server_address(settings)
    if address is None:
        return None
    try:
        with urllib.request.urlopen(  # http to this machine only
            f"{address}/api/v1/system/health", timeout=SERVE_CHECK_TIMEOUT
        ) as answer:
            return json.loads(answer.read(64 * 1024))
    except (urllib.error.URLError, OSError, ValueError):
        return None

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What more than one command needs: one-line failures, settings, directories, the database."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import typer

from ..private_files import make_private_dir

if TYPE_CHECKING:
    from pydantic import ValidationError

    from ..config import Settings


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

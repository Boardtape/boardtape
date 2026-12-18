# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ``boardtape`` command (lean in Phase 1: local admin and bootstrap only)."""

from __future__ import annotations

import logging
import os
import platform
import re
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn

import typer
from typer.core import TyperCommand

from .. import __version__
from ..private_files import make_private_dir

if TYPE_CHECKING:
    import asyncio

    import uvicorn
    from pydantic import ValidationError

    from ..config import Settings

#: Limits of the built-in HTTP server (uvicorn with h11; see ``server_options``).
#: Request line plus headers, buffered until complete; bigger gets a 400.
MAX_HEADER_BYTES = 64 * 1024
#: Seconds a client has to send a complete request line and headers, from
#: connecting or from the first byte of a keep-alive request (slowloris).
HEADER_TIMEOUT = 15.0
#: Connections (and running requests) beyond this get a 503.
LIMIT_CONCURRENCY = 200
#: Seconds an idle keep-alive connection stays open.
KEEP_ALIVE_TIMEOUT = 5
#: Seconds requests get to finish on shutdown before they are cancelled.
GRACEFUL_SHUTDOWN_TIMEOUT = 10

app = typer.Typer(
    name="boardtape",
    help="Boardtape: an open-source archive for live performances.",
    no_args_is_help=True,
    add_completion=False,
)


def _fail(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(1)


def _validation_summary(exc: ValidationError) -> str:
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


def _load_settings() -> Settings:
    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    from ..config import get_settings

    try:
        return get_settings()
    except ValidationError as exc:
        _fail(f"invalid configuration: {_validation_summary(exc)}")
    except SettingsError as exc:
        _fail(f"invalid configuration: {exc}")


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


def _check_writable_dir(path: Path, what: str) -> None:
    """Create ``path`` (``0700``) if missing; one-line failure unless we can write in it.

    A real file is created and removed, rather than trusting ``os.access``: a
    read-only bind mount, root squash, SELinux labels and ACLs all show up.
    """
    try:
        make_private_dir(path)
    except FileExistsError:
        _fail(f"{what} {path} is not a directory")
    except OSError as exc:
        _fail(f"cannot create {what} {path}: {exc.strerror or exc} (running as {_whoami()})")
    try:
        fd, probe = tempfile.mkstemp(dir=path, prefix=".boardtape-write-test-")
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        reason = "is not writable" if isinstance(exc, PermissionError) else "cannot be written"
        detail = "" if isinstance(exc, PermissionError) else f": {exc.strerror or exc}"
        _fail(f"{what} {path} {reason} by {_whoami()}{_owner(path)}{detail}; {_chown_hint()}")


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


def _first_line(text: str) -> str:
    """The first line of ``text`` that is not blank, stripped; empty if there is none."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _database_failure(where: str, exc: BaseException) -> NoReturn:
    """One line for a driver error, with a hint for the common SQLite ones.

    The driver's own message comes first. If it is empty, SQLAlchemy's first line
    (which names the driver's exception type) stands in, then the type's name.
    """
    orig = getattr(exc, "orig", None)
    message = (
        (_first_line(str(orig)) if orig is not None else "")
        or _first_line(str(exc))
        or type(orig if orig is not None else exc).__name__
    )
    hint = next((h for key, h in _SQLITE_HINTS.items() if key in message), None)
    if hint is not None and "writ" in hint:
        hint = f"{hint} (running as {_whoami()})"
    _fail(f"database {where}: {message}" + (f" ({hint})" if hint else ""))


@contextmanager
def _migration_logs() -> Iterator[None]:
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


def _prepare_database(settings: Settings, where: str) -> None:
    """Bring the database to head before serving, or refuse to start (CLI-2, ADR-0017).

    Refuses a database this version can't open or doesn't know the revision of.
    A database behind head is migrated on SQLite, after a backup beside it (the
    newest three are kept), and refused on PostgreSQL, where other replicas may
    be running the old schema: there ``boardtape migrate`` is a deliberate step.
    A database at ``base`` (new and empty) is migrated without a backup, as it
    holds nothing.
    """
    import sqlite3

    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import SQLAlchemyError

    from ..db import migrate as m
    from ..db.engine import sqlite_file

    url = settings.database_url
    try:
        current, head = m.status(settings)
        if current == head:
            return
        if make_url(url).get_backend_name() != "sqlite":
            _fail(
                f"the database is at revision {current}, behind {head}; run "
                "`boardtape migrate` to bring it up to date, then start Boardtape again"
            )
        database = sqlite_file(url)
        if current != "base" and database is not None:
            try:
                backup = m.backup_sqlite(database)
            except (sqlite3.Error, OSError) as exc:
                reason = _first_line(str(exc)) or type(exc).__name__
                _fail(
                    f"cannot back up the database before migrating it: {reason}; "
                    "nothing was changed"
                )
            typer.echo(f"Backed up {database.absolute()} to {backup.absolute()}.", err=True)
        with _migration_logs():
            now = m.upgrade("head", settings)
        typer.echo(f"Upgraded {where} from revision {current} to {now}.", err=True)
    except SQLAlchemyError as exc:
        _database_failure(where, exc)
    except m.MigrationError as exc:
        _fail(str(exc))
    except OSError as exc:
        _database_failure(where, exc)


def _check_sqlite_dir(settings: Settings) -> None:
    from ..db.engine import sqlite_file

    database = sqlite_file(settings.database_url)
    if database is not None:
        _check_writable_dir(database.parent, "database directory")


def http_protocol(header_timeout: float = HEADER_TIMEOUT) -> type[asyncio.Protocol]:
    """uvicorn's h11 protocol, plus a deadline for the request line and headers.

    uvicorn has none: a client that connects and sends nothing, or one header
    byte a minute (slowloris), holds a connection forever. Here the connection
    is closed unless a complete request head arrives within ``header_timeout``
    seconds of connecting, or of the first byte of the next request on a
    keep-alive connection. Request bodies and responses are not limited by it.
    """
    import h11
    from uvicorn.protocols.http.h11_impl import H11Protocol

    class HeaderTimeoutH11Protocol(H11Protocol):
        _header_timer: asyncio.TimerHandle | None = None

        def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
            super().connection_made(transport)
            self._arm_header_timer()

        def data_received(self, data: bytes) -> None:
            if self._header_timer is None and self.conn.their_state is h11.IDLE:
                self._arm_header_timer()  # the first bytes of a keep-alive request
            super().data_received(data)
            if self.conn.their_state is not h11.IDLE:  # the head is complete
                self._cancel_header_timer()

        def connection_lost(self, exc: Exception | None) -> None:
            self._cancel_header_timer()
            super().connection_lost(exc)

        def _arm_header_timer(self) -> None:
            self._cancel_header_timer()
            self._header_timer = self.loop.call_later(header_timeout, self._header_timed_out)

        def _cancel_header_timer(self) -> None:
            if self._header_timer is not None:
                self._header_timer.cancel()
                self._header_timer = None

        def _header_timed_out(self) -> None:
            self._header_timer = None
            if self.conn.their_state is h11.IDLE and not self.transport.is_closing():
                self.logger.debug("closing a connection that sent no complete request in time")
                self.transport.close()

    return HeaderTimeoutH11Protocol


def server_options(settings: Settings, host: str | None, port: int | None) -> dict[str, Any]:
    """Keyword arguments for ``uvicorn.Config`` (besides the app)."""
    return {
        "host": host if host is not None else settings.server.host,
        "port": port if port is not None else settings.server.port,  # 0 = any free port
        "proxy_headers": settings.server.forwarded_allow_ips is not None,
        "forwarded_allow_ips": settings.server.forwarded_allow_ips,
        # h11 rather than httptools: httptools buffers request headers without
        # limit (eight connections sending 100 MB headers took 2.7 GB).
        "http": http_protocol(),
        "h11_max_incomplete_event_size": MAX_HEADER_BYTES,
        "ws": "none",  # no WebSocket endpoints: refuse upgrades rather than serve them
        "limit_concurrency": LIMIT_CONCURRENCY,
        "timeout_keep_alive": KEEP_ALIVE_TIMEOUT,
        "timeout_graceful_shutdown": GRACEFUL_SHUTDOWN_TIMEOUT,
    }


def server_class() -> type[uvicorn.Server]:
    """``uvicorn.Server``, except that a second Ctrl-C still shuts the app down.

    On a second Ctrl-C during shutdown ("force quit") uvicorn skips the app's
    lifespan shutdown: the database pool was never closed, and the lifespan task
    was cancelled mid-wait, printing a CancelledError traceback. Ours only
    closes the pool, so it runs anyway, bounded by the graceful-shutdown timeout.
    (Requests still running are cancelled, as before, and uvicorn logs each.)
    """
    import asyncio
    from contextlib import suppress

    import uvicorn

    class Server(uvicorn.Server):
        async def shutdown(self, sockets: Any = None) -> None:
            await super().shutdown(sockets)
            done = getattr(self.lifespan, "shutdown_event", None)  # LifespanOn only
            if isinstance(done, asyncio.Event) and not done.is_set():
                with suppress(TimeoutError):
                    async with asyncio.timeout(GRACEFUL_SHUTDOWN_TIMEOUT):
                        await self.lifespan.shutdown()

    return Server


def run_server(application: Any, options: dict[str, Any]) -> None:
    """``uvicorn.run(application, **options)`` with ``server_class()``."""
    from contextlib import suppress

    import uvicorn
    from uvicorn.config import STARTUP_FAILURE

    server = server_class()(uvicorn.Config(application, **options))
    with suppress(KeyboardInterrupt):  # as uvicorn.run: Ctrl-C is a normal exit
        server.run()
    if not server.started:  # e.g. the port is taken; uvicorn has logged why
        sys.exit(STARTUP_FAILURE)


@app.command()
def serve(
    host: Annotated[str | None, typer.Option(help="Bind address (default from config).")] = None,
    port: Annotated[
        int | None, typer.Option(min=0, max=65535, help="Port (default from config; 0 = any).")
    ] = None,
) -> None:
    """Run the API and the web UI."""
    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    from ..api.app import create_app
    from ..db.engine import display_url

    settings = _load_settings()
    try:  # what only the app checks (no disk or database access yet)
        application = create_app(settings)
    except ValidationError as exc:
        _fail(f"invalid configuration: {_validation_summary(exc)}")
    except SettingsError as exc:
        _fail(f"invalid configuration: {exc}")
    # Before the server starts: a server that runs but can't write is reported
    # healthy while every write fails.
    _check_writable_dir(settings.data_dir, "data directory")
    _check_writable_dir(settings.work_dir, "work directory")
    _check_sqlite_dir(settings)
    _prepare_database(settings, display_url(settings.database_url))
    run_server(application, server_options(settings, host, port))


_RELATIVE_REVISION = re.compile(r"-\d+")


class _MigrateCommand(TyperCommand):
    """Lets relative revisions like ``-1`` through as REVISION.

    Click would read ``-1`` as an (unknown) option. Moving such tokens behind
    ``--`` keeps them positional while every real typo (``--chek``, ``-h``) is
    still a usage error. Safe because no ``migrate`` option takes a value.
    """

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if "--" not in args:
            relative = [a for a in args if _RELATIVE_REVISION.fullmatch(a)]
            if relative:
                args = [a for a in args if a not in relative] + ["--", *relative]
        return super().parse_args(ctx, args)


@app.command(cls=_MigrateCommand)
def migrate(
    revision: Annotated[
        str | None,
        typer.Argument(
            help="Target revision. Upgrades default to 'head'; --down needs one "
            "explicitly (e.g. '-1'), and refuses one that would drop every table. "
            "Relative revisions such as '-1' need no '--'.",
            show_default=False,
        ),
    ] = None,
    down: Annotated[bool, typer.Option("--down", help="Downgrade to REVISION.")] = False,
    check: Annotated[
        bool, typer.Option("--check", help="Fail if models and migrations have drifted.")
    ] = False,
) -> None:
    """Apply database migrations."""
    if check and (down or revision is not None):
        raise typer.BadParameter("--check takes no REVISION and cannot be combined with --down")
    if down and revision is None:
        raise typer.BadParameter(
            "--down needs an explicit REVISION, e.g. '-1' (one step)",
            param_hint="REVISION",
        )

    from alembic.util import CommandError
    from sqlalchemy.exc import SQLAlchemyError

    from ..db import migrate as m
    from ..db.engine import display_url

    settings = _load_settings()
    where = display_url(settings.database_url)
    _check_sqlite_dir(settings)
    try:
        with _migration_logs():
            _migrate(settings, where, revision, down=down, check=check)
    except m.ResetRefusedError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except SQLAlchemyError as exc:
        _database_failure(where, exc)
    except (CommandError, m.MigrationError) as exc:
        _fail(str(exc))
    except OSError as exc:
        _database_failure(where, exc)


def _migrate(
    settings: Settings, where: str, revision: str | None, *, down: bool, check: bool
) -> None:
    from ..db import migrate as m

    if check:
        m.check(settings)
        typer.echo(f"Database models match the migrations ({where}).")
    elif down:
        assert revision is not None
        now = m.downgrade(revision, settings)
        typer.echo(f"Downgraded {where} to revision {now}.")
    else:
        now = m.upgrade(revision or "head", settings)
        typer.echo(f"Upgraded {where} to revision {now}.")


@app.command()
def version() -> None:
    """Print version information."""
    from boardtape_sdk import __version__ as sdk_version

    typer.echo(f"boardtape {__version__}")
    typer.echo(f"boardtape-sdk {sdk_version}")
    typer.echo(f"python {platform.python_version()}")

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape serve``: the startup checks and migration, then the HTTP server."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Annotated, Any

import typer

from .common import (
    check_sqlite_dir,
    check_writable_dir,
    database_failure,
    fail,
    first_line,
    load_settings,
    validation_summary,
)

if TYPE_CHECKING:
    import asyncio

    import uvicorn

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
#: The exit status when the server could not start: uvicorn's own, which it keeps in
#: a different module from one version to another.
STARTUP_FAILURE = 3


def serve(
    host: Annotated[str | None, typer.Option(help="Bind address (default from config).")] = None,
    port: Annotated[
        int | None, typer.Option(min=0, max=65535, help="Port (default from config; 0 = any).")
    ] = None,
) -> None:
    """Run the API and the web UI."""
    from ..logging import server_log

    with server_log() as log:
        settings = load_settings()
        log.use(settings.log.format)
        _serve(settings, host, port)


def _serve(settings: Settings, host: str | None, port: int | None) -> None:
    from pydantic import ValidationError
    from pydantic_settings import SettingsError

    from ..api.app import create_app
    from ..db.engine import display_url

    # Looked up on the package, where tests replace it, rather than in this module.
    from . import run_server

    try:  # what only the app checks (no disk or database access yet)
        application = create_app(settings)
    except ValidationError as exc:
        fail(f"invalid configuration: {validation_summary(exc)}")
    except SettingsError as exc:
        fail(f"invalid configuration: {exc}")
    # Before the server starts: a server that runs but can't write is reported
    # healthy while every write fails.
    check_writable_dir(settings.data_dir, "data directory")
    check_writable_dir(settings.work_dir, "work directory")
    check_sqlite_dir(settings)
    where = display_url(settings.database_url)
    _prepare_database(settings, where)
    options = server_options(settings, host, port)
    # What these options win over is still in the settings: GET /api/v1/settings says which is used.
    given = {"server.host": host, "server.port": port}
    application.state.command_line = {k: v for k, v in given.items() if v is not None}
    _offer_setup(settings, application, options, where)
    run_server(application, options)


def _offer_setup(settings: Settings, application: Any, options: dict[str, Any], where: str) -> None:
    """Print the one-time setup token while no administrator exists (SETUP-2).

    Two lines on stderr, once, before the server starts: the token on a line of
    its own that starts with ``TOKEN_LINE_PREFIX``, then where the wizard is.
    The token is kept only in the application's memory (``app.state.setup``).
    With an administrator, setup is marked closed and nothing is printed. In app
    mode there is no setup and no token (ADR-0023 decision 17).
    """
    from sqlalchemy.exc import SQLAlchemyError

    from ..auth.setup import TOKEN_LINE_PREFIX, admin_exists_at

    if settings.home_assistant.enabled:
        return
    try:
        set_up = admin_exists_at(settings)
    except (SQLAlchemyError, OSError) as exc:
        database_failure(where, exc)
    if set_up:
        application.state.setup.mark_complete()
        return
    token = application.state.setup.issue_token()
    typer.echo(f"{TOKEN_LINE_PREFIX}{token}", err=True)
    typer.echo(
        f"No administrator yet: open {setup_address(settings, options)} on the computer "
        "Boardtape runs on and enter the setup token above. It works once, until "
        "Boardtape stops.",
        err=True,
    )


def setup_address(settings: Settings, options: dict[str, Any]) -> str:
    """The wizard's address: under ``server.base_url``, else on ``localhost`` (SETUP-3)."""
    from ..auth.setup import SETUP_PAGE

    if settings.server.base_url:
        return settings.server.base_url.rstrip("/") + SETUP_PAGE
    port = options["port"]
    if not port:  # 0: any free port, which uvicorn reports when it binds
        return f"http://localhost:<port>{SETUP_PAGE} (the port uvicorn reports below)"
    return f"http://localhost:{port}{SETUP_PAGE}"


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
            fail(
                f"the database is at revision {current}, behind {head}; run "
                "`boardtape migrate` to bring it up to date, then start Boardtape again"
            )
        database = sqlite_file(url)
        if current != "base" and database is not None:
            try:
                backup = m.backup_sqlite(database)
            except (sqlite3.Error, OSError) as exc:
                reason = first_line(str(exc)) or type(exc).__name__
                fail(
                    f"cannot back up the database before migrating it: {reason}; "
                    "nothing was changed"
                )
            typer.echo(f"Backed up {database.absolute()} to {backup.absolute()}.", err=True)
        now = m.upgrade("head", settings)
        typer.echo(f"Upgraded {where} from revision {current} to {now}.", err=True)
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    except m.MigrationError as exc:
        fail(str(exc))
    except OSError as exc:
        database_failure(where, exc)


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
        "log_config": None,  # uvicorn's lines go to the server's log (boardtape.logging)
    }


def server_class() -> type[uvicorn.Server]:
    """``uvicorn.Server``, except that a second Ctrl-C still shuts the app down.

    On a second Ctrl-C during shutdown ("force quit") uvicorn skips the app's
    lifespan shutdown: the database pool was never closed, and the lifespan task
    was cancelled mid-wait, printing a CancelledError traceback. Ours stops the
    scheduler and the worker, releasing their jobs, and closes the pool, so it
    runs anyway, bounded by the graceful-shutdown timeout.
    (Requests still running are cancelled, as before, and uvicorn logs each.)

    Before uvicorn waits for open connections to finish, the app's event
    streams are ended (``api.app.begin_shutdown``): they would otherwise keep
    shutdown waiting for the whole graceful-shutdown timeout.
    """
    import asyncio
    from contextlib import suppress

    import uvicorn

    from ..api.app import begin_shutdown

    class Server(uvicorn.Server):
        async def shutdown(self, sockets: Any = None) -> None:
            begin_shutdown(self.config.app)
            await super().shutdown(sockets)
            done = getattr(self.lifespan, "shutdown_event", None)  # LifespanOn only
            if isinstance(done, asyncio.Event) and not done.is_set():
                with suppress(TimeoutError):
                    async with asyncio.timeout(GRACEFUL_SHUTDOWN_TIMEOUT):
                        await self.lifespan.shutdown()

    return Server


def run_server(application: Any, options: dict[str, Any]) -> None:
    """``uvicorn.run(application, **options)`` with ``server_class()``.

    With HA-10's own port on (``home_assistant.port`` in app mode, ADR-0023
    decision 26), the same server also listens there, on the same host: one
    application and one lifespan, two sockets. ``api.ingress.IngressGate`` tells
    the two apart by the port a request arrived on.
    """
    from contextlib import suppress

    import uvicorn

    config = uvicorn.Config(application, **options)
    server = server_class()(config)
    sockets = None
    own_port = _own_port(application)
    if own_port is not None:
        # Bound here, not by uvicorn, which binds one address. Each bind logs
        # "Uvicorn running on" as it binds, before the application has started:
        # the server answers on either port only once startup is complete. A
        # port that is taken is logged, and uvicorn exits: with 1 in older
        # releases (0.35), with its STARTUP_FAILURE in newer ones, so serve
        # gives its own either way.
        own = uvicorn.Config(application, **{**options, "port": own_port})
        try:
            sockets = [config.bind_socket(), own.bind_socket()]
        except SystemExit:
            sys.exit(STARTUP_FAILURE)
    with suppress(KeyboardInterrupt):  # as uvicorn.run: Ctrl-C is a normal exit
        server.run(sockets=sockets)
    if not server.started:  # e.g. the port is taken; uvicorn has logged why
        sys.exit(STARTUP_FAILURE)


def _own_port(application: Any) -> int | None:
    """HA-10's own port, when the application's settings turn it on, else None."""
    settings = getattr(getattr(application, "state", None), "settings", None)
    home_assistant = getattr(settings, "home_assistant", None)
    if home_assistant is None or not home_assistant.enabled:
        return None
    return home_assistant.port

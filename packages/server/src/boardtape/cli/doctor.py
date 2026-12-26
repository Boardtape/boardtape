# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape doctor``: print the diagnostics report, redacted (CLI-7, CFG-10, SEC-7).

The same report as Settings, Diagnostics and ``GET /api/v1/system/diagnostics``
(``boardtape.diagnostics``), made in this process from the same settings, the
database, the data directory and the installed plugins. The worker and the
scheduler run in ``boardtape serve``, so their state comes from its health
route on this machine; when no server answers, the report says so.

**It changes nothing:** no settings, no migration, no job, no download. A
SQLite file that does not exist is reported, not created; a secrets key that
does not exist is not created either (a key held in memory stands in, so a
stored secret then shows as unreadable); no plugin's health check runs.

Exit codes: 0 when every required check and every enabled integration passes,
warnings included; 1 otherwise. An integration that is switched off is listed
as off, and is no failure.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import typer

from .common import load_settings, server_address, server_health

if TYPE_CHECKING:
    from ..config import Settings
    from ..diagnostics import DiagnosticsReport, Runtime


def doctor() -> None:
    """Check this installation and print the diagnostics report. Changes nothing."""
    import asyncio

    settings = load_settings()
    report = asyncio.run(make_report(settings))
    typer.echo(report.text, nl=False)
    if not report.passed:
        raise typer.Exit(1)


async def make_report(settings: Settings) -> DiagnosticsReport:
    """The report, from this process's own view of the installation and the server's runtime."""
    import httpx
    from sqlalchemy import pool

    from ..api.app import plugin_defaults
    from ..builtin.source_youtube import override, sidecar
    from ..db.engine import create_engine
    from ..diagnostics import Database, Sources, collect, database_kind, database_status
    from ..plugins.install import load_plugins
    from ..plugins.instances import PluginInstances
    from ..secrets import SecretsKey, SecretsKeyError, load_key

    override.configure(settings.data_dir / override.TOOLS_DIR)  # the yt-dlp an update installed
    sidecar.configure(home_assistant=settings.home_assistant.enabled)
    url = settings.database_url
    status, current = await database_status(url, may_create=False)
    engine = create_engine(url, poolclass=pool.NullPool) if current else None
    try:
        key = load_key(settings.data_dir) if settings.data_dir.is_dir() else None
    except SecretsKeyError:
        key = None
    async with httpx.AsyncClient() as http:  # the plugins' shared client; nothing uses it here
        instances = PluginInstances(
            load_plugins(settings.data_dir),
            key or SecretsKey.generate(),
            http,
            defaults=plugin_defaults(settings),
        )
        try:
            return await collect(
                Sources(
                    settings=settings,
                    database=Database(database_kind(url), status, engine),
                    instances=instances,
                    runtime=runtime(settings),
                )
            )
        finally:
            await instances.aclose()
            if engine is not None:
                await engine.dispose()


def runtime(settings: Settings) -> Runtime:
    """The worker's and the scheduler's state, from the running server's health route."""
    from ..diagnostics import Runtime

    address = server_address(settings)
    if address is None:
        return Runtime(
            None,
            None,
            "server.port is 0, so the running server cannot be asked.",
            "Set server.port (BOARDTAPE__SERVER__PORT) to the port it listens on.",
        )
    health = server_health(settings)
    if health is None:
        return Runtime(
            None,
            None,
            f"No server answers at {address}, so its state cannot be read.",
            "Start it with `boardtape serve`, or check server.host and server.port.",
        )
    worker = health.get("worker") if isinstance(health, dict) else None
    scheduler = health.get("scheduler") if isinstance(health, dict) else None
    if not isinstance(worker, str) or not isinstance(scheduler, str):
        return Runtime(
            None,
            None,
            f"Something answers at {address}, but it does not look like Boardtape.",
            "Check server.host and server.port.",
        )
    return Runtime(worker[:32], scheduler[:32])

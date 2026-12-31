# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""System endpoints: health (OPS-3) and the diagnostics report (CFG-10).

``GET /api/v1/system/health`` needs no sign-in, and works before setup, so a
container's health check and a monitoring tool can read it. It says whether
the database answers and whether the worker and the scheduler are running,
each as one word, and nothing else: no counts, no addresses, no errors.
``boardtape doctor`` and ``import-dir`` read it to learn the worker's state.

``GET /api/v1/system/diagnostics``, for administrators, is the diagnostics
report (``boardtape.diagnostics``): versions, tools, the database, the data
directory and the libraries, the worker and the scheduler, and every plugin
instance's last health result, with the same report as redacted text. It
changes nothing, and runs no plugin's health check.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.datastructures import State

from ... import __version__
from ...auth.authorize import SETTINGS_READ
from ...diagnostics import (
    Database,
    DiagnosticsReport,
    Runtime,
    Sources,
    collect,
    database_kind,
    database_status,
)
from ...jobs import Scheduler, Worker, WorkerState
from ..deps import require
from ..openapi import PUBLIC

log = logging.getLogger(__name__)
router = APIRouter(prefix="/system", tags=["system"])

#: How long the database gets to answer ``SELECT 1`` before it counts as unreachable.
DATABASE_TIMEOUT = 2.0
#: How long, in seconds, one answer from the database is reused, so that health
#: requests, which anyone may send, take at most one connection a second.
DATABASE_CHECK_EVERY = 1.0
#: The scheduler is late when its last good tick started this many intervals ago.
LATE_AFTER_INTERVALS = 3


class Health(BaseModel):
    #: Plain strings, not enums, so new values don't break generated clients.
    status: str = Field(
        description='"ok" when the database answers and the worker and the scheduler run; '
        '"degraded" otherwise. More values may be added within v1; clients should treat '
        "unknown values as not ok."
    )
    version: str
    database: str = Field(
        description='"ok" when the database answered just now, "unreachable" when it did not.'
    )
    worker: str = Field(
        description='"running", or "starting", "stopping" or "stopped". More values may be '
        "added within v1."
    )
    scheduler: str = Field(
        description='"running"; "late" when it has not finished a tick for three of its '
        'intervals; or "stopped". More values may be added within v1.'
    )


@router.get("/health", operation_id="system_health", openapi_extra=PUBLIC)
async def health(request: Request) -> Health:
    """Whether the server, its database, its worker and its scheduler are working."""
    state = request.app.state
    database = "ok" if await _database_answers(state) else "unreachable"
    worker = worker_state(getattr(state, "worker", None))
    scheduler = scheduler_state(
        getattr(state, "scheduler", None),
        getattr(state, "scheduler_started_at", None),
        dt.datetime.now(dt.UTC),
    )
    ok = (database, worker, scheduler) == ("ok", "running", "running")
    return Health(
        status="ok" if ok else "degraded",
        version=__version__,
        database=database,
        worker=worker,
        scheduler=scheduler,
    )


@router.get(
    "/diagnostics", operation_id="system_diagnostics", dependencies=[require(SETTINGS_READ)]
)
async def diagnostics(request: Request) -> DiagnosticsReport:
    """The diagnostics report, and the same as redacted text (CFG-10, SEC-7)."""
    state = request.app.state
    settings = state.settings
    status, current = await database_status(settings.database_url, may_create=False)
    engine: AsyncEngine | None = getattr(state, "engine", None) if current else None
    runtime = Runtime(
        worker=worker_state(getattr(state, "worker", None)),
        scheduler=scheduler_state(
            getattr(state, "scheduler", None),
            getattr(state, "scheduler_started_at", None),
            dt.datetime.now(dt.UTC),
        ),
    )
    sources = Sources(
        settings=settings,
        database=Database(database_kind(settings.database_url), status, engine),
        instances=getattr(state, "plugin_instances", None),
        runtime=runtime,
    )
    return await collect(sources)


def worker_state(worker: Worker | None) -> str:
    """The worker's state, as health reports it."""
    if worker is None:
        return "stopped"
    return {WorkerState.NEW: "starting"}.get(worker.state, str(worker.state))


def scheduler_state(
    scheduler: Scheduler | None, started_at: dt.datetime | None, now: dt.datetime
) -> str:
    """``running``, ``late`` or ``stopped``.

    Late means no tick has finished without an error since
    ``LATE_AFTER_INTERVALS`` intervals ago, counting from its start until the
    first one has.
    """
    if scheduler is None or not scheduler.running:
        return "stopped"
    last = scheduler.last_tick_at or started_at
    if last is not None and now - last > LATE_AFTER_INTERVALS * scheduler.interval:
        return "late"
    return "running"


async def _database_answers(state: State) -> bool:
    """Whether the database answered ``SELECT 1``, at most ``DATABASE_CHECK_EVERY`` ago."""
    engine: AsyncEngine | None = getattr(state, "engine", None)
    if engine is None:
        return False
    checked: tuple[AsyncEngine, float, bool] | None = getattr(state, "database_checked", None)
    if checked is not None:
        last_engine, at, answered = checked
        if last_engine is engine and time.monotonic() - at < DATABASE_CHECK_EVERY:
            return answered
    answered = await _select_one(engine)
    state.database_checked = (engine, time.monotonic(), answered)
    return answered


async def _select_one(engine: AsyncEngine) -> bool:
    try:
        async with asyncio.timeout(DATABASE_TIMEOUT):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
    except Exception as exc:  # for any reason; the reason goes to the log, not the answer
        log.warning("health check: the database did not answer: %s", type(exc).__name__)
        return False
    return True

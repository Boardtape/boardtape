# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""FastAPI application factory."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from starlette.applications import Starlette
from starlette.types import ASGIApp

from .. import __version__
from ..auth import audit
from ..auth.setup import SetupState
from ..builtin.source_youtube import override, sidecar
from ..config import Settings, get_settings
from ..db.engine import create_engine, ensure_sqlite_parent_dir
from ..db.models import JobStatus, PluginKind
from ..jobs import (
    DatabaseJobBackend,
    JobRecord,
    JobRetention,
    Scheduler,
    Worker,
    job_log_writer,
)
from ..jobs.events import EventBus
from ..jobs.fake import FAKE_JOB_KIND, FakeJobs
from ..pipeline.core import after_lease_expired
from ..pipeline.runner import Pipeline
from ..pipeline.sweep import StagingSweep
from ..pipeline.trash import TrashSweep
from ..plugins import load_plugins
from ..plugins.defaults import create_default_instances
from ..plugins.instances import PluginInstances
from ..secrets import load_or_create_key
from . import v1
from .deps import actor_sources
from .docs import OPENAPI_PATH, mount_api_docs
from .errors import ERROR_RESPONSES, add_error_handlers
from .guards import (
    MAX_BODY_BYTES,
    BodyLimit,
    CSRFGuard,
    HeadFallback,
    HomeAssistantAdminGuard,
    HostGuard,
    OwnPortPrefixGuard,
    allowed_host_names,
)
from .ingress import IngressGate
from .openapi import declare_security
from .security import SECURITY_HEADERS, SecurityHeadersMiddleware
from .setup_gate import add_setup_gate
from .ui import mount_ui, url_prefix
from .v1 import ingest_tracklists, performances
from .v1.events import event_bus

__all__ = [
    "MAX_BODY_BYTES",
    "SCHEDULER_GRACE",
    "SECURITY_HEADERS",
    "WORKER_CANCEL_WAIT",
    "WORKER_GRACE",
    "begin_shutdown",
    "create_app",
]


log = logging.getLogger(__name__)


class _App(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Outermost, around Starlette's ServerErrorMiddleware: added with
        # add_middleware() they would sit inside it and miss the 500 responses.
        # IngressGate is outside the headers, which depend on what it decided.
        settings: Settings = self.state.settings
        return IngressGate(
            SecurityHeadersMiddleware(super().build_middleware_stack()),
            enabled=settings.home_assistant.enabled,
            own_port=settings.home_assistant.port,
        )

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is None:
            self.openapi_schema = declare_security(super().openapi())
        return self.openapi_schema


#: How long running jobs get to finish when the server stops, then how long a
#: cancelled one gets to end, and how long a scheduler tick in progress gets.
#: Together they stay within ``cli.serve.GRACEFUL_SHUTDOWN_TIMEOUT`` (10 s),
#: which also bounds the app's shutdown on a second Ctrl-C, and within the 10 s
#: Docker waits after SIGTERM by default. A job cut short is released, not
#: failed, and runs again on the next start without losing an attempt (REL-3).
WORKER_GRACE = dt.timedelta(seconds=5)
WORKER_CANCEL_WAIT = dt.timedelta(seconds=2)
SCHEDULER_GRACE = dt.timedelta(seconds=2)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Startup steps in order (plan rule 10); each registers its own stop,
        # so shutdown runs them in reverse, and a step that fails stops those
        # that had started. The engine is disposed last.
        async with AsyncExitStack() as stack:
            engine = _open_database(app, settings, stack)
            _discover_plugins(app, settings)
            await _open_plugin_instances(app, settings, stack)
            await _create_default_instances(app, engine)
            await _check_ytdlp_update(app, settings, engine, stack)
            backend = _create_job_backend(app, engine)
            _create_pipeline(app, settings, engine, backend)
            await _start_worker(app, settings, engine, backend, stack)
            await _start_scheduler(app, engine, backend, stack)
            await _start_job_retention(app, engine, stack)
            await _start_staging_sweep(app, settings, engine, stack)
            await _start_trash_sweep(app, engine, backend, stack)
            stack.callback(_end_event_streams, app)
            yield

    app = _App(
        title="Boardtape",
        version=__version__,
        # Served below, by openapi(): FastAPI's own route would add each request's
        # root_path to the cached schema's servers, mixing one prefix into the
        # answers for another.
        openapi_url=None,
        # FastAPI's own docs page loads a floating swagger-ui-dist@5 from a CDN;
        # ours is opt-in and pinned (see .docs).
        docs_url=None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    #: The settings ``serve`` was given as options, by name: they win over ``settings``.
    app.state.command_line = {}
    #: Where a request's actor comes from, in order (see .deps).
    app.state.actor_sources = actor_sources(settings)
    #: Whether an administrator exists yet, and the setup token (see ..auth.setup).
    app.state.setup = SetupState()
    add_error_handlers(app)
    #: Every plugin found at startup, loaded or quarantined: filled in by lifespan.
    app.state.plugins = []
    #: Job kinds the worker runs besides the pipeline's, and what runs each: the
    #: fake job's, when it is on. A test adds its own before startup.
    app.state.job_handlers = {}
    _add_fake_jobs(app, settings)
    server = settings.server

    # Middleware, outermost first (add_middleware() puts each new layer outside
    # the previous ones, so they are added innermost first below):
    #
    #   IngressGate                Ingress or not (ADR-0023), forged headers removed,
    #                              the prefix applied; HA-10's own port under
    #                              /boardtape/, never Ingress (see _App)
    #   SecurityHeadersMiddleware  every response, 500s included (see _App)
    #   ServerErrorMiddleware      Starlette's; answers via errors.internal_error
    #   HostGuard                  unknown Host -> 400, before anything else runs;
    #                              through Ingress, any single well-formed Host
    #   OwnPortPrefixGuard         on HA-10's own port, /boardtape -> 307 to
    #                              /boardtape/, any other path outside it -> 404
    #   HomeAssistantAdminGuard    Ingress from a non-administrator -> 403
    #                              (app mode only; ADR-0023 decision 14)
    #   CORSMiddleware             outside the guards below, so the configured
    #                              web client can read their errors
    #   CSRFGuard                  cross-site writes -> 403, form body types -> 415
    #   BodyLimit                  bodies over MAX_BODY_BYTES -> 413; the tracklist
    #                              routes allow 3 MiB, the artwork upload 10 MiB (SEC-4)
    #   HeadFallback               HEAD on GET routes
    #   SetupGate                  before setup: pages -> 307 to setup, the rest -> 503
    #                              (not in app mode; see .setup_gate)
    #   (FastAPI's ExceptionMiddleware and the router)
    add_setup_gate(app, settings)
    app.add_middleware(HeadFallback)
    app.add_middleware(
        BodyLimit,
        max_bytes=MAX_BODY_BYTES,
        larger={
            ingest_tracklists.PATH: ingest_tracklists.BODY_LIMIT_BYTES,
            performances.ARTWORK_PATH: performances.ARTWORK_BODY_LIMIT_BYTES,
        },
    )
    app.add_middleware(
        CSRFGuard, base_url=server.base_url, cors_origins=settings.cors.allowed_origins
    )
    if settings.cors.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors.allowed_origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        )
    if settings.home_assistant.enabled:
        app.add_middleware(HomeAssistantAdminGuard)
    if settings.home_assistant.enabled and settings.home_assistant.port is not None:
        app.add_middleware(OwnPortPrefixGuard)
    # Raises SettingsError for a base_url or allowed_hosts name IDNA refuses.
    app.add_middleware(
        HostGuard,
        names=allowed_host_names(server.base_url, server.allowed_hosts),
        home_assistant=settings.home_assistant.enabled,
    )

    app.include_router(v1.router, prefix="/api/v1", responses=ERROR_RESPONSES)

    app.get(OPENAPI_PATH, include_in_schema=False)(_openapi)

    if server.api_docs:
        mount_api_docs(app)
    app.state.ui = mount_ui(app, settings.web.dist)
    return app


async def _openapi(request: Request) -> JSONResponse:
    """The OpenAPI schema, naming the prefix the request came under.

    Not a closure over the app: FastAPI keeps every endpoint it has called in
    process-wide caches, which would then keep the whole app alive too.
    """
    schema = request.app.openapi()
    prefix = url_prefix(request.scope)
    if prefix:  # the API is under the prefix too, for the docs page's "Try it out"
        schema = {**schema, "servers": [{"url": prefix}]}
    return JSONResponse(schema)


def _add_fake_jobs(app: FastAPI, settings: Settings) -> None:
    """The fake job kind, only while ``development.fake_jobs`` is on (``boardtape.jobs.fake``).

    For development and the browser end-to-end tests. Off, which is the
    default, nothing is registered and ``POST /api/v1/development/fake-jobs``
    answers 404.
    """
    if not settings.development.fake_jobs:
        return
    app.state.job_handlers[FAKE_JOB_KIND] = FakeJobs().run
    log.warning(
        "development.fake_jobs is on: this server runs fake jobs, for development and "
        "testing only. Turn it off in an install that keeps real recordings."
    )


# ---------------------------------------------------------------- startup steps


def _open_database(app: FastAPI, settings: Settings, stack: AsyncExitStack) -> AsyncEngine:
    """The engine, on ``app.state.engine``; disposed last on shutdown."""
    ensure_sqlite_parent_dir(settings.database_url)
    engine = create_engine(settings.database_url, echo=settings.database.echo)
    app.state.engine = engine
    stack.push_async_callback(engine.dispose)
    return engine


def _discover_plugins(app: FastAPI, settings: Settings) -> None:
    """Every installed plugin, loaded or quarantined, on ``app.state.plugins``."""
    app.state.plugins = load_plugins(settings.data_dir)


async def _open_plugin_instances(
    app: FastAPI, settings: Settings, stack: AsyncExitStack
) -> PluginInstances:
    """The plugin instances, on ``app.state.plugin_instances`` (work package 4.2).

    Reads the secrets key from the data directory, creating it there the
    first time (``boardtape.secrets``), and opens the core's own HTTP client,
    which no plugin gets: each instance has one of its own (ADR-0028).
    Shutdown closes every live plugin object, then the client. The
    deployment's own defaults for a built-in plugin are passed here (#202).
    """
    sidecar.configure(home_assistant=settings.home_assistant.enabled)
    stack.callback(sidecar.configure, home_assistant=False)
    key = load_or_create_key(settings.data_dir)
    http = httpx.AsyncClient()
    stack.push_async_callback(http.aclose)
    instances = PluginInstances(app.state.plugins, key, http, defaults=plugin_defaults(settings))
    stack.push_async_callback(instances.aclose)
    app.state.plugin_instances = instances
    return instances


def plugin_defaults(settings: Settings) -> dict[tuple[str, str], dict[str, str]]:
    """The deployment's own defaults for built-in plugins' settings (#202); ``doctor`` too."""
    return {(PluginKind.SOURCE, "youtube"): {"pot_base_url": settings.youtube.pot_base_url}}


async def _create_default_instances(app: FastAPI, engine: AsyncEngine) -> list[int]:
    """The default source instances of a fresh install (work package 4.11, SRC-9).

    An instance of the built-in YouTube source, named *YouTube*, with default
    settings, unless that source has ever had one (``boardtape.plugins.defaults``).
    The same in Home Assistant app mode. It contacts nothing: no plugin object
    is built and no health check runs (SEC-6). Before the worker starts, so
    nothing else is writing yet.
    """
    return await create_default_instances(engine, app.state.plugin_instances)


async def _check_ytdlp_update(
    app: FastAPI, settings: Settings, engine: AsyncEngine, stack: AsyncExitStack
) -> None:
    """Where *Update yt-dlp now* installs, and whether the image has caught up (SRC-8).

    The tools directory is ``<data_dir>/tools/yt-dlp``. A yt-dlp installed
    there that the bundled one is as new as, or newer than, is deactivated and
    deleted, and the audit log says so (ADR-0005). Contacts nothing. Before
    the worker starts, so no download is running it.
    """
    root = settings.data_dir / override.TOOLS_DIR
    override.configure(root)
    stack.callback(override.configure, None)
    index = settings.development.package_index
    app.state.ytdlp_updater = override.Updater(root, index or override.PYPI)
    if index:
        log.warning(
            "development.package_index is set: Update yt-dlp now downloads from %s, not "
            "from the Python package index. For development and testing only.",
            index,
        )
    gone = await override.supersede(root)
    if gone is None:
        return
    bundled = override.bundled_version()
    log.info(
        "The yt-dlp installed by Update yt-dlp now (%s) is not newer than the one in this "
        "image (%s), so it is no longer used, and was deleted.",
        gone.version,
        bundled,
    )
    async with AsyncSession(engine) as db:
        await audit.record(
            db,
            audit.SYSTEM,
            audit.YT_DLP_SUPERSEDED,
            audit.Target("tool", override.YTDLP_PACKAGE),
            details={"version": gone.version, "bundled_version": bundled},
        )
        await db.commit()


def _create_job_backend(app: FastAPI, engine: AsyncEngine) -> DatabaseJobBackend:
    """The one job backend, on ``app.state.job_backend``, shared by everything that queues.

    Each change it commits goes to the event bus, for the live streams, and a
    job that becomes queued wakes the worker, so a job queued through this
    backend (by a route or by the scheduler) starts without waiting for the
    worker's next poll.

    A pipeline step whose lease ran out on its last attempt is failed by the
    backend, not by its handler: ``after_lease_expired`` then marks its
    performance, in the same transaction (PIPE-1, bug #167).

    The event bus is new with each startup: the last shutdown closed the old one.
    """
    bus = app.state.event_bus = EventBus()

    def job_changed(job: JobRecord) -> None:
        bus.job_changed(job)
        worker: Worker | None = getattr(app.state, "worker", None)
        if worker is not None and job.status == JobStatus.QUEUED:
            worker.notify()

    backend = DatabaseJobBackend(
        engine, on_change=job_changed, on_lease_expired=after_lease_expired
    )
    app.state.job_backend = backend
    return backend


def _create_pipeline(
    app: FastAPI, settings: Settings, engine: AsyncEngine, backend: DatabaseJobBackend
) -> Pipeline:
    """The pipeline, on ``app.state.pipeline``: its jobs run in the worker (work package 4.5).

    Its tools are the ``tools.ffmpeg`` and ``tools.ffprobe`` settings, and its
    files live in ``work_dir`` beside the jobs' own directories, but for an
    uploaded artwork, which is kept in ``data_dir``.
    """
    pipeline = Pipeline(
        engine,
        backend,
        app.state.plugin_instances,
        work_dir=settings.work_dir,
        data_dir=settings.data_dir,
        tools=settings.tools,
        import_roots=settings.imports.roots,
    )
    app.state.pipeline = pipeline
    return pipeline


async def _start_worker(
    app: FastAPI,
    settings: Settings,
    engine: AsyncEngine,
    backend: DatabaseJobBackend,
    stack: AsyncExitStack,
) -> Worker:
    """The worker, on ``app.state.worker``, running the pipeline's job kinds and
    those in ``app.state.job_handlers``.

    Stopped after the scheduler: running jobs get ``WORKER_GRACE`` to finish,
    then are cancelled and released.
    """
    worker = Worker(
        backend,
        {**app.state.pipeline.handlers(), **app.state.job_handlers},
        work_dir=settings.work_dir,
        write_log=job_log_writer(engine),
    )
    app.state.worker = worker
    await worker.start()
    stack.push_async_callback(worker.stop, WORKER_GRACE, cancel_wait=WORKER_CANCEL_WAIT)
    return worker


async def _start_scheduler(
    app: FastAPI, engine: AsyncEngine, backend: DatabaseJobBackend, stack: AsyncExitStack
) -> Scheduler:
    """The scheduler, on ``app.state.scheduler``; its first tick is the catch-up run.

    Stopped before the worker, so that nothing new is queued while running
    jobs finish.
    """
    scheduler = Scheduler(engine, backend)
    app.state.scheduler = scheduler
    app.state.scheduler_started_at = dt.datetime.now(dt.UTC)
    await scheduler.start()
    stack.push_async_callback(scheduler.stop, SCHEDULER_GRACE)
    return scheduler


async def _start_job_retention(
    app: FastAPI, engine: AsyncEngine, stack: AsyncExitStack
) -> JobRetention:
    """Job retention, on ``app.state.job_retention``: finished jobs go after 90 days (ACT-7).

    It runs once now, then every 6 hours, and is stopped first on shutdown.
    Stopping cancels a run in progress at once: the next start finishes it.
    """
    retention = JobRetention(engine)
    app.state.job_retention = retention
    await retention.start()
    stack.push_async_callback(retention.stop)
    return retention


async def _start_staging_sweep(
    app: FastAPI, settings: Settings, engine: AsyncEngine, stack: AsyncExitStack
) -> StagingSweep:
    """The staging sweep, on ``app.state.staging_sweep`` (work package 4.6, PUB-10).

    Its first run, at once and in the background, is the startup sweep: the
    temp files and job folders that jobs killed with the last server left in
    the libraries and in ``work_dir`` go, and a running job's stay. It runs
    again 2 minutes later, once a killed server's leases have run out, then
    every 6 hours, and is stopped first on shutdown.
    """
    sweep = StagingSweep(engine, app.state.plugin_instances, settings.work_dir)
    app.state.staging_sweep = sweep
    await sweep.start()
    stack.push_async_callback(sweep.stop)
    return sweep


async def _start_trash_sweep(
    app: FastAPI, engine: AsyncEngine, backend: DatabaseJobBackend, stack: AsyncExitStack
) -> TrashSweep:
    """The trash sweep, on ``app.state.trash_sweep`` (work package 6.6, REC-8).

    It runs once now, then every 6 hours, and queues the purge of each
    performance deleted more than 30 days ago (``boardtape.pipeline.trash``).
    It is stopped first on shutdown.
    """
    sweep = TrashSweep(engine, backend)
    app.state.trash_sweep = sweep
    await sweep.start()
    stack.push_async_callback(sweep.stop)
    return sweep


def _end_event_streams(app: Starlette) -> None:
    """End every open event stream with ``reconnect closed``, and any opened later."""
    event_bus(app).close()


def begin_shutdown(app: object) -> None:
    """What the server does as soon as it starts to shut down, before the lifespan's turn.

    The server waits for open connections to finish before it runs the
    lifespan's shutdown, so the event streams, which would stay open for up
    to 4 minutes, are ended here. ``cli.serve``'s server calls it; anything
    that is not a Boardtape app is left alone.
    """
    if isinstance(app, Starlette):
        _end_event_streams(app)

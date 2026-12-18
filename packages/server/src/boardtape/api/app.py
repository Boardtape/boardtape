# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.responses import Response
from starlette.types import ASGIApp

from .. import __version__
from ..config import Settings, get_settings
from ..db.engine import create_engine, ensure_sqlite_parent_dir
from ..plugins import load_plugins
from . import v1
from .docs import OPENAPI_PATH, mount_api_docs
from .guards import (
    MAX_BODY_BYTES,
    BodyLimit,
    CSRFGuard,
    HeadFallback,
    HostGuard,
    allowed_host_names,
    json_error,
)
from .ingress import IngressGate
from .security import SECURITY_HEADERS, SecurityHeadersMiddleware
from .ui import mount_ui, url_prefix

__all__ = ["MAX_BODY_BYTES", "SECURITY_HEADERS", "create_app"]


class _App(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Outermost, around Starlette's ServerErrorMiddleware: added with
        # add_middleware() they would sit inside it and miss the 500 responses.
        # IngressGate is outside the headers, which depend on what it decided.
        settings: Settings = self.state.settings
        return IngressGate(
            SecurityHeadersMiddleware(super().build_middleware_stack()),
            enabled=settings.home_assistant.enabled,
        )


async def internal_error(request: Request, exc: Exception) -> Response:
    """Unhandled exceptions: a JSON 500 with no detail (the traceback goes to the log)."""
    return json_error(500, "Internal Server Error")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_sqlite_parent_dir(settings.database_url)
        engine = create_engine(settings.database_url, echo=settings.database.echo)
        app.state.engine = engine
        try:
            app.state.plugins = load_plugins(settings.data_dir)
            yield
        finally:
            await engine.dispose()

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
        exception_handlers={Exception: internal_error},
    )
    app.state.settings = settings
    #: Every plugin found at startup, loaded or quarantined: filled in by lifespan.
    app.state.plugins = []
    server = settings.server

    # Middleware, outermost first (add_middleware() puts each new layer outside
    # the previous ones, so they are added innermost first below):
    #
    #   IngressGate                Ingress or not (ADR-0023), forged headers removed,
    #                              the prefix applied (see _App)
    #   SecurityHeadersMiddleware  every response, 500s included (see _App)
    #   ServerErrorMiddleware      Starlette's; answers via internal_error
    #   HostGuard                  unknown Host -> 400, before anything else runs
    #   CORSMiddleware             outside the guards below, so the configured
    #                              web client can read their errors
    #   CSRFGuard                  cross-site writes -> 403, form body types -> 415
    #   BodyLimit                  bodies over MAX_BODY_BYTES -> 413
    #   HeadFallback               HEAD on GET routes
    #   (FastAPI's ExceptionMiddleware and the router)
    app.add_middleware(HeadFallback)
    app.add_middleware(BodyLimit, max_bytes=MAX_BODY_BYTES)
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
    # Raises SettingsError for a base_url or allowed_hosts name IDNA refuses.
    app.add_middleware(HostGuard, names=allowed_host_names(server.base_url, server.allowed_hosts))

    app.include_router(v1.router, prefix="/api/v1")

    @app.get(OPENAPI_PATH, include_in_schema=False)
    async def openapi(request: Request) -> JSONResponse:
        schema = app.openapi()
        prefix = url_prefix(request.scope)
        if prefix:  # the API is under the prefix too, for the docs page's "Try it out"
            schema = {**schema, "servers": [{"url": prefix}]}
        return JSONResponse(schema)

    if server.api_docs:
        mount_api_docs(app)
    app.state.ui = mount_ui(app, settings.web.dist)
    return app

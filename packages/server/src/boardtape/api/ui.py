# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Serve the web UI: the built SPA when present, else a self-contained placeholder.

The SPA is the router's *default* handler rather than a mount at ``/``: a mount
there would match every path, so a wrong method on a real API route would reach
the static files (405 from them instead of the router's) and unknown ``/api/...``
paths would not get the API's JSON 404.

Caching: ``index.html`` (served for ``/`` and every client-side route) is sent
with ``Cache-Control: no-cache`` so browsers revalidate it after an upgrade; a
stale index would point at hashed bundles that no longer exist (blank UI).
Files under ``/assets/`` carry a content hash in their name and are immutable.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path, PurePath

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import __version__
from .security import content_security_policy, csp_hash

log = logging.getLogger(__name__)

BUNDLED_WEB = Path(__file__).resolve().parent.parent / "web"
ASSETS_DIR = "assets"
NO_CACHE = "no-cache"
IMMUTABLE = "public, max-age=31536000, immutable"


type PathLike = str | os.PathLike[str]


def route_path(scope: Scope) -> str:
    """The request path below the app's ``root_path`` (as Starlette routes it)."""
    path: str = scope["path"]
    root: str = scope.get("root_path", "")
    if root and path.startswith(root) and path[len(root) : len(root) + 1] in ("", "/"):
        return path[len(root) :]
    return path


def is_api_path(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


class SPAStaticFiles(StaticFiles):
    """Static files with an index.html fallback for client-side routes.

    A missing path falls back to ``index.html`` unless it is under ``/assets/``
    (a missing bundle must stay a 404) or leaves the directory. Paths that exist
    but are refused (symlinks pointing outside the directory) stay 404 too.
    """

    def __init__(self, directory: PathLike) -> None:
        super().__init__(directory=directory, html=False)
        self.root = os.path.realpath(directory)

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await self._get_response(path, scope)
        except HTTPException as exc:
            # StaticFiles answers 401 when the OS refuses to read a path. That is a
            # broken install (file modes in web.dist), not a client error.
            if exc.status_code != 401:
                raise
            log.error("permission denied reading %r under web.dist; check its file modes", path)
            raise HTTPException(status_code=500) from None

    async def _get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code == 404 and self._is_client_route(path):
                return await super().get_response("index.html", scope)
            raise

    def _is_client_route(self, path: str) -> bool:
        if path in ("", "."):
            return True
        parts = PurePath(path).parts
        if not parts or ".." in parts or PurePath(path).is_absolute():
            return False
        if parts[0] == ASSETS_DIR or parts[-1].endswith((".js", ".mjs")):
            return False  # a missing script is a 404, never index.html
        assert self.directory is not None
        return not os.path.lexists(os.path.join(self.directory, path))

    def file_response(
        self,
        full_path: PathLike,
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        # FileResponse opens the file only after sending a 200 status line, so an
        # unreadable file would be a 200 with a cut-off body: refuse it here.
        if not os.access(full_path, os.R_OK):
            raise HTTPException(status_code=401)  # what StaticFiles uses; see get_response
        response = super().file_response(full_path, stat_result, scope, status_code)
        relative = os.path.relpath(full_path, self.root)
        if relative.endswith((".html", ".js")) and PurePath(relative).parts[:1] != (ASSETS_DIR,):
            # Pages, and unhashed scripts such as cut-opener.js (ADR-0004), must
            # not outlive a release in a browser cache.
            response.headers["Cache-Control"] = NO_CACHE
        elif PurePath(relative).parts[:1] == (ASSETS_DIR,):
            response.headers["Cache-Control"] = IMMUTABLE
        return response


class UIFallback:
    """Router default: the SPA for UI paths, the router's own 404 for ``/api``."""

    def __init__(self, static: SPAStaticFiles, not_found: ASGIApp) -> None:
        self.static = static
        self.not_found = not_found

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_api_path(route_path(scope)):
            await self.not_found(scope, receive, send)
            return
        await self.static(scope, receive, send)


#: The placeholder's only inline code; the page's CSP allows it by hash.
PLACEHOLDER_STYLE = """
  :root { color-scheme: light dark; --ink: #0b0b0b; --paper: #fafaf7; --tape: #f2c230; }
  @media (prefers-color-scheme: dark) { :root { --ink: #f4f4f0; --paper: #0d0d0d; } }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
         background: var(--paper); color: var(--ink);
         font: 16px/1.5 "Helvetica Neue", Helvetica, Arial, sans-serif; }
  main { width: min(36rem, 90vw); }
  h1 { font-size: 3rem; letter-spacing: -0.03em; margin: 0 0 .5rem; }
  .tape { display: inline-block; background: var(--tape); color: #0b0b0b;
          padding: .1rem .5rem; transform: rotate(-1deg); font-weight: 700; }
  code, .tc { font-family: ui-monospace, "SF Mono", Menlo, monospace;
              font-variant-numeric: tabular-nums; }
"""

PLACEHOLDER = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Boardtape</title>
<style>{style}</style>
</head>
<body>
<main>
  <h1>Boardtape</h1>
  <p><span class="tape">PHASE 0</span> <span class="tc">00:00:00</span></p>
  <p>The web UI is not bundled in this build. The API is up:
     <a href="/api/v1/system/health"><code>/api/v1/system/health</code></a>.</p>
  <p class="tc">vVERSION</p>
</main>
</body>
</html>
""".replace("{style}", PLACEHOLDER_STYLE)
PLACEHOLDER_CSP = content_security_policy(style_src=csp_hash(PLACEHOLDER_STYLE))


def mount_ui(app: FastAPI, dist: Path | None) -> str:
    """Install the UI and say which kind ("spa" or "placeholder").

    A configured ``dist`` without an ``index.html`` is logged as an error (the
    API keeps working, with the placeholder page as UI).
    """
    root = dist or BUNDLED_WEB
    if (root / "index.html").is_file():
        app.router.default = UIFallback(SPAStaticFiles(root), app.router.default)
        return "spa"
    if dist is not None:
        log.error("web.dist %s has no index.html; serving the placeholder page instead", dist)

    page = PLACEHOLDER.replace("VERSION", __version__)

    @app.get("/", include_in_schema=False)
    @app.get("/ingest", include_in_schema=False)
    async def placeholder() -> HTMLResponse:
        return HTMLResponse(
            page,
            headers={"Cache-Control": NO_CACHE, "Content-Security-Policy": PLACEHOLDER_CSP},
        )

    return "placeholder"

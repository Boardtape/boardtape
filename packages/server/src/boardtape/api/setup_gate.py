# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Before setup, send everything but health, static assets and setup to setup (SETUP-1).

Until an administrator exists (``boardtape.auth.setup``), a request for a page
gets a ``307`` to the setup page, ``<prefix>/setup``, and any other request
(the API, or a write to a page's path) gets ``503 setup.required`` with the
API's error body. Passed through untouched:

- health, ``/api/v1/system/health``;
- the setup routes, ``/api/v1/setup``, and the setup page, ``/setup``;
- static assets: the OpenAPI schema and the docs page, anything under
  ``/assets/``, and any file at the top of the UI (a last path segment with a
  dot, such as ``/favicon.svg`` or ``/cut-opener.js``). Client-side routes of
  the UI have no dot in them, so they count as pages.

The gate is the innermost middleware, inside the Host, cross-site and body
guards, so those still answer first. It is not installed in app mode, which
has no setup (ADR-0023 decision 17). Once setup is done it costs one
attribute read per request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.responses import RedirectResponse

from ..auth.setup import SETUP_PAGE, SetupState
from .docs import DOCS_PATH, OPENAPI_PATH
from .errors import SetupRequired, error_response
from .ui import ASSETS_DIR, is_api_path, route_path, url_prefix

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.types import ASGIApp, Receive, Scope, Send

    from ..config import Settings

__all__ = ["SETUP_API", "SetupGate", "add_setup_gate", "passes_before_setup"]

#: The setup routes' path (``api.v1.setup``).
SETUP_API = "/api/v1/setup"
HEALTH_PATH = "/api/v1/system/health"
_OPEN_PATHS = frozenset({HEALTH_PATH, OPENAPI_PATH, DOCS_PATH})
_PAGE_METHODS = frozenset({"GET", "HEAD"})


def _at_or_below(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def passes_before_setup(path: str) -> bool:
    """Whether a request for ``path`` (below the prefix) is served before setup."""
    if path in _OPEN_PATHS or _at_or_below(path, SETUP_API) or _at_or_below(path, SETUP_PAGE):
        return True
    if is_api_path(path):
        return False
    if _at_or_below(path, f"/{ASSETS_DIR}"):
        return True
    return "." in path.rsplit("/", 1)[-1]  # a file, not a client-side route


class SetupGate:
    """The ASGI middleware of the module docs. ``app.state.setup`` says whether setup is done."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope["app"].state
        setup: SetupState = state.setup
        path = route_path(scope)
        if passes_before_setup(path) or await setup.is_complete(getattr(state, "engine", None)):
            await self.app(scope, receive, send)
            return
        if is_api_path(path) or scope["method"] not in _PAGE_METHODS:
            response = error_response(SetupRequired())
        else:
            response = RedirectResponse(
                f"{url_prefix(scope)}{SETUP_PAGE}",
                status_code=307,
                headers={"Cache-Control": "no-store"},
            )
        await response(scope, receive, send)


def add_setup_gate(app: FastAPI, settings: Settings) -> None:
    """Install ``SetupGate`` outside Home Assistant. Call it before any other middleware.

    ``add_middleware`` puts each new layer outside the earlier ones, so added
    first, the gate is innermost.
    """
    if settings.home_assistant.enabled:
        return  # no setup in app mode (ADR-0023 decision 17)
    app.add_middleware(SetupGate)

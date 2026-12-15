# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Security headers sent on every response, and the middleware that adds them."""

from __future__ import annotations

import base64
import hashlib

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: The UI is one same-origin module script and stylesheet (no inline code), so
#: ``'self'`` covers it. React's ``style={...}`` goes through the CSSOM, which
#: ``style-src`` does not restrict. ``frame-ancestors 'none'`` (with
#: X-Frame-Options for old browsers) keeps /ingest out of other sites' frames:
#: the bookmarklet hand-off relies on an explicit click there (ADR-0004).
CSP_DIRECTIVES: dict[str, str] = {
    "default-src": "'self'",
    "object-src": "'none'",
    "base-uri": "'none'",
    "form-action": "'self'",
    "frame-ancestors": "'none'",
}


def content_security_policy(**overrides: str) -> str:
    """The default policy with some directives replaced (``style_src=...``)."""
    directives = CSP_DIRECTIVES | {name.replace("_", "-"): v for name, v in overrides.items()}
    return "; ".join(f"{name} {value}" for name, value in directives.items())


def csp_hash(source: str) -> str:
    """A CSP hash source (``'sha256-...'``) for one inline ``<script>`` or ``<style>``."""
    digest = hashlib.sha256(source.encode()).digest()
    return f"'sha256-{base64.b64encode(digest).decode()}'"


#: Sent on every response unless the handler set the header itself (the
#: placeholder page and the API docs set their own Content-Security-Policy).
#: COOP same-origin cuts the opener link between the UI and the 1001tracklists
#: tab that opened it with window.open, in both directions, but browsers only
#: apply COOP in secure contexts (HTTPS and localhost). On plain HTTP the
#: opener link survives. The UI cuts it from our side with
#: ``window.opener = null`` in ``web/public/cut-opener.js``, a classic script
#: that runs before the app bundle does; in the ADR-0004 spike that line (on a
#: stand-in page) also stopped the opener navigating the tab. Until it runs the
#: opener can still navigate the tab, and it can always read ``closed``.
SECURITY_HEADERS = {
    "Content-Security-Policy": content_security_policy(),
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)

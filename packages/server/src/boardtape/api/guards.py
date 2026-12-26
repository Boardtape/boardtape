# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Request guards that run before any route: Host, cross-site writes, body size, HEAD.

All of them answer with the API's usual JSON error body, ``.errors.ErrorResponse``,
each with its own code, and never echo the offending header back.

Host policy (DNS rebinding). A hostile page can point its own name at this
server's address; the browser then sends that name in ``Host``. So a request is
served only when ``Host`` is a loopback name (``localhost``, ``*.localhost``),
an IP literal (``192.0.2.10``, ``[2001:db8::1]``, with or without a port: a
rebinding attack always carries the attacker's *name*), ``server.base_url``'s
host, or one of ``server.allowed_hosts``. Anything else is a 400. An Ingress
request (``.ingress``) is the one exception (ADR-0023 decision 18): it is
answered under any single ``Host`` that ``split_host`` parses, because inside
Home Assistant the name is whatever the user reached Home Assistant by. A
rebinding page gets no Ingress request through: the Supervisor answers it
``401`` first, as it has no ``ingress_session`` cookie for that name. A
missing, repeated or malformed ``Host`` on an Ingress request is still a 400.

Home Assistant administrators only (ADR-0023 decision 14, PD-12). In app mode,
an Ingress request from a Home Assistant user who is not an administrator is
refused with 403 before any route runs: a short page for a page, the JSON
error for the API.

Cross-site writes (CSRF). POST, PUT, PATCH and DELETE are refused (403) when the
browser says the request comes from another site: ``Origin`` present and not
this instance's origin (``server.base_url``, or the request's own ``Host``) nor
one of ``cors.allowed_origins``; or ``Sec-Fetch-Site`` present and neither
``same-origin`` nor ``none``, unless ``Origin`` is a configured CORS origin.
``same-site`` is refused too: on a home network that is any other service under
the same registrable domain. Requests with neither header (curl, scripts, API
clients) pass. Bodies sent as ``text/plain`` or
``application/x-www-form-urlencoded``, the types an HTML form or a "simple"
cross-origin fetch can send without a preflight, are refused (415).

Body size. A request body larger than ``MAX_BODY_BYTES`` is refused with 413,
up front from ``Content-Length`` and otherwise once the bytes received pass the
limit. Routes that take more raise it with ``BodyLimit(larger=...)``: the
tracklist routes allow 3 MiB, the artwork upload 10 MiB (SEC-4).

HEAD. Wherever GET is served, HEAD is too (uptime checkers use it): a route
without its own HEAD handler answers 405, and the request is then run again as
GET with the body dropped. Routes that answer HEAD themselves (the static files)
keep doing so.
"""

from __future__ import annotations

import html
import ipaddress
import logging
import re
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

import idna
from pydantic_settings import SettingsError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..auth.home_assistant import identity_of
from .errors import (
    ApiError,
    CrossSiteRefused,
    HomeAssistantAdminRequired,
    HostMalformed,
    HostNotAllowed,
    NotFound,
    RequestTooLarge,
    UnsupportedContentType,
    error_response,
)
from .ingress import OUTSIDE_PREFIX_KEY, OWN_PORT_PREFIX, ingress_of
from .ui import route_path

log = logging.getLogger(__name__)

#: Largest request body the API accepts by default (1 MiB). Routes that take
#: more get their own, larger limit through ``BodyLimit(larger={path_prefix: bytes})``.
MAX_BODY_BYTES = 1024 * 1024

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Body types a cross-site HTML form or no-preflight fetch can send. The API
#: speaks JSON (and, for uploads, multipart/form-data).
REFUSED_CONTENT_TYPES = frozenset({"text/plain", "application/x-www-form-urlencoded"})

#: ``Sec-Fetch-Site`` values a write may carry without a configured CORS origin.
SAFE_FETCH_SITES = frozenset({"same-origin", "none"})

DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


# ---- Host ----------------------------------------------------------------------


def split_host(value: str) -> tuple[str, int | None] | None:
    """``Host`` as (lowercase name or literal, port), or None if malformed.

    IPv6 literals keep their brackets; a trailing dot on a name is dropped
    (``example.org.`` is ``example.org``).
    """
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None
        host, rest = value[: end + 1].lower(), value[end + 1 :]
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return None
        if rest and not rest.startswith(":"):
            return None
        port = rest[1:]
    else:
        host, _, port = value.partition(":")
        host = host.lower()
        if host.endswith("."):
            host = host[:-1]
        if not host or ":" in port:
            return None
    if not port:
        return host, None
    if not (port.isascii() and port.isdigit() and len(port) <= 5 and int(port) <= 65535):
        return None
    return host, int(port)


def is_ip_literal(host: str) -> bool:
    """An IPv4 or IPv6 address, the latter with or without brackets."""
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_loopback_name(host: str) -> bool:
    """``localhost`` and its subdomains, which browsers resolve to loopback themselves."""
    return host == "localhost" or host.endswith(".localhost")


def host_name(name: str, setting: str) -> str:
    """A configured host name as browsers send it in ``Host``: lowercase, punycode.

    Internationalised names are converted with IDNA 2008 / UTS 46 (non-
    transitional, so ``faß.example`` is ``xn--fa-hia.example``, as browsers
    send it). A name that cannot be converted is a configuration error.
    """
    name = name.strip().lower()
    if name.endswith("."):
        name = name[:-1]
    if name.isascii() or is_ip_literal(name):
        return name
    try:
        return idna.encode(name, uts46=True, transitional=False).decode("ascii")
    except idna.IDNAError:
        raise SettingsError(
            f"{setting}: {name!r} is not a valid domain name (write it in punycode, "
            "e.g. xn--bcher-kva.example)"
        ) from None


def allowed_host_names(base_url: str | None, allowed_hosts: Iterable[str] = ()) -> frozenset[str]:
    """Host names accepted besides loopback names and IP literals."""
    names = {host_name(name, "server.allowed_hosts") for name in allowed_hosts}
    if base_url:
        hostname = urlsplit(base_url).hostname  # never the user:password part
        if hostname:
            names.add(host_name(hostname, "server.base_url"))
    return frozenset(name for name in names if name and not is_ip_literal(name))


def host_allowed(value: str, names: frozenset[str]) -> bool:
    parsed = split_host(value)
    if parsed is None:
        return False
    host = parsed[0]
    return is_ip_literal(host) or is_loopback_name(host) or host in names


#: Inside the Home Assistant app, what a refused name is told to do, and what
#: the log says of it (HA-2, #544). The app's user lists these names in one
#: place, the app's option, and the app shows it under this name. It has no
#: ``server.base_url`` to set, and no ``server.allowed_hosts`` by that name.
APP_HOST_HINT = (
    "If this is the address of Boardtape's own port, add the name to "
    "Host names for the own port, on the Boardtape app's Configuration tab in Home Assistant."
)
_REFUSED = (
    "refused a request for Host %r: not a loopback name, an IP address, "
    "server.base_url's host or in server.allowed_hosts"
)
_REFUSED_IN_THE_APP = (
    "refused a request for Host %r: not a loopback name, an IP address "
    "or one of the app's Host names for the own port"
)


class HostGuard:
    """Refuse requests whose ``Host`` this instance doesn't answer to (DNS rebinding).

    ``home_assistant`` changes only what a refusal says, never what is refused.
    """

    def __init__(
        self, app: ASGIApp, names: frozenset[str], *, home_assistant: bool = False
    ) -> None:
        self.app = app
        self.names = names
        self.home_assistant = home_assistant

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        hosts = Headers(scope=scope).getlist("host")
        if ingress_of(scope) is not None:
            # Decision 18: any single, well-formed name through Ingress.
            if len(hosts) == 1 and split_host(hosts[0]) is not None:
                await self.app(scope, receive, send)
                return
            log.warning("refused an Ingress request with a missing, repeated or malformed Host")
            await refuse(scope, receive, send, HostMalformed())
            return
        if len(hosts) == 1 and host_allowed(hosts[0], self.names):
            await self.app(scope, receive, send)
            return
        log.warning(
            _REFUSED_IN_THE_APP if self.home_assistant else _REFUSED,
            hosts[0][:255] if len(hosts) == 1 else hosts[:2],
        )
        hint = APP_HOST_HINT if self.home_assistant else None
        await refuse(scope, receive, send, HostNotAllowed(hint=hint))


async def refuse(scope: Scope, receive: Receive, send: Send, error: ApiError) -> None:
    if scope["type"] == "websocket":
        # Closing before accepting makes the server answer the handshake with 403.
        await send({"type": "websocket.close", "code": 1008, "reason": ""})
        return
    await error_response(error)(scope, receive, send)


# ---- HA-10's own port ----------------------------------------------------------------


class OwnPortPrefixGuard:
    """On HA-10's own port, a path outside ``/boardtape/`` (ADR-0023 decision 26).

    ``IngressGate`` marks such a request; this layer, inside the host check,
    answers it: ``/boardtape`` with a ``307`` to ``/boardtape/``, any other path
    with ``404``. Every route is served under the prefix only, so the session
    cookie, whose path is ``/boardtape/``, never reaches Home Assistant.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not scope.get(OUTSIDE_PREFIX_KEY):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http" and scope["path"] == OWN_PORT_PREFIX:
            query = scope.get("query_string", b"").decode("latin-1")
            location = f"{OWN_PORT_PREFIX}/" + (f"?{query}" if query else "")
            await RedirectResponse(location, status_code=307)(scope, receive, send)
            return
        await refuse(scope, receive, send, NotFound())


# ---- Home Assistant administrators only ------------------------------------------

#: The page a Home Assistant user who is not an administrator sees (decision 14).
#: Static: it names no one and echoes nothing from the request.
ADMIN_REQUIRED_PAGE = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Boardtape</title>
  </head>
  <body>
    <main>
      <h1>{html.escape(HomeAssistantAdminRequired.default_message)}</h1>
      <p>{html.escape(HomeAssistantAdminRequired.default_hint or "")}</p>
    </main>
  </body>
</html>
"""


class HomeAssistantAdminGuard:
    """Refuse Ingress requests from Home Assistant users who are not administrators.

    Installed in app mode only. Every other request, Ingress from an
    administrator or not Ingress at all, passes untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        identity = identity_of(scope)
        if identity is None or identity.is_admin:
            await self.app(scope, receive, send)
            return
        path = route_path(scope)
        if scope["type"] == "websocket" or path == "/api" or path.startswith("/api/"):
            await refuse(scope, receive, send, HomeAssistantAdminRequired())
            return
        page = HTMLResponse(
            ADMIN_REQUIRED_PAGE,
            status_code=HomeAssistantAdminRequired.status_code,
            headers={"Cache-Control": "no-store"},
        )
        await page(scope, receive, send)


# ---- Cross-site writes -----------------------------------------------------------

type Origin = tuple[str, str, int]


def parse_origin(value: str) -> Origin | None:
    """``scheme://host[:port]`` as (scheme, host, port), default ports filled in."""
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    return scheme, host, port if port is not None else DEFAULT_PORTS[scheme]


def config_origin(value: str, setting: str) -> Origin | None:
    """A configured origin, its host as browsers send it (punycode)."""
    origin = parse_origin(value)
    if origin is None:
        return None
    scheme, host, port = origin
    return scheme, host_name(host, setting), port


def same_host(origin: Origin, host_header: str) -> bool:
    """Whether ``Origin`` names the host and port the request was sent to.

    The scheme is not compared: behind a TLS-terminating proxy the request
    arrives as plain HTTP while the page's origin is https.
    """
    parsed = split_host(host_header)
    if parsed is None:
        return False
    host, port = parsed
    _, origin_host, origin_port = origin
    return host == origin_host and (port or DEFAULT_PORTS[origin[0]]) == origin_port


class CSRFGuard:
    """Refuse writes that a browser says come from another site (see the module docs)."""

    def __init__(
        self, app: ASGIApp, base_url: str | None = None, cors_origins: Iterable[str] = ()
    ) -> None:
        self.app = app
        self.cors_origins = {
            o for o in (config_origin(v, "cors.allowed_origins") for v in cors_origins) if o
        }
        own = config_origin(base_url, "server.base_url") if base_url else None
        self.own_origins = {own} if own else set()

    def cross_site(self, scope: Scope) -> bool:
        headers = Headers(scope=scope)
        origin_header = headers.get("origin")
        fetch_site = headers.get("sec-fetch-site")
        if origin_header is not None:
            origin = parse_origin(origin_header)  # "null" (opaque origins) is None
            if origin is not None and origin in self.cors_origins:
                return False
            if origin is None or not (
                origin in self.own_origins or same_host(origin, headers.get("host", ""))
            ):
                return True
        return fetch_site is not None and fetch_site.strip().lower() not in SAFE_FETCH_SITES

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        unsafe = scope["type"] == "websocket" or (
            scope["type"] == "http" and scope["method"] in UNSAFE_METHODS
        )
        if not unsafe:
            await self.app(scope, receive, send)
            return
        if self.cross_site(scope):
            await refuse(scope, receive, send, CrossSiteRefused())
            return
        if scope["type"] == "http":
            content_type = Headers(scope=scope).get("content-type", "")
            if content_type.split(";", 1)[0].strip().lower() in REFUSED_CONTENT_TYPES:
                await error_response(UnsupportedContentType())(scope, receive, send)
                return
        await self.app(scope, receive, send)


# ---- Body size -------------------------------------------------------------------


class BodyTooLarge(HTTPException):
    """Raised from ``receive()``; the API's handler turns it into ``RequestTooLarge``'s 413.

    An ``HTTPException``, not an ``ApiError``: FastAPI passes an ``HTTPException``
    from reading the body through, and turns anything else into a 400.
    """

    def __init__(self) -> None:
        super().__init__(status_code=413, detail=RequestTooLarge.default_message)


def _prefix_pattern(prefix: str) -> re.Pattern[str]:
    """A path prefix as a pattern: a ``{name}`` segment stands for any one segment."""
    segments = prefix.rstrip("/").split("/")
    parts = [
        "[^/]+" if len(seg) > 2 and seg.startswith("{") and seg.endswith("}") else re.escape(seg)
        for seg in segments
    ]
    return re.compile("/".join(parts) + "(?:/.*)?", re.DOTALL)


class BodyLimit:
    """Refuse request bodies over a size limit with 413.

    ``larger`` maps route path prefixes (below ``root_path``, e.g.
    ``/api/v1/uploads``) to their own limit, for routes that take more. A
    prefix may name a path parameter as a whole segment, ``{library_id}``,
    which stands for any one segment:
    ``/api/v1/libraries/{library_id}/ingest/tracklists`` covers that path in
    every library, and the paths below it.
    """

    def __init__(
        self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES, larger: Mapping[str, int] | None = None
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.larger = dict(larger or {})
        self._patterns = [(_prefix_pattern(p), limit) for p, limit in self.larger.items()]

    def limit_for(self, scope: Scope) -> int:
        path = route_path(scope)
        for pattern, limit in self._patterns:
            if pattern.fullmatch(path):
                return limit
        return self.max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isascii() and declared.isdigit() and int(declared) > limit:
            await error_response(RequestTooLarge())(scope, receive, send)
            return

        received = 0
        started = False

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except BodyTooLarge:
            # Normally FastAPI has already answered 413; this catches readers
            # outside a route (and can't help once a response has started).
            if started:
                raise
            await error_response(RequestTooLarge())(scope, receive, send)


# ---- HEAD ------------------------------------------------------------------------


class HeadFallback:
    """Answer HEAD wherever GET is served (see the module docs)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self.app(scope, receive, send)
            return

        refused = False

        async def first_try(message: Message) -> None:
            nonlocal refused
            if message["type"] == "http.response.start" and message["status"] == 405:
                refused = True
            if not refused:
                await send(message)

        # Copies: routing writes into the scope, and the retry must start clean.
        await self.app(dict(scope), receive, first_try)
        if not refused:
            return

        async def headers_only(message: Message) -> None:
            kind = message["type"]
            if kind == "http.response.start":
                await send(message)
            elif kind == "http.response.body" and message.get("more_body", False):
                return
            elif kind in ("http.response.body", "http.response.pathsend"):
                await send({"type": "http.response.body", "body": b"", "more_body": False})
            else:
                await send(message)

        await self.app({**scope, "method": "GET"}, receive, headers_only)

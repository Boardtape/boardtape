# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Request guards that run before any route: Host, cross-site writes, body size, HEAD.

All of them answer with the API's usual JSON error body, ``{"detail": "..."}``,
and never echo the offending header back.

Host policy (DNS rebinding). A hostile page can point its own name at this
server's address; the browser then sends that name in ``Host``. So a request is
served only when ``Host`` is a loopback name (``localhost``, ``*.localhost``),
an IP literal (``192.0.2.10``, ``[2001:db8::1]``, with or without a port: a
rebinding attack always carries the attacker's *name*), ``server.base_url``'s
host, or one of ``server.allowed_hosts``. Anything else is a 400.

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
limit. Routes that take uploads raise it with ``BodyLimit(larger=...)``.

HEAD. Wherever GET is served, HEAD is too (uptime checkers use it): a route
without its own HEAD handler answers 405, and the request is then run again as
GET with the body dropped. Routes that answer HEAD themselves (the static files)
keep doing so.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

import idna
from pydantic_settings import SettingsError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .ui import route_path

log = logging.getLogger(__name__)

#: Largest request body the API accepts by default (1 MiB). Upload routes get
#: their own, larger limit through ``BodyLimit(larger={path_prefix: bytes})``.
MAX_BODY_BYTES = 1024 * 1024

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Body types a cross-site HTML form or no-preflight fetch can send. The API
#: speaks JSON (and, for uploads, multipart/form-data).
REFUSED_CONTENT_TYPES = frozenset({"text/plain", "application/x-www-form-urlencoded"})

#: ``Sec-Fetch-Site`` values a write may carry without a configured CORS origin.
SAFE_FETCH_SITES = frozenset({"same-origin", "none"})

DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}

HOST_REFUSED = (
    "Host not allowed. If this is your Boardtape address, set server.base_url "
    "or add the name to server.allowed_hosts."
)
CROSS_SITE_REFUSED = (
    "Cross-site request refused. If this is your own web client, add its origin "
    "to cors.allowed_origins."
)
CONTENT_TYPE_REFUSED = "Unsupported content type: send JSON (Content-Type: application/json)."
BODY_TOO_LARGE = "Request body too large."


def json_error(status_code: int, detail: str) -> JSONResponse:
    """The API's error body: ``{"detail": "..."}``."""
    return JSONResponse({"detail": detail}, status_code=status_code)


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


class HostGuard:
    """Refuse requests whose ``Host`` this instance doesn't answer to (DNS rebinding)."""

    def __init__(self, app: ASGIApp, names: frozenset[str]) -> None:
        self.app = app
        self.names = names

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        hosts = Headers(scope=scope).getlist("host")
        if len(hosts) == 1 and host_allowed(hosts[0], self.names):
            await self.app(scope, receive, send)
            return
        log.warning(
            "refused a request for Host %r: not a loopback name, an IP address, "
            "server.base_url's host or in server.allowed_hosts",
            hosts[0][:255] if len(hosts) == 1 else hosts[:2],
        )
        await refuse(scope, receive, send, 400, HOST_REFUSED)


async def refuse(scope: Scope, receive: Receive, send: Send, status: int, detail: str) -> None:
    if scope["type"] == "websocket":
        # Closing before accepting makes the server answer the handshake with 403.
        await send({"type": "websocket.close", "code": 1008, "reason": ""})
        return
    await json_error(status, detail)(scope, receive, send)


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
            await refuse(scope, receive, send, 403, CROSS_SITE_REFUSED)
            return
        if scope["type"] == "http":
            content_type = Headers(scope=scope).get("content-type", "")
            if content_type.split(";", 1)[0].strip().lower() in REFUSED_CONTENT_TYPES:
                await json_error(415, CONTENT_TYPE_REFUSED)(scope, receive, send)
                return
        await self.app(scope, receive, send)


# ---- Body size -------------------------------------------------------------------


class BodyTooLarge(HTTPException):
    """Raised from ``receive()``; FastAPI turns it into the usual JSON 413."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail=BODY_TOO_LARGE)


class BodyLimit:
    """Refuse request bodies over a size limit with 413.

    ``larger`` maps route path prefixes (below ``root_path``, e.g.
    ``/api/v1/uploads``) to their own limit, for upload routes.
    """

    def __init__(
        self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES, larger: Mapping[str, int] | None = None
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.larger = dict(larger or {})

    def limit_for(self, scope: Scope) -> int:
        path = route_path(scope)
        for prefix, limit in self.larger.items():
            if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                return limit
        return self.max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isascii() and declared.isdigit() and int(declared) > limit:
            await json_error(413, BODY_TOO_LARGE)(scope, receive, send)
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
            await json_error(413, BODY_TOO_LARGE)(scope, receive, send)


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

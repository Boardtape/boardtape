# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tell a request that came through Home Assistant's Ingress from a forged one (ADR-0023).

In app mode (``home_assistant.enabled``) a request is an *Ingress request* only
when all of these hold (ADR-0023 decision 2, as ADR-0029 amends it):

- its TCP peer is exactly ``172.30.32.2``, the Supervisor. A constant here, not
  a setting; ``server.forwarded_allow_ips`` is refused in app mode (decision
  4), so the peer is always the socket's;
- it has exactly one ``X-Forwarded-Prefix``, of the shape Home Assistant sends;
- it has no ``X-Ingress-Path``, or exactly one equal to its ``X-Forwarded-Prefix``.
  Home Assistant sends both, with the same value, from 2026.12, and stops sending
  ``X-Ingress-Path`` in 2027.12; the app requires 2026.12.0 (ADR-0029);
- it has exactly one ``X-Remote-User-Id``, 32 lowercase hexadecimal digits.

Every other request, in app mode or not, has ``X-Ingress-Path``,
``X-Forwarded-Prefix``, ``X-Hass-Source`` and every ``X-Remote-User-*`` header
removed before anything else sees it, and is served exactly as in a standalone
install (decision 3).

An Ingress request is served under its ``X-Forwarded-Prefix`` (ADR-0023
decisions 5 and 6, ADR-0029 decision 2): the Supervisor has already stripped it
from the path, so it is put back as the ASGI ``root_path`` (and in front of
``path``, which per the ASGI spec includes it).
Routing still matches below ``root_path``, and every URL built from the request
(redirects, the API docs, the UI's ``index.html``) carries the prefix.

HA-10's own port (ADR-0023 decision 26, work package 7.18), when
``home_assistant.port`` is set in app mode, is a second listener of the same
server. A request that arrived on it (the ASGI ``server`` port, which is the
socket's, never a header's) is never an Ingress request, whatever its peer and
headers: it is treated as a standalone one, headers removed. It is served under
``OWN_PORT_PREFIX``, which nothing strips in front of it, so the prefix is kept
in ``path`` and set as ``root_path``. Any other path, ``/boardtape`` alone
included, is marked for ``api.guards.OwnPortPrefixGuard``, which answers it
after the host check: ``/boardtape`` with a redirect to ``/boardtape/``, the
rest with ``404``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger(__name__)

#: The Supervisor's address on Home Assistant's internal network; the only peer
#: whose Ingress headers are believed (decision 2, option 4B).
SUPERVISOR_ADDRESS: Final = "172.30.32.2"

INGRESS_PATH = re.compile(r"/api/hassio_ingress/[A-Za-z0-9_-]{1,128}")
REMOTE_USER_ID = re.compile(r"[0-9a-f]{32}")

#: Removed from every request that is not an Ingress request (decision 3).
STRIPPED_HEADERS: Final = frozenset({b"x-ingress-path", b"x-forwarded-prefix", b"x-hass-source"})
STRIPPED_PREFIX: Final = b"x-remote-user-"

#: Where the classification is kept in the ASGI scope.
SCOPE_KEY: Final = "boardtape.ingress"

#: What every path on HA-10's own port starts with (ADR-0023 decisions 5 and 26).
OWN_PORT_PREFIX: Final = "/boardtape"
#: Set in the scope of a request on the own port whose path is outside the prefix.
OUTSIDE_PREFIX_KEY: Final = "boardtape.outside_prefix"


@dataclass(frozen=True, slots=True)
class Ingress:
    """What a request that really came through Ingress carries."""

    #: ``X-Forwarded-Prefix``: ``/api/hassio_ingress/<token>``, no trailing slash.
    prefix: str


def ingress_of(scope: Scope) -> Ingress | None:
    """The request's Ingress classification, or None for every other request."""
    value = scope.get(SCOPE_KEY)
    return value if isinstance(value, Ingress) else None


def is_stripped(name: bytes) -> bool:
    """Whether a (lowercase) header name is one that only Ingress may carry."""
    return name in STRIPPED_HEADERS or name.startswith(STRIPPED_PREFIX)


def _values(headers: list[tuple[bytes, bytes]], name: bytes) -> list[str]:
    return [value.decode("latin-1") for key, value in headers if key.lower() == name]


def _single(headers: list[tuple[bytes, bytes]], name: bytes) -> str | None:
    values = _values(headers, name)
    return values[0] if len(values) == 1 else None


def classify(scope: Scope) -> Ingress | None:
    """An :class:`Ingress` if the request meets decision 2, else None. App mode only."""
    client = scope.get("client")
    if not client or client[0] != SUPERVISOR_ADDRESS:
        return None
    headers: list[tuple[bytes, bytes]] = list(scope.get("headers", ()))
    prefix = _single(headers, b"x-forwarded-prefix")
    user_id = _single(headers, b"x-remote-user-id")
    if prefix is None or user_id is None:
        return None
    # The deprecated header, while Home Assistant still sends it, must agree.
    if _values(headers, b"x-ingress-path") not in ([], [prefix]):
        return None
    if not INGRESS_PATH.fullmatch(prefix) or not REMOTE_USER_ID.fullmatch(user_id):
        return None
    return Ingress(prefix=prefix)


def with_prefix(scope: Scope, prefix: str) -> Scope:
    """A copy of ``scope`` served under ``prefix``: as ``root_path`` and in ``path``."""
    encoded = prefix.encode("ascii")  # INGRESS_PATH allows ASCII only
    scoped = dict(scope)
    scoped["root_path"] = prefix + scope.get("root_path", "")
    scoped["path"] = prefix + scope["path"]
    if "raw_path" in scope and scope["raw_path"] is not None:
        scoped["raw_path"] = encoded + scope["raw_path"]
    return scoped


class IngressGate:
    """Outermost layer: classify each request, strip forged headers, apply the prefix.

    ``enabled`` is ``home_assistant.enabled``. Off, no request is an Ingress
    request, and the headers are removed from all of them. ``own_port`` is
    ``home_assistant.port``, HA-10's port, or None when it is off; it counts
    only in app mode.
    """

    def __init__(self, app: ASGIApp, enabled: bool, own_port: int | None = None) -> None:
        self.app = app
        self.enabled = enabled
        self.own_port = own_port if enabled else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if self.on_own_port(scope):
            await self._own_port(scope, receive, send)
            return
        ingress = classify(scope) if self.enabled else None
        if ingress is not None:
            scope = with_prefix(scope, ingress.prefix)
        else:
            scope = self._standalone(scope)
        scope[SCOPE_KEY] = ingress
        await self.app(scope, receive, self._sender(scope, send))

    def on_own_port(self, scope: Scope) -> bool:
        """Whether the request arrived on HA-10's own port (the socket's port, ASGI ``server``)."""
        server = scope.get("server")
        return self.own_port is not None and bool(server) and server[1] == self.own_port

    async def _own_port(self, scope: Scope, receive: Receive, send: Send) -> None:
        """A standalone request, served under ``OWN_PORT_PREFIX`` (decision 26)."""
        scope = self._standalone(scope)
        scope[SCOPE_KEY] = None
        path: str = scope["path"]
        if path.startswith(f"{OWN_PORT_PREFIX}/"):
            scope["root_path"] = OWN_PORT_PREFIX + scope.get("root_path", "")
        else:  # OwnPortPrefixGuard answers it, after the host check
            scope[OUTSIDE_PREFIX_KEY] = True
        await self.app(scope, receive, self._sender(scope, send))

    def _standalone(self, scope: Scope) -> Scope:
        headers = scope.get("headers", ())
        kept = [(name, value) for name, value in headers if not is_stripped(name.lower())]
        scope = dict(scope)
        # A client cannot set a scope key, but a test or an outer layer might:
        # only this layer decides.
        scope.pop(SCOPE_KEY, None)
        if len(kept) != len(headers):
            scope["headers"] = kept
            if self.enabled:
                client = scope.get("client")
                log.warning(
                    "removed Home Assistant headers from a request that did not come "
                    "through Ingress (peer %s)",
                    client[0] if client else "unknown",
                )
        return scope

    def _sender(self, scope: Scope, send: Send) -> Send:
        """``send``, with same-origin absolute ``Location`` headers made path-absolute.

        Starlette builds redirects (the trailing-slash one) as absolute URLs
        from the request's scheme and ``Host``. Through Ingress the scheme is
        the Supervisor's plain HTTP, not the browser's, so a redirect keeps
        only the path, which carries the prefix (decision 6).
        """
        if scope["type"] != "http":
            return send
        own = _own_origin(scope)

        async def sender(message: Message) -> None:
            if message["type"] == "http.response.start" and own is not None:
                message["headers"] = [
                    (name, _relative_location(value, own) if name.lower() == b"location" else value)
                    for name, value in message.get("headers", ())
                ]
            await send(message)

        return sender


def _own_origin(scope: Scope) -> bytes | None:
    hosts = [value for name, value in scope.get("headers", ()) if name.lower() == b"host"]
    if len(hosts) != 1:
        return None
    scheme = str(scope.get("scheme", "http")).encode("latin-1")
    return scheme + b"://" + hosts[0]


def _relative_location(value: bytes, own: bytes) -> bytes:
    """``value`` without the request's own ``scheme://host``, if it starts with it."""
    if value.lower().startswith(own.lower()) and value[len(own) : len(own) + 1] == b"/":
        rest = value[len(own) :]
        if not rest.startswith(b"//"):  # never turn it into a scheme-relative URL
            return rest
    return value

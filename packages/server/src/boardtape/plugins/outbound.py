# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The HTTP client each plugin instance gets, which contacts only its declared hosts.

ADR-0028 (PRD-0001 SEC-5). A plugin declares the hosts it contacts in its
``hosts`` (``boardtape_sdk.PluginBase``). Each instance gets an HTTP client of
its own as ``PluginContext.http``, made by :func:`instance_client`, which
refuses a request to any other host before it is sent, on the first address
and on every redirect, with ``boardtape_sdk.HostNotDeclaredError``. Two
instances of one plugin share neither a client nor its cookies.

The check is an httpx *request hook*, not a transport of its own: httpx gives
a custom transport no proxy, so a transport would lose the server's proxy
settings from the environment (``HTTPS_PROXY`` and the rest), and a hook keeps
them (ADR-0028 decision 9).

What this does not check (decisions 11 and 12): a connection the plugin opens
any other way (yt-dlp, a WebSocket, a storage library), and what a declared
name resolves to. ``SECURITY.md`` says so.

The client is made before the plugin, which is built with it, and the plugin's
``hosts`` are read once, after construction: :class:`DeclaredHosts` holds them
until then, so a request made from the constructor is refused.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import httpx

from boardtape_sdk import HostNotDeclaredError, check_hosts, host_declared

__all__ = ["DeclaredHosts", "declared_hosts", "instance_client"]


@dataclass
class DeclaredHosts:
    """The hosts an instance's client may contact; none until the plugin is built."""

    hosts: frozenset[str] = field(default_factory=frozenset)


def declared_hosts(plugin: object) -> frozenset[str]:
    """``plugin``'s ``hosts``, none if it declares none; ``ValueError`` for a bad declaration."""
    return check_hosts(getattr(plugin, "hosts", frozenset()))


def instance_client(
    declared: DeclaredHosts,
    log: logging.Logger,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """A client for one plugin instance that sends requests only to ``declared.hosts``.

    It reads the server's proxy settings from the environment, as the client
    the plugins shared before it did. A refusal is written to ``log``, the
    instance's own logger, with the host it named. ``transport`` is for tests,
    which never use the network: what the client sends through in its place.
    """

    async def check(request: httpx.Request) -> None:
        host = request.url.raw_host.decode("ascii", "replace")
        if not host_declared(host, declared.hosts):
            log.warning(
                "Refused a request to %r: the plugin does not declare it in its hosts.", host
            )
            raise HostNotDeclaredError(host)

    return httpx.AsyncClient(event_hooks={"request": [check]}, transport=transport)

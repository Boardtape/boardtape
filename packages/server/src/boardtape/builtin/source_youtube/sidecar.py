# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Whether the PO-token sidecar answers, and whether its version matches (CFG-8, ADR-0005).

yt-dlp's PO-token plugin asks the sidecar for tokens over HTTP. The two are
released together and must have the same major version: the plugin refuses
another one. A minor difference is a warning.

A sidecar that does not answer is a warning too, with a message of its own
(CFG-11): most downloads work without one, and a bare-metal install may have
none. An address where something else answers is a mistake, so it fails.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from packaging.version import InvalidVersion, Version

from boardtape_sdk import HealthStatus

from .versions import Component

__all__ = ["check_sidecar"]

#: Seconds to wait for the sidecar's answer. It is on the same machine or network.
SIDECAR_TIMEOUT = 5.0
_MAX_BODY = 64 * 1024
#: Longest version shown. A real one is a few characters.
_MAX_VERSION = 32

_ID = "pot-sidecar"
_NAME = "PO-token sidecar"


def _failed(message: str, hint: str, version: str | None = None) -> Component:
    return Component(_ID, _NAME, HealthStatus.FAIL, version, message, hint)


async def _ping(http: httpx.AsyncClient, url: str) -> tuple[int, bytes]:
    async with http.stream("GET", url, timeout=SIDECAR_TIMEOUT, follow_redirects=False) as response:
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > _MAX_BODY:  # the sidecar's answer is a line
                return response.status_code, b""
        return response.status_code, bytes(body)


def _version(status: int, body: bytes) -> Version | None:
    if status != httpx.codes.OK:
        return None
    try:
        answer: Any = json.loads(body)
        text = answer.get("version") if isinstance(answer, dict) else None
        return Version(text) if isinstance(text, str) and len(text) <= _MAX_VERSION else None
    except (ValueError, RecursionError, InvalidVersion):
        return None


async def check_sidecar(
    http: httpx.AsyncClient, address: str, plugin_version: str | None
) -> Component:
    """Ask the sidecar at ``address`` for its version, and compare it with the plugin's."""
    try:
        status, body = await _ping(http, f"{address.rstrip('/')}/ping")
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        return Component(
            _ID,
            _NAME,
            HealthStatus.WARN,
            message=f"The PO-token sidecar does not answer at {address}. Most downloads work "
            "without it, but YouTube may refuse some.",
            hint='In the Compose stack, start it with "docker compose --profile youtube up -d". '
            'If it runs somewhere else, set "PO-token sidecar address" in the source\'s settings.',
        )
    version = _version(status, body)
    if version is None:
        return _failed(
            f"What answers at {address} is not the PO-token sidecar.",
            "Set \"PO-token sidecar address\" in the source's settings to the sidecar's own "
            "address.",
        )
    found = str(version)
    if plugin_version is None:
        return Component(
            _ID,
            _NAME,
            HealthStatus.WARN,
            found,
            f"It answers at {address}, but its version cannot be compared with the PO-token "
            "plugin's, which is not known.",
        )
    ours = Version(plugin_version)
    hint = f"Run the sidecar's {ours} release, which this version of Boardtape is made for."
    if version.major != ours.major:
        return _failed(
            f"The sidecar at {address} is version {found}, which does not work with the "
            f"PO-token plugin's version {ours}.",
            hint,
            found,
        )
    if version != ours:
        return Component(
            _ID,
            _NAME,
            HealthStatus.WARN,
            found,
            f"The sidecar at {address} is version {found}, not the PO-token plugin's version "
            f"{ours}.",
            hint,
        )
    return Component(_ID, _NAME, HealthStatus.OK, found, f"It answers at {address}.")

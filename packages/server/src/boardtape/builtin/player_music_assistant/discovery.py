# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Finding a Music Assistant that runs as a Home Assistant app (PLY-6).

Inside Home Assistant, Boardtape offers the Music Assistant app it finds, so
that no one types its address. It finds it without a new permission: no
Supervisor API, no Home Assistant API, and nothing in the app's configuration
(work package 6.11; ADR-0023 keeps the Supervisor's API out).

**Where it looks.** One address, :data:`HOME_ASSISTANT_ADDRESS`:
``http://172.30.32.1:8095``.

- ``172.30.32.1`` is the gateway of the Supervisor's ``hassio`` network, which
  every app that does not use the host's network is on. The Supervisor
  registers each app that does use the host's network at that address, and
  Home Assistant itself (the ``homeassistant`` name an app is told to use).
- The Music Assistant app uses the host's network (``host_network: true``),
  so its port is on every address of the host, ``172.30.32.1`` among them:
  Music Assistant listens on all of them unless its *bind IP* setting says
  otherwise.
- ``8095`` is Music Assistant's default port. A Music Assistant moved to
  another port is not found.

**What it asks.** ``GET /info``, which Music Assistant answers without
authentication, with its server information: the same message its WebSocket
sends first. The answer is Music Assistant's only if it is a JSON object with a
``server_id`` and a whole-number ``schema_version``, and says
``homeassistant_addon: true``: a Music Assistant that is not a Home Assistant
app is not offered. Nothing is sent but the request line and ordinary headers:
no token and no cookie.

**When.** Only in app mode (``home_assistant.enabled``), and only when a
person asks, through ``GET /api/v1/plugins/music-assistant/found``. Outside
Home Assistant it contacts nothing: there ``172.30.32.1`` is someone else's
address, if anyone's.

**What it offers.** The address to put in a player's ``url`` setting,
``http://172.30.32.1:8095``, rather than the one Music Assistant calls itself
(``base_url``): the host's address on the home network can change, and the
gateway's does not. ``base_url`` is offered beside it for people, since it is
the address they open Music Assistant's interface at. A token is still needed:
an administrator's Music Assistant token, as for any Music Assistant.

**Not found** is an empty list, never an error: Music Assistant not
installed, stopped, bound to one address, or a Home Assistant whose Supervisor
uses another network. A person then types the address, as outside Home
Assistant.

Every request goes to that address only, never through a proxy from the
environment, never following a redirect, and reads at most
:data:`MAX_INFO_BYTES` of the answer.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import CLIENT_SCHEMA_VERSION, DEFAULT_PORT, MIN_SCHEMA_VERSION, MusicAssistant

__all__ = [
    "HOME_ASSISTANT_ADDRESS",
    "MAX_INFO_BYTES",
    "PROBE_TIMEOUT_SECONDS",
    "FoundMusicAssistant",
    "find_in_home_assistant",
    "open_client",
    "read_info",
]

#: The gateway of the Supervisor's ``hassio`` network, where an app on the
#: host's network is reached from another app.
SUPERVISOR_GATEWAY: Final = "172.30.32.1"
#: Where a Music Assistant app answers, seen from another Home Assistant app.
HOME_ASSISTANT_ADDRESS: Final = f"http://{SUPERVISOR_GATEWAY}:{DEFAULT_PORT}"
#: How long to wait for ``/info``: it is on the same machine.
PROBE_TIMEOUT_SECONDS: Final = 3.0
#: The most of ``/info``'s answer that is read; Music Assistant's is under 1 KiB.
MAX_INFO_BYTES: Final = 64 * 1024
#: The longest text taken from Music Assistant's answer for one field.
MAX_TEXT: Final = 200


class FoundMusicAssistant(BaseModel):
    """A Music Assistant app that Boardtape found inside Home Assistant (PLY-6)."""

    model_config = ConfigDict(frozen=True)

    url: str = Field(
        description="The address to put in a Music Assistant player's url setting. Seen "
        "from Boardtape's app; it is not the address of Music Assistant's interface."
    )
    name: str | None = Field(description="What Music Assistant calls itself, if it says.")
    version: str | None = Field(description="Its version, such as 2.10.16, if it says.")
    base_url: str | None = Field(
        description="The address Music Assistant gives for itself, as people open its "
        "interface, if it says. For people only: use url in the player's settings."
    )
    supported: bool = Field(
        description="Whether Boardtape's Music Assistant player works with this version."
    )
    ready: bool = Field(description="Whether Music Assistant's own setup is finished.")
    hint: str | None = Field(
        description="What to do before it can be used, when it is not supported or not ready."
    )


#: Opens the HTTP client a search uses, given its timeout; tests replace it.
type ClientFactory = Callable[[float], httpx.AsyncClient]


def open_client(timeout: float) -> httpx.AsyncClient:
    """A client for ``/info``: no proxy from the environment, no redirect, no cookies kept."""
    return httpx.AsyncClient(
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": f"Boardtape/{MusicAssistant.version}", "Accept": "application/json"},
    )


async def find_in_home_assistant(
    *, wait_seconds: float = PROBE_TIMEOUT_SECONDS, client: ClientFactory | None = None
) -> list[FoundMusicAssistant]:
    """The Music Assistant app in this Home Assistant, as a list of none or one.

    Call it only in app mode. It never raises for a Music Assistant that is not
    there or does not answer as one: the list is empty.
    """
    factory = client or open_client
    async with factory(wait_seconds) as http:
        info = await _fetch_info(http, f"{HOME_ASSISTANT_ADDRESS}/info")
    if info is None:
        return []
    found = read_info(HOME_ASSISTANT_ADDRESS, info)
    return [found] if found is not None else []


async def _fetch_info(http: httpx.AsyncClient, url: str) -> Mapping[str, Any] | None:
    """``url``'s JSON object, or None for anything else, including no answer."""
    try:
        async with http.stream("GET", url) as response:
            if response.status_code != httpx.codes.OK:
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_INFO_BYTES:
                    return None
    except (httpx.HTTPError, OSError):
        return None
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    line = " ".join(value.split())
    if not line:
        return None
    return line if len(line) <= MAX_TEXT else line[: MAX_TEXT - 3] + "..."


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _base_url(value: object) -> str | None:
    text = _text(value)
    if text is None:
        return None
    try:
        parts = httpx.URL(text)
    except (httpx.InvalidURL, TypeError):
        return None
    return text if parts.scheme in ("http", "https") and parts.host else None


def read_info(url: str, info: Mapping[str, Any]) -> FoundMusicAssistant | None:
    """What ``/info``'s answer at ``url`` says, or None if it is not a Music Assistant app."""
    schema = _whole(info.get("schema_version"))
    if not _text(info.get("server_id")) or schema is None:
        return None
    if info.get("homeassistant_addon") is not True:
        return None
    version = _text(info.get("server_version"))
    oldest_client = _whole(info.get("min_supported_schema_version"))
    ready = info.get("onboard_done") is not False
    hint: str | None = None
    supported = True
    if schema < MIN_SCHEMA_VERSION:
        supported = False
        hint = (
            f"Update Music Assistant: this is {version or 'an older version'}, and Boardtape "
            "needs 2.10 or later."
        )
    elif oldest_client is not None and oldest_client > CLIENT_SCHEMA_VERSION:
        supported = False
        hint = "Update Boardtape: this Music Assistant no longer supports its client."
    elif not ready:
        hint = "Finish Music Assistant's own setup, in its interface, then look again."
    return FoundMusicAssistant(
        url=url,
        name=_text(info.get("name")),
        version=version,
        base_url=_base_url(info.get("base_url")),
        supported=supported,
        ready=ready,
        hint=hint,
    )

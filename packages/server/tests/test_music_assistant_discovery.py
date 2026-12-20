# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Finding a Music Assistant app inside Home Assistant (work package 6.11; PLY-6).

The search asks one address for Music Assistant's ``/info``. The tests answer
it from a recorded exchange (``fixtures/music_assistant/info-2.10.16.json``),
through ``httpx.MockTransport``, and from variations on it; nothing reaches
beyond the process. All data is synthetic.
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.player_music_assistant import (
    CLIENT_SCHEMA_VERSION,
    MIN_SCHEMA_VERSION,
    MusicAssistantConfig,
    discovery,
)
from boardtape.builtin.player_music_assistant.discovery import (
    HOME_ASSISTANT_ADDRESS,
    MAX_INFO_BYTES,
    FoundMusicAssistant,
    find_in_home_assistant,
    open_client,
    read_info,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Role

RECORDED = json.loads(
    (Path(__file__).parent / "fixtures" / "music_assistant" / "info-2.10.16.json").read_text(
        "utf-8"
    )
)
FOUND_PATH = "/api/v1/plugins/music-assistant/found"

type Handler = Callable[[httpx.Request], httpx.Response]


def recorded_body() -> dict[str, Any]:
    return copy.deepcopy(RECORDED["response"]["body"])


def answer(body: object = None, *, status: int | None = None, raw: bytes | None = None) -> Handler:
    """A handler that answers every request as the recording does, or with what is given."""

    def handle(request: httpx.Request) -> httpx.Response:
        content = (
            raw
            if raw is not None
            else json.dumps(recorded_body() if body is None else body).encode()
        )
        return httpx.Response(
            RECORDED["response"]["status"] if status is None else status,
            headers=RECORDED["response"]["headers"],
            content=content,
        )

    return handle


class Network:
    """Every request a search sent, answered by ``handler``."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []
        self.clients: list[httpx.AsyncClient] = []

    def client(self, timeout: float) -> httpx.AsyncClient:
        """A client like the real one, with the mock transport in place of the network."""
        real = open_client(timeout)
        self.clients.append(real)

        def route(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.handler(request)

        return httpx.AsyncClient(
            transport=httpx.MockTransport(route),
            timeout=real.timeout,
            trust_env=real.trust_env,
            follow_redirects=real.follow_redirects,
            headers=real.headers,
        )


async def search(handler: Handler) -> tuple[list[FoundMusicAssistant], Network]:
    network = Network(handler)
    found = await find_in_home_assistant(client=network.client)
    for real in network.clients:
        await real.aclose()
    return found, network


# ---------------------------------------------------------------- the recorded exchange


async def test_the_recorded_music_assistant_app_is_found():
    found, _ = await search(answer())
    assert found == [
        FoundMusicAssistant(
            url="http://172.30.32.1:8095",
            name="Music Assistant (synthetic)",
            version="2.10.16",
            base_url="http://192.0.2.20:8095",
            supported=True,
            ready=True,
            hint=None,
        )
    ]


async def test_it_sends_the_recorded_request_and_nothing_else():
    _, network = await search(answer())
    [request] = network.requests
    assert request.method == RECORDED["request"]["method"]
    assert str(request.url) == RECORDED["request"]["url"]
    assert request.content == b""
    # No credential of any kind goes to the probe.
    assert {"authorization", "cookie", "x-remote-user-id"}.isdisjoint(request.headers)
    assert request.headers["user-agent"].startswith("Boardtape/")


def test_the_address_found_is_one_a_player_takes():
    config = MusicAssistantConfig.model_validate(
        {"url": HOME_ASSISTANT_ADDRESS, "token": "synthetic-token"}
    )
    assert config.url == "http://172.30.32.1:8095"


async def test_the_client_ignores_proxies_and_redirects():
    async with open_client(1.0) as client:
        assert client.trust_env is False
        assert client.follow_redirects is False
        assert client.timeout.connect == 1.0


# ---------------------------------------------------------------- not Music Assistant


def without(key: str) -> dict[str, Any]:
    body = recorded_body()
    del body[key]
    return body


def changed(**values: Any) -> dict[str, Any]:
    return recorded_body() | values


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(answer(status=404, raw=b"404: Not Found"), id="home-assistant-404"),
        pytest.param(answer(status=503, raw=b"Setup required"), id="server-error"),
        pytest.param(answer(raw=b"<html>not json</html>"), id="not-json"),
        pytest.param(answer([recorded_body()]), id="json-array"),
        pytest.param(answer(without("server_id")), id="no-server-id"),
        pytest.param(answer(changed(server_id="")), id="blank-server-id"),
        pytest.param(answer(without("schema_version")), id="no-schema"),
        pytest.param(answer(changed(schema_version="65")), id="schema-as-text"),
        pytest.param(answer(changed(schema_version=True)), id="schema-as-bool"),
        pytest.param(answer(changed(homeassistant_addon=False)), id="not-an-app"),
        pytest.param(answer(without("homeassistant_addon")), id="app-unsaid"),
        pytest.param(answer(changed(homeassistant_addon="true")), id="app-as-text"),
        pytest.param(answer(raw=b'{"pad": "' + b"x" * MAX_INFO_BYTES + b'"}'), id="too-large"),
    ],
)
async def test_an_answer_that_is_not_a_music_assistant_app_finds_nothing(handler: Handler):
    found, network = await search(handler)
    assert found == []
    assert len(network.requests) == 1


async def test_a_redirect_is_not_followed():
    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"Location": "http://192.0.2.99:8095/info"})

    found, network = await search(redirect)
    assert found == []
    assert [str(r.url) for r in network.requests] == [f"{HOME_ASSISTANT_ADDRESS}/info"]


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError],
)
async def test_no_answer_finds_nothing(error: type[httpx.TransportError]):
    def fail(request: httpx.Request) -> httpx.Response:
        raise error("synthetic failure", request=request)

    found, _ = await search(fail)
    assert found == []


# ---------------------------------------------------------------- found, but not usable yet


def test_an_older_music_assistant_is_offered_with_what_to_do():
    found = read_info(
        HOME_ASSISTANT_ADDRESS,
        changed(schema_version=MIN_SCHEMA_VERSION - 1, server_version="2.9.0"),
    )
    assert found is not None
    assert not found.supported
    assert found.hint == "Update Music Assistant: this is 2.9.0, and Boardtape needs 2.10 or later."


def test_a_music_assistant_that_dropped_this_client_says_to_update_boardtape():
    found = read_info(
        HOME_ASSISTANT_ADDRESS, changed(min_supported_schema_version=CLIENT_SCHEMA_VERSION + 1)
    )
    assert found is not None and not found.supported
    assert found.hint is not None and found.hint.startswith("Update Boardtape")


def test_a_music_assistant_not_set_up_is_offered_as_not_ready():
    found = read_info(HOME_ASSISTANT_ADDRESS, changed(onboard_done=False))
    assert found is not None
    assert found.supported and not found.ready
    assert found.hint is not None and "setup" in found.hint


def test_what_music_assistant_says_of_itself_is_kept_short_and_plain():
    found = read_info(
        HOME_ASSISTANT_ADDRESS,
        changed(name="Synthetic\n" + "y" * 500, base_url="javascript:alert(1)", server_version=7),
    )
    assert found is not None
    assert found.name is not None and "\n" not in found.name and len(found.name) == 200
    assert found.base_url is None
    assert found.version is None
    assert found.url == HOME_ASSISTANT_ADDRESS


# ---------------------------------------------------------------- the route


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'discovery.db'}")
    try:
        await migrate.upgrade_async(engine)
        yield engine
    finally:
        await engine.dispose()


def make_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    *,
    app_mode: bool,
    role: str,
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
            home_assistant=HomeAssistantSettings(enabled=app_mode),
        )
    )
    actor = Actor(user_id=1, role=role, via=Via.SESSION, credential_id=1)

    async def source(request: Request, db: AsyncSession) -> Actor:
        return actor

    app.state.engine = engine
    app.state.actor_sources = (source,)
    return app


async def get_found(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    network: Network,
    *,
    app_mode: bool,
    role: str = Role.ADMIN,
) -> httpx.Response:
    monkeypatch.setattr(discovery, "open_client", network.client)
    app = make_app(tmp_path, monkeypatch, engine, app_mode=app_mode, role=role)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        response = await client.get(FOUND_PATH)
    for real in network.clients:
        await real.aclose()
    return response


async def test_inside_home_assistant_the_route_offers_the_music_assistant_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
):
    network = Network(answer())
    r = await get_found(tmp_path, monkeypatch, engine, network, app_mode=True)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "searched": True,
        "items": [
            {
                "url": "http://172.30.32.1:8095",
                "name": "Music Assistant (synthetic)",
                "version": "2.10.16",
                "base_url": "http://192.0.2.20:8095",
                "supported": True,
                "ready": True,
                "hint": None,
            }
        ],
    }
    assert len(network.requests) == 1


async def test_inside_home_assistant_finding_nothing_is_an_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    r = await get_found(tmp_path, monkeypatch, engine, Network(refuse), app_mode=True)
    assert r.status_code == 200, r.text
    assert r.json() == {"searched": True, "items": []}


async def test_outside_home_assistant_the_route_contacts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
):
    network = Network(answer())
    r = await get_found(tmp_path, monkeypatch, engine, network, app_mode=False)
    assert r.status_code == 200, r.text
    assert r.json() == {"searched": False, "items": []}
    assert network.requests == [] and network.clients == []


async def test_only_administrators_may_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
):
    network = Network(answer())
    r = await get_found(tmp_path, monkeypatch, engine, network, app_mode=True, role=Role.VIEWER)
    assert r.status_code == 403, r.text
    assert network.requests == []

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The hosts a plugin declares, and the core's check (ADR-0028, PRD-0001 SEC-5).

Each plugin instance gets an HTTP client of its own, which sends a request only
to a host its plugin declares, on the first address and on every redirect, and
keeps the server's proxy settings from the environment (decision 9). Nothing
here reaches the network: the servers are stand-ins on ``127.0.0.1``, and a
refused request is refused before it is sent.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import httpx
import pytest
from pipeline_harness import clear
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.builtin.player_music_assistant import MusicAssistant, MusicAssistantConfig
from boardtape.builtin.player_webhook import Webhook, WebhookConfig
from boardtape.builtin.source_youtube import CONTACTED_HOSTS, YouTubeConfig, YouTubeSource
from boardtape.builtin.storage_local import LocalStorage
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import PluginInstance
from boardtape.jobs.context import WorkerJobContext
from boardtape.plugins.instances import (
    CallContext,
    InstanceUnavailable,
    PluginInstances,
)
from boardtape.plugins.outbound import DeclaredHosts, instance_client
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey
from boardtape_sdk import HealthStatus, HostNotDeclaredError, PluginContext, PluginHealth
from boardtape_sdk.testing import FakePluginContext

LOG = logging.getLogger("boardtape.test.hosts")
UNDECLARED = "undeclared.example.invalid"
PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


# ---------------------------------------------------------------- stand-in servers


class _Recorder(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]]
    redirect_to: ClassVar[str | None]

    def do_GET(self) -> None:
        type(self).seen.append(self.requestline)
        if type(self).redirect_to is not None:
            self.send_response(302)
            self.send_header("Location", type(self).redirect_to or "")
        else:
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return None


@contextmanager
def stand_in(redirect_to: str | None = None) -> Iterator[tuple[str, list[str]]]:
    """A server on 127.0.0.1 that records each request line; its address, and the lines."""
    seen: list[str] = []
    handler = type("Recorder", (_Recorder,), {"seen": seen, "redirect_to": redirect_to})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


def client_for(*hosts: str) -> httpx.AsyncClient:
    return instance_client(DeclaredHosts(frozenset(hosts)), LOG)


# ---------------------------------------------------------------- the check (decision 8)


@pytest.mark.usefixtures("no_proxy")
async def test_a_declared_host_is_reached():
    with stand_in() as (address, seen):
        async with client_for("127.0.0.1") as http:
            assert (await http.get(f"{address}/ok")).status_code == 200
    assert seen == ["GET /ok HTTP/1.1"]


@pytest.mark.usefixtures("no_proxy")
async def test_an_undeclared_host_is_refused_before_it_is_sent(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger=LOG.name)
    async with client_for("127.0.0.1") as http:
        with pytest.raises(HostNotDeclaredError) as info:
            await http.get(f"https://{UNDECLARED}/")
    assert info.value.host == UNDECLARED
    assert info.value.code == "plugin.host_not_declared" and not info.value.retryable
    assert not isinstance(info.value, httpx.HTTPError)
    assert any(UNDECLARED in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("no_proxy")
async def test_a_redirect_to_an_undeclared_host_is_refused_before_it_is_sent():
    with stand_in(redirect_to="http://169.254.169.254/latest/meta-data/") as (address, seen):
        async with client_for("127.0.0.1") as http:
            with pytest.raises(HostNotDeclaredError) as info:
                await http.get(f"{address}/away", follow_redirects=True)
    assert info.value.host == "169.254.169.254"
    assert seen == ["GET /away HTTP/1.1"], "only the first, declared, request was sent"


@pytest.mark.usefixtures("no_proxy")
async def test_a_client_with_no_hosts_contacts_nothing():
    async with client_for() as http:
        with pytest.raises(HostNotDeclaredError):
            await http.get("http://127.0.0.1:9/")


async def test_the_servers_proxy_settings_are_kept(monkeypatch: pytest.MonkeyPatch):
    """Decision 9: a request to a declared host goes through the proxy the environment names."""
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    with stand_in() as (proxy, seen):
        monkeypatch.setenv("HTTP_PROXY", proxy)
        async with client_for("declared.example.invalid") as http:
            response = await http.get("http://declared.example.invalid/through-the-proxy")
            assert response.status_code == 200
            with pytest.raises(HostNotDeclaredError):
                await http.get(f"http://{UNDECLARED}/")
    # A proxy is sent the whole URL; a server, only its path.
    assert seen == ["GET http://declared.example.invalid/through-the-proxy HTTP/1.1"]


# ---------------------------------------------------------------- the instances


class HostsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = "https://api.example.invalid/"


class HostsPlayer:
    """A player that declares its URL's host, as an instance whose settings decide it."""

    id: ClassVar[str] = "hosts"
    version: ClassVar[str] = "1"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = HostsConfig

    def __init__(self, config: HostsConfig, context: PluginContext) -> None:
        self.config = config
        self.context = context
        self.hosts = frozenset({httpx.URL(config.url).host})

    async def health(self) -> PluginHealth:
        response = await self.context.http.get(self.config.url)
        return PluginHealth(status=HealthStatus.OK, message=str(response.status_code))

    async def aclose(self) -> None:
        return None

    def wants(self):  # pragma: no cover - never delivered to
        raise NotImplementedError

    async def notify(self, changes, ctx):  # pragma: no cover - never delivered to
        raise NotImplementedError


class BadHostsPlayer(HostsPlayer):
    id: ClassVar[str] = "bad_hosts"

    def __init__(self, config: HostsConfig, context: PluginContext) -> None:
        super().__init__(config, context)
        self.hosts = frozenset({"https://api.example.invalid"})


PLUGINS = [
    LoadedPlugin("boardtape.players", "hosts", HostsPlayer, None),
    LoadedPlugin("boardtape.players", "bad_hosts", BadHostsPlayer, None),
]


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'hosts.db'}")
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def instances() -> AsyncIterator[PluginInstances]:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    async with httpx.AsyncClient() as http:
        manager = PluginInstances(
            PLUGINS, SecretsKey.generate(), http, transport=httpx.MockTransport(answer)
        )
        yield manager
        await manager.aclose()


async def add(db: AsyncSession, plugin: str, url: str) -> PluginInstance:
    row = PluginInstance(kind="player", plugin=plugin, name=url, config={"url": url})
    db.add(row)
    await db.flush()
    return row


async def test_each_instance_has_a_client_of_its_own_that_checks_its_hosts(
    engine: AsyncEngine, instances: PluginInstances
):
    async with AsyncSession(engine) as db:
        one = await add(db, "hosts", "https://one.example.invalid/")
        two = await add(db, "hosts", "https://two.example.invalid/")
        first = await instances.get(db, one)
        second = await instances.get(db, two)
        assert isinstance(first, HostsPlayer) and isinstance(second, HostsPlayer)
        assert first.context.http is not second.context.http, "instances share no cookies"
        assert first.context.http is not instances.http, "no plugin gets the core's client"
        assert (await first.health()).message == "204"
        with pytest.raises(HostNotDeclaredError):
            await first.context.http.get("https://two.example.invalid/")
        client = first.context.http
        await instances.forget(one.id)
        assert client.is_closed, "the client is closed with its instance"
        assert not second.context.http.is_closed


async def test_an_invalid_declaration_makes_the_instance_unavailable(
    engine: AsyncEngine, instances: PluginInstances
):
    async with AsyncSession(engine) as db:
        row = await add(db, "bad_hosts", "https://api.example.invalid/")
        with pytest.raises(InstanceUnavailable) as info:
            await instances.get(db, row)
    # The whole message, which names the entry.
    assert info.value.message == (
        "The plugin declares hosts that are not valid: not a lowercase host name, '*.' "
        "wildcard or IP address: 'https://api.example.invalid'"
    )


def test_a_job_context_has_no_http_client(tmp_path: Path):
    """Decision 10: ``JobContext.http`` has left the SDK, and the core's contexts with it."""
    assert not hasattr(CallContext("call", tmp_path, LOG), "http")
    context = WorkerJobContext(
        job_id=1,
        library_id=None,
        attempt=1,
        workdir=tmp_path,
        clock=lambda: dt.datetime.now(dt.UTC),
    )
    assert not hasattr(context, "http")


# ---------------------------------------------------------------- the built-in plugins


def test_the_webhook_player_declares_its_urls_host():
    config = WebhookConfig.model_validate(
        {"url": "http://Media.Example.Invalid.:8096/hook", "secret": "synthetic-signing"}
    )
    assert Webhook(config, FakePluginContext()).hosts == {"media.example.invalid"}


def test_the_music_assistant_player_declares_its_urls_host():
    config = MusicAssistantConfig.model_validate(
        {"url": "http://[FD00::7]:8095", "token": "synthetic-token"}
    )
    assert MusicAssistant(config, FakePluginContext()).hosts == {"fd00::7"}


def test_the_youtube_source_declares_youtube_its_sidecar_and_its_proxy():
    source = YouTubeSource(
        YouTubeConfig(pot_base_url="http://pot:4416", proxy="socks5://proxy.lan:1080"),
        FakePluginContext(),
    )
    assert source.hosts == CONTACTED_HOSTS | {"pot", "proxy.lan"}
    assert {"*.googlevideo.com", "*.youtube.com", "*.ytimg.com"} <= CONTACTED_HOSTS
    plain = YouTubeSource(YouTubeConfig(pot_base_url="http://pot:4416"), FakePluginContext())
    assert plain.hosts == CONTACTED_HOSTS | {"pot"}


def test_local_storage_contacts_nothing():
    assert LocalStorage.hosts == frozenset()

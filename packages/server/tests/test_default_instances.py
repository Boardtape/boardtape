# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The default YouTube source instance of a fresh install (work package 4.11; SRC-9).

On a real app, with the plugins discovery finds, these tests check that:

- a fresh server, after the setup wizard or ``boardtape create-admin`` and
  with or without the first library, has exactly one source instance: the
  built-in YouTube source, named *YouTube*, with default settings;
- the same holds in Home Assistant app mode, where there is no wizard;
- startup makes no outbound request, builds no plugin object and runs no
  health check (SEC-6);
- a restart creates no second instance, and a deleted default, or a deleted
  YouTube instance an operator made, stays deleted (CFG-12);
- an instance of another plugin that already has the name counts as the
  operator having one: it is recorded, logged once, and no later start makes a
  default, even once the name is free;
- only a built-in source whose settings all have defaults qualifies: never a
  third-party plugin, even one with the YouTube source's id.

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. All names and paths are synthetic.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipeline_harness import clear
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from typer.testing import CliRunner

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS
from boardtape.builtin.source_youtube import YouTubeConfig, YouTubeSource
from boardtape.cli import app as cli
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import AuditEntry, PluginInstance
from boardtape.plugins.defaults import (
    CREATE_DEFAULT,
    DEFAULT_NOT_CREATED,
    DefaultInstance,
    default_instances,
)
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey
from boardtape_sdk.testing import FakeSource

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
SETUP = "/api/v1/setup"
INSTANCES = "/api/v1/plugins/instances"
LIBRARIES = "/api/v1/libraries"

INGRESS_PREFIX = "/api/hassio_ingress/Synthetic_Token-0123456789"
INGRESS_HEADERS = {
    "X-Ingress-Path": INGRESS_PREFIX,
    "X-Remote-User-Id": "0123456789abcdef0123456789abcdef",
    "X-Remote-User-Name": "synthetic-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
    "X-Forwarded-Prefix": INGRESS_PREFIX,
}

#: What the default looks like through the API.
DEFAULT = {"kind": "source", "plugin": "youtube", "name": "YouTube", "enabled": True, "config": {}}

pytestmark = pytest.mark.usefixtures("not_set_up")


# ---------------------------------------------------------------- fixtures


def _clear(url: str) -> None:
    """Empty every table of the shared PostgreSQL database."""

    async def run() -> None:
        engine = create_engine(url)
        try:
            await migrate.upgrade_async(engine)
            await clear(engine, accounts=True)
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    if request.param == "sqlite":
        yield f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
        return
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    _clear(PG_URL)
    yield PG_URL
    _clear(PG_URL)


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def settings_for(tmp_path: Path, url: str, **kw: Any) -> Settings:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return Settings(data_dir=data, database=DatabaseSettings(url=url), **kw)


def make_app(tmp_path: Path, url: str, **kw: Any) -> FastAPI:
    """A new app on the database at ``url``, migrated to head: one server start."""
    settings = settings_for(tmp_path, url, **kw)
    migrate.upgrade("head", settings)
    return create_app(settings)


def start(tmp_path: Path, url: str, **kw: Any) -> None:
    """Start a server on ``url`` and stop it again."""
    with TestClient(make_app(tmp_path, url, **kw), base_url="http://localhost"):
        pass


def in_db[T](url: str, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run ``work(db)`` on the database at ``url``, outside any request, and commit."""

    async def run() -> T:
        engine = create_engine(url)
        try:
            async with engine.connect() as conn:
                await immediate(conn)  # SQLite: read, then write, beside the app's writers
                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    result = await work(db)
                    await db.commit()
                    return result
        finally:
            await engine.dispose()

    return asyncio.run(run())


def instances_in(url: str) -> list[PluginInstance]:
    async def work(db: AsyncSession) -> list[PluginInstance]:
        return list(await db.scalars(select(PluginInstance).order_by(PluginInstance.id)))

    return in_db(url, work)


def recorded(url: str, action: str) -> list[AuditEntry]:
    async def work(db: AsyncSession) -> list[AuditEntry]:
        return list(await db.scalars(select(AuditEntry).where(AuditEntry.action == action)))

    return in_db(url, work)


def defaults_recorded(url: str) -> list[AuditEntry]:
    return recorded(url, CREATE_DEFAULT)


def delete_instance(url: str, instance_id: int) -> None:
    """Delete an instance's row outside the server: its secrets go with it.

    ``test_the_route_s_deletion_of_the_default_stays_deleted`` deletes one
    through ``DELETE /api/v1/plugins/instances/{id}`` (CFG-12) instead.
    """

    async def work(db: AsyncSession) -> None:
        await db.execute(delete(PluginInstance).where(PluginInstance.id == instance_id))

    in_db(url, work)


def set_up(client: TestClient, app: FastAPI) -> None:
    """The wizard's first step: the administrator, and the session setup signs them in with."""
    token = app.state.setup.issue_token()
    r = client.post(SETUP, json={"token": token, "username": USERNAME, "password": PASSWORD})
    assert r.status_code == 201, r.text


def first_library(client: TestClient, root: Path) -> None:
    """The wizard's second step, as the UI makes it: a local storage instance, then the library."""
    storage = client.post(
        INSTANCES,
        json={
            "kind": "storage",
            "plugin": "local",
            "name": "Synthetic Sets",
            "config": {"root": str(root)},
        },
    )
    assert storage.status_code == 201, storage.text
    made = client.post(
        LIBRARIES, json={"name": "Synthetic Sets", "storage_instance_id": storage.json()["id"]}
    )
    assert made.status_code == 201, made.text


def sources(client: TestClient) -> list[dict[str, Any]]:
    r = client.get(INSTANCES, params={"kind": "source"})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def assert_the_default(found: list[dict[str, Any]]) -> None:
    assert len(found) == 1, found
    assert {k: found[0][k] for k in DEFAULT} == DEFAULT
    assert found[0]["state"] == "ready"
    assert found[0]["secrets"] == [
        {"name": "cookies", "is_set": False},
        {"name": "proxy_password", "is_set": False},
    ]
    assert found[0]["health"] is None


def assert_one_default_row(url: str) -> PluginInstance:
    rows = [row for row in instances_in(url) if row.kind == "source"]
    assert len(rows) == 1
    row = rows[0]
    assert (row.plugin, row.name, row.enabled, row.config) == ("youtube", "YouTube", True, {})
    # Default settings: what YouTubeConfig is without any value given.
    assert YouTubeConfig.model_validate(row.config) == YouTubeConfig()
    assert row.created_by is None
    assert (row.last_health, row.health_checked_at) == (None, None)
    return row


# ---------------------------------------------------------------- a fresh install


def test_after_the_wizard_and_the_first_library_there_is_one_default(
    tmp_path: Path, database_url: str
):
    app = make_app(tmp_path, database_url)
    root = tmp_path / "library"
    root.mkdir()
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        first_library(client, root)
        assert_the_default(sources(client))
    row = assert_one_default_row(database_url)
    # Audited as Boardtape's own action (AUTH-8), which is also its record that it made it.
    [entry] = defaults_recorded(database_url)
    assert (entry.actor_kind, entry.actor_user_id) == ("system", None)
    assert (entry.target_type, entry.target_id) == ("plugin_instance", str(row.id))
    assert entry.details == {
        "kind": "source",
        "plugin": "youtube",
        "name": "YouTube",
        "enabled": True,
        "fields": [],
    }


def test_when_the_first_library_step_is_skipped_there_is_one_default(
    tmp_path: Path, database_url: str
):
    app = make_app(tmp_path, database_url)
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        assert client.get(LIBRARIES).json()["items"] == []
        assert_the_default(sources(client))
    assert_one_default_row(database_url)


def test_after_create_admin_there_is_one_default(
    tmp_path: Path, database_url: str, monkeypatch: pytest.MonkeyPatch
):
    settings = settings_for(tmp_path, database_url)
    migrate.upgrade("head", settings)
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", database_url)
    result = CliRunner().invoke(
        cli, ["create-admin", USERNAME, "--password-stdin"], input=f"{PASSWORD}\n"
    )
    assert result.exit_code == 0, result.output
    # The command does not start the server: the default comes with its first start.
    assert instances_in(database_url) == []

    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
        assert r.status_code == 204, r.text
        assert_the_default(sources(client))
    assert_one_default_row(database_url)


def test_in_app_mode_there_is_one_default(tmp_path: Path, database_url: str):
    app = make_app(tmp_path, database_url, home_assistant=HomeAssistantSettings(enabled=True))
    with TestClient(app, base_url="http://localhost", client=(SUPERVISOR_ADDRESS, 50000)) as client:
        client.headers.update(INGRESS_HEADERS)
        assert client.get(SETUP).status_code == 404  # no wizard in app mode
        assert_the_default(sources(client))
    assert_one_default_row(database_url)


# ---------------------------------------------------------------- it contacts nothing


class _Outbound:
    """Every connection and name lookup the process starts, but to the test database."""

    def __init__(self, database_url: str) -> None:
        host = httpx.URL(database_url.replace("+psycopg", "")).host if "://" in database_url else ""
        self.allowed = {host} if database_url.startswith("postgresql") else set()
        self.seen: list[str] = []

    def connect(self, address: Any) -> None:
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in self.allowed:
            self.seen.append(f"connect {address!r}")

    def lookup(self, host: Any) -> None:
        if host not in self.allowed and host is not None:
            self.seen.append(f"lookup {host!r}")


def test_startup_makes_no_request_builds_no_plugin_and_runs_no_health_check(
    tmp_path: Path, database_url: str, monkeypatch: pytest.MonkeyPatch
):
    app = make_app(tmp_path, database_url)
    outbound = _Outbound(database_url)
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_send = httpx.AsyncClient.send
    built: list[object] = []
    checked: list[object] = []

    def connect(self: socket.socket, address: Any) -> None:
        outbound.connect(address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        outbound.connect(address)
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kw: Any) -> Any:
        outbound.lookup(host)
        return real_getaddrinfo(host, *args, **kw)

    async def send(self: httpx.AsyncClient, request: httpx.Request, **kw: Any) -> httpx.Response:
        outbound.seen.append(f"http {request.method} {request.url}")
        return await real_send(self, request, **kw)

    real_init = YouTubeSource.__init__

    def init(self: YouTubeSource, *args: Any, **kw: Any) -> None:
        built.append(self)
        real_init(self, *args, **kw)

    async def health(self: YouTubeSource) -> Any:
        checked.append(self)
        raise AssertionError("no health check at startup")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(YouTubeSource, "__init__", init)
    monkeypatch.setattr(YouTubeSource, "health", health)

    with TestClient(app, base_url="http://localhost"):
        instances: PluginInstances = app.state.plugin_instances
        assert instances._live == {}  # no plugin object was built
    assert outbound.seen == []
    assert (built, checked) == ([], [])
    assert_one_default_row(database_url)


# ---------------------------------------------------------------- once only


def test_a_restart_creates_no_second_instance(tmp_path: Path, database_url: str):
    start(tmp_path, database_url)
    first = assert_one_default_row(database_url)
    start(tmp_path, database_url)
    start(tmp_path, database_url)
    assert assert_one_default_row(database_url).id == first.id
    assert len(defaults_recorded(database_url)) == 1


def test_a_deleted_default_stays_deleted(tmp_path: Path, database_url: str):
    start(tmp_path, database_url)
    row = assert_one_default_row(database_url)
    delete_instance(database_url, row.id)
    start(tmp_path, database_url)
    start(tmp_path, database_url)
    assert instances_in(database_url) == []
    assert len(defaults_recorded(database_url)) == 1


def test_the_route_s_deletion_of_the_default_stays_deleted(tmp_path: Path, database_url: str):
    """CFG-12 and SRC-9: deleting the default through the API keeps the audit entry
    that records its creation, so no restart creates it again."""
    app = make_app(tmp_path, database_url)
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        default = sources(client)[0]
        r = client.delete(f"{INSTANCES}/{default['id']}")
        assert r.status_code == 204, r.text
        assert sources(client) == []
    start(tmp_path, database_url)
    start(tmp_path, database_url)
    assert instances_in(database_url) == []
    assert len(defaults_recorded(database_url)) == 1
    [deleted] = recorded(database_url, "plugin_instances.delete")
    assert deleted.target_id == str(default["id"])
    assert deleted.details["plugin"] == "youtube"


def test_a_renamed_default_is_kept_and_none_is_added(tmp_path: Path, database_url: str):
    start(tmp_path, database_url)
    row = assert_one_default_row(database_url)

    async def rename(db: AsyncSession) -> None:
        await db.execute(
            update(PluginInstance).where(PluginInstance.id == row.id).values(name="Synthetic Tube")
        )

    in_db(database_url, rename)
    start(tmp_path, database_url)
    assert [(r.id, r.name) for r in instances_in(database_url)] == [(row.id, "Synthetic Tube")]


def test_a_deleted_youtube_instance_an_operator_made_is_not_replaced(
    tmp_path: Path, database_url: str
):
    app = make_app(tmp_path, database_url)
    with TestClient(app, base_url="http://localhost") as client:
        set_up(client, app)
        default = sources(client)[0]
        delete_instance(database_url, default["id"])
        made = client.post(
            INSTANCES, json={"kind": "source", "plugin": "youtube", "name": "Synthetic Tube"}
        )
        assert made.status_code == 201, made.text
    delete_instance(database_url, made.json()["id"])

    # Even without the server's own record, an instance made through the API counts.
    async def forget_the_default(db: AsyncSession) -> None:
        await db.execute(delete(AuditEntry).where(AuditEntry.action == CREATE_DEFAULT))

    in_db(database_url, forget_the_default)
    start(tmp_path, database_url)
    assert instances_in(database_url) == []


def test_a_source_instance_with_the_name_counts_as_having_one_for_good(
    tmp_path: Path, database_url: str, caplog: pytest.LogCaptureFixture
):
    """The product owner's answer on #186: a default never appears later out of the blue."""
    settings = settings_for(tmp_path, database_url)
    migrate.upgrade("head", settings)

    async def other(db: AsyncSession) -> int:
        row = PluginInstance(kind="source", plugin="synthetic", name="YouTube", config={})
        db.add(row)
        await db.flush()
        return row.id

    def why(records: list[logging.LogRecord]) -> list[str]:
        return [r.getMessage() for r in records if r.name == "boardtape.plugins.defaults"]

    other_id = in_db(database_url, other)
    with caplog.at_level(logging.WARNING, logger="boardtape.plugins.defaults"):
        start(tmp_path, database_url)
    assert [r.id for r in instances_in(database_url)] == [other_id]
    assert defaults_recorded(database_url) == []
    [message] = why(caplog.records)
    assert (
        "none will be" in message and f"instance {other_id} is already named 'YouTube'" in message
    )
    # The same kind of record as a default the server made, naming the instance with the name.
    [entry] = recorded(database_url, DEFAULT_NOT_CREATED)
    assert (entry.actor_kind, entry.target_type, entry.target_id) == (
        "system",
        "plugin_instance",
        str(other_id),
    )
    assert entry.details == {
        "kind": "source",
        "plugin": "youtube",
        "name": "YouTube",
        "reason": "name_taken",
    }

    # Later starts are silent and make none, even once the name is free.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="boardtape.plugins.defaults"):
        start(tmp_path, database_url)

        async def rename(db: AsyncSession) -> None:
            await db.execute(
                update(PluginInstance).where(PluginInstance.id == other_id).values(name="Synthetic")
            )

        in_db(database_url, rename)
        start(tmp_path, database_url)
        delete_instance(database_url, other_id)
        start(tmp_path, database_url)
    assert why(caplog.records) == []
    assert instances_in(database_url) == []
    assert len(recorded(database_url, DEFAULT_NOT_CREATED)) == 1
    assert defaults_recorded(database_url) == []


# ---------------------------------------------------------------- which plugins


class RequiredConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: str  # no default


class SyntheticYouTube(FakeSource):
    """A source that takes the YouTube source's id."""

    id: ClassVar[str] = "youtube"


class SyntheticBuiltin(FakeSource):
    id: ClassVar[str] = "youtube"
    config_model: ClassVar[type[BaseModel]] = RequiredConfig


def _defaults(*plugins: LoadedPlugin) -> list[DefaultInstance]:
    async def run() -> list[DefaultInstance]:
        async with httpx.AsyncClient() as http:
            return default_instances(PluginInstances(plugins, SecretsKey.generate(), http))

    return asyncio.run(run())


def _source(cls: type, *, first_party: bool, name: str = "youtube") -> LoadedPlugin:
    return LoadedPlugin(
        group="boardtape.sources",
        name=name,
        cls=cls,
        distribution="synthetic-plugin",
        first_party=first_party,
    )


def test_the_built_in_youtube_source_qualifies():
    assert _defaults(_source(YouTubeSource, first_party=True)) == [
        DefaultInstance("source", "youtube", "YouTube")
    ]


def test_a_third_party_source_never_qualifies_even_with_the_youtube_id():
    assert _defaults(_source(SyntheticYouTube, first_party=False)) == []
    # FakeSource's settings all have defaults: being third-party is enough to keep it out.
    assert _defaults(_source(FakeSource, first_party=False, name="fake")) == []


def test_a_built_in_source_with_a_setting_without_a_default_does_not_qualify(
    caplog: pytest.LogCaptureFixture,
):
    with caplog.at_level(logging.WARNING, logger="boardtape.plugins.defaults"):
        assert _defaults(_source(SyntheticBuiltin, first_party=True)) == []
    assert "has a setting without a default" in caplog.text


def test_a_built_in_source_not_named_as_a_default_does_not_qualify():
    assert _defaults(_source(FakeSource, first_party=True, name="fake")) == []


def test_only_sources_qualify():
    plugin = LoadedPlugin(
        group="boardtape.players",
        name="youtube",
        cls=YouTubeSource,
        distribution=None,
        first_party=True,
    )
    assert _defaults(plugin) == []

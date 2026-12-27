# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plugin routes and plugin instances (work packages 4.2, 6.2, 6.3 and 7.12; CFG-3, CFG-5,
CFG-6, CFG-12, PLY-6, PLY-7).

The app is driven over ASGI with ``httpx``, with a fake actor source in place
of a session and a ``PluginInstances`` holding synthetic plugins, and the
webhook and Music Assistant players, in place of the lifespan's. Each instance's
HTTP client is an ``httpx.MockTransport`` that hands each request to the test
receiver for its host, and refuses any other, and the Music Assistant player
connects to an in-memory stand-in server: nothing reaches the network. Every response a
test's client receives is kept, and each test ends by searching them all for
every secret value it used: a secret value never appears in any response.
Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets as std_secrets
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, ClassVar, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from music_assistant_standin import StandIn
from pipeline_harness import clear
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from webhook_receiver import Receiver

import boardtape.builtin.player_music_assistant as music_assistant
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.player_music_assistant import MusicAssistant
from boardtape.builtin.player_webhook import TYPE_TEST, Webhook
from boardtape.builtin.setlist_manual import ManualImporter
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    AuditEntry,
    Delivery,
    Library,
    PlayerTarget,
    PluginInstance,
    Role,
    Secret,
    Subscription,
    User,
)
from boardtape.plugins.instances import (
    InstanceState,
    InstanceUnavailable,
    PluginInstances,
    secret_fields,
    unsupported_secrets,
)
from boardtape.plugins.registry import LoadedPlugin, QuarantinedPlugin
from boardtape.secrets import KEY_FILE, SecretsKey, load_secrets
from boardtape_sdk import HealthStatus, NotifyResult, PluginContext, PluginError, PluginHealth
from boardtape_sdk.testing import FakeSource

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-plugins-admin"
SDK_RANGE = ">=0.1.0.dev0,<0.2"
INSTANCES = "/api/v1/plugins/instances"


def synthetic(label: str) -> str:
    """A secret value for this run only."""
    return f"synthetic-{label}-{std_secrets.token_urlsafe(12)}"


# ---------------------------------------------------------------- synthetic plugins


class SyntheticConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: str = "https://synthetic.example.test"
    retries: int = Field(default=3, ge=0, le=10)
    token: SecretStr
    password: SecretStr | None = None

    @field_validator("token")
    @classmethod
    def _no_spaces(cls, value: SecretStr) -> SecretStr:
        if " " in value.get_secret_value():
            # A careless plugin that names the value: the API must not pass it on.
            raise ValueError(f"the token {value.get_secret_value()!r} has a space")
        return value


class SyntheticPlayer:
    """A player whose health check does what ``behaviour`` says."""

    id: ClassVar[str] = "synthetic"
    version: ClassVar[str] = "1.0"
    requires_sdk: ClassVar[str] = SDK_RANGE
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = SyntheticConfig

    behaviour: ClassVar[str] = "ok"
    built: ClassVar[list[SyntheticPlayer]] = []
    #: For ``probe``: the SQLite file whose write lock the check tries to take.
    probe_database: ClassVar[Path | None] = None
    #: For ``probe``: whether the lock was free while the check ran.
    lock_was_free: ClassVar[bool | None] = None

    def __init__(self, config: SyntheticConfig, context: PluginContext) -> None:
        self.config = config
        self.context = context
        self.closed = False
        if self.behaviour == "refuse":
            raise PluginError(
                code="synthetic.refused",
                message=f"refused {config.token.get_secret_value()}",
                hint="Synthetic hint.",
            )
        SyntheticPlayer.built.append(self)

    async def health(self) -> Any:
        token = self.context.secrets.get("token")
        match self.behaviour:
            case "raise":
                raise RuntimeError(f"cannot reach the service with {token}")
            case "hang":
                await asyncio.sleep(60)
            case "wrong":
                return {"status": "ok"}
            case "warn":
                return PluginHealth(status=HealthStatus.WARN, message="Synthetic warning.")
            case "probe":
                SyntheticPlayer.lock_was_free = _write_lock_is_free(SyntheticPlayer.probe_database)
        return PluginHealth(
            status=HealthStatus.OK, message=f"answered for {token}", hint=f"hint {token}"
        )

    async def aclose(self) -> None:
        self.closed = True

    def wants(self, *_: object) -> bool:
        return False

    async def notify(self, *_: object) -> Any:
        token = self.context.secrets.get("token")
        match self.behaviour:
            case "raise":
                raise RuntimeError(f"cannot reach the service with {token}")
            case "hang":
                await asyncio.sleep(60)
            case "probe":
                SyntheticPlayer.lock_was_free = _write_lock_is_free(SyntheticPlayer.probe_database)
                return NotifyResult(delivered=True)
            case "deliver":
                return NotifyResult(delivered=True, detail=f"told {token}")
        return None


def _write_lock_is_free(database: Path | None) -> bool:
    """Whether a connection of its own takes SQLite's write lock at once."""
    assert database is not None
    conn = sqlite3.connect(database, timeout=0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


class Inner(BaseModel):
    key: SecretStr


class NestedConfig(BaseModel):
    inner: Inner
    keys: list[SecretStr] = []


class NestedPlayer(SyntheticPlayer):
    id: ClassVar[str] = "nested"
    config_model: ClassVar[type[BaseModel]] = NestedConfig


class GuestImporter(ManualImporter):
    """A third-party importer whose settings all have defaults: it still needs an instance."""

    id: ClassVar[str] = "guest"


PLUGINS = [
    LoadedPlugin("boardtape.players", "synthetic", SyntheticPlayer, "synthetic-dist"),
    LoadedPlugin("boardtape.players", "nested", NestedPlayer, "synthetic-dist"),
    LoadedPlugin("boardtape.sources", "fake", FakeSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.players", "webhook", Webhook, "boardtape"),
    LoadedPlugin("boardtape.players", "music_assistant", MusicAssistant, "boardtape"),
    LoadedPlugin("boardtape.setlists", "manual", ManualImporter, "boardtape", first_party=True),
    LoadedPlugin("boardtape.setlists", "guest", GuestImporter, "synthetic-dist"),
    QuarantinedPlugin("boardtape.players", "broken", "synthetic:Broken", "ImportError: x"),
]


class Source:
    """A fake actor source: the actor every request has."""

    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'plugins.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=2)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def reset_synthetic_player() -> Iterator[None]:
    SyntheticPlayer.behaviour = "ok"
    SyntheticPlayer.built = []
    SyntheticPlayer.probe_database = SyntheticPlayer.lock_was_free = None
    yield
    SyntheticPlayer.behaviour = "ok"
    SyntheticPlayer.built = []
    SyntheticPlayer.probe_database = SyntheticPlayer.lock_was_free = None


type Receivers = dict[str, Any]


@pytest.fixture
def receivers() -> Receivers:
    """The test receiver for each host the plugins may reach; any other host is refused."""
    return {}


@pytest.fixture
async def instances(receivers: Receivers) -> AsyncIterator[PluginInstances]:
    def route(request: httpx.Request) -> httpx.Response:
        receiver = receivers.get(request.url.host)
        if receiver is None:
            raise httpx.ConnectError("connection refused", request=request)
        return receiver(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as http:
        manager = PluginInstances(
            PLUGINS,
            SecretsKey.generate(),
            http,
            health_timeout=0.2,
            transport=httpx.MockTransport(route),
        )
        yield manager
        await manager.aclose()


@pytest.fixture
def role() -> str:
    return Role.ADMIN


@pytest.fixture
async def actor(engine: AsyncEngine, role: str) -> Actor:
    """The signed-in user, a row of its own, since an instance records who created it."""
    users = cast(Table, User.__table__)
    async with engine.begin() as conn:
        await conn.execute(delete(users).where(users.c.username == USERNAME))
        user_id = (
            await conn.execute(
                insert(users).values(username=USERNAME, role=role).returning(users.c.id)
            )
        ).scalar_one()
    return Actor(user_id=user_id, role=role, via=Via.SESSION, credential_id=10)


@pytest.fixture
def source(actor: Actor) -> Source:
    return Source(actor)


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    source: Source,
    instances: PluginInstances,
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = engine
    app.state.actor_sources = (source,)
    app.state.plugin_instances = instances
    return app


class Seen:
    """Every response the test's client received, and every secret value it used."""

    def __init__(self) -> None:
        self.responses: list[httpx.Response] = []
        self.values: set[str] = set()

    def secret(self, label: str) -> str:
        value = synthetic(label)
        self.values.add(value)
        return value


@pytest.fixture
async def seen() -> AsyncIterator[Seen]:
    found = Seen()
    yield found
    # A secret value never appears in any response (CFG-6, SEC-7).
    leaks = [
        f"{value} in {r.request.method} {r.request.url.path}"
        for r in found.responses
        for value in found.values
        if value in r.text or any(value in v for v in r.headers.values())
    ]
    assert leaks == []


@pytest.fixture
async def client(app: FastAPI, seen: Seen) -> AsyncIterator[httpx.AsyncClient]:
    async def keep(response: httpx.Response) -> None:
        await response.aread()
        seen.responses.append(response)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", event_hooks={"response": [keep]}
    ) as client:
        yield client


async def create(
    client: httpx.AsyncClient, token: str, *, name: str = "Synthetic Player", **body: Any
) -> dict[str, Any]:
    r = await client.post(
        INSTANCES,
        json={"kind": "player", "plugin": "synthetic", "name": name, "secrets": {"token": token}}
        | body,
    )
    assert r.status_code == 201, r.text
    return r.json()


def fields_of(response: httpx.Response) -> dict[str, str]:
    return {f["field"]: f["code"] for f in response.json()["fields"]}


async def rows(engine: AsyncEngine, model: type[Any]) -> list[Any]:
    async with AsyncSession(engine) as db:
        return list((await db.scalars(select(model).order_by(model.id))).all())


# ---------------------------------------------------------------- the plugin list


async def listed(client: httpx.AsyncClient) -> dict[tuple[str | None, str], dict[str, Any]]:
    r = await client.get("/api/v1/plugins")
    assert r.status_code == 200, r.text
    return {(p["kind"], p["id"]): p for p in r.json()["items"]}


async def test_the_plugin_list_describes_each_plugin(client: httpx.AsyncClient):
    items = await listed(client)
    assert set(items) == {
        ("player", "synthetic"),
        ("player", "nested"),
        ("player", "webhook"),
        ("player", "music_assistant"),
        ("source", "fake"),
        ("setlist", "manual"),
        ("setlist", "guest"),
        ("player", "broken"),
    }
    player = items[("player", "synthetic")]
    assert player["version"] == "1.0" and player["first_party"] is False
    assert player["secret_fields"] == ["token", "password"]
    properties = player["config_schema"]["properties"]
    assert properties["token"]["writeOnly"] is True
    assert properties["retries"]["maximum"] == 10
    assert "resolve" in items[("source", "fake")]["capabilities"]
    assert player["error"] is None


async def test_a_plugin_that_failed_to_load_is_listed_with_its_error(client: httpx.AsyncClient):
    """CFG-4: it stops neither the server nor the list."""
    assert (await listed(client))[("player", "broken")] == {
        "kind": "player",
        "id": "broken",
        "version": None,
        "state": "failed_to_load",
        "error": "ImportError: x",
        "capabilities": [],
        "first_party": False,
        "config_schema": None,
        "secret_fields": [],
    }


async def test_every_plugin_that_failed_is_listed(
    app: FastAPI, client: httpx.AsyncClient, instances: PluginInstances, seen: Seen
):
    """Two that claim one id, one that a loaded plugin has, and a package that cannot be read."""
    webhook = "https://synthetic.example.test/?token=" + seen.secret("in-an-error")
    app.state.plugin_instances = PluginInstances(
        [
            *PLUGINS,
            QuarantinedPlugin("", "unreadable.dist-info", "/synthetic", "UnicodeDecodeError: y"),
            QuarantinedPlugin("boardtape.players", "twin", "one:Twin", "duplicate", "1.0"),
            QuarantinedPlugin("boardtape.players", "twin", "two:Twin", "duplicate", "2.0"),
            QuarantinedPlugin("boardtape.players", "webhook", "x:Y", f"ValueError: {webhook}"),
            QuarantinedPlugin("synthetic.unknown", "other", "x:Y", "not Boardtape's"),
        ],
        instances.key,
        instances.http,
    )
    items = (await client.get("/api/v1/plugins")).json()["items"]
    failed = [i for i in items if i["state"] == "failed_to_load"]
    assert [(i["kind"], i["id"], i["version"]) for i in failed] == [
        (None, "unreadable.dist-info", None),
        ("player", "broken", None),
        ("player", "twin", "1.0"),
        ("player", "twin", "2.0"),
        ("player", "webhook", None),
    ]
    assert items[-len(failed) :] == failed
    assert ("player", "webhook", "not_configured") in {
        (i["kind"], i["id"], i["state"]) for i in items
    }


async def test_a_plugin_s_state_follows_its_instances(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    async def state(kind: str, plugin: str) -> str:
        return (await listed(client))[(kind, plugin)]["state"]

    # A built-in importer whose settings all have defaults runs without an instance;
    # no other plugin does.
    assert await state("setlist", "manual") == "ready"
    assert await state("setlist", "guest") == "not_configured"
    assert await state("source", "fake") == "not_configured"
    assert await state("player", "synthetic") == "not_configured"

    first = await create(client, seen.secret("token"))
    assert await state("player", "synthetic") == "ready"
    await client.patch(f"{INSTANCES}/{first['id']}", json={"enabled": False})
    assert await state("player", "synthetic") == "ready"

    # One instance that is not valid is what a person has to see to.
    second = await create(client, seen.secret("token"), name="Second Synthetic Player")
    async with engine.begin() as conn:
        await conn.execute(
            update(cast(Table, PluginInstance.__table__))
            .where(PluginInstance.id == second["id"])
            .values(config={"retries": 99})
        )
    assert await state("player", "synthetic") == "invalid_configuration"


def test_secret_fields_are_the_top_level_secret_str_ones():
    assert secret_fields(SyntheticConfig) == ("token", "password")
    assert unsupported_secrets(SyntheticConfig) == ()
    assert secret_fields(NestedConfig) == ()
    assert unsupported_secrets(NestedConfig) == ("inner", "keys")


# ---------------------------------------------------------------- create and read


async def test_an_instance_is_created_with_its_secret_kept_apart(
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    seen: Seen,
    instances: PluginInstances,
    actor: Actor,
):
    token = seen.secret("token")
    created = await create(client, token, config={"retries": 5})
    assert created["config"] == {"retries": 5}
    assert created["secrets"] == [
        {"name": "token", "is_set": True},
        {"name": "password", "is_set": False},
    ]
    assert created["state"] == InstanceState.READY
    assert (created["message"], created["problems"], created["health"]) == (None, [], None)
    assert created["enabled"] is True

    r = await client.get(f"{INSTANCES}/{created['id']}")
    assert r.status_code == 200 and r.json() == created
    listed = await client.get(INSTANCES, params={"kind": "player"})
    assert [i["id"] for i in listed.json()["items"]] == [created["id"]]
    assert (await client.get(INSTANCES, params={"kind": "source"})).json()["items"] == []

    (row,) = await rows(engine, PluginInstance)
    assert row.config == {"retries": 5} and row.created_by == actor.user_id
    (secret,) = await rows(engine, Secret)
    assert (secret.field, secret.key_id) == ("token", instances.key.key_id)
    assert token.encode() not in secret.ciphertext
    (entry,) = await rows(engine, AuditEntry)
    assert entry.action == "plugin_instances.create"
    assert entry.details["write_only_fields"] == ["token"]
    assert token not in repr(entry.details)


async def test_settings_the_plugin_refuses_save_nothing(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    token, spaced = seen.secret("token"), seen.secret("spaced") + " x"
    seen.values.add(spaced)
    body = {"kind": "player", "plugin": "synthetic", "name": "Refused"}
    cases: list[tuple[dict[str, Any], dict[str, str]]] = [
        ({}, {"secrets.token": "missing"}),
        (
            {"secrets": {"token": token}, "config": {"retries": 99}},
            {"config.retries": "less_than_equal"},
        ),
        (
            {"secrets": {"token": token}, "config": {"colour": "red"}},
            {"config.colour": "extra_forbidden"},
        ),
        ({"config": {"token": token}}, {"config.token": "secret_field"}),
        ({"secrets": {"token": token, "nope": token}}, {"secrets.nope": "unknown"}),
        ({"secrets": {"token": spaced}}, {"secrets.token": "value_error"}),
        ({"secrets": {"token": None}}, {"secrets.token": "missing"}),
    ]
    for extra, expected in cases:
        r = await client.post(INSTANCES, json=body | extra)
        assert r.status_code == 422, (extra, r.text)
        assert r.json()["code"] == "plugin_instance.config_invalid"
        assert fields_of(r) == expected, extra
    spaced_refusal = seen.responses[-2].json()["fields"][0]["message"]
    assert "[redacted]" in spaced_refusal

    r = await client.post(INSTANCES, json=body | {"plugin": "missing"})
    assert r.status_code == 422 and fields_of(r) == {"plugin": "unknown"}
    r = await client.post(INSTANCES, json=body | {"plugin": "broken"})  # quarantined
    assert r.json()["code"] == "plugin_instance.plugin_unavailable"
    r = await client.post(INSTANCES, json=body | {"name": "  "})
    assert r.status_code == 422 and fields_of(r) == {"name": "string_too_short"}
    r = await client.post(INSTANCES, json=body | {"surprise": True})
    assert r.status_code == 422 and fields_of(r) == {"surprise": "extra_forbidden"}
    r = await client.post(INSTANCES, json=body | {"secrets": {"token": 12345678901234}})
    assert r.status_code == 422 and fields_of(r) == {"secrets.token": "string_type"}
    assert await rows(engine, PluginInstance) == []
    assert await rows(engine, Secret) == []


async def test_a_plugin_with_a_nested_secret_cannot_be_configured(
    client: httpx.AsyncClient, seen: Seen
):
    r = await client.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "nested",
            "name": "Nested",
            "config": {"inner": {"key": seen.secret("nested")}},
        },
    )
    assert r.status_code == 422
    assert fields_of(r) == {
        "config.inner": "secret_field_unsupported",
        "config.keys": "secret_field_unsupported",
    }


async def test_names_are_unique_within_a_kind(client: httpx.AsyncClient, seen: Seen):
    first = await create(client, seen.secret("a"), name="Same")
    r = await client.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "synthetic",
            "name": "Same",
            "secrets": {"token": seen.secret("b")},
        },
    )
    assert r.status_code == 409 and r.json()["code"] == "plugin_instance.name_taken"
    source = await client.post(INSTANCES, json={"kind": "source", "plugin": "fake", "name": "Same"})
    assert source.status_code == 201, source.text  # another kind may use it
    second = await create(client, seen.secret("c"), name="Other")
    r = await client.patch(f"{INSTANCES}/{second['id']}", json={"name": "Same"})
    assert r.status_code == 409 and r.json()["code"] == "plugin_instance.name_taken"
    r = await client.patch(f"{INSTANCES}/{first['id']}", json={"name": "Same"})
    assert r.status_code == 200  # its own name


# ---------------------------------------------------------------- update


async def test_secrets_are_replaced_kept_and_cleared(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen, instances: PluginInstances
):
    token, password, new_token = seen.secret("token"), seen.secret("pw"), seen.secret("new")
    created = await create(client, token, secrets={"token": token, "password": password})
    url = f"{INSTANCES}/{created['id']}"
    assert [s["is_set"] for s in created["secrets"]] == [True, True]

    async def stored() -> dict[str, str]:
        async with AsyncSession(engine) as db:
            return dict((await load_secrets(db, instances.key, created["id"])).values)

    r = await client.patch(url, json={"config": {"endpoint": "https://other.example.test"}})
    assert r.status_code == 200, r.text
    assert r.json()["config"] == {"endpoint": "https://other.example.test"}
    assert await stored() == {"token": token, "password": password}  # left out: kept

    r = await client.patch(url, json={"secrets": {"token": new_token, "password": None}})
    assert r.status_code == 200, r.text
    assert r.json()["secrets"] == [
        {"name": "token", "is_set": True},
        {"name": "password", "is_set": False},
    ]
    assert r.json()["config"] == {"endpoint": "https://other.example.test"}  # config kept
    assert await stored() == {"token": new_token}

    r = await client.patch(url, json={"secrets": {"password": password}})
    r = await client.patch(url, json={"secrets": {"password": ""}})  # "" clears too
    assert await stored() == {"token": new_token}

    entries = [e for e in await rows(engine, AuditEntry) if e.action == "plugin_instances.update"]
    assert entries[1].details["write_only_fields_replaced"] == ["token"]
    assert entries[1].details["write_only_fields_cleared"] == ["password"]
    assert entries[0].details["fields"] == ["endpoint"]
    for entry in entries:
        assert not any(v in repr(entry.details) for v in seen.values)


async def test_a_refused_update_changes_nothing(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen, instances: PluginInstances
):
    token = seen.secret("token")
    created = await create(client, token, config={"retries": 2})
    url = f"{INSTANCES}/{created['id']}"
    before = (await rows(engine, PluginInstance))[0]
    for body, expected in [
        (
            {"config": {"retries": 99}, "secrets": {"token": seen.secret("x")}},
            {"config.retries": "less_than_equal"},
        ),
        ({"secrets": {"token": None}, "name": "Renamed"}, {"secrets.token": "missing"}),
        ({"secrets": {"other": seen.secret("y")}}, {"secrets.other": "unknown"}),
        ({"config": {"token": seen.secret("z")}}, {"config.token": "secret_field"}),
    ]:
        r = await client.patch(url, json=body)
        assert r.status_code == 422, r.text
        assert fields_of(r) == expected
    (after,) = await rows(engine, PluginInstance)
    assert (after.config, after.name, after.updated_at) == (
        before.config,
        before.name,
        before.updated_at,
    )
    async with AsyncSession(engine) as db:
        assert (await load_secrets(db, instances.key, created["id"])).values == {"token": token}
    assert [e.action for e in await rows(engine, AuditEntry)] == ["plugin_instances.create"]


async def test_renaming_and_disabling(client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen):
    created = await create(client, seen.secret("token"))
    url = f"{INSTANCES}/{created['id']}"
    r = await client.patch(url, json={"name": " Renamed ", "enabled": False})
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["enabled"]) == ("Renamed", False)
    assert r.json()["state"] == InstanceState.DISABLED and r.json()["hint"]
    assert r.json()["updated_at"] > created["updated_at"]
    r = await client.patch(url, json={})
    assert r.status_code == 200
    assert len(await rows(engine, AuditEntry)) == 2  # no entry for a change of nothing


async def test_unknown_instances_are_not_found(client: httpx.AsyncClient):
    for method, path, body in [
        ("GET", f"{INSTANCES}/999", None),
        ("PATCH", f"{INSTANCES}/999", {}),
        ("POST", f"{INSTANCES}/999/health", None),
    ]:
        r = await client.request(method, path, json=body)
        assert r.status_code == 404 and r.json()["code"] == "http.not_found"


# ---------------------------------------------------------------- health


async def test_a_health_check_runs_on_request_and_is_kept(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    token = seen.secret("token")
    created = await create(client, token)
    r = await client.post(f"{INSTANCES}/{created['id']}/health")
    assert r.status_code == 200, r.text
    health = r.json()["health"]
    assert health["status"] == "ok"
    # The plugin put its secret in its message: it is redacted before anyone sees it.
    assert health["message"] == "answered for [redacted]"
    assert health["hint"] == "hint [redacted]"
    assert health["checked_at"]
    (row,) = await rows(engine, PluginInstance)
    assert row.last_health == {
        "status": "ok",
        "message": "answered for [redacted]",
        "hint": "hint [redacted]",
    }
    assert (await client.get(f"{INSTANCES}/{created['id']}")).json()["health"] == health
    (plugin,) = SyntheticPlayer.built
    assert plugin.context.secrets.get("token") == token
    assert plugin.config.token.get_secret_value() == token
    assert plugin.context.instance_id == row.uid
    assert re.fullmatch("[0-9a-f]{32}", row.uid)  # not the row's number (ADR-0027)

    SyntheticPlayer.behaviour = "warn"
    r = await client.post(f"{INSTANCES}/{created['id']}/health")
    assert r.json()["health"]["status"] == "warn"
    assert len(SyntheticPlayer.built) == 1  # the live object is reused


async def test_a_health_check_holds_no_lock_while_the_plugin_answers(
    client: httpx.AsyncClient, database_url: str, tmp_path: Path, seen: Seen
):
    """The check can take up to the health timeout: the worker must not wait on it (#164).

    A health check is a write request, so on SQLite its transactions take the
    database's write lock. While the plugin answers, another connection must
    still be able to take that lock.
    """
    if not database_url.startswith("sqlite"):
        pytest.skip("PostgreSQL has no database-wide write lock")
    created = await create(client, seen.secret("token"))
    SyntheticPlayer.behaviour = "probe"
    SyntheticPlayer.probe_database = tmp_path / "plugins.db"
    r = await client.post(f"{INSTANCES}/{created['id']}/health")
    assert r.status_code == 200, r.text
    assert SyntheticPlayer.lock_was_free is True
    assert r.json()["health"]["status"] == "ok"


@pytest.mark.parametrize(
    ("behaviour", "message"),
    [
        ("raise", "RuntimeError: cannot reach the service with [redacted]"),
        ("hang", "did not answer within 0.2 seconds"),
        ("wrong", "answered with a dict, not a PluginHealth"),
        ("refuse", "could not be started: refused [redacted]"),
    ],
)
async def test_a_health_check_that_goes_wrong_is_a_failure(
    client: httpx.AsyncClient, seen: Seen, behaviour: str, message: str
):
    created = await create(client, seen.secret("token"))
    SyntheticPlayer.behaviour = behaviour
    r = await client.post(f"{INSTANCES}/{created['id']}/health")
    assert r.status_code == 200, r.text
    health = r.json()["health"]
    assert health["status"] == "fail"
    assert message in health["message"]


async def test_a_reconfigured_instance_is_closed_and_built_again(
    client: httpx.AsyncClient, seen: Seen
):
    first, second = seen.secret("first"), seen.secret("second")
    created = await create(client, first)
    url = f"{INSTANCES}/{created['id']}"
    await client.post(f"{url}/health")
    r = await client.patch(url, json={"secrets": {"token": second}})
    assert r.status_code == 200
    await client.post(f"{url}/health")
    old, new = SyntheticPlayer.built
    assert old.closed and not new.closed
    assert new.context.secrets.get("token") == second


async def test_a_disabled_instance_is_checked_then_closed(client: httpx.AsyncClient, seen: Seen):
    created = await create(client, seen.secret("token"), enabled=False)
    r = await client.post(f"{INSTANCES}/{created['id']}/health")
    assert r.json()["health"]["status"] == "ok"
    (plugin,) = SyntheticPlayer.built
    assert plugin.closed


async def test_an_instance_whose_plugin_is_gone_fails_its_check(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    created = await create(client, seen.secret("token"))
    async with engine.begin() as conn:
        await conn.execute(update(cast(Table, PluginInstance.__table__)).values(plugin="broken"))
    r = await client.get(f"{INSTANCES}/{created['id']}")
    assert r.json()["state"] == InstanceState.PLUGIN_UNAVAILABLE
    assert "failed to load" in r.json()["message"]
    assert r.json()["secrets"] == [{"name": "token", "is_set": True}]
    r = await client.post(f"{INSTANCES}/{created['id']}/health")
    assert r.json()["health"]["status"] == "fail"
    assert SyntheticPlayer.built == []
    r = await client.patch(f"{INSTANCES}/{created['id']}", json={"config": {}})
    assert r.status_code == 409 and r.json()["code"] == "plugin_instance.plugin_unavailable"
    r = await client.patch(f"{INSTANCES}/{created['id']}", json={"enabled": False})
    assert r.status_code == 200  # what doesn't need the plugin still changes


async def test_a_secret_stored_with_another_key_must_be_set_again(
    client: httpx.AsyncClient, seen: Seen, instances: PluginInstances
):
    created = await create(
        client,
        seen.secret("token"),
        secrets={"token": seen.secret("t"), "password": seen.secret("p")},
    )
    url = f"{INSTANCES}/{created['id']}"
    instances.key = SecretsKey.generate()  # as if the database was restored without its key
    r = await client.get(url)
    assert r.json()["state"] == InstanceState.INVALID_CONFIGURATION
    problems = {p["field"]: p for p in r.json()["problems"]}
    assert set(problems) == {"secrets.token", "secrets.password"}
    assert "another secrets key" in problems["secrets.token"]["message"]
    assert (await client.post(f"{url}/health")).json()["health"]["status"] == "fail"

    r = await client.patch(url, json={"config": {"retries": 1}})
    assert r.status_code == 422
    assert fields_of(r) == {"secrets.token": "unreadable"}
    r = await client.patch(url, json={"secrets": {"token": seen.secret("again")}})
    assert r.status_code == 200
    assert r.json()["state"] == InstanceState.INVALID_CONFIGURATION  # the password still is
    r = await client.patch(url, json={"secrets": {"password": None}})
    assert r.json()["state"] == InstanceState.READY


async def test_get_refuses_an_instance_that_cannot_run(
    engine: AsyncEngine, instances: PluginInstances
):
    async with AsyncSession(engine) as db:
        row = PluginInstance(kind="player", plugin="synthetic", name="Broken", config={})
        db.add(row)
        await db.flush()
        with pytest.raises(InstanceUnavailable):
            await instances.get(db, row)  # the token is missing
        assert SyntheticPlayer.built == []


# ---------------------------------------------------------------- authorization


@pytest.mark.parametrize("role", [Role.VIEWER])
async def test_only_administrators_reach_the_plugins(client: httpx.AsyncClient):
    for method, path in [
        ("GET", "/api/v1/plugins"),
        ("GET", INSTANCES),
        ("POST", INSTANCES),
        ("GET", f"{INSTANCES}/1"),
        ("PATCH", f"{INSTANCES}/1"),
        ("DELETE", f"{INSTANCES}/1"),
        ("POST", f"{INSTANCES}/1/health"),
        ("POST", f"{INSTANCES}/1/test-notification"),
        ("GET", f"{INSTANCES}/1/library-sources"),
    ]:
        body = {"kind": "player", "plugin": "synthetic", "name": "x"} if method != "GET" else None
        r = await client.request(method, path, json=body)
        assert r.status_code == 403, (method, path, r.text)


# ---------------------------------------------------------------- deleting an instance (CFG-12)


async def add_instance(engine: AsyncEngine, kind: str, plugin: str, name: str) -> int:
    """An instance row, for a plugin these tests need not build."""
    async with AsyncSession(engine, expire_on_commit=False) as db:
        row = PluginInstance(kind=kind, plugin=plugin, name=name, config={"root": "/synthetic"})
        db.add(row)
        await db.commit()
        return row.id


async def add_library(
    engine: AsyncEngine, name: str, *, players: tuple[int, ...] = (), storage: int | None = None
) -> int:
    storage = storage or await add_instance(engine, "storage", "local", f"{name} storage")
    async with AsyncSession(engine, expire_on_commit=False) as db:
        library = Library(name=name, storage_instance_id=storage)
        db.add(library)
        await db.flush()
        db.add_all(PlayerTarget(library_id=library.id, player_instance_id=p) for p in players)
        await db.commit()
        return library.id


async def add_subscription(engine: AsyncEngine, library: int, source: int, title: str) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        db.add(
            Subscription(
                library_id=library,
                source_instance_id=source,
                source="fake",
                source_kind="playlist",
                external_id=f"synthetic-{title}",
                title=title,
            )
        )
        await db.commit()


async def assert_refused(
    client: httpx.AsyncClient, engine: AsyncEngine, instance_id: int, *names: str
) -> None:
    """A refusal names each of ``names``, and nothing is deleted or recorded."""
    before = len(await rows(engine, Secret)), len(await rows(engine, PlayerTarget))
    r = await client.delete(f"{INSTANCES}/{instance_id}")
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "plugin_instance.in_use"
    for name in names:
        assert name in r.json()["message"], (name, r.json()["message"])
    assert (await client.get(f"{INSTANCES}/{instance_id}")).status_code == 200
    assert (len(await rows(engine, Secret)), len(await rows(engine, PlayerTarget))) == before
    assert [
        e for e in await rows(engine, AuditEntry) if e.action == "plugin_instances.delete"
    ] == []


async def test_an_unused_instance_is_deleted_with_its_secrets_and_recorded(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    token, password = seen.secret("token"), seen.secret("password")
    created = await create(client, token, secrets={"token": token, "password": password})
    kept = await create(client, seen.secret("other"), name="Synthetic Other")
    assert (await client.post(f"{INSTANCES}/{created['id']}/health")).status_code == 200
    [live] = SyntheticPlayer.built

    r = await client.delete(f"{INSTANCES}/{created['id']}")
    assert r.status_code == 204, r.text

    assert (await client.get(f"{INSTANCES}/{created['id']}")).status_code == 404
    assert [i["id"] for i in (await client.get(INSTANCES)).json()["items"]] == [kept["id"]]
    assert {s.plugin_instance_id for s in await rows(engine, Secret)} == {kept["id"]}
    assert live.closed  # the live object is closed (PluginInstances.forget)
    [entry] = [e for e in await rows(engine, AuditEntry) if e.action == "plugin_instances.delete"]
    assert (entry.target_type, entry.target_id) == ("plugin_instance", str(created["id"]))
    assert entry.details == {
        "kind": "player",
        "plugin": "synthetic",
        "name": "Synthetic Player",
        "write_only_fields_removed": ["password", "token"],
        "deliveries_kept": 0,
    }
    # Gone, so a second delete finds nothing.
    assert (await client.delete(f"{INSTANCES}/{created['id']}")).status_code == 404


async def test_an_instance_a_library_stores_its_files_in_is_not_deleted(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    storage = await add_instance(engine, "storage", "local", "Synthetic Folder")
    await add_library(engine, "Synthetic Library A", storage=storage)
    await assert_refused(client, engine, storage, "'Synthetic Library A' stores its files in it")


async def test_an_instance_a_subscription_uses_is_not_deleted(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    source = await add_instance(engine, "source", "fake", "Synthetic Source")
    library = await add_library(engine, "Synthetic Library B")
    await add_subscription(engine, library, source, "Synthetic Playlist One")
    await add_subscription(engine, library, source, "Synthetic Playlist Two")
    await assert_refused(
        client,
        engine,
        source,
        "the subscription 'Synthetic Playlist One' in the library 'Synthetic Library B'",
        "the subscription 'Synthetic Playlist Two' in the library 'Synthetic Library B'",
    )


async def test_a_player_a_library_notifies_is_not_deleted_or_taken_from_it(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    """CFG-12: the player is refused like any other instance in use, not removed from the
    library: schema 0001 would cascade its player targets, so they are checked first."""
    player = await create(client, seen.secret("token"))
    await add_library(engine, "Synthetic Library C", players=(player["id"],))
    await add_library(engine, "Synthetic Library D", players=(player["id"],))
    await assert_refused(
        client,
        engine,
        player["id"],
        "'Synthetic Library C' notifies it as a player",
        "'Synthetic Library D' notifies it as a player",
    )
    assert len(await rows(engine, PlayerTarget)) == 2


async def test_a_deleted_player_s_deliveries_are_kept_under_its_name(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    player = await create(client, seen.secret("token"), name="Synthetic Gone Player")
    other = await create(client, seen.secret("other"), name="Synthetic Staying Player")
    library = await add_library(engine, "Synthetic Library E")
    change = {"event": "published", "keys": []}
    async with AsyncSession(engine) as db:
        db.add_all(
            Delivery(
                library_id=library,
                player_instance_id=player_id,
                event="published",
                change=change,
                status=status,
                retryable=retryable,
                detail=detail,
            )
            for player_id, status, retryable, detail in [
                (player["id"], "delivered", None, "told"),
                (player["id"], "pending", None, None),
                (player["id"], "failed", True, "timed out"),
                (player["id"], "failed", False, "refused"),
                (other["id"], "pending", None, None),
            ]
        )
        await db.commit()

    r = await client.delete(f"{INSTANCES}/{player['id']}")
    assert r.status_code == 204, r.text

    found = sorted(await rows(engine, Delivery), key=lambda d: d.id)
    assert len(found) == 5
    gone = "The player was deleted before this change reached it."
    assert [
        (d.player_instance_id, d.player_name, d.status, d.retryable, d.detail) for d in found
    ] == [
        (None, "Synthetic Gone Player", "delivered", None, "told"),
        (None, "Synthetic Gone Player", "failed", False, gone),
        (None, "Synthetic Gone Player", "failed", False, gone),
        (None, "Synthetic Gone Player", "failed", False, "refused"),
        (other["id"], None, "pending", None, None),
    ]
    [entry] = [e for e in await rows(engine, AuditEntry) if e.action == "plugin_instances.delete"]
    assert entry.details["deliveries_kept"] == 4


async def test_deleting_an_instance_that_does_not_exist_is_not_found(client: httpx.AsyncClient):
    r = await client.delete(f"{INSTANCES}/999999")
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- test notification (PLY-7)

PLAYER_HOST = "player.example.test"


async def create_webhook(
    client: httpx.AsyncClient, secret: str, url: str = f"http://{PLAYER_HOST}/hooks/boardtape"
) -> dict[str, Any]:
    r = await client.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "webhook",
            "name": "Synthetic Webhook",
            "config": {"url": url},
            "secrets": {"secret": secret},
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_a_test_notification_reaches_the_receiver(
    client: httpx.AsyncClient, seen: Seen, receivers: Receivers
):
    secret = seen.secret("signing")
    receivers[PLAYER_HOST] = receiver = Receiver(secret)
    created = await create_webhook(client, secret)
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["delivered"] is True
    assert result["detail"] == f"http://{PLAYER_HOST} answered HTTP 204."
    assert result["hint"] is None and result["retryable"] is False
    assert result["sent_at"]
    (document,) = receiver.accepted
    assert document["type"] == TYPE_TEST and document["changes"] == []
    assert receiver.rejected == []


@pytest.mark.parametrize(
    ("answer", "detail", "retryable", "retry_after_ms"),
    [
        ("unreachable", f"http://{PLAYER_HOST} could not be reached (ConnectError).", True, None),
        ("busy", f"http://{PLAYER_HOST} answered HTTP 503.", True, 30_000),
        ("other_secret", f"http://{PLAYER_HOST} answered HTTP 401: check the secret.", False, None),
    ],
)
async def test_a_test_notification_that_fails_says_why(
    client: httpx.AsyncClient,
    seen: Seen,
    receivers: Receivers,
    answer: str,
    detail: str,
    retryable: bool,
    retry_after_ms: int | None,
):
    secret = seen.secret("signing")
    if answer == "busy":
        receivers[PLAYER_HOST] = Receiver(
            secret, status=503, response_headers={"retry-after": "30"}
        )
    elif answer == "other_secret":
        receivers[PLAYER_HOST] = Receiver(seen.secret("receivers"))
    created = await create_webhook(client, secret)
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["delivered"] is False
    assert result["detail"] == detail
    assert result["retryable"] is retryable
    assert result["retry_after_ms"] == retry_after_ms


async def test_a_webhook_address_is_validated_on_save(client: httpx.AsyncClient, seen: Seen):
    """SEC-5: an address the player could not keep to is refused, and nothing is saved."""
    r = await client.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "webhook",
            "name": "Synthetic Webhook",
            "config": {"mode": "template", "url": "http://${secret}.example.test/"},
        },
    )
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "plugin_instance.config_invalid"
    assert [f["field"] for f in r.json()["fields"]] == ["config.url"]
    created = await create_webhook(client, seen.secret("signing"))
    r = await client.patch(
        f"{INSTANCES}/{created['id']}", json={"config": {"url": "http://user:pw@elsewhere.test/"}}
    )
    assert r.status_code == 422, r.text
    assert (await client.get(f"{INSTANCES}/{created['id']}")).json()["config"] == created["config"]


async def test_only_a_player_is_sent_a_test_notification(client: httpx.AsyncClient):
    r = await client.post(
        INSTANCES, json={"kind": "source", "plugin": "fake", "name": "Synthetic Source"}
    )
    assert r.status_code == 201, r.text
    r = await client.post(f"{INSTANCES}/{r.json()['id']}/test-notification")
    assert r.status_code == 409 and r.json()["code"] == "plugin_instance.not_a_player"
    r = await client.post(f"{INSTANCES}/999999/test-notification")
    assert r.status_code == 404


async def test_a_disabled_player_is_tested_then_closed(client: httpx.AsyncClient, seen: Seen):
    created = await create(client, seen.secret("token"), enabled=False)
    SyntheticPlayer.behaviour = "deliver"
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    assert r.json()["delivered"] is True
    assert r.json()["detail"] == "told [redacted]"  # what the plugin says is redacted
    (plugin,) = SyntheticPlayer.built
    assert plugin.closed


async def test_a_test_notification_holds_no_lock_while_the_plugin_answers(
    client: httpx.AsyncClient, database_url: str, tmp_path: Path, seen: Seen
):
    if not database_url.startswith("sqlite"):
        pytest.skip("PostgreSQL has no database-wide write lock")
    created = await create(client, seen.secret("token"))
    SyntheticPlayer.behaviour = "probe"
    SyntheticPlayer.probe_database = tmp_path / "plugins.db"
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    assert SyntheticPlayer.lock_was_free is True


@pytest.mark.parametrize(
    ("behaviour", "detail", "hint"),
    [
        ("raise", "RuntimeError: cannot reach the service with [redacted]", None),
        ("hang", "did not answer within 0.2 seconds", "reachable"),
        ("ok", "answered with a NoneType, not a NotifyResult", "bug in the plugin"),
        ("refuse", "could not be started: refused [redacted]", "Synthetic hint."),
    ],
)
async def test_a_test_notification_that_goes_wrong_is_not_delivered(
    client: httpx.AsyncClient, seen: Seen, behaviour: str, detail: str, hint: str | None
):
    created = await create(client, seen.secret("token"))
    SyntheticPlayer.behaviour = behaviour
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["delivered"] is False
    assert detail in result["detail"]
    if hint is None:
        assert result["hint"] is None
    else:
        assert hint in result["hint"]


async def test_a_player_whose_plugin_is_gone_is_not_tested(
    client: httpx.AsyncClient, engine: AsyncEngine, seen: Seen
):
    created = await create(client, seen.secret("token"))
    async with engine.begin() as conn:
        await conn.execute(update(cast(Table, PluginInstance.__table__)).values(plugin="broken"))
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    assert r.json()["delivered"] is False
    assert "failed to load" in r.json()["detail"]
    assert r.json()["hint"]
    assert SyntheticPlayer.built == []


# ---------------------------------------------------------------- library sources (PLY-6)

MA_SOURCE = "filesystem_local--SynthSet1"


@pytest.fixture
def music_assistant_server(monkeypatch: pytest.MonkeyPatch, seen: Seen) -> StandIn:
    """The Music Assistant every Music Assistant player connects to, with its own token."""
    server = StandIn(seen.secret("music-assistant"))
    monkeypatch.setattr(music_assistant, "open_connection", server.connect)
    return server


async def create_music_assistant(
    client: httpx.AsyncClient, token: str, **config: Any
) -> dict[str, Any]:
    r = await client.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "music_assistant",
            "name": "Synthetic Music Assistant",
            "config": {"url": "http://192.0.2.20:8095", **config},
            "secrets": {"token": token},
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_the_library_sources_are_listed_then_one_is_chosen(
    client: httpx.AsyncClient, music_assistant_server: StandIn
):
    created = await create_music_assistant(client, music_assistant_server.token)
    assert created["config"] == {"url": "http://192.0.2.20:8095"}
    assert created["secrets"] == [{"name": "token", "is_set": True}]
    r = await client.get(f"{INSTANCES}/{created['id']}/library-sources")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [(s["id"], s["content_type"], s["chosen"]) for s in items] == [
        ("filesystem_local--SynthBk03", "audiobooks", False),
        ("filesystem_local--SynthOth2", "music", False),
        (MA_SOURCE, "music", False),
    ]
    assert items[2] == {
        "id": MA_SOURCE,
        "name": "Filesystem (local disk) [boardtape-sets]",
        "domain": "filesystem_local",
        "available": True,
        "content_type": "music",
        "folders": ["Synthetic Performer Alpha", "Synthetic Performer Beta", "Unknown Artist"],
        "chosen": False,
    }
    # Until a source is chosen, a test notification rescans nothing.
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.json()["delivered"] is False
    assert "No Music Assistant library source is chosen" in r.json()["detail"]
    assert "music/sync" not in music_assistant_server.commands()

    r = await client.patch(
        f"{INSTANCES}/{created['id']}",
        json={"config": {"url": "http://192.0.2.20:8095", "library_source": MA_SOURCE}},
    )
    assert r.status_code == 200, r.text
    r = await client.get(f"{INSTANCES}/{created['id']}/library-sources")
    assert [s["id"] for s in r.json()["items"] if s["chosen"]] == [MA_SOURCE]
    r = await client.post(f"{INSTANCES}/{created['id']}/test-notification")
    assert r.status_code == 200, r.text
    assert r.json()["delivered"] is True
    assert "is rescanning Filesystem (local disk) [boardtape-sets]" in r.json()["detail"]
    syncs = [m for m in music_assistant_server.received if m["command"] == "music/sync"]
    assert [m["args"] for m in syncs] == [{"providers": [MA_SOURCE]}]


async def test_a_disabled_player_lists_its_sources_then_is_closed(
    client: httpx.AsyncClient, instances: PluginInstances, music_assistant_server: StandIn
):
    created = await create_music_assistant(client, music_assistant_server.token)
    r = await client.patch(f"{INSTANCES}/{created['id']}", json={"enabled": False})
    assert r.status_code == 200, r.text
    r = await client.get(f"{INSTANCES}/{created['id']}/library-sources")
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 3
    assert instances._live == {}  # built for the list only


@pytest.mark.parametrize(
    ("trouble", "status", "retryable", "says"),
    [
        ("down", 502, True, "could not be reached"),
        ("silent", 502, True, "did not answer within"),
        ("wrong_token", 502, False, "token is invalid or has expired"),
    ],
)
async def test_sources_that_cannot_be_listed_say_why(
    client: httpx.AsyncClient,
    seen: Seen,
    music_assistant_server: StandIn,
    trouble: str,
    status: int,
    retryable: bool,
    says: str,
):
    token = music_assistant_server.token
    if trouble == "down":
        music_assistant_server.down = True
    elif trouble == "silent":
        music_assistant_server.silent = True
    else:
        token = seen.secret("other-token")
    created = await create_music_assistant(client, token, timeout_seconds=0.05)
    r = await client.get(f"{INSTANCES}/{created['id']}/library-sources")
    assert r.status_code == status, r.text
    body = r.json()
    assert body["code"] == "music_assistant.unavailable"
    assert body["retryable"] is retryable
    assert says in body["message"] and body["hint"]


async def test_a_server_that_hangs_past_the_limit_is_a_timeout(
    client: httpx.AsyncClient, music_assistant_server: StandIn
):
    music_assistant_server.silent = True
    created = await create_music_assistant(client, music_assistant_server.token)
    r = await client.get(f"{INSTANCES}/{created['id']}/library-sources")
    assert r.status_code == 504, r.text
    assert r.json()["code"] == "plugin_instance.library_sources_unavailable"
    assert r.json()["retryable"] is True


async def test_only_a_music_assistant_player_lists_library_sources(
    client: httpx.AsyncClient, seen: Seen
):
    webhook = await create_webhook(client, seen.secret("signing"))
    r = await client.get(f"{INSTANCES}/{webhook['id']}/library-sources")
    assert r.status_code == 409 and r.json()["code"] == "plugin_instance.no_library_sources"
    r = await client.post(
        INSTANCES, json={"kind": "source", "plugin": "fake", "name": "Synthetic Source"}
    )
    r = await client.get(f"{INSTANCES}/{r.json()['id']}/library-sources")
    assert r.status_code == 409 and r.json()["code"] == "plugin_instance.no_library_sources"
    r = await client.get(f"{INSTANCES}/999999/library-sources")
    assert r.status_code == 404


async def test_a_player_whose_settings_are_invalid_lists_nothing(
    client: httpx.AsyncClient, engine: AsyncEngine, music_assistant_server: StandIn
):
    created = await create_music_assistant(client, music_assistant_server.token)
    async with engine.begin() as conn:
        await conn.execute(
            update(cast(Table, PluginInstance.__table__)).values(config={"url": "ftp://x"})
        )
    r = await client.get(f"{INSTANCES}/{created['id']}/library-sources")
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "plugin_instance.unavailable"
    assert music_assistant_server.urls == []


# ---------------------------------------------------------------- the lifespan


def test_the_lifespan_creates_the_key_and_the_instances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    settings = Settings(
        data_dir=tmp_path / "data",
        database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'data' / 'b.db'}"),
    )
    migrate.upgrade("head", settings)
    app = create_app(settings)
    with TestClient(app):
        manager = app.state.plugin_instances
        assert isinstance(manager, PluginInstances)
        assert (tmp_path / "data" / KEY_FILE).is_file()
        first = manager.key
    with TestClient(create_app(settings)) as again:
        assert cast(FastAPI, again.app).state.plugin_instances.key == first

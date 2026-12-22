# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The library routes (work package 4.3; LIB-1 to LIB-5, PUB-6).

The app is driven over ASGI with ``httpx``, with a fake actor source in place
of a session, and a ``PluginInstances`` holding the real local storage driver,
the SDK's in-memory storage and fake player. Library folders are temporary
directories. Tests run on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import clear
from sqlalchemy import Table, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.v1.libraries import APP_MODE_PERMISSION_HINT
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.storage_local import MARKER_NAME, LocalStorage
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    AuditEntry,
    Library,
    PlayerTarget,
    PluginInstance,
    Role,
    User,
)
from boardtape.pipeline.layout import DEFAULT_LAYOUT
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey
from boardtape_sdk.testing import FakePlayer, InMemoryStorage

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-libraries-admin"
LIBRARIES = "/api/v1/libraries"
INSTANCES = "/api/v1/plugins/instances"


PLUGINS = [
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
    LoadedPlugin("boardtape.storage", "memory", InMemoryStorage, "boardtape-sdk"),
    LoadedPlugin("boardtape.players", "fake", FakePlayer, "boardtape-sdk"),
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
        return f"sqlite+aiosqlite:///{tmp_path / 'libraries.db'}"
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
        await clear(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def instances() -> AsyncIterator[PluginInstances]:
    async with httpx.AsyncClient() as http:
        manager = PluginInstances(PLUGINS, SecretsKey.generate(), http)
        yield manager
        await manager.aclose()


@pytest.fixture
def role() -> str:
    return Role.ADMIN


@pytest.fixture
async def actor(engine: AsyncEngine, role: str) -> Actor:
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
def app_mode() -> bool:
    """Whether the server runs as the Home Assistant app; a test parametrizes it."""
    return False


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    actor: Actor,
    instances: PluginInstances,
    app_mode: bool,
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
            home_assistant=HomeAssistantSettings(enabled=app_mode),
        )
    )
    app.state.engine = engine
    app.state.actor_sources = (Source(actor),)
    app.state.plugin_instances = instances
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


async def storage(
    client: httpx.AsyncClient, root: Path, *, name: str = "Synthetic Folder", **body: Any
) -> dict[str, Any]:
    r = await client.post(
        INSTANCES,
        json={"kind": "storage", "plugin": "local", "name": name, "config": {"root": str(root)}}
        | body,
    )
    assert r.status_code == 201, r.text
    return r.json()


async def player(client: httpx.AsyncClient, name: str) -> int:
    r = await client.post(INSTANCES, json={"kind": "player", "plugin": "fake", "name": name})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def library(
    client: httpx.AsyncClient, storage_id: int, *, name: str = "Synthetic Library", **body: Any
) -> dict[str, Any]:
    r = await client.post(LIBRARIES, json={"name": name, "storage_instance_id": storage_id} | body)
    assert r.status_code == 201, r.text
    return r.json()


def folder(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def fields_of(response: httpx.Response) -> dict[str, str]:
    return {f["field"]: f["code"] for f in response.json()["fields"]}


async def rows(engine: AsyncEngine, model: type[Any]) -> list[Any]:
    async with AsyncSession(engine) as db:
        return list((await db.scalars(select(model).order_by(model.id))).all())


# ---------------------------------------------------------------- create


async def test_the_driver_writes_its_marker_holding_no_lock(
    client: httpx.AsyncClient,
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Creating a library is a write request: on SQLite its transactions take the
    write lock. The driver's marker may take time (a network share), so the route
    ends its checks' transaction first, and the job worker is not kept waiting (#164).
    """
    if not database_url.startswith("sqlite"):
        pytest.skip("PostgreSQL has no database-wide write lock")
    seen: list[bool] = []
    original = LocalStorage.create_marker

    async def create_marker(self: LocalStorage) -> None:
        conn = sqlite3.connect(tmp_path / "libraries.db", timeout=0, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
            seen.append(True)
        except sqlite3.OperationalError:
            seen.append(False)
        finally:
            conn.close()
        await original(self)

    monkeypatch.setattr(LocalStorage, "create_marker", create_marker)
    held = await storage(client, folder(tmp_path, "music"))
    await library(client, held["id"])
    assert seen == [True]


async def test_a_library_is_created_with_its_marker_and_defaults(
    client: httpx.AsyncClient, engine: AsyncEngine, tmp_path: Path, actor: Actor
):
    root = folder(tmp_path, "music")
    held = await storage(client, root)
    created = await library(client, held["id"])
    assert created["name"] == "Synthetic Library"
    assert created["storage"] == {"id": held["id"], "plugin": "local", "name": "Synthetic Folder"}
    assert created["path_layout"] == DEFAULT_LAYOUT
    assert created["genre"] == "DJ Set"
    assert created["player_instance_ids"] == []

    # The driver wrote its marker, naming the instance (LIB-3, PUB-8).
    marker = json.loads((root / MARKER_NAME).read_text())
    (instance,) = await rows(engine, PluginInstance)
    assert marker["instance"] == instance.uid

    r = await client.get(f"{LIBRARIES}/{created['id']}")
    assert r.status_code == 200 and r.json() == created
    listed = await client.get(LIBRARIES)
    assert listed.json() == {"items": [created], "next_cursor": None}

    (row,) = await rows(engine, Library)
    assert row.created_by == actor.user_id
    entry = (await rows(engine, AuditEntry))[-1]
    assert (entry.action, entry.target_type, entry.library_id) == (
        "libraries.create",
        "library",
        created["id"],
    )
    assert entry.details["storage_instance_id"] == held["id"]


async def test_a_library_has_its_own_settings(client: httpx.AsyncClient, tmp_path: Path):
    held = await storage(client, folder(tmp_path, "music"))
    one, two = await player(client, "Synthetic Player"), await player(client, "Other Player")
    created = await library(
        client,
        held["id"],
        path_layout="{performer}/{title} [{source_id}].m4a",
        genre="  Synthetic   Concert ",
        player_instance_ids=[two, one, two],
    )
    assert created["path_layout"] == "{performer}/{title} [{source_id}].m4a"
    assert created["genre"] == "Synthetic Concert"
    assert created["player_instance_ids"] == [two, one]


async def test_every_driver_is_asked_for_its_marker(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    """The marker is part of the contract, not the local driver's own (ADR-0027)."""
    asked: list[str] = []
    original = InMemoryStorage.create_marker

    async def create_marker(self: InMemoryStorage) -> None:
        asked.append(self.context.instance_id)
        await original(self)

    monkeypatch.setattr(InMemoryStorage, "create_marker", create_marker)
    r = await client.post(INSTANCES, json={"kind": "storage", "plugin": "memory", "name": "Mem"})
    created = await library(client, r.json()["id"])
    assert created["storage"]["plugin"] == "memory"
    assert len(asked) == 1


async def test_a_folder_the_driver_refuses_saves_nothing(
    client: httpx.AsyncClient, engine: AsyncEngine, tmp_path: Path
):
    # No such folder: Boardtape never creates it.
    missing = await storage(client, tmp_path / "not-mounted", name="Missing")
    r = await client.post(LIBRARIES, json={"name": "Lost", "storage_instance_id": missing["id"]})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "storage.not_a_library"
    assert "cannot hold the library" in r.json()["message"]
    assert not (tmp_path / "not-mounted").exists()

    # A folder that already holds another library: kept as it is (no adopting).
    taken = folder(tmp_path, "taken")
    other_marker = json.dumps({"format": 1, "instance": "elsewhere"}) + "\n"
    (taken / MARKER_NAME).write_text(other_marker)
    held = await storage(client, taken, name="Taken")
    r = await client.post(LIBRARIES, json={"name": "Taken", "storage_instance_id": held["id"]})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "storage.other_library"
    assert MARKER_NAME in (r.json()["hint"] or "")
    assert (taken / MARKER_NAME).read_text() == other_marker

    assert await rows(engine, Library) == []
    assert [e.action for e in await rows(engine, AuditEntry)] == ["plugin_instances.create"] * 2


@pytest.fixture
def unwritable(tmp_path: Path) -> Iterator[Path]:
    """A folder Boardtape can read but not write, like ``/media/other`` in the app."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root writes regardless of mode")
    path = folder(tmp_path, "other")
    path.chmod(0o555)
    try:
        yield path
    finally:
        path.chmod(0o755)


async def refused_for_permission(
    client: httpx.AsyncClient, engine: AsyncEngine, unwritable: Path
) -> dict[str, Any]:
    held = await storage(client, unwritable, name="Other folder")
    r = await client.post(LIBRARIES, json={"name": "Other", "storage_instance_id": held["id"]})
    assert r.status_code == 409, r.text
    body = r.json()
    # The code stays: the web form and API clients rely on it.
    assert body["code"] == "local.io_error"
    # The message names the folder that could not be written (ADR-0030 decision 4).
    assert body["message"] == (
        "The storage instance 'Other folder' cannot hold the library: cannot write "
        f"{MARKER_NAME} in the library folder {unwritable}: permission denied"
    )
    assert list(unwritable.iterdir()) == []
    assert await rows(engine, Library) == []
    return body


async def test_a_folder_boardtape_cannot_write_is_named_with_the_users_permissions(
    client: httpx.AsyncClient, engine: AsyncEngine, unwritable: Path
):
    body = await refused_for_permission(client, engine, unwritable)
    assert body["hint"] == "Check that the Boardtape user can write to the library."


@pytest.mark.parametrize("app_mode", [True])
async def test_inside_home_assistant_the_hint_names_the_apps_folder(
    client: httpx.AsyncClient, engine: AsyncEngine, unwritable: Path
):
    body = await refused_for_permission(client, engine, unwritable)
    assert body["hint"] == APP_MODE_PERMISSION_HINT
    assert body["hint"] == (
        "Inside Home Assistant, Boardtape can write only to /media/boardtape in the media "
        "folder. Choose that folder, or a folder inside it."
    )


@pytest.mark.parametrize("app_mode", [True])
async def test_inside_home_assistant_other_refusals_keep_their_hint(
    client: httpx.AsyncClient, tmp_path: Path
):
    missing = await storage(client, tmp_path / "not-mounted", name="Missing")
    r = await client.post(LIBRARIES, json={"name": "Lost", "storage_instance_id": missing["id"]})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "storage.not_a_library"
    assert r.json()["hint"] == (
        "Create the folder, or mount the volume, first. Boardtape never creates it."
    )


async def test_a_disabled_storage_instance_cannot_hold_a_new_library(
    client: httpx.AsyncClient, tmp_path: Path
):
    held = await storage(client, folder(tmp_path, "music"), enabled=False)
    r = await client.post(LIBRARIES, json={"name": "Off", "storage_instance_id": held["id"]})
    assert r.status_code == 409
    assert r.json()["code"] == "plugin_instance.unavailable"


async def test_one_library_per_storage_instance_and_per_name(
    client: httpx.AsyncClient, tmp_path: Path
):
    first = await storage(client, folder(tmp_path, "one"), name="One")
    second = await storage(client, folder(tmp_path, "two"), name="Two")
    await library(client, first["id"], name="Synthetic Library")

    r = await client.post(LIBRARIES, json={"name": "Another", "storage_instance_id": first["id"]})
    assert r.status_code == 409 and r.json()["code"] == "library.storage_in_use"
    r = await client.post(
        LIBRARIES, json={"name": "Synthetic Library", "storage_instance_id": second["id"]}
    )
    assert r.status_code == 409 and r.json()["code"] == "library.name_taken"
    # More than one library can exist (LIB-4).
    await library(client, second["id"], name="Second Library")
    assert len((await client.get(LIBRARIES)).json()["items"]) == 2


async def test_refused_fields_name_themselves(client: httpx.AsyncClient, tmp_path: Path):
    held = await storage(client, folder(tmp_path, "music"))
    speaker = await player(client, "Synthetic Player")
    body = {"name": "Synthetic Library", "storage_instance_id": held["id"]}
    cases: list[tuple[dict[str, Any], str, dict[str, str]]] = [
        ({"storage_instance_id": speaker}, "library.storage_unknown", {}),
        ({"storage_instance_id": 999_999}, "library.storage_unknown", {}),
        ({"path_layout": "{artist}.m4a"}, "library.layout_invalid", {}),
        ({"path_layout": "../{title}.m4a"}, "library.layout_invalid", {}),
        ({"player_instance_ids": [held["id"]]}, "library.player_unknown", {}),
        ({"name": "   "}, "request.invalid", {"name": "string_too_short"}),
        ({"genre": "  "}, "request.invalid", {"genre": "string_too_short"}),
        ({"genre": "\u200b\x00"}, "request.invalid", {"genre": "value_error"}),
        ({"surprise": 1}, "request.invalid", {"surprise": "extra_forbidden"}),
    ]
    for extra, code, fields in cases:
        r = await client.post(LIBRARIES, json=body | extra)
        assert r.status_code == 422, (extra, r.text)
        assert r.json()["code"] == code, extra
        if fields:
            assert fields_of(r) == fields, extra
    r = await client.post(LIBRARIES, json=body | {"path_layout": "{title}.mp3"})
    assert fields_of(r) == {"path_layout": "invalid"}
    assert "must end in .m4a" in r.json()["message"]


# ---------------------------------------------------------------- read and update


async def test_an_unknown_library_is_not_found(client: httpx.AsyncClient):
    assert (await client.get(f"{LIBRARIES}/999999")).status_code == 404
    r = await client.patch(f"{LIBRARIES}/999999", json={"name": "x"})
    assert r.status_code == 404 and r.json()["code"] == "http.not_found"


async def test_a_library_is_renamed_and_its_settings_changed(
    client: httpx.AsyncClient, engine: AsyncEngine, tmp_path: Path
):
    held = await storage(client, folder(tmp_path, "music"))
    created = await library(client, held["id"])
    speaker = await player(client, "Synthetic Player")
    url = f"{LIBRARIES}/{created['id']}"

    r = await client.patch(
        url,
        json={
            "name": "Renamed Library",
            "path_layout": "{date}/{title}.m4a",
            "genre": "Synthetic Concert",
            "player_instance_ids": [speaker],
        },
    )
    assert r.status_code == 200, r.text
    changed = r.json()
    assert (changed["name"], changed["path_layout"], changed["genre"]) == (
        "Renamed Library",
        "{date}/{title}.m4a",
        "Synthetic Concert",
    )
    assert changed["player_instance_ids"] == [speaker]
    assert changed["storage"] == created["storage"]
    assert (await client.get(url)).json() == changed

    entry = (await rows(engine, AuditEntry))[-1]
    assert entry.action == "libraries.update" and entry.library_id == created["id"]
    assert entry.details["name"] == "Renamed Library"

    # Sending the same values again changes nothing and records nothing.
    count = len(await rows(engine, AuditEntry))
    r = await client.patch(url, json={"name": "Renamed Library", "player_instance_ids": [speaker]})
    assert r.status_code == 200 and r.json()["updated_at"] == changed["updated_at"]
    assert len(await rows(engine, AuditEntry)) == count

    r = await client.patch(url, json={"player_instance_ids": []})
    assert r.json()["player_instance_ids"] == []
    assert await rows(engine, PlayerTarget) == []


async def test_a_refused_change_saves_nothing(client: httpx.AsyncClient, tmp_path: Path):
    one = await storage(client, folder(tmp_path, "one"), name="One")
    two = await storage(client, folder(tmp_path, "two"), name="Two")
    first = await library(client, one["id"], name="First")
    await library(client, two["id"], name="Second")
    url = f"{LIBRARIES}/{first['id']}"

    r = await client.patch(url, json={"name": "Second", "genre": "Changed"})
    assert r.status_code == 409 and r.json()["code"] == "library.name_taken"
    r = await client.patch(url, json={"path_layout": "{nope}.m4a", "genre": "Changed"})
    assert r.status_code == 422 and fields_of(r) == {"path_layout": "invalid"}
    r = await client.patch(url, json={"player_instance_ids": [one["id"]], "genre": "Changed"})
    assert r.status_code == 422 and r.json()["code"] == "library.player_unknown"
    # The storage location cannot change (LIB-5).
    r = await client.patch(url, json={"storage_instance_id": two["id"]})
    assert r.status_code == 422 and fields_of(r) == {"storage_instance_id": "extra_forbidden"}
    assert (await client.get(url)).json() == first


# ---------------------------------------------------------------- the layout preview


async def test_the_preview_renders_the_sample_performance(client: httpx.AsyncClient):
    r = await client.post(f"{LIBRARIES}/layout-preview", json={"path_layout": DEFAULT_LAYOUT})
    assert r.status_code == 200, r.text
    preview = r.json()
    folder_ = "Example Artist/2026-05-01 Live at Example Hall/Example Artist - Live at Example Hall"
    assert preview["audio"] == folder_ + ".m4a"
    assert (preview["cue"], preview["cover"]) == (folder_ + ".cue", folder_ + ".jpg")
    assert preview["sample"]["performer"] == "Example Artist"
    assert [f["name"] for f in preview["fields"]] == ["performer", "title", "date", "source_id"]
    assert preview["fields"][0]["absent"] == "Unknown Artist"


async def test_the_preview_takes_a_sample_and_keeps_it_inside_the_library(
    client: httpx.AsyncClient,
):
    r = await client.post(
        f"{LIBRARIES}/layout-preview",
        json={
            "path_layout": "{performer}/{date} {title}.m4a",
            "sample": {"performer": "../../outside", "title": "A/B: C?"},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["audio"] == "_.-..-outside/Undated A-B - C.m4a"


async def test_the_preview_refuses_a_layout_that_cannot_be_used(client: httpx.AsyncClient):
    r = await client.post(f"{LIBRARIES}/layout-preview", json={"path_layout": "{title}/.m4a"})
    assert r.status_code == 422
    assert r.json()["code"] == "library.layout_invalid"
    assert fields_of(r) == {"path_layout": "invalid"}


# ---------------------------------------------------------------- authorization


@pytest.mark.parametrize("role", [Role.VIEWER])
async def test_only_an_administrator_may(client: httpx.AsyncClient, role: str):
    for method, path, body in [
        ("GET", LIBRARIES, None),
        ("POST", LIBRARIES, {"name": "x", "storage_instance_id": 1}),
        ("GET", f"{LIBRARIES}/1", None),
        ("PATCH", f"{LIBRARIES}/1", {"name": "x"}),
        ("POST", f"{LIBRARIES}/layout-preview", {"path_layout": DEFAULT_LAYOUT}),
    ]:
        r = await client.request(method, path, json=body)
        assert r.status_code == 403, (method, path, r.text)
        assert r.json()["code"] == "auth.forbidden"

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The tracklist routes: a performance's list, and switching the active one (work package 5.2).

SET-1, SET-2, PD-6 and PIPE-4 through the API. The app is driven over ASGI
with ``httpx`` and a fake actor source, over the pipeline harness's library;
no worker runs, so a republish is seen as the jobs it queues. Tests run on
SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names one.
All data is synthetic.
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import CLOSING, PLUGINS, WARM_UP, World, clear, make_instances, make_world
from sqlalchemy import Table, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    AuditEntry,
    Job,
    JobStatus,
    Performance,
    Role,
    TracklistOrigin,
    User,
)
from boardtape.pipeline.core import PLAN, PUBLISH, RENDER, write_session
from boardtape.pipeline.tracklists import store_tracklists
from boardtape.plugins.instances import PluginInstances
from boardtape_sdk import EntryTime, SetlistCandidate, SetlistEntry, TrackRef

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-tracklist-admin"


class ActorSource:
    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'tracklists-api.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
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
        manager = make_instances(http, PLUGINS)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    return await make_world(engine, instances, tmp_path / "library", tmp_path / "work")


@pytest.fixture
async def admin(engine: AsyncEngine) -> Actor:
    users = cast(Table, User.__table__)
    async with engine.begin() as conn:
        await conn.execute(delete(users).where(users.c.username == USERNAME))
        user_id = (
            await conn.execute(
                insert(users).values(username=USERNAME, role=Role.ADMIN).returning(users.c.id)
            )
        ).scalar_one()
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=7)


@pytest.fixture
def actor(admin: Actor) -> Actor | None:
    return admin


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, actor: Actor | None):
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = world.engine
    app.state.actor_sources = (ActorSource(actor),)
    app.state.plugin_instances = world.instances
    app.state.job_backend = world.backend
    app.state.pipeline = world.pipeline
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


# ---------------------------------------------------------------- helpers


def synthetic(title: str, *, timed: bool = True) -> SetlistCandidate:
    return SetlistCandidate(
        provider="synthetic",
        entries=(
            SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title=title)),
            SetlistEntry(position=1, track=TrackRef(artist="Synthetic Two", title="Closer")),
        ),
        times=(EntryTime(position=0, start_ms=0), EntryTime(position=1, start_ms=4000))
        if timed
        else (),
    )


async def store(world: World, performance_id: int, title: str, origin: str, **kw: Any) -> int:
    async with write_session(world.engine) as db:
        stored = await store_tracklists(
            db,
            performance_id=performance_id,
            recording_id=None,
            candidates=[synthetic(title, **kw)],
            origin=origin,
        )
    return stored.tracklist_ids[0]


async def finished_chain(world: World, performance_id: int) -> None:
    """Plan, render and publish succeeded, as after a first publish: no worker runs here."""
    async with world.engine.begin() as conn:
        for kind in (PLAN, RENDER, PUBLISH):
            await conn.execute(
                insert(Job).values(
                    kind=kind,
                    status=JobStatus.SUCCEEDED,
                    library_id=world.library_id,
                    performance_id=performance_id,
                    payload={},
                    finished_at=dt.datetime.now(dt.UTC),
                )
            )


def tracklists_url(performance_id: int) -> str:
    return f"/api/v1/performances/{performance_id}/tracklists"


def activate_url(performance_id: int, tracklist_id: int) -> str:
    return f"{tracklists_url(performance_id)}/{tracklist_id}/activate"


async def queued(world: World, performance_id: int) -> list[str]:
    async with AsyncSession(world.engine) as db:
        rows = await db.scalars(
            select(Job.kind)
            .where(Job.performance_id == performance_id, Job.status == JobStatus.QUEUED)
            .order_by(Job.id)
        )
        return list(rows)


# ---------------------------------------------------------------- the list (SET-1)


async def test_the_list_shows_each_tracklist_the_active_one_first(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    chapters = await store(world, performance_id, "Chapters", TracklistOrigin.SOURCE_CHAPTERS)
    imported = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT, timed=False)
    description = await store(
        world, performance_id, "Description", TracklistOrigin.SOURCE_DESCRIPTION
    )

    r = await client.get(tracklists_url(performance_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["performance_id"] == performance_id
    assert body["tracklist_chosen"] is False
    listed = body["tracklists"]
    assert [t["id"] for t in listed] == [imported, description, chapters]
    first = listed[0]
    assert first["is_active"] is True and first["origin"] == "import"
    assert (first["provider"], first["row_count"], first["timed"]) == ("synthetic", 2, False)
    assert first["created_at"]
    assert [t["is_active"] for t in listed] == [True, False, False]


async def test_the_list_of_a_missing_performance_is_not_found(client: httpx.AsyncClient):
    r = await client.get(tracklists_url(987654))
    assert r.status_code == 404
    assert r.json()["code"] == "http.not_found"


async def test_a_performance_with_no_tracklist_lists_none(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(WARM_UP)
    r = await client.get(tracklists_url(performance_id))
    assert r.status_code == 200
    assert r.json()["tracklists"] == []


# ---------------------------------------------------------------- the switch (SET-2, PD-6)


async def test_switching_makes_the_operator_s_choice_active_and_republishes(
    world: World, client: httpx.AsyncClient, admin: Actor
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    chapters = await store(world, performance_id, "Chapters", TracklistOrigin.SOURCE_CHAPTERS)
    imported = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)

    r = await client.post(activate_url(performance_id, chapters))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tracklist_chosen"] is True
    assert [(t["id"], t["is_active"]) for t in body["tracklists"]] == [
        (chapters, True),
        (imported, False),
    ]
    assert body["republish"]["kind"] == PLAN
    assert body["republish"]["status"] == "queued"
    assert (await queued(world, performance_id))[-3:] == [PLAN, RENDER, PUBLISH]

    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
        entry = await db.scalar(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1))
    assert performance is not None and performance.tracklist_chosen
    assert entry is not None and entry.action == "tracklists.activate"
    assert entry.target_type == "tracklist" and entry.target_id == str(chapters)

    # A later import does not replace the operator's choice (PD-6).
    later = await store(world, performance_id, "Imported later", TracklistOrigin.IMPORT)
    listed = (await client.get(tracklists_url(performance_id))).json()["tracklists"]
    assert (listed[0]["id"], listed[0]["is_active"]) == (chapters, True)
    assert later in [t["id"] for t in listed]


async def test_switching_to_the_active_tracklist_records_the_choice_and_queues_nothing(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    imported = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    before = await queued(world, performance_id)

    for _ in range(2):  # idempotent
        r = await client.post(activate_url(performance_id, imported))
        assert r.status_code == 200, r.text
        assert r.json()["republish"] is None
        assert r.json()["tracklist_chosen"] is True
    assert await queued(world, performance_id) == before


async def test_switching_to_another_performance_s_tracklist_is_not_found(
    world: World, client: httpx.AsyncClient
):
    one, two = await world.add(CLOSING), await world.add(WARM_UP)
    theirs = await store(world, two, "Theirs", TracklistOrigin.IMPORT)
    r = await client.post(activate_url(one, theirs))
    assert r.status_code == 404
    assert r.json()["code"] == "http.not_found"
    r = await client.post(activate_url(987654, theirs))
    assert r.status_code == 404


@pytest.mark.parametrize("actor", [None])
async def test_the_routes_need_a_signed_in_actor(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(CLOSING)
    tracklist = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    assert (await client.get(tracklists_url(performance_id))).status_code == 401
    assert (await client.post(activate_url(performance_id, tracklist))).status_code == 401


@pytest.fixture
def viewer() -> Actor:
    return Actor(user_id=999999, role=Role.VIEWER, via=Via.SESSION, credential_id=8)


async def test_the_switch_is_forbidden_to_a_non_administrator(
    world: World, app: FastAPI, viewer: Actor
):
    performance_id = await world.add(CLOSING)
    tracklist = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    app.state.actor_sources = (ActorSource(viewer),)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.post(activate_url(performance_id, tracklist))).status_code == 403
        assert (await client.get(tracklists_url(performance_id))).status_code == 403

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The performer a performance is credited with: the operator's, the tracklist's, the source's.

PRD-0001 PUB-5, revision 15 (issue #261, decided on #260): until the operator
edits it, a performance's performer is the active tracklist's performer when
it names one, otherwise the source's. One test for each of the decision's five
points, and one that a published file's tags, CUE sheet and path carry the
tracklist's performer. Tracklists come through the import job and the
built-in importers, from synthetic 1001tracklists exports and CUE sheets.
The tests marked ``ffmpeg`` publish; the others run no worker and look at the
rows and the jobs queued. Tests run on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from mutagen.mp4 import MP4
from pipeline_harness import (
    CLOSING,
    PLUGINS,
    WARM_UP,
    World,
    clear,
    library_files,
    make_instances,
    make_worker,
    make_world,
    wait_for,
    wait_for_job,
)
from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.setlist_1001tl import TracklistImporter
from boardtape.builtin.setlist_manual import ManualImporter
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    Publication,
    PublicationFile,
    Recording,
    Role,
    Tracklist,
    TracklistOrigin,
    User,
)
from boardtape.pipeline.core import PLAN, PUBLISH, RENDER, write_session
from boardtape.pipeline.ingest import apply_metadata
from boardtape.pipeline.layout import PathTaken, fold_key
from boardtape.pipeline.notify import NOTIFY
from boardtape.pipeline.plan import run_plan
from boardtape.pipeline.tracklists import ImportRequest, import_spec, run_import
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk import ImportPayload, PublishedEvent, SourceMetadata
from boardtape_sdk.testing import FakeJobContext

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-performer-admin"

#: The fake source's channel: the source's performer of every recording.
CHANNEL = "Synthetic Channel"
#: A back-to-back set, as a tracklist names it.
B2B = "DJ A b2b DJ B"

ffmpeg = pytest.mark.ffmpeg


class ActorSource:
    def __init__(self, actor: Actor) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'performer.db'}"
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
    plugins = [
        *PLUGINS,
        LoadedPlugin(
            "boardtape.setlists", "1001tracklists", TracklistImporter, "boardtape", first_party=True
        ),
        LoadedPlugin("boardtape.setlists", "manual", ManualImporter, "boardtape", first_party=True),
    ]
    async with httpx.AsyncClient() as http:
        manager = make_instances(http, plugins)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    # The default layout: the performer names a folder and the file.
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
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=9)


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, admin: Actor) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = world.engine
    app.state.actor_sources = (ActorSource(admin),)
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


def export(dj: str | None, *, title: str = "Synthetic Set") -> ImportPayload:
    """A synthetic 1001tracklists export (``boardtape.tracklist/1``) whose ``dj`` is ``dj``."""
    doc = {
        "schema": "boardtape.tracklist/1",
        "media": [],
        "source_url": "https://setlists.example.invalid/synthetic",
        "set_title": title,
        "dj": dj,
        "extracted_at": "2026-01-01T00:00:00.000Z",
        "tracks": [
            {"row": 0, "number": "01", "is_with": False, "artist": "Synthetic One",
             "title": "First Tune", "label": None, "timestamp": "0:00"},
            {"row": 1, "number": "02", "is_with": False, "artist": "Synthetic Two",
             "title": "Second Tune", "label": None, "timestamp": "0:04"},
        ],
    }  # fmt: skip
    return ImportPayload(
        filename="synthetic.json", media_type="application/json", content=json.dumps(doc).encode()
    )


def cue_sheet(performer: str) -> ImportPayload:
    """A synthetic CUE sheet whose disc ``PERFORMER`` is ``performer``."""
    sheet = (
        f'PERFORMER "{performer}"\n'
        'TITLE "Synthetic Cue Set"\n'
        'FILE "synthetic.m4a" WAVE\n'
        "  TRACK 01 AUDIO\n"
        '    PERFORMER "Synthetic One"\n'
        '    TITLE "First Tune"\n'
        "    INDEX 01 00:00:00\n"
        "  TRACK 02 AUDIO\n"
        '    PERFORMER "Synthetic Two"\n'
        '    TITLE "Second Tune"\n'
        "    INDEX 01 00:04:00\n"
    )
    return ImportPayload(
        filename="synthetic.cue", media_type="application/x-cue", content=sheet.encode()
    )


async def import_now(world: World, performance_id: int, payload: ImportPayload) -> dict[str, Any]:
    """Queue an import for the performance, and run its handler here, as the worker would."""
    request = ImportRequest(payload=payload, performance_id=performance_id)
    enqueued = await world.backend.enqueue(import_spec(request, library_id=world.library_id))
    job = enqueued.job
    workdir = world.work_dir / f"job-{job.id}"
    workdir.mkdir(parents=True, exist_ok=True)
    return await run_import(world.pipeline.services, job, FakeJobContext(workdir=workdir))


async def import_and_wait(world: World, performance_id: int, payload: ImportPayload) -> None:
    """Queue an import for the performance; a running worker runs it and what it queues."""
    request = ImportRequest(payload=payload, performance_id=performance_id)
    enqueued = await world.backend.enqueue(import_spec(request, library_id=world.library_id))
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)
    while True:
        async with AsyncSession(world.engine) as db:
            job = await db.get(Job, enqueued.job.id)
        assert job is not None
        if job.finished_at is not None:
            assert job.status == JobStatus.SUCCEEDED, job.error
            return
        assert dt.datetime.now(dt.UTC) < deadline, "the import has not finished"
        await asyncio.sleep(0.05)


async def fetched(world: World, performance_id: int, uploader: str) -> None:
    """A fetch of the source's metadata, stored as the ingest and the download store it."""
    async with write_session(world.engine) as db:
        performance = await db.get(Performance, performance_id)
        recording = await db.scalar(
            select(Recording).where(Recording.performance_id == performance_id)
        )
        assert performance is not None and recording is not None
        metadata = SourceMetadata(id=recording.external_id, title="Synthetic", uploader=uploader)
        apply_metadata(performance, recording, metadata)


async def published_once(world: World, performance_id: int) -> None:
    """Plan, render and publish succeeded, as after a first publish: no worker runs here.

    The working copy that publish was made from is in place, too.
    """
    await world.keep_working_copy(performance_id)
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


async def performance(world: World, performance_id: int) -> Performance:
    async with AsyncSession(world.engine) as db:
        found = await db.get(Performance, performance_id)
    assert found is not None
    return found


async def performer(world: World, performance_id: int) -> str | None:
    return (await performance(world, performance_id)).performer


async def tracklist_ids(world: World, performance_id: int) -> list[int]:
    async with AsyncSession(world.engine) as db:
        rows = await db.scalars(
            select(Tracklist.id)
            .where(Tracklist.performance_id == performance_id)
            .order_by(Tracklist.id)
        )
        return list(rows)


async def plans(world: World, performance_id: int) -> int:
    async with AsyncSession(world.engine) as db:
        rows = await db.scalars(
            select(Job.id).where(Job.performance_id == performance_id, Job.kind == PLAN)
        )
        return len(rows.all())


async def keys_of(world: World, performance_id: int) -> dict[str, str]:
    async with AsyncSession(world.engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
    return {row.rendition: row.key for row in rows}


async def edit(client: httpx.AsyncClient, performance_id: int, **fields: Any) -> dict[str, Any]:
    r = await client.patch(f"/api/v1/performances/{performance_id}", json=fields)
    assert r.status_code == 200, r.text
    return r.json()


async def activate(
    client: httpx.AsyncClient, performance_id: int, tracklist_id: int
) -> dict[str, Any]:
    r = await client.post(
        f"/api/v1/performances/{performance_id}/tracklists/{tracklist_id}/activate"
    )
    assert r.status_code == 200, r.text
    return r.json()


async def settled(world: World, performance_id: int) -> None:
    """Every job of the performance has finished, and it is published again."""
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)


# ---------------------------------------------------------------- 1. the text as it is


@pytest.mark.parametrize(
    "credited", [B2B, "DJ A & DJ B", "DJ A, DJ B x DJ C", "dj a B2B dj b (Live)"]
)
async def test_the_tracklist_s_performer_text_is_used_exactly_as_it_is(world: World, credited: str):
    """Point 1: no splitting, joining or recasing of several names."""
    performance_id = await world.add(CLOSING)
    await fetched(world, performance_id, CHANNEL)
    assert await performer(world, performance_id) == CHANNEL

    await import_now(world, performance_id, export(credited))

    stored = await performance(world, performance_id)
    assert stored.performer == credited
    assert stored.source_performer == CHANNEL and stored.performer_edited is False


async def test_a_cue_sheet_s_performer_is_credited_too(world: World):
    performance_id = await world.add(CLOSING)
    await fetched(world, performance_id, CHANNEL)
    await import_now(world, performance_id, cue_sheet(B2B))
    assert await performer(world, performance_id) == B2B


# ---------------------------------------------------------------- 2. republished and moved


@ffmpeg
async def test_a_changed_performer_republishes_and_moves_the_files_telling_players(world: World):
    """Point 2, and *done when*: the published file's tags, CUE sheet and path carry it."""
    player_id = await world.add_player()
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = await keys_of(world, performance_id)
        assert before["audio"].startswith(f"{CHANNEL}/")
        plans_before = await plans(world, performance_id)

        await import_and_wait(world, performance_id, export(B2B))
        await settled(world, performance_id)
        await wait_for_job(world.engine, NOTIFY, JobStatus.SUCCEEDED, count=None)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    assert await plans(world, performance_id) == plans_before + 1  # one republish
    after = await keys_of(world, performance_id)
    title = "Synthetic Artist - Closing Set"
    assert after["audio"] == f"{B2B}/2026-03-03 {title}/{B2B} - {title}.m4a"
    files = library_files(world.root)
    assert set(after.values()) <= set(files)
    assert not any(key in files for key in before.values())  # moved, not copied

    tags = MP4(world.root / after["audio"]).tags
    assert tags is not None
    assert tags["\xa9ART"] == [B2B] and tags["aART"] == [B2B]
    sheet = (world.root / after["cue"]).read_text("utf-8")
    assert f'PERFORMER "{B2B}"' in sheet.splitlines()  # the disc's, not a track's

    player = await world.player(player_id)
    moved = [c for batch in player.batches for c in batch if c.event == PublishedEvent.MOVED]
    assert moved, "the players were not told the files moved"
    assert moved[-1].paths["audio"] == after["audio"]
    assert moved[-1].previous_paths["audio"] == before["audio"]


@ffmpeg
async def test_an_existing_performance_takes_the_tracklist_s_performer_at_its_next_republish(
    world: World, client: httpx.AsyncClient
):
    """Point 2: nothing republishes everything on upgrade; a republish brings each up to date."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        # As an upgrade leaves it: an active tracklist naming a DJ, credited to the source.
        async with AsyncSession(world.engine) as db:
            db.add(
                Tracklist(
                    library_id=world.library_id, performance_id=performance_id,
                    provider="synthetic", origin=TracklistOrigin.IMPORT, is_active=True,
                    row_count=0, timed=False,
                    candidate={"provider": "synthetic", "performer": B2B, "entries": [],
                               "times": []},
                )
            )  # fmt: skip
            await db.commit()
        assert await performer(world, performance_id) == CHANNEL
        plans_before = await plans(world, performance_id)

        r = await client.post(f"/api/v1/performances/{performance_id}/republish")
        assert r.status_code == 202, r.text
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    assert await plans(world, performance_id) == plans_before + 1
    assert await performer(world, performance_id) == B2B
    assert (await keys_of(world, performance_id))["audio"].startswith(f"{B2B}/")


# ---------------------------------------------------------------- 3. a later fetch


async def test_a_later_fetch_never_overwrites_the_tracklist_s_or_the_operator_s_performer(
    world: World, client: httpx.AsyncClient
):
    """Point 3: the ingest's and the download's fetches fill only an empty performer."""
    performance_id = await world.add(CLOSING)
    await import_now(world, performance_id, export(B2B))  # before the source is fetched (PD-5)
    assert await performer(world, performance_id) == B2B

    await fetched(world, performance_id, CHANNEL)
    await fetched(world, performance_id, "Synthetic Renamed Channel")
    stored = await performance(world, performance_id)
    assert stored.performer == B2B
    assert stored.source_performer == CHANNEL  # the first fetch's, kept for a fallback

    await edit(client, performance_id, performer="Synthetic Operator Name")
    await fetched(world, performance_id, "Synthetic Third Channel")
    assert await performer(world, performance_id) == "Synthetic Operator Name"


@ffmpeg
async def test_a_tracklist_before_its_recording_keeps_its_performer_through_the_chain(
    world: World,
):
    """Point 3, through the real ingest and download: both fetch the source's metadata."""
    worker = make_worker(world)
    performance_id = await world.add(CLOSING)  # its ingest is queued, not run
    await import_now(world, performance_id, export(B2B))
    await worker.start()
    try:
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    stored = await performance(world, performance_id)
    assert (stored.performer, stored.source_performer) == (B2B, CHANNEL)
    assert (await keys_of(world, performance_id))["audio"].startswith(f"{B2B}/")


# ---------------------------------------------------------------- 4. clearing the field


async def test_clearing_the_performer_falls_back_to_the_tracklist_s_then_the_source_s(
    world: World, client: httpx.AsyncClient
):
    """Point 4: 5.8's edit form, with the performer left empty."""
    performance_id = await world.add(CLOSING)
    await published_once(world, performance_id)
    await fetched(world, performance_id, CHANNEL)
    await import_now(world, performance_id, export(B2B))
    await edit(client, performance_id, performer="Synthetic Operator Name")
    stored = await performance(world, performance_id)
    assert (stored.performer, stored.performer_edited) == ("Synthetic Operator Name", True)

    body = await edit(client, performance_id, performer=None)
    assert body["changed"] is True and body["republish"] is not None
    stored = await performance(world, performance_id)
    assert (stored.performer, stored.performer_edited) == (B2B, False)

    # With an active tracklist that names nobody, the source's.
    await import_now(world, performance_id, export(None, title="Synthetic Unnamed Set"))
    assert await performer(world, performance_id) == CHANNEL
    await edit(client, performance_id, performer="Synthetic Operator Name")
    body = await edit(client, performance_id, performer="  ")
    assert body["changed"] is True
    stored = await performance(world, performance_id)
    assert (stored.performer, stored.performer_edited) == (CHANNEL, False)


# ---------------------------------------------------------------- 5. changing the tracklist


async def test_changing_the_active_tracklist_updates_the_performer_unless_the_operator_set_it(
    world: World, client: httpx.AsyncClient
):
    """Point 5, by an import that becomes active and by the operator's choice."""
    performance_id = await world.add(CLOSING)
    await published_once(world, performance_id)
    await fetched(world, performance_id, CHANNEL)
    await import_now(world, performance_id, export("Synthetic DJ One", title="Synthetic One"))
    await import_now(world, performance_id, export("Synthetic DJ Two", title="Synthetic Two"))
    first, second = await tracklist_ids(world, performance_id)
    assert await performer(world, performance_id) == "Synthetic DJ Two"  # the newest import

    body = await activate(client, performance_id, first)
    assert body["republish"] is not None
    assert await performer(world, performance_id) == "Synthetic DJ One"

    # Saving the form with the performer as it is does not make it the operator's.
    await edit(client, performance_id, title="Synthetic Renamed", performer="Synthetic DJ One")
    assert (await performance(world, performance_id)).performer_edited is False
    await activate(client, performance_id, second)
    assert await performer(world, performance_id) == "Synthetic DJ Two"

    # Once the operator has set it, no change of tracklist touches it.
    await edit(client, performance_id, performer="Synthetic Operator Name")
    body = await activate(client, performance_id, first)
    assert body["republish"] is not None  # the chapters changed
    assert await performer(world, performance_id) == "Synthetic Operator Name"
    await import_now(world, performance_id, export("Synthetic DJ Three", title="Synthetic Three"))
    assert await performer(world, performance_id) == "Synthetic Operator Name"


# ---------------------------------------------------------------- a collision


async def test_a_tracklist_s_performer_that_collides_names_both_and_the_edit_form(world: World):
    """Accepted on PR #273: the plan refuses the path (PUB-7), naming both performances,
    and its hint says to change the title, performer or date with the edit form."""
    mine, theirs = await world.add(CLOSING), await world.add(WARM_UP)
    key = f"{B2B}/{B2B}.m4a"
    async with AsyncSession(world.engine) as db:
        await db.execute(
            update(Library)
            .where(Library.id == world.library_id)
            .values(path_layout="{performer}/{performer}.m4a")
        )
        await db.execute(
            update(Recording).where(Recording.performance_id == mine).values(duration_ms=9000)
        )
        await db.execute(update(Performance).where(Performance.id == theirs).values(performer=B2B))
        publication = Publication(library_id=world.library_id, performance_id=theirs)
        db.add(publication)
        await db.flush()
        db.add(
            PublicationFile(
                library_id=world.library_id, publication_id=publication.id, rendition="audio",
                key=key, key_folded=fold_key(key), content_hash="sha256:" + "0" * 64, size=1,
            )
        )  # fmt: skip
        await db.commit()
    await published_once(world, mine)
    result = await import_now(world, mine, export(B2B))
    assert await performer(world, mine) == B2B
    plan = await world.backend.get(result["republish_job_id"])
    assert plan is not None and plan.kind == PLAN

    with pytest.raises(PathTaken) as refused:
        await run_plan(
            world.pipeline.services, plan, FakeJobContext(workdir=world.work_dir / "plan")
        )
    error = refused.value
    assert error.code == "publish.path_taken"
    assert f"performance {mine}" in error.message.lower()
    assert f"performance {theirs}" in error.message.lower()
    assert error.hint is not None
    assert "title, performer or date of one of them" in error.hint
    assert "Edit the details" in error.hint

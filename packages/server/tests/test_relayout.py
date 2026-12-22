# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Moving a library's files after a layout change (work package 6.8): PUB-12.

End to end through the route, the real worker and pipeline, the local storage
driver in a temporary folder, and the SDK's fake player (``LogPlayer``) as the
library's player target. Changing the layout alone moves nothing; the
explicit action moves each publication's files to the paths the layout now
gives and tells the players the old and the new paths. A file someone changed
outside Boardtape, and a new path that holds someone else's file, are left
alone (REC-4); a path another performance takes is refused (PUB-7).

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. They publish, so they need ffmpeg and ffprobe. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import (
    CLOSING,
    OPENING,
    WARM_UP,
    LogPlayer,
    World,
    clear,
    empty_folders,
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
from boardtape.builtin.storage_local import LocalStorage
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    AuditEntry,
    Delivery,
    DeliveryStatus,
    FileStatus,
    Job,
    JobLog,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PlayerTarget,
    Publication,
    PublicationFile,
    Role,
    Tracklist,
    TracklistOrigin,
    User,
)
from boardtape.jobs.context import WorkerJobContext
from boardtape.pipeline.core import PLAN, PUBLISH, RENDER, enqueue_chain
from boardtape.pipeline.layout import DEFAULT_LAYOUT
from boardtape.pipeline.notify import NOTIFY
from boardtape.pipeline.relayout import RELAYOUT, relayout_key
from boardtape.plugins.instances import PluginInstances
from boardtape_sdk import (
    EntryTime,
    PluginError,
    PublishedEvent,
    SetlistCandidate,
    SetlistEntry,
    TrackRef,
)

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-relayout-admin"
LIBRARIES = "/api/v1/libraries"

#: A layout that changes the folders and keeps the file name, so a CUE sheet stays right.
BY_PERFORMER = "{performer}/{title}/{performer} - {title}.m4a"


class ActorSource:
    def __init__(self, actor: Actor) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'relayout.db'}"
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
        manager = make_instances(http)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    return await make_world(engine, instances, tmp_path / "library", tmp_path / "work")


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
    return Actor(user_id=user_id, role=role, via=Via.SESSION, credential_id=8)


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, actor: Actor) -> FastAPI:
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


async def run_all(world: World, kind: str, *statuses: str, count: int = 1) -> list[Job]:
    """Run every job, until there are ``count`` jobs of ``kind`` in ``statuses``."""
    worker = make_worker(world)
    await worker.start()
    try:
        return await wait_for_job(world.engine, kind, *statuses, count=count)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def tell_players(world: World) -> None:
    """Run every job, until the players are told of every change, in however many batches."""
    worker = make_worker(world)
    await worker.start()
    try:
        await told(world.engine)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def publish(world: World, *items: str) -> list[int]:
    """Publish ``items``, and tell the players, so that what follows starts afresh."""
    worker = make_worker(world)
    await worker.start()
    try:
        ids = [await world.add(item) for item in items]
        for performance_id in ids:
            await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
        async with AsyncSession(world.engine) as db:
            players = (await db.scalars(select(PlayerTarget.id))).all()
        if players:
            await told(world.engine)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    return ids


async def told(engine: AsyncEngine) -> None:
    """Wait until every change is delivered and no notify job is left to run.

    How many notify jobs that takes depends on timing: a change recorded while
    a notify job is queued joins it, one recorded after it has started gets a
    job of its own. Tests count the notify jobs that follow from here.
    """
    while True:
        await wait_for_job(engine, NOTIFY, JobStatus.SUCCEEDED, count=None)
        async with AsyncSession(engine) as db:
            pending = await db.scalar(
                select(Delivery.id).where(Delivery.status == DeliveryStatus.PENDING).limit(1)
            )
            jobs = (await db.scalars(select(Job.status).where(Job.kind == NOTIFY))).all()
        if pending is None and all(status == JobStatus.SUCCEEDED for status in jobs):
            return
        await asyncio.sleep(0.05)


async def notify_jobs(engine: AsyncEngine) -> int:
    async with AsyncSession(engine) as db:
        return len((await db.scalars(select(Job.id).where(Job.kind == NOTIFY))).all())


async def keys_of(engine: AsyncEngine, performance_id: int) -> dict[str, str]:
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
    return {row.rendition: row.key for row in rows}


async def set_layout(client: httpx.AsyncClient, world: World, layout: str) -> None:
    r = await client.patch(f"{LIBRARIES}/{world.library_id}", json={"path_layout": layout})
    assert r.status_code == 200, r.text


async def relayout(client: httpx.AsyncClient, world: World) -> dict[str, Any]:
    r = await client.post(f"{LIBRARIES}/{world.library_id}/relayout")
    assert r.status_code == 202, r.text
    return r.json()


async def warnings_of(engine: AsyncEngine, job_id: int) -> list[str]:
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(JobLog).where(JobLog.job_id == job_id, JobLog.level == "warning")
            )
        ).all()
    return [row.message for row in rows]


def candidate() -> dict[str, Any]:
    """A synthetic tracklist with two timed rows: it gives a CUE sheet."""
    entries = (
        SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title="First Tune")),
        SetlistEntry(position=1, track=TrackRef(artist="Synthetic Two", title="Second Tune")),
    )
    times = (EntryTime(position=0, start_ms=0), EntryTime(position=1, start_ms=4000))
    return SetlistCandidate(
        provider="synthetic",
        source_url="https://setlists.example.invalid/synthetic",
        entries=entries,
        times=times,
    ).model_dump(mode="json")


def result_of(job: Job) -> dict[str, Any]:
    assert job.result is not None
    return job.result


async def moved_changes(player: LogPlayer) -> list[Any]:
    return [c for batch in player.batches for c in batch if c.event == PublishedEvent.MOVED]


# ---------------------------------------------------------------- PUB-12


@pytest.mark.ffmpeg
async def test_changing_the_layout_alone_moves_nothing(client: httpx.AsyncClient, world: World):
    await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    before_files = library_files(world.root)
    before_keys = await keys_of(world.engine, performance_id)
    async with AsyncSession(world.engine) as db:
        deliveries = len((await db.scalars(select(Delivery))).all())

    await set_layout(client, world, BY_PERFORMER)

    assert library_files(world.root) == before_files
    assert await keys_of(world.engine, performance_id) == before_keys
    async with AsyncSession(world.engine) as db:
        assert len((await db.scalars(select(Delivery))).all()) == deliveries
        assert not (await db.scalars(select(Job).where(Job.kind == RELAYOUT))).all()


@pytest.mark.ffmpeg
async def test_the_move_tells_players_the_old_and_the_new_paths(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, actor: Actor
):
    player_id = await world.add_player()
    ids = await publish(world, WARM_UP, OPENING)
    before = {pid: await keys_of(engine, pid) for pid in ids}
    hashes = library_files(world.root)
    await set_layout(client, world, BY_PERFORMER)

    job = await relayout(client, world)
    assert (job["kind"], job["status"], job["library_id"]) == (
        RELAYOUT,
        "queued",
        world.library_id,
    )
    again = await relayout(client, world)  # asking again while it waits: the same job
    assert again["id"] == job["id"]

    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)
    assert done.dedupe_key == relayout_key(world.library_id)
    assert done.result == {"counts": {"moved": 2}, "left": []}
    await tell_players(world)  # two moves: one notify job, or two when the second is slow

    files = library_files(world.root)
    for pid in ids:
        after = await keys_of(engine, pid)
        assert after["audio"].split("/")[1] != before[pid]["audio"].split("/")[1]
        assert after.keys() == before[pid].keys()
        for rendition, key in after.items():
            assert files[key] == hashes[before[pid][rendition]]  # the same file, moved
            assert before[pid][rendition] not in files
    assert len(files) == len(hashes)
    assert empty_folders(world.root) == []  # the old folders are gone (issue 258)

    changes = await moved_changes(await world.player(player_id))
    assert len(changes) == 2
    for change in changes:
        async with AsyncSession(engine) as db:
            publication = await db.get(Publication, int(change.publication_id))
            assert publication is not None
        assert change.paths == await keys_of(engine, publication.performance_id)
        assert change.previous_paths == before[publication.performance_id]
        assert change.storage_id == str(world.storage_instance_id)

    async with AsyncSession(engine) as db:
        entries = (
            await db.scalars(select(AuditEntry).where(AuditEntry.action == "libraries.relayout"))
        ).all()
    assert [(e.library_id, e.actor_user_id) for e in entries] == [
        (world.library_id, actor.user_id)
    ] * 2

    # Nothing left to move: a second run moves nothing and tells no one.
    await relayout(client, world)
    (_, second) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED, count=2)
    assert second.result == {"counts": {"unchanged": 2}, "left": []}
    assert library_files(world.root) == files


# ---------------------------------------------------------------- REC-4


@pytest.mark.ffmpeg
async def test_a_file_changed_outside_boardtape_is_left_alone(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    player_id = await world.add_player()
    changed_id, moved_id = await publish(world, WARM_UP, OPENING)
    changed_keys = await keys_of(engine, changed_id)
    notified = await notify_jobs(engine)
    (world.root / changed_keys["cover"]).write_bytes(b"a cover someone else made")
    await set_layout(client, world, BY_PERFORMER)

    job = await relayout(client, world)
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)

    assert result_of(done)["counts"] == {"changed_outside": 1, "moved": 1}
    assert result_of(done)["left"] == [
        {
            "publication_id": result_of(done)["left"][0]["publication_id"],
            "performance_id": changed_id,
            "reason": "changed_outside",
        }
    ]
    assert await keys_of(engine, changed_id) == changed_keys
    files = library_files(world.root)
    assert all(key in files for key in changed_keys.values())
    assert (world.root / changed_keys["cover"]).read_bytes() == b"a cover someone else made"
    (warning,) = await warnings_of(engine, job["id"])
    assert "changed or removed outside Boardtape" in warning

    await run_all(world, NOTIFY, JobStatus.SUCCEEDED, count=notified + 1)
    changes = await moved_changes(await world.player(player_id))
    assert [c.paths for c in changes] == [await keys_of(engine, moved_id)]


@pytest.mark.ffmpeg
async def test_a_folder_that_holds_someone_else_s_file_stays_after_the_move(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """REC-4, issue 258: the move removes the folders it leaves empty, and only those."""
    kept_id, emptied_id = await publish(world, WARM_UP, OPENING)
    kept_folder = (world.root / (await keys_of(engine, kept_id))["audio"]).parent
    emptied_folder = (world.root / (await keys_of(engine, emptied_id))["audio"]).parent
    notes = kept_folder / ".synthetic-notes"
    notes.write_bytes(b"someone else's")
    await set_layout(client, world, BY_PERFORMER)

    await relayout(client, world)
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)

    assert result_of(done)["counts"] == {"moved": 2}
    assert notes.read_bytes() == b"someone else's"
    assert sorted(p.name for p in kept_folder.iterdir()) == [".synthetic-notes"]
    assert not emptied_folder.exists()
    assert empty_folders(world.root) == []
    assert (world.root / ".boardtape-library").is_file()  # the root stays


@pytest.mark.ffmpeg
async def test_a_new_path_holding_someone_elses_file_is_left_alone(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    before = await keys_of(engine, performance_id)
    await set_layout(client, world, BY_PERFORMER)
    # Someone else's file where the cover would go.
    async with AsyncSession(engine) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None
        performer, title = performance.performer, performance.title
    new_cover = f"{performer}/{title}/{performer} - {title}.jpg"
    (world.root / new_cover).parent.mkdir(parents=True, exist_ok=True)
    (world.root / new_cover).write_bytes(b"not Boardtape's")

    job = await relayout(client, world)
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)
    assert result_of(done)["counts"] == {"destination_taken": 1}
    assert await keys_of(engine, performance_id) == before
    assert (world.root / new_cover).read_bytes() == b"not Boardtape's"
    assert all((world.root / key).exists() for key in before.values())
    (warning,) = await warnings_of(engine, job["id"])
    assert "did not publish" in warning


# ---------------------------------------------------------------- PUB-7


@pytest.mark.ffmpeg
async def test_two_publications_the_layout_gives_one_path_are_refused(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    ids = await publish(world, WARM_UP, OPENING)
    before = {pid: await keys_of(engine, pid) for pid in ids}
    await set_layout(client, world, "{performer}/{performer}.m4a")  # one path for both
    # The job takes publications in order of id. The two chains ran at once, so
    # either may have published first: the second publication is the one refused.
    async with AsyncSession(engine) as db:
        first, second = (
            await db.scalars(
                select(Publication.performance_id)
                .where(Publication.performance_id.in_(ids))
                .order_by(Publication.id)
            )
        ).all()

    job = await relayout(client, world)
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)
    assert result_of(done)["counts"] == {"moved": 1, "path_taken": 1}
    (left,) = result_of(done)["left"]
    assert left["reason"] == "path_taken" and left["performance_id"] == second
    assert await keys_of(engine, second) == before[second]
    assert all((world.root / key).exists() for key in before[second].values())
    moved = await keys_of(engine, first)
    assert moved != before[first] and all((world.root / key).exists() for key in moved.values())
    (warning,) = await warnings_of(engine, job["id"])
    assert "Another performance already publishes" in warning


# ---------------------------------------------------------------- restarts


@pytest.mark.ffmpeg
async def test_a_move_cut_short_is_finished_when_the_job_runs_again(
    client: httpx.AsyncClient,
    world: World,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    before = await keys_of(engine, performance_id)
    hashes = library_files(world.root)
    await set_layout(client, world, BY_PERFORMER)

    real_move = LocalStorage.move
    calls = 0

    async def move_then_fail(self: LocalStorage, src_key: str, dst_key: str):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise PluginError("local.synthetic", "The library is not reachable.")
        return await real_move(self, src_key, dst_key)

    monkeypatch.setattr(LocalStorage, "move", move_then_fail)
    job = await relayout(client, world)
    (failed,) = await run_all(world, RELAYOUT, JobStatus.FAILED)

    # The new keys are claimed and one file is moved; the rest is in the job's payload.
    after = await keys_of(engine, performance_id)
    assert after != before
    assert len(failed.payload["pending"]) == 1  # this publication's moves, not yet done
    monkeypatch.setattr(LocalStorage, "move", real_move)

    r = await client.post(f"/api/v1/jobs/{job['id']}/retry")
    assert r.status_code == 200, r.text
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)
    assert done.payload["pending"] == {}
    files = library_files(world.root)
    for rendition, key in after.items():
        assert files[key] == hashes[before[rendition]]
        assert before[rendition] not in files

    await run_all(world, NOTIFY, JobStatus.SUCCEEDED, count=2)
    (change,) = await moved_changes(await world.player(player_id))
    assert (change.paths, change.previous_paths) == (after, before)


@pytest.mark.ffmpeg
async def test_a_cancel_waits_for_the_publication_being_moved(
    client: httpx.AsyncClient,
    world: World,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
):
    """The worker cancels a stopping job on every tick; none of them stops the move part way."""
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    before = await keys_of(engine, performance_id)
    hashes = library_files(world.root)
    notified = await notify_jobs(engine)
    await set_layout(client, world, BY_PERFORMER)

    real_move, request_cancel = LocalStorage.move, WorkerJobContext.request_cancel
    moving, cancelled_twice = asyncio.Event(), asyncio.Event()
    cancels: list[WorkerJobContext] = []

    async def slow_move(self: LocalStorage, src_key: str, dst_key: str):
        moving.set()
        await asyncio.wait_for(cancelled_twice.wait(), 30)
        return await real_move(self, src_key, dst_key)

    def counted(self: WorkerJobContext) -> None:
        request_cancel(self)
        cancels.append(self)
        if len(cancels) == 2:
            cancelled_twice.set()

    monkeypatch.setattr(LocalStorage, "move", slow_move)
    monkeypatch.setattr(WorkerJobContext, "request_cancel", counted)
    job = await relayout(client, world)
    worker = make_worker(world, heartbeat_every=dt.timedelta(milliseconds=100))
    await worker.start()
    try:
        await asyncio.wait_for(moving.wait(), 30)
        await world.backend.cancel(job["id"])
        (cancelled,) = await wait_for_job(engine, RELAYOUT, JobStatus.CANCELLED)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    # Every file is at the key its row claims, and nothing is left to move.
    after = await keys_of(engine, performance_id)
    assert after != before
    assert library_files(world.root) == {
        after[rendition]: hashes[key] for rendition, key in before.items()
    }
    assert cancelled.payload["pending"] == {}

    await run_all(world, NOTIFY, JobStatus.SUCCEEDED, count=notified + 1)
    (change,) = await moved_changes(await world.player(player_id))
    assert (change.paths, change.previous_paths) == (after, before)


# ---------------------------------------------------------------- republished instead


@pytest.mark.ffmpeg
async def test_a_renamed_audio_file_with_a_cue_sheet_is_republished(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, CLOSING)
    async with AsyncSession(engine) as db:
        db.add(
            Tracklist(
                library_id=world.library_id, performance_id=performance_id,
                provider="synthetic", origin=TracklistOrigin.IMPORT, is_active=True,
                row_count=2, timed=True, candidate=candidate(),
            )
        )  # fmt: skip
        await db.commit()
    worker = make_worker(world)
    await worker.start()
    try:
        await enqueue_chain(
            world.backend, performance_id=performance_id, library_id=world.library_id,
            kinds=(PLAN, RENDER, PUBLISH), after=None, created_by=None,
        )  # fmt: skip
        await wait_for(engine, performance_id, PerformanceState.PUBLISHED)
        await wait_for_job(engine, NOTIFY, JobStatus.SUCCEEDED, count=None)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    before = await keys_of(engine, performance_id)
    assert "cue" in before
    await set_layout(client, world, "{performer}/{title}.m4a")

    await relayout(client, world)
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)
    assert result_of(done)["counts"] == {"republished": 1}
    worker = make_worker(world)
    await worker.start()
    try:
        await wait_for(engine, performance_id, PerformanceState.PUBLISHED)
        await wait_for_job(engine, NOTIFY, JobStatus.SUCCEEDED, count=None)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = await keys_of(engine, performance_id)
    assert after["audio"].count("/") == 1
    sheet = (world.root / after["cue"]).read_text("utf-8")
    assert f'FILE "{after["audio"].rsplit("/", 1)[1]}"' in sheet
    files = library_files(world.root)
    assert not any(key in files for key in before.values())
    changes = await moved_changes(await world.player(player_id))
    assert changes and changes[-1].paths == after
    assert changes[-1].previous_paths["audio"] == before["audio"]


# ---------------------------------------------------------------- the route


async def test_an_unknown_library_cannot_be_relaid_out(client: httpx.AsyncClient):
    r = await client.post(f"{LIBRARIES}/999999/relayout")
    assert r.status_code == 404, r.text


@pytest.mark.parametrize("role", [Role.VIEWER])
async def test_only_an_administrator_may_move_files(client: httpx.AsyncClient, world: World):
    r = await client.post(f"{LIBRARIES}/{world.library_id}/relayout")
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "auth.forbidden"
    async with AsyncSession(world.engine) as db:
        assert not (await db.scalars(select(Job).where(Job.kind == RELAYOUT))).all()


async def test_a_request_while_one_runs_queues_one_behind_it(
    client: httpx.AsyncClient, world: World
):
    first = await relayout(client, world)
    async with AsyncSession(world.engine) as db:
        await db.execute(update(Job).where(Job.id == first["id"]).values(status="running"))
        await db.commit()
    second = await relayout(client, world)
    assert second["id"] != first["id"]
    assert second["depends_on_id"] == first["id"]
    async with AsyncSession(world.engine) as db:
        row = await db.get(Job, second["id"])
        assert row is not None
        assert row.dedupe_key == relayout_key(world.library_id, first["id"])
        library = await db.get(Library, world.library_id)
        assert library is not None and library.path_layout == DEFAULT_LAYOUT


@pytest.mark.ffmpeg
async def test_trashed_files_are_not_moved(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    before = await keys_of(engine, performance_id)
    async with AsyncSession(engine) as db:
        await db.execute(update(PublicationFile).values(status=FileStatus.TRASHED))
        await db.commit()
    await set_layout(client, world, BY_PERFORMER)

    await relayout(client, world)
    (done,) = await run_all(world, RELAYOUT, JobStatus.SUCCEEDED)
    assert done.result == {"counts": {"gone": 1}, "left": []}
    assert await keys_of(engine, performance_id) == before

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Delete to the trash, restore, and purge after 30 days (work package 6.6).

PRD-0001 REC-6, REC-7, REC-8, PUB-7 and ARC-4, end to end through the routes,
the real worker and pipeline, the local storage driver in a temporary folder,
and the SDK's fake player (``LogPlayer``) as the library's player target.
Deleting moves a performance's files into the library's trash and tells the
players; restoring puts them back and tells them again; 30 days after the
delete, the purge removes the files, the recording's folder in the work
directory and the uploaded artwork for good, then the record. A deleted
performance never blocks a new one at its path, and a restore that would
collide is refused, naming the other (the product owner's preference, #81).

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. They publish, so they need ffmpeg and ffprobe. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import (
    OPENING,
    WARM_UP,
    LogPlayer,
    World,
    clear,
    empty_folders,
    hidden_files,
    holding_the_write_lock,
    library_files,
    make_instances,
    make_worker,
    make_world,
    shorten_busy_timeout,
    wait_for,
    wait_for_job,
)
from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin import storage_local
from boardtape.builtin.storage_local import TRASH_NAME, LocalStorage
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    AuditEntry,
    Delivery,
    FileStatus,
    Job,
    JobLog,
    JobStatus,
    Performance,
    PerformanceState,
    PlayerTarget,
    Publication,
    PublicationFile,
    Recording,
    Role,
    User,
    utcnow,
)
from boardtape.jobs.context import WorkerJobContext
from boardtape.pipeline import core
from boardtape.pipeline import publish as publish_module
from boardtape.pipeline import trash as trash_module
from boardtape.pipeline.core import CHAIN
from boardtape.pipeline.files import MEDIA_DIR, performance_dir
from boardtape.pipeline.notify import NOTIFY
from boardtape.pipeline.trash import (
    PURGE,
    RESTORE,
    TRASH,
    TRASH_RETENTION,
    TrashSweep,
    sweep_trash,
)
from boardtape.plugins.instances import PluginInstances
from boardtape.storage.atomic import stage_copy_fd
from boardtape_sdk import PublishedEvent, StoredObject

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-trash-admin"
PERFORMANCES = "/api/v1/performances"

#: Every recording of the fake source has the same performer: one path for all.
ONE_PATH = "{performer}.m4a"
#: A path that an edit of the title does not change: the same key, new content.
BY_SOURCE_ID = "{performer}/{source_id}.m4a"


class ActorSource:
    def __init__(self, actor: Actor) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'trash.db'}"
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
def layout() -> str:
    return "{performer}/{title}/{title}.m4a"


@pytest.fixture
async def world(
    engine: AsyncEngine, instances: PluginInstances, tmp_path: Path, layout: str
) -> World:
    return await make_world(
        engine, instances, tmp_path / "library", tmp_path / "work", layout=layout
    )


@pytest.fixture
async def actor(engine: AsyncEngine) -> Actor:
    users = cast(Table, User.__table__)
    async with engine.begin() as conn:
        await conn.execute(delete(users).where(users.c.username == USERNAME))
        user_id = (
            await conn.execute(
                insert(users).values(username=USERNAME, role=Role.ADMIN).returning(users.c.id)
            )
        ).scalar_one()
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=8)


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


async def run_until(world: World, kind: str, *statuses: str, count: int = 1) -> list[Job]:
    """Run every job until there are ``count`` jobs of ``kind`` in ``statuses``."""
    worker = make_worker(world)
    await worker.start()
    try:
        return await wait_for_job(world.engine, kind, *statuses, count=count)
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
            await wait_for_job(world.engine, NOTIFY, JobStatus.SUCCEEDED, count=None)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    return ids


async def files_of(engine: AsyncEngine, performance_id: int) -> list[PublicationFile]:
    async with AsyncSession(engine) as db:
        return list(
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
                .order_by(PublicationFile.rendition)
            )
        )


async def keys_of(engine: AsyncEngine, performance_id: int) -> dict[str, str]:
    return {row.rendition: row.key for row in await files_of(engine, performance_id)}


async def state_of(engine: AsyncEngine, performance_id: int) -> str | None:
    async with AsyncSession(engine) as db:
        return await db.scalar(select(Performance.state).where(Performance.id == performance_id))


async def delete_it(client: httpx.AsyncClient, performance_id: int) -> dict[str, Any]:
    r = await client.delete(f"{PERFORMANCES}/{performance_id}")
    assert r.status_code == 202, r.text
    return r.json()


async def restore_it(client: httpx.AsyncClient, performance_id: int) -> dict[str, Any]:
    r = await client.post(f"{PERFORMANCES}/{performance_id}/restore")
    assert r.status_code == 202, r.text
    return r.json()


async def trashed(world: World, client: httpx.AsyncClient, performance_id: int) -> Job:
    """Delete the performance and run its trash job, and the notify job if it queues one."""
    answer = await delete_it(client, performance_id)
    (job,) = await run_until(world, TRASH, JobStatus.SUCCEEDED)
    assert job.id == answer["job"]["id"]
    return job


def in_trash(root: Path) -> list[Path]:
    """The files in the local storage driver's trash."""
    return sorted(p for p in (root / TRASH_NAME).rglob("*") if p.is_file())


def ids_in_trash(root: Path) -> list[str]:
    return sorted(path.parent.name for path in in_trash(root))


def ids_of(rows: list[PublicationFile]) -> list[str]:
    return sorted(row.trash_key or "none" for row in rows)


def changes(player: LogPlayer, event: str) -> list[Any]:
    return [c for batch in player.batches for c in batch if c.event == event]


async def warnings_of(engine: AsyncEngine, job_id: int) -> list[str]:
    async with AsyncSession(engine) as db:
        rows = await db.scalars(
            select(JobLog).where(JobLog.job_id == job_id, JobLog.level == "warning")
        )
        return [row.message for row in rows]


async def push_back(engine: AsyncEngine, performance_id: int, by: dt.timedelta) -> None:
    async with AsyncSession(engine) as db:
        await db.execute(
            update(Performance)
            .where(Performance.id == performance_id)
            .values(deleted_at=utcnow() - by)
        )
        await db.commit()


# ---------------------------------------------------------------- REC-7: delete


@pytest.mark.ffmpeg
async def test_delete_moves_the_files_to_the_trash_and_tells_the_players(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, actor: Actor
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    keys = await keys_of(engine, performance_id)
    assert set(keys) == {"audio", "cover"}
    assert sorted(library_files(world.root)) == sorted(keys.values())

    answer = await delete_it(client, performance_id)
    assert answer["performance_id"] == performance_id
    assert (answer["job"]["kind"], answer["job"]["status"]) == (TRASH, "queued")
    assert await state_of(engine, performance_id) == PerformanceState.DELETED

    page = (await client.get(f"{PERFORMANCES}/{performance_id}")).json()
    assert page["state"] == "deleted" and page["deleted_at"] is not None
    listed = (await client.get(PERFORMANCES)).json()["items"]
    assert performance_id not in [item["id"] for item in listed]
    deleted = (await client.get(PERFORMANCES, params={"state": "deleted"})).json()["items"]
    assert [item["id"] for item in deleted] == [performance_id]

    (job,) = await run_until(world, TRASH, JobStatus.SUCCEEDED)
    assert job.result == {"trashed": 2, "left": 0}
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=2)
    assert library_files(world.root) == {}
    assert hidden_files(world.root) == []
    assert empty_folders(world.root) == []  # nor the folders they were in (issue 258)
    assert len(in_trash(world.root)) == 2
    for row in await files_of(engine, performance_id):
        assert row.status == FileStatus.TRASHED
        assert row.trash_key  # the driver's opaque id, stored as it gave it
        assert row.key == keys[row.rendition]  # the path is kept, for a restore

    (removed,) = changes(await world.player(player_id), PublishedEvent.DELETED)
    assert removed.previous_paths == keys and removed.paths == {}
    async with AsyncSession(engine) as db:
        audit = await db.scalar(
            select(AuditEntry).where(AuditEntry.action == "performances.delete")
        )
        assert audit is not None and audit.actor_user_id == actor.user_id
        assert audit.target_id == str(performance_id)


async def test_deleting_twice_is_refused(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(WARM_UP)
    await delete_it(client, performance_id)
    r = await client.delete(f"{PERFORMANCES}/{performance_id}")
    assert r.status_code == 409
    assert r.json()["code"] == "performance.deleted"
    r = await client.delete(f"{PERFORMANCES}/999999")
    assert r.status_code == 404


async def test_delete_stops_the_chain_and_nothing_is_published(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    performance_id = await world.add(WARM_UP)  # queued: no worker has run yet
    await delete_it(client, performance_id)
    async with AsyncSession(engine) as db:
        statuses = {
            job.kind: job.status
            for job in await db.scalars(select(Job).where(Job.performance_id == performance_id))
        }
    assert statuses.pop(TRASH) == JobStatus.QUEUED
    assert set(statuses.values()) == {JobStatus.CANCELLED}
    (job,) = await run_until(world, TRASH, JobStatus.SUCCEEDED)
    assert job.result == {"trashed": 0, "left": 0}
    assert library_files(world.root) == {}
    assert await state_of(engine, performance_id) == PerformanceState.DELETED


class HeldCopy:
    """The local driver's copy of an audio file, held in its thread as a slow disk holds it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hold = False
        self.copying, self.go, self.done = threading.Event(), threading.Event(), threading.Event()
        copy = stage_copy_fd  # the driver's own, which it takes from storage.atomic

        def held(src_fd: int, dest: Path, **kwargs: Any) -> str:
            if not (self.hold and dest.suffix == ".m4a"):
                return copy(src_fd, dest, **kwargs)
            self.copying.set()
            self.go.wait(30)
            try:
                return copy(src_fd, dest, **kwargs)
            finally:
                self.done.set()

        monkeypatch.setattr(storage_local, "stage_copy_fd", held)

    async def started(self) -> None:
        assert await asyncio.to_thread(self.copying.wait, 30), "the audio file was never copied"

    async def let_go(self) -> None:
        self.go.set()
        assert await asyncio.to_thread(self.done.wait, 30), "the copy never ended"


async def deleted_during(
    world: World, client: httpx.AsyncClient, performance_id: int, copy: HeldCopy
) -> Job:
    """Delete the performance while ``copy`` is held, then let the copy end: its trash job."""
    await copy.started()
    await delete_it(client, performance_id)
    # Every chance for the trash job to run while the file is still being copied.
    with contextlib.suppress(AssertionError):
        await wait_for_job(world.engine, TRASH, JobStatus.SUCCEEDED, within=1.5)
    await copy.let_go()
    (job,) = await wait_for_job(world.engine, TRASH, JobStatus.SUCCEEDED)
    return job


@pytest.mark.ffmpeg
async def test_a_set_deleted_while_its_file_is_copied_leaves_nothing_in_the_library(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """REC-7 (#509): the copy runs in a thread, and a cancelled job must not end before it."""
    monkeypatch.setattr(trash_module, "_BUSY_RETRY_MS", 100)
    copy = HeldCopy(monkeypatch)
    copy.hold = True
    worker = make_worker(world, heartbeat_every=dt.timedelta(milliseconds=100))
    await worker.start()
    try:
        performance_id = await world.add(WARM_UP)
        job = await deleted_during(world, client, performance_id, copy)
    finally:
        copy.go.set()
        await worker.stop(dt.timedelta(seconds=2))

    assert library_files(world.root) == {}
    rows = await files_of(engine, performance_id)
    assert {row.status for row in rows} == {FileStatus.TRASHED}
    # What reached the library is in the trash, under the id its row has.
    assert [path.suffix for path in in_trash(world.root)].count(".m4a") == 1
    assert ids_in_trash(world.root) == sorted(row.trash_key for row in rows if row.trash_key)
    assert await warnings_of(engine, job.id) == []
    assert await state_of(engine, performance_id) == PerformanceState.DELETED


@pytest.mark.ffmpeg
@pytest.mark.parametrize("layout", [BY_SOURCE_ID])
async def test_a_set_deleted_while_it_is_published_again_leaves_nothing_in_the_library(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """REC-7 (#509): the file being replaced is Boardtape's own, and so is the new one."""
    (performance_id,) = await publish(world, WARM_UP)
    assert len(library_files(world.root)) == 2
    monkeypatch.setattr(trash_module, "_BUSY_RETRY_MS", 100)
    copy = HeldCopy(monkeypatch)
    copy.hold = True
    worker = make_worker(world, heartbeat_every=dt.timedelta(milliseconds=100))
    await worker.start()
    try:
        r = await client.patch(
            f"{PERFORMANCES}/{performance_id}", json={"title": "Synthetic Encore"}
        )
        assert r.status_code == 200, r.text
        job = await deleted_during(world, client, performance_id, copy)
    finally:
        copy.go.set()
        await worker.stop(dt.timedelta(seconds=2))

    assert library_files(world.root) == {}
    assert await warnings_of(engine, job.id) == []
    rows = await files_of(engine, performance_id)
    assert {row.status for row in rows} == {FileStatus.TRASHED}
    assert len(in_trash(world.root)) == 2
    assert ids_in_trash(world.root) == ids_of(rows)


@pytest.mark.ffmpeg
@pytest.mark.parametrize("layout", [BY_SOURCE_ID])
async def test_a_set_deleted_before_its_new_files_are_written_has_its_old_ones_trashed(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """REC-4, REC-7 (#509): a publish stopped after its claim leaves Boardtape's older file.

    The rows then have the new files' hashes, and the library the old files:
    the trash job knows them by the hashes the claim kept in the job's payload.
    """
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    claimed, cancelled, go = asyncio.Event(), asyncio.Event(), asyncio.Event()
    claim, request_cancel = publish_module._claim_and_move, WorkerJobContext.request_cancel

    async def stopped_after_the_claim(*args: Any) -> Any:
        change = await claim(*args)
        claimed.set()
        await asyncio.wait_for(go.wait(), 30)
        return change

    def seen(self: WorkerJobContext) -> None:
        request_cancel(self)
        cancelled.set()

    monkeypatch.setattr(publish_module, "_claim_and_move", stopped_after_the_claim)
    monkeypatch.setattr(WorkerJobContext, "request_cancel", seen)
    monkeypatch.setattr(trash_module, "_BUSY_RETRY_MS", 100)
    worker = make_worker(world, heartbeat_every=dt.timedelta(milliseconds=100))
    await worker.start()
    try:
        r = await client.patch(
            f"{PERFORMANCES}/{performance_id}", json={"title": "Synthetic Encore"}
        )
        assert r.status_code == 200, r.text
        await asyncio.wait_for(claimed.wait(), 30)
        await delete_it(client, performance_id)
        await asyncio.wait_for(cancelled.wait(), 30)
        go.set()
        (job,) = await wait_for_job(engine, TRASH, JobStatus.SUCCEEDED)
    finally:
        go.set()
        await worker.stop(dt.timedelta(seconds=2))

    assert library_files(world.root) == {}
    assert await warnings_of(engine, job.id) == []
    assert job.result == {"trashed": 2, "left": 0}
    rows = await files_of(engine, performance_id)
    assert ids_in_trash(world.root) == ids_of(rows)

    # A restore puts back what was there. Its publish step was stopped, so it needs attention.
    await restore_it(client, performance_id)
    await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert library_files(world.root) == before
    assert await state_of(engine, performance_id) == PerformanceState.NEEDS_ATTENTION


@pytest.mark.ffmpeg
async def test_a_file_changed_outside_boardtape_is_left_where_it_is(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """REC-4: Boardtape trashes only what it wrote; the path is free all the same."""
    (performance_id,) = await publish(world, WARM_UP)
    keys = await keys_of(engine, performance_id)
    (world.root / keys["cover"]).write_bytes(b"someone else's synthetic cover")

    job = await trashed(world, client, performance_id)
    assert job.result == {"trashed": 1, "left": 1}
    assert list(library_files(world.root)) == [keys["cover"]]
    (warning,) = await warnings_of(engine, job.id)
    assert keys["cover"] in warning and "changed outside Boardtape" in warning
    cover = next(row for row in await files_of(engine, performance_id) if row.rendition == "cover")
    assert (cover.status, cover.trash_key) == (FileStatus.TRASHED, None)


# ---------------------------------------------------------------- REC-8: restore


@pytest.mark.ffmpeg
async def test_restore_puts_the_files_back_and_tells_the_players(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    keys = await keys_of(engine, performance_id)
    await trashed(world, client, performance_id)
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=2)

    answer = await restore_it(client, performance_id)
    assert (answer["job"]["kind"], answer["job"]["status"]) == (RESTORE, "queued")
    assert await state_of(engine, performance_id) == PerformanceState.PROCESSING
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.result == {"restored": 2, "missing": 0, "state": "published"}
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=3)

    assert library_files(world.root) == before  # the same files, at the same paths
    assert in_trash(world.root) == []
    assert empty_folders(world.root) == []
    assert await state_of(engine, performance_id) == PerformanceState.PUBLISHED
    for row in await files_of(engine, performance_id):
        assert (row.status, row.trash_key) == (FileStatus.UNCHECKED, None)
    (back,) = changes(await world.player(player_id), PublishedEvent.CREATED)[1:]
    assert back.paths == keys
    page = (await client.get(f"{PERFORMANCES}/{performance_id}")).json()
    assert page["deleted_at"] is None


@pytest.mark.ffmpeg
async def test_a_restore_that_waited_out_the_busy_timeout_runs_again(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """REL-2: ``database is locked`` is retried, and does not make it need attention."""
    if engine.dialect.name != "sqlite":
        pytest.skip("only SQLite has a busy timeout")
    (performance_id,) = await publish(world, WARM_UP)
    await trashed(world, client, performance_id)
    await shorten_busy_timeout(engine)
    restore_files = trash_module._restore_files  # pyright: ignore[reportPrivateUsage]
    states: list[str | None] = []

    async def locked_once(*args: Any) -> None:
        states.append(await state_of(engine, performance_id))
        if len(states) == 1:
            async with holding_the_write_lock(engine):
                return await restore_files(*args)
        return await restore_files(*args)

    monkeypatch.setattr(trash_module, "_restore_files", locked_once)
    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.attempts == 2
    assert job.result == {"restored": 2, "missing": 0, "state": "published"}
    assert states == [PerformanceState.PROCESSING, PerformanceState.PROCESSING]


def failing_write(monkeypatch: pytest.MonkeyPatch, fail: Any, *, at: int) -> list[str]:
    """Run ``fail(engine)`` before the ``at``th ``write_session`` a trash job opens.

    For each file, the first records its id and the second, once the file has
    moved, marks its row. Returns a list with an entry for each one opened.
    """
    opened: list[str] = []

    @asynccontextmanager
    async def write_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
        opened.append("write")
        if len(opened) == at:
            async with fail(engine), core.write_session(engine) as db:
                yield db
            return
        async with core.write_session(engine) as db:
            yield db

    monkeypatch.setattr(trash_module, "write_session", write_session)
    return opened


@pytest.mark.ffmpeg
@pytest.mark.parametrize("at", [1, 2], ids=["before the move", "after the move"])
async def test_a_locked_write_around_a_file_s_move_loses_nothing(
    client: httpx.AsyncClient,
    world: World,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    at: int,
):
    """REC-8: the id is recorded before the file moves, so the retry finds both."""
    if engine.dialect.name != "sqlite":
        pytest.skip("only SQLite has a busy timeout")
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    await shorten_busy_timeout(engine)
    opened = failing_write(monkeypatch, holding_the_write_lock, at=at)

    job = await trashed(world, client, performance_id)
    assert len(opened) > at and job.attempts == 2
    assert job.result == {"trashed": 2, "left": 0}
    assert ids_of(await files_of(engine, performance_id)) == ids_in_trash(world.root)
    assert len(in_trash(world.root)) == 2

    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.result == {"restored": 2, "missing": 0, "state": "published"}
    assert library_files(world.root) == before
    assert in_trash(world.root) == []


@pytest.mark.ffmpeg
async def test_a_file_trashed_before_the_job_stopped_is_found_though_its_path_is_taken(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """Someone else's file at its path is not taken for it, and it is not lost."""
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    first = min(await files_of(engine, performance_id), key=lambda row: row.id)
    foreign = world.root / first.key

    @asynccontextmanager
    async def taken(engine: AsyncEngine) -> AsyncIterator[None]:
        foreign.parent.mkdir(parents=True, exist_ok=True)
        foreign.write_bytes(b"someone else's synthetic file")
        raise ConnectionError("synthetic: the database went away")
        yield

    failing_write(monkeypatch, taken, at=2)
    job = await trashed(world, client, performance_id)
    assert job.attempts == 2 and job.result == {"trashed": 2, "left": 0}
    assert await warnings_of(engine, job.id) == []
    assert foreign.read_bytes() == b"someone else's synthetic file"

    foreign.unlink()
    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.result == {"restored": 2, "missing": 0, "state": "published"}
    assert library_files(world.root) == before


@pytest.mark.ffmpeg
async def test_a_driver_that_moves_by_copying_may_stop_between_its_copy_and_its_delete(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """ADR-0027 (decisions 9, 10): the file is then at both ends, whichever way it was going.

    An object store renames nothing: it copies, then deletes. The retry must
    leave the file at one end only, and lose neither it nor its id.
    """
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    trash, restore = LocalStorage.trash, LocalStorage.restore
    stopped: list[str] = []

    async def copying_trash(self: LocalStorage, key: str, trash_id: str) -> None:
        content = (self.root / key).read_bytes()
        await trash(self, key, trash_id)
        if "trash" not in stopped:
            stopped.append("trash")
            (self.root / key).parent.mkdir(parents=True, exist_ok=True)
            (self.root / key).write_bytes(content)
            raise ConnectionError("synthetic: the store went away before the delete")

    async def copying_restore(self: LocalStorage, trash_id: str, key: str) -> StoredObject:
        stored = await restore(self, trash_id, key)
        if "restore" not in stopped:
            stopped.append("restore")
            held = self.root / TRASH_NAME / trash_id / Path(key).name
            held.parent.mkdir(parents=True, exist_ok=True)
            held.write_bytes((self.root / key).read_bytes())
            raise ConnectionError("synthetic: the store went away before the delete")
        return stored

    monkeypatch.setattr(LocalStorage, "trash", copying_trash)
    monkeypatch.setattr(LocalStorage, "restore", copying_restore)

    job = await trashed(world, client, performance_id)
    assert job.attempts == 2 and job.result == {"trashed": 2, "left": 0}
    assert library_files(world.root) == {}
    assert len(in_trash(world.root)) == 2
    assert ids_of(await files_of(engine, performance_id)) == ids_in_trash(world.root)

    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert stopped == ["trash", "restore"] and job.attempts == 2
    assert job.result == {"restored": 2, "missing": 0, "state": "published"}
    assert library_files(world.root) == before
    assert in_trash(world.root) == []


@pytest.mark.ffmpeg
async def test_an_unmounted_library_fails_the_trash_job_and_marks_nothing(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """PUB-8: a library that is not there is never taken for one whose files are gone."""
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    away = world.root.with_name("unmounted")
    world.root.rename(away)
    world.root.mkdir()  # the empty mount point
    await delete_it(client, performance_id)
    (job,) = await run_until(world, TRASH, JobStatus.FAILED)
    assert job.error is not None and job.error["code"] == "storage.not_a_library"
    assert not {row.status for row in await files_of(engine, performance_id)} & {
        FileStatus.TRASHED,
        FileStatus.MISSING,
    }
    assert list(world.root.iterdir()) == []
    world.root.rmdir()
    away.rename(world.root)
    assert library_files(world.root) == before


@pytest.mark.ffmpeg
async def test_a_trash_job_stopped_while_it_moves_a_file_marks_it(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """REC-8, REL-3: a cancel or a shutdown while a file moves lets it be marked first."""
    (performance_id,) = await publish(world, WARM_UP)
    before = library_files(world.root)
    moved, cancelled_twice = asyncio.Event(), asyncio.Event()
    trash, request_cancel = LocalStorage.trash, WorkerJobContext.request_cancel
    cancels: list[WorkerJobContext] = []

    async def slow_trash(self: LocalStorage, key: str, trash_id: str) -> None:
        await trash(self, key, trash_id)
        moved.set()
        # The worker cancels a stopping job on every tick, not only once.
        await asyncio.wait_for(cancelled_twice.wait(), 30)

    def counted(self: WorkerJobContext) -> None:
        request_cancel(self)
        cancels.append(self)
        if len(cancels) == 2:
            cancelled_twice.set()

    monkeypatch.setattr(LocalStorage, "trash", slow_trash)
    monkeypatch.setattr(WorkerJobContext, "request_cancel", counted)
    answer = await delete_it(client, performance_id)
    worker = make_worker(world, heartbeat_every=dt.timedelta(milliseconds=100))
    await worker.start()
    try:
        await asyncio.wait_for(moved.wait(), 30)
        await world.backend.cancel(answer["job"]["id"])
        await wait_for_job(engine, TRASH, JobStatus.CANCELLED)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    (path,) = in_trash(world.root)
    rows = await files_of(engine, performance_id)
    assert [row.trash_key for row in rows if row.trash_key] == [path.parent.name]
    assert [row.trash_key for row in rows if row.status == FileStatus.TRASHED] == [path.parent.name]

    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.result == {"restored": 2, "missing": 0, "state": "published"}
    assert library_files(world.root) == before


@pytest.mark.ffmpeg
async def test_a_file_someone_removed_from_the_trash_is_missing_after_a_restore_and_can_be_repaired(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """It is never reported as restored, and a repair writes it again (REC-3)."""
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    keys = await keys_of(engine, performance_id)
    await trashed(world, client, performance_id)
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=2)
    (audio,) = [path for path in in_trash(world.root) if path.name == Path(keys["audio"]).name]
    audio.unlink()

    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.result == {"restored": 1, "missing": 1, "state": "needs_attention"}
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=3)
    (back,) = changes(await world.player(player_id), PublishedEvent.CREATED)[1:]
    assert back.paths == {"cover": keys["cover"]}
    page = (await client.get(f"{PERFORMANCES}/{performance_id}")).json()
    assert page["state"] == "needs_attention"
    assert [p["code"] for p in page["problems"]] == ["files_missing"]

    r = await client.post(f"{PERFORMANCES}/{performance_id}/republish", json={})
    assert r.status_code == 202, r.text
    worker = make_worker(world)
    await worker.start()
    try:
        await wait_for(engine, performance_id, PerformanceState.PUBLISHED)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    assert sorted(library_files(world.root)) == sorted(keys.values())


async def test_only_a_deleted_performance_is_restored(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(WARM_UP)
    r = await client.post(f"{PERFORMANCES}/{performance_id}/restore")
    assert r.status_code == 409
    assert r.json()["code"] == "performance.not_deleted"


async def test_restoring_twice_queues_one_restore(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """API-5: the second request finds the performance restored, and queues nothing."""
    performance_id = await world.add(WARM_UP)
    await trashed(world, client, performance_id)
    restored = await restore_it(client, performance_id)
    again = await client.post(f"{PERFORMANCES}/{performance_id}/restore")
    assert again.status_code == 409, again.text
    assert again.json()["code"] == "performance.not_deleted"
    async with AsyncSession(engine) as db:
        restores = (await db.scalars(select(Job.id).where(Job.kind == RESTORE))).all()
    assert restores == [restored["job"]["id"]]


async def test_a_restore_waits_for_the_trash_job(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    performance_id = await world.add(WARM_UP)
    await delete_it(client, performance_id)  # its trash job is still queued
    r = await client.post(f"{PERFORMANCES}/{performance_id}/restore")
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "performance.trash_busy" and "moved to the trash" in body["message"]
    assert await state_of(engine, performance_id) == PerformanceState.DELETED


@pytest.mark.ffmpeg
@pytest.mark.parametrize("layout", [ONE_PATH])
async def test_a_deleted_performance_never_blocks_a_new_one_and_a_colliding_restore_is_refused(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """The issue's check: the product owner's preference on #81 (PUB-7, REC-8)."""
    (first,) = await publish(world, WARM_UP)
    first_keys = await keys_of(engine, first)
    await trashed(world, client, first)

    (second,) = await publish(world, OPENING)  # the same path as the first's
    assert await keys_of(engine, second) == first_keys
    after = library_files(world.root)
    assert sorted(after) == sorted(first_keys.values())

    r = await client.post(f"{PERFORMANCES}/{first}/restore")
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == "restore.path_taken"
    assert f"Performance {first}" in body["message"]
    assert f"performance {second}" in body["message"]
    assert first_keys["audio"] in body["message"]
    assert body["hint"]

    assert await state_of(engine, first) == PerformanceState.DELETED
    assert {row.status for row in await files_of(engine, first)} == {FileStatus.TRASHED}
    assert library_files(world.root) == after
    async with AsyncSession(engine) as db:
        assert not (await db.scalars(select(Job).where(Job.kind == RESTORE))).all()

    # Once the second has gone to the trash too, the first comes back.
    await delete_it(client, second)
    await run_until(world, TRASH, JobStatus.SUCCEEDED, count=2)
    await restore_it(client, first)
    await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert await state_of(engine, first) == PerformanceState.PUBLISHED


@pytest.mark.ffmpeg
async def test_a_restore_onto_someone_elses_file_stops_until_it_is_moved(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    keys = await keys_of(engine, performance_id)
    await trashed(world, client, performance_id)
    foreign = world.root / keys["audio"]
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_bytes(b"someone else's synthetic audio")

    await restore_it(client, performance_id)
    (failed,) = await run_until(world, RESTORE, JobStatus.FAILED)
    assert failed.error is not None and failed.error["code"] == "restore.destination_taken"
    assert keys["audio"] in failed.error["message"]
    assert await state_of(engine, performance_id) == PerformanceState.NEEDS_ATTENTION
    audio = next(row for row in await files_of(engine, performance_id) if row.rendition == "audio")
    assert audio.status == FileStatus.CONFLICTING and audio.trash_key  # still in the trash
    page = (await client.get(f"{PERFORMANCES}/{performance_id}")).json()
    assert [p["code"] for p in page["problems"]] == ["path_conflict"]

    foreign.unlink()
    await world.backend.retry(failed.id)
    await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert await state_of(engine, performance_id) == PerformanceState.PUBLISHED
    assert sorted(library_files(world.root)) == sorted(keys.values())


async def test_restoring_a_performance_stopped_by_its_delete_needs_attention(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """Its cancelled step holds it (PIPE-1): the operator retries it from its page."""
    performance_id = await world.add(WARM_UP)
    await delete_it(client, performance_id)
    await run_until(world, TRASH, JobStatus.SUCCEEDED)
    await restore_it(client, performance_id)
    (job,) = await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    assert job.result == {"restored": 0, "missing": 0, "state": "needs_attention"}
    page = (await client.get(f"{PERFORMANCES}/{performance_id}")).json()
    assert page["state"] == "needs_attention"
    assert page["attention"]["status"] == "cancelled"
    assert page["attention"]["kind"] in CHAIN


# ---------------------------------------------------------------- REC-6, REC-8: purge


@pytest.mark.ffmpeg
async def test_the_purge_removes_the_files_folders_and_record_after_30_days(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    async with AsyncSession(engine) as db:
        recording_id = await db.scalar(
            select(Recording.id).where(Recording.performance_id == performance_id)
        )
    assert recording_id is not None
    media = world.work_dir / MEDIA_DIR / f"recording-{recording_id}"
    assert any(media.iterdir())  # the working copy, kept until the purge (REC-6)
    artwork = performance_dir(world.pipeline.services.data_dir, performance_id)
    (artwork / "artwork-synthetic").write_bytes(b"synthetic upload")
    await trashed(world, client, performance_id)
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=2)

    # Within the 30 days, nothing is purged.
    assert await sweep_trash(engine, world.backend, now=utcnow()) == {
        PURGE: 0,
        TRASH: 0,
        RESTORE: 0,
    }
    await push_back(engine, performance_id, TRASH_RETENTION + dt.timedelta(minutes=1))
    sweep = TrashSweep(engine, world.backend)
    assert (await sweep.run_once())[PURGE] == 1
    assert (await sweep.run_once())[PURGE] == 1  # the same job, by its dedupe key
    (job,) = await run_until(world, PURGE, JobStatus.SUCCEEDED)
    assert job.result == {"purged": 2, "recordings": 1}

    assert in_trash(world.root) == []
    assert library_files(world.root) == {}
    assert not media.exists()
    assert not artwork.exists()
    async with AsyncSession(engine) as db:
        assert await db.get(Performance, performance_id) is None
        assert (await db.scalars(select(Recording))).all() == []
        assert (await db.scalars(select(PublicationFile))).all() == []
        deliveries = (await db.scalars(select(Delivery))).all()
        assert deliveries and all(d.publication_id is None for d in deliveries)  # history stays
        kept = await db.get(Job, job.id)
        assert kept is not None and kept.performance_id is None


async def test_a_restored_performance_is_not_purged(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    performance_id = await world.add(WARM_UP)
    await delete_it(client, performance_id)
    await push_back(engine, performance_id, TRASH_RETENTION + dt.timedelta(minutes=1))
    await sweep_trash(engine, world.backend, now=utcnow())
    async with AsyncSession(engine) as db:  # restored before the purge ran
        await db.execute(
            update(Performance)
            .where(Performance.id == performance_id)
            .values(state=PerformanceState.NEEDS_ATTENTION, deleted_at=None)
        )
        await db.commit()
    (job,) = await run_until(world, PURGE, JobStatus.SUCCEEDED)
    assert job.result == {"skipped": "restored"}
    assert await state_of(engine, performance_id) == PerformanceState.NEEDS_ATTENTION


async def test_the_sweep_queues_a_trash_job_a_crash_left_out(world: World, engine: AsyncEngine):
    """A delete committed, and the server stopped before its trash job was queued."""
    performance_id = await world.add(WARM_UP)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None
        publication = Publication(library_id=world.library_id, performance_id=performance_id)
        db.add(publication)
        await db.flush()
        db.add(
            PublicationFile(
                library_id=world.library_id,
                publication_id=publication.id,
                rendition="audio",
                key="Synthetic/Set.m4a",
                key_folded="synthetic/set.m4a",
                content_hash="sha256:" + "0" * 64,
                size=1,
            )
        )
        performance.state = PerformanceState.DELETED
        performance.deleted_at = utcnow()
        await db.commit()
    queued = await sweep_trash(engine, world.backend, now=utcnow())
    assert queued == {PURGE: 0, TRASH: 1, RESTORE: 0}
    (job,) = await run_until(world, TRASH, JobStatus.SUCCEEDED)
    assert job.result == {"trashed": 0, "left": 1}  # the file was never written

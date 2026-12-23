# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reconciliation (work package 6.5): REC-1 to REC-6, REC-9, ARC-4.

End to end through the routes, the real worker and pipeline, the local
storage driver in a temporary library, and the SDK's fake player
(``LogPlayer``). Files are removed, altered and added in the library behind
Boardtape's back; a check reports each published file as unchanged, missing,
changed or conflicting and writes nothing to the library (REC-1, REC-2, REC-4);
a republish restores missing files (REC-3), replaces a changed file only once
the operator confirms it, never replaces a file Boardtape did not publish, and
with nothing left to do changes nothing and notifies no player (REC-5). A
republish whose working copy is gone says so and offers a download (REC-6),
and one that a change asks for downloads it again by itself when it can (#399,
HA-4, OPS-4).
The scheduled check is off until it is turned on (REC-9).

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. They publish, so they need ffmpeg and ffprobe. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import shutil
from collections.abc import AsyncIterator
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
    library_files,
    make_instances,
    make_worker,
    make_world,
    wait_for,
    wait_for_job,
)
from sqlalchemy import Table, delete, func, insert, select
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
    Delivery,
    FileStatus,
    Job,
    JobLog,
    JobStatus,
    Performance,
    PerformanceState,
    PlayerTarget,
    PluginInstance,
    Publication,
    PublicationFile,
    Recording,
    Role,
    Schedule,
    User,
)
from boardtape.jobs.scheduler import Scheduler
from boardtape.pipeline.core import CHAIN, DOWNLOAD, PUBLISH, RENDER, REPUBLISH
from boardtape.pipeline.errors import ChangedOutside
from boardtape.pipeline.media import AGAIN_MESSAGE
from boardtape.pipeline.notify import NOTIFY
from boardtape.pipeline.reconcile import CHECK, DOWNLOAD_AGAIN, check_key
from boardtape.pipeline.trash import RESTORE, TRASH
from boardtape.plugins.instances import PluginInstances
from boardtape_sdk import PublishedEvent

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-reconcile-admin"
LIBRARIES = "/api/v1/libraries"
PERFORMANCES = "/api/v1/performances"
MARKER = ".boardtape-library"


class ActorSource:
    def __init__(self, actor: Actor) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'reconcile.db'}"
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


async def settle(world: World, performance_id: int, *states: str) -> None:
    """Run every job until the performance is in one of ``states`` with nothing left to run."""
    worker = make_worker(world)
    await worker.start()
    try:
        await wait_for(world.engine, performance_id, *states)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def run_until(world: World, kind: str, *statuses: str, count: int = 1) -> list[Job]:
    """Run every job, until there are ``count`` jobs of ``kind`` in ``statuses``."""
    worker = make_worker(world)
    await worker.start()
    try:
        return await wait_for_job(world.engine, kind, *statuses, count=count)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def publish(world: World, *items: str) -> list[int]:
    """Publish ``items`` and tell the players, so that what follows starts afresh."""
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


async def files_of(engine: AsyncEngine, performance_id: int) -> dict[str, PublicationFile]:
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
    return {row.rendition: row for row in rows}


async def check(client: httpx.AsyncClient, world: World, performance_id: int | None = None) -> Job:
    """Ask for a check, of the library or of one performance, and run it to its end."""
    if performance_id is None:
        r = await client.post(f"{LIBRARIES}/{world.library_id}/check")
    else:
        r = await client.post(f"{PERFORMANCES}/{performance_id}/check")
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    worker = make_worker(world)
    await worker.start()
    try:
        deadline = asyncio.get_running_loop().time() + 60
        while True:
            async with AsyncSession(world.engine) as db:
                job = await db.get(Job, job_id)
                assert job is not None
                if job.finished_at is not None:
                    return job
            assert asyncio.get_running_loop().time() < deadline, "the check did not finish"
            await asyncio.sleep(0.05)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def republish(
    client: httpx.AsyncClient, performance_id: int, overwrite: list[int] | None = None
) -> httpx.Response:
    body = {"overwrite": overwrite} if overwrite is not None else None
    return await client.post(f"{PERFORMANCES}/{performance_id}/republish", json=body)


async def page(client: httpx.AsyncClient, performance_id: int) -> dict[str, Any]:
    r = await client.get(f"{PERFORMANCES}/{performance_id}")
    assert r.status_code == 200, r.text
    return r.json()


async def count(engine: AsyncEngine, model: Any, *where: Any) -> int:
    async with AsyncSession(engine) as db:
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def alter(root: Path, key: str) -> None:
    with (root / key).open("ab") as f:
        f.write(b"changed outside Boardtape")


def mtimes(root: Path) -> dict[str, int]:
    return {key: (root / key).stat().st_mtime_ns for key in library_files(root)}


async def changes_told(player: LogPlayer) -> list[Any]:
    return [change for batch in player.batches for change in batch]


# ---------------------------------------------------------------- REC-1, REC-2, REC-4


@pytest.mark.ffmpeg
async def test_a_check_reports_each_file_and_writes_nothing_to_the_library(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    warm_up, opening = await publish(world, WARM_UP, OPENING)
    warm, open_ = await files_of(engine, warm_up), await files_of(engine, opening)
    root = world.root
    # Behind Boardtape's back: one file removed, one altered, one replaced by a
    # folder, and files Boardtape never published added beside them.
    (root / warm["cover"].key).unlink()
    alter(root, open_["audio"].key)
    (root / open_["cover"].key).unlink()
    (root / open_["cover"].key).mkdir()
    (root / open_["cover"].key / "inside.txt").write_text("synthetic")
    (root / "Synthetic Stranger").mkdir()
    (root / "Synthetic Stranger" / "notes.txt").write_text("not Boardtape's")
    before, before_times = library_files(root), mtimes(root)

    job = await check(client, world)

    assert job.status == JobStatus.SUCCEEDED, job.error
    assert job.dedupe_key == check_key(world.library_id)
    assert job.result is not None
    assert job.result["counts"] == {"unchanged": 1, "missing": 1, "changed": 1, "conflicting": 1}
    assert job.result["publications"] == {"checked": 2, "skipped": {}}
    found = {(item["performance_id"], item["key"], item["status"]) for item in job.result["items"]}
    assert found == {
        (warm_up, warm["cover"].key, "missing"),
        (opening, open_["audio"].key, "changed"),
        (opening, open_["cover"].key, "conflicting"),
    }
    # REC-1: nothing in the library was written; REC-4: the stranger's files are not listed.
    assert library_files(root) == before
    assert mtimes(root) == before_times
    assert all("Synthetic Stranger" not in item["key"] for item in job.result["items"])
    # The statuses are recorded, with when they were checked.
    warm, open_ = await files_of(engine, warm_up), await files_of(engine, opening)
    assert (warm["audio"].status, warm["cover"].status) == ("unchanged", "missing")
    assert (open_["audio"].status, open_["cover"].status) == ("changed", "conflicting")
    assert all(row.checked_at is not None for row in (*warm.values(), *open_.values()))
    # Activity names each performance with such a file.
    async with AsyncSession(engine) as db:
        warnings = (
            await db.scalars(
                select(JobLog.code).where(JobLog.job_id == job.id, JobLog.level == "warning")
            )
        ).all()
    assert warnings == ["check.files_not_unchanged", "check.files_not_unchanged"]
    # ARC-5 on the page: each problem, with when it was observed.
    problems = {p["code"]: p for p in (await page(client, opening))["problems"]}
    assert set(problems) == {"files_changed", "path_conflict"}
    assert problems["files_changed"]["items"] == [open_["audio"].key]
    assert problems["files_changed"]["observed_at"] is not None


@pytest.mark.ffmpeg
async def test_a_performance_check_checks_only_that_performance(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    warm_up, opening = await publish(world, WARM_UP, OPENING)
    (world.root / (await files_of(engine, opening))["cover"].key).unlink()

    job = await check(client, world, warm_up)

    assert (job.status, job.performance_id) == (JobStatus.SUCCEEDED, warm_up)
    assert job.dedupe_key == check_key(world.library_id, warm_up)
    assert job.result is not None
    assert job.result["counts"]["unchanged"] == 2
    assert job.result["items"] == []
    assert {row.status for row in (await files_of(engine, opening)).values()} == {"unchecked"}
    # It is the performance's latest job of its kind (ACT-7).
    assert CHECK in {j["kind"] for j in (await page(client, warm_up))["jobs"]}


async def jobs_of_kind(engine: AsyncEngine, kind: str) -> list[int]:
    async with AsyncSession(engine) as db:
        return list((await db.scalars(select(Job.id).where(Job.kind == kind))).all())


@pytest.mark.ffmpeg
async def test_a_check_asked_for_twice_is_one_job(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """API-5: asking again, of the library or of a performance, while the check waits."""
    (performance_id,) = await publish(world, WARM_UP)
    for path in (f"{LIBRARIES}/{world.library_id}/check", f"{PERFORMANCES}/{performance_id}/check"):
        first = await client.post(path)
        assert first.status_code == 202, first.text
        again = await client.post(path)
        assert again.status_code == 202, again.text
        assert again.json() == first.json()
    assert len(await jobs_of_kind(engine, CHECK)) == 2  # one for the library, one for the set


@pytest.mark.ffmpeg
async def test_a_republish_asked_for_twice_is_one_job(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """API-5: the second request, while the republish waits, answers with the same job."""
    (performance_id,) = await publish(world, WARM_UP)
    (world.root / (await files_of(engine, performance_id))["cover"].key).unlink()

    first = await republish(client, performance_id)
    assert first.status_code == 202, first.text
    assert first.json()["republish"] is not None
    queued = await chain_jobs(engine, performance_id)
    again = await republish(client, performance_id)
    assert again.status_code == 202, again.text
    assert again.json()["republish"]["id"] == first.json()["republish"]["id"]
    assert [j.id for j in await chain_jobs(engine, performance_id)] == [j.id for j in queued]


@pytest.mark.ffmpeg
async def test_an_unreachable_storage_stops_the_check_before_it_records_anything(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    (world.root / MARKER).rename(world.root / "unmounted")  # as an unmounted volume looks

    job = await check(client, world, performance_id)

    assert job.status == JobStatus.FAILED
    assert job.error is not None and job.error["code"] == "check.storage_unreachable"
    # Not every file missing: nothing about the files was recorded.
    assert {row.status for row in (await files_of(engine, performance_id)).values()} == {
        "unchecked"
    }
    # The page's "storage unreachable" is the health check the check ran, with its time.
    (problem,) = (await page(client, performance_id))["problems"]
    assert problem["code"] == "storage_unreachable"
    assert problem["observed_at"] is not None
    async with AsyncSession(engine) as db:
        storage = await db.get(PluginInstance, world.storage_instance_id)
        assert storage is not None and storage.last_health is not None
        assert storage.last_health["status"] == "fail"

    # Mounted again: the next check clears it.
    (world.root / "unmounted").rename(world.root / MARKER)
    job = await check(client, world, performance_id)
    assert job.status == JobStatus.SUCCEEDED
    assert (await page(client, performance_id))["problems"] == []


# ---------------------------------------------------------------- REC-3, REC-5


@pytest.mark.ffmpeg
async def test_a_republish_restores_missing_files_and_tells_the_players(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine, actor: Actor
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    expected = library_files(world.root)
    files = await files_of(engine, performance_id)
    (world.root / files["audio"].key).unlink()
    await check(client, world, performance_id)
    told = len(await changes_told(await world.player(player_id)))

    r = await republish(client, performance_id)
    assert r.status_code == 202, r.text
    assert r.json()["republish"] is not None
    await settle(world, performance_id, PerformanceState.PUBLISHED)
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=2)

    assert library_files(world.root) == expected
    changes = (await changes_told(await world.player(player_id)))[told:]
    assert [c.event for c in changes] == [PublishedEvent.UPDATED]
    assert changes[0].paths[files["audio"].rendition] == files["audio"].key
    async with AsyncSession(engine) as db:
        entry = await db.scalar(
            select(AuditEntry).where(AuditEntry.action == "performances.republish")
        )
        assert entry is not None and entry.actor_user_id == actor.user_id


@pytest.mark.ffmpeg
async def test_a_repair_with_nothing_left_to_do_changes_nothing_and_notifies_no_player(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    before, before_times = library_files(world.root), mtimes(world.root)
    rows = {r: (f.key, f.content_hash) for r, f in (await files_of(engine, performance_id)).items()}
    deliveries = await count(engine, Delivery)
    notifies = await count(engine, Job, Job.kind == NOTIFY)
    told = len(await changes_told(await world.player(player_id)))

    r = await republish(client, performance_id)
    assert r.status_code == 202, r.text
    await settle(world, performance_id, PerformanceState.PUBLISHED)

    assert await count(engine, Job, Job.kind == PUBLISH, Job.status == JobStatus.SUCCEEDED) == 2
    assert library_files(world.root) == before
    assert mtimes(world.root) == before_times
    after = {
        r: (f.key, f.content_hash) for r, f in (await files_of(engine, performance_id)).items()
    }
    assert after == rows
    assert await count(engine, Delivery) == deliveries
    assert await count(engine, Job, Job.kind == NOTIFY) == notifies
    assert len(await changes_told(await world.player(player_id))) == told


@pytest.mark.ffmpeg
async def test_a_changed_file_is_replaced_only_once_the_operator_confirms_it(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    expected = library_files(world.root)
    audio = (await files_of(engine, performance_id))["audio"]
    alter(world.root, audio.key)
    changed = library_files(world.root)[audio.key]

    # Without a confirmation, the publish stops before it writes anything.
    r = await republish(client, performance_id)
    assert r.status_code == 202, r.text
    await settle(world, performance_id, PerformanceState.NEEDS_ATTENTION)
    assert library_files(world.root)[audio.key] == changed
    async with AsyncSession(engine) as db:
        failed = await db.scalar(
            select(Job).where(Job.kind == PUBLISH, Job.status == JobStatus.FAILED)
        )
        assert failed is not None and failed.error is not None
        assert failed.error["code"] == "publish.changed_outside"
        assert (
            f"changed outside Boardtape: the audio file at {audio.key!r}"
            in (failed.error["message"])
        )
        assert (
            f"To keep {audio.key!r}, move it out of the library, then retry"
            in (failed.error["hint"])
        )
    assert (await files_of(engine, performance_id))["audio"].status == "changed"
    problems = {p["code"] for p in (await page(client, performance_id))["problems"]}
    assert "files_changed" in problems

    # Confirmed, then changed again before the publish: refused again.
    r = await republish(client, performance_id, [audio.id])
    assert r.status_code == 202, r.text
    assert r.json()["overwrite"] == [audio.id]
    alter(world.root, audio.key)
    await settle(world, performance_id, PerformanceState.NEEDS_ATTENTION)
    assert library_files(world.root)[audio.key] != expected[audio.key]

    # Confirmed as it is now: replaced with Boardtape's version, and the players told.
    told = len(await changes_told(await world.player(player_id)))
    r = await republish(client, performance_id, [audio.id])
    assert r.json()["overwrite"] == [audio.id]
    await settle(world, performance_id, PerformanceState.PUBLISHED)
    await run_until(world, NOTIFY, JobStatus.SUCCEEDED, count=2)
    assert library_files(world.root) == expected
    assert (await files_of(engine, performance_id))["audio"].content_hash == expected[audio.key]
    changes = (await changes_told(await world.player(player_id)))[told:]
    assert [c.event for c in changes] == [PublishedEvent.UPDATED]


async def test_only_the_performances_own_files_can_be_confirmed(
    client: httpx.AsyncClient, world: World
):
    performance_id = await world.add(WARM_UP)
    r = await republish(client, performance_id, [987654])
    assert r.status_code == 422, r.text
    assert r.json()["fields"][0]["field"] == "overwrite"


@pytest.mark.ffmpeg
async def test_a_file_boardtape_did_not_publish_is_never_replaced(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    audio = (await files_of(engine, performance_id))["audio"]
    title = (await page(client, performance_id))["title"]
    new_key = audio.key.replace(title, "Synthetic Renamed Set")
    assert new_key != audio.key
    (world.root / new_key).parent.mkdir(parents=True, exist_ok=True)
    (world.root / new_key).write_bytes(b"someone else's file")
    theirs = library_files(world.root)[new_key]

    r = await client.patch(
        f"{PERFORMANCES}/{performance_id}", json={"title": "Synthetic Renamed Set"}
    )
    assert r.status_code == 200, r.text
    await settle(world, performance_id, PerformanceState.NEEDS_ATTENTION)

    assert library_files(world.root)[new_key] == theirs
    assert (world.root / audio.key).exists()  # the published file is where it was
    async with AsyncSession(engine) as db:
        failed = await db.scalar(
            select(Job).where(Job.kind == PUBLISH, Job.status == JobStatus.FAILED)
        )
        assert failed is not None and failed.error is not None
        assert failed.error["code"] == "publish.changed_outside"
        # Activity shows which file, where, and what to do.
        assert (
            f"not published by Boardtape: the audio file at {new_key!r}"
            in (failed.error["message"])
        )
        assert failed.error["hint"] == (
            f"Move {new_key!r} out of the library, or rename it, then retry this job."
        )
    # Confirming cannot take it: it is not one of the performance's files.
    r = await republish(client, performance_id, [audio.id])
    assert r.json()["overwrite"] == []


# ---------------------------------------------------------------- REC-6


@pytest.mark.ffmpeg
async def test_a_republish_without_its_working_copy_says_so_and_offers_a_download(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    expected = library_files(world.root)
    audio = (await files_of(engine, performance_id))["audio"]
    async with AsyncSession(engine) as db:
        recording = await db.scalar(
            select(Recording).where(Recording.performance_id == performance_id)
        )
        assert recording is not None and recording.working_copy is not None
    (world.work_dir / recording.working_copy).unlink()
    (world.root / audio.key).unlink()

    body = await page(client, performance_id)
    assert body["source_audio"] == {"kept": False, "downloadable": True, "refused": False}
    r = await republish(client, performance_id)
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "performance.source_audio_gone"

    r = await client.post(f"{PERFORMANCES}/{performance_id}/download")
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == DOWNLOAD
    again = await client.post(f"{PERFORMANCES}/{performance_id}/download")
    assert again.status_code == 409 and again.json()["code"] == "performance.busy"
    await settle(world, performance_id, PerformanceState.PUBLISHED)

    assert library_files(world.root) == expected
    assert (await page(client, performance_id))["source_audio"]["kept"] is True


async def chain_jobs(engine: AsyncEngine, performance_id: int) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list(
            (
                await db.scalars(
                    select(Job)
                    .where(Job.performance_id == performance_id, Job.kind.in_((*CHAIN, REPUBLISH)))
                    .order_by(Job.id)
                )
            ).all()
        )


@pytest.mark.ffmpeg
async def test_download_again_stands_in_for_the_steps_stalled_behind_a_failed_render(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """#395: a publish queued behind a render that failed for want of its working copy
    never runs, so it does not make the performance busy; nor does a republish behind it.
    Download again replaces them, and publishes every edit they carried, without the
    operator cancelling anything."""
    (performance_id,) = await publish(world, WARM_UP)
    async with AsyncSession(engine) as db:
        recording = await db.scalar(
            select(Recording).where(Recording.performance_id == performance_id)
        )
        assert recording is not None and recording.working_copy is not None
    # Changed on disk: the render refuses it (PUB-11), and a republish does not download
    # it again by itself, as it would one that is gone (#399).
    (world.work_dir / recording.working_copy).write_bytes(b"not the downloaded audio")

    r = await client.patch(f"{PERFORMANCES}/{performance_id}", json={"performer": "Synthetic B"})
    assert r.status_code == 200, r.text
    await settle(world, performance_id, PerformanceState.NEEDS_ATTENTION)
    r = await client.patch(f"{PERFORMANCES}/{performance_id}", json={"performer": "Synthetic C"})
    assert r.status_code == 200, r.text
    before = await chain_jobs(engine, performance_id)
    render = [j for j in before if j.kind == RENDER][-1]
    assert render.status == JobStatus.FAILED
    assert render.error is not None and render.error["code"] == "pipeline.working_copy_missing"
    waiting = [j for j in before if j.status == JobStatus.QUEUED]
    assert [j.kind for j in waiting] == [PUBLISH, REPUBLISH]
    # #461: its file is there, but the page is told the render refused it, so that
    # it offers Download again rather than a Republish that would fail the same way.
    assert (await page(client, performance_id))["source_audio"] == {
        "kept": True,
        "downloadable": True,
        "refused": True,
    }

    r = await client.post(f"{PERFORMANCES}/{performance_id}/download")
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == DOWNLOAD
    again = await client.post(f"{PERFORMANCES}/{performance_id}/download")
    assert again.status_code == 409 and again.json()["code"] == "performance.busy"
    await settle(world, performance_id, PerformanceState.PUBLISHED)

    after = {j.id: j for j in await chain_jobs(engine, performance_id)}
    for job in waiting:
        assert after[job.id].status == JobStatus.CANCELLED  # stood in for, not run
    assert after[render.id].status == JobStatus.FAILED  # left as it was
    new = [j for j in after.values() if j.id > max(j.id for j in before)]
    assert [(j.kind, j.status) for j in new] == [
        (kind, JobStatus.SUCCEEDED) for kind in DOWNLOAD_AGAIN
    ]
    body = await page(client, performance_id)
    assert body["source_audio"]["kept"] is True
    assert body["source_audio"]["refused"] is False  # the new render read the new download
    assert body["attention"] is None
    assert any(key.startswith("Synthetic C/") for key in library_files(world.root))


@pytest.mark.ffmpeg
async def test_a_recording_whose_source_is_gone_cannot_be_downloaded_again(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    async with AsyncSession(engine) as db:
        recording = await db.scalar(
            select(Recording).where(Recording.performance_id == performance_id)
        )
        assert recording is not None and recording.working_copy is not None
        kept = world.work_dir / recording.working_copy
        recording.source_instance_id = None
        await db.commit()
    kept.unlink()

    assert (await page(client, performance_id))["source_audio"] == {
        "kept": False,
        "downloadable": False,
        "refused": False,
    }
    r = await client.post(f"{PERFORMANCES}/{performance_id}/download")
    assert r.status_code == 409 and r.json()["code"] == "performance.not_downloadable"

    # A change republishes it, and nothing can download it again (#399): the render
    # says so, as before.
    r = await client.patch(f"{PERFORMANCES}/{performance_id}", json={"performer": "Synthetic B"})
    assert r.status_code == 200, r.text
    await settle(world, performance_id, PerformanceState.NEEDS_ATTENTION)
    jobs = await chain_jobs(engine, performance_id)
    render = [j for j in jobs if j.kind == RENDER][-1]
    assert render.error is not None and render.error["code"] == "pipeline.working_copy_missing"
    assert [j.kind for j in jobs].count(DOWNLOAD) == 1  # the first download only


def empty_work_dir(world: World) -> None:
    """Remove all the work directory holds, as restoring a backup that leaves out ``work/`` does."""
    for entry in world.work_dir.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


@pytest.mark.ffmpeg
async def test_a_set_restored_without_its_working_copy_is_downloaded_again_when_it_is_republished(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """HA-4, OPS-4, #399: after a restore that leaves out the work directory, a change to a
    set downloads its recording again by itself and publishes the change, with no action
    from the user. A set that nobody changes is not downloaded."""
    changed, untouched = await publish(world, WARM_UP, OPENING)
    renditions = set(await files_of(engine, changed))
    source = await world.source()
    downloaded = len(source.downloads)
    empty_work_dir(world)
    before = max(j.id for j in await chain_jobs(engine, changed))
    assert (await page(client, changed))["source_audio"] == {
        "kept": False,
        "downloadable": True,
        "refused": False,
    }

    r = await client.patch(f"{PERFORMANCES}/{changed}", json={"performer": "Synthetic B"})
    assert r.status_code == 200, r.text
    await settle(world, changed, PerformanceState.PUBLISHED)

    new = [j for j in await chain_jobs(engine, changed) if j.id > before]
    assert [(j.kind, j.status) for j in new] == [
        (kind, JobStatus.SUCCEEDED) for kind in DOWNLOAD_AGAIN
    ]
    assert source.downloads[downloaded:] == [WARM_UP]
    async with AsyncSession(engine) as db:
        said = (await db.scalars(select(JobLog.message).where(JobLog.job_id == new[0].id))).all()
    assert any("downloading it again from its source" in line for line in said), said
    body = await page(client, changed)
    assert body["attention"] is None
    assert body["source_audio"]["kept"] is True
    # The cover too: the download brought the source's thumbnail back before the plan.
    assert set(await files_of(engine, changed)) == renditions
    assert any(key.startswith("Synthetic B/") for key in library_files(world.root))
    assert (await page(client, untouched))["source_audio"]["kept"] is False


@pytest.mark.ffmpeg
async def test_a_restored_set_whose_source_has_gone_needs_attention_until_it_is_downloaded_again(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """#399: a restored set whose source item has gone is not downloaded: the download
    fails, and the set needs attention, naming it. Download again recovers it once the
    item is back."""
    (performance_id,) = await publish(world, WARM_UP)
    source = await world.source()
    recording = source._recordings[WARM_UP]
    source._recordings[WARM_UP] = recording.model_copy(update={"unavailable": True})
    empty_work_dir(world)

    r = await client.patch(f"{PERFORMANCES}/{performance_id}", json={"performer": "Synthetic B"})
    assert r.status_code == 200, r.text
    await settle(world, performance_id, PerformanceState.NEEDS_ATTENTION)
    body = await page(client, performance_id)
    assert body["attention"]["kind"] == DOWNLOAD
    assert body["attention"]["status"] == "failed"
    assert body["source_audio"] == {"kept": False, "downloadable": True, "refused": False}
    download = [j for j in await chain_jobs(engine, performance_id) if j.kind == DOWNLOAD][-1]
    assert download.error is not None and download.error["code"] == "source.unavailable"
    assert download.progress is not None and download.progress["message"] == AGAIN_MESSAGE

    source._recordings[WARM_UP] = recording
    r = await client.post(f"{PERFORMANCES}/{performance_id}/download")
    assert r.status_code == 202, r.text
    await settle(world, performance_id, PerformanceState.PUBLISHED)
    body = await page(client, performance_id)
    assert body["attention"] is None
    assert body["source_audio"]["kept"] is True
    assert any(key.startswith("Synthetic B/") for key in library_files(world.root))


# ---------------------------------------------------------------- REC-9


async def test_the_scheduled_check_is_off_until_it_is_turned_on(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    url = f"{LIBRARIES}/{world.library_id}/check-schedule"
    r = await client.get(url)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "enabled": False,
        "schedule": None,
        "next_run_at": None,
        "last_run_at": None,
    }

    r = await client.put(url, json={"enabled": True, "preset": "daily", "timezone": "UTC"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True
    assert body["schedule"]["preset"] == "daily"
    assert body["next_run_at"] == body["schedule"]["upcoming"][0]

    # The scheduler's tick queues a check of the library when it is due.
    due = dt.datetime.fromisoformat(body["next_run_at"]) + dt.timedelta(seconds=1)
    runs = await Scheduler(engine, world.backend).tick(due)
    assert len(runs) == 1
    async with AsyncSession(engine) as db:
        job = await db.scalar(select(Job).where(Job.kind == CHECK))
        assert job is not None
        assert (job.library_id, job.performance_id) == (world.library_id, None)

    r = await client.put(url, json={"enabled": False, "cron": "30 2 * * 1", "timezone": "UTC"})
    assert r.status_code == 200, r.text
    assert (r.json()["enabled"], r.json()["next_run_at"]) == (False, None)
    assert await count(engine, Schedule, Schedule.kind == CHECK) == 1

    r = await client.put(url, json={"enabled": True, "cron": "not a cron", "timezone": "UTC"})
    assert r.status_code == 422, r.text


async def test_a_deleted_performance_is_not_checked_or_republished(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    performance_id = await world.add(WARM_UP)
    async with AsyncSession(engine) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None
        performance.state = PerformanceState.DELETED
        await db.commit()
    for path in ("check", "republish", "download"):
        r = await client.post(f"{PERFORMANCES}/{performance_id}/{path}")
        assert r.status_code == 409, (path, r.text)
        assert r.json()["code"] == "performance.deleted"


# ---------------------------------------------------------------- the trash (6.6)

ONE_PATH = "{performer}.m4a"  # every synthetic item here has the same performer


async def trash_it(client: httpx.AsyncClient, world: World, performance_id: int) -> None:
    r = await client.delete(f"{PERFORMANCES}/{performance_id}")
    assert r.status_code == 202, r.text
    worker = make_worker(world)
    await worker.start()
    try:
        await wait_for_job(world.engine, TRASH, JobStatus.SUCCEEDED, count=None)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


@pytest.mark.ffmpeg
async def test_a_new_performance_never_replaces_the_changed_file_a_deleted_one_left(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    """#269's point 1: a deleted performance's path is free, but not its changed file (REC-4)."""
    r = await client.patch(f"{LIBRARIES}/{world.library_id}", json={"path_layout": ONE_PATH})
    assert r.status_code == 200, r.text
    (first,) = await publish(world, WARM_UP)
    audio = (await files_of(engine, first))["audio"]
    alter(world.root, audio.key)  # changed outside Boardtape: the trash leaves it where it is
    theirs = library_files(world.root)[audio.key]
    await trash_it(client, world, first)
    left = (await files_of(engine, first))["audio"]
    assert (left.status, left.trash_key) == (FileStatus.TRASHED, None)

    second = await world.add(OPENING)  # the same path as the first's
    await settle(world, second, PerformanceState.NEEDS_ATTENTION)

    assert library_files(world.root) == {audio.key: theirs}  # nothing else written either
    async with AsyncSession(engine) as db:
        failed = await db.scalar(
            select(Job).where(
                Job.kind == PUBLISH,
                Job.performance_id == second,
                Job.status == JobStatus.FAILED,
            )
        )
        assert failed is not None and failed.error is not None
        assert failed.error["code"] == "publish.changed_outside"
        assert (
            f"not published by Boardtape: the audio file at {audio.key!r}"
            in (failed.error["message"])
        )
    # The first's row is not the second's: confirming cannot take the file.
    r = await republish(client, second, [left.id])
    assert r.status_code == 422, r.text


@pytest.mark.ffmpeg
async def test_nothing_is_checked_or_repaired_while_a_restore_is_stopped(
    client: httpx.AsyncClient, world: World, engine: AsyncEngine
):
    (performance_id,) = await publish(world, WARM_UP)
    audio = (await files_of(engine, performance_id))["audio"]
    await trash_it(client, world, performance_id)
    foreign = world.root / audio.key
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_bytes(b"someone else's synthetic audio")
    r = await client.post(f"{PERFORMANCES}/{performance_id}/restore")
    assert r.status_code == 202, r.text
    (failed,) = await run_until(world, RESTORE, JobStatus.FAILED)

    # Its audio file is still in the trash; the file at its path is not its own.
    for path in ("check", "republish", "download"):
        r = await client.post(f"{PERFORMANCES}/{performance_id}/{path}")
        assert r.status_code == 409, (path, r.text)
        assert r.json()["code"] == "performance.restoring"
    job = await check(client, world)
    assert job.result is not None
    assert job.result["publications"] == {"checked": 0, "skipped": {"restoring": 1}}
    assert foreign.read_bytes() == b"someone else's synthetic audio"

    foreign.unlink()
    await world.backend.retry(failed.id)
    await run_until(world, RESTORE, JobStatus.SUCCEEDED)
    job = await check(client, world, performance_id)
    assert job.result is not None
    assert job.result["counts"]["unchanged"] == len(await files_of(engine, performance_id))


async def test_checking_a_missing_library_or_performance_is_not_found(client: httpx.AsyncClient):
    assert (await client.post(f"{LIBRARIES}/987654/check")).status_code == 404
    assert (await client.post(f"{PERFORMANCES}/987654/check")).status_code == 404
    assert (await client.get(f"{LIBRARIES}/987654/check-schedule")).status_code == 404


def test_a_refused_publish_names_each_file_and_says_what_to_do():
    error = ChangedOutside(
        [("cover", "A/B/cover.jpg")],
        [("audio", "A/B/set.m4a"), ("cue", "A/B/set.cue")],
        performance_id=7,
    )
    assert error.message == (
        "Performance 7 was not published, so as not to overwrite files changed outside "
        "Boardtape: the cover at 'A/B/cover.jpg'; and not published by Boardtape: the audio "
        "file at 'A/B/set.m4a'; the CUE sheet at 'A/B/set.cue'."
    )
    assert error.hint == (
        "Move 'A/B/set.m4a' and 'A/B/set.cue' out of the library, or rename them, then retry "
        "this job. To keep 'A/B/cover.jpg', move it out of the library, then retry this job; "
        "to replace it with Boardtape's version, confirm on the performance's page and "
        "republish."
    )
    assert (error.changed, error.foreign) == (["A/B/cover.jpg"], ["A/B/set.m4a", "A/B/set.cue"])

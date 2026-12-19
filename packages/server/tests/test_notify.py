# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The notify job (work package 6.1): PLY-1, PLY-2, PIPE-2 and REC-5.

End to end through the real worker and pipeline, with the SDK's fake player
(``FakePlayer``, as ``pipeline_harness.LogPlayer``) as each of the library's
player targets: a burst of publications causes one notification per player;
a failing player leaves its publications published; a player that may be
retried is told again; a publish that changed nothing notifies no one. The
kills of the server during the notify step are in ``test_pipeline_faults.py``.

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. Those that publish need ffmpeg and ffprobe. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from pipeline_harness import (
    CLOSING,
    OPENING,
    WARM_UP,
    World,
    clear,
    make_instances,
    make_worker,
    make_world,
    wait_for,
    wait_for_job,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api.v1.performances import (
    _failed_steps as failed_steps,  # pyright: ignore[reportPrivateUsage]
)
from boardtape.api.v1.performances import (
    _publication as publication_out,  # pyright: ignore[reportPrivateUsage]
)
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Delivery,
    DeliveryStatus,
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PlayerTarget,
    PluginInstance,
    PluginKind,
    Publication,
    PublicationFile,
    utcnow,
)
from boardtape.jobs import Backoff
from boardtape.pipeline import notify
from boardtape.pipeline.core import PLAN, PUBLISH, RENDER, enqueue_chain
from boardtape.pipeline.notify import NOTIFY, NotifyFailed, notify_key, queue_notify
from boardtape.plugins.instances import PluginInstances
from boardtape_sdk import NotifyResult, PublishedChange, PublishedEvent

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'notify.db'}"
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


async def deliveries(engine: AsyncEngine) -> list[Delivery]:
    async with AsyncSession(engine) as db:
        return list((await db.scalars(select(Delivery).order_by(Delivery.id))).all())


async def notify_jobs(engine: AsyncEngine) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list((await db.scalars(select(Job).where(Job.kind == NOTIFY))).all())


async def published_keys(engine: AsyncEngine, performance_id: int) -> dict[str, str]:
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
    return {row.rendition: row.key for row in rows}


async def publish(world: World, *items: str) -> list[int]:
    """Publish ``items`` with a worker that runs every job but the notify job."""
    worker = make_worker(world, without=frozenset({NOTIFY}))
    await worker.start()
    try:
        performance_ids = [await world.add(item) for item in items]
        for performance_id in performance_ids:
            await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    finally:
        await worker.stop(dt.timedelta(seconds=2))
    return performance_ids


async def run_notify_jobs(world: World, *statuses: str, count: int = 1) -> list[Job]:
    worker = make_worker(world)
    await worker.start()
    try:
        return await wait_for_job(world.engine, NOTIFY, *statuses, count=count)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def republish(world: World, performance_id: int) -> None:
    worker = make_worker(world)
    await worker.start()
    try:
        await enqueue_chain(
            world.backend, performance_id=performance_id, library_id=world.library_id,
            kinds=(PLAN, RENDER, PUBLISH), after=None, created_by=None,
        )  # fmt: skip
        await asyncio.sleep(0.2)
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
        await asyncio.sleep(0.5)  # longer than the debounce: a notify job would have run
        await wait_for_job(
            world.engine, NOTIFY, JobStatus.SUCCEEDED, count=len(await notify_jobs(world.engine))
        )
    finally:
        await worker.stop(dt.timedelta(seconds=2))


# ---------------------------------------------------------------- PLY-1: batching


@pytest.mark.ffmpeg
async def test_a_burst_of_publications_causes_one_notification_per_player(world: World):
    first = await world.add_player("Synthetic Player One")
    second = await world.add_player("Synthetic Player Two")
    performance_ids = await publish(world, WARM_UP, CLOSING, OPENING)

    # Three publications, one notify job waiting for them all.
    (job,) = await notify_jobs(world.engine)
    assert job.status == JobStatus.QUEUED and job.library_id == world.library_id
    assert job.performance_id is None  # about the library, not a performance
    assert job.dedupe_key == notify_key(world.library_id)
    held = await deliveries(world.engine)
    assert len(held) == 6 and {d.status for d in held} == {DeliveryStatus.PENDING}

    (job,) = await run_notify_jobs(world, JobStatus.SUCCEEDED)
    assert job.result == {"delivered": 6, "players": 2}
    for player_id in (first, second):
        player = await world.player(player_id)
        (batch,) = player.batches  # one notification, with every change in order
        assert [change.event for change in batch] == [PublishedEvent.CREATED] * 3
        assert [change.storage_id for change in batch] == [str(world.storage_instance_id)] * 3
        expected = [await published_keys(world.engine, pid) for pid in performance_ids]
        by_audio = sorted(expected, key=lambda paths: paths["audio"])
        assert sorted((c.paths for c in batch), key=lambda paths: paths["audio"]) == by_audio
    done = await deliveries(world.engine)
    assert {(d.status, d.job_id) for d in done} == {(DeliveryStatus.DELIVERED, job.id)}
    assert all(d.attempted_at is not None and d.retryable is None for d in done)


async def test_publishes_during_the_debounce_share_its_job_and_one_behind_a_running_job_follows_it(
    world: World,
):
    first = await queue_notify(world.backend, library_id=world.library_id)
    again = await queue_notify(world.backend, library_id=world.library_id)
    assert again.id == first.id and again.status == JobStatus.QUEUED
    assert first.run_after - first.created_at >= notify.DEFAULT_DEBOUNCE - dt.timedelta(seconds=1)

    # Once it runs, it may have claimed its rows already: a publish then queues another.
    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(update(Job).where(Job.id == first.id).values(run_after=utcnow()))
    leased = await world.backend.lease("synthetic", kinds=[NOTIFY])
    assert leased is not None and leased.job.id == first.id
    follow_up = await queue_notify(world.backend, library_id=world.library_id)
    assert follow_up.id != first.id and follow_up.status == JobStatus.QUEUED
    assert follow_up.dedupe_key == notify_key(world.library_id, after=first.id)
    assert (await queue_notify(world.backend, library_id=world.library_id)).id == follow_up.id


async def test_a_change_waits_until_its_publication_is_published_again(world: World):
    """A row recorded by a publish that has not yet written its files is not sent."""
    player_id = await world.add_player()
    before = utcnow() - dt.timedelta(minutes=1)
    async with AsyncSession(world.engine, expire_on_commit=False) as db:
        performance = Performance(library_id=world.library_id, title="Synthetic Set")
        db.add(performance)
        await db.flush()
        publication = Publication(
            library_id=world.library_id, performance_id=performance.id, published_at=before
        )
        db.add(publication)
        await db.flush()
        change = PublishedChange(
            event=PublishedEvent.UPDATED,
            publication_id=str(publication.id),
            storage_id=str(world.storage_instance_id),
            paths={"audio": "Synthetic/Set.m4a"},
        )
        await notify.record_change(
            db, library_id=world.library_id, publication_id=publication.id, change=change
        )
        await db.commit()
    job = await queue_notify(world.backend, library_id=world.library_id, debounce=dt.timedelta(0))
    claim = notify._claim  # pyright: ignore[reportPrivateUsage]

    assert await claim(world.engine, world.library_id, job.id) == []
    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(
            update(Publication)
            .where(Publication.id == publication.id)
            .values(published_at=utcnow())
        )
    (batch,) = await claim(world.engine, world.library_id, job.id)
    assert batch.player_instance_id == player_id and batch.changes == (change,)


# ---------------------------------------------------------------- PLY-2, PIPE-2: failure


@pytest.mark.ffmpeg
async def test_a_failing_player_leaves_its_publications_published(world: World):
    failing = await world.add_player("Synthetic Failing Player")
    healthy = await world.add_player("Synthetic Healthy Player")
    (await world.player(failing)).results.append(
        NotifyResult(delivered=False, detail="Synthetic refusal.")
    )
    (performance_id,) = await publish(world, WARM_UP)
    async with AsyncSession(world.engine) as db:
        published = await db.scalar(
            select(Publication.published_at).where(Publication.performance_id == performance_id)
        )

    (job,) = await run_notify_jobs(world, JobStatus.FAILED)
    assert job.attempts == 1  # not retryable: the player said so
    assert job.error is not None and job.error["code"] == "player.notify_failed"
    assert job.error["retryable"] is False
    assert "Synthetic Failing Player" in job.error["message"]

    # The publication is as published, and the performance too (PIPE-2).
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None and performance.state == PerformanceState.PUBLISHED
        assert await failed_steps(db, [performance_id]) == {}
        out, problems = await publication_out(db, performance_id)
    assert out is not None and out.published_at == published
    # The result is recorded on the publication (PLY-2), as the page shows it (ARC-5).
    assert {(d.player_name, d.status, d.detail) for d in out.deliveries} == {
        ("Synthetic Failing Player", DeliveryStatus.FAILED, "Synthetic refusal."),
        ("Synthetic Healthy Player", DeliveryStatus.DELIVERED, "recorded 1 change(s)"),
    }
    assert [(p.code, p.items, p.message) for p in problems] == [
        ("notification_failed", ["Synthetic Failing Player"], "Synthetic refusal.")
    ]
    assert len((await world.player(healthy)).batches) == 1


@pytest.mark.ffmpeg
async def test_a_player_that_may_be_retried_is_told_again_and_only_it(world: World):
    flaky = await world.add_player("Synthetic Flaky Player")
    healthy = await world.add_player("Synthetic Healthy Player")
    (await world.player(flaky)).results.append(
        NotifyResult(delivered=False, detail="Synthetic busy.", retryable=True, retry_after_ms=300)
    )
    await publish(world, WARM_UP)

    (job,) = await run_notify_jobs(world, JobStatus.SUCCEEDED)
    assert job.attempts == 2
    flaky_batches = (await world.player(flaky)).batches
    assert len(flaky_batches) == 2 and flaky_batches[0] == flaky_batches[1]
    assert len((await world.player(healthy)).batches) == 1  # delivered once: not sent again
    assert {d.status for d in await deliveries(world.engine)} == {DeliveryStatus.DELIVERED}


def test_the_worker_waits_as_long_as_the_player_asked():
    backoff = Backoff(first=dt.timedelta(seconds=1), jitter=0)
    asked = NotifyFailed("Synthetic busy.", retryable=True, retry_after_ms=90_000)
    assert backoff.delay(1, error=asked) == dt.timedelta(seconds=90)
    assert backoff.delay(1, error=NotifyFailed("Synthetic.")) == dt.timedelta(seconds=1)


@pytest.mark.ffmpeg
async def test_a_disabled_player_fails_its_deliveries_without_a_call(world: World):
    player_id = await world.add_player("Synthetic Disabled Player")
    await publish(world, WARM_UP)
    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(
            update(PluginInstance).where(PluginInstance.id == player_id).values(enabled=False)
        )
    (job,) = await run_notify_jobs(world, JobStatus.FAILED)
    (delivery,) = await deliveries(world.engine)
    assert (
        delivery.status == DeliveryStatus.FAILED and delivery.detail == "The instance is disabled."
    )
    assert job.error is not None and job.error["code"] == "player.notify_failed"


# ---------------------------------------------------------------- REC-5: nothing changed


@pytest.mark.ffmpeg
async def test_a_publish_that_changed_nothing_notifies_no_one(world: World):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    await run_notify_jobs(world, JobStatus.SUCCEEDED)

    await republish(world, performance_id)
    assert len(await notify_jobs(world.engine)) == 1
    assert len(await deliveries(world.engine)) == 1
    assert len((await world.player(player_id)).batches) == 1


@pytest.mark.ffmpeg
async def test_a_publication_that_moved_tells_players_the_old_and_the_new_keys(world: World):
    player_id = await world.add_player()
    (performance_id,) = await publish(world, WARM_UP)
    await run_notify_jobs(world, JobStatus.SUCCEEDED)
    old = await published_keys(world.engine, performance_id)

    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(
            update(Library)
            .where(Library.id == world.library_id)
            .values(path_layout="Moved/{performer} - {title}.m4a")
        )
    await republish(world, performance_id)
    new = await published_keys(world.engine, performance_id)
    assert new != old

    (_, (moved,)) = (await world.player(player_id)).batches
    assert moved.event == PublishedEvent.MOVED
    assert moved.paths == new and moved.previous_paths == old


@pytest.mark.ffmpeg
async def test_a_library_with_no_players_queues_no_notify_job(world: World):
    await publish(world, WARM_UP)
    await asyncio.sleep(0.5)
    assert await notify_jobs(world.engine) == []
    assert await deliveries(world.engine) == []


async def test_a_player_target_is_a_row_of_player_targets(world: World):
    """``record_change`` writes one row per target, and none for a player that is not one."""
    target = await world.add_player("Synthetic Target")
    async with AsyncSession(world.engine, expire_on_commit=False) as db:
        db.add(PluginInstance(kind=PluginKind.PLAYER, plugin="fake", name="Synthetic Other"))
        performance = Performance(library_id=world.library_id, title="Synthetic Set")
        db.add(performance)
        await db.flush()
        publication = Publication(library_id=world.library_id, performance_id=performance.id)
        db.add(publication)
        await db.flush()
        change = PublishedChange(
            event=PublishedEvent.CREATED,
            publication_id=str(publication.id),
            storage_id=str(world.storage_instance_id),
        )
        added = await notify.record_change(
            db, library_id=world.library_id, publication_id=publication.id, change=change
        )
        await db.commit()
        targets = (await db.scalars(select(PlayerTarget.player_instance_id))).all()
    assert added == 1 and list(targets) == [target]
    (row,) = await deliveries(world.engine)
    assert row.player_instance_id == target and row.event == PublishedEvent.CREATED
    assert PublishedChange.model_validate(row.change) == change

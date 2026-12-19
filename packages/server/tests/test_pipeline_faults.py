# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""S4 and PIPE-5: kill the server at each pipeline step, restart it, get the same result.

Each case first publishes the fake source's warm-up set into a reference
library, in this process, without interruption. Then a server process
(``_pipeline_child.py``) runs the same pipeline into a second library and
kills itself with SIGKILL at one point: after each step's work but before its
job is recorded, and in the middle of the download, the render and the
publish. While it is dead, no file in the library may be partial: every
visible file is one the uninterrupted run published, byte for byte (PUB-2).
A second server process, the restart, then takes over once the dead one's
lease has run out, and must end with exactly the reference's files, recorded
with their hashes, and every job succeeded.

Only the killed server's leases are short, so that the restart takes over
soon. The restart's own leases are the server's default: a one-second lease
would run out whenever a CI runner stalled for a second, and the restart
would then run its step a second time.

A kill during a job's last attempt (bug #167) leaves no attempt to re-run:
the restart fails the job with ``job.lease_expired`` once its lease has run
out, and the performance must then need attention, naming that step. A kill
while the job is being cancelled ends it cancelled, and the performance needs
attention, naming it as cancelled, as an operator's cancel leaves it (work
package 6.9).

A temporary file that a kill in the middle of a write leaves is hidden
(``.<name>.<random>.<owner>.boardtape-tmp``), so nobody sees it, and the
staging sweep (work package 4.6) removes it once the restart has taken the
killed attempt's lease over (PUB-10).

The library has a player target, the SDK's fake player, which writes what it
is told to a file: wherever the kill comes, the restart tells it of the
publication once. A kill in the notify step itself (work package 6.1) never
changes the performance or its publication (PIPE-2): the restart tells the
player again if its result was not yet recorded, so a notification is
delivered at least once, and a kill in the notify job's last attempt fails
the job alone, leaving its delivery for the library's next notify job.

Runs on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names
one. Needs ffmpeg and ffprobe. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import signal
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from pipeline_harness import (
    CLOSING,
    WARM_UP,
    World,
    clear,
    hidden_files,
    library_files,
    logged_batches,
    make_instances,
    make_worker,
    make_world,
    reopen,
    wait_for,
    wait_for_job,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api.v1.performances import AttentionStep
from boardtape.api.v1.performances import (
    _attention as attention_of,  # pyright: ignore[reportPrivateUsage]
)
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Delivery,
    DeliveryStatus,
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    Publication,
    PublicationFile,
)
from boardtape.jobs.backend import DEFAULT_LEASE
from boardtape.pipeline.core import CHAIN, DOWNLOAD, STATE_DURING
from boardtape.pipeline.notify import NOTIFY
from boardtape.pipeline.sweep import sweep_staging
from boardtape.storage.atomic import tmp_owner

pytestmark = pytest.mark.ffmpeg

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
CHILD = Path(__file__).parent / "_pipeline_child.py"
#: How long the killed server's leases last: a restart takes over its job this soon.
LEASE_SECONDS = 1.0
#: How long the restart's leases last: the server's default, so that a runner
#: that stalls for a second does not take the restart's own attempt from it.
RESTART_LEASE_SECONDS = DEFAULT_LEASE.total_seconds()

#: Every point the server is killed at: after each step, and inside the long ones.
KILL_POINTS = [
    *(f"{kind}:after" for kind in CHAIN),
    "pipeline.download:during",
    "pipeline.render:during",
    "pipeline.publish:during",
    "pipeline.publish:between",
]


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'faults.db'}"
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


async def reference(engine: AsyncEngine, tmp_path: Path) -> dict[str, str]:
    """The warm-up set published without interruption: its library's files and hashes."""
    async with httpx.AsyncClient() as http:
        instances = make_instances(http)
        world = await make_world(
            engine, instances, tmp_path / "reference", tmp_path / "work-reference",
            name="Reference",
        )  # fmt: skip
        worker = make_worker(world)
        await worker.start()
        try:
            performance_id = await world.add(WARM_UP)
            await wait_for(engine, performance_id, PerformanceState.PUBLISHED)
        finally:
            await worker.stop(dt.timedelta(seconds=2))
            await instances.aclose()
    return library_files(world.root)


async def server(world: World, database_url: str, tmp_path: Path, **spec: object):
    """Start a server process for ``world``'s library."""
    body = {
        "database_url": database_url,
        "root": str(world.root),
        "work_dir": str(world.work_dir),
        "library_id": world.library_id,
        "source_instance_id": world.source_instance_id,
        "storage_instance_id": world.storage_instance_id,
        "lease": LEASE_SECONDS,
        "killed_at": str(tmp_path / "killed-at"),
        **spec,
    }
    return await asyncio.create_subprocess_exec(
        sys.executable, str(CHILD), json.dumps(body), env={**os.environ}
    )


async def restart(world: World, database_url: str, tmp_path: Path):
    """Start the server process that takes over from a killed one."""
    return await server(world, database_url, tmp_path, owner="rescuer", lease=RESTART_LEASE_SECONDS)


async def jobs_of(engine: AsyncEngine, performance_id: int) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list(
            (
                await db.scalars(
                    select(Job).where(Job.performance_id == performance_id).order_by(Job.id)
                )
            ).all()
        )


@pytest.mark.parametrize("point", KILL_POINTS)
async def test_a_server_killed_at_any_point_restarts_to_the_same_published_result(
    engine: AsyncEngine, database_url: str, tmp_path: Path, point: str
):
    expected = await reference(engine, tmp_path)
    assert len(expected) == 2  # the audio and its cover

    async with httpx.AsyncClient() as http:
        instances = make_instances(http)
        world = await make_world(
            engine, instances, tmp_path / "library", tmp_path / "work", name="Faulty"
        )
        await instances.aclose()
    told = tmp_path / "player.log"
    await world.add_player(log=told)
    performance_id = await world.add(WARM_UP)

    # The server dies at the point.
    victim = await server(world, database_url, tmp_path, kill=point, owner="victim")
    returncode = await asyncio.wait_for(victim.wait(), 120)
    assert returncode == -signal.SIGKILL, f"the server exited with {returncode}"
    assert (tmp_path / "killed-at").read_text() == point

    # Nothing visible in the library is partial: each file is complete or absent.
    seen = library_files(world.root)
    assert {key: expected.get(key) for key in seen} == seen
    left = hidden_files(world.root)
    assert all(name.endswith(".boardtape-tmp") for name in left)
    if point == "pipeline.publish:during":  # half the audio, staged under the attempt's lease
        assert len(left) == 1 and tmp_owner(Path(left[0]).name) is not None

    # The restart ends where an uninterrupted run would.
    rescuer = await restart(world, database_url, tmp_path)
    try:
        await wait_for(engine, performance_id, PerformanceState.PUBLISHED, within=120)
        await wait_for_job(engine, NOTIFY, JobStatus.SUCCEEDED, count=None, within=120)
    finally:
        rescuer.send_signal(signal.SIGTERM)
        await asyncio.wait_for(rescuer.wait(), 60)

    assert library_files(world.root) == expected
    # The player was told of the publication once, with its keys (PLY-1).
    ((change,),) = logged_batches(told)
    assert change["event"] == "publication.created"
    assert set(change["paths"].values()) == set(expected)
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
    assert {row.key: row.content_hash for row in rows} == expected
    jobs = await jobs_of(engine, performance_id)
    assert [job.kind for job in jobs] == list(CHAIN)  # no step was queued twice
    assert all(job.status == JobStatus.SUCCEEDED for job in jobs)
    killed = next(job for job in jobs if job.kind == point.split(":")[0])
    assert killed.attempts == 2  # the killed attempt, then the restart's

    # PUB-10: the staging sweep, which every start runs, removes what the kill
    # left: the killed attempt's lease is gone. The published files stay.
    async with httpx.AsyncClient() as http:
        instances = make_instances(http)
        try:
            swept = await sweep_staging(
                engine, instances, world.work_dir, now=dt.datetime.now(dt.UTC)
            )
        finally:
            await instances.aclose()
    assert {world.root / name for name in left} <= set(swept.files)
    assert hidden_files(world.root) == []
    assert library_files(world.root) == expected
    assert not any(name.endswith(".boardtape-tmp") for _, _, names in os.walk(world.work_dir)
                   for name in names)  # fmt: skip


async def kill_server(world: World, database_url: str, tmp_path: Path, point: str) -> None:
    victim = await server(world, database_url, tmp_path, kill=point, owner="victim")
    returncode = await asyncio.wait_for(victim.wait(), 120)
    assert returncode == -signal.SIGKILL, f"the server exited with {returncode}"
    assert (tmp_path / "killed-at").read_text() == point


async def restart_until(
    engine: AsyncEngine,
    world: World,
    database_url: str,
    tmp_path: Path,
    performance_id: int,
    state: str,
) -> Performance:
    """Start a server process again, and wait until the performance is in ``state``."""
    rescuer = await restart(world, database_url, tmp_path)
    try:
        return await wait_for(engine, performance_id, state, within=120)
    finally:
        rescuer.send_signal(signal.SIGTERM)
        await asyncio.wait_for(rescuer.wait(), 60)


async def faulty_world(engine: AsyncEngine, tmp_path: Path) -> World:
    async with httpx.AsyncClient() as http:
        instances = make_instances(http)
        world = await make_world(
            engine, instances, tmp_path / "library", tmp_path / "work", name="Faulty"
        )
        await instances.aclose()
    return world


@pytest.mark.parametrize(
    "point", ["pipeline.ingest:after", "pipeline.download:during", "pipeline.render:during"]
)
async def test_a_server_killed_in_a_step_s_last_attempt_leaves_it_needing_attention(
    engine: AsyncEngine, database_url: str, tmp_path: Path, point: str
):
    world = await faulty_world(engine, tmp_path)
    performance_id = await world.add(WARM_UP)
    kind = point.split(":")[0]

    await kill_server(world, database_url, tmp_path, point)
    killed = next(job for job in await jobs_of(engine, performance_id) if job.kind == kind)
    assert killed.status == JobStatus.RUNNING and killed.attempts == 1
    async with AsyncSession(engine) as db:
        performance = await db.get(Performance, performance_id)
    assert performance is not None and performance.state == STATE_DURING[kind]
    # The attempt that died was its job's last.
    async with AsyncSession(engine) as db, db.begin():
        await db.execute(update(Job).where(Job.id == killed.id).values(max_attempts=1))

    performance = await restart_until(
        engine, world, database_url, tmp_path, performance_id, PerformanceState.NEEDS_ATTENTION
    )
    jobs = await jobs_of(engine, performance_id)
    killed = next(job for job in jobs if job.kind == kind)
    assert killed.status == JobStatus.FAILED and killed.attempts == 1  # not run again
    assert killed.error is not None and killed.error["code"] == "job.lease_expired"
    # The steps after it wait for a retry, as after any failure.
    after = jobs[jobs.index(killed) + 1 :]
    assert after and {job.status for job in after} == {JobStatus.QUEUED}
    # What the Archive and the performance page show: the step, linked to its job (PIPE-1).
    async with AsyncSession(engine) as db:
        attention = await attention_of(db, [performance_id])
    assert attention == {
        performance_id: AttentionStep(job_id=killed.id, kind=kind, status="failed")
    }


async def test_a_server_killed_while_its_step_is_cancelling_ends_it_cancelled(
    engine: AsyncEngine, database_url: str, tmp_path: Path
):
    world = await faulty_world(engine, tmp_path)
    performance_id = await world.add(WARM_UP)

    await kill_server(world, database_url, tmp_path, f"{DOWNLOAD}:during")
    download = next(j for j in await jobs_of(engine, performance_id) if j.kind == DOWNLOAD)
    cancelling = await world.backend.cancel(download.id)
    assert cancelling is not None and cancelling.status == JobStatus.CANCELLING

    # As an operator's cancel leaves it (test_pipeline.py): needs attention, naming the
    # cancelled step (PIPE-1, work package 6.9), in the transaction that cancelled it.
    performance = await restart_until(
        engine, world, database_url, tmp_path, performance_id, PerformanceState.NEEDS_ATTENTION
    )
    assert performance.state == PerformanceState.NEEDS_ATTENTION
    jobs = {job.kind: job for job in await jobs_of(engine, performance_id)}
    assert jobs[DOWNLOAD].status == JobStatus.CANCELLED and jobs[DOWNLOAD].attempts == 1
    assert {jobs[kind].status for kind in CHAIN[2:]} == {JobStatus.CANCELLED}
    async with AsyncSession(engine) as db:
        attention = await attention_of(db, [performance_id])
    assert attention == {
        performance_id: AttentionStep(job_id=download.id, kind=DOWNLOAD, status="cancelled")
    }


# ---------------------------------------------------------------- the notify step (6.1)


async def published_at(engine: AsyncEngine, performance_id: int) -> dt.datetime | None:
    async with AsyncSession(engine) as db:
        return await db.scalar(
            select(Publication.published_at).where(Publication.performance_id == performance_id)
        )


async def notify_jobs(engine: AsyncEngine) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list(
            (await db.scalars(select(Job).where(Job.kind == NOTIFY).order_by(Job.id))).all()
        )


async def deliveries(engine: AsyncEngine) -> list[Delivery]:
    async with AsyncSession(engine) as db:
        return list((await db.scalars(select(Delivery).order_by(Delivery.id))).all())


async def assert_still_published(engine: AsyncEngine, performance_id: int, at: object) -> None:
    """PIPE-2: the performance, its publication and its steps are as the publish left them."""
    async with AsyncSession(engine) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None and performance.state == PerformanceState.PUBLISHED
        assert await attention_of(db, [performance_id]) == {}
    assert await published_at(engine, performance_id) == at
    jobs = await jobs_of(engine, performance_id)
    assert [job.kind for job in jobs] == list(CHAIN)
    assert all(job.status == JobStatus.SUCCEEDED for job in jobs)


@pytest.mark.parametrize("point", ["player.notify:during", "player.notify:after"])
async def test_a_server_killed_in_the_notify_step_notifies_on_restart_and_leaves_the_publication(
    engine: AsyncEngine, database_url: str, tmp_path: Path, point: str
):
    world = await faulty_world(engine, tmp_path)
    told = tmp_path / "player.log"
    await world.add_player(log=told)
    performance_id = await world.add(WARM_UP)

    await kill_server(world, database_url, tmp_path, point)
    (killed,) = await notify_jobs(engine)
    assert killed.status == JobStatus.RUNNING and killed.attempts == 1
    assert killed.performance_id is None
    before = logged_batches(told)
    assert len(before) == 1  # the player was told before the kill
    at = await published_at(engine, performance_id)
    assert at is not None
    await assert_still_published(engine, performance_id, at)

    rescuer = await restart(world, database_url, tmp_path)
    try:
        (job,) = await wait_for_job(engine, NOTIFY, JobStatus.SUCCEEDED, within=120)
    finally:
        rescuer.send_signal(signal.SIGTERM)
        await asyncio.wait_for(rescuer.wait(), 60)

    assert job.id == killed.id and job.attempts == 2
    if point == "player.notify:during":
        # Its result was not recorded: it is told again, at least once in all.
        assert logged_batches(told) == before * 2
    else:
        # Its result was recorded: the restart has nothing left to tell it.
        assert logged_batches(told) == before
    assert {(d.status, d.job_id) for d in await deliveries(engine)} == {
        (DeliveryStatus.DELIVERED, job.id)
    }
    await assert_still_published(engine, performance_id, at)


async def test_a_server_killed_in_the_notify_job_s_last_attempt_fails_the_job_alone(
    engine: AsyncEngine, database_url: str, tmp_path: Path
):
    world = await faulty_world(engine, tmp_path)
    told = tmp_path / "player.log"
    await world.add_player(log=told)
    performance_id = await world.add(WARM_UP)

    await kill_server(world, database_url, tmp_path, "player.notify:during")
    (killed,) = await notify_jobs(engine)
    at = await published_at(engine, performance_id)
    async with AsyncSession(engine) as db, db.begin():
        await db.execute(update(Job).where(Job.id == killed.id).values(max_attempts=1))

    rescuer = await restart(world, database_url, tmp_path)
    try:
        (job,) = await wait_for_job(engine, NOTIFY, JobStatus.FAILED, within=120)
    finally:
        rescuer.send_signal(signal.SIGTERM)
        await asyncio.wait_for(rescuer.wait(), 60)

    # The job failed as any job does when its lease runs out on its last
    # attempt; the pipeline's lease-expiry hook leaves it alone (PIPE-2).
    assert job.attempts == 1
    assert job.error is not None and job.error["code"] == "job.lease_expired"
    await assert_still_published(engine, performance_id, at)
    (delivery,) = await deliveries(engine)
    assert delivery.status == DeliveryStatus.PENDING and delivery.job_id == job.id

    # The library's next notify job adopts the delivery, and sends it with its own.
    async with httpx.AsyncClient() as http:
        instances = make_instances(http)
        world = reopen(
            engine, instances, world.root, world.work_dir, world.library_id,
            world.source_instance_id, world.storage_instance_id,
        )  # fmt: skip
        worker = make_worker(world)
        await worker.start()
        try:
            closing = await world.add(CLOSING)
            await wait_for(engine, closing, PerformanceState.PUBLISHED, within=120)
            failed, adopted = await wait_for_job(
                engine, NOTIFY, JobStatus.FAILED, JobStatus.SUCCEEDED, count=2, within=60
            )
        finally:
            await worker.stop(dt.timedelta(seconds=2))
            await instances.aclose()
    assert failed.id == job.id and adopted.status == JobStatus.SUCCEEDED
    first, second = logged_batches(told)
    assert second[0] == first[0] and len(second) == 2  # the adopted change, then the new one
    assert {(d.status, d.job_id) for d in await deliveries(engine)} == {
        (DeliveryStatus.DELIVERED, adopted.id)
    }
    await assert_still_published(engine, performance_id, at)

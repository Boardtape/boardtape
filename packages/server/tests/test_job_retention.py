# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Job retention: finished jobs and their logs go after 90 days (work package 3.5; ACT-7).

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. Time comes from a fake clock. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Table, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, JobLog, JobStatus, Library, Performance, PluginInstance
from boardtape.jobs import JOB_RETENTION, JobRetention, remove_expired_jobs
from boardtape.jobs import retention as retention_module

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
NOW = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.UTC)
OLD = NOW - JOB_RETENTION - dt.timedelta(days=1)  # finished 91 days ago
RECENT = NOW - JOB_RETENTION + dt.timedelta(days=1)  # finished 89 days ago
FINISHED = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
jobs = cast(Table, Job.__table__)
job_logs = cast(Table, JobLog.__table__)
libraries = cast(Table, Library.__table__)
performances = cast(Table, Performance.__table__)
plugin_instances = cast(Table, PluginInstance.__table__)


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'retention.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
    try:
        await migrate.upgrade_async(engine)
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(job_logs))
            await conn.execute(delete(jobs))
            await conn.execute(delete(performances))
            await conn.execute(delete(libraries))
            await conn.execute(delete(plugin_instances))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def library(engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        storage = (
            await conn.execute(
                insert(plugin_instances)
                .values(kind="storage", plugin="local", name="synthetic storage", config={})
                .returning(plugin_instances.c.id)
            )
        ).scalar_one()
        return (
            await conn.execute(
                insert(libraries)
                .values(name="Synthetic Library", storage_instance_id=storage)
                .returning(libraries.c.id)
            )
        ).scalar_one()


async def add_performance(engine: AsyncEngine, library: int) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                insert(performances)
                .values(library_id=library, title="Synthetic Set")
                .returning(performances.c.id)
            )
        ).scalar_one()


async def add_job(engine: AsyncEngine, *, finished: dt.datetime | None = OLD, **values: Any) -> int:
    """A job that finished at ``finished``, or an active one if ``finished`` is None.

    Each gets one log line.
    """
    status = values.setdefault(
        "status", JobStatus.SUCCEEDED if finished is not None else JobStatus.QUEUED
    )
    assert (status in FINISHED) == (finished is not None)
    created = values.setdefault("created_at", (finished or NOW) - dt.timedelta(hours=1))
    values.setdefault("kind", "synthetic.work")
    values.setdefault("run_after", created)
    values.setdefault("updated_at", finished or created)
    async with engine.begin() as conn:
        job_id = (
            await conn.execute(
                insert(jobs).values(finished_at=finished, **values).returning(jobs.c.id)
            )
        ).scalar_one()
        await conn.execute(
            insert(job_logs).values(
                job_id=job_id, attempt=1, level="info", message="Synthetic line.", logged_at=created
            )
        )
    return job_id


async def remaining(engine: AsyncEngine) -> set[int]:
    async with engine.connect() as conn:
        return set((await conn.execute(select(jobs.c.id))).scalars())


async def log_owners(engine: AsyncEngine) -> set[int]:
    async with engine.connect() as conn:
        return set((await conn.execute(select(job_logs.c.job_id))).scalars())


# ---------------------------------------------------------------- what goes


async def test_finished_jobs_go_with_their_logs_after_90_days(engine: AsyncEngine):
    old = [
        await add_job(engine, status=status, finished=OLD)
        for status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)
    ]
    recent = await add_job(engine, finished=RECENT)
    exactly = await add_job(engine, finished=NOW - JOB_RETENTION)
    assert await remove_expired_jobs(engine, now=NOW) == len(old)
    assert await remaining(engine) == {recent, exactly}
    assert await log_owners(engine) == {recent, exactly}


async def test_an_active_job_stays_however_old(engine: AsyncEngine):
    long_ago = NOW - dt.timedelta(days=400)
    queued = await add_job(engine, finished=None, created_at=long_ago)
    running = await add_job(
        engine,
        finished=None,
        status=JobStatus.RUNNING,
        created_at=long_ago,
        started_at=long_ago,
        lease_owner="host-a:1:00",
        lease_expires_at=long_ago,
    )
    assert await remove_expired_jobs(engine, now=NOW) == 0
    assert await remaining(engine) == {queued, running}


async def test_a_job_that_an_active_job_waits_on_stays(engine: AsyncEngine):
    waited_on = await add_job(engine, status=JobStatus.FAILED)
    waiting = await add_job(engine, finished=None, depends_on_id=waited_on)
    assert await remove_expired_jobs(engine, now=NOW) == 0
    assert await remaining(engine) == {waited_on, waiting}


async def test_a_job_that_only_finished_jobs_waited_on_goes(engine: AsyncEngine):
    dependency = await add_job(engine)
    dependent = await add_job(engine, finished=RECENT, depends_on_id=dependency)
    assert await remove_expired_jobs(engine, now=NOW) == 1
    assert await remaining(engine) == {dependent}
    async with engine.connect() as conn:
        link = await conn.scalar(select(jobs.c.depends_on_id).where(jobs.c.id == dependent))
    assert link is None


async def test_a_performance_keeps_its_latest_job_of_each_kind(engine: AsyncEngine, library: int):
    performance = await add_performance(engine, library)

    async def job(kind: str, days_ago: int) -> int:
        finished = OLD - dt.timedelta(days=days_ago)
        return await add_job(
            engine, finished=finished, kind=kind, performance_id=performance, library_id=library
        )

    older_download = await job("synthetic.download", 3)
    latest_download = await job("synthetic.download", 1)
    latest_publish = await job("synthetic.publish", 2)
    other_performance_job = await add_job(engine, library_id=library)
    assert await remove_expired_jobs(engine, now=NOW) == 2
    assert await remaining(engine) == {latest_download, latest_publish}
    assert older_download not in await log_owners(engine)
    assert other_performance_job not in await remaining(engine)

    # Once the performance is gone, so are the jobs it kept.
    async with engine.begin() as conn:
        await conn.execute(delete(performances).where(performances.c.id == performance))
    assert await remove_expired_jobs(engine, now=NOW) == 2
    assert await remaining(engine) == set()


async def test_an_active_job_of_the_kind_lets_the_older_finished_ones_go(
    engine: AsyncEngine, library: int
):
    performance = await add_performance(engine, library)
    old = await add_job(engine, kind="synthetic.download", performance_id=performance)
    active = await add_job(
        engine, finished=None, kind="synthetic.download", performance_id=performance
    )
    assert await remove_expired_jobs(engine, now=NOW) == 1
    assert old not in await remaining(engine)
    assert active in await remaining(engine)


async def test_jobs_go_in_batches(engine: AsyncEngine):
    for _ in range(5):
        await add_job(engine)
    kept = await add_job(engine, finished=RECENT)
    assert await remove_expired_jobs(engine, now=NOW, batch=2) == 5
    assert await remaining(engine) == {kept}
    async with engine.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(job_logs)) == 1


async def test_the_arguments_are_checked(engine: AsyncEngine):
    with pytest.raises(ValueError, match="aware"):
        await remove_expired_jobs(engine, now=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError, match="batch"):
        await remove_expired_jobs(engine, now=NOW, batch=0)
    with pytest.raises(ValueError, match="every"):
        JobRetention(engine, every=dt.timedelta(0))


# ---------------------------------------------------------------- running it


class FakeClock:
    """Now is ``now``; sleepers wake only when the test advances it."""

    def __init__(self, now: dt.datetime) -> None:
        self.now = now
        self.sleeps: list[float] = []
        self._wakers: list[tuple[dt.datetime, asyncio.Future[None]]] = []

    def __call__(self) -> dt.datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        waker = asyncio.get_running_loop().create_future()
        entry = (self.now + dt.timedelta(seconds=seconds), waker)
        self._wakers.append(entry)
        try:
            await waker
        finally:
            self._wakers.remove(entry)

    def advance(self, by: dt.timedelta) -> None:
        self.now += by
        for due, waker in list(self._wakers):
            if due <= self.now and not waker.done():
                waker.set_result(None)

    async def asleep(self) -> None:
        for _ in range(2000):
            if any(due > self.now for due, _ in self._wakers):
                return
            await asyncio.sleep(0.001)
        raise AssertionError("nothing went to sleep on the clock")


async def test_retention_runs_at_start_and_then_every_interval(engine: AsyncEngine):
    clock = FakeClock(NOW)
    first = await add_job(engine)
    retention = JobRetention(engine, clock=clock, every=dt.timedelta(hours=6))
    await retention.start()
    try:
        await clock.asleep()
        assert retention.running
        assert first not in await remaining(engine)
        assert clock.sleeps == [6 * 3600]

        # A job that turns 90 days old in the meantime goes at the next run.
        second = await add_job(engine, finished=NOW - JOB_RETENTION + dt.timedelta(hours=1))
        clock.advance(dt.timedelta(hours=6))
        await clock.asleep()
        assert second not in await remaining(engine)
    finally:
        await retention.stop()
    assert not retention.running
    await retention.stop()  # twice is fine


async def test_a_failed_run_is_logged_and_the_loop_goes_on(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    calls = 0
    real = retention_module.remove_expired_jobs

    async def flaky(engine: AsyncEngine, **kwargs: Any) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("synthetic database trouble")
        return await real(engine, **kwargs)

    monkeypatch.setattr(retention_module, "remove_expired_jobs", flaky)
    clock = FakeClock(NOW)
    job_id = await add_job(engine)
    retention = JobRetention(engine, clock=clock)
    with caplog.at_level(logging.ERROR, logger="boardtape.jobs.retention"):
        await retention.start()
        try:
            await clock.asleep()
            assert "Removing expired jobs failed" in caplog.text
            assert job_id in await remaining(engine)
            clock.advance(retention_module.RUN_EVERY)
            await clock.asleep()
            assert job_id not in await remaining(engine)
        finally:
            await retention.stop()
    with pytest.raises(RuntimeError, match="already"):
        await retention.start()
        await retention.start()
    await retention.stop()

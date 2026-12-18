# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The scheduler tick (ADR-0002, work package 3.4, SUB-1 and SUB-6).

The heart of it is SUB-6: after an outage, a schedule that missed many run
times gets one catch-up run, not one per missed time. The outage tests drive
the tick with a fake clock, as ``serve`` would every 30 seconds, and stop
ticking for the length of the outage.

Every database test runs on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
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
from sqlalchemy import Table, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, JobLog, JobStatus, Library, PluginInstance, Schedule
from boardtape.jobs import (
    DEFAULT_TICK,
    DatabaseJobBackend,
    Enqueued,
    JobBackend,
    JobSpec,
    ScheduleInvalidError,
    Scheduler,
    next_run_after,
    upcoming_runs,
)
from boardtape.jobs.scheduler import dedupe_key

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
START = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC)
HOURLY = "0 * * * *"
jobs = cast(Table, Job.__table__)
schedules = cast(Table, Schedule.__table__)


class FakeClock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> dt.datetime:
        return self.now

    def advance(self, delta: dt.timedelta) -> None:
        self.now += delta


@pytest.fixture(params=["sqlite", "postgresql"])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "sqlite":
        url = f"sqlite+aiosqlite:///{tmp_path / 'scheduler.db'}"
    elif PG_URL.startswith("postgresql"):
        url = PG_URL
    else:
        pytest.skip("no Postgres test database")
    engine = create_engine(url)
    try:
        await migrate.upgrade_async(engine)
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(cast(Table, JobLog.__table__)))
            await conn.execute(delete(jobs))
            await conn.execute(delete(schedules))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def backend(engine: AsyncEngine, clock: FakeClock) -> DatabaseJobBackend:
    return DatabaseJobBackend(engine, clock=clock)


@pytest.fixture
def scheduler(engine: AsyncEngine, backend: DatabaseJobBackend, clock: FakeClock) -> Scheduler:
    return Scheduler(engine, backend, clock=clock)


async def add_schedule(engine: AsyncEngine, **values: Any) -> int:
    row = {
        "kind": "synthetic.discover",
        "cron": HOURLY,
        "timezone": "UTC",
        "enabled": True,
        "next_run_at": START + dt.timedelta(hours=1),
        "payload": {"synthetic": True},
        "created_at": START,
        "updated_at": START,
        **values,
    }
    async with engine.begin() as conn:
        result = await conn.execute(insert(schedules).values(**row).returning(schedules.c.id))
        return result.scalar_one()


async def schedule_row(engine: AsyncEngine, schedule_id: int) -> dict[str, Any]:
    async with engine.connect() as conn:
        row = (await conn.execute(select(schedules).where(schedules.c.id == schedule_id))).one()
    return row._asdict()


async def all_jobs(engine: AsyncEngine) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        rows = (await conn.execute(select(jobs).order_by(jobs.c.id))).all()
    return [r._asdict() for r in rows]


async def finish_active_runs(backend: DatabaseJobBackend) -> None:
    """Play the worker: lease and complete every due job."""
    while (taken := await backend.lease("synthetic-worker")) is not None:
        await backend.complete(taken.lease)


async def run_ticks(
    scheduler: Scheduler, clock: FakeClock, until: dt.datetime, backend: DatabaseJobBackend
) -> int:
    """Tick every ``DEFAULT_TICK`` up to ``until``, finishing runs as a worker would.

    Returns how many runs the ticks created.
    """
    created = 0
    while clock.now < until:
        clock.advance(DEFAULT_TICK)
        created += sum(run.created for run in await scheduler.tick())
        await finish_active_runs(backend)
    return created


# ---------------------------------------------------------------- run times


def test_upcoming_runs_are_strictly_after_and_in_utc() -> None:
    assert upcoming_runs(HOURLY, "UTC", START) == [
        START + dt.timedelta(hours=1),
        START + dt.timedelta(hours=2),
        START + dt.timedelta(hours=3),
    ]
    assert next_run_after(HOURLY, "UTC", START - dt.timedelta(seconds=1)) == START


def test_presets_are_cron_expressions() -> None:
    assert upcoming_runs("0 */6 * * *", "UTC", START, 2) == [
        START + dt.timedelta(hours=6),
        START + dt.timedelta(hours=12),
    ]
    assert next_run_after("0 0 * * *", "UTC", START) == dt.datetime(2026, 3, 2, tzinfo=dt.UTC)


def test_cron_is_evaluated_in_the_schedules_time_zone() -> None:
    # 09:00 in Berlin is 08:00 UTC in winter and 07:00 UTC in summer.
    assert next_run_after("0 9 * * *", "Europe/Berlin", START) == dt.datetime(
        2026, 3, 2, 8, 0, tzinfo=dt.UTC
    )
    assert next_run_after("0 9 * * *", "Europe/Berlin", START.replace(month=7)) == dt.datetime(
        2026, 7, 2, 7, 0, tzinfo=dt.UTC
    )


@pytest.mark.parametrize(
    ("cron", "timezone"),
    [
        ("not a cron", "UTC"),
        ("* * *", "UTC"),
        ("99 * * * *", "UTC"),
        ("0 0 30 2 *", "UTC"),
        (HOURLY, "Nowhere/Synthetic"),
        (HOURLY, "../etc"),
        (HOURLY, ""),
    ],
)
def test_an_unreadable_schedule_is_a_coded_error(cron: str, timezone: str) -> None:
    with pytest.raises(ScheduleInvalidError) as caught:
        next_run_after(cron, timezone, START)
    assert caught.value.code == "schedule.invalid"
    assert caught.value.hint


def test_naive_times_are_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        next_run_after(HOURLY, "UTC", START.replace(tzinfo=None))


async def test_a_naive_clock_is_refused(engine: AsyncEngine, backend: DatabaseJobBackend) -> None:
    scheduler = Scheduler(engine, backend, clock=lambda: dt.datetime(2026, 3, 1))
    with pytest.raises(ValueError, match="naive"):
        await scheduler.tick()


def test_the_interval_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        Scheduler(cast(AsyncEngine, None), cast(JobBackend, None), interval=dt.timedelta(0))


# ---------------------------------------------------------------- one tick


async def test_a_due_schedule_queues_one_run_and_plans_the_next(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(engine)
    clock.advance(dt.timedelta(hours=1))

    [run] = await scheduler.tick()

    assert run.schedule_id == schedule_id
    assert run.created and run.advanced
    assert run.due_at == START + dt.timedelta(hours=1)
    assert run.next_run_at == START + dt.timedelta(hours=2)
    [job] = await all_jobs(engine)
    assert job["id"] == run.job_id
    assert job["kind"] == "synthetic.discover"
    assert job["payload"] == {"synthetic": True}
    assert job["status"] == JobStatus.QUEUED
    assert job["run_after"] == clock.now
    assert job["dedupe_key"] == dedupe_key(schedule_id) == f"schedule:{schedule_id}"
    assert job["created_by"] is None
    row = await schedule_row(engine, schedule_id)
    assert row["next_run_at"] == START + dt.timedelta(hours=2)
    assert row["last_run_at"] == clock.now
    assert scheduler.last_tick_at == clock.now


async def test_a_schedule_that_is_not_due_runs_nothing(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(engine)
    clock.advance(dt.timedelta(minutes=59, seconds=59))
    assert await scheduler.tick() == []
    assert await all_jobs(engine) == []
    assert (await schedule_row(engine, schedule_id))["last_run_at"] is None


async def test_a_paused_schedule_runs_nothing(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(engine, enabled=False)
    clock.advance(dt.timedelta(days=2))
    assert await scheduler.tick() == []
    assert await all_jobs(engine) == []
    row = await schedule_row(engine, schedule_id)
    assert row["next_run_at"] == START + dt.timedelta(hours=1)


async def test_an_unplanned_schedule_is_planned_without_running(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(engine, next_run_at=None)
    clock.advance(dt.timedelta(minutes=10))
    assert await scheduler.tick() == []
    assert await all_jobs(engine) == []
    row = await schedule_row(engine, schedule_id)
    assert row["next_run_at"] == START + dt.timedelta(hours=1)
    assert row["last_run_at"] is None


async def test_the_run_carries_the_schedules_library(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    async with engine.begin() as conn:
        storage = await conn.execute(
            insert(cast(Table, PluginInstance.__table__))
            .values(kind="storage", plugin="synthetic", name="synthetic-scheduler-storage")
            .returning(cast(Table, PluginInstance.__table__).c.id)
        )
        library = await conn.execute(
            insert(cast(Table, Library.__table__))
            .values(
                name="synthetic-scheduler-library",
                storage_instance_id=storage.scalar_one(),
                path_layout="{synthetic}",
            )
            .returning(cast(Table, Library.__table__).c.id)
        )
        library_id = library.scalar_one()
    try:
        await add_schedule(engine, library_id=library_id)
        clock.advance(dt.timedelta(hours=1))
        [run] = await scheduler.tick()
        [job] = await all_jobs(engine)
        assert job["id"] == run.job_id
        assert job["library_id"] == library_id
    finally:
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(jobs))
            await conn.execute(
                delete(cast(Table, Library.__table__)).where(
                    cast(Table, Library.__table__).c.id == library_id
                )
            )
            await conn.execute(
                delete(cast(Table, PluginInstance.__table__)).where(
                    cast(Table, PluginInstance.__table__).c.name == "synthetic-scheduler-storage"
                )
            )


async def test_schedules_run_in_their_time_zone(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(
        engine, cron="0 9 * * *", timezone="Europe/Berlin", next_run_at=None
    )
    await scheduler.tick()
    morning = dt.datetime(2026, 3, 2, 8, 0, tzinfo=dt.UTC)  # 09:00 in Berlin
    assert (await schedule_row(engine, schedule_id))["next_run_at"] == morning
    clock.now = morning
    [run] = await scheduler.tick()
    assert run.next_run_at == morning + dt.timedelta(days=1)


# ---------------------------------------------------------------- SUB-6: one catch-up run


async def test_an_outage_gives_one_catch_up_run_not_one_per_missed_time(
    engine: AsyncEngine, scheduler: Scheduler, backend: DatabaseJobBackend, clock: FakeClock
) -> None:
    hourly = await add_schedule(engine)
    six_hourly = await add_schedule(engine, cron="0 */6 * * *", next_run_at=START.replace(hour=18))

    # Two hours of normal running: two hourly runs, no six-hourly one.
    assert await run_ticks(scheduler, clock, START + dt.timedelta(hours=2), backend) == 2

    # The server is down for three days and ten minutes: 72 hourly run times
    # and 12 six-hourly ones pass with nobody ticking.
    down_until = clock.now + dt.timedelta(days=3, minutes=10)
    clock.now = down_until

    # The first tick after startup queues one run of each, not 84.
    runs = await scheduler.tick()
    assert sorted((r.schedule_id, r.created) for r in runs) == [(hourly, True), (six_hourly, True)]
    assert {r.schedule_id: r.due_at for r in runs} == {
        hourly: START + dt.timedelta(hours=3),  # the earliest missed time
        six_hourly: START.replace(hour=18),
    }
    for schedule_id, cron in ((hourly, HOURLY), (six_hourly, "0 */6 * * *")):
        row = await schedule_row(engine, schedule_id)
        assert row["next_run_at"] == next_run_after(cron, "UTC", down_until)
        assert row["next_run_at"] > down_until
        assert row["last_run_at"] == down_until
    assert len(await all_jobs(engine)) == 4
    await finish_active_runs(backend)

    # Ticking on: the rest of the hour runs nothing; the next hour runs once.
    assert await run_ticks(scheduler, clock, down_until + dt.timedelta(minutes=49), backend) == 0
    assert await run_ticks(scheduler, clock, down_until + dt.timedelta(minutes=51), backend) == 1
    assert len(await all_jobs(engine)) == 5


async def test_a_catch_up_run_and_a_regular_tick_never_queue_the_same_run_twice(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(engine)
    clock.advance(dt.timedelta(hours=5))
    [first] = await scheduler.tick()

    # A crash between queueing the run and planning the next one leaves the
    # schedule due. The next tick finds the run already queued.
    async with engine.begin() as conn:
        await conn.execute(
            update(schedules)
            .where(schedules.c.id == schedule_id)
            .values(next_run_at=START + dt.timedelta(hours=1))
        )
    clock.advance(DEFAULT_TICK)
    [again] = await scheduler.tick()

    assert again.job_id == first.job_id
    assert not again.created
    assert len(await all_jobs(engine)) == 1


async def test_a_run_due_while_the_last_is_active_joins_it(
    engine: AsyncEngine, scheduler: Scheduler, backend: DatabaseJobBackend, clock: FakeClock
) -> None:
    await add_schedule(engine)
    clock.advance(dt.timedelta(hours=1))
    [first] = await scheduler.tick()
    # Still running an hour later.
    taken = await backend.lease("synthetic-worker", lease_for=dt.timedelta(hours=3))
    assert taken is not None

    clock.advance(dt.timedelta(hours=1))
    [second] = await scheduler.tick()
    assert (second.job_id, second.created, second.advanced) == (first.job_id, False, True)
    assert second.next_run_at == START + dt.timedelta(hours=3)

    await backend.complete(taken.lease)
    clock.advance(dt.timedelta(hours=1))
    [third] = await scheduler.tick()
    assert third.created and third.job_id != first.job_id


async def test_two_schedulers_ticking_at_once_queue_one_run(
    engine: AsyncEngine, backend: DatabaseJobBackend, clock: FakeClock
) -> None:
    schedule_id = await add_schedule(engine)
    clock.advance(dt.timedelta(days=1))
    one = Scheduler(engine, backend, clock=clock)
    two = Scheduler(engine, DatabaseJobBackend(engine, clock=clock), clock=clock)

    runs = [run for result in await asyncio.gather(one.tick(), two.tick()) for run in result]

    assert len({run.job_id for run in runs}) == 1
    assert sum(run.created for run in runs) == 1
    assert len(await all_jobs(engine)) == 1
    row = await schedule_row(engine, schedule_id)
    assert row["next_run_at"] == next_run_after(HOURLY, "UTC", clock.now)


async def test_an_unreadable_schedule_is_skipped_and_logged_once(
    engine: AsyncEngine, scheduler: Scheduler, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    broken = await add_schedule(engine, cron="not a cron")
    fine = await add_schedule(engine)
    clock.advance(dt.timedelta(hours=1))

    with caplog.at_level(logging.ERROR, logger="boardtape.jobs.scheduler"):
        [run] = await scheduler.tick()
        clock.advance(DEFAULT_TICK)
        await scheduler.tick()

    assert run.schedule_id == fine
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1
    assert f"schedule {broken} skipped" in messages[0]
    assert "schedule.invalid" in messages[0]
    row = await schedule_row(engine, broken)
    assert row["next_run_at"] == START + dt.timedelta(hours=1)  # left for the user to fix


# ---------------------------------------------------------------- start and stop


class WatchedBackend:
    """A backend that fails its first ``failures`` enqueues, as a database might,
    and sets ``enqueued`` once an enqueue succeeds."""

    def __init__(self, inner: DatabaseJobBackend, failures: int = 0) -> None:
        self.inner = inner
        self.failures = failures
        self.calls = 0
        self.enqueued = asyncio.Event()

    async def enqueue(self, spec: JobSpec) -> Enqueued:
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("synthetic outage")
        result = await self.inner.enqueue(spec)
        self.enqueued.set()
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


async def test_start_runs_a_tick_at_once_and_stop_ends_the_loop(
    engine: AsyncEngine, backend: DatabaseJobBackend, clock: FakeClock
) -> None:
    await add_schedule(engine)
    clock.advance(dt.timedelta(days=1))  # down for a day: one catch-up run at startup
    watched = WatchedBackend(backend)
    scheduler = Scheduler(
        engine, cast(JobBackend, watched), clock=clock, interval=dt.timedelta(milliseconds=10)
    )
    assert not scheduler.running

    await scheduler.start()
    await scheduler.start()  # already running: no second loop
    assert scheduler.running
    async with asyncio.timeout(10):
        await watched.enqueued.wait()
    await scheduler.stop()  # lets the tick in progress finish

    assert not scheduler.running
    assert scheduler.last_tick_at == clock.now
    assert len(await all_jobs(engine)) == 1
    await scheduler.stop()  # stopping twice is harmless


async def test_a_failed_tick_is_logged_and_the_loop_goes_on(
    engine: AsyncEngine,
    backend: DatabaseJobBackend,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await add_schedule(engine)
    clock.advance(dt.timedelta(hours=1))
    flaky = WatchedBackend(backend, failures=1)
    scheduler = Scheduler(
        engine, cast(JobBackend, flaky), clock=clock, interval=dt.timedelta(milliseconds=10)
    )

    with caplog.at_level(logging.ERROR, logger="boardtape.jobs.scheduler"):
        async with scheduler:
            async with asyncio.timeout(10):
                await flaky.enqueued.wait()

    assert not scheduler.running
    assert flaky.calls == 2
    assert len(await all_jobs(engine)) == 1
    assert any("scheduler tick failed" in r.getMessage() for r in caplog.records)


async def test_stop_cancels_a_tick_that_outlasts_the_grace(
    engine: AsyncEngine, backend: DatabaseJobBackend, clock: FakeClock
) -> None:
    started = asyncio.Event()

    class StuckBackend(WatchedBackend):
        async def enqueue(self, spec: JobSpec) -> Enqueued:
            started.set()
            await asyncio.Event().wait()  # never returns
            raise AssertionError("unreachable")

    await add_schedule(engine)
    clock.advance(dt.timedelta(hours=1))
    scheduler = Scheduler(engine, cast(JobBackend, StuckBackend(backend)), clock=clock)
    await scheduler.start()
    async with asyncio.timeout(10):
        await started.wait()
    await scheduler.stop(grace=dt.timedelta(milliseconds=10))
    assert not scheduler.running
    async with engine.connect() as conn:
        assert (await conn.execute(select(func.count()).select_from(jobs))).scalar_one() == 0

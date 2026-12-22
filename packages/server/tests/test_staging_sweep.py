# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The staging sweep (work package 4.6, PUB-10, ADR-0020).

A temp file a job attempt staged names its lease; the sweep removes it once
that lease no longer holds, and never while it does. The work directory of a
job that has finished goes too; an active job's stays.

Runs on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names
one. No ffmpeg, no network. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import time
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pipeline_harness import World, clear, make_instances, make_world
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, PluginInstance
from boardtape.jobs import (
    DEFAULT_LEASE,
    DatabaseJobBackend,
    JobRecord,
    JobSpec,
    Lease,
    Worker,
    job_log_writer,
    staging_tag,
)
from boardtape.pipeline.sweep import AFTER_START, RUN_EVERY, StagingSweep, sweep_staging
from boardtape.plugins.instances import PluginInstances
from boardtape.storage.atomic import TMP_SUFFIX, make_tmp_sibling, staging_as, tmp_owner
from boardtape_sdk import JobContext, PluginError

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
KIND = "test.stage"


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'sweep.db'}"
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
        instances = make_instances(http)
        yield instances
        await instances.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    return await make_world(engine, instances, tmp_path / "library", work_dir)


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def leased(backend: DatabaseJobBackend, owner: str) -> Lease:
    await backend.enqueue(JobSpec(kind=KIND))
    got = await backend.lease(owner, kinds=[KIND])
    assert got is not None
    return got.lease


def stage(path: Path, owner: str | None) -> Path:
    """A temp file for ``path``, as a write that was killed would leave it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with staging_as(owner):
        tmp = make_tmp_sibling(path)
    tmp.write_bytes(b"partial")
    return tmp


def job_dir(world: World, job_id: int) -> Path:
    path = world.work_dir / f"job-{job_id}"
    path.mkdir(mode=0o700)
    (path / "download.part").write_bytes(b"partial")
    return path


def age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


# ---------------------------------------------------------------- the plan's check


async def test_only_a_dead_jobs_staging_files_go(world: World, instances: PluginInstances):
    """4.6: staging files for a dead job and for a live one; only the first set goes."""
    backend = world.backend
    live = await leased(backend, "synthetic-host:1")
    dead = await leased(backend, "synthetic-host:2")
    # The dead attempt was killed: its job's lease ran out and the job failed.
    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(
            update(Job)
            .where(Job.id == dead.job_id)
            .values(status="failed", lease_owner=None, lease_expires_at=None, finished_at=now())
        )

    folder = world.root / "Synthetic Channel" / "2026-03-02 Synthetic Set"
    live_files = [
        stage(folder / "Live Set.m4a", live.staging_tag),
        stage(world.work_dir / "media" / "recording-1" / "audio.m4a", live.staging_tag),
    ]
    dead_files = [
        stage(folder / "Dead Set.m4a", dead.staging_tag),
        stage(folder / "Dead Set.jpg", dead.staging_tag),
        stage(world.work_dir / "media" / "recording-2" / "audio.m4a", dead.staging_tag),
    ]
    for path in live_files + dead_files:  # old: age alone never decides for a job's file
        age(path, 7200)
    live_dir, dead_dir = job_dir(world, live.job_id), job_dir(world, dead.job_id)

    result = await sweep_staging(world.engine, instances, world.work_dir, now=now())

    assert sorted(result.files) == sorted(dead_files)
    assert result.job_dirs == [dead_dir]
    assert [p.exists() for p in dead_files] == [False] * len(dead_files)
    assert [p.exists() for p in live_files] == [True] * len(live_files)
    assert folder.is_dir()  # a write still under way keeps its folder (issue 258)
    assert not dead_dir.exists()
    assert (live_dir / "download.part").exists()
    assert not (world.work_dir / ".boardtape-sweep").exists() or not os.listdir(
        world.work_dir / ".boardtape-sweep"
    )

    # The live job's lease holds until it is gone; then its files go too.
    await backend.complete(live, {})
    result = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert sorted(result.files) == sorted(live_files)
    assert result.job_dirs == [live_dir]
    assert not (world.root / "Synthetic Channel").exists()  # then its folders go with them


async def test_an_expired_lease_or_a_taken_over_job_is_dead(
    world: World, instances: PluginInstances
):
    """ADR-0002: a lease that ran out, or that another worker took over, holds no more."""
    backend = DatabaseJobBackend(world.engine, lease_for=dt.timedelta(seconds=30))
    first = await leased(backend, "synthetic-host:1")
    expired = stage(world.root / "a" / "Set.m4a", first.staging_tag)
    # Its job is still running: the directory stays.
    kept_dir = job_dir(world, first.job_id)

    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert swept.files == [] and expired.exists()

    later = now() + dt.timedelta(minutes=1)
    swept = await sweep_staging(world.engine, instances, world.work_dir, now=later)
    assert swept.files == [expired]
    assert swept.job_dirs == [] and kept_dir.exists()

    # Another worker takes the job over: the first attempt's files are dead at once.
    takeover = DatabaseJobBackend(world.engine, clock=lambda: later)
    second = await takeover.lease("synthetic-host:2", kinds=[KIND])
    assert second is not None and second.lease.attempt == 2
    old = stage(world.root / "a" / "Old.m4a", first.staging_tag)
    new = stage(world.root / "a" / "New.m4a", second.lease.staging_tag)
    swept = await sweep_staging(world.engine, instances, world.work_dir, now=later)
    assert swept.files == [old]
    assert new.exists()


async def test_a_temp_file_with_no_owner_goes_once_it_is_old(
    world: World, instances: PluginInstances
):
    """A temp file made outside any job, or before this sweep existed, goes after an hour."""
    fresh = stage(world.root / "a" / "Fresh.m4a", None)
    old = stage(world.root / "a" / "Old.m4a", None)
    old_work = stage(world.work_dir / "media" / "x" / "audio.m4a", None)
    age(old, 7200)
    age(old_work, 7200)
    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert sorted(swept.files) == sorted([old, old_work])
    assert fresh.exists()


async def test_nothing_but_temp_files_and_dead_job_folders_goes(
    world: World, instances: PluginInstances
):
    """Published files, the marker, working copies and other folders in work_dir stay."""
    published = world.root / "a" / "Set.m4a"
    published.parent.mkdir()
    published.write_bytes(b"published")
    hidden = world.root / "a" / ".Set.m4a.notes"
    hidden.write_bytes(b"someone's own")
    working = world.work_dir / "media" / "recording-1" / "audio.m4a"
    working.parent.mkdir(parents=True)
    working.write_bytes(b"working copy")
    other = world.work_dir / "job-notes"
    other.mkdir()
    # A symlink with a temp name, to a file outside: neither it nor its target goes.
    outside = world.root.parent / "outside.m4a"
    outside.write_bytes(b"outside")
    link = world.root / "a" / f".Link.m4a.abcdefgh.1-0123456789ab{TMP_SUFFIX}"
    link.symlink_to(outside)
    # A job folder for a job that never existed (removed by retention) goes.
    gone = job_dir(world, 999_999)

    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert swept.files == []
    assert swept.job_dirs == [gone]
    for path in (published, hidden, working, other, outside, world.root / ".boardtape-library"):
        assert path.exists(), path
    assert link.is_symlink()


async def test_the_folders_a_swept_temp_file_leaves_empty_go_too(
    world: World, instances: PluginInstances
):
    """Issue 258: a write killed in a folder it had just made leaves no folder behind."""
    alone = stage(world.root / "Synthetic Act" / "2026-03-02 Synthetic Set" / "Set.m4a", None)
    shared = stage(world.root / "Other Act" / "Set" / "Set.m4a", None)
    kept = world.root / "Other Act" / "Set" / "Notes.txt"
    kept.write_bytes(b"someone's own")
    stale = stage(world.root / "Third Act" / "Set" / "Set.m4a", None)
    writing = stage(world.root / "Third Act" / "Set" / "Set.jpg", None)  # fresh: under way
    in_work = stage(world.work_dir / "media" / "recording-1" / "audio.m4a", None)
    for path in (alone, shared, stale, in_work):
        age(path, 7200)

    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())

    assert sorted(swept.files) == sorted([alone, shared, stale, in_work])
    assert not (world.root / "Synthetic Act").exists()  # its set's folder, and the one above
    assert kept.read_bytes() == b"someone's own"  # a folder that holds a file stays
    assert writing.exists()  # and so does one that holds a temp file still being written
    assert in_work.parent.is_dir()  # work_dir's folders are not the library's
    assert (world.root / ".boardtape-library").is_file()


async def test_a_library_without_its_marker_is_not_swept(world: World, instances: PluginInstances):
    """PUB-8: the sweep writes to a library only where the driver finds the marker."""
    dead = stage(world.root / "a" / "Set.m4a", staging_tag(424_242, "synthetic-host:9:0"))
    (world.root / ".boardtape-library").unlink()
    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert swept.files == [] and dead.exists()


async def test_a_library_whose_driver_fails_does_not_stop_the_sweep(
    world: World, instances: PluginInstances
):
    """One library that can't be swept is logged; the work directory is still swept."""
    async with AsyncSession(world.engine) as db:
        row = await db.get(PluginInstance, world.storage_instance_id)
        assert row is not None
        driver: Any = await instances.get(db, row)

    async def broken() -> list[Any]:
        raise PluginError("local.io_error", "the synthetic share went away", retryable=True)

    driver.staged_files = broken
    dead = stage(world.work_dir / "media" / "r" / "audio.m4a", staging_tag(7, "synthetic:0"))
    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert swept.files == [dead]


# ---------------------------------------------------------------- through the worker


async def test_a_running_jobs_files_are_named_for_its_lease_and_kept(
    world: World, instances: PluginInstances
):
    """The worker stages each attempt under its lease's tag, through threads too."""
    started, release = asyncio.Event(), asyncio.Event()
    made: list[Path] = []

    async def handler(job: JobRecord, ctx: JobContext) -> Mapping[str, Any]:
        target = world.root / "w" / f"Set {job.id}.m4a"
        target.parent.mkdir(exist_ok=True)
        made.append(await asyncio.to_thread(make_tmp_sibling, target))
        started.set()
        await release.wait()
        return {}

    worker = Worker(
        world.backend,
        {KIND: handler},
        work_dir=world.work_dir,
        write_log=job_log_writer(world.engine),
        poll_every=dt.timedelta(milliseconds=50),
    )
    enqueued = await world.backend.enqueue(JobSpec(kind=KIND))
    await worker.start()
    try:
        await asyncio.wait_for(started.wait(), 10)
        job = await world.backend.get(enqueued.job.id)
        assert job is not None and job.lease_owner is not None
        assert tmp_owner(made[0].name) == staging_tag(job.id, job.lease_owner)

        swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
        assert swept.files == [] and made[0].exists()
        assert (world.work_dir / f"job-{job.id}").is_dir()
    finally:
        release.set()
        await worker.stop(dt.timedelta(seconds=5))

    # The job is done; the temp file it left (as a killed write would) goes.
    swept = await sweep_staging(world.engine, instances, world.work_dir, now=now())
    assert swept.files == made


# ---------------------------------------------------------------- the timer


class _Clock:
    """A clock the test sets; ``sleep`` records how long and waits until the test lets it go on."""

    def __init__(self) -> None:
        self.at = now()
        self.waits: list[float] = []
        self.slept = asyncio.Event()
        self.wake = asyncio.Event()

    def __call__(self) -> dt.datetime:
        return self.at

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.slept.set()
        await self.wake.wait()
        self.wake.clear()

    async def next_sleep(self) -> None:
        await asyncio.wait_for(self.slept.wait(), 10)
        self.slept.clear()

    async def go_on(self, by: dt.timedelta) -> None:
        self.at += by
        self.wake.set()
        await self.next_sleep()


async def test_the_sweep_runs_at_start_again_once_leases_ran_out_then_every_6_hours(
    world: World, instances: PluginInstances
):
    """A server killed and restarted within a lease: the second run removes what the first kept."""
    clock = _Clock()
    sweep = StagingSweep(world.engine, instances, world.work_dir, clock=clock)
    # The killed server's attempt: its lease still holds when the restart begins.
    killed = await leased(world.backend, "synthetic-host:1")
    left = stage(world.root / "a" / "Left.m4a", killed.staging_tag)
    gone = stage(world.root / "a" / "Gone.m4a", staging_tag(1001, "synthetic:1"))
    await sweep.start()
    try:
        await clock.next_sleep()
        assert not gone.exists() and left.exists()  # the startup sweep
        await clock.go_on(AFTER_START)
        assert not left.exists()  # the lease ran out (DEFAULT_LEASE): the second run
        later = stage(world.root / "a" / "Later.m4a", staging_tag(1002, "synthetic:2"))
        await clock.go_on(RUN_EVERY)
        assert not later.exists()  # the timer's
        assert sweep.running
    finally:
        await sweep.stop()
    assert clock.waits == [AFTER_START.total_seconds()] + [RUN_EVERY.total_seconds()] * 2
    assert AFTER_START > DEFAULT_LEASE and dt.timedelta(hours=6) == RUN_EVERY
    assert not sweep.running
    with pytest.raises(RuntimeError):
        await sweep.start()


# ---------------------------------------------------------------- inside serve


def test_the_server_sweeps_at_startup_and_stops_the_sweep_on_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Plan rule 10: the sweep is its own startup step; its first run is the startup sweep."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    data = tmp_path / "data"
    data.mkdir()
    url = f"sqlite+aiosqlite:///{data / 'boardtape.db'}"
    settings = Settings(data_dir=data, database=DatabaseSettings(url=url))
    migrate.upgrade("head", settings)
    # What a server killed with a job running left: no such job exists now.
    work = settings.work_dir
    work.mkdir(mode=0o700)
    left = stage(work / "media" / "recording-1" / "audio.m4a", staging_tag(77, "synthetic:7"))
    folder = work / "job-77"
    folder.mkdir()

    app = create_app(settings)
    with TestClient(app, base_url="http://localhost"):
        sweep: StagingSweep = app.state.staging_sweep
        deadline = time.monotonic() + 10
        while (left.exists() or folder.exists()) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not left.exists() and not folder.exists()
        assert sweep.running
    assert not sweep.running

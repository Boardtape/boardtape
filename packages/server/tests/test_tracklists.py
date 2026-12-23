# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tracklist storage, the import job and republish (work package 5.2).

SET-1, SET-2, SET-7's storage, PIPE-4, PD-5, PD-6 and ING-9. The end-to-end
tests run the real worker, job backend, local storage driver and ffmpeg's
tools, with the SDK's fake source in place of YouTube and a fake setlist
importer, built in, that reads plain text (``FakeSetlists``). They cover each
order in which a tracklist and its recording arrive, a republish asked for
while the performance's plan job runs, and an operator's choice of tracklist
against a later import and a retry. The rest run the import job and the
republish helper directly.

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. The end-to-end ones need ffmpeg and ffprobe. All data is
synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from pipeline_harness import (
    CLOSING,
    PLUGINS,
    WARM_UP,
    ThumbnailSource,
    World,
    cancel_as_operator,
    clear,
    library_files,
    make_instances,
    make_worker,
    make_world,
    retry_as_operator,
    wait_for,
)
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.builtin.setlist_manual import ManualImporter
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    PluginInstance,
    PluginKind,
    Recording,
    Tracklist,
    TracklistOrigin,
)
from boardtape.jobs import Worker
from boardtape.media.probe import probe
from boardtape.pipeline.core import CHAIN, DOWNLOAD, PLAN, PUBLISH, RENDER, write_session
from boardtape.pipeline.plan import run_plan
from boardtape.pipeline.republish import REPUBLISH, request_republish
from boardtape.pipeline.tracklists import (
    IMPORT,
    ImportRequest,
    choose_tracklist,
    import_spec,
    pick_active,
    run_import,
    store_tracklists,
    stored_timed_rows,
    timed_rows,
)
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk import (
    DownloadedMedia,
    EntryTime,
    ImportPayload,
    JobContext,
    PluginError,
    SetlistCandidate,
    SetlistEntry,
    SourceItem,
    SourceKind,
    SourceRef,
    TimingSource,
    TrackRef,
)
from boardtape_sdk.testing import FakeJobContext, FakeSetlists

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")

ffmpeg = pytest.mark.ffmpeg

#: Two timed rows, inside the closing set's nine seconds.
TWO_ROWS = "0:00 Synthetic One - First Tune\n0:04 Synthetic Two - Second Tune\n"
#: Another tracklist for the same set.
OTHER_ROWS = "0:00 Synthetic Three - Third Tune\n0:05 Synthetic Four - Fourth Tune\n"


# ---------------------------------------------------------------- the importer


class NamingSetlists(FakeSetlists):
    """``FakeSetlists``, whose tracklist names the recording given in the payload's data.

    ``ImportPayload.data`` of ``{"recording": "<item id>"}`` names the fake
    source's item, as a bookmarklet export names its video (ING-9).
    """

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        found = await super().import_(payload, ctx)
        data = payload.data
        if isinstance(data, dict) and isinstance(data.get("recording"), str):
            item = data["recording"]
            ref = SourceRef(
                source="fake",
                kind=SourceKind.ITEM,
                id=item,
                url=f"https://fake.invalid/item/{item}",
            )
            found = [c.model_copy(update={"recording": ref}) for c in found]
        return found


BUILTIN_IMPORTER = LoadedPlugin(
    "boardtape.setlists", "fake", NamingSetlists, "boardtape", first_party=True
)
THIRD_PARTY_IMPORTER = LoadedPlugin("boardtape.setlists", "fake", NamingSetlists, "elsewhere")


def text(rows: str, *, recording: str | None = None) -> ImportPayload:
    return ImportPayload(
        filename="synthetic.txt",
        media_type="text/plain",
        content=rows.encode(),
        data={"recording": recording} if recording else None,
    )


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'tracklists.db'}"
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
def plugins() -> list[LoadedPlugin]:
    return [*PLUGINS, BUILTIN_IMPORTER]


@pytest.fixture
async def instances(plugins: list[LoadedPlugin]) -> AsyncIterator[PluginInstances]:
    async with httpx.AsyncClient() as http:
        manager = make_instances(http, plugins)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    return await make_world(
        engine,
        instances,
        tmp_path / "library",
        tmp_path / "work",
        layout="{performer}/{date} {title}/{performer} - {title}.m4a",
    )


@pytest.fixture
async def worker(world: World) -> AsyncIterator[Worker]:
    worker = make_worker(world)
    await worker.start()
    yield worker
    await worker.stop(dt.timedelta(seconds=2))


# ---------------------------------------------------------------- helpers


async def queue_import(world: World, request: ImportRequest) -> int:
    enqueued = await world.backend.enqueue(import_spec(request, library_id=world.library_id))
    return enqueued.job.id


async def finished(world: World, job_id: int, within: float = 60) -> Job:
    """The job once it has finished."""
    deadline = asyncio.get_running_loop().time() + within
    while True:
        async with AsyncSession(world.engine) as db:
            job = await db.get(Job, job_id)
        if job is not None and job.finished_at is not None:
            return job
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"job {job_id} has not finished")
        await asyncio.sleep(0.05)


async def jobs_of(engine: AsyncEngine, performance_id: int) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list(
            await db.scalars(
                select(Job).where(Job.performance_id == performance_id).order_by(Job.id)
            )
        )


async def tracklists_of(engine: AsyncEngine, performance_id: int) -> list[Tracklist]:
    async with AsyncSession(engine) as db:
        return list(
            await db.scalars(
                select(Tracklist)
                .where(Tracklist.performance_id == performance_id)
                .order_by(Tracklist.id)
            )
        )


async def performance_of(engine: AsyncEngine, item_id: str) -> int | None:
    async with AsyncSession(engine) as db:
        return await db.scalar(
            select(Recording.performance_id).where(Recording.external_id == item_id)
        )


def chapter_titles(world: World) -> list[str]:
    """The chapter titles of the library's one audio file."""
    (audio,) = [k for k in library_files(world.root) if k.endswith(".m4a")]
    return [c.title for c in probe(world.root / audio).chapters]


def kinds(jobs: list[Job]) -> list[str]:
    return [j.kind for j in jobs if j.kind != IMPORT]


async def run_directly(world: World, request: ImportRequest) -> dict[str, Any]:
    """Queue an import and run its handler here, as the worker would, once."""
    enqueued = await world.backend.enqueue(import_spec(request, library_id=world.library_id))
    job = enqueued.job
    workdir = world.work_dir / f"job-{job.id}"
    workdir.mkdir(parents=True, exist_ok=True)
    return await run_import(world.pipeline.services, job, FakeJobContext(workdir=workdir))


# ---------------------------------------------------------------- each order of arrival (PD-5)


@ffmpeg
async def test_a_tracklist_for_a_published_recording_republishes_it(world: World, worker):
    """The recording first, published; then its tracklist (PIPE-4)."""
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world) == []

    job = await finished(
        world,
        await queue_import(
            world, ImportRequest(payload=text(TWO_ROWS), performance_id=performance_id)
        ),
    )
    assert job.status == JobStatus.SUCCEEDED, job.error
    assert job.result is not None and job.result["republish_job_id"] is not None
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)

    assert chapter_titles(world) == ["Synthetic One - First Tune", "Synthetic Two - Second Tune"]
    assert [k for k in library_files(world.root) if k.endswith(".cue")]
    assert kinds(await jobs_of(world.engine, performance_id)) == [*CHAIN, PLAN, RENDER, PUBLISH]
    (tracklist,) = await tracklists_of(world.engine, performance_id)
    assert tracklist.is_active and tracklist.origin == TracklistOrigin.IMPORT
    assert (tracklist.provider, tracklist.row_count, tracklist.timed) == ("fake", 2, True)
    assert (await world.source()).downloads == [CLOSING]


@ffmpeg
async def test_a_tracklist_that_arrives_before_its_recording_adds_it(world: World, worker):
    """The tracklist first: it names a recording not in the library, which is added (PD-5)."""
    job = await finished(
        world, await queue_import(world, ImportRequest(payload=text(TWO_ROWS, recording=CLOSING)))
    )
    assert job.status == JobStatus.SUCCEEDED, job.error
    performance_id = await performance_of(world.engine, CLOSING)
    assert performance_id is not None and job.result is not None
    assert job.result["performance_id"] == performance_id

    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world) == ["Synthetic One - First Tune", "Synthetic Two - Second Tune"]
    assert kinds(await jobs_of(world.engine, performance_id)) == list(CHAIN)
    assert (await world.source()).downloads == [CLOSING]


class GatedSource(ThumbnailSource):
    """Its downloads wait until the test opens the gate."""

    started: ClassVar[asyncio.Event]
    gate: ClassVar[asyncio.Event]

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        self.started.set()
        await self.gate.wait()
        return await super().download(item, ctx)


@ffmpeg
@pytest.mark.parametrize(
    "plugins",
    [[LoadedPlugin("boardtape.sources", "fake", GatedSource, "x"), PLUGINS[1], BUILTIN_IMPORTER]],
)
async def test_a_tracklist_that_arrives_during_the_download_is_published_with_it(
    world: World, worker
):
    """The recording is downloading when its tracklist arrives, for the address entered (ING-9).

    The tracklist is stored at once, and published by the chain that is
    already queued behind the download: no second chain (PD-5).
    """
    GatedSource.started, GatedSource.gate = asyncio.Event(), asyncio.Event()
    performance_id = await world.add(CLOSING)
    await asyncio.wait_for(GatedSource.started.wait(), 30)

    request = ImportRequest(payload=text(TWO_ROWS), url=f"https://fake.invalid/item/{CLOSING}")
    job = await finished(world, await queue_import(world, request))
    assert job.status == JobStatus.SUCCEEDED, job.error
    assert job.result is not None and job.result["performance_id"] == performance_id
    (tracklist,) = await tracklists_of(world.engine, performance_id)
    assert tracklist.is_active
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert jobs[DOWNLOAD].status == JobStatus.RUNNING
    assert job.result["republish_job_id"] == jobs[PLAN].id  # the queued plan reads it

    GatedSource.gate.set()
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world) == ["Synthetic One - First Tune", "Synthetic Two - Second Tune"]
    assert kinds(await jobs_of(world.engine, performance_id)) == list(CHAIN)


# ---------------------------------------------------------------- republish during a plan


@ffmpeg
async def test_a_republish_asked_for_while_the_plan_runs_still_publishes_the_change(
    world: World, monkeypatch: pytest.MonkeyPatch
):
    """PIPE-4: the change is not folded into a chain whose plan has read the performance."""
    planned, release = asyncio.Event(), asyncio.Event()
    real = run_plan
    calls = 0

    async def held_plan(services: Any, job: Any, ctx: Any) -> dict[str, Any]:
        nonlocal calls
        result = await real(services, job, ctx)  # it has read the performance
        calls += 1
        if calls == 2:  # the republish's plan, which read no tracklist
            planned.set()
            await release.wait()
        return result

    monkeypatch.setattr("boardtape.pipeline.runner.run_plan", held_plan)  # handlers() reads it
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
        await world.pipeline.republish(performance_id)  # a change with nothing in it
        await asyncio.wait_for(planned.wait(), 30)

        job = await finished(
            world,
            await queue_import(
                world, ImportRequest(payload=text(TWO_ROWS), performance_id=performance_id)
            ),
        )
        assert job.status == JobStatus.SUCCEEDED, job.error
        jobs = await jobs_of(world.engine, performance_id)
        (republish,) = [j for j in jobs if j.kind == REPUBLISH]
        assert job.result is not None and job.result["republish_job_id"] == republish.id
        assert republish.status == JobStatus.QUEUED
        assert republish.depends_on_id == max(j.id for j in jobs if j.kind == PUBLISH)

        release.set()
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    finally:
        release.set()
        await worker.stop(dt.timedelta(seconds=2))

    assert chapter_titles(world) == ["Synthetic One - First Tune", "Synthetic Two - Second Tune"]
    jobs = await jobs_of(world.engine, performance_id)
    assert kinds(jobs) == [*CHAIN, PLAN, RENDER, PUBLISH, REPUBLISH, PLAN, RENDER, PUBLISH]
    assert all(j.status == JobStatus.SUCCEEDED for j in jobs)


# ---------------------------------------------------------------- a cancel and a retry (#232)


@dataclass
class PlanHold:
    """The chain's first plan: it reads the performance, then waits for ``release``."""

    planned: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    calls: int = 0


@pytest.fixture
async def held(world: World, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PlanHold]:
    """A worker whose first plan job holds, as ``PlanHold`` says."""
    hold = PlanHold()

    async def plan(services: Any, job: Any, ctx: Any) -> dict[str, Any]:
        hold.calls += 1
        result = await run_plan(services, job, ctx)  # it has read the performance
        if hold.calls == 1:
            hold.planned.set()
            await hold.release.wait()
        return result

    monkeypatch.setattr("boardtape.pipeline.runner.run_plan", plan)  # handlers() reads it
    worker = make_worker(world)
    await worker.start()
    try:
        yield hold
    finally:
        hold.release.set()
        await worker.stop(dt.timedelta(seconds=2))


async def a_change_while_the_plan_runs(world: World, hold: PlanHold) -> tuple[int, dict[str, Job]]:
    """A new performance whose plan has read it, then a tracklist: a republish waits behind."""
    performance_id = await world.add(CLOSING)
    await asyncio.wait_for(hold.planned.wait(), 30)
    request = ImportRequest(payload=text(TWO_ROWS), performance_id=performance_id)
    job = await finished(world, await queue_import(world, request))
    assert job.status == JobStatus.SUCCEEDED, job.error
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert jobs[REPUBLISH].status == JobStatus.QUEUED
    assert jobs[REPUBLISH].depends_on_id == jobs[PUBLISH].id
    return performance_id, jobs


async def republishes(world: World, performance_id: int) -> list[tuple[str, int | None]]:
    """Each ``pipeline.republish`` job's status, and whose cancel took it along."""
    jobs = await jobs_of(world.engine, performance_id)
    return [(j.status, j.cancelled_with_id) for j in jobs if j.kind == REPUBLISH]


@ffmpeg
@pytest.mark.parametrize("step", [RENDER, PUBLISH])
async def test_a_retried_render_or_publish_still_publishes_the_change(
    world: World, held: PlanHold, step: str
):
    """#232: the republish its cancel took along is queued again behind the publish."""
    performance_id, jobs = await a_change_while_the_plan_runs(world, held)
    await cancel_as_operator(world, jobs[step].id)
    assert await republishes(world, performance_id) == [(JobStatus.CANCELLED, jobs[step].id)]
    held.release.set()
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    assert library_files(world.root) == {}

    assert await retry_as_operator(world, jobs[step].id) == jobs[step].id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world) == ["Synthetic One - First Tune", "Synthetic Two - Second Tune"]
    assert await republishes(world, performance_id) == [
        (JobStatus.CANCELLED, jobs[step].id),
        (JobStatus.SUCCEEDED, None),
    ]


@ffmpeg
async def test_a_republish_the_operator_cancelled_stays_cancelled_after_a_retry(
    world: World, held: PlanHold
):
    """PIPE-1, #232: retrying the render does not undo the operator's cancel of the republish."""
    performance_id, jobs = await a_change_while_the_plan_runs(world, held)
    await cancel_as_operator(world, jobs[REPUBLISH].id)
    await cancel_as_operator(world, jobs[RENDER].id)
    held.release.set()
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)

    await retry_as_operator(world, jobs[RENDER].id)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world) == []  # what the plan read before the change
    assert await republishes(world, performance_id) == [(JobStatus.CANCELLED, None)]


@ffmpeg
async def test_a_retried_cancelled_plan_publishes_the_change_once(world: World, held: PlanHold):
    """#232: the retried plan reads the change; the republish cancelled with it stays so."""
    performance_id, jobs = await a_change_while_the_plan_runs(world, held)
    plan = jobs[PLAN]
    cancelling = await cancel_as_operator(world, plan.id)
    assert cancelling.status == JobStatus.CANCELLING  # it runs, held
    assert (await finished(world, plan.id)).status == JobStatus.CANCELLED
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    taken = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert {taken[k].cancelled_with_id for k in (RENDER, PUBLISH, REPUBLISH)} == {plan.id}

    assert await retry_as_operator(world, plan.id) == plan.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world) == ["Synthetic One - First Tune", "Synthetic Two - Second Tune"]
    assert held.calls == 2  # the held plan, then its retry: no republish's plan
    after = await jobs_of(world.engine, performance_id)
    assert kinds(after) == [*CHAIN, REPUBLISH, RENDER, PUBLISH]
    assert await republishes(world, performance_id) == [(JobStatus.CANCELLED, plan.id)]


# ---------------------------------------------------------------- the operator's choice (PD-6)


class FlakySetlists(NamingSetlists):
    """Its first import of each text fails, worth retrying; the next one works."""

    failed: ClassVar[set[bytes]] = set()

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        if payload.content not in self.failed:
            self.failed.add(payload.content or b"")
            raise PluginError(
                "synthetic.stumbled", "The synthetic importer stumbled.", retryable=True
            )
        return await super().import_(payload, ctx)


@ffmpeg
@pytest.mark.parametrize(
    "plugins",
    [[*PLUGINS, LoadedPlugin("boardtape.setlists", "fake", FlakySetlists, "x", first_party=True)]],
)
async def test_an_operator_s_choice_survives_a_later_import_and_a_retry(world: World, worker):
    """PD-6, SET-2: once chosen, a tracklist stays active until the operator chooses another."""
    FlakySetlists.failed = set()
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)

    async def imported(rows: str) -> Job:
        request = ImportRequest(payload=text(rows), performance_id=performance_id)
        job = await finished(world, await queue_import(world, request))
        assert job.status == JobStatus.SUCCEEDED, job.error
        assert job.attempts == 2  # the worker retried it
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
        return job

    await imported(TWO_ROWS)
    await imported(OTHER_ROWS)  # a later import: newer, so active while nobody chose
    first, other = await tracklists_of(world.engine, performance_id)
    assert other.is_active and not first.is_active
    assert chapter_titles(world)[0] == "Synthetic Three - Third Tune"

    async with write_session(world.engine) as db:
        assert await choose_tracklist(db, performance_id, first.id) is True
    await world.pipeline.republish(performance_id)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert chapter_titles(world)[0] == "Synthetic One - First Tune"
    before = kinds(await jobs_of(world.engine, performance_id))

    later = await imported("0:00 Synthetic Five - Fifth Tune\n")  # retried by the worker
    assert later.result is not None and later.result["republish_job_id"] is None
    tracklists = await tracklists_of(world.engine, performance_id)
    assert [t.is_active for t in tracklists] == [True, False, False]
    assert kinds(await jobs_of(world.engine, performance_id)) == before
    assert chapter_titles(world)[0] == "Synthetic One - First Tune"
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
    assert performance is not None and performance.tracklist_chosen


# ---------------------------------------------------------------- the import job, directly


async def test_the_same_tracklist_imported_twice_is_stored_once(world: World):
    """ING-12, PIPE-5: a second run, or the same document again, gives the same tracklist."""
    performance_id = await world.add(CLOSING)
    request = ImportRequest(payload=text(TWO_ROWS), performance_id=performance_id)
    first = await run_directly(world, request)
    again = await run_directly(world, request)
    assert first["added"] == 1 and again["added"] == 0
    assert first["tracklist_ids"] == again["tracklist_ids"]
    assert len(await tracklists_of(world.engine, performance_id)) == 1


async def test_a_tracklist_that_names_no_recording_needs_a_performance(world: World):
    """ING-9: accepted, but the operator picks a performance or enters an address."""
    with pytest.raises(Exception) as caught:
        await run_directly(world, ImportRequest(payload=text(TWO_ROWS)))
    assert getattr(caught.value, "code", None) == "tracklist.no_performance"
    assert await performance_of(world.engine, CLOSING) is None


async def test_a_tracklist_that_names_an_unknown_recording_needs_a_performance(world: World):
    with pytest.raises(Exception) as caught:
        await run_directly(
            world, ImportRequest(payload=text(TWO_ROWS), url="https://elsewhere.invalid/watch/1")
        )
    assert getattr(caught.value, "code", None) == "tracklist.no_performance"


async def test_a_deleted_performance_takes_no_tracklist(world: World):
    performance_id = await world.add(CLOSING)
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None
        performance.state = PerformanceState.DELETED
        await db.commit()
    with pytest.raises(Exception) as caught:
        await run_directly(
            world, ImportRequest(payload=text(TWO_ROWS), performance_id=performance_id)
        )
    assert getattr(caught.value, "code", None) == "tracklist.no_performance"


@pytest.mark.parametrize("plugins", [[*PLUGINS, THIRD_PARTY_IMPORTER]])
async def test_a_third_party_importer_needs_an_instance(world: World):
    """Only a built-in importer runs without an instance (the answer on #200)."""
    performance_id = await world.add(CLOSING)
    request = ImportRequest(payload=text(TWO_ROWS), performance_id=performance_id)
    with pytest.raises(Exception) as caught:
        await run_directly(world, request)
    assert getattr(caught.value, "code", None) == "tracklist.no_importer"

    async with AsyncSession(world.engine) as db:
        db.add(PluginInstance(kind=PluginKind.SETLIST, plugin="fake", name="Synthetic Setlists"))
        await db.commit()
    assert (await run_directly(world, request))["added"] == 1


MANUAL_IMPORTER = LoadedPlugin(
    "boardtape.setlists", "manual", ManualImporter, "boardtape", first_party=True
)


@pytest.mark.parametrize("plugins", [[*PLUGINS, MANUAL_IMPORTER]])
async def test_a_cue_sheet_is_imported_for_the_recording_it_names(world: World):
    """ING-14 and ING-9: the manual provider, with no instance, reads a sheet's REM SOURCE."""
    performance_id = await world.add(CLOSING)
    sheet = (
        f'REM SOURCE "fake"\nREM SOURCE_ID "{CLOSING}"\nPERFORMER "DJ Synthetic"\n'
        'TITLE "Synthetic Sheet"\nFILE "synthetic.m4a" WAVE\n'
        '  TRACK 01 AUDIO\n    PERFORMER "Synthetic One"\n    TITLE "First Tune"\n'
        "    INDEX 01 00:00:00\n"
        '  TRACK 02 AUDIO\n    PERFORMER "Synthetic Two"\n    TITLE "Second Tune"\n'
        "    INDEX 01 00:01:00\n"
    )
    payload = ImportPayload(filename="synthetic.cue", content=sheet.encode())
    result = await run_directly(world, ImportRequest(payload=payload))
    assert result["provider"] == "manual" and result["added"] == 1
    (tracklist,) = await tracklists_of(world.engine, performance_id)
    assert tracklist.provider == "manual"


async def test_a_built_in_importer_runs_without_an_instance(world: World):
    performance_id = await world.add(CLOSING)
    async with AsyncSession(world.engine) as db:
        assert (
            await db.scalar(select(PluginInstance.id).where(PluginInstance.kind == "setlist"))
            is None
        )
    result = await run_directly(
        world, ImportRequest(payload=text(TWO_ROWS), importer="fake", performance_id=performance_id)
    )
    assert result["provider"] == "fake" and result["added"] == 1


async def test_nothing_that_reads_the_import_is_refused(world: World):
    performance_id = await world.add(CLOSING)
    payload = ImportPayload(filename="synthetic.bin", content=b"\x00\x01")
    with pytest.raises(Exception) as caught:
        await run_directly(world, ImportRequest(payload=payload, performance_id=performance_id))
    assert getattr(caught.value, "code", None) == "tracklist.no_importer"


# ---------------------------------------------------------------- the active tracklist (SET-2)


def synthetic(title: str) -> SetlistCandidate:
    return SetlistCandidate(
        provider="synthetic",
        entries=(SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title=title)),),
    )


async def test_set_2_s_order_picks_the_active_tracklist(world: World):
    """An import, then the source's chapters, then description timestamps; newest first."""
    performance_id = await world.add(CLOSING)

    async def store(title: str, origin: str) -> tuple[int, int | None]:
        async with write_session(world.engine) as db:
            stored = await store_tracklists(
                db,
                performance_id=performance_id,
                recording_id=None,
                candidates=[synthetic(title)],
                origin=origin,
            )
        return stored.tracklist_ids[0], stored.active_id

    description, active = await store("From the description", TracklistOrigin.SOURCE_DESCRIPTION)
    assert active == description
    chapters, active = await store("From the chapters", TracklistOrigin.SOURCE_CHAPTERS)
    assert active == chapters
    later_description, active = await store("Later description", TracklistOrigin.SOURCE_DESCRIPTION)
    assert active == chapters
    first_import, active = await store("Imported", TracklistOrigin.IMPORT)
    assert active == first_import
    second_import, active = await store("Imported again", TracklistOrigin.IMPORT)
    assert active == second_import
    tracklists = await tracklists_of(world.engine, performance_id)
    assert [t.id for t in tracklists if t.is_active] == [second_import]
    assert pick_active(tracklists) is not None
    assert later_description in [t.id for t in tracklists]


async def test_choosing_a_tracklist_of_another_performance_finds_nothing(world: World):
    one, two = await world.add(CLOSING), await world.add(WARM_UP)
    async with write_session(world.engine) as db:
        stored = await store_tracklists(
            db, performance_id=two, recording_id=None, candidates=[synthetic("Two")],
            origin=TracklistOrigin.IMPORT,
        )  # fmt: skip
        assert await choose_tracklist(db, one, stored.tracklist_ids[0]) is None


# ---------------------------------------------------------------- the republish helper


async def add_job(world: World, performance_id: int, kind: str, status: str, **values: Any) -> int:
    now = dt.datetime.now(dt.UTC)
    finished_at = None if status in (JobStatus.QUEUED, JobStatus.RUNNING) else now
    async with world.engine.begin() as conn:
        return (
            await conn.execute(
                insert(Job)
                .values(
                    kind=kind, status=status, library_id=world.library_id,
                    performance_id=performance_id, payload={}, finished_at=finished_at,
                    **values,
                )
                .returning(Job.id)
            )
        ).scalar_one()  # fmt: skip


async def seeded(world: World) -> int:
    """A published performance with no jobs yet: each test adds the ones it needs."""
    async with AsyncSession(world.engine, expire_on_commit=False) as db:
        performance = Performance(library_id=world.library_id, state=PerformanceState.PUBLISHED)
        db.add(performance)
        await db.commit()
        return performance.id


async def test_a_republish_with_no_chain_yet_queues_nothing(world: World):
    performance_id = await seeded(world)
    assert (
        await request_republish(
            world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
        )
        is None
    )


async def test_a_republish_folds_into_a_plan_that_has_not_started(world: World):
    performance_id = await seeded(world)
    plan = await add_job(world, performance_id, PLAN, JobStatus.QUEUED)
    job = await request_republish(
        world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
    )
    assert job is not None and job.id == plan


async def test_a_republish_after_a_finished_chain_queues_plan_render_and_publish(world: World):
    performance_id = await seeded(world)
    for kind in (PLAN, RENDER, PUBLISH):
        await add_job(world, performance_id, kind, JobStatus.SUCCEEDED)
    job = await request_republish(
        world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
    )
    assert job is not None and job.kind == PLAN and job.depends_on_id is None
    queued = [
        j for j in await jobs_of(world.engine, performance_id) if j.status == JobStatus.QUEUED
    ]
    assert [j.kind for j in queued] == [PLAN, RENDER, PUBLISH]


async def test_a_republish_behind_a_running_chain_waits_for_it_and_folds(world: World):
    performance_id = await seeded(world)
    await add_job(world, performance_id, PLAN, JobStatus.RUNNING)
    await add_job(world, performance_id, RENDER, JobStatus.QUEUED)
    publish = await add_job(world, performance_id, PUBLISH, JobStatus.QUEUED)
    first = await request_republish(
        world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
    )
    again = await request_republish(
        world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
    )
    assert first is not None and again is not None and first.id == again.id
    assert (first.kind, first.depends_on_id) == (REPUBLISH, publish)


async def test_a_republish_retries_a_failed_plan(world: World):
    performance_id = await seeded(world)
    plan = await add_job(world, performance_id, PLAN, JobStatus.FAILED, dedupe_key=f"{PLAN}:x")
    job = await request_republish(
        world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
    )
    assert job is not None and (job.id, job.status) == (plan, JobStatus.QUEUED)


@pytest.mark.parametrize("cancelled", [PLAN, RENDER, PUBLISH])
async def test_an_operator_s_cancel_holds_against_a_republish(world: World, cancelled: str):
    """PIPE-1: the cancelled step stays so until the operator retries it."""
    performance_id = await seeded(world)
    for kind in (PLAN, RENDER, PUBLISH):
        status = (
            JobStatus.SUCCEEDED
            if CHAIN.index(kind) < CHAIN.index(cancelled)
            else JobStatus.CANCELLED
        )
        await add_job(world, performance_id, kind, status)
    assert (
        await request_republish(
            world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
        )
        is None
    )


async def test_a_deleted_performance_is_not_republished(world: World):
    performance_id = await seeded(world)
    for kind in (PLAN, RENDER, PUBLISH):
        await add_job(world, performance_id, kind, JobStatus.SUCCEEDED)
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
        assert performance is not None
        performance.state = PerformanceState.DELETED
        await db.commit()
    assert (
        await request_republish(
            world.backend, world.engine, performance_id=performance_id, work_dir=world.work_dir
        )
        is None
    )


# ---------------------------------------------------------------- timed rows (SET-1, #450)


def test_timed_rows_counts_the_rows_with_a_time_as_stored_and_as_read():
    entries = tuple(
        SetlistEntry(position=i, track=TrackRef(title=f"Synthetic Track {i}")) for i in range(16)
    )
    times = (
        EntryTime(position=0, start_ms=0, source=TimingSource.PARSED),
        EntryTime(position=1, start_ms=None, raw="?", source=TimingSource.PARSED),
    )
    candidate = SetlistCandidate(provider="synthetic", entries=entries, times=times)
    assert timed_rows(candidate) == 1
    stored = candidate.model_dump(mode="json")
    assert stored_timed_rows(stored) == 1
    assert stored_timed_rows({}) == 0
    assert stored_timed_rows({"times": "not a list"}) == 0
    assert stored_timed_rows({"times": [None, {"position": 2, "start_ms": 5}]}) == 1

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Subscriptions and their discovery job (work package 6.4; SUB-1 to SUB-7).

The source is the SDK's ``FakeSource`` (``pipeline_harness``), whose channel
gains recordings between runs as a real channel's uploads appear, and whose
listing can be made to fail, as a service's does in an outage. A worker runs
the discovery job only: the recordings a run queues stay queued, which is all
these tests need to see. The scheduler is ticked with a fake clock.
``AsListedSource`` is the same source listing in the order it is given and
taking no notice of the cursor, as a playlist or a channel with several tabs
is listed (ADR-0031, #504). Nothing uses the network. Tests run on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from pipeline_harness import (
    CLOSING,
    OPENING,
    WARM_UP,
    ThumbnailSource,
    World,
    clear,
    make_instances,
    make_worker,
    make_world,
)
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.builtin.storage_local import LocalStorage
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import (
    Job,
    JobLog,
    JobStatus,
    Performance,
    PluginInstance,
    Recording,
    Schedule,
    Subscription,
    SubscriptionSeenItem,
)
from boardtape.jobs import Worker
from boardtape.jobs.backend import JobRecord
from boardtape.jobs.scheduler import Scheduler
from boardtape.pipeline import subscriptions as subs
from boardtape.pipeline.subscriptions import (
    DISCOVER,
    Backfill,
    Decision,
    FilterMode,
    Listed,
    TitleFilter,
    needs_attention,
    plan_run,
)
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk import JobContext, LiveStatus, ServiceUnavailableError, SourceKind, SourceRef
from boardtape_sdk.testing import FakeRecording, FakeSourceConfig

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
CHANNEL = "synthetic-channel"
#: When the tests' subscriptions are created, by the scheduler's clock.
START = dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.UTC)
HOURLY = subs.PRESETS["hourly"]


class ListingSource(ThumbnailSource):
    """The pipeline's fake source, whose listing can be down, and which says what it was asked."""

    #: While true, ``discover`` fails as a service that cannot be reached does.
    down: ClassVar[bool] = False
    #: The cursor each ``discover`` call was given, in order.
    asked: ClassVar[list[str | None]] = []
    #: Whether it lists everything whatever the cursor, as the SDK allows.
    blind: ClassVar[bool] = False

    async def discover(self, ref: SourceRef, ctx: JobContext, *, since=None, cursor=None):  # type: ignore[override]
        type(self).asked.append(cursor)
        if type(self).down:
            raise ServiceUnavailableError("The synthetic source cannot be reached.")
        passed = None if type(self).blind else cursor
        async for item in super().discover(ref, ctx, since=since, cursor=passed):
            yield item


class CursorBlindSource(ListingSource):
    """A source that ignores the cursor, as the SDK allows: the run skips what it has seen."""

    blind: ClassVar[bool] = True


class AsListedSource(CursorBlindSource):
    """A source that lists in the order its recordings are given, whatever their dates.

    A playlist lists in the order its owner chose, with new items at the top or
    at the bottom, and a channel's address without a tab lists one tab after
    the other: neither is newest first.
    """

    def _members(self, ref: SourceRef) -> list[FakeRecording]:
        if ref.kind == SourceKind.CHANNEL and ref.id == self.config.channel_id:
            return list(self.config.recordings)
        return super()._members(ref)


PLUGINS = [
    LoadedPlugin("boardtape.sources", "fake", ListingSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
]


def recording(item_id: str, day: int, **fields: Any) -> dict[str, Any]:
    """A synthetic recording, published on ``day`` April 2026: later days are newer."""
    return {
        "id": item_id,
        "title": f"Synthetic Artist - {item_id}",
        "published_at": dt.datetime(2026, 4, day, 20, 0, tzinfo=dt.UTC).isoformat(),
        **fields,
    }


def default_recordings() -> list[dict[str, Any]]:
    return [r.model_dump(mode="json") for r in FakeSourceConfig().recordings]


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'subscriptions.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url, pool_size=4, max_overflow=2, pool_timeout=5)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
        await clear(engine)
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def source_is_up() -> None:
    ListingSource.down = False
    ListingSource.asked = []


@pytest.fixture
def plugins() -> list[LoadedPlugin]:
    return PLUGINS


@pytest.fixture
async def instances(plugins: list[LoadedPlugin]) -> AsyncIterator[PluginInstances]:
    async with httpx.AsyncClient() as http:
        manager = make_instances(http, plugins)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    return await make_world(engine, instances, tmp_path / "library", tmp_path / "work")


@pytest.fixture
async def worker(world: World) -> AsyncIterator[Worker]:
    """A worker that runs the discovery job only: what a run queues stays queued."""
    others = frozenset(world.pipeline.handlers()) - {DISCOVER}
    worker = make_worker(world, without=others)
    await worker.start()
    try:
        yield worker
    finally:
        await worker.stop(dt.timedelta(seconds=5))


# ---------------------------------------------------------------- helpers


def channel_ref() -> SourceRef:
    return SourceRef(
        source="fake",
        kind=SourceKind.CHANNEL,
        id=CHANNEL,
        url=f"https://fake.invalid/channel/{CHANNEL}",
    )


async def subscribe(
    world: World,
    *,
    backfill: str = Backfill.NEW,
    backfill_count: int | None = None,
    title_filter: TitleFilter | None = None,
    ref: SourceRef | None = None,
    now: dt.datetime = START,
) -> tuple[int, JobRecord]:
    """Subscribe the world's library to the fake channel; returns its id and its first run."""
    subscription_id, first = await subs.subscribe(
        world.engine,
        world.backend,
        library_id=world.library_id,
        source_instance_id=world.source_instance_id,
        ref=ref or channel_ref(),
        title=None,
        cron=HOURLY,
        timezone="UTC",
        backfill=backfill,
        backfill_count=backfill_count,
        title_filter=title_filter,
        created_by=None,
        now=now,
    )
    return subscription_id, first.job


async def delete_subscription(world: World, subscription_id: int) -> list[int] | None:
    """Delete the subscription as a request does; returns its runs still to be cancelled."""
    async with world.engine.connect() as conn:
        await immediate(conn)  # SQLite: read, then write, beside the worker's writes
        async with AsyncSession(conn) as db:
            running = await subs.delete_subscription(db, subscription_id)
            await db.commit()
    return running


async def finished(world: World, job_id: int, *, within: float = 30) -> JobRecord:
    """The job once it has finished."""
    deadline = time.monotonic() + within
    while True:
        job = await world.backend.get(job_id)
        assert job is not None
        if job.finished_at is not None:
            return job
        assert time.monotonic() < deadline, f"job {job_id} is still {job.status}"
        await asyncio.sleep(0.05)


async def run(world: World, subscription_id: int) -> JobRecord:
    """Run the subscription now, and wait for the run to finish."""
    queued = await subs.run_now(world.engine, world.backend, subscription_id, created_by=None)
    assert queued is not None
    return await finished(world, queued.job.id)


async def publish(world: World, *recordings: dict[str, Any]) -> None:
    """Add recordings to the fake channel, as new uploads appear on a real one."""
    async with AsyncSession(world.engine) as db:
        row = await db.get(PluginInstance, world.source_instance_id)
        assert row is not None
        config = dict(row.config or {})
        config["recordings"] = [*recordings, *config.get("recordings", default_recordings())]
        row.config = config
        await db.commit()
    await world.instances.forget(world.source_instance_id)


async def set_listing(world: World, *recordings: dict[str, Any]) -> None:
    """Make the fake channel hold exactly ``recordings``, in this order."""
    async with AsyncSession(world.engine) as db:
        row = await db.get(PluginInstance, world.source_instance_id)
        assert row is not None
        # No playlists: the default ones name the default recordings.
        row.config = {**(row.config or {}), "recordings": list(recordings), "playlists": {}}
        await db.commit()
    await world.instances.forget(world.source_instance_id)


async def seen(world: World, subscription_id: int) -> set[str]:
    """The ids of the items the subscription has seen (ADR-0031)."""
    async with AsyncSession(world.engine) as db:
        rows = await db.scalars(
            select(SubscriptionSeenItem.external_id).where(
                SubscriptionSeenItem.subscription_id == subscription_id
            )
        )
        return set(rows.all())


async def as_an_older_version_left_it(world: World, subscription_id: int, cursor: str) -> None:
    """Put the subscription as 0.1.0rc2 kept one: a cursor, and no list of seen items."""
    async with AsyncSession(world.engine) as db:
        await db.execute(
            delete(SubscriptionSeenItem).where(
                SubscriptionSeenItem.subscription_id == subscription_id
            )
        )
        await db.execute(
            update(Subscription).where(Subscription.id == subscription_id).values(cursor=cursor)
        )
        await db.commit()


async def set_recording(world: World, item_id: str, **fields: Any) -> None:
    """Change one of the fake channel's recordings, as a premiere ending changes its status."""
    async with AsyncSession(world.engine) as db:
        row = await db.get(PluginInstance, world.source_instance_id)
        assert row is not None
        config = dict(row.config or {})
        config["recordings"] = [
            {**r, **fields} if r["id"] == item_id else r
            for r in config.get("recordings", default_recordings())
        ]
        row.config = config
        await db.commit()
    await world.instances.forget(world.source_instance_id)


async def in_library(world: World) -> dict[str, int | None]:
    """Each recording in the library, by its item id, with its performance's subscription."""
    async with AsyncSession(world.engine) as db:
        rows = await db.execute(
            select(Recording.external_id, Performance.subscription_id).join(
                Performance, Performance.id == Recording.performance_id
            )
        )
        return {item_id: subscription_id for item_id, subscription_id in rows.all()}


async def stored(world: World, subscription_id: int) -> Subscription:
    async with AsyncSession(world.engine) as db:
        subscription = await db.get(Subscription, subscription_id)
        assert subscription is not None
        return subscription


def counts(job: JobRecord) -> dict[str, Any]:
    assert job.status == JobStatus.SUCCEEDED, job.error
    assert job.result is not None
    keys = ("found", "queued", "skipped", "in_library", "live_or_upcoming", "filtered")
    return {key: job.result[key] for key in (*keys, "before_backfill")}


# ---------------------------------------------------------------- deciding a run


def listed(*ids: str, live: str | None = None) -> list[Listed]:
    return [
        Listed(
            id=item_id,
            title=f"Synthetic Artist - {item_id}",
            live_status=live if item_id.startswith("Live") else LiveStatus.NONE,
            cursor=item_id,
        )
        for item_id in ids
    ]


def decided(plan: subs.RunPlan) -> list[tuple[str, str]]:
    return [(item.id, str(decision)) for item, decision in plan.decisions]


def test_a_first_run_with_new_items_only_queues_nothing_it_lists() -> None:
    """SUB-2, PD-7: the default goes back nowhere."""
    plan = plan_run(listed("C", "B", "A"), in_library=set(), first_run=True)
    assert plan.to_queue == []
    assert plan.count(Decision.BEFORE_BACKFILL) == 3
    assert plan.next_cursor(None) == "C"


def test_a_first_run_goes_back_the_most_recent_n() -> None:
    """SUB-2: those already in the library count towards N; live ones and filtered ones do not."""
    items = listed("LiveD", "C", "B", "A", live=LiveStatus.UPCOMING)
    plan = plan_run(
        items, in_library={"C"}, first_run=True, backfill=Backfill.RECENT, backfill_count=2
    )
    assert decided(plan) == [
        ("LiveD", "live_or_upcoming"),
        ("C", "in_library"),
        ("B", "queue"),
        ("A", "before_backfill"),
    ]


def test_a_first_run_can_go_back_to_everything() -> None:
    plan = plan_run(listed("C", "B", "A"), in_library={"B"}, first_run=True, backfill="all")
    assert [item.id for item in plan.to_queue] == ["C", "A"]


def test_a_later_run_queues_every_new_item_whatever_the_backfill() -> None:
    plan = plan_run(listed("C", "B"), in_library=set(), first_run=False, backfill="new")
    assert [item.id for item in plan.to_queue] == ["C", "B"]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(FilterMode.INCLUDE, ["Boiler-1"]), (FilterMode.EXCLUDE, ["Plain-2", "Untitled"])],
)
def test_the_title_filter_includes_or_excludes(mode: str, expected: list[str]) -> None:
    """SUB-7: case is ignored; an item with no title contains nothing."""
    items = [
        Listed(id="Boiler-1", title="Synthetic BOILER Session", live_status=LiveStatus.NONE),
        Listed(id="Plain-2", title="Synthetic Set", live_status=LiveStatus.NONE),
        Listed(id="Untitled", title=None, live_status=LiveStatus.NONE),
    ]
    plan = plan_run(
        items, in_library=set(), first_run=False, title_filter=TitleFilter("boiler", mode)
    )
    assert [item.id for item in plan.to_queue] == expected


def test_the_cursor_stays_below_a_live_item_so_it_is_listed_again() -> None:
    plan = plan_run(
        listed("C", "LiveB", "A", live=LiveStatus.LIVE), in_library=set(), first_run=False
    )
    assert plan.next_cursor("old") == "A"
    only_live = plan_run(listed("LiveB", live=LiveStatus.LIVE), in_library=set(), first_run=False)
    assert only_live.next_cursor("old") == "old"
    assert plan_run([], in_library=set(), first_run=False).next_cursor("old") == "old"


def test_three_failed_runs_in_a_row_need_attention() -> None:
    """SUB-5: newest first; a cancelled run says nothing about the source."""
    failed, ok, cancelled = JobStatus.FAILED, JobStatus.SUCCEEDED, JobStatus.CANCELLED
    assert needs_attention([failed, failed, failed])
    assert needs_attention([failed, cancelled, failed, failed, ok])
    assert not needs_attention([failed, failed])
    assert not needs_attention([failed, failed, ok, failed])
    assert not needs_attention([])


def test_presets_name_their_expressions() -> None:
    assert subs.preset_of("0  *  * * *") == "hourly"
    assert subs.preset_of("0 */6 * * *") == "every_6_hours"
    assert subs.preset_of("0 0 * * *") == "daily"
    assert subs.preset_of("5 4 * * 1") is None


# ---------------------------------------------------------------- runs


async def test_runs_queue_only_what_is_new_across_several_runs(world: World, worker: Worker):
    """SUB-2, SUB-3: the baseline, then each new upload once, then a run that finds nothing."""
    subscription_id, first = await subscribe(world)
    first = await finished(world, first.id)
    assert counts(first) == {
        "found": 3, "queued": 0, "skipped": 3, "in_library": 0,
        "live_or_upcoming": 0, "filtered": 0, "before_backfill": 3,
    }  # fmt: skip
    assert await in_library(world) == {}
    subscription = await stored(world, subscription_id)
    assert subscription.baseline_at is not None
    assert subscription.cursor == CLOSING  # the newest item

    await publish(world, recording("SyntheticE5", 3), recording("SyntheticD4", 2))
    second = await run(world, subscription_id)
    assert counts(second)["queued"] == 2
    assert await in_library(world) == {
        "SyntheticE5": subscription_id,
        "SyntheticD4": subscription_id,
    }
    assert (await stored(world, subscription_id)).cursor == "SyntheticE5"
    # The run asked the source for what is newer than the cursor it had.
    assert ListingSource.asked[-1] == CLOSING

    third = await run(world, subscription_id)
    assert counts(third) == {
        "found": 0, "queued": 0, "skipped": 0, "in_library": 0,
        "live_or_upcoming": 0, "filtered": 0, "before_backfill": 0,
    }  # fmt: skip
    assert third.result is not None and third.result["first_run"] is False
    assert (await stored(world, subscription_id)).cursor == "SyntheticE5"
    # Nothing new is said quietly: no warning in the run's log.
    async with AsyncSession(world.engine) as db:
        levels = (await db.scalars(select(JobLog.level).where(JobLog.job_id == third.id))).all()
    assert "warning" not in levels and "error" not in levels


async def test_queued_items_start_their_chain_with_no_one_as_their_creator(
    world: World, worker: Worker
):
    subscription_id, first = await subscribe(world, backfill="all")
    await finished(world, first.id)
    async with AsyncSession(world.engine) as db:
        jobs = (await db.scalars(select(Job).where(Job.kind == "pipeline.ingest"))).all()
        performances = (await db.scalars(select(Performance))).all()
    assert len(jobs) == 3
    assert {p.subscription_id for p in performances} == {subscription_id}
    assert {p.created_by for p in performances} == {None}


@pytest.mark.parametrize(
    ("backfill", "count", "expected"),
    [("recent", 2, {CLOSING, WARM_UP}), ("all", None, {CLOSING, WARM_UP, OPENING})],
)
async def test_the_first_run_applies_the_backfill_choice(
    world: World, worker: Worker, backfill: str, count: int | None, expected: set[str]
):
    """SUB-2."""
    subscription_id, first = await subscribe(world, backfill=backfill, backfill_count=count)
    first = await finished(world, first.id)
    assert counts(first)["queued"] == len(expected)
    assert set(await in_library(world)) == expected
    # Only the first run goes back: the next one has nothing new.
    assert counts(await run(world, subscription_id))["queued"] == 0


async def test_an_item_already_in_the_library_is_skipped(world: World, worker: Worker):
    """SUB-3, PIPE-3: added by hand before the subscription reached it."""
    await world.add(WARM_UP)
    _, first = await subscribe(world, backfill="all")
    first = await finished(world, first.id)
    assert counts(first)["queued"] == 2
    assert counts(first)["in_library"] == 1
    # The one added by hand is not the subscription's.
    assert (await in_library(world))[WARM_UP] is None


async def test_an_upcoming_item_is_queued_once_it_has_ended(world: World, worker: Worker):
    """SUB-3, ING-5: skipped while upcoming, and listed again by the next run."""
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await publish(
        world,
        recording("SyntheticP7", 5, live_status=LiveStatus.UPCOMING),
        recording("SyntheticF6", 4),
    )
    second = await run(world, subscription_id)
    assert counts(second)["queued"] == 1
    assert counts(second)["live_or_upcoming"] == 1
    assert (await stored(world, subscription_id)).cursor == "SyntheticF6"

    await set_recording(world, "SyntheticP7", live_status=LiveStatus.NONE)
    third = await run(world, subscription_id)
    assert counts(third)["queued"] == 1
    assert set(await in_library(world)) == {"SyntheticF6", "SyntheticP7"}
    assert (await stored(world, subscription_id)).cursor == "SyntheticP7"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(FilterMode.INCLUDE, {"SyntheticG8"}), (FilterMode.EXCLUDE, {"SyntheticH9"})],
)
async def test_a_run_applies_the_title_filter(
    world: World, worker: Worker, mode: str, expected: set[str]
):
    """SUB-7."""
    subscription_id, first = await subscribe(world, title_filter=TitleFilter("live at", mode))
    await finished(world, first.id)
    await publish(
        world,
        recording("SyntheticG8", 7, title="Synthetic Artist - Live At The Synthetic Hall"),
        recording("SyntheticH9", 6, title="Synthetic Artist - Studio Mix"),
    )
    second = await run(world, subscription_id)
    assert counts(second)["queued"] == 1
    assert counts(second)["filtered"] == 1
    assert set(await in_library(world)) == expected


BLIND = [LoadedPlugin("boardtape.sources", "fake", CursorBlindSource, "boardtape-sdk"), PLUGINS[1]]


@pytest.mark.parametrize("plugins", [BLIND])
async def test_a_source_that_ignores_the_cursor_has_what_was_seen_skipped(
    world: World, worker: Worker
):
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await publish(world, recording("SyntheticJ1", 8))
    second = await run(world, subscription_id)
    assert counts(second)["found"] == 1
    assert second.result is not None and second.result["listed"] == 4
    assert set(await in_library(world)) == {"SyntheticJ1"}


async def test_a_run_during_a_source_outage_fails_and_loses_nothing(world: World, worker: Worker):
    """SUB-6, SUB-5: a failed run moves no cursor, so the next one finds what was published."""
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    ListingSource.down = True
    await publish(world, recording("SyntheticK2", 9))
    failed = await run(world, subscription_id)
    assert failed.status == JobStatus.FAILED
    assert failed.error is not None and failed.error["code"] == "plugin.service_unavailable"
    assert (await stored(world, subscription_id)).cursor == CLOSING

    ListingSource.down = False
    await publish(world, recording("SyntheticL3", 10))
    back = await run(world, subscription_id)
    assert counts(back)["queued"] == 2
    assert set(await in_library(world)) == {"SyntheticK2", "SyntheticL3"}


async def test_a_first_run_that_fails_leaves_the_backfill_choice_to_the_next(
    world: World, worker: Worker
):
    ListingSource.down = True
    subscription_id, first = await subscribe(world, backfill="recent", backfill_count=1)
    assert (await finished(world, first.id)).status == JobStatus.FAILED
    assert (await stored(world, subscription_id)).baseline_at is None
    ListingSource.down = False
    second = await run(world, subscription_id)
    assert second.result is not None and second.result["first_run"] is True
    assert set(await in_library(world)) == {CLOSING}


async def test_a_server_outage_gives_one_catch_up_run_per_subscription(
    world: World, worker: Worker
):
    """SUB-6: five missed hourly runs are one run once the server is back, not five."""
    subscription_id, first = await subscribe(world, now=START)
    await finished(world, first.id)
    async with AsyncSession(world.engine) as db:
        schedule = await db.scalar(
            select(Schedule).where(Schedule.subscription_id == subscription_id)
        )
        assert schedule is not None
        assert schedule.next_run_at == START + dt.timedelta(hours=1)
    # The server is down from START to five hours and ten minutes later; uploads go on.
    await publish(world, recording("SyntheticM4", 11), recording("SyntheticN5", 12))
    back = START + dt.timedelta(hours=5, minutes=10)
    scheduler = Scheduler(world.engine, world.backend, clock=lambda: back)
    runs = await scheduler.tick()
    assert len(runs) == 1 and runs[0].created
    assert runs[0].next_run_at == START + dt.timedelta(hours=6)
    assert await scheduler.tick() == []
    catch_up = await finished(world, runs[0].job_id)
    assert counts(catch_up)["queued"] == 2
    async with AsyncSession(world.engine) as db:
        discovered = (await db.scalars(select(Job.id).where(Job.kind == DISCOVER))).all()
    assert len(discovered) == 2  # the first run, and one catch-up run


async def test_run_now_joins_a_run_already_queued(world: World):
    """No worker: the first run stays queued, and Run now finds it (SUB-4)."""
    subscription_id, first = await subscribe(world)
    again = await subs.run_now(world.engine, world.backend, subscription_id, created_by=None)
    assert again is not None and not again.created and again.job.id == first.id


async def test_a_paused_subscription_is_not_run_by_the_scheduler(world: World):
    subscription_id, first = await subscribe(world)
    await world.backend.cancel(first.id)
    async with AsyncSession(world.engine) as db:
        assert await subs.set_enabled(db, subscription_id, False)
        await db.commit()
    later = START + dt.timedelta(hours=3)
    assert await Scheduler(world.engine, world.backend, clock=lambda: later).tick() == []
    async with AsyncSession(world.engine) as db:
        assert await subs.set_enabled(db, subscription_id, True, now=later)
        await db.commit()
        schedule = await db.scalar(
            select(Schedule).where(Schedule.subscription_id == subscription_id)
        )
    assert schedule is not None and schedule.next_run_at == START + dt.timedelta(hours=4)


async def test_deleting_a_subscription_keeps_its_performances(world: World, worker: Worker):
    """SUB-4."""
    subscription_id, first = await subscribe(world, backfill="all")
    await finished(world, first.id)
    assert await delete_subscription(world, subscription_id) == []
    assert await in_library(world) == {CLOSING: None, WARM_UP: None, OPENING: None}
    async with AsyncSession(world.engine) as db:
        assert (await db.scalars(select(Schedule))).all() == []
        assert await db.get(Subscription, subscription_id) is None


async def test_a_run_of_a_deleted_subscription_does_nothing(world: World, worker: Worker):
    subscription_id, first = await subscribe(world)
    assert await delete_subscription(world, subscription_id) is not None
    job = await finished(world, first.id)
    # The run either finished before the delete, or found nothing to run.
    assert job.status in (JobStatus.SUCCEEDED, JobStatus.CANCELLED)
    assert await in_library(world) == {}


async def test_subscribing_twice_to_the_same_channel_is_refused(world: World):
    subscription_id, _ = await subscribe(world)
    with pytest.raises(subs.SubscriptionExists) as refused:
        await subscribe(world)
    assert refused.value.subscription_id == subscription_id
    assert refused.value.code == "subscription.exists"


async def test_a_run_lists_a_playlist_too(world: World, worker: Worker):
    ref = SourceRef(
        source="fake",
        kind=SourceKind.PLAYLIST,
        id="synthetic-playlist",
        url="https://fake.invalid/playlist/synthetic-playlist",
    )
    _, first = await subscribe(world, ref=ref, backfill="all")
    assert counts(await finished(world, first.id))["queued"] == 2
    assert set(await in_library(world)) == {OPENING, CLOSING}


# ---------------------------------------------------------------- the items it has seen (ADR-0031)


AS_LISTED = [LoadedPlugin("boardtape.sources", "fake", AsListedSource, "boardtape-sdk"), PLUGINS[1]]
BOTH_ORDERS = pytest.mark.parametrize("plugins", [PLUGINS, AS_LISTED], ids=["newest", "as-listed"])

A1, B2, C3 = recording("SyntheticA1", 1), recording("SyntheticB2", 2), recording("SyntheticC3", 3)
D4, E5 = recording("SyntheticD4", 4), recording("SyntheticE5", 5)
UPCOMING = recording("SyntheticP9", 9, live_status=LiveStatus.UPCOMING)

NOTHING_NEW = {
    "found": 0, "queued": 0, "skipped": 0, "in_library": 0,
    "live_or_upcoming": 0, "filtered": 0, "before_backfill": 0,
}  # fmt: skip


def test_an_item_seen_before_is_never_decided_again() -> None:
    """ADR-0031 decisions 4 and 7: wherever it is listed, in the library or removed from it."""
    plan = plan_run(listed("D", "C", "B", "A"), seen={"C", "A"}, in_library={"A"}, first_run=False)
    assert decided(plan) == [("D", "queue"), ("C", "seen"), ("B", "queue"), ("A", "seen")]
    assert plan.new == 2
    assert plan.next_cursor("old") == "D"


@BOTH_ORDERS
async def test_removing_the_newest_item_queues_nothing_old(world: World, worker: Worker):
    """#504 case 1, PD-7: the item the old cursor named is deleted or made private."""
    await set_listing(world, C3, B2, A1)
    subscription_id, first = await subscribe(world)
    assert counts(await finished(world, first.id))["before_backfill"] == 3
    await set_listing(world, B2, A1)
    assert counts(await run(world, subscription_id)) == NOTHING_NEW
    assert await in_library(world) == {}


@pytest.mark.parametrize("plugins", [AS_LISTED])
async def test_an_item_added_at_the_bottom_of_a_playlist_is_found(world: World, worker: Worker):
    """#504 case 2, SUB-3: the listing's top never changes."""
    await set_listing(world, B2, A1)
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await set_listing(world, B2, A1, D4)
    second = await run(world, subscription_id)
    assert counts(second)["found"] == 1 and counts(second)["queued"] == 1
    assert await in_library(world) == {"SyntheticD4": subscription_id}
    assert counts(await run(world, subscription_id)) == NOTHING_NEW


@pytest.mark.parametrize("plugins", [AS_LISTED])
async def test_an_item_new_in_a_later_tab_of_a_channel_is_found(world: World, worker: Worker):
    """#504 case 3, SUB-3: videos are listed first, then streams, each newest first."""
    videos, streams = [C3, B2], [A1]
    await set_listing(world, *videos, *streams)
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await set_listing(world, E5, *videos, D4, *streams)  # a new video, and a new stream
    second = await run(world, subscription_id)
    assert counts(second)["queued"] == 2
    assert set(await in_library(world)) == {"SyntheticE5", "SyntheticD4"}


@pytest.mark.parametrize("plugins", [AS_LISTED])
async def test_an_upcoming_item_below_older_ones_queues_none_of_them(world: World, worker: Worker):
    """#504 case 4, PD-7: the old cursor stayed below it, with older items above."""
    await set_listing(world, C3, B2, UPCOMING, A1)
    subscription_id, first = await subscribe(world)
    assert counts(await finished(world, first.id))["live_or_upcoming"] == 1
    second = await run(world, subscription_id)
    assert counts(second)["queued"] == 0 and counts(second)["live_or_upcoming"] == 1
    assert await in_library(world) == {}
    # Once it has ended it is queued, and only it (ING-5).
    await set_listing(world, C3, B2, {**UPCOMING, "live_status": LiveStatus.NONE}, A1)
    assert counts(await run(world, subscription_id))["queued"] == 1
    assert set(await in_library(world)) == {"SyntheticP9"}


async def test_a_check_records_what_it_saw_except_live_and_upcoming_items(
    world: World, worker: Worker
):
    """ADR-0031 decision 2: queued, in the library, filtered or before the backfill."""
    await world.add(WARM_UP)
    await publish(world, UPCOMING, recording("SyntheticS1", 8, title="Synthetic Studio Mix"))
    subscription_id, first = await subscribe(
        world,
        backfill="recent",
        backfill_count=2,
        title_filter=TitleFilter("studio", FilterMode.EXCLUDE),
    )
    assert counts(await finished(world, first.id)) == {
        "found": 5, "queued": 1, "skipped": 4, "in_library": 1,
        "live_or_upcoming": 1, "filtered": 1, "before_backfill": 1,
    }  # fmt: skip
    assert await seen(world, subscription_id) == {"SyntheticS1", CLOSING, WARM_UP, OPENING}


@BOTH_ORDERS
async def test_an_older_version_s_subscription_queues_what_is_above_its_cursor(
    world: World, worker: Worker
):
    """ADR-0031 decision 10: the first check after the upgrade, with the old cursor listed."""
    await set_listing(world, C3, B2, A1)
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await as_an_older_version_left_it(world, subscription_id, cursor="SyntheticC3")
    await set_listing(world, D4, C3, B2, A1)
    upgrade = await run(world, subscription_id)
    assert counts(upgrade)["found"] == 1 and counts(upgrade)["queued"] == 1
    assert ListingSource.asked[-1] is None  # it read as deep as a first check does
    assert await in_library(world) == {"SyntheticD4": subscription_id}
    assert await seen(world, subscription_id) == {
        "SyntheticD4", "SyntheticC3", "SyntheticB2", "SyntheticA1"
    }  # fmt: skip
    # From then on it is a subscription like any other.
    await set_listing(world, C3, B2, A1)
    assert counts(await run(world, subscription_id)) == NOTHING_NEW
    assert ListingSource.asked[-1] is not None


@BOTH_ORDERS
async def test_an_older_version_s_subscription_whose_cursor_is_gone_queues_nothing(
    world: World, worker: Worker
):
    """ADR-0031 decisions 10 and 11: what the old version missed is not added by itself."""
    await set_listing(world, C3, B2, A1)
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await as_an_older_version_left_it(world, subscription_id, cursor="SyntheticC3")
    await set_listing(world, UPCOMING, D4, B2, A1)  # C3 is gone; D4 was missed
    upgrade = await run(world, subscription_id)
    assert counts(upgrade) == {**NOTHING_NEW, "found": 1, "skipped": 1, "live_or_upcoming": 1}
    assert await in_library(world) == {}
    assert await seen(world, subscription_id) == {"SyntheticD4", "SyntheticB2", "SyntheticA1"}
    # What appears afterwards is added, and so is the upcoming item once it has ended.
    await set_listing(world, {**UPCOMING, "live_status": LiveStatus.NONE}, E5, D4, B2, A1)
    assert counts(await run(world, subscription_id))["queued"] == 2
    assert set(await in_library(world)) == {"SyntheticP9", "SyntheticE5"}


def die_once_before_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the next check die where it would record what it did, as a killed server does."""
    record = subs._record

    async def dies(*args: Any, **kwargs: Any) -> bool:
        monkeypatch.setattr(subs, "_record", record)
        raise RuntimeError("The synthetic server was killed.")

    monkeypatch.setattr(subs, "_record", dies)


@BOTH_ORDERS
async def test_a_later_check_killed_before_it_records_is_run_again(
    world: World, worker: Worker, monkeypatch: pytest.MonkeyPatch
):
    """ADR-0031 decision 3: the ids are recorded last, and ``add_item`` finds what was added."""
    await set_listing(world, C3, B2, A1)
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await set_listing(world, E5, D4, C3, B2, A1)
    die_once_before_recording(monkeypatch)
    assert (await run(world, subscription_id)).status == JobStatus.FAILED
    assert set(await in_library(world)) == {"SyntheticE5", "SyntheticD4"}
    assert await seen(world, subscription_id) == {"SyntheticC3", "SyntheticB2", "SyntheticA1"}

    again = await run(world, subscription_id)
    assert counts(again)["queued"] == 0 and counts(again)["in_library"] == 2
    assert len(await in_library(world)) == 2
    assert len(await seen(world, subscription_id)) == 5
    assert counts(await run(world, subscription_id)) == NOTHING_NEW


async def test_a_first_check_killed_before_it_records_is_a_first_check_again(
    world: World, worker: Worker, monkeypatch: pytest.MonkeyPatch
):
    """ADR-0031 decision 3, SUB-2: the backfill is applied once, by the check that records."""
    die_once_before_recording(monkeypatch)
    subscription_id, first = await subscribe(world, backfill="all")
    assert (await finished(world, first.id)).status == JobStatus.FAILED
    assert (await stored(world, subscription_id)).baseline_at is None
    assert await seen(world, subscription_id) == set()
    assert len(await in_library(world)) == 3

    again = await run(world, subscription_id)
    assert again.result is not None and again.result["first_run"] is True
    assert counts(again)["queued"] == 0 and counts(again)["in_library"] == 3
    assert await seen(world, subscription_id) == {CLOSING, WARM_UP, OPENING}


@BOTH_ORDERS
async def test_a_first_check_records_the_items_past_the_most_it_decides_on(
    world: World, worker: Worker, monkeypatch: pytest.MonkeyPatch
):
    """ADR-0031 decision 5: they are seen, so no later check takes them for new."""
    monkeypatch.setattr(subs, "MAX_LISTED", 2)
    await set_listing(world, D4, C3, B2, A1)
    subscription_id, first = await subscribe(world, backfill="all")
    first = await finished(world, first.id)
    assert counts(first)["queued"] == 2
    assert first.result is not None and first.result["truncated"] is True
    assert set(await in_library(world)) == {"SyntheticD4", "SyntheticC3"}
    assert len(await seen(world, subscription_id)) == 4
    assert counts(await run(world, subscription_id)) == NOTHING_NEW


@BOTH_ORDERS
async def test_a_later_check_leaves_what_is_past_its_limit_to_the_next(
    world: World, worker: Worker, monkeypatch: pytest.MonkeyPatch
):
    """More new items than one check decides on: the rest are not seen yet."""
    monkeypatch.setattr(subs, "MAX_LISTED", 2)
    await set_listing(world, A1)
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    await set_listing(world, D4, C3, B2, A1)
    second = await run(world, subscription_id)
    assert counts(second)["queued"] == 2
    assert second.result is not None and second.result["truncated"] is True
    third = await run(world, subscription_id)
    assert counts(third)["queued"] == 1
    assert third.result is not None and third.result["truncated"] is False
    assert set(await in_library(world)) == {"SyntheticD4", "SyntheticC3", "SyntheticB2"}


async def test_deleting_a_subscription_forgets_what_it_saw(world: World, worker: Worker):
    """ADR-0031 decision 1: the rows go with the subscription."""
    subscription_id, first = await subscribe(world)
    await finished(world, first.id)
    assert len(await seen(world, subscription_id)) == 3
    assert await delete_subscription(world, subscription_id) == []
    async with AsyncSession(world.engine) as db:
        assert (await db.scalars(select(SubscriptionSeenItem))).all() == []

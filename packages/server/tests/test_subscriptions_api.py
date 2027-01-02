# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The subscription routes (work package 6.4; SUB-1, SUB-2, SUB-4, SUB-5, SUB-7, ING-4).

The app is driven over ASGI with ``httpx``, with a fake actor source in place
of a session, as in ``test_ingest_api.py``. A subscription starts from the
preview of the fake source's playlist or channel (``pipeline_harness``). A
worker runs the preview and the discovery job only. Nothing uses the network.
Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. All data is synthetic.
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
from pipeline_harness import OPENING, World, clear, make_instances, make_worker, make_world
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
    Job,
    JobStatus,
    Performance,
    Role,
    Schedule,
    Subscription,
    User,
    utcnow,
)
from boardtape.jobs import Worker
from boardtape.pipeline.preview import PREVIEW
from boardtape.pipeline.subscriptions import DISCOVER
from boardtape.plugins.instances import PluginInstances

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-subscriptions-admin"
PLAYLIST_URL = "https://fake.invalid/playlist/synthetic-playlist"
CHANNEL_URL = "https://fake.invalid/channel/synthetic-channel"
ITEM_URL = "https://fake.invalid/item/SyntheticC3"
SUBSCRIPTIONS = "/api/v1/subscriptions"
HOURLY = {"preset": "hourly"}


class ActorSource:
    """A fake actor source: the actor every request has."""

    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'subscriptions-api.db'}"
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
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=7)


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


@pytest.fixture
async def worker(world: World) -> AsyncIterator[Worker]:
    """A worker for the preview and the discovery job; a run's recordings stay queued."""
    others = frozenset(world.pipeline.handlers()) - {PREVIEW, DISCOVER}
    worker = make_worker(world, without=others)
    await worker.start()
    try:
        yield worker
    finally:
        await worker.stop(dt.timedelta(seconds=5))


# ---------------------------------------------------------------- helpers


def previews(world: World) -> str:
    return f"/api/v1/libraries/{world.library_id}/ingest/previews"


async def preview(client: httpx.AsyncClient, world: World, url: str) -> int:
    """A preview of ``url``, once fetched; returns its id."""
    r = await client.post(previews(world), json={"url": url})
    assert r.status_code == 202, r.text
    preview_id = r.json()["id"]
    for _ in range(600):
        body = (await client.get(f"{previews(world)}/{preview_id}")).json()
        if body["job"]["status"] == JobStatus.SUCCEEDED:
            return preview_id
        assert body["job"]["status"] in (JobStatus.QUEUED, JobStatus.RUNNING), body
        await asyncio.sleep(0.05)
    raise AssertionError("the preview was not fetched")


async def estimate(
    client: httpx.AsyncClient, world: World, preview_id: int, **choice: Any
) -> httpx.Response:
    body = {"schedule": HOURLY, **choice}
    return await client.post(f"{previews(world)}/{preview_id}/subscription-estimate", json=body)


async def subscribe(
    client: httpx.AsyncClient, world: World, preview_id: int, **choice: Any
) -> httpx.Response:
    body = {"schedule": HOURLY, **choice}
    return await client.post(f"{previews(world)}/{preview_id}/subscribe", json=body)


async def settled(client: httpx.AsyncClient, subscription_id: int) -> dict[str, Any]:
    """The subscription once it has no run queued or in progress."""
    for _ in range(600):
        r = await client.get(f"{SUBSCRIPTIONS}/{subscription_id}")
        assert r.status_code == 200, r.text
        body = r.json()
        if body["active_run"] is None and body["last_run"] is not None:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError("the run did not finish")


async def audited(engine: AsyncEngine, action: str) -> int:
    async with AsyncSession(engine) as db:
        return int(
            await db.scalar(
                select(func.count()).select_from(AuditEntry).where(AuditEntry.action == action)
            )
            or 0
        )


# ---------------------------------------------------------------- the schedule


async def test_a_preset_shows_its_next_three_run_times(client: httpx.AsyncClient, world: World):
    """SUB-1."""
    r = await client.post(f"{SUBSCRIPTIONS}/schedule-check", json={"preset": "every_6_hours"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preset"] == "every_6_hours"
    assert body["cron"] == "0 */6 * * *"
    assert body["timezone"] == "UTC"
    times = [dt.datetime.fromisoformat(t) for t in body["upcoming"]]
    assert len(times) == 3
    assert all(t.hour % 6 == 0 and t.minute == 0 for t in times)
    assert times[1] - times[0] == times[2] - times[1] == dt.timedelta(hours=6)
    assert times[0] > dt.datetime.now(dt.UTC)


async def test_a_cron_expression_is_read_in_its_time_zone(client: httpx.AsyncClient, world: World):
    r = await client.post(
        f"{SUBSCRIPTIONS}/schedule-check", json={"cron": "30 9 * * 1", "timezone": "Asia/Tokyo"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preset"] is None
    times = [dt.datetime.fromisoformat(t) for t in body["upcoming"]]
    # 09:30 on Mondays in Tokyo is 00:30 UTC on Mondays.
    assert all((t.weekday(), t.hour, t.minute) == (0, 0, 30) for t in times)


@pytest.mark.parametrize(
    ("schedule", "field"),
    [
        ({"cron": "every hour"}, "cron"),
        ({"cron": "61 * * * *"}, "cron"),
        ({"preset": "hourly", "timezone": "Mars/Olympus_Mons"}, "timezone"),
    ],
)
async def test_an_unreadable_schedule_is_refused_with_its_field(
    client: httpx.AsyncClient, world: World, schedule: dict[str, str], field: str
):
    """SUB-1: validated on entry."""
    r = await client.post(f"{SUBSCRIPTIONS}/schedule-check", json=schedule)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "schedule.invalid"
    assert [f["field"] for f in body["fields"]] == [field]


async def test_a_schedule_is_a_preset_or_a_cron_expression_not_both(
    client: httpx.AsyncClient, world: World
):
    both = {"preset": "daily", "cron": "0 0 * * *"}
    for schedule in (both, {}):
        r = await client.post(f"{SUBSCRIPTIONS}/schedule-check", json=schedule)
        assert r.status_code == 422, r.text


# ---------------------------------------------------------------- subscribing


async def test_the_backfill_choices_show_their_counts_before_confirmation(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """SUB-2, ING-4: new items only queues nothing; the others say how many they queue."""
    preview_id = await preview(client, world, CHANNEL_URL)
    new = (await estimate(client, world, preview_id)).json()
    assert new["listed"] == 3 and new["would_queue"] == 0 and new["before_backfill"] == 3
    assert len(new["schedule"]["upcoming"]) == 3
    recent = (await estimate(client, world, preview_id, backfill="recent", backfill_count=2)).json()
    assert recent["would_queue"] == 2
    everything = (await estimate(client, world, preview_id, backfill="all")).json()
    assert everything["would_queue"] == 3
    await world.add(OPENING)
    assert (await estimate(client, world, preview_id, backfill="all")).json()["would_queue"] == 2
    # Estimating queues nothing.
    async with AsyncSession(world.engine) as db:
        assert await db.scalar(select(func.count()).select_from(Subscription)) == 0


async def test_the_estimate_applies_the_title_filter(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """SUB-7."""
    preview_id = await preview(client, world, CHANNEL_URL)
    choice = {"backfill": "all", "title_filter": {"text": "warm-up", "mode": "exclude"}}
    body = (await estimate(client, world, preview_id, **choice)).json()
    assert body["would_queue"] == 2 and body["filtered"] == 1


async def test_a_recent_backfill_needs_its_count(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    preview_id = await preview(client, world, CHANNEL_URL)
    assert (await estimate(client, world, preview_id, backfill="recent")).status_code == 422
    r = await estimate(client, world, preview_id, backfill="all", backfill_count=2)
    assert r.status_code == 422


async def test_subscribing_creates_it_and_runs_it_once_at_once(
    client: httpx.AsyncClient, world: World, worker: Worker, actor: Actor
):
    """SUB-1, SUB-2, SUB-5: the first run applies the backfill choice and reports its counts."""
    preview_id = await preview(client, world, PLAYLIST_URL)
    r = await subscribe(client, world, preview_id, backfill="recent", backfill_count=1)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["kind"] == "playlist"
    assert created["external_id"] == "synthetic-playlist"
    assert created["source"]["id"] == world.source_instance_id
    assert created["backfill"] == "recent" and created["backfill_count"] == 1
    assert created["paused"] is False
    assert created["schedule"]["preset"] == "hourly"
    assert dt.datetime.fromisoformat(created["next_run_at"]) > dt.datetime.now(dt.UTC)
    assert await audited(world.engine, "subscriptions.create") == 1

    body = await settled(client, created["id"])
    run = body["last_run"]
    assert run["job"]["status"] == JobStatus.SUCCEEDED
    assert run["job"]["kind"] == DISCOVER
    assert run["counts"] == {
        "found": 2, "queued": 1, "skipped": 1, "in_library": 0,
        "live_or_upcoming": 0, "filtered": 0, "before_backfill": 1,
    }  # fmt: skip
    assert body["needs_attention"] is False
    async with AsyncSession(world.engine) as db:
        performances = (await db.scalars(select(Performance))).all()
    assert [p.subscription_id for p in performances] == [created["id"]]


async def test_subscribing_with_a_title_filter_keeps_it(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    preview_id = await preview(client, world, CHANNEL_URL)
    choice = {"title_filter": {"text": "  Closing ", "mode": "include"}}
    created = (await subscribe(client, world, preview_id, **choice)).json()
    assert created["title_filter"] == {"text": "Closing", "mode": "include"}
    listed = (await client.get(SUBSCRIPTIONS)).json()
    assert [s["title_filter"] for s in listed["items"]] == [created["title_filter"]]


async def test_subscribing_twice_is_refused(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    preview_id = await preview(client, world, CHANNEL_URL)
    assert (await subscribe(client, world, preview_id)).status_code == 201
    again = await subscribe(client, world, preview_id)
    assert again.status_code == 409, again.text
    refused = again.json()
    subscription_id = (await client.get(SUBSCRIPTIONS)).json()["items"][0]["id"]
    assert refused["code"] == "subscription.exists"
    # It says it is subscribed already, and where that subscription is.
    assert refused["message"] == (
        f"This library is already subscribed to this channel, as subscription "
        f"{subscription_id}: /api/v1/subscriptions/{subscription_id}."
    )
    assert "in the Archive, under Subscriptions" in refused["hint"]
    # The estimate names it before the operator tries.
    assert (await estimate(client, world, preview_id)).json()["subscribed"] == subscription_id


async def test_a_listing_not_subscribed_to_names_no_subscription(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    preview_id = await preview(client, world, CHANNEL_URL)
    body = (await estimate(client, world, preview_id, backfill="all")).json()
    assert body["subscribed"] is None and body["truncated"] is False and body["at_least"] is False


async def stand_in_preview(client: httpx.AsyncClient, world: World, items: int) -> int:
    """A preview of the channel whose listing was cut off after ``items`` items."""
    r = await client.post(previews(world), json={"url": CHANNEL_URL})
    preview_job = r.json()["id"]
    async with AsyncSession(world.engine) as db:
        job = await db.get(Job, preview_job)
        assert job is not None
        job.status, job.finished_at = JobStatus.SUCCEEDED, utcnow()
        job.result = {
            "kind": "channel",
            "items": [
                {"id": f"synthetic{i:04d}", "title": f"Synthetic Set {i}", "live_status": "none"}
                for i in range(items)
            ],
            "truncated": True,
        }
        await db.commit()
    return preview_job


@pytest.mark.parametrize(
    ("choice", "at_least"),
    [
        ({"backfill": "all"}, True),
        ({"backfill": "recent", "backfill_count": 5}, True),
        ({"backfill": "recent", "backfill_count": 4}, False),
        ({"backfill": "new"}, False),
    ],
)
async def test_a_count_past_a_cut_off_listing_is_a_lower_bound(
    client: httpx.AsyncClient, world: World, choice: dict[str, Any], at_least: bool
):
    """SUB-2: where the listing holds more than was read, the count says "or more"."""
    preview_id = await stand_in_preview(client, world, 4)
    body = (await estimate(client, world, preview_id, **choice)).json()
    assert body["truncated"] is True
    assert body["at_least"] is at_least


async def test_a_single_recording_cannot_be_subscribed_to(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    preview_id = await preview(client, world, ITEM_URL)
    r = await subscribe(client, world, preview_id)
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "subscription.not_a_listing"
    assert (await estimate(client, world, preview_id)).status_code == 409


async def test_a_preview_not_yet_fetched_cannot_be_subscribed_to(
    client: httpx.AsyncClient, world: World
):
    """No worker: the preview stays queued."""
    r = await client.post(previews(world), json={"url": CHANNEL_URL})
    preview_id = r.json()["id"]
    r = await subscribe(client, world, preview_id)
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "ingest.preview_not_ready"


async def test_an_invalid_schedule_is_refused_when_subscribing(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    preview_id = await preview(client, world, CHANNEL_URL)
    r = await subscribe(client, world, preview_id, schedule={"cron": "not a schedule"})
    assert r.status_code == 422, r.text
    assert [f["field"] for f in r.json()["fields"]] == ["schedule.cron"]


# ---------------------------------------------------------------- managing them


async def subscribed(client: httpx.AsyncClient, world: World) -> int:
    preview_id = await preview(client, world, CHANNEL_URL)
    r = await subscribe(client, world, preview_id)
    assert r.status_code == 201, r.text
    subscription_id = r.json()["id"]
    await settled(client, subscription_id)
    return subscription_id


async def test_a_subscription_can_be_paused_and_resumed(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """SUB-4. Idempotent; resuming plans the next run from now."""
    subscription_id = await subscribed(client, world)
    for _ in range(2):
        r = await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/pause")
        assert r.status_code == 200, r.text
        assert r.json()["paused"] is True and r.json()["next_run_at"] is None
    async with AsyncSession(world.engine) as db:
        schedule = await db.scalar(select(Schedule))
        assert schedule is not None and schedule.enabled is False
    r = await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/resume")
    assert r.status_code == 200, r.text
    assert r.json()["paused"] is False
    assert dt.datetime.fromisoformat(r.json()["next_run_at"]) > dt.datetime.now(dt.UTC)
    assert await audited(world.engine, "subscriptions.update") == 3


async def test_a_subscription_can_be_run_now(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """SUB-4, SUB-5: even while paused."""
    subscription_id = await subscribed(client, world)
    await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/pause")
    r = await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/run")
    assert r.status_code == 202, r.text
    body = r.json()
    run_id = (body["active_run"] or body["last_run"]["job"])["id"]
    body = await settled(client, subscription_id)
    assert body["last_run"]["job"]["id"] == run_id
    assert body["last_run"]["counts"]["found"] == 0
    assert await audited(world.engine, "subscriptions.run") == 1


async def test_running_a_subscription_twice_queues_one_run(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """API-5: while a run is queued, asking again answers with the same run."""
    subscription_id = await subscribed(client, world)
    await worker.stop(dt.timedelta(seconds=2))  # so that the run stays queued
    first = await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/run")
    assert first.status_code == 202, first.text
    again = await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/run")
    assert again.status_code == 202, again.text
    assert first.json()["active_run"] is not None
    assert again.json()["active_run"]["id"] == first.json()["active_run"]["id"]
    async with AsyncSession(world.engine) as db:
        runs = (
            await db.scalars(
                select(Job.id).where(Job.kind == DISCOVER, Job.status == JobStatus.QUEUED)
            )
        ).all()
    assert runs == [first.json()["active_run"]["id"]]


async def test_a_subscription_whose_last_three_runs_failed_needs_attention(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """SUB-5."""
    subscription_id = await subscribed(client, world)

    async def finish(status: str) -> None:
        now = utcnow()
        async with AsyncSession(world.engine) as db:
            db.add(
                Job(
                    kind=DISCOVER, status=status, library_id=world.library_id,
                    subscription_id=subscription_id, attempts=5, started_at=now, finished_at=now,
                    error={"code": "plugin.service_unavailable", "message": "Unreachable.",
                           "hint": None, "retryable": True},
                )
            )  # fmt: skip
            await db.commit()

    for _ in range(2):
        await finish(JobStatus.FAILED)
    body = (await client.get(f"{SUBSCRIPTIONS}/{subscription_id}")).json()
    assert body["needs_attention"] is False
    await finish(JobStatus.FAILED)
    body = (await client.get(f"{SUBSCRIPTIONS}/{subscription_id}")).json()
    assert body["needs_attention"] is True
    assert body["last_run"]["job"]["status"] == JobStatus.FAILED
    assert body["last_run"]["job"]["error"]["code"] == "plugin.service_unavailable"
    assert body["last_run"]["counts"] is None
    await finish(JobStatus.SUCCEEDED)
    assert (await client.get(f"{SUBSCRIPTIONS}/{subscription_id}")).json()[
        "needs_attention"
    ] is False


async def test_deleting_a_subscription_keeps_its_performances(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    """SUB-4."""
    preview_id = await preview(client, world, PLAYLIST_URL)
    subscription_id = (await subscribe(client, world, preview_id, backfill="all")).json()["id"]
    await settled(client, subscription_id)
    r = await client.delete(f"{SUBSCRIPTIONS}/{subscription_id}")
    assert r.status_code == 204, r.text
    assert (await client.get(f"{SUBSCRIPTIONS}/{subscription_id}")).status_code == 404
    assert (await client.delete(f"{SUBSCRIPTIONS}/{subscription_id}")).status_code == 404
    async with AsyncSession(world.engine) as db:
        performances = (await db.scalars(select(Performance))).all()
        runs = (await db.scalars(select(Job).where(Job.kind == DISCOVER))).all()
    assert len(performances) == 2
    assert {p.subscription_id for p in performances} == {None}
    assert len(runs) == 1  # its run is kept, for Activity
    assert await audited(world.engine, "subscriptions.delete") == 1


async def test_deleting_a_subscription_cancels_its_queued_run(
    client: httpx.AsyncClient, world: World
):
    """No worker: the first run stays queued until the delete cancels it."""
    r = await client.post(previews(world), json={"url": CHANNEL_URL})
    preview_job = r.json()["id"]
    async with AsyncSession(world.engine) as db:  # stand in for the preview job
        job = await db.get(Job, preview_job)
        assert job is not None
        job.status, job.finished_at = JobStatus.SUCCEEDED, utcnow()
        job.result = {"kind": "channel", "items": [], "truncated": False}
        await db.commit()
    subscription_id = (await subscribe(client, world, preview_job)).json()["id"]
    assert (await client.delete(f"{SUBSCRIPTIONS}/{subscription_id}")).status_code == 204
    async with AsyncSession(world.engine) as db:
        statuses = (await db.scalars(select(Job.status).where(Job.kind == DISCOVER))).all()
    assert statuses == [JobStatus.CANCELLED]


async def test_the_list_shows_every_subscription(
    client: httpx.AsyncClient, world: World, worker: Worker
):
    first = await subscribed(client, world)
    preview_id = await preview(client, world, PLAYLIST_URL)
    second = (await subscribe(client, world, preview_id, schedule={"preset": "daily"})).json()["id"]
    body = (await client.get(SUBSCRIPTIONS)).json()
    assert [s["id"] for s in body["items"]] == [first, second]
    assert [s["schedule"]["preset"] for s in body["items"]] == ["hourly", "daily"]
    assert body["next_cursor"] is None


async def test_an_unknown_subscription_is_not_found(client: httpx.AsyncClient, world: World):
    for method, path in (
        ("GET", f"{SUBSCRIPTIONS}/999999"),
        ("POST", f"{SUBSCRIPTIONS}/999999/pause"),
        ("POST", f"{SUBSCRIPTIONS}/999999/resume"),
        ("POST", f"{SUBSCRIPTIONS}/999999/run"),
        ("DELETE", f"{SUBSCRIPTIONS}/999999"),
    ):
        r = await client.request(method, path)
        assert r.status_code == 404, (method, path, r.text)


async def test_a_run_queued_by_hand_names_who_asked(
    client: httpx.AsyncClient, world: World, worker: Worker, actor: Actor
):
    subscription_id = await subscribed(client, world)
    await client.post(f"{SUBSCRIPTIONS}/{subscription_id}/run")
    await settled(client, subscription_id)
    async with AsyncSession(world.engine) as db:
        creators = (
            await db.scalars(select(Job.created_by).where(Job.kind == DISCOVER).order_by(Job.id))
        ).all()
    assert creators == [actor.user_id, actor.user_id]

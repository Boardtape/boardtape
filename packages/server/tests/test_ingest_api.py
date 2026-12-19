# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ingest routes and the preview job (work package 4.7; ING-1 to ING-5, ING-12, API-5).

The app is driven over ASGI with ``httpx``, with a fake actor source in place
of a session. Its library is a temporary folder with the local storage driver,
and its source is the SDK's ``FakeSource`` (``pipeline_harness``), so nothing
here uses the network: the thumbnail host is an ``httpx.MockTransport``. Tests
run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names
one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import (
    CLOSING,
    OPENING,
    WARM_UP,
    ThumbnailSource,
    World,
    clear,
    library_files,
    make_instances,
    make_world,
    thumbnail_png,
    wait_for,
)
from sqlalchemy import Table, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.storage_local import LocalStorage
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    PluginInstance,
    Recording,
    Role,
    User,
)
from boardtape.jobs import Backoff, Worker, job_log_writer
from boardtape.pipeline import preview as module
from boardtape.pipeline.preview import MAX_LISTING_ITEMS, PREVIEW
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk import JobContext, LiveStatus, SourceItem, SourceMetadata, Thumbnail
from boardtape_sdk.testing import FakeJobContext, FakeRecording, FakeSource, FakeSourceConfig

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-ingest-admin"
RECOGNISE = "/api/v1/ingest/recognise"
THUMBNAIL_URL = "https://thumbnails.invalid/SyntheticC3.png"


def item_url(item_id: str) -> str:
    return f"https://fake.invalid/item/{item_id}"


PLAYLIST_URL = "https://fake.invalid/playlist/synthetic-playlist"
CHANNEL_URL = "https://fake.invalid/channel/synthetic-channel"


class ThumbnailedSource(ThumbnailSource):
    """The pipeline's fake source, whose metadata also offers a thumbnail, as YouTube's does."""

    thumbnail_hosts: frozenset[str] = frozenset({"thumbnails.invalid"})

    async def metadata(self, item: SourceItem, ctx: JobContext) -> SourceMetadata:
        metadata = await super().metadata(item, ctx)
        return metadata.model_copy(
            update={
                "thumbnails": (
                    Thumbnail(url="https://thumbnails.invalid/small.png", width=120, height=90),
                    Thumbnail(url=THUMBNAIL_URL, width=640, height=360),
                    Thumbnail(url="https://thumbnails.invalid/huge.png", width=1920, height=1080),
                )
            }
        )


PLUGINS = [
    LoadedPlugin("boardtape.sources", "fake", ThumbnailedSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
]


def recording(item_id: str, **fields: Any) -> dict[str, Any]:
    """A fake recording's configuration, with its defaults."""
    return {
        "id": item_id,
        "title": f"Synthetic Artist - {item_id}",
        "published_at": "2026-03-04T20:00:00Z",
        **fields,
    }


def default_recordings() -> list[dict[str, Any]]:
    return [r.model_dump(mode="json") for r in FakeSourceConfig().recordings]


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
        return f"sqlite+aiosqlite:///{tmp_path / 'ingest.db'}"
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
        manager = make_instances(http, PLUGINS)
        yield manager
        await manager.aclose()


@pytest.fixture
def source_config() -> dict[str, Any] | None:
    return None


@pytest.fixture
async def world(
    engine: AsyncEngine,
    instances: PluginInstances,
    tmp_path: Path,
    source_config: dict[str, Any] | None,
) -> World:
    return await make_world(
        engine, instances, tmp_path / "library", tmp_path / "work", source_config=source_config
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
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=7)


@pytest.fixture
def signed_in() -> bool:
    return True


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    actor: Actor,
    signed_in: bool,
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = world.engine
    app.state.actor_sources = (ActorSource(actor if signed_in else None),)
    app.state.plugin_instances = world.instances
    app.state.job_backend = world.backend
    app.state.pipeline = world.pipeline
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


def thumbnail_host(request: httpx.Request) -> httpx.Response:
    """The source's image host: the PNG for the thumbnail asked for, nothing else."""
    if str(request.url) == THUMBNAIL_URL:
        return httpx.Response(200, content=thumbnail_png(), headers={"content-type": "image/png"})
    return httpx.Response(404)


@pytest.fixture
def image_host() -> Callable[[httpx.Request], httpx.Response]:
    return thumbnail_host


@pytest.fixture
async def worker(
    world: World, image_host: Callable[[httpx.Request], httpx.Response]
) -> AsyncIterator[Worker]:
    """The job worker, whose jobs' HTTP client reaches only the fake image host."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(image_host)) as http:
        worker = Worker(
            world.backend,
            world.pipeline.handlers(),
            work_dir=world.work_dir,
            write_log=job_log_writer(world.engine),
            http=http,
            poll_every=dt.timedelta(milliseconds=50),
            progress_every=dt.timedelta(milliseconds=100),
            backoff=Backoff(first=dt.timedelta(milliseconds=50), longest=dt.timedelta(seconds=1)),
        )
        await worker.start()
        try:
            yield worker
        finally:
            await worker.stop(dt.timedelta(seconds=5))


def previews(world: World) -> str:
    return f"/api/v1/libraries/{world.library_id}/ingest/previews"


async def ask_preview(client: httpx.AsyncClient, world: World, url: str) -> dict[str, Any]:
    r = await client.post(previews(world), json={"url": url})
    assert r.status_code == 202, r.text
    return r.json()


async def settled_preview(
    client: httpx.AsyncClient, world: World, preview_id: int, *, within: float = 30
) -> dict[str, Any]:
    """The preview once its job has finished."""
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=within)
    while True:
        r = await client.get(f"{previews(world)}/{preview_id}")
        assert r.status_code == 200, r.text
        body = r.json()
        if body["job"]["status"] in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
            return body
        assert dt.datetime.now(dt.UTC) < deadline, f"the preview is still {body['job']['status']}"
        await asyncio.sleep(0.05)


async def fetched(client: httpx.AsyncClient, world: World, url: str) -> dict[str, Any]:
    return await settled_preview(client, world, (await ask_preview(client, world, url))["id"])


async def confirm(client: httpx.AsyncClient, world: World, preview_id: int) -> httpx.Response:
    return await client.post(f"{previews(world)}/{preview_id}/confirm")


async def count(engine: AsyncEngine, model: type[Any]) -> int:
    async with AsyncSession(engine) as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


# ---------------------------------------------------------------- recognise


@pytest.mark.parametrize(
    ("url", "kind", "ref_id"),
    [
        (item_url(CLOSING), "item", CLOSING),
        (f"  {item_url(CLOSING)}  ", "item", CLOSING),
        (PLAYLIST_URL, "playlist", "synthetic-playlist"),
        (CHANNEL_URL, "channel", "synthetic-channel"),
    ],
)
async def test_a_url_is_recognised_offline(
    client: httpx.AsyncClient, world: World, url: str, kind: str, ref_id: str
):
    """ING-2: the source that claims it, what kind of address it is, and its canonical form."""
    r = await client.post(RECOGNISE, json={"url": url})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"] == url.strip()
    assert body["message"] is None
    assert body["recognised"] == {
        "source": {"id": world.source_instance_id, "plugin": "fake", "name": "Synthetic Source"},
        "kind": kind,
        "id": ref_id,
        "canonical_url": f"https://fake.invalid/{kind}/{ref_id}",
    }
    # Recognising queues nothing (ING-1).
    assert await count(world.engine, Job) == 0


async def test_an_unsupported_url_names_the_sources_and_what_they_accept(
    client: httpx.AsyncClient, world: World
):
    """ING-2: an unsupported URL says which sources are installed and what they accept."""
    r = await client.post(RECOGNISE, json={"url": "https://elsewhere.invalid/watch?v=1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognised"] is None
    assert body["message"] == "No source recognises this address."
    assert "fake (item, playlist, channel)" in body["hint"]
    assert body["sources"] == [
        {
            "plugin": "fake",
            "accepts": ["item", "playlist", "channel"],
            "instances": [
                {"id": world.source_instance_id, "plugin": "fake", "name": "Synthetic Source"}
            ],
        }
    ]


async def test_with_no_source_set_up_it_says_so(client: httpx.AsyncClient, world: World):
    async with AsyncSession(world.engine) as db:
        row = await db.get(PluginInstance, world.source_instance_id)
        assert row is not None
        row.enabled = False
        await db.commit()
    r = await client.post(RECOGNISE, json={"url": item_url(CLOSING)})
    body = r.json()
    assert body["recognised"] is None
    assert body["hint"] == "No source is set up yet. Installed source plugins: fake."
    assert body["sources"][0]["instances"] == []


@pytest.mark.parametrize("url", ["", "   ", "x" * 4097])
async def test_a_url_must_be_given_and_not_too_long(client: httpx.AsyncClient, url: str):
    r = await client.post(RECOGNISE, json={"url": url})
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("signed_in", [False])
async def test_every_route_needs_a_signed_in_actor(client: httpx.AsyncClient, world: World):
    base = previews(world)
    calls = [
        client.post(RECOGNISE, json={"url": item_url(CLOSING)}),
        client.post(base, json={"url": item_url(CLOSING)}),
        client.get(f"{base}/1"),
        client.get(f"{base}/1/thumbnail"),
        client.post(f"{base}/1/confirm"),
    ]
    for call in calls:
        r = await call
        assert r.status_code == 401, r.text
        assert r.json()["code"] == "auth.unauthenticated"


# ---------------------------------------------------------------- previews


async def test_a_preview_is_a_job_queued_once(client: httpx.AsyncClient, world: World):
    """ING-3: fetching the preview is a job; asking again while it waits returns it."""
    first = await ask_preview(client, world, item_url(CLOSING))
    assert first["job"]["kind"] == PREVIEW
    assert first["job"]["status"] == JobStatus.QUEUED
    assert first["job"]["library_id"] == world.library_id
    assert first["kind"] == "item"
    assert first["url"] == item_url(CLOSING)
    assert first["canonical_url"] == item_url(CLOSING)
    assert first["item"] is None and first["listing"] is None
    assert first["can_confirm"] is False
    assert first["reason"] == "The preview is still being fetched."
    again = await ask_preview(client, world, item_url(CLOSING))
    assert again["id"] == first["id"]
    assert await count(world.engine, Job) == 1
    assert await count(world.engine, Performance) == 0


async def test_an_unrecognised_url_gets_no_preview(client: httpx.AsyncClient, world: World):
    r = await client.post(previews(world), json={"url": "https://elsewhere.invalid/x"})
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "ingest.unrecognised"
    assert body["fields"][0]["field"] == "url"
    assert "fake (item, playlist, channel)" in body["hint"]
    assert await count(world.engine, Job) == 0


async def test_a_library_that_does_not_exist(client: httpx.AsyncClient, world: World):
    r = await client.post(
        f"/api/v1/libraries/{world.library_id + 99}/ingest/previews",
        json={"url": item_url(CLOSING)},
    )
    assert r.status_code == 404, r.text


async def test_a_preview_belongs_to_its_library(client: httpx.AsyncClient, world: World):
    preview = await ask_preview(client, world, item_url(CLOSING))
    other = f"/api/v1/libraries/{world.library_id + 99}/ingest/previews/{preview['id']}"
    assert (await client.get(other)).status_code == 404
    assert (await client.post(f"{other}/confirm")).status_code == 404
    # A job that is not a preview is not one either.
    async with AsyncSession(world.engine, expire_on_commit=False) as db:
        job = Job(kind="development.fake", library_id=world.library_id)
        db.add(job)
        await db.commit()
        job_id = job.id
    assert (await client.get(f"{previews(world)}/{job_id}")).status_code == 404


@pytest.mark.usefixtures("worker")
async def test_an_item_preview_shows_what_the_source_says(client: httpx.AsyncClient, world: World):
    """ING-3: title, uploader, duration and thumbnail, and that it is not in the library yet."""
    preview = await fetched(client, world, item_url(CLOSING))
    assert preview["job"]["status"] == JobStatus.SUCCEEDED
    assert preview["item"] == {
        "title": "Synthetic Artist - Closing Set",
        "uploader": "Synthetic Channel",
        "duration_ms": 9000,
        "upload_date": "2026-03-03",
        "live_status": "none",
        "thumbnail": True,
        "in_library": None,
    }
    assert preview["can_confirm"] is True
    assert preview["reason"] is None
    # The thumbnail, fetched and re-encoded by the server, at most 480 pixels wide.
    r = await client.get(f"{previews(world)}/{preview['id']}/thumbnail")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content.startswith(b"\xff\xd8")
    # Still nothing queued for the library (ING-1).
    assert await count(world.engine, Performance) == 0


def no_thumbnails(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


@pytest.mark.parametrize("image_host", [no_thumbnails])
@pytest.mark.usefixtures("worker")
async def test_a_thumbnail_that_cannot_be_fetched_leaves_none(
    client: httpx.AsyncClient, world: World
):
    preview = await fetched(client, world, item_url(CLOSING))
    assert preview["job"]["status"] == JobStatus.SUCCEEDED
    assert preview["item"]["thumbnail"] is False
    assert preview["can_confirm"] is True
    r = await client.get(f"{previews(world)}/{preview['id']}/thumbnail")
    assert r.status_code == 404


@pytest.mark.usefixtures("worker")
async def test_a_thumbnail_on_an_undeclared_host_is_not_fetched(
    client: httpx.AsyncClient, world: World, monkeypatch: pytest.MonkeyPatch
):
    """SEC-5: the preview fetches only from the hosts the source instance declares."""
    monkeypatch.setattr(ThumbnailedSource, "thumbnail_hosts", frozenset({"other.invalid"}))
    preview = await fetched(client, world, item_url(CLOSING))
    assert preview["job"]["status"] == JobStatus.SUCCEEDED
    assert preview["item"]["thumbnail"] is False
    assert preview["can_confirm"] is True


@pytest.mark.usefixtures("worker")
async def test_confirming_adds_the_item_once(client: httpx.AsyncClient, world: World):
    """ING-12, API-5, PIPE-3: the performance and its jobs; again, the same ones."""
    preview = await fetched(client, world, item_url(OPENING))
    r = await confirm(client, world, preview["id"])
    assert r.status_code == 200, r.text
    added = r.json()
    assert added["library_id"] == world.library_id
    assert added["skipped_live_or_upcoming"] == 0
    [performance] = added["performances"]
    assert performance["created"] is True
    assert [job["kind"] for job in performance["jobs"]] == ["pipeline.ingest"]
    # The preview's metadata went with it, so the performance has its title at once.
    async with AsyncSession(world.engine) as db:
        row = await db.get(Performance, performance["performance_id"])
        assert row is not None
        assert row.title == "Synthetic Artist - Opening Set"

    again = await confirm(client, world, preview["id"])
    assert again.status_code == 200, again.text
    [same] = again.json()["performances"]
    assert same["performance_id"] == performance["performance_id"]
    assert same["created"] is False
    assert same["jobs"][0]["id"] == performance["jobs"][0]["id"]

    # A fresh preview of the same URL says it is in the library, and confirming
    # it returns the same performance too.
    fresh = await fetched(client, world, item_url(OPENING))
    assert fresh["item"]["in_library"]["id"] == performance["performance_id"]
    assert fresh["can_confirm"] is True
    [third] = (await confirm(client, world, fresh["id"])).json()["performances"]
    assert third["performance_id"] == performance["performance_id"]
    assert await count(world.engine, Performance) == 1


@pytest.mark.usefixtures("worker")
async def test_a_confirmed_item_is_published(client: httpx.AsyncClient, world: World):
    """S2 up to the published file, through the routes: no input after confirmation."""
    preview = await fetched(client, world, item_url(CLOSING))
    [performance] = (await confirm(client, world, preview["id"])).json()["performances"]
    published = await wait_for(
        world.engine,
        performance["performance_id"],
        PerformanceState.PUBLISHED,
        PerformanceState.NEEDS_ATTENTION,
    )
    assert published.state == PerformanceState.PUBLISHED
    files = library_files(world.root)
    assert any(key.endswith(".m4a") for key in files)
    assert any(key.endswith(".jpg") for key in files)


async def test_a_preview_not_fetched_yet_cannot_be_confirmed(
    client: httpx.AsyncClient, world: World
):
    preview = await ask_preview(client, world, item_url(CLOSING))
    r = await confirm(client, world, preview["id"])
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "ingest.preview_not_ready"
    assert r.json()["message"] == "The preview is still being fetched."
    assert await count(world.engine, Performance) == 0


async def test_a_preview_can_be_cancelled(client: httpx.AsyncClient, world: World):
    """ING-3: the preview is a cancellable step, through the job's own cancel.

    No worker runs, so the preview is still queued when it is cancelled: a
    running one could finish first, which would make the test a race.
    """
    preview = await ask_preview(client, world, item_url(CLOSING))
    assert preview["job"]["status"] == JobStatus.QUEUED
    r = await client.post(f"/api/v1/jobs/{preview['id']}/cancel")
    assert r.status_code == 200, r.text
    settled = await settled_preview(client, world, preview["id"])
    assert settled["job"]["status"] == JobStatus.CANCELLED
    assert settled["reason"] == "The preview was cancelled."
    assert (await confirm(client, world, preview["id"])).status_code == 409


@pytest.mark.parametrize(
    "source_config",
    [{"recordings": [recording("SyntheticGone1", unavailable=True)], "playlists": {}}],
)
@pytest.mark.usefixtures("worker")
async def test_a_failed_preview_is_explained_like_any_job(client: httpx.AsyncClient, world: World):
    """ING-3: the preview job's failure is its error, with a code, a message and a hint."""
    preview = await fetched(client, world, item_url("SyntheticGone1"))
    assert preview["job"]["status"] == JobStatus.FAILED
    error = preview["job"]["error"]
    assert error["code"]
    assert error["message"]
    assert preview["can_confirm"] is False
    assert preview["reason"] == "The preview could not be fetched."
    assert (await confirm(client, world, preview["id"])).status_code == 409
    assert await count(world.engine, Performance) == 0


@pytest.mark.parametrize(
    ("source_config", "item_id", "words"),
    [
        (
            {"recordings": [recording("SyntheticLive1", live_status="live")], "playlists": {}},
            "SyntheticLive1",
            "live stream",
        ),
        (
            {"recordings": [recording("SyntheticSoon1", live_status="upcoming")], "playlists": {}},
            "SyntheticSoon1",
            "upcoming",
        ),
    ],
)
@pytest.mark.usefixtures("worker")
async def test_a_live_or_upcoming_item_is_refused(
    client: httpx.AsyncClient, world: World, item_id: str, words: str
):
    """ING-5: refused with that reason, and never queued."""
    preview = await fetched(client, world, item_url(item_id))
    assert preview["job"]["status"] == JobStatus.SUCCEEDED
    assert preview["item"]["live_status"] in (LiveStatus.LIVE, LiveStatus.UPCOMING)
    assert preview["can_confirm"] is False
    assert words in preview["reason"]
    r = await confirm(client, world, preview["id"])
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "ingest.live_or_upcoming"
    assert words in r.json()["message"]
    assert r.json()["hint"]
    assert await count(world.engine, Performance) == 0


# ---------------------------------------------------------------- playlists and channels


@pytest.mark.usefixtures("worker")
async def test_a_playlist_says_how_many_items_it_would_queue(
    client: httpx.AsyncClient, world: World
):
    """ING-4: before confirmation, the count; confirming adds each item once."""
    await world.add(OPENING)  # one of the playlist's two is in the library already
    preview = await fetched(client, world, PLAYLIST_URL)
    assert preview["kind"] == "playlist"
    assert preview["item"] is None
    assert preview["listing"] == {
        "total": 2,
        "live_or_upcoming": 0,
        "in_library": 1,
        "to_queue": 1,
        "truncated": False,
    }
    assert preview["can_confirm"] is True
    r = await confirm(client, world, preview["id"])
    assert r.status_code == 200, r.text
    performances = r.json()["performances"]
    assert sorted(p["created"] for p in performances) == [False, True]
    assert await count(world.engine, Performance) == 2
    again = (await confirm(client, world, preview["id"])).json()["performances"]
    assert {p["performance_id"] for p in again} == {p["performance_id"] for p in performances}
    assert all(not p["created"] for p in again)
    # Afterwards the same playlist would queue nothing more.
    fresh = await fetched(client, world, PLAYLIST_URL)
    assert fresh["listing"]["in_library"] == 2
    assert fresh["listing"]["to_queue"] == 0


LIVE_CHANNEL = {
    "recordings": [
        *default_recordings(),
        recording("SyntheticLive1", live_status="live"),
        recording("SyntheticSoon1", live_status="upcoming"),
    ],
}


@pytest.mark.parametrize("source_config", [LIVE_CHANNEL])
@pytest.mark.usefixtures("worker")
async def test_a_channel_leaves_out_live_and_upcoming_items(
    client: httpx.AsyncClient, world: World
):
    """ING-4, ING-5: the live and upcoming items are counted apart and never queued."""
    preview = await fetched(client, world, CHANNEL_URL)
    assert preview["listing"] == {
        "total": 5,
        "live_or_upcoming": 2,
        "in_library": 0,
        "to_queue": 3,
        "truncated": False,
    }
    added = (await confirm(client, world, preview["id"])).json()
    assert added["skipped_live_or_upcoming"] == 2
    assert len(added["performances"]) == 3
    async with AsyncSession(world.engine) as db:
        added_ids = set((await db.scalars(select(Recording.external_id))).all())
    # Not the titles: the running worker's ingest jobs may have filled them in.
    assert added_ids == {CLOSING, WARM_UP, OPENING}
    assert await count(world.engine, Performance) == 3


@pytest.mark.parametrize(
    "source_config",
    [{"recordings": [recording("SyntheticLive1", live_status="live")], "playlists": {}}],
)
@pytest.mark.usefixtures("worker")
async def test_a_channel_of_only_live_items_cannot_be_confirmed(
    client: httpx.AsyncClient, world: World
):
    preview = await fetched(client, world, CHANNEL_URL)
    assert preview["listing"]["to_queue"] == 0
    assert preview["can_confirm"] is False
    assert preview["reason"] == "Every item it lists is live or upcoming."
    assert (await confirm(client, world, preview["id"])).status_code == 409


async def test_a_listing_preview_lists_at_most_the_newest_items(
    world: World, monkeypatch: pytest.MonkeyPatch
):
    """A channel longer than the limit keeps its newest items, and says it was cut."""
    monkeypatch.setattr(module, "MAX_LISTING_ITEMS", 2)
    assert MAX_LISTING_ITEMS > 2
    job = await world.backend.enqueue(
        module.preview_spec(
            library_id=world.library_id,
            source_instance_id=world.source_instance_id,
            ref=FakeSource().claims(CHANNEL_URL),  # type: ignore[arg-type]
            url=CHANNEL_URL,
            created_by=None,
        )
    )
    result = await module.run_preview(
        world.pipeline.services, job.job, FakeJobContext(workdir=world.work_dir)
    )
    assert [item["id"] for item in result["items"]] == [CLOSING, WARM_UP]
    assert result["truncated"] is True


# ---------------------------------------------------------------- the ingest job


@pytest.mark.parametrize(
    "source_config",
    [{"recordings": [recording("SyntheticLive1", live_status="live")], "playlists": {}}],
)
@pytest.mark.usefixtures("worker")
async def test_the_ingest_job_stops_an_item_that_turned_out_live(world: World):
    """ING-5: an item added with no preview (a listing's) stops before any download."""
    performance_id = await world.add("SyntheticLive1")
    performance = await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    assert performance.state == PerformanceState.NEEDS_ATTENTION
    async with AsyncSession(world.engine) as db:
        jobs = list(
            (await db.scalars(select(Job).where(Job.performance_id == performance_id))).all()
        )
    assert [job.kind for job in jobs] == ["pipeline.ingest"]
    assert jobs[0].error is not None
    assert jobs[0].error["code"] == "ingest.live_or_upcoming"
    source = await world.source()
    assert source.downloads == []


def test_fake_recordings_are_synthetic():
    """The recordings these tests configure pass the fake source's own checks."""
    assert FakeRecording.model_validate(recording("SyntheticLive1", live_status="live"))

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Editing a performance's metadata and replacing its artwork (work package 5.8).

PUB-3, PUB-5, PIPE-4 and ARC-4 through the API: an edit of the title,
performer and date; an artwork upload, its own body limit of 10 MiB while
every other route keeps the global 1 MiB (SEC-4), its removal; and the cover
the page shows. The app is driven over ASGI with ``httpx`` and a fake actor
source, over the pipeline harness's library. Most tests run no worker, so a
republish is seen as the jobs it queues; the ones marked ``ffmpeg`` publish,
edit and publish again, and check that only the changed files were rewritten.
Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import os
import random
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from mutagen.mp4 import MP4
from PIL import Image
from pipeline_harness import (
    CLOSING,
    PLUGINS,
    WARM_UP,
    World,
    clear,
    empty_folders,
    library_files,
    make_instances,
    make_worker,
    make_world,
    retry_as_operator,
    wait_for,
)
from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.guards import MAX_BODY_BYTES
from boardtape.api.v1.performances import (
    ARTWORK_BODY_LIMIT_BYTES,
    ARTWORK_MAX_BYTES,
    _thumbnail_missing,  # pyright: ignore[reportPrivateUsage]
)
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.storage_local import LocalStorage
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
    Publication,
    PublicationFile,
    Recording,
    Role,
    User,
)
from boardtape.pipeline.core import PLAN, PROBE, PUBLISH, RENDER
from boardtape.pipeline.layout import fold_key
from boardtape.pipeline.render import ARTWORK_GONE
from boardtape.plugins.instances import PluginInstances
from boardtape_sdk import PluginError, SourceMetadata

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-edit-admin"
#: A layout without the title, so that a new title changes the files' content, not their paths.
BY_SOURCE_ID = "{performer}/{source_id}.m4a"


class ActorSource:
    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'edits-api.db'}"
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
        manager = make_instances(http, PLUGINS)
        yield manager
        await manager.aclose()


@pytest.fixture
def layout() -> str | None:
    return None


@pytest.fixture
async def world(
    engine: AsyncEngine, instances: PluginInstances, tmp_path: Path, layout: str | None
) -> World:
    extra: dict[str, Any] = {"layout": layout} if layout else {}
    return await make_world(engine, instances, tmp_path / "library", tmp_path / "work", **extra)


@pytest.fixture
async def admin(engine: AsyncEngine) -> Actor:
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
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, admin: Actor):
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = world.engine
    app.state.actor_sources = (ActorSource(admin),)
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


def performance_url(performance_id: int) -> str:
    return f"/api/v1/performances/{performance_id}"


def artwork_url(performance_id: int) -> str:
    return f"{performance_url(performance_id)}/artwork"


def png(colour: tuple[int, int, int], size: tuple[int, int] = (80, 60)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, format="PNG")
    return out.getvalue()


def noise_png(at_least: int) -> bytes:
    """A PNG of synthetic noise, which barely compresses: at least ``at_least`` bytes."""
    side = int((at_least / 3) ** 0.5) + 16
    pixels = random.Random(5).randbytes(side * side * 3)
    out = io.BytesIO()
    Image.frombytes("RGB", (side, side), pixels).save(out, format="PNG", compress_level=0)
    data = out.getvalue()
    assert len(data) >= at_least
    return data


BLUE = png((20, 40, 220))
GREEN = png((20, 200, 40))


def upload(data: bytes, name: str = "cover.png", content_type: str = "image/png") -> Any:
    return {"image": (name, data, content_type)}


async def finished_chain(world: World, performance_id: int) -> None:
    """Plan, render and publish succeeded, as after a first publish: no worker runs here.

    The working copy that publish was made from is in place, too.
    """
    await world.keep_working_copy(performance_id)
    async with world.engine.begin() as conn:
        for kind in (PLAN, RENDER, PUBLISH):
            await conn.execute(
                insert(Job).values(
                    kind=kind,
                    status=JobStatus.SUCCEEDED,
                    library_id=world.library_id,
                    performance_id=performance_id,
                    payload={},
                    finished_at=dt.datetime.now(dt.UTC),
                )
            )


async def performance(world: World, performance_id: int) -> Performance:
    async with AsyncSession(world.engine) as db:
        found = await db.get(Performance, performance_id)
    assert found is not None
    return found


async def queued(world: World, performance_id: int) -> list[str]:
    async with AsyncSession(world.engine) as db:
        rows = await db.scalars(
            select(Job.kind)
            .where(Job.performance_id == performance_id, Job.status == JobStatus.QUEUED)
            .order_by(Job.id)
        )
        return list(rows)


async def last_audit(world: World) -> AuditEntry | None:
    async with AsyncSession(world.engine) as db:
        return await db.scalar(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1))


def data_dir(world: World) -> Path:
    return world.pipeline.services.data_dir


def artwork_files(world: World, performance_id: int) -> list[str]:
    folder = data_dir(world) / "artwork" / f"performance-{performance_id}"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def colour_of(jpeg: bytes) -> tuple[int, int, int]:
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.format == "JPEG"
        assert image.width == image.height
        pixel = image.convert("RGB").getpixel((image.width // 2, image.height // 2))
    return cast(tuple[int, int, int], pixel)


def near(a: tuple[int, int, int], b: tuple[int, int, int]) -> bool:
    return all(abs(x - y) <= 12 for x, y in zip(a, b, strict=True))


# ---------------------------------------------------------------- metadata (PUB-5)


async def test_an_edit_stores_the_values_audits_it_and_republishes(
    world: World, client: httpx.AsyncClient, admin: Actor
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)

    r = await client.patch(
        performance_url(performance_id),
        json={
            "title": "  Synthetic\tSunrise Set ",
            "performer": "Synthetic Duo",
            "performed_on": "2026-06-21",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["performance_id"] == performance_id and body["changed"] is True
    assert body["republish"]["kind"] == PLAN
    assert (await queued(world, performance_id))[-3:] == [PLAN, RENDER, PUBLISH]

    edited = await performance(world, performance_id)
    assert edited.title == "Synthetic Sunrise Set"  # cleaned as the source's values are
    assert edited.performer == "Synthetic Duo"
    assert edited.performed_on == dt.date(2026, 6, 21)
    entry = await last_audit(world)
    assert entry is not None and entry.action == "performances.edit"
    assert entry.details == {"fields": ["performed_on", "performer", "title"]}
    assert entry.actor_user_id == admin.user_id

    page = (await client.get(performance_url(performance_id))).json()
    assert (page["title"], page["performer"], page["performed_on"]) == (
        "Synthetic Sunrise Set",
        "Synthetic Duo",
        "2026-06-21",
    )


async def store_source_metadata(world: World, performance_id: int, **fields: Any) -> None:
    """The metadata a fetch of the source stored on the performance's recording."""
    metadata = SourceMetadata(id="synthetic-item", **fields).model_dump(mode="json")
    async with world.engine.begin() as conn:
        await conn.execute(
            update(Recording)
            .where(Recording.performance_id == performance_id)
            .values(metadata_=metadata)
        )


async def test_a_cleared_field_takes_the_source_s_value_in_the_same_save(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await store_source_metadata(
        world,
        performance_id,
        title="Synthetic Source Title",
        uploader="Synthetic Uploader",
        upload_date=dt.date(2026, 5, 2),
    )
    r = await client.patch(
        performance_url(performance_id),
        json={"title": "Synthetic Set", "performer": "Synthetic Duo", "performed_on": "2026-06-21"},
    )
    assert r.status_code == 200, r.text

    r = await client.patch(
        performance_url(performance_id),
        json={"title": None, "performer": " \u200b ", "performed_on": None},
    )
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True  # its republish joins the one the first edit queued
    after = await performance(world, performance_id)
    assert (after.title, after.performer, after.performed_on) == (
        "Synthetic Source Title",
        "Synthetic Uploader",
        dt.date(2026, 5, 2),
    )
    entry = await last_audit(world)
    assert entry is not None and entry.details == {"fields": ["performed_on", "performer", "title"]}

    # Clearing a field that already has the source's value changes nothing.
    before = await queued(world, performance_id)
    r = await client.patch(performance_url(performance_id), json={"title": ""})
    assert r.status_code == 200, r.text
    assert r.json() == {"performance_id": performance_id, "changed": False, "republish": None}
    assert await queued(world, performance_id) == before


async def test_a_cleared_field_stays_empty_when_the_source_has_no_value(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await store_source_metadata(world, performance_id, title="Synthetic Source Title")
    r = await client.patch(
        performance_url(performance_id),
        json={"title": "Synthetic Set", "performer": "Synthetic Duo", "performed_on": "2026-06-21"},
    )
    assert r.status_code == 200, r.text

    r = await client.patch(
        performance_url(performance_id), json={"performer": None, "performed_on": None}
    )
    assert r.status_code == 200, r.text
    after = await performance(world, performance_id)
    assert after.title == "Synthetic Set"  # left out, so kept
    assert after.performer is None and after.performed_on is None


async def test_a_field_left_out_is_kept_and_null_clears_it(world: World, client: httpx.AsyncClient):
    # The recording has no stored metadata here, so a cleared field stays empty.
    performance_id = await world.add(CLOSING)
    r = await client.patch(
        performance_url(performance_id),
        json={"title": "Synthetic Set", "performer": "Synthetic Duo", "performed_on": "2026-06-21"},
    )
    assert r.status_code == 200, r.text
    before = await performance(world, performance_id)

    r = await client.patch(performance_url(performance_id), json={"title": None})
    assert r.status_code == 200, r.text
    after = await performance(world, performance_id)
    assert after.title is None
    assert after.performer == before.performer
    assert after.performed_on == before.performed_on

    r = await client.patch(performance_url(performance_id), json={"performer": " \u200b "})
    assert r.status_code == 200, r.text
    assert (await performance(world, performance_id)).performer is None


async def test_the_same_values_again_change_nothing_and_queue_nothing(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Set"})
    assert r.status_code == 200, r.text
    current = await performance(world, performance_id)
    audited = await last_audit(world)
    waiting = await queued(world, performance_id)

    r = await client.patch(
        performance_url(performance_id),
        json={"title": current.title, "performer": current.performer},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"performance_id": performance_id, "changed": False, "republish": None}
    assert await queued(world, performance_id) == waiting
    latest = await last_audit(world)
    assert (latest.id if latest else None) == (audited.id if audited else None)


@pytest.mark.parametrize(
    "body",
    [
        {"title": "x" * 501},
        {"performer": 7},
        {"performed_on": "21 June"},
        {"state": "published"},
    ],
)
async def test_an_invalid_edit_is_refused_and_stores_nothing(
    world: World, client: httpx.AsyncClient, body: dict[str, Any]
):
    performance_id = await world.add(CLOSING)
    before = await performance(world, performance_id)
    r = await client.patch(performance_url(performance_id), json=body)
    assert r.status_code == 422, r.text
    after = await performance(world, performance_id)
    assert (after.title, after.performer, after.state) == (
        before.title,
        before.performer,
        before.state,
    )


async def test_an_edit_of_a_missing_performance_is_not_found(client: httpx.AsyncClient):
    r = await client.patch(performance_url(987654), json={"title": "Synthetic"})
    assert r.status_code == 404
    assert r.json()["code"] == "http.not_found"


async def test_a_performance_in_the_trash_is_not_edited(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(CLOSING)
    async with world.engine.begin() as conn:
        await conn.execute(
            update(Performance)
            .where(Performance.id == performance_id)
            .values(state=PerformanceState.DELETED, deleted_at=dt.datetime.now(dt.UTC))
        )
    r = await client.patch(performance_url(performance_id), json={"title": "Synthetic"})
    assert r.status_code == 409
    assert r.json()["code"] == "performance.deleted"
    r = await client.put(artwork_url(performance_id), files=upload(BLUE))
    assert r.status_code == 409
    assert artwork_files(world, performance_id) == []


async def test_an_edit_onto_another_performance_s_path_is_refused_naming_both(
    world: World, client: httpx.AsyncClient
):
    """PUB-7: refused before anything is stored, rather than by the plan that follows."""
    mine, theirs = await world.add(CLOSING), await world.add(WARM_UP)
    key = "Synthetic Other/2026-06-21 Synthetic Taken/Synthetic Other - Synthetic Taken.m4a"
    async with AsyncSession(world.engine) as db:
        publication = Publication(library_id=world.library_id, performance_id=theirs)
        db.add(publication)
        await db.flush()
        db.add(
            PublicationFile(
                library_id=world.library_id,
                publication_id=publication.id,
                rendition="audio",
                key=key,
                key_folded=fold_key(key),
                content_hash="sha256:" + "0" * 64,
                size=1,
            )
        )
        await db.commit()
    before = await performance(world, mine)
    waiting = await queued(world, mine)

    r = await client.patch(
        performance_url(mine),
        json={
            "title": "synthetic taken",  # letter case ignored (PUB-9)
            "performer": "Synthetic Other",
            "performed_on": "2026-06-21",
        },
    )
    assert r.status_code == 409, r.text
    error = r.json()
    assert error["code"] == "publish.path_taken"
    assert "synthetic taken" in error["message"]
    message = error["message"].lower()
    assert f"performance {theirs}" in message and f"performance {mine}" in message
    after = await performance(world, mine)
    assert (after.title, after.performer) == (before.title, before.performer)
    assert await queued(world, mine) == waiting


# ---------------------------------------------------------------- artwork (PUB-3)


async def test_an_upload_replaces_the_artwork_and_republishes(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)

    r = await client.put(artwork_url(performance_id), files=upload(BLUE))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True and body["republish"]["kind"] == PLAN
    assert (await queued(world, performance_id))[-3:] == [PLAN, RENDER, PUBLISH]

    stored = await performance(world, performance_id)
    assert stored.artwork is not None and stored.artwork_hash is not None
    # Kept as uploaded, in the data directory and not the work directory.
    assert stored.artwork.startswith(f"artwork/performance-{performance_id}/artwork-")
    assert (data_dir(world) / stored.artwork).read_bytes() == BLUE
    assert not (world.work_dir / "media" / f"performance-{performance_id}").exists()
    assert artwork_files(world, performance_id) == [stored.artwork.rsplit("/", 1)[1]]
    entry = await last_audit(world)
    assert entry is not None and entry.action == "performances.edit"
    assert entry.details == {"artwork": "replaced", "size": len(BLUE)}

    page = (await client.get(performance_url(performance_id))).json()
    assert page["artwork"]["origin"] == "upload"
    image = await client.get(artwork_url(performance_id))
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/jpeg"
    assert near(colour_of(image.content), (20, 40, 220))
    etag = image.headers["etag"]
    assert page["artwork"]["version"] in etag
    again = await client.get(artwork_url(performance_id), headers={"If-None-Match": etag})
    assert again.status_code == 304


async def test_a_new_upload_replaces_the_old_file_and_the_same_one_changes_nothing(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    assert (await client.put(artwork_url(performance_id), files=upload(BLUE))).status_code == 200
    first = await performance(world, performance_id)

    r = await client.put(artwork_url(performance_id), files=upload(GREEN))
    assert r.status_code == 200 and r.json()["changed"] is True
    second = await performance(world, performance_id)
    assert second.artwork != first.artwork and second.artwork is not None
    assert artwork_files(world, performance_id) == [second.artwork.rsplit("/", 1)[1]]

    r = await client.put(artwork_url(performance_id), files=upload(GREEN, name="again.png"))
    assert r.status_code == 200
    assert r.json() == {"performance_id": performance_id, "changed": False, "republish": None}


async def test_removing_the_upload_twice_queues_one_republish(
    world: World, client: httpx.AsyncClient
):
    """API-5: the second removal finds nothing to remove, and queues nothing."""
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    assert (await client.put(artwork_url(performance_id), files=upload(BLUE))).status_code == 200
    await finished_chain(world, performance_id)

    r = await client.delete(artwork_url(performance_id))
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True and r.json()["republish"] is not None
    waiting = await queued(world, performance_id)

    again = await client.delete(artwork_url(performance_id))
    assert again.status_code == 200, again.text
    assert again.json() == {"performance_id": performance_id, "changed": False, "republish": None}
    assert await queued(world, performance_id) == waiting
    assert (await performance(world, performance_id)).artwork is None


async def test_the_page_shows_the_source_s_thumbnail_until_an_upload(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await wait_for_thumbnail(world, performance_id)
    page = (await client.get(performance_url(performance_id))).json()
    assert page["artwork"]["origin"] == "source"
    image = await client.get(artwork_url(performance_id))
    assert image.status_code == 200
    assert near(colour_of(image.content), (200, 40, 40))  # the harness's thumbnail


async def wait_for_thumbnail(world: World, performance_id: int) -> None:
    """Only download runs: it keeps the source's thumbnail, as the pipeline does."""
    worker = make_worker(world, without=frozenset({PROBE, PLAN, RENDER, PUBLISH}))
    await worker.start()
    try:
        folder = world.work_dir / "media"
        for _ in range(400):
            if any(folder.glob("recording-*/thumbnail")):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("the download kept no thumbnail")
    finally:
        await worker.stop(dt.timedelta(seconds=2))


async def test_a_performance_with_no_image_has_no_artwork(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(CLOSING)
    page = (await client.get(performance_url(performance_id))).json()
    # The source gave no thumbnail: nothing is missing (#451).
    assert page["artwork"] == {"origin": None, "version": None, "thumbnail_missing": None}
    r = await client.get(artwork_url(performance_id))
    assert r.status_code == 404


async def test_a_thumbnail_lost_with_the_work_directory_is_said_to_be_gone(
    world: World, client: httpx.AsyncClient
):
    """#451: after a restore that leaves out the work directory, not "the source gave none"."""
    performance_id = await world.add(CLOSING)
    await wait_for_thumbnail(world, performance_id)
    # The stand-in source lists no thumbnail in its metadata; YouTube's does.
    async with AsyncSession(world.engine) as db:
        recording = await db.scalar(
            select(Recording).where(Recording.performance_id == performance_id)
        )
        assert recording is not None and recording.working_copy is not None
        listed = [{"url": "https://media.example.test/synthetic-thumbnail.jpg"}]
        recording.metadata_ = {**(recording.metadata_ or {}), "thumbnails": listed}
        await db.commit()
    shutil.rmtree(world.work_dir / "media")  # as a backup without work/ restores it
    page = (await client.get(performance_url(performance_id))).json()
    assert page["artwork"] == {"origin": None, "version": None, "thumbnail_missing": "gone"}
    assert page["source_audio"]["kept"] is False
    assert page["source_audio"]["downloadable"] is True


def test_why_a_thumbnail_is_missing(tmp_path: Path):
    """#451: not downloaded yet, gone with the downloaded audio, or not kept with it."""
    listed = {"id": "SyntheticT1", "thumbnails": [{"url": "https://media.example.test/t.jpg"}]}
    recording = Recording(id=7, metadata_=listed, working_copy=None, working_copy_hash=None)
    assert _thumbnail_missing(tmp_path, recording) == "not_downloaded"
    recording.working_copy, recording.working_copy_hash = "media/recording-7/audio.m4a", "sha256:0"
    assert _thumbnail_missing(tmp_path, recording) == "gone"
    audio = tmp_path / "media" / "recording-7" / "audio.m4a"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"synthetic")
    assert _thumbnail_missing(tmp_path, recording) == "not_kept"
    recording.metadata_ = {"id": "SyntheticT1", "thumbnails": []}
    assert _thumbnail_missing(tmp_path, recording) is None
    recording.metadata_ = None
    assert _thumbnail_missing(tmp_path, recording) is None
    assert _thumbnail_missing(tmp_path, None) is None
    unsafe = Recording(id=8, metadata_=listed, working_copy="../x", working_copy_hash="sha256:0")
    assert _thumbnail_missing(tmp_path, unsafe) == "gone"


@pytest.mark.parametrize(
    "data",
    [b"", b"not an image at all", b"<svg xmlns='http://www.w3.org/2000/svg'/>"],
    ids=["empty", "text", "svg"],
)
async def test_a_file_that_is_not_an_image_is_refused_and_stores_nothing(
    world: World, client: httpx.AsyncClient, data: bytes
):
    performance_id = await world.add(CLOSING)
    r = await client.put(artwork_url(performance_id), files=upload(data))
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "artwork.unreadable"
    assert [f["field"] for f in body["fields"]] == ["image"]
    assert (await performance(world, performance_id)).artwork is None
    assert artwork_files(world, performance_id) == []


async def test_removing_the_upload_goes_back_to_the_thumbnail_and_republishes(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    assert (await client.put(artwork_url(performance_id), files=upload(BLUE))).status_code == 200
    async with world.engine.begin() as conn:  # that republish ran
        await conn.execute(
            update(Job)
            .where(Job.performance_id == performance_id, Job.status == JobStatus.QUEUED)
            .values(status=JobStatus.SUCCEEDED, finished_at=dt.datetime.now(dt.UTC))
        )

    r = await client.delete(artwork_url(performance_id))
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True and r.json()["republish"]["kind"] == PLAN
    gone = await performance(world, performance_id)
    assert (gone.artwork, gone.artwork_hash) == (None, None)
    assert artwork_files(world, performance_id) == []
    entry = await last_audit(world)
    assert entry is not None and entry.details == {"artwork": "removed"}

    r = await client.delete(artwork_url(performance_id))
    assert r.json() == {"performance_id": performance_id, "changed": False, "republish": None}


# ---------------------------------------------------------------- body limits (SEC-4)


async def test_an_upload_over_10_mib_is_refused_before_it_is_read(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    r = await client.put(
        artwork_url(performance_id),
        content=b"x" * (ARTWORK_BODY_LIMIT_BYTES + 1),
        headers={"Content-Type": "multipart/form-data; boundary=synthetic"},
    )
    assert r.status_code == 413
    assert r.json()["code"] == "request.body_too_large"
    assert (await performance(world, performance_id)).artwork is None


async def test_an_upload_over_10_mib_without_a_length_is_refused(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)

    async def stream() -> AsyncIterator[bytes]:
        chunk = b"x" * (1024 * 1024)
        for _ in range(ARTWORK_BODY_LIMIT_BYTES // len(chunk) + 2):
            yield chunk

    async def body() -> AsyncIterator[bytes]:
        yield (
            b"--synthetic\r\n"
            b'Content-Disposition: form-data; name="image"; filename="cover.png"\r\n'
            b"Content-Type: image/png\r\n\r\n"
        )
        async for chunk in stream():
            yield chunk

    r = await client.put(
        artwork_url(performance_id),
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=synthetic"},
    )
    assert r.status_code == 413
    assert (await performance(world, performance_id)).artwork is None


async def test_an_image_over_10_mib_is_refused_inside_the_route_s_limit(
    world: World, client: httpx.AsyncClient
):
    """The body fits the route's limit, multipart framing and all, but the image does not."""
    performance_id = await world.add(CLOSING)
    r = await client.put(artwork_url(performance_id), files=upload(b"x" * (ARTWORK_MAX_BYTES + 1)))
    assert r.status_code == 413, r.text
    assert artwork_files(world, performance_id) == []


async def test_an_image_over_the_global_limit_is_accepted_by_the_upload_alone(
    world: World, client: httpx.AsyncClient
):
    """SEC-4: 2 MiB is over the global limit; only the upload route takes it."""
    performance_id = await world.add(CLOSING)
    image = noise_png(2 * MAX_BODY_BYTES)
    r = await client.put(artwork_url(performance_id), files=upload(image))
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True

    r = await client.patch(
        performance_url(performance_id),
        content=b'{"title": "' + b"x" * (2 * MAX_BODY_BYTES) + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413
    r = await client.post(
        f"{performance_url(performance_id)}/tracklists/1/activate",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413


# ---------------------------------------------------------------- republishing (PIPE-4)


async def settled(world: World, performance_id: int) -> None:
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)


def stat_of(world: World, key: str) -> tuple[int, int]:
    st = (world.root / key).stat()
    return st.st_ino, st.st_mtime_ns


@pytest.mark.ffmpeg
async def test_a_new_artwork_rewrites_the_cover_and_the_audio_that_embeds_it(
    world: World, client: httpx.AsyncClient
):
    """PUB-3, #448: the audio embeds the cover, so a new artwork changes both, and nothing else."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = library_files(world.root)
        (audio,) = [k for k in before if k.endswith(".m4a")]
        (cover,) = [k for k in before if k.endswith(".jpg")]

        r = await client.put(artwork_url(performance_id), files=upload(BLUE))
        assert r.status_code == 200, r.text
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    assert set(after) == set(before)
    assert after[cover] != before[cover]
    assert near(colour_of((world.root / cover).read_bytes()), (20, 40, 220))
    assert after[audio] != before[audio]
    embedded = MP4(world.root / audio).tags
    assert embedded is not None
    assert [bytes(each) for each in embedded["covr"]] == [(world.root / cover).read_bytes()]
    unchanged = {key for key in before if key not in (audio, cover)}
    assert {key: after[key] for key in unchanged} == {key: before[key] for key in unchanged}
    # The upload outlasts the publish (REC-6): it is still there for the next one.
    stored = await performance(world, performance_id)
    assert stored.artwork is not None and (data_dir(world) / stored.artwork).is_file()


@pytest.mark.ffmpeg
@pytest.mark.parametrize("layout", [BY_SOURCE_ID])
async def test_a_new_title_rewrites_the_audio_and_leaves_the_cover(
    world: World, client: httpx.AsyncClient
):
    """PUB-5: the operator's title goes into the tags; the cover's content did not change."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = library_files(world.root)
        (audio,) = [k for k in before if k.endswith(".m4a")]
        (cover,) = [k for k in before if k.endswith(".jpg")]
        cover_stat = stat_of(world, cover)

        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Encore"})
        assert r.status_code == 200, r.text
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    assert set(after) == set(before)
    assert after[audio] != before[audio]
    assert after[cover] == before[cover] and stat_of(world, cover) == cover_stat
    tags = MP4(world.root / audio).tags
    assert tags is not None and tags["\xa9alb"] == ["Synthetic Encore"]


@pytest.mark.ffmpeg
@pytest.mark.parametrize(
    "edit",
    [
        {"performer": "Synthetic Guest"},
        {"title": "Synthetic Encore"},
        {"performed_on": "2026-04-05"},
    ],
    ids=["performer", "title", "date"],
)
async def test_an_edit_that_moves_the_files_moves_the_cover_and_rewrites_the_audio(
    world: World, client: httpx.AsyncClient, edit: dict[str, str]
):
    """PUB-2, PUB-5, S3: under the default layout, an unchanged cover is moved, not written."""
    player_id = await world.add_player()
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = library_files(world.root)
        (audio,) = [k for k in before if k.endswith(".m4a")]
        (cover,) = [k for k in before if k.endswith(".jpg")]
        cover_stat = stat_of(world, cover)

        r = await client.patch(performance_url(performance_id), json=edit)
        assert r.status_code == 200, r.text
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    (new_audio,) = [k for k in after if k.endswith(".m4a")]
    (new_cover,) = [k for k in after if k.endswith(".jpg")]
    assert new_audio != audio and new_cover != cover
    assert set(after) == {new_audio, new_cover}  # nothing is left at the old paths
    assert empty_folders(world.root) == []  # nor the folders that held them (issue 258)
    # The audio's tags changed, so it was written; the cover is the same file, moved.
    assert after[new_audio] != before[audio]
    assert after[new_cover] == before[cover] and stat_of(world, new_cover) == cover_stat
    async with AsyncSession(world.engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
        deliveries = (
            await db.scalars(
                select(Delivery)
                .where(Delivery.player_instance_id == player_id)
                .order_by(Delivery.id)
            )
        ).all()
        publish = (
            await db.scalars(
                select(Job)
                .where(Job.performance_id == performance_id, Job.kind == PUBLISH)
                .order_by(Job.id.desc())
            )
        ).first()
    assert {row.key: row.content_hash for row in rows} == after
    # The players are told of one move, with the old paths and the new.
    created, moved = deliveries
    assert created.event == "publication.created" and moved.event == "publication.moved"
    assert moved.change["paths"] == {"audio": new_audio, "cover": new_cover}
    assert moved.change["previous_paths"] == {"audio": audio, "cover": cover}
    # The moves are done: none is left in the job's payload for a retry.
    assert publish is not None and "moves" not in publish.payload


@pytest.mark.ffmpeg
async def test_a_folder_the_files_leave_keeps_someone_else_s_file(
    world: World, client: httpx.AsyncClient
):
    """REC-4, issue 258: a publish removes only the folders it leaves empty."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        (audio,) = [k for k in library_files(world.root) if k.endswith(".m4a")]
        performer, performance, _ = audio.split("/")
        notes = world.root / performer / performance / ".synthetic-notes"
        notes.write_bytes(b"someone else's")

        r = await client.patch(
            performance_url(performance_id), json={"performer": "Synthetic Guest"}
        )
        assert r.status_code == 200, r.text
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    assert audio not in after and all(k.startswith("Synthetic Guest/") for k in after)
    assert notes.read_bytes() == b"someone else's"  # its folder, and the one above, stay
    assert empty_folders(world.root) == []
    assert (world.root / ".boardtape-library").is_file()


@pytest.mark.ffmpeg
async def test_someone_else_s_file_at_a_new_path_stops_the_move_and_a_retry_finishes_it(
    world: World, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    """REC-3, REC-4: a move never replaces a file Boardtape did not write; the retry moves it."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = library_files(world.root)
        (cover,) = [k for k in before if k.endswith(".jpg")]
        cover_stat = stat_of(world, cover)

        # A file of someone else's appears at the cover's new path once it is claimed.
        real_move = LocalStorage.move
        intruder: list[Path] = []

        async def move(self: LocalStorage, src_key: str, dst_key: str) -> Any:
            if not intruder:
                intruder.append(self.root / dst_key)
                intruder[0].parent.mkdir(parents=True, exist_ok=True)
                intruder[0].write_bytes(b"synthetic intruder")
            return await real_move(self, src_key, dst_key)

        monkeypatch.setattr(LocalStorage, "move", move)
        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Encore"})
        assert r.status_code == 200, r.text
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
        async with AsyncSession(world.engine) as db:
            publish = (
                await db.scalars(
                    select(Job)
                    .where(Job.performance_id == performance_id, Job.kind == PUBLISH)
                    .order_by(Job.id.desc())
                )
            ).first()
        assert publish is not None and publish.status == JobStatus.FAILED
        assert publish.error is not None and publish.error["code"] == "publish.changed_outside"
        (claimed,) = publish.payload["moves"]
        assert claimed["rendition"] == "cover" and claimed["old"] == cover
        assert intruder[0].read_bytes() == b"synthetic intruder"  # not replaced
        assert stat_of(world, cover) == cover_stat  # still where it was

        # The operator moves that file out of the way, and retries the job.
        intruder[0].unlink()
        assert await retry_as_operator(world, publish.id) == publish.id
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    assert claimed["new"] in after and cover not in after
    assert after[claimed["new"]] == before[cover]
    assert stat_of(world, claimed["new"]) == cover_stat


async def last_publish(world: World, performance_id: int) -> Job:
    """The performance's newest publish job."""
    async with AsyncSession(world.engine) as db:
        job = (
            await db.scalars(
                select(Job)
                .where(Job.performance_id == performance_id, Job.kind == PUBLISH)
                .order_by(Job.id.desc())
            )
        ).first()
    assert job is not None
    return job


async def published_or_stuck(world: World, performance_id: int) -> None:
    """Wait for the set's jobs to end, and fail at once if they left it needing attention."""
    ended = await wait_for(
        world.engine, performance_id, PerformanceState.PUBLISHED, PerformanceState.NEEDS_ATTENTION
    )
    failed = await last_publish(world, performance_id)
    assert ended.state == PerformanceState.PUBLISHED, failed.error


def refuse_the_next_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the library refuse its next write, as a full disk does, and take the ones after."""
    real_put = LocalStorage.put

    async def put(self: LocalStorage, key: str, src: Path, meta: Any) -> Any:
        monkeypatch.setattr(LocalStorage, "put", real_put)
        raise PluginError("local.io_error", "[Errno 28] No space left on device (synthetic)")

    monkeypatch.setattr(LocalStorage, "put", put)


@pytest.mark.ffmpeg
@pytest.mark.parametrize("layout", [BY_SOURCE_ID])
@pytest.mark.parametrize("then", ["edit", "republish"])
async def test_a_publish_that_failed_while_writing_does_not_make_the_file_someone_else_s(
    world: World, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, then: str
):
    """REC-3, #508: the file is the one Boardtape wrote, though its row has the new hash by then."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = library_files(world.root)
        (audio,) = [k for k in before if k.endswith(".m4a")]

        refuse_the_next_write(monkeypatch)
        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Encore"})
        assert r.status_code == 200, r.text
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
        failed = await last_publish(world, performance_id)
        assert failed.status == JobStatus.FAILED
        assert failed.error is not None and failed.error["code"] == "local.io_error"
        assert library_files(world.root) == before  # the old file is still there, whole

        # Space is freed. The operator does not retry that job, but goes on with the set.
        if then == "edit":
            r = await client.patch(
                performance_url(performance_id), json={"title": "Synthetic Finale"}
            )
            assert r.status_code == 200, r.text
        else:
            r = await client.post(f"{performance_url(performance_id)}/republish")
            assert r.status_code == 202, r.text
        await published_or_stuck(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    assert set(after) == set(before) and after[audio] != before[audio]
    tags = MP4(world.root / audio).tags
    title = "Synthetic Finale" if then == "edit" else "Synthetic Encore"
    assert tags is not None and tags["\xa9alb"] == [title]
    async with AsyncSession(world.engine) as db:
        rows = (await db.scalars(select(PublicationFile))).all()
    assert {row.key: row.content_hash for row in rows} == after
    assert FileStatus.CHANGED not in {row.status for row in rows}


@pytest.mark.ffmpeg
@pytest.mark.parametrize("layout", [BY_SOURCE_ID])
async def test_an_old_copy_put_back_after_the_publish_succeeded_is_still_someone_else_s(
    world: World, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    """REC-3, REC-4: what a failed publish left counts only until a publish has succeeded."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        (audio,) = [k for k in library_files(world.root) if k.endswith(".m4a")]
        old_copy = (world.root / audio).read_bytes()

        refuse_the_next_write(monkeypatch)
        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Encore"})
        assert r.status_code == 200, r.text
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
        failed = await last_publish(world, performance_id)
        assert await retry_as_operator(world, failed.id) == failed.id
        await settled(world, performance_id)

        # Someone puts the copy they kept of the old file back in its place.
        (world.root / audio).write_bytes(old_copy)
        r = await client.post(f"{performance_url(performance_id)}/republish")
        assert r.status_code == 202, r.text
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
        refused = await last_publish(world, performance_id)
        assert refused.error is not None and refused.error["code"] == "publish.changed_outside"
        assert (world.root / audio).read_bytes() == old_copy  # not replaced
    finally:
        await worker.stop(dt.timedelta(seconds=2))


@pytest.mark.ffmpeg
async def test_an_edit_after_a_move_that_was_stopped_leaves_no_file_behind(
    world: World, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    """REC-4, #508: the next publish finishes the move the failed one had claimed."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        before = library_files(world.root)
        (cover,) = [k for k in before if k.endswith(".jpg")]
        cover_stat = stat_of(world, cover)

        # Someone else's file at the cover's new path stops the move, as in the test above.
        real_move = LocalStorage.move
        intruder: list[Path] = []

        async def move(self: LocalStorage, src_key: str, dst_key: str) -> Any:
            if not intruder:
                intruder.append(self.root / dst_key)
                intruder[0].parent.mkdir(parents=True, exist_ok=True)
                intruder[0].write_bytes(b"synthetic intruder")
            return await real_move(self, src_key, dst_key)

        monkeypatch.setattr(LocalStorage, "move", move)
        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Encore"})
        assert r.status_code == 200, r.text
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
        failed = await last_publish(world, performance_id)
        assert failed.error is not None and failed.error["code"] == "publish.changed_outside"
        assert stat_of(world, cover) == cover_stat  # still where it was

        # The operator moves that file out of the way, and edits the set again.
        intruder[0].unlink()
        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Finale"})
        assert r.status_code == 200, r.text
        await published_or_stuck(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    after = library_files(world.root)
    assert cover not in after, "the cover was left at the path it had two edits ago"
    assert sorted(Path(key).suffix for key in after) == sorted(Path(key).suffix for key in before)
    (moved,) = [k for k in after if k.endswith(".jpg")]
    assert "Synthetic Finale" in moved
    assert after[moved] == before[cover] and stat_of(world, moved) == cover_stat
    assert empty_folders(world.root) == []


@pytest.mark.ffmpeg
async def test_an_upload_that_is_gone_falls_back_to_the_thumbnail_with_a_warning(
    world: World, client: httpx.AsyncClient
):
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await settled(world, performance_id)
        r = await client.put(artwork_url(performance_id), files=upload(BLUE))
        assert r.status_code == 200
        await settled(world, performance_id)
        stored = await performance(world, performance_id)
        assert stored.artwork is not None
        (data_dir(world) / stored.artwork).write_bytes(GREEN)  # changed behind Boardtape's back

        r = await client.patch(performance_url(performance_id), json={"title": "Synthetic Again"})
        assert r.status_code == 200
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    (cover,) = [k for k in library_files(world.root) if k.endswith(".jpg")]
    assert near(colour_of((world.root / cover).read_bytes()), (200, 40, 40))
    async with AsyncSession(world.engine) as db:
        codes = list(
            await db.scalars(
                select(JobLog.code)
                .join(Job, Job.id == JobLog.job_id)
                .where(Job.performance_id == performance_id, Job.kind == RENDER)
            )
        )
    assert ARTWORK_GONE in codes

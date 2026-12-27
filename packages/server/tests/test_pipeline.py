# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The pipeline jobs (work package 4.5): PIPE-1 to PIPE-5, PUB-1 to PUB-5, SEC-8.

End to end, a source item becomes a published ``.m4a`` in a temporary
library, through the real worker, the real job backend, the local storage
driver and ffmpeg's tools, with the SDK's fake source in place of YouTube.
The restart cases of PIPE-5 and S4, which kill the server, are in
``test_pipeline_faults.py``.

Tests run on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. They need ffmpeg and ffprobe. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

import httpx
import pytest
from mutagen.mp4 import MP4
from pipeline_harness import (
    CLOSING,
    OPENING,
    PLUGINS,
    WARM_UP,
    ThumbnailSource,
    World,
    cancel_as_operator,
    clear,
    hidden_files,
    holding_the_write_lock,
    library_files,
    make_instances,
    make_worker,
    make_world,
    retry_as_operator,
    shorten_busy_timeout,
    wait_for,
)
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api.v1.performances import AttentionStep
from boardtape.api.v1.performances import (
    _attention as attention_of,  # pyright: ignore[reportPrivateUsage]
)
from boardtape.builtin.setlist_youtube import YouTubeChapters
from boardtape.builtin.storage_local import LocalStorage
from boardtape.config.settings import ToolsSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    Publication,
    PublicationFile,
    Recording,
    Tracklist,
    TracklistOrigin,
)
from boardtape.jobs import JobRecord, Worker
from boardtape.media.probe import Chapter, ProbeError, probe
from boardtape.pipeline import core
from boardtape.pipeline import storage as storage_module
from boardtape.pipeline import tracklists as tracklists_module
from boardtape.pipeline.core import (
    CHAIN,
    DOWNLOAD,
    INGEST,
    PLAN,
    PROBE,
    PUBLISH,
    RENDER,
    enqueue_chain,
)
from boardtape.pipeline.errors import NotEnoughLibrarySpace
from boardtape.pipeline.limits import SourceLimiter
from boardtape.pipeline.media import check_library_space, library_bytes_needed
from boardtape.pipeline.plan import run_plan
from boardtape.pipeline.storage import LibraryStorage
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.renditions import tags as tagging
from boardtape.renditions.mp4_chapters import ChapterOutOfMemory, write_chapters
from boardtape_sdk import (
    DownloadedMedia,
    EntryTime,
    JobContext,
    NotALibraryError,
    ObjectMeta,
    PluginError,
    RateLimitPolicy,
    SetlistCandidate,
    SetlistEntry,
    SourceItem,
    StoredObject,
    TrackRef,
)
from boardtape_sdk.testing import FakeJobContext

pytestmark = pytest.mark.ffmpeg

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")

#: The keys the default layout gives the fake source's warm-up set.
WARM_UP_FOLDER = "Synthetic Channel/2026-03-02 Synthetic Artist - Warm-up Set"
WARM_UP_AUDIO = f"{WARM_UP_FOLDER}/Synthetic Channel - Synthetic Artist - Warm-up Set.m4a"
WARM_UP_COVER = WARM_UP_AUDIO.removesuffix(".m4a") + ".jpg"


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'pipeline.db'}"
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
    return PLUGINS


@pytest.fixture
async def instances(plugins: list[LoadedPlugin]) -> AsyncIterator[PluginInstances]:
    async with httpx.AsyncClient() as http:
        manager = make_instances(http, plugins)
        yield manager
        await manager.aclose()


@pytest.fixture
def layout() -> str:
    return "{performer}/{date} {title}/{performer} - {title}.m4a"


@pytest.fixture
def tools() -> ToolsSettings:
    return ToolsSettings()


@pytest.fixture
def genre() -> str:
    return "DJ Set"


@pytest.fixture
async def world(
    engine: AsyncEngine,
    instances: PluginInstances,
    tmp_path: Path,
    layout: str,
    tools: ToolsSettings,
    genre: str,
) -> World:
    return await make_world(
        engine, instances, tmp_path / "library", tmp_path / "work",
        layout=layout, tools=tools, genre=genre,
    )  # fmt: skip


@pytest.fixture
async def worker(world: World) -> AsyncIterator[Worker]:
    worker = make_worker(world)
    await worker.start()
    yield worker
    await worker.stop(dt.timedelta(seconds=2))


async def jobs_of(engine: AsyncEngine, performance_id: int) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list(
            (
                await db.scalars(
                    select(Job).where(Job.performance_id == performance_id).order_by(Job.id)
                )
            ).all()
        )


async def recording_of(engine: AsyncEngine, performance_id: int) -> Recording:
    async with AsyncSession(engine) as db:
        recording = await db.scalar(
            select(Recording).where(Recording.performance_id == performance_id)
        )
    assert recording is not None
    return recording


async def published_files(engine: AsyncEngine, performance_id: int) -> dict[str, PublicationFile]:
    async with AsyncSession(engine) as db:
        rows = (
            await db.scalars(
                select(PublicationFile)
                .join(Publication)
                .where(Publication.performance_id == performance_id)
            )
        ).all()
    return {row.rendition: row for row in rows}


def recording_folder(world: World, recording: Recording) -> set[str]:
    """The names in the recording's folder under ``work_dir``, one level down."""
    folder = world.work_dir / "media" / f"recording-{recording.id}"
    return {path.name for path in folder.iterdir()}


def freeform(tags: Any, key: str) -> str:
    return bytes(tags[key][0]).decode()


# ---------------------------------------------------------------- end to end (S2 up to publish)


async def test_an_item_becomes_a_published_m4a_with_tags_and_a_cover(world: World, worker):
    performance_id = await world.add(WARM_UP)
    performance = await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)

    # PIPE-1, PUB-5: the performance's fields come from the source's metadata.
    assert performance.title == "Synthetic Artist - Warm-up Set"
    assert performance.performer == "Synthetic Channel"
    assert performance.performed_on == dt.date(2026, 3, 2)

    # PUB-1: the audio and its cover; no tracklist, so no CUE sheet and no chapters.
    files = library_files(world.root)
    assert sorted(files) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])
    assert hidden_files(world.root) == []
    rows = await published_files(world.engine, performance_id)
    assert {r: (row.key, row.content_hash) for r, row in rows.items()} == {
        "audio": (WARM_UP_AUDIO, files[WARM_UP_AUDIO]),
        "cover": (WARM_UP_COVER, files[WARM_UP_COVER]),
    }
    assert {row.key_folded for row in rows.values()} == {k.casefold() for k in files}

    # PUB-4, PUB-5, LIB-2: the core's tags, naming the source neutrally.
    tags = MP4(world.root / WARM_UP_AUDIO).tags
    assert tags is not None
    assert tags[tagging.ARTIST] == ["Synthetic Channel"]
    assert tags[tagging.ALBUM] == ["Synthetic Artist - Warm-up Set"]
    assert tags[tagging.TITLE] == ["Synthetic Artist - Warm-up Set"]
    assert tags[tagging.DATE] == ["2026-03-02"]
    assert tags[tagging.GENRE_KEY] == ["DJ Set"]
    assert freeform(tags, tagging.SOURCE) == "fake"
    assert freeform(tags, tagging.SOURCE_ID) == WARM_UP
    assert not [key for key in tags if "YOUTUBE" in key.upper()]
    assert not probe(world.root / WARM_UP_AUDIO).chapters

    # PUB-3: the cover is the thumbnail, made square.
    from PIL import Image

    with Image.open(world.root / WARM_UP_COVER) as cover:
        assert cover.format == "JPEG" and cover.width == cover.height == 36

    # PIPE-2: each step was its own job, each succeeded once, in order.
    jobs = await jobs_of(world.engine, performance_id)
    assert [(j.kind, j.status, j.attempts) for j in jobs] == [
        (kind, JobStatus.SUCCEEDED, 1) for kind in CHAIN
    ]
    assert all(j.library_id == world.library_id for j in jobs)
    assert [j.depends_on_id for j in jobs] == [None, *[j.id for j in jobs[:-1]]]
    assert all(j.progress and j.progress.get("message") for j in jobs)

    # REC-6: the working copy is kept, with its hash, for a republish.
    recording = await recording_of(world.engine, performance_id)
    assert recording.working_copy == f"media/recording-{recording.id}/audio.m4a"
    assert recording.working_copy_hash is not None
    assert recording.duration_ms == 6000
    assert (world.work_dir / str(recording.working_copy)).is_file()
    # REC-6: nothing else the publish was made from is kept beside it.
    assert recording_folder(world, recording) == {"audio.m4a", "thumbnail"}
    # Every job's own work directory is gone.
    assert not list(world.work_dir.glob("job-*"))


async def test_adding_the_same_item_twice_returns_the_same_performance_and_jobs(
    world: World, worker
):
    """PIPE-3: one performance, one download, one publication."""
    first = await world.pipeline.add_item(
        library_id=world.library_id, source_instance_id=world.source_instance_id,
        ref=world.ref(WARM_UP),
    )  # fmt: skip
    again = await world.pipeline.add_item(
        library_id=world.library_id, source_instance_id=world.source_instance_id,
        ref=world.ref(WARM_UP),
    )  # fmt: skip
    assert first.created and not again.created
    assert again.performance_id == first.performance_id
    assert again.recording_id == first.recording_id
    assert [j.id for j in again.jobs] == [j.id for j in first.jobs]
    await wait_for(world.engine, first.performance_id, PerformanceState.PUBLISHED)

    after = await world.pipeline.add_item(
        library_id=world.library_id, source_instance_id=world.source_instance_id,
        ref=world.ref(WARM_UP),
    )  # fmt: skip
    assert after.performance_id == first.performance_id and not after.created
    assert [j.kind for j in after.jobs] == list(CHAIN)
    await asyncio.sleep(0.3)
    assert len(await jobs_of(world.engine, first.performance_id)) == len(CHAIN)
    assert (await world.source()).downloads == [WARM_UP]


async def test_metadata_given_when_adding_is_not_fetched_again(world: World, worker):
    """ADR-0012: a route that showed the metadata hands it over; the source is not asked twice."""
    source = await world.source()
    metadata = await source.metadata(
        SourceItem(ref=world.ref(OPENING)), FakeJobContext(workdir=Path("."))
    )
    asked: list[str] = []
    original = source.metadata

    async def counting(item: SourceItem, ctx: JobContext):
        asked.append(item.ref.id)
        return await original(item, ctx)

    source.metadata = counting  # type: ignore[method-assign]
    added = await world.pipeline.add_item(
        library_id=world.library_id, source_instance_id=world.source_instance_id,
        ref=world.ref(OPENING), metadata=metadata.model_copy(update={"title": "Given Title"}),
    )  # fmt: skip
    performance = await wait_for(world.engine, added.performance_id, PerformanceState.PUBLISHED)
    assert asked == []
    assert performance.title == "Given Title"


async def test_a_republish_with_nothing_changed_rewrites_nothing(world: World, worker):
    """PUB-2, PIPE-4: a file whose content did not change is not written again."""
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    audio = world.root / WARM_UP_AUDIO
    before = audio.stat()
    files = library_files(world.root)

    await enqueue_chain(
        world.backend, performance_id=performance_id, library_id=world.library_id,
        kinds=(PLAN, RENDER, PUBLISH), after=None, created_by=None,
    )  # fmt: skip
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    jobs = await jobs_of(world.engine, performance_id)
    assert [j.kind for j in jobs] == [*CHAIN, PLAN, RENDER, PUBLISH]
    assert all(j.status == JobStatus.SUCCEEDED for j in jobs)
    assert library_files(world.root) == files
    after = audio.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert (await world.source()).downloads == [WARM_UP]
    # REC-6: the republish rendered again from the working copy, and cleaned up again.
    recording = await recording_of(world.engine, performance_id)
    assert recording_folder(world, recording) == {"audio.m4a", "thumbnail"}


# ---------------------------------------------------------------- a tracklist (PUB-1)


def candidate(source_url: str = "https://setlists.example.invalid/synthetic") -> dict:
    entries = (
        SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title="First Tune")),
        SetlistEntry(position=1, track=TrackRef(artist="Synthetic Two", title="Second Tune")),
    )
    times = (EntryTime(position=0, start_ms=0), EntryTime(position=1, start_ms=4000))
    return SetlistCandidate(
        provider="synthetic", source_url=source_url, entries=entries, times=times
    ).model_dump(mode="json")


async def publish_with_a_tracklist(world: World) -> tuple[int, str, str]:
    """CLOSING published, then again with an active timed tracklist: its id, audio and CUE."""
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert not [k for k in library_files(world.root) if k.endswith(".cue")]

    async with AsyncSession(world.engine) as db:
        db.add(
            Tracklist(
                library_id=world.library_id, performance_id=performance_id,
                provider="synthetic", origin=TracklistOrigin.IMPORT, is_active=True,
                row_count=2, timed=True, candidate=candidate(),
            )
        )  # fmt: skip
        await db.commit()
    await enqueue_chain(
        world.backend, performance_id=performance_id, library_id=world.library_id,
        kinds=(PLAN, RENDER, PUBLISH), after=None, created_by=None,
    )  # fmt: skip
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    files = library_files(world.root)
    (audio,) = [k for k in files if k.endswith(".m4a")]
    (cue,) = [k for k in files if k.endswith(".cue")]
    return performance_id, audio, cue


async def test_an_active_tracklist_gives_chapters_and_a_cue_sheet(world: World, worker):
    performance_id, audio, cue = await publish_with_a_tracklist(world)
    assert cue == audio.removesuffix(".m4a") + ".cue"
    chapters = probe(world.root / audio).chapters
    assert [(round(c.start), c.title) for c in chapters] == [
        (0, "Synthetic One - First Tune"),
        (4, "Synthetic Two - Second Tune"),
    ]
    sheet = (world.root / cue).read_text("utf-8")
    assert 'REM SOURCE "fake"' in sheet and f'REM SOURCE_ID "{CLOSING}"' in sheet
    assert 'REM TRACKLIST_URL "https://setlists.example.invalid/synthetic"' in sheet
    assert f'FILE "{audio.rsplit("/", 1)[1]}" WAVE' in sheet
    tags = MP4(world.root / audio).tags
    assert tags is not None
    assert freeform(tags, tagging.TRACKLIST_URL) == "https://setlists.example.invalid/synthetic"
    assert set(await published_files(world.engine, performance_id)) == {"audio", "cue", "cover"}
    assert 'REM GENRE "DJ Set"' in sheet  # the default (LIB-2)


@pytest.mark.parametrize("genre", ["Synthetic Concert"])
async def test_the_library_s_genre_goes_into_the_tags_and_the_cue_sheet(world: World, worker):
    """LIB-2: a library's own genre, not the default, in both published files."""
    _, audio, cue = await publish_with_a_tracklist(world)
    sheet = (world.root / cue).read_text("utf-8")
    assert 'REM GENRE "Synthetic Concert"' in sheet
    assert "DJ Set" not in sheet
    tags = MP4(world.root / audio).tags
    assert tags is not None
    assert tags[tagging.GENRE_KEY] == ["Synthetic Concert"]


# ---------------------------------------------------------------- source tracklists (SET-3)

#: The provider of a recording's own chapters and description, as the server registers it.
YOUTUBE_CHAPTERS = LoadedPlugin(
    "boardtape.setlists", "youtube", YouTubeChapters, "boardtape", first_party=True
)
#: The harness's plugins, with that provider.
WITH_SOURCE_TRACKLISTS = [*PLUGINS, YOUTUBE_CHAPTERS]


@pytest.fixture
def fake_source_reads_as_youtube(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the provider read the fake source's recordings, as it reads YouTube's."""
    monkeypatch.setattr(
        tracklists_module, "SOURCE_TRACKLIST_SOURCES", frozenset({"youtube", "fake"})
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


@pytest.mark.parametrize("plugins", [WITH_SOURCE_TRACKLISTS])
@pytest.mark.usefixtures("fake_source_reads_as_youtube")
async def test_a_recording_s_chapters_and_description_become_tracklists(world: World, worker):
    """SET-2, SET-3: both are stored, the chapters are active, and they are published."""
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)

    tracklists = await tracklists_of(world.engine, performance_id)
    assert [(t.origin, t.provider, t.is_active, t.timed) for t in tracklists] == [
        (TracklistOrigin.SOURCE_CHAPTERS, "youtube", True, True),
        (TracklistOrigin.SOURCE_DESCRIPTION, "youtube", False, True),
    ]
    assert {t.row_count for t in tracklists} == {2}

    files = library_files(world.root)
    (audio,) = [k for k in files if k.endswith(".m4a")]
    assert audio.removesuffix(".m4a") + ".cue" in files
    chapters = probe(world.root / audio).chapters
    # The fake source's chapters name no artist: each keeps its title alone.
    assert [(round(c.start), c.title) for c in chapters] == [(0, "Intro"), (4, "Second Track")]
    tags = MP4(world.root / audio).tags
    assert tags is not None
    assert tagging.TRACKLIST_URL not in tags  # the chapters did not come from a page

    # The plan still to come read them: the chain ran once, with no republish after it.
    jobs = await jobs_of(world.engine, performance_id)
    assert [(j.kind, j.status, j.attempts) for j in jobs] == [
        (kind, JobStatus.SUCCEEDED, 1) for kind in CHAIN
    ]


@pytest.mark.parametrize("plugins", [WITH_SOURCE_TRACKLISTS])
@pytest.mark.usefixtures("fake_source_reads_as_youtube")
async def test_a_recording_without_chapters_or_timestamps_gets_no_tracklist(world: World, worker):
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert await tracklists_of(world.engine, performance_id) == []
    assert not [k for k in library_files(world.root) if k.endswith(".cue")]


@pytest.mark.parametrize("plugins", [WITH_SOURCE_TRACKLISTS])
@pytest.mark.usefixtures("fake_source_reads_as_youtube")
async def test_a_second_download_stores_no_second_tracklist(world: World, worker):
    """PIPE-5: the same chapters, read again, are the same tracklists."""
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    first = [t.id for t in await tracklists_of(world.engine, performance_id)]
    await enqueue_chain(
        world.backend, performance_id=performance_id, library_id=world.library_id,
        kinds=(DOWNLOAD, PLAN, RENDER, PUBLISH), after=None, created_by=None,
    )  # fmt: skip
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert [t.id for t in await tracklists_of(world.engine, performance_id)] == first


@pytest.mark.parametrize("plugins", [WITH_SOURCE_TRACKLISTS])
async def test_only_a_youtube_recording_s_metadata_is_read(world: World, worker):
    """SET-3 is about YouTube's: another source's chapters are not made a tracklist."""
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert await tracklists_of(world.engine, performance_id) == []
    assert not [k for k in library_files(world.root) if k.endswith(".cue")]


# ---------------------------------------------------------------- working copy metadata (#188)


class ChapteredSource(ThumbnailSource):
    """Its downloads carry chapters and tags of their own, as yt-dlp's did before #188."""

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        media = await super().download(item, ctx)
        embedded = [Chapter(0, 2, "Embedded One"), Chapter(2, 4, "Embedded Two")]
        await asyncio.to_thread(write_chapters, media.path, embedded)
        mp4 = MP4(media.path)
        if mp4.tags is None:
            mp4.add_tags()
        assert mp4.tags is not None
        mp4.tags["desc"] = ["0:00 Embedded One\n0:02 Embedded Two"]
        mp4.tags["ldes"] = ["A synthetic synopsis"]
        mp4.tags["\xa9cmt"] = ["https://fake.invalid/watch/synthetic"]
        mp4.tags["\xa9ART"] = ["Synthetic Uploader"]
        mp4.save()
        return media


#: The tags a published file without a tracklist carries, and no others.
CORE_TAGS = {
    tagging.ARTIST,
    tagging.ALBUM_ARTIST,
    tagging.ALBUM,
    tagging.TITLE,
    tagging.GENRE_KEY,
    tagging.DATE,
    tagging.SOURCE,
    tagging.SOURCE_ID,
    tagging.COVER,  # the cover, embedded for Music Assistant (#448)
}


@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", ChapteredSource, "x"), PLUGINS[1]]]
)
async def test_a_working_copy_s_own_chapters_and_tags_are_never_published(world: World, worker):
    """PUB-1, #188: no tracklist, no chapters; with one, the plan's only; the core's tags only."""
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    recording = await recording_of(world.engine, performance_id)
    assert len(probe(world.work_dir / str(recording.working_copy)).chapters) == 2  # the setup

    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])
    assert probe(world.root / WARM_UP_AUDIO).chapters == ()
    tags = MP4(world.root / WARM_UP_AUDIO).tags
    assert tags is not None
    assert set(tags.keys()) == CORE_TAGS
    assert tags[tagging.ARTIST] == ["Synthetic Channel"]
    # #448: the embedded cover is the published cover, byte for byte.
    assert [bytes(each) for each in tags[tagging.COVER]] == [
        (world.root / WARM_UP_COVER).read_bytes()
    ]

    async with AsyncSession(world.engine) as db:
        db.add(
            Tracklist(
                library_id=world.library_id, performance_id=performance_id,
                provider="synthetic", origin=TracklistOrigin.IMPORT, is_active=True,
                row_count=2, timed=True, candidate=candidate(),
            )
        )  # fmt: skip
        await db.commit()
    await enqueue_chain(
        world.backend, performance_id=performance_id, library_id=world.library_id,
        kinds=(PLAN, RENDER, PUBLISH), after=None, created_by=None,
    )  # fmt: skip
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    chapters = probe(world.root / WARM_UP_AUDIO).chapters
    assert [(round(c.start), c.title) for c in chapters] == [
        (0, "Synthetic One - First Tune"),
        (4, "Synthetic Two - Second Tune"),
    ]
    tags = MP4(world.root / WARM_UP_AUDIO).tags
    assert tags is not None
    assert set(tags.keys()) == CORE_TAGS | {tagging.TRACKLIST_URL}


# ---------------------------------------------------------------- failures (PIPE-1, PIPE-2)


async def retry(world: World, job_id: int) -> int:
    """Retry ``job_id`` as Activity's *Retry* does; the id of the job the route answers with."""
    return await retry_as_operator(world, job_id)


async def cancel(world: World, job_id: int) -> Job | None:
    """Cancel ``job_id`` as Activity's *Cancel* does (``POST /api/v1/jobs/{id}/cancel``)."""
    await cancel_as_operator(world, job_id)
    return await job_row(world.engine, job_id)


async def job_row(engine: AsyncEngine, job_id: int) -> Job | None:
    async with AsyncSession(engine) as db:
        return await db.get(Job, job_id)


async def attention(engine: AsyncEngine, performance_id: int) -> AttentionStep | None:
    """What the Archive and the performance page name for ``performance_id`` (PIPE-1)."""
    async with AsyncSession(engine) as db:
        return (await attention_of(db, [performance_id])).get(performance_id)


async def state_of(engine: AsyncEngine, performance_id: int) -> str:
    async with AsyncSession(engine) as db:
        performance = await db.get(Performance, performance_id)
    assert performance is not None
    return performance.state


class FlakySource(ThumbnailSource):
    """Its first download of each item fails for good; the next ones work."""

    failed: ClassVar[set[str]] = set()

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        if item.ref.id not in self.failed:
            self.failed.add(item.ref.id)
            raise PluginError("synthetic.refused", "The synthetic source refused.")
        return await super().download(item, ctx)


@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", FlakySource, "x"), PLUGINS[1]]]
)
async def test_a_failed_step_needs_attention_and_its_retry_resumes_there(world: World, worker):
    FlakySource.failed = set()
    performance_id = await world.add(WARM_UP)
    performance = await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert jobs["pipeline.ingest"].status == JobStatus.SUCCEEDED
    download = jobs["pipeline.download"]
    assert download.status == JobStatus.FAILED
    assert download.error is not None and download.error["code"] == "synthetic.refused"
    assert {jobs[k].status for k in CHAIN[2:]} == {JobStatus.QUEUED}
    assert library_files(world.root) == {}
    assert performance.state == PerformanceState.NEEDS_ATTENTION

    before = [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)]
    await retry(world, download.id)
    # The steps after it were still queued, waiting on it: none is queued twice (#178).
    assert [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)] == before
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    all_jobs = await jobs_of(world.engine, performance_id)
    assert [(j.id, j.kind) for j in all_jobs] == before
    jobs = {j.kind: j for j in all_jobs}
    assert jobs["pipeline.ingest"].attempts == 1  # not repeated
    assert all(j.status == JobStatus.SUCCEEDED for j in jobs.values())
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])


def stall_after_the_retry(
    world: World, monkeypatch: pytest.MonkeyPatch, performance_id: int, *, until: str
) -> None:
    """Make the worker finish the ``until`` step before ``JobBackend.retry``'s caller goes on.

    As a busy server may: the job backend's retry has committed, so the worker
    is free to run the step, and those after it, while the caller waits.
    """
    retry_alone = world.backend.retry

    async def retry_then_stall(job_id: int) -> JobRecord | None:
        job = await retry_alone(job_id)
        GatedSource.gate.set()
        deadline = asyncio.get_running_loop().time() + 60
        while not any(
            j.kind == until and j.status == JobStatus.SUCCEEDED
            for j in await jobs_of(world.engine, performance_id)
        ):
            assert asyncio.get_running_loop().time() < deadline, f"{until} never succeeded"
            await asyncio.sleep(0.01)
        return job

    monkeypatch.setattr(world.backend, "retry", retry_then_stall)


@pytest.mark.parametrize("until", [PROBE, PLAN, PUBLISH])
@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", FlakySource, "x"), PLUGINS[1]]]
)
async def test_a_retry_queues_nothing_twice_when_the_worker_runs_ahead_of_it(
    world: World, worker, monkeypatch: pytest.MonkeyPatch, until: str
):
    """PIPE-2: steps that finish before the retry's caller goes on are not queued again.

    Queued again, probe and plan ran after the publish, and left the published
    performance *processing* for good.
    """
    FlakySource.failed = set()
    GatedSource.reset()
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    before = [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)]
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]

    stall_after_the_retry(world, monkeypatch, performance_id, until=until)
    assert await retry(world, download.id) == download.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED, within=20)
    assert [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)] == before


def failing_probe(monkeypatch: pytest.MonkeyPatch, fail: Any, *, times: int) -> list[str]:
    """Run ``fail(start)`` in place of the probe step's start, its first ``times`` attempts.

    Returns a list that gets the performance's state as each attempt begins.
    """
    start = core._start  # pyright: ignore[reportPrivateUsage]
    states: list[str] = []

    async def flaky_start(engine: AsyncEngine, job: JobRecord, kind: str) -> None:
        if kind != PROBE:
            return await start(engine, job, kind)
        assert job.performance_id is not None
        states.append(await state_of(engine, job.performance_id))
        if len(states) <= times:
            return await fail(lambda: start(engine, job, kind))
        return await start(engine, job, kind)

    monkeypatch.setattr(core, "_start", flaky_start)
    return states


async def probe_job(engine: AsyncEngine, performance_id: int) -> Job:
    return next(j for j in await jobs_of(engine, performance_id) if j.kind == PROBE)


async def test_a_step_that_waited_out_the_busy_timeout_runs_again(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """REL-2, PIPE-1: ``database is locked`` is retried, and is no reason to need attention."""
    if world.engine.dialect.name != "sqlite":
        pytest.skip("only SQLite has a busy timeout")
    await shorten_busy_timeout(world.engine)

    async def locked(start: Any) -> None:
        async with holding_the_write_lock(world.engine):
            await start()

    states = failing_probe(monkeypatch, locked, times=1)
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    job = await probe_job(world.engine, performance_id)
    assert (job.status, job.attempts) == (JobStatus.SUCCEEDED, 2)
    # The failed attempt left the state as the step before it had: no needs attention between.
    assert states == [PerformanceState.DOWNLOADING, PerformanceState.DOWNLOADING]


async def test_a_step_locked_out_on_every_attempt_needs_attention(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """REL-2: five attempts at most. The last one marks the performance, as any other does."""
    if world.engine.dialect.name != "sqlite":
        pytest.skip("only SQLite has a busy timeout")
    await shorten_busy_timeout(world.engine)

    async def locked(start: Any) -> None:
        async with holding_the_write_lock(world.engine):
            await start()

    states = failing_probe(monkeypatch, locked, times=99)
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    job = await probe_job(world.engine, performance_id)
    assert (job.status, job.attempts) == (JobStatus.FAILED, 5)
    assert states == [PerformanceState.DOWNLOADING] * 5


async def test_a_step_with_another_database_error_needs_attention_at_once(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    async def broken(start: Any) -> None:
        async with world.engine.connect() as conn:
            await conn.execute(text("SELECT 1 FROM synthetic_missing_table"))

    failing_probe(monkeypatch, broken, times=99)
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    job = await probe_job(world.engine, performance_id)
    assert (job.status, job.attempts) == (JobStatus.FAILED, 1)
    assert job.error is not None and job.error["retryable"] is False


class FlakyStorage(LocalStorage):
    """Its first write fails for good; the next ones work."""

    failed: ClassVar[bool] = False

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject:
        if not FlakyStorage.failed:
            FlakyStorage.failed = True
            raise PluginError("synthetic.full", "The synthetic library refused the write.")
        return await super().put(key, src, meta)


@pytest.mark.parametrize(
    "plugins",
    [[LoadedPlugin("boardtape.sources", "fake", FlakySource, "x"), PLUGINS[1], YOUTUBE_CHAPTERS]],
)
@pytest.mark.usefixtures("fake_source_reads_as_youtube")
async def test_the_ingest_stores_the_source_s_tracklists_before_any_download(world: World, worker):
    """SET-3: they are there once the ingest has run, even while the download fails."""
    FlakySource.failed = set()
    performance_id = await world.add(CLOSING)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert jobs["pipeline.download"].status == JobStatus.FAILED
    tracklists = await tracklists_of(world.engine, performance_id)
    assert [(t.origin, t.is_active) for t in tracklists] == [
        (TracklistOrigin.SOURCE_CHAPTERS, True),
        (TracklistOrigin.SOURCE_DESCRIPTION, False),
    ]

    # The retried download reads the same metadata again, and stores nothing new.
    await retry(world, jobs["pipeline.download"].id)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert [t.id for t in await tracklists_of(world.engine, performance_id)] == [
        t.id for t in tracklists
    ]
    assert any(k.endswith(".cue") for k in library_files(world.root))


@pytest.mark.parametrize(
    "plugins",
    [[PLUGINS[0], LoadedPlugin("boardtape.storage", "local", FlakyStorage, "x", first_party=True)]],
)
async def test_a_failed_publish_keeps_its_render_for_the_retry(world: World, worker):
    """REC-6: the render's files go only once the publish has succeeded."""
    FlakyStorage.failed = False
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    failed = jobs[PUBLISH]
    assert failed.status == JobStatus.FAILED
    assert failed.error is not None and failed.error["code"] == "synthetic.full"
    recording = await recording_of(world.engine, performance_id)
    assert recording_folder(world, recording) == {"audio.m4a", "thumbnail", "render"}
    rendered = world.work_dir / "media" / f"recording-{recording.id}" / "render"
    assert sorted(path.suffix for path in rendered.iterdir()) == [".jpg", ".m4a"]

    # Retrying the publish alone publishes from the kept render, then removes it.
    assert await retry(world, failed.id) == failed.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])
    by_kind = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert by_kind[RENDER].attempts == 1  # not rendered again
    assert recording_folder(world, recording) == {"audio.m4a", "thumbnail"}


# ---------------------------------------------------------------- a lease that runs out (#167)


async def run_out_last_lease(world: World, performance_id: int) -> Job:
    """Lease the performance's ingest job for its last attempt, and let the lease run out.

    No handler runs, as none would after a crash. The next lease (a worker's,
    after a restart) settles it.
    """
    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(
            update(Job).where(Job.performance_id == performance_id).values(max_attempts=1)
        )
    taken = await world.backend.lease("victim", lease_for=dt.timedelta(milliseconds=1))
    assert taken is not None and taken.job.kind == INGEST
    await asyncio.sleep(0.05)
    assert await world.backend.lease("rescuer") is None  # settles it; nothing else is due
    jobs = await jobs_of(world.engine, performance_id)
    assert len(jobs) == 1
    return jobs[0]


async def test_a_pipeline_job_whose_last_lease_runs_out_leaves_its_performance_needing_attention(
    world: World,
):
    performance_id = await world.add(WARM_UP)
    ingest = await run_out_last_lease(world, performance_id)
    assert ingest.status == JobStatus.FAILED
    assert ingest.error is not None and ingest.error["code"] == "job.lease_expired"
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
    assert performance is not None and performance.state == PerformanceState.NEEDS_ATTENTION


async def test_a_deleted_performance_stays_deleted_when_its_job_s_last_lease_runs_out(
    world: World,
):
    performance_id = await world.add(WARM_UP)
    async with AsyncSession(world.engine) as db, db.begin():
        await db.execute(
            update(Performance)
            .where(Performance.id == performance_id)
            .values(state=PerformanceState.DELETED)
        )
    ingest = await run_out_last_lease(world, performance_id)
    assert ingest.status == JobStatus.FAILED
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
    assert performance is not None and performance.state == PerformanceState.DELETED


class StuckSource(ThumbnailSource):
    """Its downloads never end on their own: they wait to be cancelled."""

    started: ClassVar[asyncio.Event]

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", StuckSource, "x"), PLUGINS[1]]]
)
async def test_an_operator_s_cancel_of_a_running_step_makes_the_performance_need_attention(
    world: World, worker
):
    """PIPE-1 (work package 6.9): it names the step as cancelled and links its job.

    A cancelling job whose lease runs out leaves the same (``test_pipeline_faults.py``).
    """
    StuckSource.started = asyncio.Event()
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(StuckSource.started.wait(), 30)
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    cancelling = await cancel(world, download.id)
    assert cancelling is not None and cancelling.status == JobStatus.CANCELLING
    performance = await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert jobs[DOWNLOAD].status == JobStatus.CANCELLED
    assert {jobs[k].status for k in CHAIN[2:]} == {JobStatus.CANCELLED}
    assert performance.state == PerformanceState.NEEDS_ATTENTION
    # The download, not the steps its cancel took with it.
    assert await attention(world.engine, performance_id) == AttentionStep(
        job_id=download.id, kind=DOWNLOAD, status="cancelled"
    )


class GatedSource(ThumbnailSource):
    """Each download waits for ``gate``; with ``stuck_first``, an item's first waits for good."""

    started: ClassVar[asyncio.Event]
    gate: ClassVar[asyncio.Event]
    stuck_first: ClassVar[bool] = False
    calls: ClassVar[int] = 0

    @classmethod
    def reset(cls, *, stuck_first: bool = False) -> None:
        cls.started, cls.gate = asyncio.Event(), asyncio.Event()
        cls.stuck_first, cls.calls = stuck_first, 0

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        type(self).calls += 1
        self.started.set()
        if self.stuck_first and self.calls == 1:
            await asyncio.Event().wait()
        await self.gate.wait()
        return await super().download(item, ctx)


GATED = [LoadedPlugin("boardtape.sources", "fake", GatedSource, "x"), PLUGINS[1]]


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_cancelled_waiting_step_holds_after_the_step_before_it_succeeds(
    world: World, worker
):
    """PIPE-1: cancelling a queued step stops the performance there until it is retried.

    The plan is cancelled while the download runs: the probe still runs once
    the download has succeeded, and the performance needs attention throughout.
    """
    GatedSource.reset()
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    plan = jobs[PLAN]
    cancelled = await cancel(world, plan.id)
    assert cancelled is not None and cancelled.status == JobStatus.CANCELLED
    # At once, while the download still runs.
    assert await state_of(world.engine, performance_id) == PerformanceState.NEEDS_ATTENTION
    before = [j.id for j in await jobs_of(world.engine, performance_id)]

    GatedSource.gate.set()
    await wait_for_status(world.engine, jobs[PROBE].id, JobStatus.SUCCEEDED)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    after = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert [j.id for j in await jobs_of(world.engine, performance_id)] == before  # none queued
    assert {after[k].status for k in CHAIN[:3]} == {JobStatus.SUCCEEDED}
    assert {after[k].status for k in CHAIN[3:]} == {JobStatus.CANCELLED}
    # The plan, not the render and publish its cancel took with it.
    assert await attention(world.engine, performance_id) == AttentionStep(
        job_id=plan.id, kind=PLAN, status="cancelled"
    )
    assert library_files(world.root) == {}
    assert after[PLAN].cancelled_with_id is None  # the operator's own cancel
    assert {after[k].cancelled_with_id for k in (RENDER, PUBLISH)} == {plan.id}

    # Retrying the cancelled step carries the performance on, with the render
    # and publish cancelled along with it queued again (#232).
    assert await retry(world, plan.id) == plan.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert await attention(world.engine, performance_id) is None
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])
    by_kind: dict[str, list[Job]] = {}
    for job in await jobs_of(world.engine, performance_id):
        by_kind.setdefault(job.kind, []).append(job)
    previous = plan.id
    for kind in (RENDER, PUBLISH):
        old, new = by_kind[kind]
        assert (old.id, old.status) == (after[kind].id, JobStatus.CANCELLED)
        assert new.status == JobStatus.SUCCEEDED and new.depends_on_id == previous
        previous = new.id


async def wait_for_status(engine: AsyncEngine, job_id: int, status: str, within: float = 60):
    deadline = asyncio.get_running_loop().time() + within
    while (job := await job_row(engine, job_id)) is None or job.status != status:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"job {job_id} is {job and job.status}, not {status}")
        await asyncio.sleep(0.05)
    return job


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_retried_step_queues_the_steps_after_it_when_it_succeeds(world: World, worker):
    """Work package 6.9: a retried step makes sure that the steps after it are queued.

    The job backend's retry alone queues the cancelled download again, but not
    the steps cancelled with it behind it. The download, which was retried,
    queues them when it succeeds.
    """
    GatedSource.reset(stuck_first=True)
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    await cancel(world, download.id)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    cancelled = {j.kind: j for j in await jobs_of(world.engine, performance_id)}

    retried = await world.backend.retry(download.id)  # and no retry_step
    assert retried is not None and retried.retried_at is not None
    GatedSource.gate.set()
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    by_kind: dict[str, list[Job]] = {}
    for job in await jobs_of(world.engine, performance_id):
        by_kind.setdefault(job.kind, []).append(job)
    previous = download.id
    for kind in CHAIN[2:]:
        old, new = by_kind[kind]
        assert (old.id, old.status) == (cancelled[kind].id, JobStatus.CANCELLED)
        assert new.status == JobStatus.SUCCEEDED and new.depends_on_id == previous
        previous = new.id
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_retry_of_a_cancelled_step_queues_each_step_after_it_once(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """PIPE-2: the steps cancelled with it are queued anew once, though the worker runs ahead."""
    GatedSource.reset(stuck_first=True)
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    await cancel(world, download.id)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)

    stall_after_the_retry(world, monkeypatch, performance_id, until=PLAN)
    assert await retry(world, download.id) == download.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED, within=20)
    jobs = await jobs_of(world.engine, performance_id)
    assert [j.kind for j in jobs] == [*CHAIN, *CHAIN[2:]]
    assert {j.status for j in jobs[2:6]} == {JobStatus.CANCELLED}
    assert {j.status for j in jobs[6:]} == {JobStatus.SUCCEEDED}


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_retry_of_a_running_step_queues_nothing_when_the_worker_runs_ahead_of_it(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """PIPE-2: a second *Retry*, on a step that already runs, queues nothing."""
    GatedSource.reset()
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    before = [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)]
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    assert download.status == JobStatus.RUNNING

    stall_after_the_retry(world, monkeypatch, performance_id, until=PLAN)
    assert await retry(world, download.id) == download.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED, within=20)
    assert [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)] == before


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_retry_that_a_newer_job_stands_in_for_queues_nothing_twice(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """PIPE-2: retrying an old download while a newer one runs leaves the newer chain alone."""
    GatedSource.reset(stuck_first=True)
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    old = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    await cancel(world, old.id)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    GatedSource.started.clear()
    chain = await enqueue_chain(
        world.backend, performance_id=performance_id, library_id=world.library_id,
        kinds=CHAIN[1:], after=None, created_by=None,
    )  # fmt: skip
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    before = [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)]

    stall_after_the_retry(world, monkeypatch, performance_id, until=PLAN)
    assert await retry(world, old.id) == chain[DOWNLOAD]
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED, within=20)
    assert [(j.id, j.kind) for j in await jobs_of(world.engine, performance_id)] == before


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_cancel_made_after_a_retry_holds_when_the_retried_step_succeeds(
    world: World, worker
):
    """PIPE-1: a retried step queues only the steps cancelled before its retry."""
    GatedSource.reset(stuck_first=True)
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    await cancel(world, download.id)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)

    GatedSource.started.clear()
    await retry(world, download.id)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    probe = next(
        j
        for j in await jobs_of(world.engine, performance_id)
        if j.kind == PROBE and j.status == JobStatus.QUEUED
    )
    await cancel(world, probe.id)
    before = [j.id for j in await jobs_of(world.engine, performance_id)]
    GatedSource.gate.set()
    await wait_for_status(world.engine, download.id, JobStatus.SUCCEEDED)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    assert [j.id for j in await jobs_of(world.engine, performance_id)] == before
    assert await attention(world.engine, performance_id) == AttentionStep(
        job_id=probe.id, kind=PROBE, status="cancelled"
    )
    assert library_files(world.root) == {}


async def test_an_operator_s_cancel_of_a_waiting_step_holds_through_a_retry_before_it(
    world: World, monkeypatch: pytest.MonkeyPatch
):
    """PIPE-1, #232: the render cancelled while the plan ran stays so when the plan is retried.

    The plan then fails. Retrying the plan leaves the render the operator
    cancelled, and the performance needs attention naming it, once the plan
    has succeeded. Retrying the render publishes.
    """
    planned, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def fails_once(services: Any, job: Any, ctx: Any) -> Mapping[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            planned.set()
            await release.wait()
            raise PluginError("synthetic.refused", "The synthetic plan refused.")
        return await run_plan(services, job, ctx)

    monkeypatch.setattr("boardtape.pipeline.runner.run_plan", fails_once)  # handlers() reads it
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(WARM_UP)
        await asyncio.wait_for(planned.wait(), 30)
        jobs = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
        plan, render = jobs[PLAN], jobs[RENDER]
        cancelled = await cancel(world, render.id)
        assert cancelled is not None and cancelled.status == JobStatus.CANCELLED
        assert cancelled.cancelled_with_id is None
        release.set()
        await wait_for_status(world.engine, plan.id, JobStatus.FAILED)
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)

        assert await retry(world, plan.id) == plan.id
        await wait_for_status(world.engine, plan.id, JobStatus.SUCCEEDED)
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
        after = await jobs_of(world.engine, performance_id)
        assert [(j.id, j.status) for j in after if j.kind == RENDER] == [
            (render.id, JobStatus.CANCELLED)
        ]
        assert await attention(world.engine, performance_id) == AttentionStep(
            job_id=render.id, kind=RENDER, status="cancelled"
        )
        assert library_files(world.root) == {}

        assert await retry(world, render.id) == render.id
        await asyncio.sleep(0.2)
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    finally:
        release.set()
        await worker.stop(dt.timedelta(seconds=2))
    assert await attention(world.engine, performance_id) is None
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])
    publishes = [j for j in await jobs_of(world.engine, performance_id) if j.kind == PUBLISH]
    assert [(j.status, j.cancelled_with_id) for j in publishes] == [
        (JobStatus.CANCELLED, render.id),
        (JobStatus.SUCCEEDED, None),
    ]


@pytest.mark.parametrize("plugins", [GATED])
async def test_a_clean_shutdown_leaves_a_running_step_s_performance_as_it_was(world: World):
    """REL-3: the step is released to run again on the next start, and is not a cancel."""
    GatedSource.reset()
    worker = make_worker(world)
    await worker.start()
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(GatedSource.started.wait(), 30)
    await worker.stop(dt.timedelta(milliseconds=50))
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    assert download.status == JobStatus.QUEUED and download.attempts == 0
    assert await state_of(world.engine, performance_id) == PerformanceState.DOWNLOADING
    assert await attention(world.engine, performance_id) is None

    GatedSource.gate.set()
    worker = make_worker(world)
    await worker.start()
    try:
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    finally:
        await worker.stop(dt.timedelta(seconds=2))


class CancelledOnceSource(ThumbnailSource):
    """Its first download of each item waits to be cancelled; the next ones work."""

    started: ClassVar[asyncio.Event]
    waited: ClassVar[set[str]] = set()

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        if item.ref.id not in self.waited:
            self.waited.add(item.ref.id)
            self.started.set()
            await asyncio.Event().wait()
        return await super().download(item, ctx)


@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", CancelledOnceSource, "x"), PLUGINS[1]]]
)
async def test_a_retried_cancelled_step_carries_the_performance_on_to_published(
    world: World, worker
):
    """ACT-6, bug #178: the steps cancelled with it are queued again behind it."""
    CancelledOnceSource.started = asyncio.Event()
    CancelledOnceSource.waited = set()
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(CancelledOnceSource.started.wait(), 30)
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    await cancel(world, download.id)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    cancelled = {j.kind: j for j in await jobs_of(world.engine, performance_id)}
    assert {cancelled[k].status for k in CHAIN[1:]} == {JobStatus.CANCELLED}

    await retry(world, download.id)
    await asyncio.sleep(0.2)
    performance = await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert performance.state == PerformanceState.PUBLISHED
    all_jobs = await jobs_of(world.engine, performance_id)
    by_kind: dict[str, list[Job]] = {}
    for job in all_jobs:
        by_kind.setdefault(job.kind, []).append(job)
    # Ingest and the download ran once each; the download's row was queued again.
    assert [j.id for j in by_kind[INGEST]] == [cancelled[INGEST].id]
    assert [j.id for j in by_kind[DOWNLOAD]] == [download.id]
    assert by_kind[DOWNLOAD][0].status == JobStatus.SUCCEEDED
    # Each later step: its cancelled job, then one new job that succeeded.
    previous = download.id
    for kind in CHAIN[2:]:
        old, new = by_kind[kind]
        assert old.id == cancelled[kind].id and old.status == JobStatus.CANCELLED
        assert new.status == JobStatus.SUCCEEDED and new.depends_on_id == previous
        previous = new.id
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])


@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", CancelledOnceSource, "x"), PLUGINS[1]]]
)
async def test_a_retried_step_waiting_on_a_cancelled_one_retries_from_the_earliest(
    world: World, worker
):
    """ACT-6, bug #184: retrying publish after a cancelled download retries the download."""
    CancelledOnceSource.started = asyncio.Event()
    CancelledOnceSource.waited = set()
    performance_id = await world.add(WARM_UP)
    await asyncio.wait_for(CancelledOnceSource.started.wait(), 30)
    download = {j.kind: j for j in await jobs_of(world.engine, performance_id)}[DOWNLOAD]
    await cancel(world, download.id)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    cancelled = {j.kind: j for j in await jobs_of(world.engine, performance_id)}

    answered = await retry(world, cancelled[PUBLISH].id)
    assert answered == download.id
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    by_kind: dict[str, list[Job]] = {}
    for job in await jobs_of(world.engine, performance_id):
        by_kind.setdefault(job.kind, []).append(job)
    assert [(j.id, j.status) for j in by_kind[DOWNLOAD]] == [(download.id, JobStatus.SUCCEEDED)]
    for kind in CHAIN[2:]:
        old, new = by_kind[kind]
        assert (old.id, old.status) == (cancelled[kind].id, JobStatus.CANCELLED)
        assert new.status == JobStatus.SUCCEEDED
    assert sorted(library_files(world.root)) == sorted([WARM_UP_AUDIO, WARM_UP_COVER])


@pytest.mark.parametrize("layout", ["{performer}.m4a"])
async def test_a_path_another_performance_publishes_to_is_refused_before_any_write(
    world: World, worker
):
    """PUB-7: the second is refused, with both named; the first's files are untouched."""
    first = await world.add(WARM_UP)
    await wait_for(world.engine, first, PerformanceState.PUBLISHED)
    files = library_files(world.root)
    assert sorted(files) == ["Synthetic Channel.jpg", "Synthetic Channel.m4a"]

    second = await world.add(OPENING)
    await wait_for(world.engine, second, PerformanceState.NEEDS_ATTENTION)
    plan = next(j for j in await jobs_of(world.engine, second) if j.kind == PLAN)
    assert plan.status == JobStatus.FAILED and plan.error is not None
    assert plan.error["code"] == "publish.path_taken"
    assert f"Performance {second}" in plan.error["message"]
    assert f"performance {first}" in plan.error["message"]
    assert library_files(world.root) == files
    assert await published_files(world.engine, second) == {}


async def test_a_working_copy_that_is_gone_is_reported(world: World, worker):
    """REC-6: a republish whose source audio is gone says so, and how to get it back."""
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    recording = await recording_of(world.engine, performance_id)
    assert recording.working_copy is not None
    (world.work_dir / recording.working_copy).unlink()

    await enqueue_chain(
        world.backend, performance_id=performance_id, library_id=world.library_id,
        kinds=(PLAN, RENDER, PUBLISH), after=None, created_by=None,
    )  # fmt: skip
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    render = [j for j in await jobs_of(world.engine, performance_id) if j.kind == RENDER][-1]
    assert render.error is not None and render.error["code"] == "pipeline.working_copy_missing"
    # The way back is Download again, not a retry of the download job, which
    # succeeded and cannot be retried (#394).
    hint = render.error["hint"] or ""
    assert "Download again on the performance's page" in hint
    assert "Retry" not in hint and "download job" not in hint
    download = next(j for j in await jobs_of(world.engine, performance_id) if j.kind == DOWNLOAD)
    assert download.status == JobStatus.SUCCEEDED  # so ``job.not_retryable``


@pytest.mark.parametrize("tools", [ToolsSettings(ffprobe="synthetic-missing-ffprobe")])
async def test_the_tools_come_from_the_settings(world: World, worker):
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    probe_job = next(
        j for j in await jobs_of(world.engine, performance_id) if j.kind == "pipeline.probe"
    )
    assert probe_job.error is not None
    assert probe_job.error["code"] == "pipeline.unreadable_audio"
    assert "synthetic-missing-ffprobe" in probe_job.error["message"]
    assert "tools.ffprobe" in probe_job.error["message"]
    # #461: the download succeeded, so the way back is to retry this job once ffprobe runs.
    hint = probe_job.error["hint"] or ""
    assert "install ffmpeg" in hint and "retry this job" in hint
    assert "download job" not in hint


async def test_a_probe_the_system_stopped_says_it_ran_out_of_memory(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """#432: a killed ffprobe is a want of memory, not a file that is not audio."""

    def killed(path: Path, **_kwargs: Any) -> Any:
        raise ProbeError(
            f"ffprobe failed on {path.name!r} (killed by signal 9 (SIGKILL))", killed=True
        )

    monkeypatch.setattr("boardtape.pipeline.media.probe", killed)
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    job = await probe_job(world.engine, performance_id)
    assert job.error is not None
    assert job.error["code"] == "pipeline.unreadable_audio"
    assert "ran out of memory" in job.error["message"]
    hint = job.error["hint"] or ""
    assert "more memory" in hint and "retry this job" in hint
    assert "not audio" not in hint


async def test_a_render_the_system_stopped_says_how_much_memory_it_needs(
    world: World, worker, monkeypatch: pytest.MonkeyPatch
):
    """#432: the render job's error names the memory, and how to give it more."""

    def killed(*_args: Any, **_kwargs: Any) -> bool:
        raise ChapterOutOfMemory(
            "ffmpeg failed (killed by signal 9 (SIGKILL)); the system most likely stopped it "
            "because it ran out of memory: a recording this long needs about 210 MiB for this "
            "step",
            needed=210 * 2**20,
        )

    monkeypatch.setattr("boardtape.pipeline.render.write_chapters", killed)
    monkeypatch.setattr("boardtape.pipeline.render.remove_chapters", killed)
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    render = next(j for j in await jobs_of(world.engine, performance_id) if j.kind == RENDER)
    assert render.error is not None and render.error["code"] == "pipeline.render_failed"
    assert "needs about 210 MiB for this step" in render.error["message"]
    hint = render.error["hint"] or ""
    assert "more memory" in hint and "retry the render job" in hint


# ---------------------------------------------------------------- SEC-8


class EscapingSource(ThumbnailSource):
    """Returns a file outside the job's directory, directly or through a link in it."""

    target: Path
    through_link = False

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        media = await super().download(item, ctx)
        if self.through_link:
            link = ctx.workdir / "linked.m4a"
            link.symlink_to(self.target)
            return media.model_copy(update={"path": link})
        return media.model_copy(update={"path": ctx.workdir / ".." / ".." / self.target.name})


@pytest.mark.parametrize(
    "plugins", [[LoadedPlugin("boardtape.sources", "fake", EscapingSource, "x"), PLUGINS[1]]]
)
@pytest.mark.parametrize("through_link", [False, True])
async def test_a_file_outside_the_job_s_directory_is_never_read(
    world: World, worker, tmp_path: Path, through_link: bool
):
    secret = tmp_path / "outside.m4a"
    secret.write_bytes(b"not for the library")
    EscapingSource.target = secret
    EscapingSource.through_link = through_link
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    download = next(
        j for j in await jobs_of(world.engine, performance_id) if j.kind == "pipeline.download"
    )
    assert download.error is not None and download.error["code"] == "pipeline.unsafe_media_path"
    assert str(tmp_path) not in download.error["message"]
    assert library_files(world.root) == {}
    assert secret.read_bytes() == b"not for the library"


@pytest.mark.parametrize("layout", ["{title}/{performer}.m4a"])
async def test_hostile_metadata_cannot_lead_a_write_out_of_the_library(world: World, worker):
    source = await world.source()
    recordings = {r.id: r for r in source.config.recordings}
    source._recordings[WARM_UP] = recordings[WARM_UP].model_copy(
        update={"title": "../../../escaped/..\\..\\x"}
    )
    source.config = source.config.model_copy(update={"channel_name": "/etc/.."})
    performance_id = await world.add(WARM_UP)
    await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    files = library_files(world.root)
    assert len(files) == 2
    for key in files:
        assert (world.root / key).resolve().is_relative_to(world.root.resolve())
    assert not (world.root.parent / "escaped").exists()


async def test_the_working_copy_s_stored_path_cannot_leave_the_work_directory(world: World):
    from boardtape.pipeline.errors import UnsafeMediaPath
    from boardtape.pipeline.files import file_in_work_dir

    for stored in ("../outside", "/etc/passwd", "media/../../x", "a\\..\\b"):
        with pytest.raises(UnsafeMediaPath):
            file_in_work_dir(world.work_dir, stored)
    assert file_in_work_dir(world.work_dir, "media/recording-1/audio.m4a") == (
        world.work_dir / "media" / "recording-1" / "audio.m4a"
    )


# ---------------------------------------------------------------- PUB-11


async def test_a_download_retry_never_builds_on_what_an_attempt_left(world: World, tmp_path: Path):
    """PUB-11, ADR-0016: the job's directory is emptied before the source is asked."""
    performance_id = await world.add(WARM_UP)
    async with AsyncSession(world.engine) as db:
        ingest = await db.scalar(select(Job).where(Job.performance_id == performance_id))
    assert ingest is not None
    job = await world.backend.get(ingest.id)
    assert job is not None
    await core.pipeline_step("pipeline.ingest", world.pipeline.services, _ingest)(
        job, FakeJobContext(workdir=tmp_path / "ingest")
    )
    download = next(
        j for j in await jobs_of(world.engine, performance_id) if j.kind == "pipeline.download"
    )
    record = await world.backend.get(download.id)
    assert record is not None
    workdir = tmp_path / "download"
    (workdir / "partial").mkdir(parents=True)
    (workdir / f"{WARM_UP}.m4a").write_bytes(b"half a file")
    (workdir / "partial" / "fragment").write_bytes(b"x")
    result = await world.pipeline.handlers()["pipeline.download"](
        record, FakeJobContext(workdir=workdir)
    )
    assert result is not None and result["downloaded"] is True
    assert sorted(p.name for p in workdir.iterdir()) == []  # the download was moved out
    recording = await recording_of(world.engine, performance_id)
    stored = world.work_dir / str(recording.working_copy)
    assert stored.read_bytes() != b"half a file"
    assert recording.working_copy_hash is not None

    # A working copy in place, with its hash, is not downloaded again.
    again = await world.pipeline.handlers()["pipeline.download"](
        record, FakeJobContext(workdir=workdir)
    )
    assert again is not None and again["downloaded"] is False
    # One that changed since is downloaded again.
    stored.write_bytes(b"changed")
    third = await world.pipeline.handlers()["pipeline.download"](
        record, FakeJobContext(workdir=workdir)
    )
    assert third is not None and third["downloaded"] is True
    assert (await world.source()).downloads == [WARM_UP, WARM_UP]


async def _ingest(services: Any, job: Any, ctx: JobContext) -> Any:
    from boardtape.pipeline.ingest import run_ingest

    return await run_ingest(services, job, ctx)


# ---------------------------------------------------------------- PERF-6


async def _ingested_download(world: World, performance_id: int, tmp_path: Path) -> JobRecord:
    """The download job of ``performance_id``, once its ingest has run."""
    async with AsyncSession(world.engine) as db:
        ingest = await db.scalar(select(Job).where(Job.performance_id == performance_id))
    assert ingest is not None
    job = await world.backend.get(ingest.id)
    assert job is not None
    await core.pipeline_step("pipeline.ingest", world.pipeline.services, _ingest)(
        job, FakeJobContext(workdir=tmp_path / "ingest")
    )
    download = next(
        j for j in await jobs_of(world.engine, performance_id) if j.kind == "pipeline.download"
    )
    record = await world.backend.get(download.id)
    assert record is not None
    return record


class _DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def _library_disk(monkeypatch: pytest.MonkeyPatch, root: Path, free: int) -> None:
    """A stand-in for the library's disk: ``free`` bytes free under ``root``."""

    def usage(path: Any) -> Any:
        assert Path(path) == root, path  # only the library's own folder is asked
        return _DiskUsage(total=100 * 2**30, used=100 * 2**30 - free, free=free)

    monkeypatch.setattr(storage_module, "disk_usage", usage)


async def test_a_full_library_fails_the_download_before_the_source_runs(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """PERF-6: the library's free space is checked first, and the error gives both figures."""
    performance_id = await world.add(WARM_UP)
    record = await _ingested_download(world, performance_id, tmp_path)
    recording = await recording_of(world.engine, performance_id)
    needed = library_bytes_needed(recording.duration_ms)
    _library_disk(monkeypatch, world.root, free=10 * 2**20)
    workdir = tmp_path / "download"
    (workdir / "partial").mkdir(parents=True)
    with pytest.raises(NotEnoughLibrarySpace) as info:
        await world.pipeline.handlers()["pipeline.download"](
            record, FakeJobContext(workdir=workdir)
        )
    assert info.value.code == "pipeline.not_enough_space" and not info.value.retryable
    assert info.value.message == (
        "The library Synthetic Library has 10.0 MiB free; this recording needs about "
        f"{needed / 2**20:.1f} MiB there once published."
    )
    assert (await world.source()).downloads == []  # the source was never asked
    assert (workdir / "partial").is_dir()  # nor was the work directory emptied
    assert (await recording_of(world.engine, performance_id)).working_copy is None


async def test_a_library_with_room_passes_the_check(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """PERF-6: with room enough, by a byte, the download goes ahead."""
    performance_id = await world.add(WARM_UP)
    record = await _ingested_download(world, performance_id, tmp_path)
    recording = await recording_of(world.engine, performance_id)
    _library_disk(monkeypatch, world.root, free=library_bytes_needed(recording.duration_ms))
    (tmp_path / "download").mkdir()
    result = await world.pipeline.handlers()["pipeline.download"](
        record, FakeJobContext(workdir=tmp_path / "download")
    )
    assert result is not None and result["downloaded"] is True
    assert (await world.source()).downloads == [WARM_UP]


def test_the_library_space_a_download_needs():
    assert library_bytes_needed(3_600_000) == 3600 * 40_000 + 64 * 2**20
    assert library_bytes_needed(None) == library_bytes_needed(3 * 3_600_000)
    assert library_bytes_needed(0) == library_bytes_needed(None)


class _NoFolderDriver:
    """A stand-in storage driver with no local folder, as an object store would be."""

    def __init__(self) -> None:
        self.marker_checks = 0

    async def check_marker(self) -> None:
        self.marker_checks += 1


class _UnmountedDriver(_NoFolderDriver):
    async def check_marker(self) -> None:
        raise NotALibraryError("the library folder is not there")


@pytest.mark.parametrize(
    ("storage", "why"),
    [
        (None, "its storage cannot be reached now"),
        (LibraryStorage(_NoFolderDriver()), "its storage does not say how much space is free"),  # type: ignore[arg-type]
        (LibraryStorage(_UnmountedDriver()), "its storage cannot be reached now"),  # type: ignore[arg-type]
    ],
)
async def test_a_library_that_cannot_say_its_free_space_is_logged_and_passed(
    storage: LibraryStorage | None, why: str, caplog: pytest.LogCaptureFixture
):
    """PERF-6: where the free space cannot be known, the job says so and goes on."""
    library = Library(name="Synthetic Library")
    ctx = FakeJobContext(workdir=Path("."))
    with caplog.at_level(logging.INFO, logger=ctx.log.name):
        await check_library_space(storage, library, 10 * 2**30, ctx)
    assert caplog.messages == [
        f"Did not check the free space of the library Synthetic Library before the download: {why}."
    ]


# ---------------------------------------------------------------- the rate limit (ADR-0011)


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds


async def test_requests_to_one_instance_are_paced_and_others_are_not():
    time = FakeTime()
    limiter = SourceLimiter(clock=time, sleep=time.sleep)
    policy = RateLimitPolicy(requests_per_minute=30, min_interval_ms=500)  # one every 2 s
    ctx = FakeJobContext(workdir=Path("."))
    for _ in range(3):
        await limiter.pace(1, policy, ctx)
    await limiter.pace(2, policy, ctx)
    assert time.slept == [2.0, 2.0]
    assert any(p.stage == "waiting" for p in ctx.progress_events)
    fast = RateLimitPolicy(requests_per_minute=600, min_interval_ms=3000)  # min interval wins
    assert SourceLimiter.interval(fast) == 3.0


async def test_downloads_from_one_instance_wait_for_a_free_slot():
    limiter = SourceLimiter()
    policy = RateLimitPolicy(
        requests_per_minute=6000, min_interval_ms=0, max_concurrent_downloads=2
    )
    running = peak = 0
    release = asyncio.Event()

    async def download() -> None:
        nonlocal running, peak
        async with limiter.download(7, policy, FakeJobContext(workdir=Path("."))):
            running += 1
            peak = max(peak, running)
            await release.wait()
            running -= 1

    tasks = [asyncio.create_task(download()) for _ in range(5)]
    await asyncio.sleep(0.05)
    assert running == 2
    release.set()
    await asyncio.gather(*tasks)
    assert peak == 2


# ---------------------------------------------------------------- the server


def test_the_server_runs_the_pipeline_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient

    from boardtape.api import ui
    from boardtape.api.app import create_app
    from boardtape.config import Settings
    from boardtape.config.settings import DatabaseSettings

    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    settings = Settings(
        data_dir=tmp_path / "data",
        database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'server.db'}"),
        tools=ToolsSettings(ffmpeg="/opt/synthetic/ffmpeg", ffprobe="/opt/synthetic/ffprobe"),
    )
    app = create_app(settings)
    asyncio.run(migrate.upgrade_async(settings.database_url))
    with TestClient(app):
        assert set(CHAIN) <= set(app.state.worker._handlers)
        services = app.state.pipeline.services
        assert services.tools.ffprobe == "/opt/synthetic/ffprobe"
        assert services.work_dir == settings.work_dir
        assert services.instances is app.state.plugin_instances
        # A step whose last lease runs out marks its performance (#167).
        hook = app.state.job_backend._on_lease_expired  # pyright: ignore[reportPrivateUsage]
        assert hook is core.after_lease_expired

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A world for pipeline tests: a library in a temporary folder, the fake source, a worker.

Shared by ``test_pipeline.py``, ``test_notify.py`` and the server process
that the S4 fault tests start and kill (``_pipeline_child.py``). ``clear`` is
for every test file that uses the shared PostgreSQL database. Nothing here
uses the network: the source is the SDK's ``FakeSource``, whose downloads are
synthetic ``.m4a`` files, with a generated thumbnail added, and a player is the
SDK's ``FakePlayer``, which can also write what it is told to a file, for a
test to read from another process. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import json
import os
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from PIL import Image
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.builtin.storage_local import LocalStorage
from boardtape.config.settings import ToolsSettings
from boardtape.db.engine import immediate
from boardtape.db.models import (
    Base,
    Job,
    JobStatus,
    Library,
    Performance,
    PlayerTarget,
    PluginInstance,
    PluginKind,
    Recording,
)
from boardtape.jobs import Backoff, DatabaseJobBackend, Worker, job_log_writer
from boardtape.jobs.backend import JobRecord
from boardtape.pipeline.core import after_cancel, after_lease_expired, after_retry, retry_target
from boardtape.pipeline.files import recording_dir, relative, sha256_file
from boardtape.pipeline.layout import DEFAULT_LAYOUT
from boardtape.pipeline.runner import Pipeline
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey
from boardtape_sdk import (
    DownloadedMedia,
    JobContext,
    NotifyResult,
    PublishedChange,
    SourceItem,
    SourceKind,
    SourceRef,
)
from boardtape_sdk.testing import FakePlayer, FakePlayerConfig, FakeSource

#: The tables ``clear`` leaves alone, unless it is told to empty them too.
_ACCOUNTS = {"users", "sessions", "api_keys"}

#: How long the notify job waits for more changes, in tests: long enough for a
#: test to see it queued, short enough not to slow it down.
NOTIFY_DEBOUNCE_IN_TESTS = dt.timedelta(milliseconds=200)

#: The fake source's recordings (``FakeSourceConfig``'s defaults).
WARM_UP = "SyntheticB2"
CLOSING = "SyntheticC3"
OPENING = "SyntheticA1"


def thumbnail_png() -> bytes:
    """A small, wide PNG: the same bytes every time."""
    out = io.BytesIO()
    Image.new("RGB", (64, 36), (200, 40, 40)).save(out, format="PNG")
    return out.getvalue()


class ThumbnailSource(FakeSource):
    """``FakeSource``, whose downloads also fetch a thumbnail, as a real source's would."""

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        media = await super().download(item, ctx)
        thumbnail = ctx.workdir / f"{item.ref.id}.png"
        thumbnail.write_bytes(thumbnail_png())
        return media.model_copy(update={"thumbnail_path": thumbnail})


class LogPlayerConfig(FakePlayerConfig):
    #: A file each batch is appended to, one JSON line per ``notify`` call.
    log: str | None = None


class LogPlayer(FakePlayer):
    """``FakePlayer``, which also appends each batch to ``config.log``, when it names a file."""

    config_model = LogPlayerConfig

    def __init__(self, config: LogPlayerConfig | None = None, context: Any = None) -> None:
        super().__init__(config or LogPlayerConfig(), context)
        self.log_path = config.log if config is not None else None

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        result = await super().notify(changes, ctx)
        if self.log_path is not None:
            line = json.dumps([change.model_dump(mode="json") for change in changes])
            await asyncio.to_thread(_append_line, Path(self.log_path), line)
        return result


def _append_line(path: Path, line: str) -> None:
    """Append ``line`` to ``path``, on disk before it returns: a kill right after keeps it."""
    with path.open("a", encoding="utf-8") as log:
        log.write(line + "\n")
        log.flush()
        os.fsync(log.fileno())


def logged_batches(path: Path) -> list[list[dict[str, Any]]]:
    """The batches a ``LogPlayer`` wrote to ``path``, in order."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


PLUGINS = [
    LoadedPlugin("boardtape.sources", "fake", ThumbnailSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
    LoadedPlugin("boardtape.players", "fake", LogPlayer, "boardtape-sdk"),
]


async def clear(engine: AsyncEngine, *, accounts: bool = False) -> None:
    """Empty every table, but the accounts' only with ``accounts``.

    PostgreSQL is one database shared by all the tests a worker runs, in an
    order that changes from run to run, so a test may find rows of any other
    file's. This is the one way to empty it: children first, and every table, so
    that no foreign key from a table a file does not know of refuses the delete.
    """
    async with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            if accounts or table.name not in _ACCOUNTS:
                await conn.execute(delete(table))


async def shorten_busy_timeout(engine: AsyncEngine, milliseconds: int = 200) -> None:
    """Make ``engine``'s writers give up on SQLite's write lock after ``milliseconds``, not 5 s."""

    def on_connect(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={milliseconds}")
        cursor.close()

    event.listen(engine.sync_engine, "connect", on_connect)  # after the engine's own policy
    await engine.dispose()  # connections already open keep the old timeout


@asynccontextmanager
async def holding_the_write_lock(engine: AsyncEngine) -> AsyncIterator[None]:
    """Hold SQLite's write lock from a connection of its own, as a stalled writer does."""
    async with engine.connect() as conn:
        await immediate(conn)
        async with conn.begin():
            yield


@dataclass
class World:
    engine: AsyncEngine
    backend: DatabaseJobBackend
    instances: PluginInstances
    pipeline: Pipeline
    root: Path
    work_dir: Path
    library_id: int
    source_instance_id: int
    storage_instance_id: int

    def ref(self, item_id: str) -> SourceRef:
        return SourceRef(
            source="fake",
            kind=SourceKind.ITEM,
            id=item_id,
            url=f"https://fake.invalid/item/{item_id}",
        )

    async def add(self, item_id: str) -> int:
        added = await self.pipeline.add_item(
            library_id=self.library_id,
            source_instance_id=self.source_instance_id,
            ref=self.ref(item_id),
        )
        return added.performance_id

    async def keep_working_copy(self, performance_id: int) -> None:
        """Record a synthetic working copy for the performance, as its first download leaves one.

        For a test that fakes a first publish with job rows and runs no worker:
        without it, a republish downloads the recording again first (#399).
        """
        async with AsyncSession(self.engine) as db:
            recording = await db.scalar(
                select(Recording).where(Recording.performance_id == performance_id)
            )
            assert recording is not None
            path = recording_dir(self.work_dir, recording.id) / "audio.m4a"
            path.write_bytes(b"synthetic working copy")
            recording.working_copy = relative(self.work_dir, path)
            recording.working_copy_hash = sha256_file(path)
            await db.commit()

    async def add_player(self, name: str = "Synthetic Player", *, log: Path | None = None) -> int:
        """A fake player instance, as one of the library's player targets. Returns its id."""
        async with AsyncSession(self.engine, expire_on_commit=False) as db:
            player = PluginInstance(
                kind=PluginKind.PLAYER, plugin="fake", name=name,
                config={"log": str(log)} if log is not None else {},
            )  # fmt: skip
            db.add(player)
            await db.flush()
            db.add(PlayerTarget(library_id=self.library_id, player_instance_id=player.id))
            await db.commit()
        return player.id

    async def player(self, player_instance_id: int) -> LogPlayer:
        async with AsyncSession(self.engine) as db:
            row = await db.get(PluginInstance, player_instance_id)
            assert row is not None
            live = await self.instances.get(db, row)
        assert isinstance(live, LogPlayer)
        return live

    async def source(self) -> FakeSource:
        async with AsyncSession(self.engine) as db:
            row = await db.get(PluginInstance, self.source_instance_id)
            assert row is not None
            live = await self.instances.get(db, row)
        assert isinstance(live, FakeSource)
        return live


def make_instances(http: httpx.AsyncClient, plugins: list[LoadedPlugin] | None = None):
    return PluginInstances(plugins or PLUGINS, SecretsKey.generate(), http)


async def make_world(
    engine: AsyncEngine,
    instances: PluginInstances,
    root: Path,
    work_dir: Path,
    *,
    layout: str = DEFAULT_LAYOUT,
    genre: str = "DJ Set",
    source_config: Mapping[str, Any] | None = None,
    tools: ToolsSettings | None = None,
    name: str = "Synthetic",
    notify_debounce: dt.timedelta | None = None,
    import_roots: Sequence[Path] = (),
) -> World:
    """A library at ``root``, with its marker, and a fake source instance, named ``name``."""
    root.mkdir(parents=True, exist_ok=True)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        storage = PluginInstance(
            kind=PluginKind.STORAGE, plugin="local", name=f"{name} Folder",
            config={"root": str(root)},
        )  # fmt: skip
        source = PluginInstance(
            kind=PluginKind.SOURCE, plugin="fake", name=f"{name} Source",
            config=dict(source_config or {}),
        )  # fmt: skip
        db.add_all([storage, source])
        await db.flush()
        library = Library(
            name=f"{name} Library",
            storage_instance_id=storage.id,
            path_layout=layout,
            genre=genre,
        )
        db.add(library)
        await db.commit()
        live = await instances.get(db, storage)
    assert isinstance(live, LocalStorage)
    await live.create_marker()
    return reopen(
        engine, instances, root, work_dir, library.id, source.id, storage.id,
        tools=tools, notify_debounce=notify_debounce, import_roots=import_roots,
    )  # fmt: skip


def reopen(
    engine: AsyncEngine,
    instances: PluginInstances,
    root: Path,
    work_dir: Path,
    library_id: int,
    source_instance_id: int,
    storage_instance_id: int,
    *,
    tools: ToolsSettings | None = None,
    notify_debounce: dt.timedelta | None = None,
    import_roots: Sequence[Path] = (),
) -> World:
    backend = DatabaseJobBackend(
        engine,
        on_lease_expired=after_lease_expired,  # as the server wires it
    )
    pipeline = Pipeline(
        engine,
        backend,
        instances,
        work_dir=work_dir,
        data_dir=work_dir.with_name(f"{work_dir.name}-data"),  # beside it, as in a server
        tools=tools or ToolsSettings(),
        notify_debounce=notify_debounce or NOTIFY_DEBOUNCE_IN_TESTS,
        import_roots=import_roots,
    )
    return World(
        engine, backend, instances, pipeline, root, work_dir,
        library_id, source_instance_id, storage_instance_id,
    )  # fmt: skip


def make_worker(
    world: World,
    *,
    heartbeat_every: dt.timedelta | None = None,
    owner: str | None = None,
    without: frozenset[str] = frozenset(),
):
    """A worker for ``world``'s pipeline; it runs no job of the kinds in ``without``.

    A worker learns that its job was cancelled from a heartbeat or a progress
    write. A test that cancels a job which reports nothing more needs a short
    ``heartbeat_every``: the default is 5 seconds.
    """
    kwargs: dict[str, Any] = {}
    if heartbeat_every is not None:
        kwargs["heartbeat_every"] = heartbeat_every
    return Worker(
        world.backend,
        {kind: run for kind, run in world.pipeline.handlers().items() if kind not in without},
        work_dir=world.work_dir,
        write_log=job_log_writer(world.engine),
        poll_every=dt.timedelta(milliseconds=50),
        progress_every=dt.timedelta(milliseconds=100),
        backoff=Backoff(first=dt.timedelta(milliseconds=50), longest=dt.timedelta(seconds=1)),
        owner=owner,
        **kwargs,
    )


async def retry_as_operator(world: World, job_id: int) -> int:
    """Retry ``job_id`` as Activity's *Retry* does (``POST /api/v1/jobs/{id}/retry``).

    Returns the id of the job the route would answer with.
    """
    current = await world.backend.get(job_id)
    assert current is not None
    target = await retry_target(world.backend, current)
    job = await world.backend.retry(target.id)
    assert job is not None
    await after_retry(world.backend, world.engine, job, asked=current)
    return job.id


async def cancel_as_operator(world: World, job_id: int) -> JobRecord:
    """Cancel ``job_id`` as Activity's *Cancel* does (``POST /api/v1/jobs/{id}/cancel``)."""
    job = await world.backend.cancel(job_id)
    assert job is not None
    await after_cancel(world.engine, job)
    return job


async def _will_run(db: AsyncSession, job: Job, jobs: Mapping[int, Job]) -> bool:
    """Whether ``job`` is running, or queued behind nothing that failed or was cancelled.

    It follows ``depends_on_id`` up the chain, through the queued steps, to the
    first job that is not queued: one that succeeded or is running lets the
    chain go on; one that failed or was cancelled holds it until a retry.
    ``jobs`` are the performance's; one it waits on that is not, it reads.
    """
    if job.status in (JobStatus.RUNNING, JobStatus.CANCELLING):
        return True
    if job.status != JobStatus.QUEUED:
        return False
    current = job
    while current.status == JobStatus.QUEUED and current.depends_on_id is not None:
        upstream = jobs.get(current.depends_on_id) or await db.get(Job, current.depends_on_id)
        if upstream is None:
            return True
        current = upstream
    return current.status not in (JobStatus.FAILED, JobStatus.CANCELLED)


async def wait_for(
    engine: AsyncEngine, performance_id: int, *states: str, within: float = 60
) -> Performance:
    """The performance once it is in one of ``states`` and none of its jobs will still run.

    A job will still run if it is running, or queued with nothing it waits on,
    directly or through others, failed or cancelled (``_will_run``). So a step
    queued behind one that has just succeeded keeps the performance unsettled,
    even when the performance is already in the state waited for, as a
    republished one is; a step stuck behind a failed or cancelled one waits for
    an operator's retry, and does not.
    """
    deadline = time.monotonic() + within
    while True:
        async with AsyncSession(engine) as db:
            performance = await db.get(Performance, performance_id)
            jobs = {
                job.id: job
                for job in await db.scalars(select(Job).where(Job.performance_id == performance_id))
            }
            settled = True
            for job in jobs.values():
                if await _will_run(db, job, jobs):
                    settled = False
                    break
        if performance is not None and performance.state in states and settled:
            return performance
        if time.monotonic() > deadline:
            state = performance.state if performance else None
            raise AssertionError(f"performance {performance_id} is {state}, not {states}")
        await asyncio.sleep(0.05)


def library_files(root: Path) -> dict[str, str]:
    """Every visible file in the library, by its key, with its SHA-256.

    Boardtape's own names (the marker, the trash, a temporary file being
    staged, all hidden) are left out: they are what nobody else ever sees.
    """
    found: dict[str, str] = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            path = Path(folder) / name
            key = path.relative_to(root).as_posix()
            found[key] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def empty_folders(root: Path) -> list[str]:
    """Every empty folder below the library's root, the root itself never included.

    The trash's folders are left out: they are Boardtape's own (ADR-0027).
    """
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".boardtape-trash"]
        path = Path(folder)
        if path != root and not dirs and not files:
            found.append(path.relative_to(root).as_posix())
    return sorted(found)


def hidden_files(root: Path) -> list[str]:
    """Every hidden file below the library's root, but the marker."""
    found = []
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = Path(folder) / name
            if name.startswith(".") and path.parent != root:
                found.append(path.relative_to(root).as_posix())
            elif name.startswith(".") and name != ".boardtape-library":
                found.append(name)
    return sorted(found)


async def wait_for_job(
    engine: AsyncEngine, kind: str, *statuses: str, within: float = 60, count: int | None = 1
) -> list[Job]:
    """The jobs of ``kind``, once there are ``count`` (None: any but none) in ``statuses``."""
    deadline = time.monotonic() + within
    while True:
        async with AsyncSession(engine) as db:
            jobs = list(
                (await db.scalars(select(Job).where(Job.kind == kind).order_by(Job.id))).all()
            )
        enough = len(jobs) == count if count is not None else bool(jobs)
        if enough and all(job.status in statuses for job in jobs):
            return jobs
        if time.monotonic() > deadline:
            seen = [(job.id, job.status) for job in jobs]
            raise AssertionError(f"{kind} jobs are {seen}, not {count} in {statuses}")
        await asyncio.sleep(0.05)

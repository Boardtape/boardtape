# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A world for pipeline tests: a library in a temporary folder, the fake source, a worker.

Shared by ``test_pipeline.py`` and the server process that the S4 fault tests
start and kill (``_pipeline_child.py``). Nothing here uses the network: the
source is the SDK's ``FakeSource``, whose downloads are synthetic ``.m4a``
files, with a generated thumbnail added. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.builtin.storage_local import LocalStorage
from boardtape.config.settings import ToolsSettings
from boardtape.db.models import (
    Base,
    Job,
    JobStatus,
    Library,
    Performance,
    PluginInstance,
    PluginKind,
)
from boardtape.jobs import Backoff, DatabaseJobBackend, Worker, job_log_writer
from boardtape.jobs.backend import DEFAULT_LEASE
from boardtape.pipeline.core import after_lease_expired
from boardtape.pipeline.layout import DEFAULT_LAYOUT
from boardtape.pipeline.runner import Pipeline
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey
from boardtape_sdk import DownloadedMedia, JobContext, SourceItem, SourceKind, SourceRef
from boardtape_sdk.testing import FakeSource

#: Tables a pipeline test leaves rows in, children first. Accounts are kept.
_KEPT = {"users", "sessions", "api_keys", "alembic_version"}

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


PLUGINS = [
    LoadedPlugin("boardtape.sources", "fake", ThumbnailSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
]


async def clear(engine: AsyncEngine) -> None:
    """Empty every table but the accounts: PostgreSQL is one database shared by all tests."""
    async with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name not in _KEPT:
                await conn.execute(delete(table))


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
    return reopen(engine, instances, root, work_dir, library.id, source.id, storage.id, tools=tools)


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
    lease_for: dt.timedelta | None = None,
) -> World:
    backend = DatabaseJobBackend(
        engine,
        lease_for=lease_for or DEFAULT_LEASE,
        on_lease_expired=after_lease_expired,  # as the server wires it
    )
    pipeline = Pipeline(
        engine, backend, instances, work_dir=work_dir, tools=tools or ToolsSettings()
    )
    return World(
        engine, backend, instances, pipeline, root, work_dir,
        library_id, source_instance_id, storage_instance_id,
    )  # fmt: skip


def make_worker(world: World, *, lease_for: dt.timedelta | None = None, owner: str | None = None):
    kwargs: dict[str, Any] = {}
    if lease_for is not None:
        kwargs["lease_for"] = lease_for
    return Worker(
        world.backend,
        world.pipeline.handlers(),
        work_dir=world.work_dir,
        write_log=job_log_writer(world.engine),
        poll_every=dt.timedelta(milliseconds=50),
        progress_every=dt.timedelta(milliseconds=100),
        backoff=Backoff(first=dt.timedelta(milliseconds=50), longest=dt.timedelta(seconds=1)),
        owner=owner,
        **kwargs,
    )


async def wait_for(
    engine: AsyncEngine, performance_id: int, *states: str, within: float = 60
) -> Performance:
    """The performance once it is in one of ``states`` and none of its jobs is running."""
    deadline = time.monotonic() + within
    while True:
        async with AsyncSession(engine) as db:
            performance = await db.get(Performance, performance_id)
            running = await db.scalar(
                select(Job.id).where(
                    Job.performance_id == performance_id,
                    Job.status.in_([JobStatus.RUNNING, JobStatus.CANCELLING]),
                )
            )
            due = await db.scalar(
                select(Job.id).where(
                    Job.performance_id == performance_id,
                    Job.status == JobStatus.QUEUED,
                    Job.depends_on_id.is_(None),
                )
            )
        settled = running is None and due is None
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

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A server process for the S4 fault tests: it runs the pipeline's jobs, and may kill itself.

``test_pipeline_faults.py`` starts it as ``python _pipeline_child.py <json>``,
where the JSON names the database, the library, the work directory and the
instance ids (``pipeline_harness.World``). With ``kill`` set to
``<step>:<point>``, the process sends itself SIGKILL at that point, as a crash
or a power cut would stop the server: no ``finally`` block runs, no lease is
released, nothing is flushed. It first writes the point's name to
``killed_at``, so the test knows the kill came where it was meant to.

Points:

- ``<kind>:after``: the step's work is done, but its job is not yet recorded
  as succeeded.
- ``pipeline.download:during``: the source has written half its file.
- ``pipeline.render:during``: one rendered file is in place, the others not.
- ``pipeline.publish:during``: half of the audio is copied into the library.
- ``pipeline.publish:between``: the first file is in the library, the next not.
- ``pipeline.publish:claimed``: a republish has claimed its new keys, and is
  about to move its first unchanged file to its new key.
- ``pipeline.publish:moved``: a republish has moved its first unchanged file
  to its new key, and has written nothing yet.
- ``player.notify:during``: a player has been told, but its result is not yet
  recorded.

A kill in the notify step (``player.notify:during`` and ``player.notify:after``)
waits first until every other job is recorded as finished. The publish queues
the notify job a short debounce before it records its own job, and on a slow
runner the notify job could otherwise reach the point first, leaving the
publish job running: a kill in the notify step is one after the publish.
- ``performance.trash:recorded``: the first file's trash id is recorded, and
  the file is about to move to the trash.
- ``performance.trash:moved``: the first file is in the trash, and its row is
  not yet marked.
- ``performance.restore:moved``: the first file is back at its key, and its row
  still has its trash id.

Without ``kill`` it runs until it is stopped.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import signal
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NoReturn

sys.path.insert(0, str(Path(__file__).parent))

import httpx
from pipeline_harness import ThumbnailSource, make_instances, make_worker, reopen
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.builtin.storage_local import LocalStorage
from boardtape.db.engine import create_engine
from boardtape.db.models import Job
from boardtape.jobs.backend import JobRecord
from boardtape.pipeline import files, notify, render
from boardtape.storage import atomic
from boardtape_sdk import JobContext


def die(point: str, marker: Path) -> NoReturn:
    """Kill this process, and never go on past ``point``.

    On macOS ``os.kill`` can return before the signal ends the process. Going
    on then would, say, rename a half-written file into place.
    """
    marker.write_text(point)
    os.kill(os.getpid(), signal.SIGKILL)
    while True:
        time.sleep(1)


#: The database, for ``others_finished``; set before the worker starts.
_engine: AsyncEngine | None = None


async def others_finished(within: float = 60.0) -> None:
    """Wait until every job but the notify jobs is recorded as finished."""
    assert _engine is not None
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        async with AsyncSession(_engine) as db:
            unfinished = await db.scalar(
                select(Job.id).where(Job.kind != notify.NOTIFY, Job.finished_at.is_(None)).limit(1)
            )
        if unfinished is None:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("a job other than the notify job did not finish")


def arm(point: str, marker: Path) -> None:
    """Patch the code under test so that the process dies at ``point``."""
    if point == "pipeline.download:during":
        original_download = ThumbnailSource.download

        async def download(self: ThumbnailSource, item: Any, ctx: JobContext) -> Any:
            (ctx.workdir / f"{item.ref.id}.m4a").write_bytes(b"\x00\x00\x00\x1cftyp" * 8)
            die(point, marker)
            return await original_download(self, item, ctx)

        ThumbnailSource.download = download  # type: ignore[method-assign]
    elif point == "pipeline.render:during":
        original_move = files.move_into
        moved = 0

        def move_into(src: Path, dest: Path) -> None:
            nonlocal moved
            original_move(src, dest)
            moved += 1
            if moved == 1:
                die(point, marker)

        render.move_into = move_into  # pyright: ignore[reportPrivateImportUsage]
    elif point == "pipeline.publish:during":
        original_write = atomic._write_all  # pyright: ignore[reportPrivateUsage]

        def into_the_library() -> bool:
            """Whether this write is the copy into the library, not an earlier step's copy."""
            frame = sys._getframe(2)  # pyright: ignore[reportPrivateUsage]
            while frame is not None:
                if frame.f_code is atomic.stage_copy_fd.__code__:
                    return True
                frame = frame.f_back
            return False

        def write_all(fd: int, data: bytes) -> None:
            if not into_the_library():
                original_write(fd, data)
                return
            original_write(fd, data[: len(data) // 2])
            os.fsync(fd)
            die(point, marker)

        atomic._write_all = write_all  # pyright: ignore[reportPrivateUsage]
    elif point == "pipeline.publish:between":
        original_put = LocalStorage.put
        puts = 0

        async def put(self: LocalStorage, key: str, src: Path, meta: Any) -> Any:
            nonlocal puts
            stored = await original_put(self, key, src, meta)
            puts += 1
            if puts == 1:
                die(point, marker)
            return stored

        LocalStorage.put = put  # type: ignore[method-assign]
    elif point in ("pipeline.publish:claimed", "pipeline.publish:moved"):
        original_move = LocalStorage.move

        async def move(self: LocalStorage, src_key: str, dst_key: str) -> Any:
            if point.endswith(":claimed"):
                die(point, marker)
            stored = await original_move(self, src_key, dst_key)
            die(point, marker)
            return stored

        LocalStorage.move = move  # type: ignore[method-assign]
    elif point in ("performance.trash:recorded", "performance.trash:moved"):
        original_trash = LocalStorage.trash

        async def trash(self: LocalStorage, key: str, trash_id: str) -> None:
            if point.endswith(":moved"):
                await original_trash(self, key, trash_id)
            die(point, marker)

        LocalStorage.trash = trash  # type: ignore[method-assign]
    elif point == "performance.restore:moved":
        original_restore = LocalStorage.restore

        async def restore(self: LocalStorage, trash_id: str, key: str) -> Any:
            await original_restore(self, trash_id, key)
            die(point, marker)

        LocalStorage.restore = restore  # type: ignore[method-assign]
    elif point == "player.notify:during":

        async def record_results(*args: Any, **kwargs: Any) -> None:
            await others_finished()
            die(point, marker)

        notify.record_results = record_results


def after(handlers: Mapping[str, Any], point: str, marker: Path) -> dict[str, Any]:
    """``handlers``, with the one named by ``<kind>:after`` dying once it has returned."""
    kind = point.removesuffix(":after")
    wrapped = dict(handlers)
    original = handlers[kind]

    async def handler(job: JobRecord, context: JobContext) -> Any:
        result = await original(job, context)
        if kind == notify.NOTIFY:
            await others_finished()
        die(point, marker)
        return result

    wrapped[kind] = handler
    return wrapped


async def main(spec: Mapping[str, Any]) -> None:
    point: str | None = spec.get("kill")
    marker = Path(spec["killed_at"])
    if point and not point.endswith(":after"):
        arm(point, marker)
    global _engine
    engine = _engine = create_engine(spec["database_url"])
    async with httpx.AsyncClient() as http:
        instances = make_instances(http)
        world = reopen(
            engine,
            instances,
            Path(spec["root"]),
            Path(spec["work_dir"]),
            spec["library_id"],
            spec["source_instance_id"],
            spec["storage_instance_id"],
        )
        worker = make_worker(world, owner=spec.get("owner"))
        if point and point.endswith(":after"):
            worker._handlers = after(worker._handlers, point, marker)  # pyright: ignore[reportPrivateUsage]
        await worker.start()
        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        await stop.wait()
        await worker.stop(dt.timedelta(seconds=1))
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(json.loads(sys.argv[1])))

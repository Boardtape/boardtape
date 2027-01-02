# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Trial only (spike #648), never merged: a recording's working copy as audio for the browser.

``GET /performances/{id}/audio`` answers single byte ranges from the working
copy (REC-6). ``piece`` bounds how many bytes one answer carries; 0 means as
many as were asked for. The other routes serve the test page and a log of what
the browser asked for.
"""

import asyncio
import os
import pathlib
import re
import time
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from ...auth.authorize import PERFORMANCES_READ
from ...db.models import Recording
from ...pipeline.working_copy import kept_copy
from ..deps import DbSession, require
from ..errors import NotFound
from .performances import PerformanceId, WorkDir, performance_resource

router = APIRouter(tags=["trial"], include_in_schema=False)
STATIC = pathlib.Path(__file__).parent / "trial_static"
LOG: list[dict[str, Any]] = []
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


class PieceResponse(Response):
    """A file, or one range of it, of at most ``piece`` bytes when a range was asked for."""

    def __init__(
        self, path: pathlib.Path, etag: str, piece: int, cache: str, chunk: int, entry: dict[str, Any]
    ) -> None:
        super().__init__()
        self.path, self.etag, self.piece, self.cache = path, etag, piece, cache
        self.chunk, self.entry = chunk, entry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # uvicorn drops what is sent after the client has gone, without a word:
        # without this watch the whole file would be read for nobody.
        answer = asyncio.create_task(self.answer(scope, send))

        async def watch() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass
            answer.cancel()

        gone = asyncio.create_task(watch())
        try:
            await answer
        except asyncio.CancelledError:
            if not gone.done():
                raise
        finally:
            gone.cancel()

    async def answer(self, scope: Scope, send: Send) -> None:
        size = (await asyncio.to_thread(os.stat, self.path)).st_size
        asked = {k.decode(): v.decode("latin-1") for k, v in scope["headers"]}
        start, end, status = 0, size, 200
        found = _RANGE.fullmatch(asked.get("range", ""))
        if found and asked.get("if-range", self.etag) == self.etag and any(found.groups()):
            first, last = found.groups()
            if first:
                start = int(first)
                end = min(int(last) + 1, size) if last else size
            else:
                start = max(size - int(last), 0)
            status = 206 if start < size else 416
            if self.piece and status == 206:
                end = min(end, start + self.piece)
        headers = [
            (b"content-type", b"audio/mp4"),
            (b"accept-ranges", b"bytes"),
            (b"etag", self.etag.encode()),
            (b"cache-control", self.cache.encode()),
        ]
        if status == 416:
            start = end = 0
            headers.append((b"content-range", f"bytes */{size}".encode()))
        elif status == 206:
            headers.append((b"content-range", f"bytes {start}-{end - 1}/{size}".encode()))
        headers.append((b"content-length", str(end - start).encode()))
        self.entry.update(status=status, start=start, length=end - start, sent=0, size=size)
        try:
            await send({"type": "http.response.start", "status": status, "headers": headers})
            async with await anyio.open_file(self.path, "rb") as file:
                await file.seek(start)
                while start < end:
                    data = await file.read(min(self.chunk, end - start))
                    if not data:
                        break
                    start += len(data)
                    await send({"type": "http.response.body", "body": data, "more_body": True})
                    self.entry["sent"] += len(data)
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            self.entry["ended"] = "complete"
        except BaseException as error:
            self.entry["ended"] = type(error).__name__
            raise
        finally:
            self.entry["t1"] = time.time()


@router.api_route(
    "/performances/{performance_id}/audio",
    methods=["GET", "HEAD"],
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
)
async def audio(
    performance_id: PerformanceId,
    request: Request,
    db: DbSession,
    work_dir: WorkDir,
    piece: Annotated[int, Query(ge=0)] = 0,
    cache: str = "private, no-store",
    chunk: int = 64 * 1024,
    tag: str = "",
) -> Any:
    recording = await db.scalar(
        select(Recording).where(Recording.performance_id == performance_id).order_by(Recording.id)
    )
    path = (
        await asyncio.to_thread(kept_copy, work_dir, recording, verify=False)
        if recording is not None
        else None
    )
    etag = f'"{recording.working_copy_hash}"' if recording is not None else ""
    # As the event stream does: a long answer must not keep a database connection.
    await db.close()
    if path is None:
        raise NotFound("This recording's downloaded audio is not here.")
    entry: dict[str, Any] = {
        "t0": time.time(),
        "tag": tag,
        "range": request.headers.get("range"),
        "if_range": request.headers.get("if-range"),
        "dest": request.headers.get("sec-fetch-dest"),
        "encoding": request.headers.get("accept-encoding"),
        "ended": None,
    }
    LOG.append(entry)
    return PieceResponse(path, etag, piece, cache, chunk, entry)


@router.get("/performances/{performance_id}/audio/log", dependencies=[require(PERFORMANCES_READ, performance_resource)])
async def log(performance_id: PerformanceId, clear: bool = False) -> list[dict[str, Any]]:
    out = list(LOG)
    if clear:
        LOG.clear()
    return out


@router.get("/trial/{name}")
async def static(name: str) -> FileResponse:
    path = STATIC / name
    if path.parent != STATIC or not path.is_file():
        raise NotFound("No such trial file.")
    return FileResponse(path, headers={"Cache-Control": "no-cache"})

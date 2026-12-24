# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The download and probe jobs, and the recording's working copy (REC-6, PUB-11).

**Download.** A recording whose working copy is in place, with the hash
recorded when it was stored, is not downloaded again (PIPE-3): the job ends at
once. Otherwise the job empties its work directory first, so a retry never
builds on what an earlier attempt left there (PUB-11, ADR-0016), and asks the
source plugin to download into it, within the instance's rate limit
(``boardtape.pipeline.limits``). The file the plugin returns must be a regular
file inside the job's directory (SEC-8). Its hash is taken, it is renamed to
``work_dir/media/recording-<id>/audio.<ext>``, and only then are its path and
hash recorded. A crash before that leaves no recorded working copy, so the
next attempt downloads again; one after it finds the copy in place. A
download that replaces a working copy recorded before, which is gone or
changed, says so in its progress and its log (REC-6): **Download again**
queues it, and so does a republish that needs the working copy (#399,
``republish.steps_for``).

The source's thumbnail, when the download fetched one, is kept beside it as
``thumbnail``, for the cover (PUB-3). An image the operator uploaded in its
place (``performances.artwork``) is the cover instead while
it is in place (``cover_image``). The metadata the download learned
replaces what was fetched before (ADR-0012). Then the tracklists in that
metadata, the recording's chapters and the timestamps in its description,
are read again (``boardtape.pipeline.tracklists.import_source_tracklists``,
SET-3), as the ingest read them, before the plan that follows reads the
active one; the same ones are not stored twice. A download that
finds the working copy in place does this too, from the metadata already
stored, since an earlier attempt may have stopped before it.

**Free space** (PERF-6). Before the source is asked, the job checks that the
library's disk has room for what the download will be published as
(``library_bytes_needed``: the audio at 320 kbit/s for the recording's
duration, or three hours when it is not known yet, and room for the cover and
the CUE sheet), and fails with both figures when it has not. Only a library in
a local folder can say how much is free (``LibraryStorage.space``); for any
other, and for one whose storage cannot be reached now, the job says in its log
that the check was skipped, and goes on: the publish step reports a library it
cannot write to. The source checks its own work directory (the YouTube
source's ``check_free_space``).

**Probe** reads the working copy's duration with ``tools.ffprobe``, for the
chapter plan, and records it on the recording.
"""

from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import JobContext, PluginError

from ..db.models import Library, Performance, Recording
from ..errors import BoardtapeError
from ..jobs.backend import JobRecord
from ..media.probe import ProbeError, printable, probe
from .core import Services, load, source_for, source_item, write_session
from .errors import NotEnoughLibrarySpace, UnreadableAudio, UnsafeMediaPath, WorkingCopyMissing
from .files import (
    empty_dir,
    file_in_job,
    file_in_work_dir,
    move_into,
    recording_dir,
    relative,
    sha256_bytes,
    sha256_file,
)
from .ingest import apply_metadata
from .storage import LibraryStorage, library_storage
from .tracklists import import_source_tracklists
from .working_copy import kept_copy

__all__ = [
    "AGAIN_MESSAGE",
    "THUMBNAIL_NAME",
    "CoverImage",
    "check_library_space",
    "cover_image",
    "library_bytes_needed",
    "read_cover",
    "run_download",
    "run_probe",
    "thumbnail_of",
    "uploaded_artwork",
    "working_copy",
]

#: Bytes per second of published audio assumed when sizing a download: 320 kbit/s,
#: above the 256 kbit/s of the best stereo AAC that YouTube offers.
LIBRARY_BYTES_PER_SECOND: Final = 40_000
#: Room for the cover, the CUE sheet and the driver's own files.
LIBRARY_HEADROOM_BYTES: Final = 64 * 1024 * 1024
#: Assumed when the recording's duration is not known yet: three hours.
DEFAULT_DURATION_MS: Final = 3 * 3600 * 1000

#: A download's progress, when it replaces a working copy that is gone (REC-6, #399).
AGAIN_MESSAGE: Final = "Downloading the recording again: the earlier download is gone."

#: The source's thumbnail in the recording's folder, whatever its format.
THUMBNAIL_NAME = "thumbnail"
_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")


def _audio_name(path: Path) -> str:
    suffix = path.suffix.lower()
    return "audio" + (suffix if _SUFFIX.fullmatch(suffix) else ".bin")


def _missing() -> WorkingCopyMissing:
    # Not "retry the download job": it succeeded, and a succeeded job cannot be
    # retried (#394). *Download again* queues a new chain (REC-6).
    return WorkingCopyMissing(
        "The recording's downloaded audio is gone, or is no longer the file that was downloaded.",
        hint="Choose Download again on the performance's page: it downloads the recording "
        "from its source, then publishes it. If its source is not known, add the recording "
        "again, or import the file.",
    )


async def working_copy(work_dir: Path, recording: Recording, *, verify: bool = False) -> Path:
    """The recording's working copy; ``WorkingCopyMissing`` if it is gone (REC-6)."""
    path = await asyncio.to_thread(kept_copy, work_dir, recording, verify=verify)
    if path is None:
        raise _missing()
    return path


def thumbnail_of(work_dir: Path, recording_id: int) -> Path | None:
    """The source's thumbnail of the recording, if the download kept one."""
    path = work_dir / "media" / f"recording-{int(recording_id)}" / THUMBNAIL_NAME
    return path if path.is_file() and not path.is_symlink() else None


#: Where a cover comes from: the operator's upload, or the source's thumbnail.
CoverOrigin = Literal["upload", "source"]
UPLOAD: Final = "upload"
SOURCE: Final = "source"


@dataclass(frozen=True)
class CoverImage:
    """The image a performance's cover is made from (PUB-3)."""

    origin: CoverOrigin
    path: Path
    #: The upload's recorded hash, which its bytes must still have; None for the thumbnail.
    content_hash: str | None


def uploaded_artwork(data_dir: Path, performance: Performance) -> Path | None:
    """The image the operator uploaded as the performance's artwork, if it is recorded and in place.

    Its hash is not checked here: a reader checks the bytes it read.
    """
    if performance.artwork is None or performance.artwork_hash is None:
        return None
    try:
        path = file_in_work_dir(data_dir, performance.artwork)
    except UnsafeMediaPath:
        return None
    return path if path.is_file() and not path.is_symlink() else None


def cover_image(
    work_dir: Path, data_dir: Path, performance: Performance, recording: Recording
) -> CoverImage | None:
    """What the cover is made from: the uploaded artwork, else the source's thumbnail, else none."""
    uploaded = uploaded_artwork(data_dir, performance)
    if uploaded is not None:
        return CoverImage(UPLOAD, uploaded, performance.artwork_hash)
    thumbnail = thumbnail_of(work_dir, recording.id)
    return CoverImage(SOURCE, thumbnail, None) if thumbnail is not None else None


def read_cover(
    work_dir: Path, data_dir: Path, performance: Performance, recording: Recording | None
) -> tuple[bytes | None, str, bool]:
    """The bytes the cover is made from, what they are, and whether an upload was passed over.

    The uploaded artwork, if its bytes still have the hash it was stored with;
    else the source's thumbnail. An upload that is gone or changed is passed
    over. The bytes are None when there is no image to make the cover from.
    """
    uploaded = uploaded_artwork(data_dir, performance)
    passed_over = performance.artwork is not None
    if uploaded is not None:
        try:
            data: bytes | None = uploaded.read_bytes()
        except OSError:
            data = None
        if data is not None and sha256_bytes(data) == performance.artwork_hash:
            return data, "uploaded artwork", False
    thumbnail = thumbnail_of(work_dir, recording.id) if recording is not None else None
    data = thumbnail.read_bytes() if thumbnail is not None else None
    return data, "source's thumbnail", passed_over


def _store(
    work_dir: Path, recording_id: int, audio: Path, thumbnail: Path | None
) -> tuple[str, str]:
    """Rename the download into the recording's folder; its relative path and its hash."""
    digest = sha256_file(audio)
    folder = recording_dir(work_dir, recording_id)
    final = folder / _audio_name(audio)
    for stale in folder.glob("audio.*"):
        if stale.name != final.name:
            stale.unlink(missing_ok=True)
    move_into(audio, final)
    kept = folder / THUMBNAIL_NAME
    if thumbnail is not None:
        move_into(thumbnail, kept)
    else:
        kept.unlink(missing_ok=True)
    return relative(work_dir, final), digest


async def _source_tracklists(services: Services, job: JobRecord, ctx: JobContext) -> None:
    if job.performance_id is None:
        return
    ctx.progress(stage="download", message="Reading the recording's chapters and description.")
    await import_source_tracklists(
        services, performance_id=job.performance_id, ctx=ctx, created_by=job.created_by
    )


def library_bytes_needed(duration_ms: int | None) -> int:
    """Free space in the library that a recording of ``duration_ms`` needs once published."""
    if duration_ms is None or duration_ms <= 0:
        duration_ms = DEFAULT_DURATION_MS
    return math.ceil(duration_ms / 1000 * LIBRARY_BYTES_PER_SECOND) + LIBRARY_HEADROOM_BYTES


def _size(count: int) -> str:
    value = float(count)
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")  # pragma: no cover


async def check_library_space(
    storage: LibraryStorage | None, library: Library, needed: int, ctx: JobContext
) -> None:
    """Fail early, with the figures, when ``library`` has less than ``needed`` free (PERF-6).

    ``storage`` is None when the library's storage cannot be reached now. When
    the free space cannot be read, the check is skipped, and the job's log says so.
    """
    usage = None
    if storage is not None:
        try:
            await storage.check_marker()
        except (BoardtapeError, PluginError):
            storage = None  # the figures would not be the library's
        else:
            usage = await asyncio.to_thread(storage.space)
    if usage is None:
        why = (
            "its storage cannot be reached now"
            if storage is None
            else "its storage does not say how much space is free"
            if storage.local_root() is None
            else "its disk's free space cannot be read"
        )
        ctx.log.info(
            "Did not check the free space of the library %s before the download: %s.",
            library.name,
            why,
        )
        return
    if usage.free < needed:
        raise NotEnoughLibrarySpace(
            f"The library {library.name} has {_size(usage.free)} free; "
            f"this recording needs about {_size(needed)} there once published.",
            hint="Free some space on the library's disk, or move the library to a larger "
            "one, then retry the job.",
        )


async def _library_storage(
    services: Services, db: AsyncSession, library: Library
) -> LibraryStorage | None:
    try:
        return await library_storage(services.instances, db, library)
    except BoardtapeError:  # disabled or misconfigured: the publish step says so
        return None


async def run_download(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The download job. See the module docstring."""
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        loaded = await load(db, job.performance_id)
        recording, library = loaded.recording, loaded.library
        in_place = await asyncio.to_thread(kept_copy, services.work_dir, recording, verify=True)
        found = None if in_place else await source_for(services, db, recording)
        storage = None if found is None else await _library_storage(services, db, library)
    if found is None:
        await _source_tracklists(services, job, ctx)
        ctx.progress(1.0, stage="download", message="The recording is already downloaded.")
        return {"downloaded": False, "content_hash": recording.working_copy_hash}
    instance_id, source = found
    await check_library_space(storage, library, library_bytes_needed(recording.duration_ms), ctx)
    # PUB-11: never build on what an earlier attempt left behind.
    await asyncio.to_thread(empty_dir, ctx.workdir)
    if recording.working_copy is None:
        ctx.progress(0.0, stage="download", message="Downloading the recording.")
    else:  # REC-6, #399: Download again, or a republish that needs the working copy
        ctx.log.info(
            "The recording's downloaded audio is gone, or is no longer the file that was "
            "downloaded: downloading it again from its source."
        )
        ctx.progress(0.0, stage="download", message=AGAIN_MESSAGE)
    async with services.limiter.download(instance_id, source.rate_limit, ctx):
        media = await source.download(source_item(recording), ctx)
    audio = file_in_job(ctx.workdir, media.path, "download")
    thumbnail = (
        file_in_job(ctx.workdir, media.thumbnail_path, "thumbnail")
        if media.thumbnail_path is not None
        else None
    )
    ctx.progress(stage="download", message="Keeping the downloaded audio.")
    stored, digest = await asyncio.to_thread(
        _store, services.work_dir, recording.id, audio, thumbnail
    )
    async with write_session(services.engine) as db:
        loaded = await load(db, job.performance_id)
        loaded.recording.working_copy = stored
        loaded.recording.working_copy_hash = digest
        if media.metadata is not None:
            apply_metadata(loaded.performance, loaded.recording, media.metadata)
    await _source_tracklists(services, job, ctx)
    ctx.progress(1.0, stage="download", message="Downloaded.")
    return {"downloaded": True, "content_hash": digest}


async def run_probe(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The probe job: the working copy's duration, from ``tools.ffprobe``."""
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        recording = (await load(db, job.performance_id)).recording
    path = await working_copy(services.work_dir, recording)
    ctx.progress(stage="probe", message="Reading the audio's length.")
    try:
        result = await asyncio.to_thread(probe, path, ffprobe=services.tools.ffprobe)
    except ProbeError as exc:
        if exc.killed:
            raise UnreadableAudio(
                f"The downloaded file could not be read: {printable(str(exc))}; the system "
                "most likely stopped ffprobe because it ran out of memory",
                hint="Give Boardtape more memory, then retry this job. ffprobe needs more "
                "memory the longer the recording is: raise the container's or the app's "
                "memory limit, or free memory on the machine.",
            ) from exc
        raise UnreadableAudio(
            f"The downloaded file could not be read as audio: {printable(str(exc))}",
            # Not "retry the download job": it succeeded, and a succeeded job
            # cannot be retried (#394, #461). ffprobe that cannot run ends here too.
            hint="If the message says that ffprobe was not found or timed out, install "
            "ffmpeg, which includes ffprobe, then retry this job. Otherwise the source gave "
            "a file that is not audio: report it, with this job's log.",
        ) from exc
    duration_ms = round(result.duration * 1000)
    async with write_session(services.engine) as db:
        loaded = await load(db, job.performance_id)
        loaded.recording.duration_ms = duration_ms
    ctx.progress(1.0, stage="probe", message="Read the audio's length.")
    return {"duration_ms": duration_ms}

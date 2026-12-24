# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The render job: the files to publish, made from the working copy (PUB-1, PUB-3).

It reads the plan job's result, checks that the working copy still has the
hash it was stored with (PUB-11), and works in its own work directory:

- **audio**: a copy of the working copy, with the plan's chapters embedded by
  ``tools.ffmpeg`` (checked with ``tools.ffprobe``) when there are any, then
  the plan's tags (``PublicationTags``). The working copy itself is never
  changed, so every render starts from the same file and makes the same bytes.
  The copy keeps nothing of the working copy's own metadata (PUB-1, #188): its
  chapters are the plan's only, and it has none when the plan has none, even
  if the working copy came with some, as one downloaded before Boardtape
  stopped embedding the source's chapters does, or a file imported from a
  folder. Its tags are the plan's only, written ``exclusive``, with the cover
  below embedded when there is one (#448): Music Assistant shows a cover only
  when it is embedded, or in a file named ``cover`` or ``folder``.
- **cue**: the plan's CUE sheet, as UTF-8.
- **cover**: the image the operator uploaded as the performance's artwork, or
  else the source's thumbnail, normalised to a square JPEG the same way
  (PUB-3). An upload whose file is gone, or no longer has the hash it was
  stored with, is not used: the cover comes from the thumbnail, with a warning
  on the job. An image that cannot be read leaves the performance without a
  cover, with a warning on the job, rather than stopping it. The cover is
  made first, so that the audio can embed it.

Each file is then renamed into ``work_dir/media/recording-<id>/render/`` as
``<rendition>-<first 16 hex digits of its hash>.<ext>``, and the job's result
lists them with their keys, hashes and sizes for the publish job. Files an
earlier render left there are removed. Once the publish job has succeeded, it
removes these files too: a republish renders them again (REC-6).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import JobContext

from ..jobs.backend import JobRecord
from ..media.probe import Chapter, printable
from ..private_files import make_private_dir
from ..renditions.artwork import ArtworkError, normalize_artwork
from ..renditions.mp4_chapters import (
    ChapterError,
    ChapterOutOfMemory,
    remove_chapters,
    write_chapters,
)
from ..renditions.tags import PublicationTags, TagError, write_publication_tags
from ..storage.atomic import copy_file
from .core import PLAN, Services, load, upstream_result
from .errors import PipelineInputMissing, RenderFailed
from .files import move_into, recording_dir, relative, sha256_file
from .media import read_cover, working_copy

__all__ = ["RENDER_DIR", "SUFFIXES", "run_render"]

#: The folder in a recording's folder that holds the files the publish job reads.
RENDER_DIR: Final = "render"
#: Each rendition's file extension.
SUFFIXES: Final[Mapping[str, str]] = {"audio": ".m4a", "cue": ".cue", "cover": ".jpg"}

#: A warning's code, when the thumbnail could not be made into a cover.
COVER_SKIPPED: Final = "pipeline.cover_skipped"
#: A warning's code, when the uploaded artwork is gone or changed, and the thumbnail is used.
ARTWORK_GONE: Final = "pipeline.artwork_gone"


def _tags(plan: Mapping[str, Any]) -> PublicationTags:
    tags = plan["tags"]
    return PublicationTags(
        source=str(tags["source"]),
        source_id=str(tags["source_id"]),
        performer=tags.get("performer"),
        title=tags.get("title"),
        date=dt.date.fromisoformat(tags["date"]) if tags.get("date") else None,
        genre=str(tags["genre"]),
        tracklist_url=tags.get("tracklist_url"),
    )


def _audio(
    source: Path, out: Path, plan: Mapping[str, Any], services: Services, cover: bytes | None
) -> None:
    copy_file(source, out)
    chapters = [Chapter(c["start"], c["end"], c["title"]) for c in plan.get("chapters") or ()]
    duration = plan["duration_ms"] / 1000
    ffmpeg, ffprobe = services.tools.ffmpeg, services.tools.ffprobe
    try:
        if chapters:
            write_chapters(
                out, chapters, expected_duration=duration, ffmpeg=ffmpeg, ffprobe=ffprobe
            )
        else:
            remove_chapters(out, expected_duration=duration, ffmpeg=ffmpeg, ffprobe=ffprobe)
        write_publication_tags(out, _tags(plan), cover=cover, exclusive=True)
    except ChapterOutOfMemory as exc:
        raise RenderFailed(
            f"The file to publish could not be made: {printable(str(exc))}",
            hint="Give Boardtape more memory, then retry the render job. This step needs about "
            "what the message says on top of what the server itself uses: raise the "
            "container's or the app's memory limit, or free memory on the machine.",
        ) from exc
    except (ChapterError, TagError) as exc:
        raise RenderFailed(
            f"The file to publish could not be made: {printable(str(exc))}",
            hint="Retry the render job. If it fails again, check the server's log.",
        ) from exc


def _place(made: Mapping[str, Path], folder: Path, work_dir: Path) -> dict[str, dict[str, Any]]:
    """Rename each made file into ``folder`` by its content; remove what else is there."""
    make_private_dir(folder)
    placed: dict[str, dict[str, Any]] = {}
    for rendition, path in made.items():
        digest = sha256_file(path)
        final = folder / f"{rendition}-{digest.removeprefix('sha256:')[:16]}{SUFFIXES[rendition]}"
        size = path.stat().st_size
        move_into(path, final)
        placed[rendition] = {
            "path": relative(work_dir, final),
            "content_hash": digest,
            "size": size,
        }
    keep = {Path(entry["path"]).name for entry in placed.values()}
    for stale in folder.iterdir():
        if stale.name not in keep:
            stale.unlink(missing_ok=True)
    return placed


async def run_render(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The render job. See the module docstring."""
    plan = await upstream_result(services.backend, job, PLAN)
    keys: Mapping[str, str] = plan.get("keys") or {}
    if "audio" not in keys:
        raise PipelineInputMissing(
            "The plan for this performance names no audio file.",
            hint="Retry the performance's plan job.",
        )
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        loaded = await load(db, job.performance_id)
    performance, recording = loaded.performance, loaded.recording
    ctx.progress(stage="render", message="Checking the downloaded audio.")
    source = await working_copy(services.work_dir, recording, verify=True)
    cover: Path | None = None
    embed: bytes | None = None  # the cover's JPEG, embedded in the audio too (#448)
    if "cover" in keys:
        what = "source's thumbnail"
        try:
            data, what, passed_over = await asyncio.to_thread(
                read_cover, services.work_dir, services.data_dir, performance, recording
            )
            if passed_over:
                ctx.emit_warning(
                    ARTWORK_GONE,
                    "The uploaded artwork is gone, or is no longer the file that was uploaded.",
                    hint="The source's thumbnail is used instead. Upload the artwork again.",
                )
            if data is None:
                raise ArtworkError("the source's thumbnail is gone")
            artwork = await asyncio.to_thread(normalize_artwork, data)
        except (ArtworkError, OSError) as exc:
            ctx.emit_warning(
                COVER_SKIPPED,
                f"The {what} could not be used as the cover: {printable(str(exc))}",
                hint="The performance is published without a cover.",
            )
        else:
            cover = ctx.workdir / f"cover{SUFFIXES['cover']}"
            await asyncio.to_thread(cover.write_bytes, artwork.data)
            embed = artwork.data
    out = ctx.workdir / f"audio{SUFFIXES['audio']}"
    ctx.progress(stage="render", message="Writing tags and chapters.")
    await asyncio.to_thread(_audio, source, out, plan, services, embed)
    # In this order in the result: audio, CUE sheet, cover.
    made: dict[str, Path] = {"audio": out}
    if "cue" in keys and plan.get("cue"):
        cue = ctx.workdir / f"cue{SUFFIXES['cue']}"
        await asyncio.to_thread(cue.write_text, plan["cue"], "utf-8")
        made["cue"] = cue
    if cover is not None:
        made["cover"] = cover
    folder = recording_dir(services.work_dir, recording.id) / RENDER_DIR
    placed = await asyncio.to_thread(_place, made, folder, services.work_dir)
    ctx.progress(1.0, stage="render", message="Made the files to publish.")
    return {"files": {r: {"key": keys[r], **entry} for r, entry in placed.items()}}

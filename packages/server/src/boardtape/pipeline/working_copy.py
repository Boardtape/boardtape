# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Whether a recording's working copy is in place, and whether it can be downloaded again (REC-6).

The performance page (``source_audio``), **Download again** and a republish
(``republish.steps_for``, #399) all ask the same two questions, here, so that
they agree. Neither reads the working copy's bytes: a working copy whose file
is there counts as in place, and the render checks its hash (PUB-11).

So that the page can offer **Download again** for a working copy whose file is
there but changed (#461), ``source_audio`` also says whether the latest probe
or render refused it, from those jobs' errors. A republish does not go by it:
it downloads again by itself only a working copy that is not in place (#399).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Job, JobStatus, PluginInstance, PluginKind, Recording
from .core import PROBE, RENDER
from .errors import WorkingCopyMissing
from .files import file_in_work_dir, sha256_file

__all__ = ["SourceAudio", "kept_copy", "source_audio", "working_copy_in_place"]


def kept_copy(work_dir: Path, recording: Recording, *, verify: bool) -> Path | None:
    """The working copy, if it is recorded and in place (with its recorded hash, if ``verify``)."""
    if recording.working_copy is None or recording.working_copy_hash is None:
        return None
    path = file_in_work_dir(work_dir, recording.working_copy)
    try:
        if not path.is_file() or path.is_symlink():
            return None
        if verify and sha256_file(path) != recording.working_copy_hash:
            return None
    except OSError:
        return None
    return path


async def working_copy_in_place(work_dir: Path, recording: Recording) -> bool:
    """Whether the recording's working copy is recorded and its file is there, unread (REC-6)."""
    return await asyncio.to_thread(kept_copy, work_dir, recording, verify=False) is not None


@dataclass(frozen=True)
class SourceAudio:
    """Whether a performance can be rendered again, and if not, downloaded again (REC-6)."""

    #: The working copy is in place, so a republish can render.
    kept: bool
    #: The source item is known and its source instance exists, so it can be downloaded again.
    downloadable: bool
    #: The latest probe or render failed because the working copy was gone, or was no longer
    #: the file that was downloaded (#461). Only a new download clears it.
    refused: bool = False

    @property
    def download_first(self) -> bool:
        """Whether a republish downloads the recording again before it plans (#399)."""
        return not self.kept and self.downloadable


async def source_audio(db: AsyncSession, work_dir: Path, performance_id: int) -> SourceAudio:
    """``SourceAudio`` for the performance's first recording; both false when it has none."""
    recording = await db.scalar(
        select(Recording).where(Recording.performance_id == performance_id).order_by(Recording.id)
    )
    if recording is None:
        return SourceAudio(kept=False, downloadable=False)
    refused = await _refused(db, performance_id)
    kept = await working_copy_in_place(work_dir, recording)
    source = (
        await db.get(PluginInstance, recording.source_instance_id)
        if recording.source_instance_id is not None
        else None
    )
    downloadable = (
        recording.origin == "download" and source is not None and source.kind == PluginKind.SOURCE
    )
    return SourceAudio(kept=kept, downloadable=downloadable, refused=refused)


async def _refused(db: AsyncSession, performance_id: int) -> bool:
    """Whether the latest probe or render failed with ``pipeline.working_copy_missing``."""
    for kind in (PROBE, RENDER):
        job = await db.scalar(
            select(Job)
            .where(Job.performance_id == performance_id, Job.kind == kind)
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )
        if (
            job is not None
            and job.status == JobStatus.FAILED
            and (job.error or {}).get("code") == WorkingCopyMissing.code
        ):
            return True
    return False

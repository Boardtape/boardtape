# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The plan job: where a performance's files go, and what they hold (PUB-1, PUB-6, PUB-7).

**Paths.** The audio's key is the library's layout filled with the
performance's performer, title and date and the source item's id
(``layout.render_key``, PUB-6), with its folders spelled as the library
already spells them (``case_normalised``, PUB-9). The sidecars sit beside it
(``publication_keys``). A key that another performance of the library already
publishes to is refused here, before anything is written, naming both
(``check_paths_free``, PUB-7).

**Renditions** (PUB-1). Always the audio. With an active tracklist, a CUE
sheet, and the chapters to embed. A tracklist with no usable timings still
publishes (SET-8): its rows are in the CUE sheet as skipped, each with its
reason, and the audio gets no chapters. With an image the operator
uploaded, or else the source's thumbnail, a cover (PUB-3). The CUE sheet is
rendered here, whole, so the render job only writes it.

**Tags** (PUB-4, PUB-5) are the performance's values, the library's genre, and
the source item, named neutrally (``PublicationTags``).

**The performer** (PUB-5). Before anything is planned, a performer the
operator has not set is brought up to date (``settle_performer``): the active
tracklist's when it names one, otherwise the source's. So every publish and
republish credits it, and a performance published before that rule existed
takes it up at its next republish; nothing republishes them all at once.

The plan is the job's result: render reads it from there.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import JobContext, SetlistCandidate, load_stored

from ..chapters.planner import PlanError, group_entries, plan_chapters
from ..db.models import Performance, Tracklist
from ..jobs.backend import JobRecord
from ..renditions.cue import CueError, CueHeader, render_cue
from .core import Services, load, write_session
from .errors import PipelineInputMissing, PlanInvalid
from .layout import LayoutFields, case_normalised, check_paths_free, publication_keys, render_key
from .media import cover_image
from .performer import settle_performer

__all__ = ["run_plan"]


def _invalid(detail: str) -> PlanInvalid:
    return PlanInvalid(
        f"The active tracklist cannot be turned into chapters: {detail}",
        hint="Edit the tracklist, or choose another one, then publish again.",
    )


async def run_plan(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The plan job. See the module docstring."""
    ctx.progress(stage="plan", message="Planning the files to publish.")
    async with write_session(services.engine) as db:
        performance = await db.get(Performance, job.performance_id or 0, with_for_update=True)
        if performance is not None:
            await settle_performer(db, performance)
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        loaded = await load(db, job.performance_id)
        performance, recording, library = loaded.performance, loaded.recording, loaded.library
        if recording.duration_ms is None:
            raise PipelineInputMissing(
                "The recording's length is not known yet.",
                hint="Retry the performance's probe job.",
            )
        audio_key = render_key(
            library.path_layout,
            LayoutFields(
                performer=performance.performer,
                title=performance.title,
                date=performance.performed_on,
                source_id=recording.external_id,
            ),
        )
        audio_key = await case_normalised(db, library.id, audio_key)
        keys = publication_keys(audio_key)
        tracklist = await db.scalar(
            select(Tracklist).where(
                Tracklist.performance_id == performance.id, Tracklist.is_active.is_(True)
            )
        )
        renditions = {"audio": audio_key}
        chapters: list[dict[str, Any]] = []
        cue: str | None = None
        tracklist_url: str | None = None
        if tracklist is not None:
            try:
                candidate = load_stored(SetlistCandidate, tracklist.candidate)
                plan = plan_chapters(
                    group_entries(candidate.entries, candidate.times),
                    recording.duration_ms / 1000,
                    allow_empty=True,  # SET-8: no timings is a CUE sheet of skipped rows
                )
            except (PlanError, ValidationError, ValueError) as exc:
                raise _invalid(str(exc).splitlines()[0]) from exc
            tracklist_url = candidate.source_url
            chapters = [{"start": c.start, "end": c.end, "title": c.title} for c in plan.chapters()]
            header = CueHeader(
                performer=performance.performer or "",
                title=performance.title or "",
                source=recording.source,
                source_id=recording.external_id,
                tracklist_url=tracklist_url or "",
                genre=library.genre,
            )
            try:
                cue = render_cue(plan, header, PurePosixPath(audio_key).name)
            except CueError as exc:
                raise _invalid(str(exc)) from exc
            renditions["cue"] = keys["cue"]
        if cover_image(services.work_dir, services.data_dir, performance, recording) is not None:
            renditions["cover"] = keys["cover"]
        await check_paths_free(db, library.id, performance.id, renditions.values())
        tags = {
            "source": recording.source,
            "source_id": recording.external_id,
            "performer": performance.performer,
            "title": performance.title,
            "date": performance.performed_on.isoformat() if performance.performed_on else None,
            "genre": library.genre,
            "tracklist_url": tracklist_url,
        }
    ctx.progress(1.0, stage="plan", message="Planned the files to publish.")
    return {
        "keys": renditions,
        "duration_ms": recording.duration_ms,
        "chapters": chapters,
        "cue": cue,
        "tags": tags,
    }

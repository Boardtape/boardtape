# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The performance routes: the Archive list, a performance's page, and its edits.

The list and the page only read (ARC-1, ARC-3, ARC-5). From the page the
operator edits the performance's title, performer and date (PUB-5) and
replaces its artwork (PUB-3), each of which queues a republish (ARC-4,
PIPE-4; work package 5.8). The pipeline (``boardtape.pipeline``) writes the
rest. Republishing on demand and checking, with their repairs, are in
``api.v1.reconcile`` (work package 6.5); deleting comes with 6.6.

- ``GET /api/v1/performances``: the Archive's list, newest added first, paged
  (``limit``, ``cursor``). ``sort=performed`` lists it by the date performed
  instead, newest first, with the performances whose date is not known after
  every dated one, newest added first. ``q`` searches title and performer, ignoring letter
  case; ``state`` (repeatable) and ``library_id`` filter (ARC-1). A
  performance in the trash (*deleted*) is listed only when ``state`` asks for
  it, so the list holds what is in the libraries. Each item has its title,
  performer, date, duration, state (PIPE-1) and library, and for a
  performance that needs attention, the step that failed or was cancelled,
  which of the two, and its job.
- ``GET /api/v1/performances/{performance_id}``: one performance, with what
  its page shows (ARC-3): its metadata; its recordings, each with its source
  and source identifier; its tracklists (SET-1); the chapter plan the active
  tracklist gives the recording; its publication, each file with its path in
  the library, its reconciliation status and when it was last checked, and
  each player's latest result; the latest job of each kind (ACT-7); and its
  problems (ARC-5).

**Problems (ARC-5).** Five, each its own ``code``, so the page can name it and
give its own next step: ``files_missing``, ``files_changed`` and
``path_conflict`` (what the last reconciliation found, REC-1),
``storage_unreachable`` (the last health check of the library's storage
instance failed, CFG-5; every check of the library or of one of its
performances runs it first, ``pipeline.reconcile``) and
``notification_failed`` (the latest result of a player that still exists failed,
PLY-2). Each says when it was observed (``observed_at``): when the files were
last checked, when the health check ran, when the player was last tried. Like
every stored value, the set may grow (ADR-0007): a reader shows a code it does
not know as it is.

**The source audio** (``source_audio``, REC-6): whether the working copy is
still there, which a republish renders from, and if not, whether the source
item is known, so that the recording can be downloaded again. ``refused`` says
that the latest probe or render found it gone, or no longer the file that was
downloaded (PUB-11), so that **Download again** is offered even while its file
is there, and before the performance was ever published (#461).

**The chapter plan** is what ``boardtape.chapters.planner`` makes of the active
tracklist's rows and times against the recording's duration, with the
planner's defaults: the chapters, and the rows it skipped with the reason.
When there is no plan, ``available`` is false and ``reason`` says why.

**The edits** (work package 5.8):

- ``PATCH /api/v1/performances/{performance_id}``: the title, the performer
  and the date that tags, the CUE sheet and paths use (PUB-5). A field left
  out is kept. ``null``, or text that is empty once cleaned, clears it: it
  takes the source's value again in the same save, from the metadata stored
  on the performance's first recording, and stays empty only if the source
  gave none. A cleared performer takes the active tracklist's performer
  first, when it names one (``boardtape.pipeline.performer``). An edit that would put
  the performance's files at a path another performance of the library
  publishes to is refused before anything is stored, naming both
  (``409 publish.path_taken``, PUB-7).
- ``GET .../artwork``: the cover as it will be published, a square JPEG made
  from the uploaded artwork or else the source's thumbnail; ``404`` when there
  is neither. ``artwork.version`` on the page changes whenever it does.
- ``PUT .../artwork``: replace the artwork with an uploaded image
  (``multipart/form-data``, the field ``image``): JPEG, PNG, WebP or GIF, of
  at most ``ARTWORK_MAX_BYTES``, 10 MiB (PUB-3). Larger is ``413``, before it
  is read when the request says its length: the route has its own body limit,
  ``ARTWORK_BODY_LIMIT_BYTES`` (``api.app``), and every other route keeps the
  global 1 MiB (SEC-4). An image that cannot be read as one is ``422
  artwork.unreadable``. The image is kept as it was uploaded, in the data
  directory (``pipeline.files``), and the render makes the cover from it as it
  does from the thumbnail.
- ``DELETE .../artwork``: go back to the source's thumbnail; the uploaded
  image is removed.

Each answers with whether anything changed, and the job that will publish the
change, through ``request_republish``, called once the change is committed
(PIPE-4). The same values, or the same image, again change nothing and queue
nothing. A performance in the trash is not edited (``409
performance.deleted``). No transaction is held while an image is decoded.

**Authorization.** The list is instance-wide in Phase 1 (``PERFORMANCES_LIST``),
like the job list; one performance is read on its library
(``PERFORMANCES_READ``, ``performance_resource``), and edited there
(``PERFORMANCES_EDIT``, audited). A missing performance is ``404
http.not_found``.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import asyncio
import datetime as dt
import enum
import pathlib
from collections.abc import Iterable, Sequence
from typing import Annotated, Any, Final, Literal, Self, cast

from fastapi import APIRouter, Depends, File, Path, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from boardtape_sdk import SetlistCandidate, SourceMetadata, clean_text, load_stored

from ...auth import audit
from ...auth.authorize import (
    PERFORMANCES_EDIT,
    PERFORMANCES_LIST,
    PERFORMANCES_READ,
    Actor,
    InLibrary,
)
from ...chapters.planner import CueTrack, PlanError, group_entries, plan_chapters
from ...db.models import (
    Delivery,
    DeliveryStatus,
    FileStatus,
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PluginInstance,
    Publication,
    PublicationFile,
    Recording,
    Tracklist,
)
from ...media.probe import printable
from ...pipeline.core import STEPS
from ...pipeline.errors import UnsafeMediaPath
from ...pipeline.files import remove_artwork, sha256_bytes, store_artwork
from ...pipeline.ingest import source_fields
from ...pipeline.layout import (
    LayoutFields,
    PathTaken,
    case_normalised,
    check_paths_free,
    publication_keys,
    render_key,
)
from ...pipeline.media import read_cover, thumbnail_of, uploaded_artwork
from ...pipeline.performer import credited_performer
from ...pipeline.reconcile import source_audio
from ...pipeline.runner import Pipeline
from ...pipeline.tracklists import stored_timed_rows
from ...pipeline.working_copy import kept_copy
from ...renditions.artwork import ArtworkError, normalize_artwork
from ..deps import DbSession, require
from ..errors import Conflict, FieldError, NotFound, RequestTooLarge, ValidationFailed
from ..paging import Page, PageQuery, Sort, keyset_query, next_cursor
from .events import JobSummary
from .ingest import PipelineDep

__all__ = [
    "ARTWORK_BODY_LIMIT_BYTES",
    "ARTWORK_MAX_BYTES",
    "ARTWORK_PATH",
    "ArtworkOut",
    "AttentionStep",
    "ChapterPlan",
    "DeliveryOut",
    "JobRef",
    "LibraryRef",
    "PerformanceChanged",
    "PerformanceDetail",
    "PerformanceEdit",
    "PerformanceSummary",
    "PlannedChapter",
    "Problem",
    "ProblemCode",
    "PublicationFileOut",
    "PublicationOut",
    "RecordingOut",
    "SkippedRow",
    "SourceAudioOut",
    "TracklistOut",
    "performance_resource",
    "router",
]

router = APIRouter(prefix="/performances", tags=["performances"])

PerformanceId = Annotated[int, Path(description="The performance's id.")]

#: The longest search the list accepts.
MAX_QUERY_LENGTH = 200


class PerformanceSort(enum.StrEnum):
    """The orders of the Archive's list (ARC-1). Both are newest first."""

    ADDED = "added"
    PERFORMED = "performed"


#: Each order's keyset sort, ending with a unique column. A cursor made for one
#: is refused by the other. The date performed may be unknown: those come last,
#: newest added first, so their order is stable too.
_SORTS: Final = {
    PerformanceSort.ADDED: (
        Sort(Performance.created_at, descending=True),
        Sort(Performance.id, descending=True),
    ),
    PerformanceSort.PERFORMED: (
        Sort(Performance.performed_on, descending=True, nullable=True),
        Sort(Performance.created_at, descending=True),
        Sort(Performance.id, descending=True),
    ),
}
#: The longest title or performer an edit accepts, in characters.
MAX_FIELD_CHARS: Final = 500
#: The largest image the artwork upload accepts (PUB-3): 10 MiB.
ARTWORK_MAX_BYTES: Final = 10 * 1024 * 1024
#: The upload route's own body limit (SEC-4): the image, and room for the
#: multipart framing around it. A larger body is ``413`` before it is read.
ARTWORK_BODY_LIMIT_BYTES: Final = ARTWORK_MAX_BYTES + 64 * 1024
#: The artwork routes' path below ``root_path``, as ``BodyLimit``'s ``larger`` names it.
ARTWORK_PATH: Final = "/api/v1/performances/{performance_id}/artwork"


class ProblemCode:
    """``Problem.code``: the five named states of ARC-5."""

    FILES_MISSING = "files_missing"
    FILES_CHANGED = "files_changed"
    PATH_CONFLICT = "path_conflict"
    STORAGE_UNREACHABLE = "storage_unreachable"
    NOTIFICATION_FAILED = "notification_failed"


#: The publication file statuses that are a problem, and the problem each is.
_FILE_PROBLEMS = {
    FileStatus.MISSING: ProblemCode.FILES_MISSING,
    FileStatus.CHANGED: ProblemCode.FILES_CHANGED,
    FileStatus.CONFLICTING: ProblemCode.PATH_CONFLICT,
}

#: The order the page lists problems in.
_PROBLEM_ORDER = (
    ProblemCode.FILES_MISSING,
    ProblemCode.FILES_CHANGED,
    ProblemCode.PATH_CONFLICT,
    ProblemCode.STORAGE_UNREACHABLE,
    ProblemCode.NOTIFICATION_FAILED,
)

#: ``PluginHealth.status`` of a failed health check.
_HEALTH_FAIL = "fail"


# ------------------------------------------------------------------ the models


class LibraryRef(BaseModel):
    """The library a performance is in."""

    id: int
    name: str


#: How the step that holds a performance ended.
AttentionStatus = Literal["failed", "cancelled"]


class AttentionStep(BaseModel):
    """The step that failed or was cancelled, for a performance that needs attention (PIPE-1)."""

    job_id: int = Field(description="The step's job: its page in Activity says why.")
    kind: str = Field(description="The job's kind: the pipeline step that failed or was cancelled.")
    status: AttentionStatus = Field(
        description="Whether the step failed or was cancelled: its job's status."
    )


class PerformanceSummary(BaseModel):
    """A performance as the Archive lists it (ARC-1)."""

    id: int
    title: str | None
    performer: str | None
    performed_on: dt.date | None = Field(description="The date it was performed.")
    duration_ms: int | None = Field(description="The recording's length; null until known.")
    state: str = Field(
        description="queued, downloading, processing, published, needs_attention or deleted."
    )
    library: LibraryRef
    attention: AttentionStep | None = Field(
        description=(
            "For a performance that needs attention, the step that failed or was cancelled; "
            "else null."
        )
    )
    created_at: dt.datetime = Field(description="When it was added.")
    updated_at: dt.datetime


class RecordingOut(BaseModel):
    """A recording of the performance, and the source item it came from (ARC-3)."""

    id: int
    origin: str = Field(description="download or import.")
    source: str = Field(description="The source plugin, such as youtube.")
    source_kind: str
    external_id: str = Field(description="The source's identifier for the item.")
    source_url: str | None
    import_path: str | None
    duration_ms: int | None
    created_at: dt.datetime


class TracklistOut(BaseModel):
    """One of the performance's tracklists (SET-1)."""

    id: int
    provider: str
    provider_ref: str | None
    origin: str = Field(description="import, edit, source_chapters or source_description.")
    is_active: bool
    row_count: int
    timed_rows: int = Field(description="How many of its rows have a time.")
    timed: bool = Field(description="Whether any of its rows has a time.")
    recording_id: int | None
    edited_from_id: int | None = Field(description="The tracklist this one is an edit of.")
    created_at: dt.datetime = Field(description="When it was imported.")

    @classmethod
    def of(cls, tracklist: Tracklist) -> Self:
        return cls(
            id=tracklist.id,
            provider=tracklist.provider,
            provider_ref=tracklist.provider_ref,
            origin=tracklist.origin,
            is_active=tracklist.is_active,
            row_count=tracklist.row_count,
            timed_rows=stored_timed_rows(tracklist.candidate),
            timed=tracklist.timed,
            recording_id=tracklist.recording_id,
            edited_from_id=tracklist.edited_from_id,
            created_at=tracklist.created_at,
        )


class PlannedChapter(BaseModel):
    number: int
    performer: str
    title: str
    start_ms: int


class SkippedRow(BaseModel):
    """A tracklist row the plan leaves out, and why."""

    display: str
    reason: str


class ChapterPlan(BaseModel):
    """The chapters the active tracklist gives the recording (ARC-3)."""

    available: bool
    reason: str | None = Field(description="Why there is no plan; null when there is one.")
    tracklist_id: int | None
    duration_ms: int | None
    chapters: list[PlannedChapter]
    skipped: list[SkippedRow]


class PublicationFileOut(BaseModel):
    """One published file (ARC-3)."""

    id: int
    rendition: str = Field(description="Which rendition: the audio, the CUE sidecar, the cover.")
    key: str = Field(description="Its path relative to the library.")
    size: int
    status: str = Field(
        description="What the last check found: unchecked, unchanged, missing, changed, "
        "conflicting or trashed."
    )
    checked_at: dt.datetime | None


class DeliveryOut(BaseModel):
    """A player's latest result for the publication (PLY-2)."""

    player_instance_id: int | None = Field(
        description="Null once the player instance is deleted: its deliveries are kept, "
        "under its name (CFG-12)."
    )
    player_name: str
    event: str
    status: str = Field(description="pending, delivered or failed.")
    detail: str | None
    retryable: bool | None
    created_at: dt.datetime
    attempted_at: dt.datetime | None


class PublicationOut(BaseModel):
    published_at: dt.datetime | None
    checked_at: dt.datetime | None = Field(description="When it was last checked.")
    files: list[PublicationFileOut]
    deliveries: list[DeliveryOut] = Field(description="Each player's latest result.")


class JobRef(BaseModel):
    """The performance's latest job of one kind (ACT-7)."""

    id: int
    kind: str
    status: str
    created_at: dt.datetime
    finished_at: dt.datetime | None


class Problem(BaseModel):
    """Something wrong with the performance's files or their delivery (ARC-5)."""

    code: str = Field(
        description="files_missing, files_changed, path_conflict, storage_unreachable or "
        "notification_failed."
    )
    items: list[str] = Field(description="The files' paths, or the players' names, it concerns.")
    message: str | None = Field(description="What the storage or the player said, if anything.")
    observed_at: dt.datetime | None = Field(
        default=None,
        description="When it was observed: the files' last check, the storage's last health "
        "check, or the player's last attempt.",
    )


class SourceAudioOut(BaseModel):
    """Whether the performance can be published again from its downloaded audio (REC-6)."""

    kept: bool = Field(description="The working copy is there, so a republish can render.")
    downloadable: bool = Field(
        description="The source item is known, so the recording can be downloaded again."
    )
    refused: bool = Field(
        description="The latest probe or render failed because the working copy was gone, "
        "or no longer the file that was downloaded: only a new download makes it usable."
    )


#: Where the cover comes from: an image the operator uploaded, or the source's thumbnail.
ArtworkOrigin = Literal["upload", "source"]

#: Why the source's thumbnail is not on this server, when the source gave one (#451):
#: the recording is not downloaded yet; it was, but its downloaded audio is gone, and
#: the thumbnail kept beside it with it, as after restoring a backup that leaves out
#: the work directory; or the audio is here, but no thumbnail was kept with it.
ThumbnailMissing = Literal["not_downloaded", "gone", "not_kept"]


class ArtworkOut(BaseModel):
    """What the performance's cover is made from (PUB-3)."""

    origin: ArtworkOrigin | None = Field(
        description="upload (the operator's image) or source (the source's thumbnail); "
        "null when there is neither, and the performance has no cover."
    )
    version: str | None = Field(
        description="Changes whenever the image does, so a page can ask for it again; "
        "null when there is no image."
    )
    thumbnail_missing: ThumbnailMissing | None = Field(
        default=None,
        description="When there is no image but the source gave a thumbnail, why it is not "
        "on this server: not_downloaded (the recording is not downloaded yet), gone (the "
        "downloaded audio, kept with the thumbnail, is gone too) or not_kept (the audio is "
        "here, but no thumbnail was kept with it). Null otherwise.",
    )


class PerformanceDetail(PerformanceSummary):
    """A performance as its page shows it (ARC-3, ARC-5)."""

    subscription_id: int | None
    tracklist_chosen: bool
    deleted_at: dt.datetime | None
    artwork: ArtworkOut
    recordings: list[RecordingOut]
    tracklists: list[TracklistOut] = Field(description="The active one first, then newest first.")
    chapter_plan: ChapterPlan
    publication: PublicationOut | None = Field(description="Null until it is published.")
    jobs: list[JobRef] = Field(description="The latest job of each kind, newest first.")
    problems: list[Problem]
    source_audio: SourceAudioOut


class PerformanceEdit(BaseModel):
    """New values for a performance's title, performer and date (PUB-5).

    A field left out is kept. ``null``, or text that is empty once cleaned,
    clears it: it takes the source's value again, and is empty only if the
    source gave none. A cleared performer takes the active tracklist's
    performer first, when it names one (PUB-5).
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=MAX_FIELD_CHARS)
    performer: str | None = Field(default=None, max_length=MAX_FIELD_CHARS)
    performed_on: dt.date | None = Field(default=None, description="The date it was performed.")


class PerformanceChanged(BaseModel):
    """What an edit of a performance did (PUB-3, PUB-5, PIPE-4)."""

    performance_id: int
    changed: bool = Field(description="Whether anything changed; the same values again do not.")
    republish: JobSummary | None = Field(
        description="The job that will publish the change; null when none had to be queued: "
        "nothing changed, the chain is not queued yet, or a cancel holds it."
    )


# ------------------------------------------------------------------ dependencies


async def performance_resource(performance_id: PerformanceId, db: DbSession) -> InLibrary:
    """What a performance's actions are on: its library. ``404`` if there is no such one."""
    library_id = await db.scalar(
        select(Performance.library_id).where(Performance.id == performance_id)
    )
    if library_id is None:
        raise _not_found(performance_id)
    return InLibrary(library_id)


def _not_found(performance_id: int) -> NotFound:
    return NotFound(f"There is no performance {performance_id}.")


def get_work_dir(request: Request) -> pathlib.Path:
    """The work directory the pipeline's jobs read: the pipeline's, else the settings'."""
    pipeline = getattr(request.app.state, "pipeline", None)
    if pipeline is not None:
        return cast(pathlib.Path, pipeline.services.work_dir)
    return cast(pathlib.Path, request.app.state.settings.work_dir)


WorkDir = Annotated[pathlib.Path, Depends(get_work_dir)]


def get_data_dir(request: Request) -> pathlib.Path:
    """The data directory, where an uploaded artwork is kept: the pipeline's, else the settings'."""
    pipeline = getattr(request.app.state, "pipeline", None)
    if pipeline is not None:
        return cast(pathlib.Path, pipeline.services.data_dir)
    return cast(pathlib.Path, request.app.state.settings.data_dir)


DataDir = Annotated[pathlib.Path, Depends(get_data_dir)]


# ------------------------------------------------------------------ helpers


def _duration() -> Any:
    """The performance's recording length, as a correlated subquery."""
    return (
        select(func.max(Recording.duration_ms))
        .where(Recording.performance_id == Performance.id)
        .correlate(Performance)
        .scalar_subquery()
    )


async def _attention(db: AsyncSession, ids: Sequence[int]) -> dict[int, AttentionStep]:
    """For each performance in ``ids``, its latest failed or cancelled step, and its job (PIPE-1).

    Only each pipeline step's latest job counts, so a step retried or queued
    again since is no longer named. A step cancelled while it waited on one
    that had failed or been cancelled does not count either: it is one of the
    steps a cancel takes with it, or could not have run, and the step before
    it is what holds the performance. Of the rest, the latest job.
    """
    if not ids:
        return {}
    before = aliased(Job)
    rows = await db.execute(
        select(
            Job.performance_id,
            Job.kind,
            Job.id,
            Job.status,
            Job.created_at,
            before.status.label("before_status"),
        )
        .outerjoin(before, before.id == Job.depends_on_id)
        .where(Job.performance_id.in_(ids), Job.kind.in_(STEPS))
        .order_by(Job.id)
    )
    latest: dict[tuple[int, str], Any] = {}
    for row in rows:
        if row.performance_id is not None:
            latest[(row.performance_id, row.kind)] = row
    found: dict[int, tuple[Any, AttentionStep]] = {}
    for (performance_id, kind), row in latest.items():
        taken = row.status == JobStatus.CANCELLED and row.before_status in _UNFINISHED
        if row.status not in _UNFINISHED or taken:
            continue
        step = AttentionStep(job_id=row.id, kind=kind, status=cast(AttentionStatus, row.status))
        order = (row.created_at, row.id)
        if performance_id not in found or found[performance_id][0] < order:
            found[performance_id] = (order, step)
    return {performance_id: step for performance_id, (_, step) in found.items()}


#: How a step ended that makes its performance need attention.
_UNFINISHED: Final = (JobStatus.FAILED, JobStatus.CANCELLED)


def _summary_fields(row: Any, attention: dict[int, AttentionStep]) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "performer": row.performer,
        "performed_on": row.performed_on,
        "duration_ms": row.duration_ms,
        "state": row.state,
        "library": LibraryRef(id=row.library_id, name=row.library_name),
        "attention": (
            attention.get(row.id) if row.state == PerformanceState.NEEDS_ATTENTION else None
        ),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _summary_query() -> Any:
    return select(
        Performance.id,
        Performance.title,
        Performance.performer,
        Performance.performed_on,
        Performance.state,
        Performance.library_id,
        Performance.created_at,
        Performance.updated_at,
        Library.name.label("library_name"),
        _duration().label("duration_ms"),
    ).join(Library, Library.id == Performance.library_id)


def _chapter_plan(active: Tracklist | None, recordings: Sequence[Recording]) -> ChapterPlan:
    def unavailable(reason: str, duration_ms: int | None = None) -> ChapterPlan:
        return ChapterPlan(
            available=False,
            reason=reason,
            tracklist_id=active.id if active else None,
            duration_ms=duration_ms,
            chapters=[],
            skipped=[],
        )

    if active is None:
        return unavailable("No tracklist is active.")
    recording = next((r for r in recordings if r.id == active.recording_id), None)
    if recording is None or recording.duration_ms is None:
        recording = next((r for r in recordings if r.duration_ms is not None), None)
    if recording is None or recording.duration_ms is None or recording.duration_ms <= 0:
        return unavailable("The recording's length is not known yet.")
    duration_ms = recording.duration_ms
    try:
        candidate = SetlistCandidate.model_validate(active.candidate)
    except ValidationError:
        return unavailable("The active tracklist could not be read.", duration_ms)
    try:
        plan = plan_chapters(group_entries(candidate.entries, candidate.times), duration_ms / 1000)
    except PlanError as error:
        return unavailable(f"The active tracklist gives no chapters: {error}.", duration_ms)
    chapters: list[PlannedChapter] = []
    skipped: list[SkippedRow] = []
    for entry in plan.entries:
        if isinstance(entry, CueTrack):
            chapters.append(
                PlannedChapter(
                    number=entry.number,
                    performer=entry.performer,
                    title=entry.title,
                    start_ms=round(entry.start * 1000),
                )
            )
        else:
            skipped.append(SkippedRow(display=entry.display, reason=entry.reason))
    return ChapterPlan(
        available=True,
        reason=None,
        tracklist_id=active.id,
        duration_ms=duration_ms,
        chapters=chapters,
        skipped=skipped,
    )


async def _publication(
    db: AsyncSession, performance_id: int
) -> tuple[PublicationOut | None, list[Problem]]:
    publication = await db.scalar(
        select(Publication).where(Publication.performance_id == performance_id)
    )
    if publication is None:
        return None, []
    files = list(
        await db.scalars(
            select(PublicationFile)
            .where(PublicationFile.publication_id == publication.id)
            .order_by(PublicationFile.key, PublicationFile.id)
        )
    )
    rows = await db.execute(
        select(Delivery, PluginInstance.name)
        .outerjoin(PluginInstance, PluginInstance.id == Delivery.player_instance_id)
        .where(Delivery.publication_id == publication.id)
        .order_by(Delivery.created_at.desc(), Delivery.id.desc())
    )
    # A deleted player's deliveries are kept under its name (CFG-12).
    latest: dict[int | str, DeliveryOut] = {}
    for delivery, live_name in rows:
        player = delivery.player_instance_id
        player_name = live_name if player is not None else delivery.player_name
        key = player if player is not None else f"deleted:{player_name}"
        if key in latest or player_name is None:
            continue
        latest[key] = DeliveryOut(
            player_instance_id=player,
            player_name=player_name,
            event=delivery.event,
            status=delivery.status,
            detail=delivery.detail,
            retryable=delivery.retryable,
            created_at=delivery.created_at,
            attempted_at=delivery.attempted_at,
        )
    deliveries = sorted(
        latest.values(),
        key=lambda d: (d.player_name, d.player_instance_id is None, d.player_instance_id or 0),
    )

    problems: list[Problem] = []
    for status, code in _FILE_PROBLEMS.items():
        found = [f for f in files if f.status == status]
        if found:
            problems.append(
                Problem(
                    code=code,
                    items=[f.key for f in found],
                    message=None,
                    observed_at=_latest(f.checked_at for f in found),
                )
            )
    # A deleted player's failure is kept, but there is nothing left to put right.
    failed = [
        d
        for d in deliveries
        if d.status == DeliveryStatus.FAILED and d.player_instance_id is not None
    ]
    if failed:
        details = [d.detail for d in failed if d.detail]
        problems.append(
            Problem(
                code=ProblemCode.NOTIFICATION_FAILED,
                items=[d.player_name for d in failed],
                message=details[0] if len(details) == 1 else None,
                observed_at=_latest(d.attempted_at or d.created_at for d in failed),
            )
        )
    out = PublicationOut(
        published_at=publication.published_at,
        checked_at=publication.checked_at,
        files=[
            PublicationFileOut(
                id=f.id,
                rendition=f.rendition,
                key=f.key,
                size=f.size,
                status=f.status,
                checked_at=f.checked_at,
            )
            for f in files
        ],
        deliveries=deliveries,
    )
    return out, problems


def _latest(times: Iterable[dt.datetime | None]) -> dt.datetime | None:
    known = [t for t in times if t is not None]
    return max(known) if known else None


def _artwork_out(
    work_dir: pathlib.Path,
    data_dir: pathlib.Path,
    performance: Performance,
    recording: Recording | None,
) -> ArtworkOut:
    """What the cover is made from, as ``cover_image`` chooses it, and its version."""
    if uploaded_artwork(data_dir, performance) is not None:
        return ArtworkOut(origin="upload", version=_upload_version(performance))
    thumbnail = thumbnail_of(work_dir, recording.id) if recording is not None else None
    try:
        st = thumbnail.stat() if thumbnail is not None else None
    except OSError:
        st = None
    if st is None:
        return ArtworkOut(
            origin=None, version=None, thumbnail_missing=_thumbnail_missing(work_dir, recording)
        )
    return ArtworkOut(origin="source", version=f"source-{st.st_mtime_ns:x}-{st.st_size:x}")


def _thumbnail_missing(
    work_dir: pathlib.Path, recording: Recording | None
) -> ThumbnailMissing | None:
    """Why the source's thumbnail is not here, when the source gave one (#451)."""
    if recording is None:
        return None
    thumbnails = (recording.metadata_ or {}).get("thumbnails")
    if not isinstance(thumbnails, list) or not thumbnails:
        return None  # the source gave none
    if recording.working_copy is None:
        return "not_downloaded"
    try:
        kept = kept_copy(work_dir, recording, verify=False)
    except UnsafeMediaPath:
        kept = None
    return "not_kept" if kept is not None else "gone"


def _upload_version(performance: Performance) -> str:
    return "upload-" + (performance.artwork_hash or "").removeprefix("sha256:")[:16]


async def _storage_problem(db: AsyncSession, library_id: int) -> Problem | None:
    """``storage_unreachable`` when the library's storage instance last failed its check."""
    row = (
        await db.execute(
            select(
                PluginInstance.name, PluginInstance.last_health, PluginInstance.health_checked_at
            )
            .join(Library, Library.storage_instance_id == PluginInstance.id)
            .where(Library.id == library_id)
        )
    ).first()
    if row is None or not isinstance(row.last_health, dict):
        return None
    if row.last_health.get("status") != _HEALTH_FAIL:
        return None
    message = row.last_health.get("message")
    return Problem(
        code=ProblemCode.STORAGE_UNREACHABLE,
        items=[row.name],
        message=message if isinstance(message, str) else None,
        observed_at=row.health_checked_at,
    )


# ------------------------------------------------------------------ the routes


@router.get("", operation_id="performances_list", dependencies=[require(PERFORMANCES_LIST)])
async def list_performances(
    db: DbSession,
    page: PageQuery,
    q: Annotated[
        str | None,
        Query(
            max_length=MAX_QUERY_LENGTH,
            description="Only performances whose title or performer contains this, "
            "ignoring letter case.",
        ),
    ] = None,
    state: Annotated[
        list[PerformanceState] | None,
        Query(
            description="Only performances in these states. Repeat it for more than one. "
            "Left out: every state but deleted."
        ),
    ] = None,
    library_id: Annotated[
        int | None, Query(description="Only this library's performances.")
    ] = None,
    sort: Annotated[
        PerformanceSort,
        Query(
            description="`added` (the default): newest added first. `performed`: by the date "
            "performed, newest first, then those whose date is not known, newest added first. "
            "A cursor works only with the sort it was made for."
        ),
    ] = PerformanceSort.ADDED,
) -> Page[PerformanceSummary]:
    """Performances, newest added first, or by the date performed (ARC-1)."""
    statement = _summary_query()
    if state:
        statement = statement.where(Performance.state.in_([str(s) for s in state]))
    else:
        statement = statement.where(Performance.state != PerformanceState.DELETED)
    if library_id is not None:
        statement = statement.where(Performance.library_id == library_id)
    search = (q or "").strip()
    if search:
        statement = statement.where(
            or_(
                Performance.title.icontains(search, autoescape=True),
                Performance.performer.icontains(search, autoescape=True),
            )
        )
    order = _SORTS[sort]
    rows = list(await db.execute(keyset_query(statement, order, page)))
    cursor = next_cursor(rows, order, page)
    rows = rows[: page.limit]
    attention = await _attention(
        db, [r.id for r in rows if r.state == PerformanceState.NEEDS_ATTENTION]
    )
    return Page(
        items=[PerformanceSummary(**_summary_fields(r, attention)) for r in rows],
        next_cursor=cursor,
    )


@router.get(
    "/{performance_id}",
    operation_id="performances_get",
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
)
async def get_performance(
    performance_id: PerformanceId, db: DbSession, work_dir: WorkDir, data_dir: DataDir
) -> PerformanceDetail:
    """One performance, with what its page shows (ARC-3, ARC-5)."""
    row = (await db.execute(_summary_query().where(Performance.id == performance_id))).first()
    performance = await db.get(Performance, performance_id)
    if row is None or performance is None:
        raise _not_found(performance_id)
    attention = await _attention(db, [performance_id])

    recordings = list(
        await db.scalars(
            select(Recording)
            .where(Recording.performance_id == performance_id)
            .order_by(Recording.created_at, Recording.id)
        )
    )
    tracklists = list(
        await db.scalars(
            select(Tracklist)
            .where(Tracklist.performance_id == performance_id)
            .order_by(Tracklist.is_active.desc(), Tracklist.created_at.desc(), Tracklist.id.desc())
        )
    )
    active = next((t for t in tracklists if t.is_active), None)

    job_rows = await db.scalars(
        select(Job)
        .where(Job.performance_id == performance_id)
        .order_by(Job.created_at.desc(), Job.id.desc())
    )
    latest_jobs: dict[str, JobRef] = {}
    for job in job_rows:
        latest_jobs.setdefault(
            job.kind,
            JobRef(
                id=job.id,
                kind=job.kind,
                status=job.status,
                created_at=job.created_at,
                finished_at=job.finished_at,
            ),
        )

    publication, problems = await _publication(db, performance_id)
    storage = await _storage_problem(db, performance.library_id)
    if storage is not None:
        problems.append(storage)
    problems.sort(key=lambda p: _PROBLEM_ORDER.index(p.code))
    audio = await source_audio(db, work_dir, performance_id)

    return PerformanceDetail(
        **_summary_fields(row, attention),
        subscription_id=performance.subscription_id,
        tracklist_chosen=performance.tracklist_chosen,
        deleted_at=performance.deleted_at,
        artwork=await asyncio.to_thread(
            _artwork_out,
            work_dir,
            data_dir,
            performance,
            recordings[0] if recordings else None,
        ),
        recordings=[
            RecordingOut(
                id=r.id,
                origin=r.origin,
                source=r.source,
                source_kind=r.source_kind,
                external_id=r.external_id,
                source_url=r.source_url,
                import_path=r.import_path,
                duration_ms=r.duration_ms,
                created_at=r.created_at,
            )
            for r in recordings
        ],
        tracklists=[TracklistOut.of(t) for t in tracklists],
        chapter_plan=_chapter_plan(active, recordings),
        publication=publication,
        jobs=list(latest_jobs.values()),
        problems=problems,
        source_audio=SourceAudioOut(
            kept=audio.kept, downloadable=audio.downloadable, refused=audio.refused
        ),
    )


# ------------------------------------------------------------------ the edits (5.8)


def _deleted(performance_id: int) -> Conflict:
    return Conflict(
        f"Performance {performance_id} is in the trash, so it cannot be edited.",
        code="performance.deleted",
        hint="Restore it from the trash first.",
    )


async def _locked(db: AsyncSession, performance_id: int) -> Performance:
    """The performance, its row locked until the transaction ends; refused if it is deleted."""
    performance = await db.get(
        Performance, performance_id, with_for_update=True, populate_existing=True
    )
    if performance is None:
        raise _not_found(performance_id)
    if performance.deleted_at is not None or performance.state == PerformanceState.DELETED:
        raise _deleted(performance_id)
    return performance


async def _source_fields(db: AsyncSession, performance_id: int) -> dict[str, Any]:
    """The title, performer and date that the first recording's stored metadata gives."""
    stored = await db.scalar(
        select(Recording.metadata_)
        .where(Recording.performance_id == performance_id)
        .order_by(Recording.id)
        .limit(1)
    )
    try:
        metadata = load_stored(SourceMetadata, stored) if stored is not None else None
    except ValidationError:
        metadata = None  # unreadable: as if the source gave nothing
    return source_fields(metadata)


def _cleaned(value: str | None) -> str | None:
    return clean_text(value) or None if value is not None else None


async def _check_paths(db: AsyncSession, performance: Performance) -> None:
    """Refuse, before anything is stored, values that would publish to another's path (PUB-7)."""
    recording = await db.scalar(
        select(Recording).where(Recording.performance_id == performance.id).order_by(Recording.id)
    )
    library = await db.get(Library, performance.library_id)
    if recording is None or library is None:
        return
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
    try:
        await check_paths_free(db, library.id, performance.id, publication_keys(audio_key).values())
    except PathTaken as error:
        raise Conflict.from_error(error) from None


async def _republished(
    pipeline: Pipeline, performance_id: int, actor: Actor, changed: bool
) -> PerformanceChanged:
    """Queue the republish of a committed change (PIPE-4), and say what was done."""
    job = await pipeline.republish(performance_id, created_by=actor.user_id) if changed else None
    return PerformanceChanged(
        performance_id=performance_id,
        changed=changed,
        republish=JobSummary.of(job) if job is not None else None,
    )


@router.patch("/{performance_id}", operation_id="performances_edit")
async def edit_performance(
    performance_id: PerformanceId,
    edit: PerformanceEdit,
    actor: Annotated[Actor, require(PERFORMANCES_EDIT, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
) -> PerformanceChanged:
    """Edit the performance's title, performer and date, and republish it (PUB-5, PIPE-4).

    A field that is cleared (``null``, or text that is empty once cleaned)
    takes the source's value again at once, from the metadata stored on the
    performance's first recording; it is empty only if the source has none.
    A cleared performer takes the active tracklist's performer when it names
    one, before the source's. A performer the operator sets is kept whatever
    the tracklists or the source say later; the same text as now is not an
    edit, so saving the form unchanged leaves the performer to the tracklist.
    """
    performance = await _locked(db, performance_id)
    wanted: dict[str, Any] = {}
    if "title" in edit.model_fields_set:
        wanted["title"] = _cleaned(edit.title)
    if "performed_on" in edit.model_fields_set:
        wanted["performed_on"] = edit.performed_on
    if any(value is None for value in wanted.values()):
        from_source = await _source_fields(db, performance_id)
        wanted = {
            name: from_source[name] if value is None else value for name, value in wanted.items()
        }
    edited = performance.performer_edited
    if "performer" in edit.model_fields_set:
        performer = _cleaned(edit.performer)
        if performer is None:  # nobody's again: the active tracklist's, else the source's
            edited = False
            wanted["performer"] = await credited_performer(db, performance)
        elif performer != performance.performer:  # the same text again is not an edit
            edited = True
            wanted["performer"] = performer
    changed = sorted(name for name, value in wanted.items() if getattr(performance, name) != value)
    if not changed:
        if edited != performance.performer_edited:
            performance.performer_edited = edited  # the same performer, no longer the operator's
            await db.commit()
        else:
            await db.rollback()
        return await _republished(pipeline, performance_id, actor, False)
    performance.performer_edited = edited
    for name in changed:
        setattr(performance, name, wanted[name])
    await db.flush()
    await _check_paths(db, performance)
    await audit.record(
        db,
        actor,
        PERFORMANCES_EDIT,
        audit.Target("performance", performance_id, library_id=performance.library_id),
        details={"fields": changed},
    )
    await db.commit()  # the republish queues on connections of its own
    return await _republished(pipeline, performance_id, actor, True)


@router.get(
    "/{performance_id}/artwork",
    operation_id="performances_artwork",
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
    response_class=Response,
    responses={
        200: {
            "content": {"image/jpeg": {}},
            "description": "The cover as it will be published: a square JPEG.",
        }
    },
)
async def get_artwork(
    performance_id: PerformanceId,
    request: Request,
    db: DbSession,
    work_dir: WorkDir,
    data_dir: DataDir,
) -> Response:
    """The cover, made from the uploaded artwork or the source's thumbnail; ``404`` if neither."""
    performance = await db.get(Performance, performance_id)
    if performance is None:
        raise _not_found(performance_id)
    recording = await db.scalar(
        select(Recording).where(Recording.performance_id == performance_id).order_by(Recording.id)
    )
    gone = NotFound("This performance has no artwork.")
    if recording is None and performance.artwork is None:
        raise gone
    out = await asyncio.to_thread(_artwork_out, work_dir, data_dir, performance, recording)
    if out.version is None:
        raise gone
    etag = f'"{out.version}"'
    headers = {"Cache-Control": "private, no-cache", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    data = await asyncio.to_thread(_cover_bytes, work_dir, data_dir, performance, recording)
    if data is None:
        raise gone
    return Response(content=data, media_type="image/jpeg", headers=headers)


def _cover_bytes(
    work_dir: pathlib.Path,
    data_dir: pathlib.Path,
    performance: Performance,
    recording: Recording | None,
) -> bytes | None:
    """The cover as the render makes it, or None if there is no image to make it from."""
    data, _, _ = read_cover(work_dir, data_dir, performance, recording)
    if data is None:
        return None
    try:
        return normalize_artwork(data).data
    except ArtworkError:
        return None


@router.put("/{performance_id}/artwork", operation_id="performances_replace_artwork")
async def replace_artwork(
    performance_id: PerformanceId,
    image: Annotated[
        UploadFile,
        File(description="The image: JPEG, PNG, WebP or GIF, of at most 10 MiB."),
    ],
    actor: Annotated[Actor, require(PERFORMANCES_EDIT, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
    data_dir: DataDir,
) -> PerformanceChanged:
    """Replace the performance's artwork with an uploaded image, and republish it (PUB-3)."""
    await db.commit()  # hold no transaction, and on SQLite no lock, while the image is read
    data = await image.read(ARTWORK_MAX_BYTES + 1)
    if len(data) > ARTWORK_MAX_BYTES:
        raise RequestTooLarge(
            "The image is larger than 10 MiB.",
            hint="Upload a smaller image: the cover is at most 1500 pixels square.",
        )
    try:
        if not data:
            raise ArtworkError("the file is empty")
        await asyncio.to_thread(normalize_artwork, data)
    except ArtworkError as error:
        raise ValidationFailed(
            "The file cannot be used as artwork: it is not a JPEG, PNG, WebP or GIF image "
            "that Boardtape can read.",
            code="artwork.unreadable",
            hint="Upload the image as a JPEG or PNG file.",
            fields=[
                FieldError(
                    location="body",
                    field="image",
                    message=printable(str(error))[:200],
                    code="artwork.unreadable",
                )
            ],
        ) from None
    digest = sha256_bytes(data)
    performance = await _locked(db, performance_id)
    if performance.artwork_hash == digest and uploaded_artwork(data_dir, performance):
        await db.rollback()
        return await _republished(pipeline, performance_id, actor, False)
    # The row stays locked while the file is stored, so no other upload comes between.
    stored = await asyncio.to_thread(store_artwork, data_dir, performance_id, data, digest)
    performance.artwork, performance.artwork_hash = stored, digest
    await audit.record(
        db,
        actor,
        PERFORMANCES_EDIT,
        audit.Target("performance", performance_id, library_id=performance.library_id),
        details={"artwork": "replaced", "size": len(data)},
    )
    await db.commit()
    return await _republished(pipeline, performance_id, actor, True)


@router.delete("/{performance_id}/artwork", operation_id="performances_remove_artwork")
async def remove_uploaded_artwork(
    performance_id: PerformanceId,
    actor: Annotated[Actor, require(PERFORMANCES_EDIT, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
    data_dir: DataDir,
) -> PerformanceChanged:
    """Remove the uploaded artwork: the cover comes from the source's thumbnail again (PUB-3)."""
    performance = await _locked(db, performance_id)
    if performance.artwork is None:
        await db.rollback()
        return await _republished(pipeline, performance_id, actor, False)
    performance.artwork, performance.artwork_hash = None, None
    await asyncio.to_thread(remove_artwork, data_dir, performance_id)
    await audit.record(
        db,
        actor,
        PERFORMANCES_EDIT,
        audit.Target("performance", performance_id, library_id=performance.library_id),
        details={"artwork": "removed"},
    )
    await db.commit()
    return await _republished(pipeline, performance_id, actor, True)

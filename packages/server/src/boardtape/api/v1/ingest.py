# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ingest routes: from a pasted URL to recordings queued in a library (work package 4.7).

Adding a URL takes three steps, and nothing is queued for the library until
the last (ING-1):

- ``POST /api/v1/ingest/recognise``: which source claims the URL, offline and
  at once (``claims``, ING-2): the source instance, whether it is a single
  item, a playlist or a channel, and its canonical form. A URL no source
  claims is not an error: the answer has no ``recognised`` and lists the
  installed sources and what each accepts.
- ``POST /api/v1/libraries/{library_id}/ingest/previews``: recognise the URL
  again and queue its preview job (``ingest.preview``,
  ``boardtape.pipeline.preview``), which asks the source about it. The
  answer is ``202`` with the preview as it stands; asking again while that
  job is queued or running returns the same job. The job is visible in
  Activity, can be cancelled with ``POST /api/v1/jobs/{job_id}/cancel``, and
  its failure is the job's error (ING-3).
- ``GET /api/v1/libraries/{library_id}/ingest/previews/{job_id}``: the
  preview. For a single item, its title, uploader, duration, whether it has
  a thumbnail, its live status, and the performance it already is in the
  library, if any (ING-3, PIPE-3). For a playlist or a channel, how many
  items it lists, how many of those are live or upcoming, how many are in the
  library already, and so how many confirming would queue (ING-4).
  ``can_confirm`` says whether it can be confirmed now, and ``reason`` why not.
- ``GET .../previews/{job_id}/thumbnail``: the item's thumbnail, a small JPEG
  that the preview job fetched, so the browser never contacts the source.
- ``POST .../previews/{job_id}/confirm``: add the item, or each item of the
  playlist or channel that is not live or upcoming, to the library
  (``Pipeline.add_item``). The answer is each performance and its jobs.
  Confirming the same preview again, or another preview of the same URL,
  returns the same performances and jobs and queues nothing (ING-12, API-5,
  PIPE-3). A live or upcoming item is refused with ``409
  ingest.live_or_upcoming`` and is never queued (ING-5).

Subscribing to a playlist or a channel, ING-4's second action, also starts
from its preview: ``.../previews/{job_id}/subscription-estimate`` and
``.../previews/{job_id}/subscribe`` are in ``boardtape.api.v1.subscriptions``
(work package 6.4).

**Transactions.** Each write route ends its transaction before it queues a
job or adds a recording, which take the write lock on connections of their
own (``api.deps``); nothing here waits on a plugin with a transaction open.
``claims`` is synchronous and offline.

**Authorization.** Recognising is instance-wide: it touches no library.
Previewing and confirming are actions on the library (ADR-0003).
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import base64
import binascii
import datetime as dt
import logging
from collections.abc import Iterable, Sequence
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import (
    SourceCapability,
    SourceKind,
    SourceMetadata,
    SourcePlugin,
    SourceRef,
    load_stored,
)

from ...auth.authorize import INGEST_ADD, INGEST_PREVIEW, INGEST_RECOGNISE, Actor
from ...db.models import Job, JobStatus, Library, Performance, PluginInstance, PluginKind, Recording
from ...pipeline.ingest import REFUSED_LIVE_STATUSES, live_refusal
from ...pipeline.preview import PREVIEW, preview_spec
from ...pipeline.runner import Pipeline
from ..deps import DbSession, library_in_path, require
from ..errors import Conflict, FieldError, NotFound, ValidationFailed
from ..job_deps import JobBackendDep
from .events import JobSummary
from .jobs import record_of
from .plugins import PluginInstancesDep

__all__ = [
    "AddedPerformance",
    "IngestAdded",
    "IngestPreview",
    "IngestUrl",
    "InstalledSource",
    "ItemPreview",
    "ListingPreview",
    "PerformanceRef",
    "Recognised",
    "Recognition",
    "SourceInstanceRef",
    "router",
]

log = logging.getLogger(__name__)

router = APIRouter(tags=["ingest"])

LibraryId = Annotated[int, Path(description="The library's id.")]
PreviewId = Annotated[int, Path(description="The preview's id: its job's id.")]

#: The longest URL accepted, in characters.
MAX_URL_LENGTH = 4096
#: How many ids one ``IN`` clause holds when a listing is checked against the library.
_CHUNK = 500

#: What each source capability lets a source accept, in words, for an unsupported URL.
_ACCEPTS = {
    SourceCapability.ITEM: SourceKind.ITEM,
    SourceCapability.PLAYLIST: SourceKind.PLAYLIST,
    SourceCapability.CHANNEL: SourceKind.CHANNEL,
    SourceCapability.FEED: SourceKind.FEED,
}


def get_pipeline(request: Request) -> Pipeline:
    """The app's pipeline (``app.state.pipeline``), which the lifespan makes."""
    value = getattr(request.app.state, "pipeline", None)
    if value is None:
        raise RuntimeError("app.state.pipeline is not set: the lifespan has not started")
    return cast(Pipeline, value)


PipelineDep = Annotated[Pipeline, Depends(get_pipeline)]


# ------------------------------------------------------------------ the models


class IngestUrl(BaseModel):
    """A URL pasted into the Ingest screen."""

    url: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_URL_LENGTH),
        Field(description="The address as pasted; spaces around it are ignored."),
    ]


class SourceInstanceRef(BaseModel):
    """A source plugin instance."""

    id: int
    plugin: str
    name: str


class Recognised(BaseModel):
    """What a source made of a URL (ING-2)."""

    source: SourceInstanceRef = Field(description="The source instance that claimed it.")
    kind: str = Field(
        description="item, playlist, channel or feed. More values may be added within v1."
    )
    id: str = Field(description="The item's, playlist's or channel's id at the source.")
    canonical_url: str | None = Field(description="Its canonical form, as the source writes it.")


class InstalledSource(BaseModel):
    """An installed source plugin: what it accepts, and its instances that can run."""

    plugin: str
    accepts: list[str] = Field(description="The kinds of address it accepts: item, playlist, ...")
    instances: list[SourceInstanceRef]


class Recognition(BaseModel):
    """Which source claims a URL, offline (ING-2)."""

    url: str
    recognised: Recognised | None = Field(description="Null when no source claims the URL.")
    message: str | None = Field(description="Why the URL is not recognised; null when it is.")
    hint: str | None
    sources: list[InstalledSource] = Field(description="Every installed source plugin.")


class PerformanceRef(BaseModel):
    """A performance a preview's item already is in the library (PIPE-3)."""

    id: int
    state: str
    title: str | None


class ItemPreview(BaseModel):
    """A single item, as its source describes it (ING-3)."""

    title: str | None
    uploader: str | None = Field(description="Who published it: the uploader, else the channel.")
    duration_ms: int | None
    upload_date: dt.date | None
    live_status: str = Field(
        description="none, live, upcoming, post_live or unknown. More values may be added."
    )
    thumbnail: bool = Field(description="Whether ``.../thumbnail`` has an image to show.")
    in_library: PerformanceRef | None = Field(
        description="The performance it already is in this library; null when it is not."
    )


class ListingPreview(BaseModel):
    """A playlist or a channel: what confirming it would queue (ING-4)."""

    total: int = Field(description="How many items it lists.")
    live_or_upcoming: int = Field(description="How many are live or upcoming: never queued.")
    in_library: int = Field(description="How many are in this library already.")
    to_queue: int = Field(description="How many confirming would add to the library.")
    truncated: bool = Field(description="Whether it holds more items than a preview lists.")


class IngestPreview(BaseModel):
    """The preview of a URL for one library (ING-3, ING-4).

    ``item`` or ``listing`` is set once the job has succeeded, by ``kind``.
    """

    id: int = Field(description="The preview's id, which is its job's id.")
    library_id: int
    url: str
    kind: str
    source: SourceInstanceRef | None = Field(
        description="The source instance that recognised the URL; null if it was deleted."
    )
    canonical_url: str | None
    job: JobSummary = Field(description="The preview job: its status, progress and error.")
    item: ItemPreview | None
    listing: ListingPreview | None
    can_confirm: bool
    reason: str | None = Field(description="Why it cannot be confirmed now; null when it can.")


class AddedPerformance(BaseModel):
    """A performance in the library for a confirmed preview, and its jobs."""

    performance_id: int
    created: bool = Field(description="False when the item was in the library already.")
    jobs: list[JobSummary] = Field(description="The performance's jobs, oldest first.")


class IngestAdded(BaseModel):
    """What confirming a preview did (ING-12)."""

    library_id: int
    performances: list[AddedPerformance]
    skipped_live_or_upcoming: int = Field(
        description="A listing's items left out because they are live or upcoming (ING-5)."
    )


# ------------------------------------------------------------------ recognising


async def _instance_refs(db: AsyncSession) -> list[PluginInstance]:
    """The enabled source instances, by id."""
    return list(
        (
            await db.scalars(
                select(PluginInstance)
                .where(PluginInstance.kind == PluginKind.SOURCE, PluginInstance.enabled.is_(True))
                .order_by(PluginInstance.id)
            )
        ).all()
    )


def _ref(row: PluginInstance) -> SourceInstanceRef:
    return SourceInstanceRef(id=row.id, plugin=row.plugin, name=row.name)


async def _ready_sources(
    db: AsyncSession, instances: PluginInstancesDep
) -> list[tuple[PluginInstance, SourcePlugin]]:
    """Every enabled source instance that can run, with its live plugin, by id."""
    ready: list[tuple[PluginInstance, SourcePlugin]] = []
    for row in await _instance_refs(db):
        try:
            live = await instances.get(db, row)
        except Exception as exc:  # an instance that cannot run claims nothing
            log.info("source instance %s cannot run: %s", row.id, type(exc).__name__)
            continue
        ready.append((row, cast(SourcePlugin, live)))
    return ready


def _claim(
    url: str, sources: Iterable[tuple[PluginInstance, SourcePlugin]]
) -> tuple[PluginInstance, SourceRef] | None:
    """The first source instance that claims ``url``, and its ref."""
    for row, source in sources:
        try:
            ref = source.claims(url)
        except Exception as exc:  # a plugin that fails here claims nothing
            log.warning("source instance %s failed to read a URL: %s", row.id, type(exc).__name__)
            continue
        if ref is not None:
            return row, ref
    return None


def _installed(
    instances: PluginInstancesDep, ready: Sequence[tuple[PluginInstance, SourcePlugin]]
) -> list[InstalledSource]:
    found = []
    for kind, plugin in instances.plugins():
        if kind != PluginKind.SOURCE:
            continue
        capabilities = plugin.cls.capabilities
        found.append(
            InstalledSource(
                plugin=plugin.name,
                accepts=[label for cap, label in _ACCEPTS.items() if cap in capabilities],
                instances=[_ref(row) for row, _ in ready if row.plugin == plugin.name],
            )
        )
    return found


def _unrecognised(sources: Sequence[InstalledSource]) -> tuple[str, str]:
    """What to say about a URL no source claims: which sources there are, and what they take."""
    message = "No source recognises this address."
    usable = [s for s in sources if s.instances]
    if not sources:
        return message, "No source plugin is installed."
    if not usable:
        names = ", ".join(s.plugin for s in sources)
        return message, f"No source is set up yet. Installed source plugins: {names}."
    described = "; ".join(f"{s.plugin} ({', '.join(s.accepts) or 'nothing'})" for s in usable)
    return message, f"The sources set up accept: {described}. Check the address and try again."


async def _recognise(
    url: str, db: AsyncSession, instances: PluginInstancesDep
) -> tuple[Recognition, tuple[PluginInstance, SourceRef] | None]:
    ready = await _ready_sources(db, instances)
    sources = _installed(instances, ready)
    claimed = _claim(url, ready)
    if claimed is None:
        message, hint = _unrecognised(sources)
        return Recognition(
            url=url, recognised=None, message=message, hint=hint, sources=sources
        ), None
    row, ref = claimed
    recognised = Recognised(source=_ref(row), kind=ref.kind, id=ref.id, canonical_url=ref.url)
    return Recognition(
        url=url, recognised=recognised, message=None, hint=None, sources=sources
    ), claimed


# ------------------------------------------------------------------ previews


async def _library(db: AsyncSession, library_id: int) -> Library:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFound(f"There is no library {library_id}.")
    return library


def _no_preview(job_id: int) -> NotFound:
    return NotFound(
        f"There is no preview {job_id} in this library.",
        hint="It may have been removed after 90 days. Paste the address again.",
    )


async def _preview_job(db: AsyncSession, library_id: int, job_id: int) -> Job:
    job = await db.get(Job, job_id)
    if job is None or job.kind != PREVIEW or job.library_id != library_id:
        raise _no_preview(job_id)
    return job


def _payload_ref(job: Job) -> SourceRef | None:
    try:
        return load_stored(SourceRef, (job.payload or {}).get("ref"))
    except ValidationError:
        return None


async def _in_library(db: AsyncSession, library_id: int, ref: SourceRef) -> PerformanceRef | None:
    row = (
        await db.execute(
            select(Performance.id, Performance.state, Performance.title)
            .join(Recording, Recording.performance_id == Performance.id)
            .where(
                Recording.library_id == library_id,
                Recording.source == ref.source,
                Recording.source_kind == ref.kind,
                Recording.external_id == ref.id,
            )
        )
    ).first()
    return None if row is None else PerformanceRef(id=row.id, state=row.state, title=row.title)


async def _ids_in_library(
    db: AsyncSession, library_id: int, source: str, ids: Sequence[str]
) -> set[str]:
    found: set[str] = set()
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        found.update(
            (
                await db.scalars(
                    select(Recording.external_id).where(
                        Recording.library_id == library_id,
                        Recording.source == source,
                        Recording.source_kind == SourceKind.ITEM,
                        Recording.external_id.in_(chunk),
                    )
                )
            ).all()
        )
    return found


def _listing_items(result: dict[str, Any]) -> list[dict[str, Any]]:
    items = result.get("items")
    if not isinstance(items, list):
        return []
    return [
        item
        for item in cast(list[Any], items)
        if isinstance(item, dict) and isinstance(cast(dict[str, Any], item).get("id"), str)
    ]


def _is_refused(live_status: object) -> bool:
    return live_status in REFUSED_LIVE_STATUSES


def _metadata(result: dict[str, Any]) -> SourceMetadata | None:
    try:
        return load_stored(SourceMetadata, result.get("metadata"))
    except ValidationError:
        return None


_NOT_READY: dict[str, str] = {
    JobStatus.QUEUED: "The preview is still being fetched.",
    JobStatus.RUNNING: "The preview is still being fetched.",
    JobStatus.CANCELLING: "The preview is being cancelled.",
    JobStatus.CANCELLED: "The preview was cancelled.",
    JobStatus.FAILED: "The preview could not be fetched.",
}


async def _preview_out(db: AsyncSession, job: Job) -> IngestPreview:
    payload = job.payload or {}
    ref = _payload_ref(job)
    instance_id = payload.get("source_instance_id")
    instance = await db.get(PluginInstance, instance_id) if isinstance(instance_id, int) else None
    item: ItemPreview | None = None
    listing: ListingPreview | None = None
    reason: str | None = None
    result: dict[str, Any] = job.result or {}
    library_id = cast(int, job.library_id)
    if job.status != JobStatus.SUCCEEDED:
        reason = _NOT_READY.get(job.status, f"The preview's job is {job.status}.")
    elif ref is None:
        reason = "The preview is not readable by this version of Boardtape."
    elif ref.kind == SourceKind.ITEM:
        metadata = _metadata(result)
        if metadata is None:
            reason = "The preview is not readable by this version of Boardtape."
        else:
            existing = await _in_library(db, library_id, ref)
            item = ItemPreview(
                title=metadata.title,
                uploader=metadata.uploader or metadata.channel,
                duration_ms=metadata.duration_ms,
                upload_date=metadata.upload_date,
                live_status=metadata.live_status,
                thumbnail=isinstance(result.get("thumbnail"), str),
                in_library=existing,
            )
            if _is_refused(metadata.live_status):
                reason = live_refusal(metadata.live_status).message
    else:
        items = _listing_items(result)
        live = [i for i in items if _is_refused(i.get("live_status"))]
        ids = [i["id"] for i in items if not _is_refused(i.get("live_status"))]
        present = await _ids_in_library(db, library_id, ref.source, ids)
        listing = ListingPreview(
            total=len(items),
            live_or_upcoming=len(live),
            in_library=len(present),
            to_queue=len(ids) - len(present),
            truncated=bool(result.get("truncated")),
        )
        if not ids:
            reason = "Every item it lists is live or upcoming." if items else "It lists no items."
    if reason is None and instance is None:
        reason = "The source instance that recognised the address was deleted."
    return IngestPreview(
        id=job.id,
        library_id=library_id,
        url=str(payload.get("url", "")),
        kind=ref.kind if ref is not None else "",
        source=_ref(instance) if instance is not None else None,
        canonical_url=ref.url if ref is not None else None,
        job=JobSummary.of(record_of(job)),
        item=item,
        listing=listing,
        can_confirm=reason is None,
        reason=reason,
    )


# ------------------------------------------------------------------ the routes


@router.post(
    "/ingest/recognise",
    operation_id="ingest_recognise",
    dependencies=[require(INGEST_RECOGNISE)],
)
async def recognise(body: IngestUrl, db: DbSession, instances: PluginInstancesDep) -> Recognition:
    """Which source claims a URL, offline and at once (ING-2). Queues nothing."""
    recognition, _ = await _recognise(body.url, db, instances)
    await db.commit()  # nothing was written: end the transaction and its lock
    return recognition


@router.post(
    "/libraries/{library_id}/ingest/previews",
    status_code=202,
    operation_id="ingest_previews_create",
)
async def create_preview(
    library_id: LibraryId,
    body: IngestUrl,
    actor: Annotated[Actor, require(INGEST_PREVIEW, library_in_path)],
    db: DbSession,
    instances: PluginInstancesDep,
    backend: JobBackendDep,
) -> IngestPreview:
    """Queue the preview of a URL for a library: a job that asks its source (ING-3, ING-4).

    Asking again while that job is queued or running returns the same job.
    """
    await _library(db, library_id)
    recognition, claimed = await _recognise(body.url, db, instances)
    if claimed is None:
        raise ValidationFailed(
            recognition.message or "No source recognises this address.",
            code="ingest.unrecognised",
            hint=recognition.hint,
            fields=[
                FieldError(
                    location="body",
                    field="url",
                    message=recognition.message or "No source recognises this address.",
                    code="ingest.unrecognised",
                )
            ],
        )
    row, ref = claimed
    instance_id = row.id
    await db.commit()  # end the transaction before the backend writes on its own connection
    enqueued = await backend.enqueue(
        preview_spec(
            library_id=library_id,
            source_instance_id=instance_id,
            ref=ref,
            url=body.url,
            created_by=actor.user_id,
        )
    )
    return await _preview_out(db, await _preview_job(db, library_id, enqueued.job.id))


@router.get(
    "/libraries/{library_id}/ingest/previews/{job_id}",
    operation_id="ingest_previews_get",
    dependencies=[require(INGEST_PREVIEW, library_in_path)],
)
async def get_preview(library_id: LibraryId, job_id: PreviewId, db: DbSession) -> IngestPreview:
    """A preview: its job, and once that has succeeded, what confirming it would add."""
    return await _preview_out(db, await _preview_job(db, library_id, job_id))


@router.get(
    "/libraries/{library_id}/ingest/previews/{job_id}/thumbnail",
    operation_id="ingest_previews_thumbnail",
    dependencies=[require(INGEST_PREVIEW, library_in_path)],
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}}, "description": "The item's thumbnail, a JPEG."}
    },
)
async def get_preview_thumbnail(
    library_id: LibraryId, job_id: PreviewId, db: DbSession
) -> Response:
    """The item's thumbnail, which the preview job fetched; ``404`` if it has none."""
    job = await _preview_job(db, library_id, job_id)
    encoded = (job.result or {}).get("thumbnail") if job.status == JobStatus.SUCCEEDED else None
    try:
        data = base64.b64decode(encoded, validate=True) if isinstance(encoded, str) else None
    except (binascii.Error, ValueError):
        data = None
    if not data:
        raise NotFound("This preview has no thumbnail.")
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post(
    "/libraries/{library_id}/ingest/previews/{job_id}/confirm",
    operation_id="ingest_previews_confirm",
)
async def confirm_preview(
    library_id: LibraryId,
    job_id: PreviewId,
    actor: Annotated[Actor, require(INGEST_ADD, library_in_path)],
    db: DbSession,
    pipeline: PipelineDep,
) -> IngestAdded:
    """Add a preview's recordings to the library and queue their jobs (ING-12, PIPE-3).

    Idempotent: confirming again returns the same performances and jobs, and
    queues nothing (API-5). A live or upcoming item is refused and never
    queued (ING-5).
    """
    job = await _preview_job(db, library_id, job_id)
    preview = await _preview_out(db, job)
    ref = _payload_ref(job)
    if not preview.can_confirm or ref is None or preview.source is None:
        metadata = _metadata(job.result or {})
        if preview.item is not None and metadata is not None and _is_refused(metadata.live_status):
            raise Conflict.from_error(live_refusal(metadata.live_status))
        raise Conflict(
            preview.reason or "The preview cannot be confirmed.",
            code="ingest.preview_not_ready",
            hint="Wait for the preview, or paste the address again to fetch a new one.",
        )
    source_instance_id = preview.source.id
    result: dict[str, Any] = job.result or {}
    await db.commit()  # add_item writes on connections of its own
    added: list[AddedPerformance] = []
    skipped = 0
    if ref.kind == SourceKind.ITEM:
        refs: list[tuple[SourceRef, SourceMetadata | None]] = [(ref, _metadata(result))]
    else:
        refs = []
        for item in _listing_items(result):
            if _is_refused(item.get("live_status")):
                skipped += 1
                continue
            url = item.get("url")
            refs.append(
                (
                    SourceRef(
                        source=ref.source,
                        kind=SourceKind.ITEM,
                        id=item["id"],
                        url=url if isinstance(url, str) else None,
                    ),
                    None,
                )
            )
    for item_ref, metadata in refs:
        done = await pipeline.add_item(
            library_id=library_id,
            source_instance_id=source_instance_id,
            ref=item_ref,
            metadata=metadata,
            created_by=actor.user_id,
        )
        added.append(
            AddedPerformance(
                performance_id=done.performance_id,
                created=done.created,
                jobs=[JobSummary.of(record) for record in done.jobs],
            )
        )
    return IngestAdded(library_id=library_id, performances=added, skipped_live_or_upcoming=skipped)

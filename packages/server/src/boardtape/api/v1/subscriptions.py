# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The subscription routes (work package 6.4; SUB-1 to SUB-7, ING-4).

Subscribing starts on the Add screen, as adding a playlist's items once does: the
operator pastes the address of a playlist or a channel, and its preview
(``boardtape.api.v1.ingest``) says what it holds. Then:

- ``POST /api/v1/subscriptions/schedule-check``: a schedule, a preset or a
  cron expression in a time zone, checked, with its next three run times
  (SUB-1). Touches nothing.
- ``POST /api/v1/libraries/{library_id}/ingest/previews/{job_id}/subscription-estimate``:
  how many items a subscription with these choices would queue on its first
  run, counted on the preview's listing (SUB-2, SUB-7, ING-4), and its
  schedule's next three run times. The count is a lower bound (``at_least``)
  where the listing was cut off and the backfill choice reaches past it, and
  ``subscribed`` names the library's subscription to the listing if it has
  one already. Queues nothing.
- ``POST /api/v1/libraries/{library_id}/ingest/previews/{job_id}/subscribe``:
  create the subscription and its schedule, and queue its first run, which
  applies the backfill choice (SUB-2). ``409 subscription.exists`` if the
  library already subscribes to that playlist or channel; its message names
  that subscription and its address in the API.

And for the subscriptions that exist, the first section of the Settings screen
(SUB-4, SUB-5):

- ``GET /api/v1/subscriptions``: every subscription, by id, each with its
  schedule, its next run, its last run with that run's outcome and counts,
  the run in progress, and whether it needs attention (its last three runs
  failed). ``GET /api/v1/subscriptions/{id}``: one.
- ``POST .../{id}/pause`` and ``POST .../{id}/resume``: stop and restart its
  schedule. Resuming plans the next run from now. Idempotent.
- ``POST .../{id}/run``: queue a run now (``202``), or find the one queued or
  running; a paused subscription runs too.
- ``DELETE .../{id}``: delete it and its schedule, and cancel its run in
  progress. Its performances are kept.

**Transactions.** A route that queues a run commits before it queues, which
the job backend does on a connection of its own; the source is asked nothing
here, only by the jobs (rule 12).

**Authorization.** The list and the schedule check are instance-wide; the
rest are actions on the subscription's library, and every change is audited.
A missing subscription is ``404 http.not_found``.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import datetime as dt
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import SourceKind

from ...auth import audit
from ...auth.authorize import (
    INGEST_PREVIEW,
    SUBSCRIPTIONS_CHECK_SCHEDULE,
    SUBSCRIPTIONS_CREATE,
    SUBSCRIPTIONS_DELETE,
    SUBSCRIPTIONS_LIST,
    SUBSCRIPTIONS_READ,
    SUBSCRIPTIONS_RUN,
    SUBSCRIPTIONS_UPDATE,
    Actor,
    InLibrary,
)
from ...db.models import Job, JobStatus, PluginInstance, Schedule, Subscription
from ...jobs.scheduler import ScheduleInvalidError, upcoming_runs
from ...pipeline import subscriptions as subs
from ...pipeline.subscriptions import (
    DISCOVER,
    PRESETS,
    Backfill,
    Decision,
    Listed,
    SubscriptionExists,
    TitleFilter,
    plan_run,
)
from ..deps import DbSession, library_in_path, require
from ..errors import Conflict, FieldError, NotFound, ValidationFailed
from ..job_deps import JobBackendDep
from ..paging import Page, PageQuery, Sort, fetch_page
from .events import JobSummary
from .ingest import (
    PreviewId,
    SourceInstanceRef,
    _listing_items,
    _payload_ref,
    _preview_job,
)
from .jobs import record_of

__all__ = [
    "RunCounts",
    "ScheduleChoice",
    "ScheduleOut",
    "SubscriptionChoice",
    "SubscriptionEstimate",
    "SubscriptionOut",
    "SubscriptionRun",
    "TitleFilterIn",
    "router",
    "subscription_resource",
]

router = APIRouter(tags=["subscriptions"])

LibraryId = Annotated[int, Path(description="The library's id.")]
SubscriptionId = Annotated[int, Path(description="The subscription's id.")]

#: How many of a subscription's latest runs are read for its status.
_RECENT_RUNS = 10
#: The most items ``backfill_count`` may ask for: as many as a preview lists.
MAX_BACKFILL = subs.MAX_LISTED
#: The longest title filter, in characters.
MAX_FILTER_LENGTH = 200

Preset = Literal["hourly", "every_6_hours", "daily"]


# ------------------------------------------------------------------ the models


class ScheduleChoice(BaseModel):
    """When a subscription runs: a preset, or a cron expression of five fields (SUB-1)."""

    preset: Preset | None = Field(
        default=None, description="hourly, every_6_hours or daily; null for ``cron``."
    )
    cron: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
        | None
    ) = Field(default=None, description="Minute, hour, day of month, month, day of week.")
    timezone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
    ] = Field(default="UTC", description="The IANA time zone the schedule is read in.")

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.preset is None) == (self.cron is None):
            raise ValueError("give either a preset or a cron expression")
        return self

    @property
    def expression(self) -> str:
        return PRESETS[self.preset] if self.preset is not None else str(self.cron)


class TitleFilterIn(BaseModel):
    """SUB-7's filter on the item title: text looked for anywhere in it, ignoring case."""

    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_FILTER_LENGTH)
    ]
    mode: Literal["include", "exclude"] = Field(
        description="include: only items whose title contains it; exclude: never those."
    )


class TitleFilterOut(BaseModel):
    """A subscription's title filter (SUB-7)."""

    text: str
    mode: str = Field(description="include or exclude. More values may be added within v1.")


class SubscriptionChoice(BaseModel):
    """What the operator chooses when subscribing (SUB-1, SUB-2, SUB-7)."""

    schedule: ScheduleChoice
    backfill: Literal["new", "recent", "all"] = Field(
        default="new",
        description="How far back the first run goes: new items only, the most recent "
        "``backfill_count``, or everything.",
    )
    backfill_count: Annotated[int, Field(ge=1, le=MAX_BACKFILL)] | None = Field(
        default=None, description="For ``recent``: how many of the most recent items."
    )
    title_filter: TitleFilterIn | None = None

    @model_validator(mode="after")
    def _count(self) -> Self:
        if self.backfill == Backfill.RECENT and self.backfill_count is None:
            raise ValueError("say how many recent items to go back: backfill_count")
        if self.backfill != Backfill.RECENT and self.backfill_count is not None:
            raise ValueError("backfill_count is only for backfill 'recent'")
        return self

    def title_filter_value(self) -> TitleFilter | None:
        f = self.title_filter
        return TitleFilter(f.text, f.mode) if f is not None else None


class ScheduleOut(BaseModel):
    """A schedule, and its next three run times (SUB-1)."""

    preset: str | None = Field(description="The preset it is, or null for a cron expression.")
    cron: str
    timezone: str
    upcoming: list[dt.datetime] = Field(description="The next three run times, in UTC.")


class SubscriptionEstimate(BaseModel):
    """What a subscription with these choices would do on its first run (SUB-2, ING-4)."""

    listed: int = Field(description="How many items the preview lists.")
    would_queue: int = Field(description="How many the first run would add to the library.")
    in_library: int
    live_or_upcoming: int = Field(description="Left out until they have ended.")
    filtered: int = Field(description="Left out by the title filter.")
    before_backfill: int = Field(description="Older than the backfill choice reaches.")
    truncated: bool = Field(description="Whether it holds more items than a preview lists.")
    at_least: bool = Field(
        description="Whether ``would_queue`` is a lower bound: the listing holds more items "
        "than a preview lists, and the backfill choice reaches past them."
    )
    subscribed: int | None = Field(
        description="The id of this library's subscription to this playlist or channel, if it "
        "already has one: subscribing again is refused with ``409 subscription.exists``."
    )
    schedule: ScheduleOut


class RunCounts(BaseModel):
    """A run's counts (SUB-5)."""

    found: int
    queued: int
    skipped: int
    in_library: int
    live_or_upcoming: int
    filtered: int
    before_backfill: int


class SubscriptionRun(BaseModel):
    """One run of a subscription: its job, and once it has succeeded, its counts."""

    job: JobSummary
    counts: RunCounts | None


class SubscriptionOut(BaseModel):
    """A subscription, as the Settings screen lists it (SUB-1, SUB-4, SUB-5, SUB-7)."""

    id: int
    library_id: int
    source: SourceInstanceRef | None = Field(description="Null if it was deleted.")
    kind: str = Field(description="playlist or channel. More values may be added within v1.")
    external_id: str
    url: str | None
    title: str | None
    backfill: str = Field(description="new, recent or all.")
    backfill_count: int | None
    title_filter: TitleFilterOut | None
    paused: bool
    schedule: ScheduleOut | None = Field(description="Null if its schedule cannot be read.")
    next_run_at: dt.datetime | None = Field(description="Null while it is paused.")
    last_run: SubscriptionRun | None = Field(
        description="Its latest finished run; null before the first one."
    )
    active_run: JobSummary | None = Field(description="Its run queued or in progress.")
    needs_attention: bool = Field(description="True when its last three runs failed.")
    created_at: dt.datetime


# ------------------------------------------------------------------ helpers


def _schedule_out(cron: str, timezone: str, now: dt.datetime) -> ScheduleOut:
    return ScheduleOut(
        preset=subs.preset_of(cron),
        cron=cron,
        timezone=timezone,
        upcoming=upcoming_runs(cron, timezone, now),
    )


def _checked(choice: ScheduleChoice, now: dt.datetime, where: str = "schedule") -> ScheduleOut:
    """``choice`` with its run times; ``422 schedule.invalid`` naming the field if unreadable."""
    try:
        return _schedule_out(choice.expression, choice.timezone, now)
    except ScheduleInvalidError as exc:
        field = f"{where}.{exc.field}" if where else exc.field
        raise ValidationFailed(
            exc.message,
            code=exc.code,
            hint=exc.hint,
            fields=[FieldError(location="body", field=field, message=exc.message, code=exc.code)],
        ) from exc


def _counts(job: Job) -> RunCounts | None:
    if job.status != JobStatus.SUCCEEDED:
        return None
    result: dict[str, Any] = job.result or {}
    values: dict[str, int] = {}
    for name in RunCounts.model_fields:
        value = result.get(name)
        if not isinstance(value, int):
            return None
        values[name] = value
    return RunCounts(**values)


async def _out(db: AsyncSession, subscription: Subscription, now: dt.datetime) -> SubscriptionOut:
    schedule = await db.scalar(select(Schedule).where(Schedule.subscription_id == subscription.id))
    instance = await db.get(PluginInstance, subscription.source_instance_id)
    runs = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.kind == DISCOVER, Job.subscription_id == subscription.id)
                .order_by(Job.id.desc())
                .limit(_RECENT_RUNS)
            )
        ).all()
    )
    active = next((job for job in runs if job.finished_at is None), None)
    finished = [job for job in runs if job.finished_at is not None]
    last = finished[0] if finished else None
    schedule_out: ScheduleOut | None = None
    if schedule is not None:
        try:
            schedule_out = _schedule_out(schedule.cron, schedule.timezone, now)
        except ScheduleInvalidError:
            schedule_out = None
    paused = schedule is None or not schedule.enabled
    title_filter = TitleFilter.of(subscription.title_filter, subscription.title_filter_mode)
    return SubscriptionOut(
        id=subscription.id,
        library_id=subscription.library_id,
        source=(
            SourceInstanceRef(id=instance.id, plugin=instance.plugin, name=instance.name)
            if instance is not None
            else None
        ),
        kind=subscription.source_kind,
        external_id=subscription.external_id,
        url=subscription.source_url,
        title=subscription.title,
        backfill=subscription.backfill,
        backfill_count=subscription.backfill_count,
        title_filter=(
            TitleFilterOut(text=title_filter.text, mode=title_filter.mode)
            if title_filter is not None
            else None
        ),
        paused=paused,
        schedule=schedule_out,
        next_run_at=None if paused or schedule is None else schedule.next_run_at,
        last_run=(
            SubscriptionRun(job=JobSummary.of(record_of(last)), counts=_counts(last))
            if last is not None
            else None
        ),
        active_run=JobSummary.of(record_of(active)) if active is not None else None,
        needs_attention=subs.needs_attention([job.status for job in finished]),
        created_at=subscription.created_at,
    )


def _not_found(subscription_id: int) -> NotFound:
    return NotFound(f"There is no subscription {subscription_id}.")


async def subscription_resource(subscription_id: SubscriptionId, db: DbSession) -> InLibrary:
    """What a subscription's actions are on: its library. ``404`` if there is no such one."""
    library_id = await db.scalar(
        select(Subscription.library_id).where(Subscription.id == subscription_id)
    )
    if library_id is None:
        raise _not_found(subscription_id)
    return InLibrary(library_id)


async def _subscription(db: AsyncSession, subscription_id: int) -> Subscription:
    subscription = await db.get(Subscription, subscription_id)
    if subscription is None:
        raise _not_found(subscription_id)
    return subscription


def _text(item: dict[str, Any], key: str) -> str | None:
    value = item.get(key)
    return value if isinstance(value, str) else None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def _listing_preview(db: AsyncSession, library_id: int, job_id: int) -> tuple[Job, Any]:
    """A succeeded preview of a playlist or a channel, and its ref; ``409`` otherwise."""
    job = await _preview_job(db, library_id, job_id)
    ref = _payload_ref(job)
    if job.status != JobStatus.SUCCEEDED or ref is None:
        raise Conflict(
            "The preview has not been fetched yet.",
            code="ingest.preview_not_ready",
            hint="Wait for the preview, or paste the address again to fetch a new one.",
        )
    if ref.kind not in (SourceKind.PLAYLIST, SourceKind.CHANNEL):
        raise Conflict(
            "Only a playlist or a channel can be subscribed to.",
            code="subscription.not_a_listing",
            hint="Add a single recording with Add instead.",
        )
    return job, ref


# ------------------------------------------------------------------ the routes


@router.post(
    "/subscriptions/schedule-check",
    operation_id="subscriptions_check_schedule",
    dependencies=[require(SUBSCRIPTIONS_CHECK_SCHEDULE)],
)
async def check_schedule(body: ScheduleChoice) -> ScheduleOut:
    """A schedule, checked, with its next three run times (SUB-1). Touches nothing."""
    return _checked(body, _now(), where="")


@router.post(
    "/libraries/{library_id}/ingest/previews/{job_id}/subscription-estimate",
    operation_id="ingest_previews_subscription_estimate",
    tags=["ingest"],
    dependencies=[require(INGEST_PREVIEW, library_in_path)],
)
async def estimate_subscription(
    library_id: LibraryId, job_id: PreviewId, body: SubscriptionChoice, db: DbSession
) -> SubscriptionEstimate:
    """What subscribing with these choices would queue on the first run (SUB-2, ING-4)."""
    now = _now()
    schedule = _checked(body.schedule, now)
    job, ref = await _listing_preview(db, library_id, job_id)
    result: dict[str, Any] = job.result or {}
    items = [
        Listed(id=item["id"], title=_text(item, "title"), live_status=_text(item, "live_status"))
        for item in _listing_items(result)
    ]
    present = await subs.ids_in_library(db, library_id, ref.source, [i.id for i in items])
    subscribed = await subs.existing_subscription(db, library_id, ref)
    await db.commit()  # nothing was written: end the transaction and its lock
    truncated = bool(result.get("truncated"))
    plan = plan_run(
        items,
        in_library=present,
        first_run=True,
        backfill=body.backfill,
        backfill_count=body.backfill_count,
        title_filter=body.title_filter_value(),
    )
    return SubscriptionEstimate(
        listed=len(items),
        would_queue=plan.count(Decision.QUEUE),
        in_library=plan.count(Decision.IN_LIBRARY),
        live_or_upcoming=plan.count(Decision.LIVE_OR_UPCOMING),
        filtered=plan.count(Decision.FILTERED),
        before_backfill=plan.count(Decision.BEFORE_BACKFILL),
        truncated=truncated,
        at_least=truncated
        and (
            body.backfill == Backfill.ALL
            or (body.backfill == Backfill.RECENT and (body.backfill_count or 0) > len(items))
        ),
        subscribed=subscribed,
        schedule=schedule,
    )


@router.post(
    "/libraries/{library_id}/ingest/previews/{job_id}/subscribe",
    status_code=201,
    operation_id="ingest_previews_subscribe",
    tags=["ingest"],
)
async def subscribe(
    library_id: LibraryId,
    job_id: PreviewId,
    body: SubscriptionChoice,
    actor: Annotated[Actor, require(SUBSCRIPTIONS_CREATE, library_in_path)],
    db: DbSession,
    backend: JobBackendDep,
    request: Request,
) -> SubscriptionOut:
    """Subscribe the library to the preview's playlist or channel, and queue its first run.

    The first run applies the backfill choice (SUB-2). ``409
    subscription.exists`` if the library already subscribes to it.
    """
    now = _now()
    _checked(body.schedule, now)
    job, ref = await _listing_preview(db, library_id, job_id)
    instance_id = (job.payload or {}).get("source_instance_id")
    instance = await db.get(PluginInstance, instance_id) if isinstance(instance_id, int) else None
    if instance is None:
        raise Conflict(
            "The source instance that recognised the address was deleted.",
            code="ingest.preview_not_ready",
            hint="Paste the address again.",
        )
    title = (job.result or {}).get("title")
    await db.commit()  # subscribe writes, then queues, on connections of its own
    try:
        subscription_id, _ = await subs.subscribe(
            _engine(request),
            backend,
            library_id=library_id,
            source_instance_id=instance.id,
            ref=ref,
            title=title if isinstance(title, str) else None,
            cron=body.schedule.expression,
            timezone=body.schedule.timezone,
            backfill=body.backfill,
            backfill_count=body.backfill_count,
            title_filter=body.title_filter_value(),
            created_by=actor.user_id,
            now=now,
        )
    except SubscriptionExists as exc:
        raise Conflict(exc.message, code=exc.code, hint=exc.hint) from exc
    await audit.record(
        db,
        actor,
        SUBSCRIPTIONS_CREATE,
        audit.Target("subscription", subscription_id, library_id=library_id),
        details={"kind": ref.kind, "backfill": body.backfill},
    )
    await db.commit()
    return await _out(db, await _subscription(db, subscription_id), now)


def _engine(request: Request) -> AsyncEngine:
    """The app's engine, for a helper that opens connections of its own."""
    return request.app.state.engine


@router.get(
    "/subscriptions",
    operation_id="subscriptions_list",
    dependencies=[require(SUBSCRIPTIONS_LIST)],
)
async def list_subscriptions(db: DbSession, page: PageQuery) -> Page[SubscriptionOut]:
    """Every subscription, by id, with its schedule, its last and next runs (SUB-5)."""
    rows, next_cursor = await fetch_page(db, select(Subscription), [Sort(Subscription.id)], page)
    now = _now()
    return Page(items=[await _out(db, row, now) for row in rows], next_cursor=next_cursor)


@router.get(
    "/subscriptions/{subscription_id}",
    operation_id="subscriptions_get",
    dependencies=[require(SUBSCRIPTIONS_READ, subscription_resource)],
)
async def get_subscription(subscription_id: SubscriptionId, db: DbSession) -> SubscriptionOut:
    """One subscription (SUB-5)."""
    return await _out(db, await _subscription(db, subscription_id), _now())


async def _set_enabled(
    db: AsyncSession, actor: Actor, subscription_id: int, enabled: bool
) -> SubscriptionOut:
    subscription = await _subscription(db, subscription_id)
    now = _now()
    if not await subs.set_enabled(db, subscription_id, enabled, now=now):
        raise _not_found(subscription_id)
    await audit.record(
        db,
        actor,
        SUBSCRIPTIONS_UPDATE,
        audit.Target("subscription", subscription_id, library_id=subscription.library_id),
        details={"paused": not enabled},
    )
    await db.commit()
    return await _out(db, subscription, now)


@router.post("/subscriptions/{subscription_id}/pause", operation_id="subscriptions_pause")
async def pause_subscription(
    subscription_id: SubscriptionId,
    actor: Annotated[Actor, require(SUBSCRIPTIONS_UPDATE, subscription_resource)],
    db: DbSession,
) -> SubscriptionOut:
    """Pause the subscription's schedule (SUB-4). Idempotent."""
    return await _set_enabled(db, actor, subscription_id, False)


@router.post("/subscriptions/{subscription_id}/resume", operation_id="subscriptions_resume")
async def resume_subscription(
    subscription_id: SubscriptionId,
    actor: Annotated[Actor, require(SUBSCRIPTIONS_UPDATE, subscription_resource)],
    db: DbSession,
) -> SubscriptionOut:
    """Resume the subscription's schedule, from now (SUB-4). Idempotent."""
    return await _set_enabled(db, actor, subscription_id, True)


@router.post(
    "/subscriptions/{subscription_id}/run", status_code=202, operation_id="subscriptions_run"
)
async def run_subscription(
    subscription_id: SubscriptionId,
    actor: Annotated[Actor, require(SUBSCRIPTIONS_RUN, subscription_resource)],
    db: DbSession,
    backend: JobBackendDep,
    request: Request,
) -> SubscriptionOut:
    """Queue a run now, or find the one queued or running (SUB-4)."""
    subscription = await _subscription(db, subscription_id)
    await audit.record(
        db,
        actor,
        SUBSCRIPTIONS_RUN,
        audit.Target("subscription", subscription_id, library_id=subscription.library_id),
    )
    await db.commit()  # the backend queues on a connection of its own
    queued = await subs.run_now(
        _engine(request), backend, subscription_id, created_by=actor.user_id
    )
    if queued is None:
        raise _not_found(subscription_id)
    return await _out(db, await _subscription(db, subscription_id), _now())


@router.delete(
    "/subscriptions/{subscription_id}", status_code=204, operation_id="subscriptions_delete"
)
async def delete_subscription(
    subscription_id: SubscriptionId,
    actor: Annotated[Actor, require(SUBSCRIPTIONS_DELETE, subscription_resource)],
    db: DbSession,
    backend: JobBackendDep,
) -> Response:
    """Delete the subscription and its schedule; its performances are kept (SUB-4)."""
    subscription = await _subscription(db, subscription_id)
    library_id = subscription.library_id
    running = await subs.delete_subscription(db, subscription_id)
    if running is None:
        raise _not_found(subscription_id)
    await audit.record(
        db,
        actor,
        SUBSCRIPTIONS_DELETE,
        audit.Target("subscription", subscription_id, library_id=library_id),
    )
    await db.commit()
    for job_id in running:  # after the commit: the backend cancels on its own connection
        await backend.cancel(job_id)
    return Response(status_code=204)

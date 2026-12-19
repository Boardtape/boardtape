# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Subscriptions: a playlist or a channel that adds its new items to a library (SUB-1 to SUB-7).

A subscription (``subscriptions``) names a playlist or a channel, the source
instance that recognised it and a library. Its schedule is a row of
``schedules`` of kind ``subscription.discover``, which the scheduler's tick
turns into a job of that kind (``boardtape.jobs.scheduler``): the **discovery
job**, one run of the subscription. A run can also be queued at once, by *Run
now* (SUB-4) and when the subscription is created, with the same dedupe key
as the scheduler's (``schedule:<id>``), so a subscription never has two runs
active at once.

**A run** (SUB-3) asks the source for the items under the playlist or the
channel, newest first, passing the stored ``cursor`` so that a source that
can filter lists only what is newer, and stopping at the cursor's item for
one that cannot. ``since`` is not passed: for a playlist, a recording added
today may have been published years ago. Each item it lists is then decided
(``plan_run``):

- live or upcoming: skipped, and listed again by the next run, so it is
  queued once it has ended (ING-5);
- left out by the title filter (SUB-7): skipped;
- already in the library, whoever added it: skipped (PIPE-3);
- otherwise queued, through ``Pipeline.add_item``, as Ingest adds a
  playlist's items once (ING-4), and the new performance records the
  subscription that produced it.

Nothing is written while the source answers (rule 12): the run reads the
subscription, lets go of the database, lists, then adds, and records the new
cursor last, so a run that dies part-way is simply run again, and adds what it
did not (``add_item`` finds the rest). A run that finds nothing new succeeds
and says nothing (SUB-3). Its result holds its counts (SUB-5): ``found``,
``queued`` and ``skipped``, with the reasons for the skips.

**The first run** applies the backfill choice of SUB-2 (PD-7): ``new`` (the
default) queues nothing that the listing already holds, ``recent`` queues the
``backfill_count`` most recent items (those the filter admits and that are
not live or upcoming; those already in the library count towards it), and
``all`` queues every one. It is the first run that succeeds that sets
``baseline_at``; until then every run is a first run, so a first run that
fails leaves the choice to the next.

**The cursor** a run stores is the newest item's, of those at or before which
everything listed is done: a live or upcoming item is not done, so the cursor
stays below it and the next run lists it again. A run that lists nothing, or
only live or upcoming items, keeps the cursor it had.

**Outages** (SUB-6). Missed run times are not replayed: the scheduler queues
one catch-up run per schedule once it is back. A run that fails, because the
source cannot be reached, moves no cursor, so the next run that succeeds finds
what was published meanwhile. A subscription whose last three runs failed
needs attention (SUB-5, ``needs_attention``).

A discovery job is not a pipeline step: it is not in ``CHAIN`` or
``STATE_DURING``, so ``after_lease_expired`` leaves it alone, and one whose
lease runs out is failed or run again by the job backend as any job is.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import JobContext, SourceItem, SourceKind, SourcePlugin, SourceRef

from ..db.models import (
    Job,
    JobStatus,
    Performance,
    PluginInstance,
    PluginKind,
    Recording,
    Schedule,
    Subscription,
)
from ..errors import BoardtapeError
from ..jobs.backend import Enqueued, JobBackend, JobRecord, JobSpec
from ..jobs.scheduler import dedupe_key as schedule_dedupe_key
from ..jobs.scheduler import next_run_after
from .core import Services, write_session
from .errors import SourceInstanceMissing
from .ingest import REFUSED_LIVE_STATUSES, Added
from .preview import MAX_LISTING_ITEMS

__all__ = [
    "DISCOVER",
    "FAILED_RUNS_FOR_ATTENTION",
    "MAX_LISTED",
    "PRESETS",
    "AddItem",
    "Backfill",
    "Decision",
    "FilterMode",
    "Listed",
    "RunPlan",
    "SubscriptionExists",
    "TitleFilter",
    "active_runs",
    "delete_subscription",
    "existing_subscription",
    "ids_in_library",
    "needs_attention",
    "plan_run",
    "preset_of",
    "run_discover",
    "run_now",
    "run_spec",
    "set_enabled",
    "subscribe",
]

#: The discovery job's kind, and its schedule's.
DISCOVER: Final = "subscription.discover"

#: The most items one run lists; the newest are kept (as a preview's).
MAX_LISTED: Final = MAX_LISTING_ITEMS

#: How many failed runs in a row make a subscription need attention (SUB-5).
FAILED_RUNS_FOR_ATTENTION: Final = 3

#: How many ids one ``IN`` clause holds when a listing is checked against the library.
_CHUNK = 500

#: SUB-1's presets, and the cron expression each stands for.
PRESETS: Final[dict[str, str]] = {
    "hourly": "0 * * * *",
    "every_6_hours": "0 */6 * * *",
    "daily": "0 0 * * *",
}


def preset_of(cron: str) -> str | None:
    """The preset ``cron`` is, or None for an expression of the operator's own."""
    normal = " ".join(cron.split())
    return next((name for name, expr in PRESETS.items() if expr == normal), None)


class Backfill(StrEnum):
    """How far back a new subscription's first run goes (SUB-2, PD-7)."""

    NEW = "new"  # new items only: the default
    RECENT = "recent"  # the most recent ``backfill_count``
    ALL = "all"


class FilterMode(StrEnum):
    """What a title filter does with an item whose title contains its text (SUB-7)."""

    INCLUDE = "include"  # only such items are queued
    EXCLUDE = "exclude"  # such items are never queued


@dataclass(frozen=True, slots=True)
class TitleFilter:
    """SUB-7's filter: ``text`` looked for anywhere in the title, ignoring case.

    An item whose title is not known does not contain the text: an include
    filter leaves it out, an exclude filter lets it through.
    """

    text: str
    mode: str

    def admits(self, title: str | None) -> bool:
        contains = title is not None and self.text.casefold() in title.casefold()
        return contains if self.mode == FilterMode.INCLUDE else not contains

    @classmethod
    def of(cls, text: str | None, mode: str | None) -> TitleFilter | None:
        if not text or mode is None or mode not in (FilterMode.INCLUDE, FilterMode.EXCLUDE):
            return None
        return cls(text, mode)


@dataclass(frozen=True, slots=True)
class Listed:
    """One item a listing holds, as a run or a preview saw it."""

    id: str
    url: str | None = None
    title: str | None = None
    live_status: str | None = None
    cursor: str | None = None

    @classmethod
    def of(cls, item: SourceItem) -> Listed:
        return cls(
            id=item.ref.id,
            url=item.ref.url,
            title=item.title,
            live_status=item.live_status,
            cursor=item.cursor,
        )


class Decision(StrEnum):
    """What a run does with one listed item."""

    QUEUE = "queue"
    IN_LIBRARY = "in_library"
    LIVE_OR_UPCOMING = "live_or_upcoming"
    FILTERED = "filtered"
    BEFORE_BACKFILL = "before_backfill"  # older than the first run's backfill reaches


@dataclass(frozen=True, slots=True)
class RunPlan:
    """What a run does with each item it listed, newest first."""

    decisions: tuple[tuple[Listed, Decision], ...]

    @property
    def to_queue(self) -> list[Listed]:
        return [item for item, decision in self.decisions if decision == Decision.QUEUE]

    def count(self, decision: Decision) -> int:
        return sum(1 for _, d in self.decisions if d == decision)

    def next_cursor(self, previous: str | None) -> str | None:
        """The cursor to store: see the module's docstring."""
        pending = [i for i, (_, d) in enumerate(self.decisions) if d == Decision.LIVE_OR_UPCOMING]
        start = pending[-1] + 1 if pending else 0
        for item, _ in self.decisions[start:]:
            if item.cursor is not None:
                return item.cursor
        return previous


def plan_run(
    items: Iterable[Listed],
    *,
    in_library: set[str],
    first_run: bool,
    backfill: str = Backfill.NEW,
    backfill_count: int | None = None,
    title_filter: TitleFilter | None = None,
) -> RunPlan:
    """Decide what a run does with each of ``items``, newest first (SUB-2, SUB-3, SUB-7).

    ``in_library`` holds the ids of the items already in the library. A first
    run applies ``backfill``; any later run queues every new item.
    """
    taken = 0
    decisions: list[tuple[Listed, Decision]] = []
    for item in items:
        if item.live_status in REFUSED_LIVE_STATUSES:
            decisions.append((item, Decision.LIVE_OR_UPCOMING))
            continue
        if title_filter is not None and not title_filter.admits(item.title):
            decisions.append((item, Decision.FILTERED))
            continue
        within = True
        if first_run and backfill == Backfill.NEW:
            within = False
        elif first_run and backfill == Backfill.RECENT:
            within = taken < (backfill_count or 0)
            taken += 1
        if item.id in in_library:
            decisions.append((item, Decision.IN_LIBRARY))
        elif not within:
            decisions.append((item, Decision.BEFORE_BACKFILL))
        else:
            decisions.append((item, Decision.QUEUE))
    return RunPlan(tuple(decisions))


def needs_attention(statuses: Sequence[str]) -> bool:
    """Whether runs whose statuses are ``statuses``, newest first, need attention (SUB-5).

    Only runs that finished as succeeded or failed count: a cancelled run says
    nothing about the source.
    """
    finished = [s for s in statuses if s in (JobStatus.SUCCEEDED, JobStatus.FAILED)]
    recent = finished[:FAILED_RUNS_FOR_ATTENTION]
    return len(recent) == FAILED_RUNS_FOR_ATTENTION and all(s == JobStatus.FAILED for s in recent)


async def ids_in_library(
    db: AsyncSession, library_id: int, source: str, ids: Sequence[str]
) -> set[str]:
    """Which of the item ``ids`` of ``source`` are in the library already."""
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


# ------------------------------------------------------------------ managing them


class SubscriptionExists(BoardtapeError):
    """The library already has a subscription to this playlist or channel.

    The message names that subscription and its address in the API, so that
    an API client can find it, and the UI links to it in Settings.
    """

    code = "subscription.exists"

    def __init__(self, subscription_id: int, kind: str) -> None:
        super().__init__(
            f"This library is already subscribed to this {kind}, as subscription "
            f"{subscription_id}: /api/v1/subscriptions/{subscription_id}.",
            hint="Find it in Settings, under Subscriptions, to run, pause or delete it.",
        )
        self.subscription_id = subscription_id


async def existing_subscription(db: AsyncSession, library_id: int, ref: SourceRef) -> int | None:
    """The id of the library's subscription to ``ref``'s playlist or channel, if it has one."""
    return await db.scalar(
        select(Subscription.id).where(
            Subscription.library_id == library_id,
            Subscription.source == ref.source,
            Subscription.source_kind == ref.kind,
            Subscription.external_id == ref.id,
        )
    )


def run_spec(subscription: Subscription, schedule_id: int, *, created_by: int | None) -> JobSpec:
    """A run of ``subscription`` now, with the scheduler's dedupe key for its schedule."""
    return JobSpec(
        kind=DISCOVER,
        library_id=subscription.library_id,
        subscription_id=subscription.id,
        dedupe_key=schedule_dedupe_key(schedule_id),
        created_by=created_by,
    )


async def subscribe(
    engine: AsyncEngine,
    backend: JobBackend,
    *,
    library_id: int,
    source_instance_id: int,
    ref: SourceRef,
    title: str | None,
    cron: str,
    timezone: str,
    backfill: str,
    backfill_count: int | None,
    title_filter: TitleFilter | None,
    created_by: int | None,
    now: dt.datetime | None = None,
) -> tuple[int, Enqueued]:
    """Create the subscription and its schedule, then queue its first run. Returns its id.

    The caller has validated ``cron`` and ``timezone`` and checked that
    ``ref`` is a playlist or a channel of the source instance. Raises
    ``SubscriptionExists`` if the library already subscribes to ``ref``.
    """
    now = now or dt.datetime.now(dt.UTC)
    async with write_session(engine) as db:
        existing = await existing_subscription(db, library_id, ref)
        if existing is not None:
            raise SubscriptionExists(existing, ref.kind)
        subscription = Subscription(
            library_id=library_id,
            source_instance_id=source_instance_id,
            source=ref.source,
            source_kind=ref.kind,
            external_id=ref.id,
            source_url=ref.url,
            title=title,
            backfill=backfill,
            backfill_count=backfill_count if backfill == Backfill.RECENT else None,
            title_filter=title_filter.text if title_filter else None,
            title_filter_mode=title_filter.mode if title_filter else None,
            created_by=created_by,
        )
        db.add(subscription)
        await db.flush()
        schedule = Schedule(
            kind=DISCOVER,
            library_id=library_id,
            subscription_id=subscription.id,
            enabled=True,
            cron=cron,
            timezone=timezone,
            next_run_at=next_run_after(cron, timezone, now),
            created_by=created_by,
        )
        db.add(schedule)
        await db.flush()
        spec = run_spec(subscription, schedule.id, created_by=created_by)
        subscription_id = subscription.id
    # Committed: the first run applies the backfill choice at once.
    return subscription_id, await backend.enqueue(spec)


async def _schedule_of(db: AsyncSession, subscription_id: int) -> Schedule | None:
    return await db.scalar(select(Schedule).where(Schedule.subscription_id == subscription_id))


async def run_now(
    engine: AsyncEngine, backend: JobBackend, subscription_id: int, *, created_by: int | None
) -> Enqueued | None:
    """Queue a run of the subscription now (SUB-4), or find the one active. None if it is gone.

    A paused subscription runs too: pausing stops its schedule, not the operator.
    """
    async with AsyncSession(engine) as db:
        subscription = await db.get(Subscription, subscription_id)
        schedule = await _schedule_of(db, subscription_id)
        if subscription is None or schedule is None:
            return None
        spec = run_spec(subscription, schedule.id, created_by=created_by)
    return await backend.enqueue(spec)


async def set_enabled(
    db: AsyncSession, subscription_id: int, enabled: bool, *, now: dt.datetime | None = None
) -> bool:
    """Pause or resume the subscription's schedule (SUB-4). False if it is gone. The caller commits.

    Resuming plans the next run from now: the run times missed while it was
    paused are not made up.
    """
    schedule = await _schedule_of(db, subscription_id)
    if schedule is None:
        return False
    if schedule.enabled != enabled:
        schedule.enabled = enabled
        if enabled:
            when = now or dt.datetime.now(dt.UTC)
            schedule.next_run_at = next_run_after(schedule.cron, schedule.timezone, when)
    return True


async def active_runs(db: AsyncSession, subscription_id: int) -> list[int]:
    """The ids of the subscription's runs that have not finished."""
    return list(
        (
            await db.scalars(
                select(Job.id).where(
                    Job.kind == DISCOVER,
                    Job.subscription_id == subscription_id,
                    Job.finished_at.is_(None),
                )
            )
        ).all()
    )


async def delete_subscription(db: AsyncSession, subscription_id: int) -> list[int] | None:
    """Delete the subscription and its schedule (SUB-4). The caller commits, then cancels.

    Returns the ids of its runs still active, for the caller to cancel once
    committed, or None if there is no such subscription. Its performances are
    kept (``performances.subscription_id`` becomes NULL), and so are its runs'
    jobs, for Activity.
    """
    subscription = await db.get(Subscription, subscription_id)
    if subscription is None:
        return None
    running = await active_runs(db, subscription_id)
    schedule = await _schedule_of(db, subscription_id)
    if schedule is not None:
        await db.delete(schedule)
    await db.delete(subscription)
    return running


# ------------------------------------------------------------------ the job


#: ``Pipeline.add_item``, which a run adds each new item with.
AddItem = Callable[..., Awaitable[Added]]


@dataclass
class _Snapshot:
    """What a run reads of its subscription before it asks the source."""

    library_id: int
    instance_id: int
    ref: SourceRef
    first_run: bool
    cursor: str | None
    backfill: str
    backfill_count: int | None
    title_filter: TitleFilter | None
    source: SourcePlugin = field(repr=False)


async def _snapshot(services: Services, subscription_id: int) -> _Snapshot | None:
    async with AsyncSession(services.engine) as db:
        subscription = await db.get(Subscription, subscription_id)
        if subscription is None:
            return None
        row = await db.get(PluginInstance, subscription.source_instance_id)
        if row is None or row.kind != PluginKind.SOURCE:
            raise SourceInstanceMissing(
                "The source instance this subscription lists with was deleted.",
                hint="Delete the subscription, and subscribe again from Ingest.",
            )
        live = cast(SourcePlugin, await services.instances.get(db, row))
        first_run = subscription.baseline_at is None
        return _Snapshot(
            library_id=subscription.library_id,
            instance_id=row.id,
            ref=SourceRef(
                source=subscription.source,
                kind=subscription.source_kind,
                id=subscription.external_id,
                url=subscription.source_url,
            ),
            first_run=first_run,
            cursor=None if first_run else subscription.cursor,
            backfill=subscription.backfill,
            backfill_count=subscription.backfill_count,
            title_filter=TitleFilter.of(subscription.title_filter, subscription.title_filter_mode),
            source=live,
        )


async def _list(
    snapshot: _Snapshot, ctx: JobContext, limit: int = MAX_LISTED
) -> tuple[list[Listed], bool]:
    """The items under the subscription's playlist or channel, newest first, and if cut short."""
    items: list[Listed] = []
    seen: set[str] = set()
    async for item in snapshot.source.discover(snapshot.ref, ctx, cursor=snapshot.cursor):
        if snapshot.cursor is not None and item.cursor == snapshot.cursor:
            break  # a source that ignores the cursor stops here
        if item.ref.kind != SourceKind.ITEM or item.ref.id in seen:
            continue
        if len(items) >= limit:
            return items, True
        seen.add(item.ref.id)
        items.append(Listed.of(item))
        ctx.progress(stage="discover", done=len(items))
    return items, False


async def run_discover(
    services: Services,
    add: AddItem,
    job: JobRecord,
    ctx: JobContext,
) -> dict[str, Any]:
    """The discovery job: one run of a subscription (see the module's docstring)."""
    subscription_id = job.subscription_id
    snapshot = await _snapshot(services, subscription_id) if subscription_id else None
    if subscription_id is None or snapshot is None:
        return {"deleted": True}
    await services.limiter.pace(snapshot.instance_id, snapshot.source.rate_limit, ctx)
    ctx.progress(stage="discover", message="Asking the source for new items.")
    items, truncated = await _list(snapshot, ctx)
    if truncated:
        ctx.log.warning(
            "The listing holds more than %d new items; only the newest were looked at.",
            MAX_LISTED,
        )
    async with AsyncSession(services.engine) as db:
        present = await ids_in_library(
            db, snapshot.library_id, snapshot.ref.source, [i.id for i in items]
        )
    plan = plan_run(
        items,
        in_library=present,
        first_run=snapshot.first_run,
        backfill=snapshot.backfill,
        backfill_count=snapshot.backfill_count,
        title_filter=snapshot.title_filter,
    )
    to_queue = plan.to_queue
    created: list[int] = []
    for done, item in enumerate(to_queue, start=1):
        added = await add(
            library_id=snapshot.library_id,
            source_instance_id=snapshot.instance_id,
            ref=SourceRef(
                source=snapshot.ref.source, kind=SourceKind.ITEM, id=item.id, url=item.url
            ),
            created_by=job.created_by,
        )
        if added.created:
            created.append(added.performance_id)
        ctx.progress(stage="queue", done=done, total=len(to_queue))
    deleted = await _record(services.engine, subscription_id, plan, snapshot, created)
    in_library = plan.count(Decision.IN_LIBRARY) + len(to_queue) - len(created)
    result: dict[str, Any] = {
        "first_run": snapshot.first_run,
        "found": len(items),
        "queued": len(created),
        "skipped": len(items) - len(created),
        "in_library": in_library,
        "live_or_upcoming": plan.count(Decision.LIVE_OR_UPCOMING),
        "filtered": plan.count(Decision.FILTERED),
        "before_backfill": plan.count(Decision.BEFORE_BACKFILL),
        "truncated": truncated,
        "performance_ids": created,
    }
    if deleted:
        result["deleted"] = True
    ctx.progress(1.0, stage="discover", done=len(items), message=_summary(result))
    return result


async def _record(
    engine: AsyncEngine,
    subscription_id: int,
    plan: RunPlan,
    snapshot: _Snapshot,
    created: list[int],
) -> bool:
    """Store the run's cursor and baseline, and link the new performances. True if deleted."""
    async with write_session(engine) as db:
        subscription = await db.get(Subscription, subscription_id)
        if subscription is None:
            return True
        subscription.cursor = plan.next_cursor(snapshot.cursor)
        if snapshot.first_run:
            subscription.baseline_at = dt.datetime.now(dt.UTC)
        if created:
            await db.execute(
                update(Performance)
                .where(Performance.id.in_(created), Performance.subscription_id.is_(None))
                .values(subscription_id=subscription_id)
            )
    return False


def _summary(result: dict[str, Any]) -> str:
    queued = int(result["queued"])
    if queued == 0:
        return "Nothing new."
    return f"Queued {queued} new {'recording' if queued == 1 else 'recordings'}."

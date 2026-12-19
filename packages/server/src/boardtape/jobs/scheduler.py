# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The scheduler: a tick over the ``schedules`` table (ADR-0002, SUB-1, SUB-6).

Each tick finds the enabled schedules whose ``next_run_at`` has passed, queues
one job for each, and moves ``next_run_at`` to the schedule's first run time
*after the tick*, not after the run time that was due. That is the catch-up
rule of SUB-6: however many run times a schedule missed while the server was
down, the first tick afterwards queues one run, and the next is in the future.

What a run is belongs to the schedule: a job of the schedule's ``kind``, with
its ``payload``, ``library_id`` and ``subscription_id``, and no ``created_by``
(nobody's action created it). Its dedupe key is ``schedule:<id>``
(``dedupe_key``), so a schedule never has two runs active at once: while one is
queued or running, a later run time is coalesced into it. The same key makes a
repeated tick harmless. The job is queued before ``next_run_at`` moves, so a
crash between the two leaves the schedule due, and the next tick finds the job
already queued instead of queueing another. ``next_run_at`` only moves if
nobody moved it since the tick read it, so two schedulers ticking at once (two
``serve`` processes on PostgreSQL) agree on one run.

A schedule whose ``next_run_at`` is NULL has never been planned: the tick sets
it to the first run time after the tick and runs nothing. Whoever creates or
edits a schedule should set ``next_run_at`` itself, with ``next_run_after``,
so the first run time is the one the user was shown (``upcoming_runs``), as
subscriptions do (``boardtape.pipeline.subscriptions``).

``cron`` is evaluated in the schedule's ``timezone`` with ``cronsim``; run
times are stored in UTC. A schedule whose expression or time zone cannot be
read is logged once and skipped; the others still run.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Self, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cronsim import CronSim, CronSimError
from sqlalchemy import Table, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db.models import Schedule
from boardtape.errors import BoardtapeError

from .backend import JobBackend, JobSpec

log = logging.getLogger(__name__)

#: ``Schedule.__table__`` is typed as any ``FromClause``; it is this ``Table``.
_table = cast(Table, Schedule.__table__)
schedules = _table.c

#: How often the scheduler looks for due schedules. Cron's finest unit is a
#: minute, so a run starts at most half a minute after its time.
DEFAULT_TICK = dt.timedelta(seconds=30)

#: How long ``stop`` waits for a tick in progress before cancelling it.
DEFAULT_STOP_GRACE = dt.timedelta(seconds=5)


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _aware(value: dt.datetime, what: str) -> dt.datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{what} is a naive datetime: give it a time zone (UTC)")
    return value


class ScheduleInvalidError(BoardtapeError):
    """A schedule's cron expression or time zone cannot be read.

    ``field`` names which: ``cron`` or ``timezone``, for a form to point at.
    """

    code = "schedule.invalid"

    def __init__(self, message: str, *, hint: str | None = None, field: str = "cron") -> None:
        super().__init__(message, hint=hint)
        self.field = field


def dedupe_key(schedule_id: int) -> str:
    """The dedupe key of every job ``schedule_id`` queues."""
    return f"schedule:{schedule_id}"


def _zone(timezone: str) -> dt.tzinfo:
    if timezone == "UTC":  # no tz database needed for the default
        return dt.UTC
    try:
        return ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleInvalidError(
            f"unknown time zone {timezone!r}",
            hint="Use an IANA time zone name, such as UTC or Europe/London.",
            field="timezone",
        ) from exc


def _runs(cron: str, timezone: str, after: dt.datetime) -> CronSim:
    zone = _zone(timezone)
    try:
        return CronSim(cron, _aware(after, "after").astimezone(zone))
    except CronSimError as exc:
        raise ScheduleInvalidError(
            f"cannot read the cron expression {cron!r}: {exc}",
            hint="Use five fields: minute, hour, day of month, month, day of week.",
        ) from exc


def upcoming_runs(
    cron: str, timezone: str, after: dt.datetime, count: int = 3
) -> list[dt.datetime]:
    """The next ``count`` run times strictly after ``after``, in UTC (SUB-1 shows three).

    Raises ``ScheduleInvalidError`` if ``cron`` or ``timezone`` cannot be read.
    """
    runs = _runs(cron, timezone, after)
    return [next(runs).astimezone(dt.UTC) for _ in range(count)]


def next_run_after(cron: str, timezone: str, after: dt.datetime) -> dt.datetime:
    """The first run time strictly after ``after``, in UTC."""
    return next(_runs(cron, timezone, after)).astimezone(dt.UTC)


@dataclass(frozen=True, slots=True)
class ScheduledRun:
    """What one tick did for one due schedule.

    ``due_at`` is the run time that was due (the earliest missed one, after an
    outage). ``created`` is false when the schedule's previous run was still
    active and this one was coalesced into it (``job_id`` is then that run's).
    ``advanced`` is false when another scheduler moved ``next_run_at`` first.
    """

    schedule_id: int
    job_id: int
    created: bool
    due_at: dt.datetime
    next_run_at: dt.datetime
    advanced: bool


class Scheduler:
    """Queues the runs of due schedules, every ``interval``.

    ``backend`` queues the jobs; ``engine`` reads and writes ``schedules``.
    ``clock`` returns the current time, aware; tests pass a fake one. Call
    ``tick`` directly in tests, or ``start`` and ``stop`` (or ``async with``)
    to run it in the background: the first tick runs as soon as it starts,
    which is where a catch-up run after downtime comes from.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        backend: JobBackend,
        *,
        clock: Callable[[], dt.datetime] = _utcnow,
        interval: dt.timedelta = DEFAULT_TICK,
    ) -> None:
        if interval <= dt.timedelta(0):
            raise ValueError("interval must be positive")
        self._engine = engine
        self._backend = backend
        self._clock = clock
        self._interval = interval
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        self._last_tick_at: dt.datetime | None = None
        self._reported: set[tuple[int, str, str]] = set()

    # ------------------------------------------------------------- state

    @property
    def interval(self) -> dt.timedelta:
        return self._interval

    @property
    def running(self) -> bool:
        """True while the background loop is running."""
        return self._task is not None and not self._task.done()

    @property
    def last_tick_at(self) -> dt.datetime | None:
        """When the last tick that finished without an error started, by ``clock``."""
        return self._last_tick_at

    # ------------------------------------------------------------- one tick

    async def tick(self, now: dt.datetime | None = None) -> list[ScheduledRun]:
        """Queue one run for each due schedule, and plan the next. Returns what it queued."""
        now = _aware(self._clock() if now is None else now, "the clock's time")
        async with self._engine.connect() as conn:
            stmt = (
                select(*_table.c)
                .where(
                    schedules.enabled == true(),
                    or_(schedules.next_run_at.is_(None), schedules.next_run_at <= now),
                )
                .order_by(schedules.id)
            )
            due = (await conn.execute(stmt)).all()
        runs: list[ScheduledRun] = []
        for row in due:
            run = await self._run(row._asdict(), now)
            if run is not None:
                runs.append(run)
        self._last_tick_at = now
        return runs

    async def _run(self, schedule: dict[str, Any], now: dt.datetime) -> ScheduledRun | None:
        schedule_id: int = schedule["id"]
        due_at: dt.datetime | None = schedule["next_run_at"]
        try:
            next_run_at = next_run_after(schedule["cron"], schedule["timezone"], now)
        except ScheduleInvalidError as exc:
            self._report(schedule, exc)
            return None
        if due_at is None:
            await self._advance(schedule_id, None, next_run_at, now, ran=False)
            return None
        enqueued = await self._backend.enqueue(
            JobSpec(
                kind=schedule["kind"],
                payload=schedule["payload"] or {},
                library_id=schedule["library_id"],
                subscription_id=schedule["subscription_id"],
                dedupe_key=dedupe_key(schedule_id),
            )
        )
        advanced = await self._advance(schedule_id, due_at, next_run_at, now, ran=True)
        if not enqueued.created:
            log.info(
                "schedule %d: run due at %s joined job %d, still active",
                schedule_id,
                due_at.isoformat(),
                enqueued.job.id,
            )
        return ScheduledRun(
            schedule_id=schedule_id,
            job_id=enqueued.job.id,
            created=enqueued.created,
            due_at=due_at,
            next_run_at=next_run_at,
            advanced=advanced,
        )

    async def _advance(
        self,
        schedule_id: int,
        due_at: dt.datetime | None,
        next_run_at: dt.datetime,
        now: dt.datetime,
        *,
        ran: bool,
    ) -> bool:
        """Move ``next_run_at`` on, unless someone moved it since the tick read it."""
        unchanged = (
            schedules.next_run_at.is_(None) if due_at is None else schedules.next_run_at == due_at
        )
        values: dict[str, Any] = {"next_run_at": next_run_at, "updated_at": now}
        if ran:
            values["last_run_at"] = now
        async with self._engine.begin() as conn:
            result = await conn.execute(
                update(_table).where(schedules.id == schedule_id, unchanged).values(**values)
            )
        return result.rowcount == 1

    def _report(self, schedule: dict[str, Any], exc: ScheduleInvalidError) -> None:
        """Log a schedule that cannot be read, once until its cron or time zone changes."""
        key = (schedule["id"], schedule["cron"], schedule["timezone"])
        if key in self._reported:
            return
        self._reported.add(key)
        log.error("schedule %d skipped: %s (%s)", schedule["id"], exc.message, exc.code)

    # ------------------------------------------------------------- the loop

    async def start(self) -> None:
        """Start ticking in the background, from now. Does nothing if already running."""
        if self.running:
            return
        self._stopping.clear()
        self._task = asyncio.create_task(self._loop(), name="boardtape-scheduler")

    async def stop(self, grace: dt.timedelta = DEFAULT_STOP_GRACE) -> None:
        """Stop ticking. A tick in progress gets ``grace`` to finish, then is cancelled."""
        task, self._task = self._task, None
        if task is None:
            return
        self._stopping.set()
        _, pending = await asyncio.wait({task}, timeout=grace.total_seconds())
        if pending:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()

    async def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed; trying again in %s", self._interval)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), self._interval.total_seconds())

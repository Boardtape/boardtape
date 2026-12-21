# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The worker: leases jobs, runs them, and records how each attempt ended (ADR-0002).

One ``Worker`` runs in the server's process, as many jobs at a time as its
limits allow, each as an asyncio task. It knows a job only by its ``kind``:
``handlers`` maps each kind it runs to an async function that does the work.
It leases only those kinds, so a job of a kind nobody handles stays queued.

**Concurrency.** At most ``concurrency`` jobs run at once, and at most
``limits[kind]`` of one kind. The worker asks the backend only for the kinds
that have a free slot.

**An attempt.** The worker makes the job's private work directory
(``work_dir/job-<id>``, ``0700``), builds a ``WorkerJobContext`` and calls the
handler in its own task. While that runs, the worker wakes every
``progress_every`` to write the latest progress and any new log entries, and
heartbeats every ``heartbeat_every``, well inside the lease. Both writes tell
it whether someone has asked for the job to be cancelled.

**How it ends.**

- The handler returns: ``complete``, with what it returned as the result.
- The handler raises an error with ``retryable`` true (a ``PluginError`` or a
  ``BoardtapeError``; ``ConnectionError``, ``TimeoutError``, httpx's transport
  errors and SQLite's ``database is locked`` count too, see ``is_retryable``):
  ``fail`` with ``retry_at`` from the backoff, so the job runs again until it
  has used its attempts (REL-2).
- It raises any other error: ``fail`` with no ``retry_at``, so the job stays
  failed until the operator retries it.
- A cancel was asked for: the worker sets the context's ``cancelled`` flag and
  cancels the handler's task (ADR-0011). Once the task has ended, ``release``
  records the job as cancelled.
- The lease is lost (a heartbeat or a progress write raised
  ``LeaseLostError``): the worker cancels the handler's task and writes
  nothing more for that attempt. Someone else may be running the job.

An attempt that ends on an error also writes one line to the server log
(``jobs.failures``): an error when the job has failed for good, a warning when
it will be retried.

The work directory is removed once the job has finished (succeeded, failed or
cancelled), and kept while it will run again. The handler runs inside
``staging_as(lease.staging_tag)``, so every temp file it stages names its
attempt, and the staging sweep can tell it from a dead attempt's (PUB-10).

**Backoff.** After attempt *n* fails for a transient reason, the job waits
``first * factor ** (n - 1)``, at most ``longest``, less a random part of up to
``jitter`` of it, so that jobs that failed together do not all retry together.
A ``RateLimitedError`` that says how long to wait makes the wait at least that,
as does a core error with a ``retry_after_ms`` (the notify job's).
With the defaults: about 30 s, 1 min, 2 min and 4 min between five attempts.

**Shutdown (REL-3).** ``stop(grace)`` stops leasing at once, gives running jobs
``grace`` to finish, then cancels the rest and ``release``s their leases, so
they run again on the next start without losing an attempt. A job that does not
stop within ``cancel_wait`` of being cancelled is left behind; its lease runs
out, and the next worker reclaims it (REL-1).

**Time** comes from ``clock``: its call returns the time, aware, and its
``sleep`` waits. Tests pass a fake clock and drive it by hand; give the backend
the same one.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import os
import random
import shutil
import socket
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Protocol

import httpx

from boardtape.db.engine import is_write_lock_error
from boardtape.db.models import JobStatus
from boardtape.errors import BoardtapeError, CodedError
from boardtape.private_files import make_private_dir
from boardtape.storage.atomic import staging_as
from boardtape_sdk import JobContext, RateLimitedError

from .backend import DEFAULT_LEASE, JobBackend, JobRecord, Lease, LeasedJob, LeaseLostError
from .context import JobLogWriter, WorkerJobContext, logging_as_job
from .failures import log_failed, log_retrying
from .redact import RedactingFilter

logger = logging.getLogger(__name__)
# Its lines may carry a job's traceback, whose text can hold anything (SEC-7).
logger.addFilter(RedactingFilter())

#: What runs a job of one kind. It returns the job's result, or None.
JobHandler = Callable[[JobRecord, JobContext], Awaitable[Mapping[str, Any] | None]]

#: How long running jobs get to finish on a clean shutdown, unless told otherwise.
DEFAULT_GRACE: Final = dt.timedelta(seconds=10)
#: How long a cancelled job gets to stop before the worker leaves it behind.
DEFAULT_CANCEL_WAIT: Final = dt.timedelta(seconds=10)

#: The statuses after which a job will not run again unless the operator retries it.
FINISHED_STATUSES: Final = frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED})

#: How long one wait lasts when the worker waits only for a task to end.
_LONG_WAIT: Final = 3600.0

#: Errors without a code that are still worth retrying: the network or a timeout.
#: Not all of them: ask ``is_retryable``.
_TRANSIENT_ERRORS: Final = (ConnectionError, TimeoutError, httpx.TransportError)


# --------------------------------------------------------------------------- time


class Clock(Protocol):
    """The time, and a way to wait. ``DatabaseJobBackend`` takes the same callable."""

    def __call__(self) -> dt.datetime: ...

    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """The real clock: ``datetime.now(UTC)`` and ``asyncio.sleep``."""

    def __call__(self) -> dt.datetime:
        return dt.datetime.now(dt.UTC)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


SYSTEM_CLOCK: Final = SystemClock()


# --------------------------------------------------------------------------- errors


def is_retryable(exc: BaseException) -> bool:
    """Whether a job that stopped on ``exc`` runs again, if it has an attempt left (REL-2).

    An error with a code says so itself. A handler that acts on its own final
    failure, as a pipeline step does, must ask this too, so that it agrees with
    the worker on which failure is final.
    """
    if isinstance(exc, CodedError):
        return exc.retryable
    return isinstance(exc, _TRANSIENT_ERRORS) or is_write_lock_error(exc)


class UnexpectedJobError(BoardtapeError):
    """A job stopped on an error that carries no code: usually a bug in its handler.

    Only the exception's type is stored. Its text may hold anything, a secret
    included, so it goes to the server log only.
    """

    code = "job.unexpected_error"

    @classmethod
    def of(cls, exc: BaseException) -> UnexpectedJobError:
        retryable = is_retryable(exc)
        return cls(
            f"The job stopped on an unexpected error ({type(exc).__name__}).",
            hint=(
                "It will be retried."
                if retryable
                else "Retry the job. If it fails again, check the server's log."
            ),
            retryable=retryable,
        )


class JobInterruptedError(BoardtapeError):
    """The job's task was cancelled, but not by the worker."""

    code = "job.interrupted"
    retryable = True


class WorkdirError(BoardtapeError):
    """The job's work directory could not be created."""

    code = "job.workdir_unavailable"
    retryable = True


class InvalidResultError(BoardtapeError):
    """A handler returned something other than a mapping or None."""

    code = "job.invalid_result"


# --------------------------------------------------------------------------- backoff


@dataclass(frozen=True, slots=True)
class Backoff:
    """How long a job waits after a transient failure (REL-2). See the module docstring."""

    first: dt.timedelta = dt.timedelta(seconds=30)
    factor: float = 2.0
    longest: dt.timedelta = dt.timedelta(minutes=30)
    jitter: float = 0.2

    def __post_init__(self) -> None:
        if self.first <= dt.timedelta(0) or self.longest < self.first:
            raise ValueError("first must be positive and longest at least first")
        if self.factor < 1 or not 0 <= self.jitter < 1:
            raise ValueError("factor must be at least 1 and jitter within [0, 1)")

    def delay(self, attempt: int, *, error: object = None, draw: float = 0.0) -> dt.timedelta:
        """The wait after attempt ``attempt`` (from 1) failed with ``error``.

        ``draw`` is a random number in [0, 1): the jitter's share taken off.
        """
        exponent = max(0, attempt - 1)
        seconds = min(
            self.longest.total_seconds(), self.first.total_seconds() * self.factor**exponent
        )
        seconds *= 1 - self.jitter * draw
        retry_after = _retry_after_ms(error)
        if retry_after is not None:
            seconds = max(seconds, retry_after / 1000)
        return dt.timedelta(seconds=seconds)


def _retry_after_ms(error: object) -> int | None:
    """How long ``error`` asks to wait: a ``RateLimitedError``'s, or a core error's that says.

    The notify job's ``NotifyFailed`` carries the longest wait a player asked
    for (``NotifyResult.retry_after_ms``, PLY-2).
    """
    if isinstance(error, RateLimitedError | BoardtapeError):
        value = getattr(error, "retry_after_ms", None)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


# --------------------------------------------------------------------------- the worker


class WorkerState(StrEnum):
    NEW = "new"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


class _StopReason(StrEnum):
    CANCEL = "cancel"  # someone cancelled the job
    SHUTDOWN = "shutdown"  # the worker is stopping
    LOST = "lost"  # the lease is gone


class _Attempt:
    """One attempt in progress: its lease, its context and the handler's task."""

    def __init__(self, leased: LeasedJob, context: WorkerJobContext) -> None:
        self.job = leased.job
        self.lease: Lease = leased.lease
        self.context = context
        self.handler_task: asyncio.Task[Mapping[str, Any] | None] | None = None
        self.stop_reason: _StopReason | None = None

    def stop(self, reason: _StopReason) -> None:
        """Set the context's flag and cancel the handler's task, once."""
        if self.stop_reason is None:
            self.stop_reason = reason
        self.context.request_cancel()
        if self.handler_task is not None and not self.handler_task.done():
            self.handler_task.cancel()


def _default_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class Worker:
    """Runs jobs from ``backend`` with ``handlers``, one task per job.

    Call :meth:`start` once the event loop runs, and :meth:`stop` on shutdown.
    :meth:`notify` wakes it when a job has just been queued, so it need not
    wait for its next poll.

    ``http`` is the client jobs get as ``context.http``; without one, the
    worker makes one on start and closes it on stop. ``owner`` names this
    worker in each lease's token (default ``<host name>:<pid>``).
    """

    def __init__(
        self,
        backend: JobBackend,
        handlers: Mapping[str, JobHandler],
        *,
        work_dir: Path,
        write_log: JobLogWriter,
        http: httpx.AsyncClient | None = None,
        clock: Clock = SYSTEM_CLOCK,
        concurrency: int = 4,
        limits: Mapping[str, int] | None = None,
        owner: str | None = None,
        lease_for: dt.timedelta = DEFAULT_LEASE,
        heartbeat_every: dt.timedelta | None = None,
        progress_every: dt.timedelta = dt.timedelta(seconds=1),
        poll_every: dt.timedelta = dt.timedelta(seconds=2),
        backoff: Backoff | None = None,
        draw: Callable[[], float] = random.random,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        limits = dict(limits or {})
        if any(limit < 1 for limit in limits.values()):
            raise ValueError("every limit must be at least 1")
        if lease_for <= dt.timedelta(0):
            raise ValueError("lease_for must be positive")
        heartbeat_every = heartbeat_every or min(lease_for / 3, dt.timedelta(seconds=5))
        if not dt.timedelta(0) < heartbeat_every < lease_for:
            raise ValueError("heartbeat_every must be positive and shorter than lease_for")
        if progress_every <= dt.timedelta(0) or poll_every <= dt.timedelta(0):
            raise ValueError("progress_every and poll_every must be positive")
        self._backend = backend
        self._handlers = dict(handlers)
        self._work_dir = work_dir
        self._write_log = write_log
        self._http = http
        self._own_http = http is None
        self._clock = clock
        self._concurrency = concurrency
        self._limits = limits
        self._owner = owner or _default_owner()
        self._lease_for = lease_for
        self._heartbeat_every = heartbeat_every
        self._tick = min(progress_every, heartbeat_every).total_seconds()
        self._poll = poll_every.total_seconds()
        self._backoff = backoff or Backoff()
        self._draw = draw
        self._state = WorkerState.NEW
        self._wake = asyncio.Event()
        self._loop_task: asyncio.Task[None] | None = None
        self._attempts: dict[asyncio.Task[None], _Attempt] = {}
        self._by_kind: Counter[str] = Counter()

    # ------------------------------------------------------------- surface

    @property
    def state(self) -> WorkerState:
        return self._state

    @property
    def owner(self) -> str:
        return self._owner

    @property
    def running(self) -> frozenset[int]:
        """The ids of the jobs this worker is running now."""
        return frozenset(attempt.job.id for attempt in self._attempts.values())

    async def start(self) -> None:
        """Start leasing. Call once; a stopped worker does not start again."""
        if self._state is not WorkerState.NEW:
            raise RuntimeError(f"the worker is {self._state}; it starts only once")
        make_private_dir(self._work_dir)
        if self._http is None:
            self._http = httpx.AsyncClient()
        self._state = WorkerState.RUNNING
        self._loop_task = asyncio.create_task(self._lease_loop(), name="boardtape-worker")

    def notify(self) -> None:
        """Look for a job now rather than at the next poll."""
        self._wake.set()

    async def stop(
        self,
        grace: dt.timedelta = DEFAULT_GRACE,
        *,
        cancel_wait: dt.timedelta = DEFAULT_CANCEL_WAIT,
    ) -> None:
        """Stop leasing, give running jobs ``grace``, then cancel and release them (REL-3)."""
        if self._state is WorkerState.NEW:
            self._state = WorkerState.STOPPED
            return
        if self._state is not WorkerState.RUNNING:
            return
        self._state = WorkerState.STOPPING
        self._wake.set()
        if self._loop_task is not None:
            (outcome,) = await asyncio.gather(self._loop_task, return_exceptions=True)
            if isinstance(outcome, Exception):
                logger.error(
                    "the worker's lease loop had stopped on an error",
                    exc_info=(type(outcome), outcome, outcome.__traceback__),
                )
        if not await self._wait_for_attempts(grace):
            for attempt in self._attempts.values():
                attempt.stop(_StopReason.SHUTDOWN)
            if not await self._wait_for_attempts(cancel_wait):
                left = sorted(attempt.job.id for attempt in self._attempts.values())
                logger.error(
                    "jobs %s did not stop within %s of being cancelled; their leases will "
                    "run out and the next worker will take them",
                    left,
                    cancel_wait,
                )
                # Stop watching them; their handlers' tasks are left to end on their own.
                abandoned = list(self._attempts)
                for task in abandoned:
                    task.cancel()
                await asyncio.gather(*abandoned, return_exceptions=True)
        if self._own_http and self._http is not None:
            await self._http.aclose()
        self._state = WorkerState.STOPPED

    # ------------------------------------------------------------- waiting

    async def _wait(
        self,
        seconds: float,
        *,
        events: Iterable[asyncio.Event] = (),
        tasks: Iterable[asyncio.Future[Any]] = (),
    ) -> None:
        """Wait ``seconds`` on the clock, or until an event is set or a task is done.

        The tasks are only watched, never cancelled.
        """
        tasks = list(tasks)
        if any(task.done() for task in tasks):
            return
        mine: list[asyncio.Future[Any]] = [asyncio.ensure_future(self._clock.sleep(seconds))]
        mine += [asyncio.ensure_future(event.wait()) for event in events]
        try:
            await asyncio.wait([*mine, *tasks], return_when=asyncio.FIRST_COMPLETED)
        finally:
            for future in mine:
                future.cancel()
            await asyncio.gather(*mine, return_exceptions=True)

    async def _wait_for_attempts(self, limit: dt.timedelta) -> bool:
        """Wait up to ``limit`` for every running attempt to end. True if they all did."""
        if not self._attempts:
            return True
        everything = asyncio.ensure_future(asyncio.wait(list(self._attempts)))
        try:
            await self._wait(limit.total_seconds(), tasks=[everything])
        finally:
            everything.cancel()
            await asyncio.gather(everything, return_exceptions=True)
        return not self._attempts

    # ------------------------------------------------------------- leasing

    def _free_kinds(self) -> list[str]:
        if len(self._attempts) >= self._concurrency:
            return []
        return sorted(
            kind
            for kind in self._handlers
            if self._by_kind[kind] < self._limits.get(kind, self._concurrency)
        )

    async def _lease_loop(self) -> None:
        while self._state is WorkerState.RUNNING:
            self._wake.clear()
            kinds = self._free_kinds()
            if kinds:
                try:
                    leased = await self._backend.lease(
                        self._owner, kinds=kinds, lease_for=self._lease_for
                    )
                except Exception:
                    logger.exception("leasing a job failed; trying again shortly")
                    leased = None
                if leased is not None:
                    if self._state is not WorkerState.RUNNING:
                        # stop() came while the lease was on its way: give it back.
                        with contextlib.suppress(Exception):
                            await self._backend.release(leased.lease)
                        return
                    self._spawn(leased)
                    continue
            await self._wait(self._poll, events=[self._wake])

    def _spawn(self, leased: LeasedJob) -> None:
        job = leased.job
        context = WorkerJobContext(
            job_id=job.id,
            library_id=job.library_id,
            attempt=leased.lease.attempt,
            workdir=self._work_dir / f"job-{job.id}",
            http=self._http_client,
            clock=self._clock,
        )
        attempt = _Attempt(leased, context)
        with logging_as_job(job.id):  # the task and its callback keep this context
            task = asyncio.create_task(self._run(attempt), name=f"boardtape-job-{job.id}")
            task.add_done_callback(self._ended)
        self._attempts[task] = attempt
        self._by_kind[job.kind] += 1

    def _ended(self, task: asyncio.Task[None]) -> None:
        attempt = self._attempts.pop(task)
        self._by_kind[attempt.job.kind] -= 1
        self._wake.set()
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error(
                "the worker failed while running job %s",
                attempt.job.id,
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    @property
    def _http_client(self) -> httpx.AsyncClient:
        assert self._http is not None, "start() makes the client"
        return self._http

    # ------------------------------------------------------------- one attempt

    async def _run(self, attempt: _Attempt) -> None:
        job, context = attempt.job, attempt.context
        try:
            make_private_dir(context.workdir)
        except OSError as exc:
            error = WorkdirError(
                "The job's work directory could not be created.",
                hint="Check that the work directory is writable and the disk is not full.",
            )
            await self._finish(attempt, error=error, cause=exc)  # the server log gets its path
            return
        handler = self._handlers[job.kind]
        attempt.handler_task = asyncio.create_task(
            self._call(handler, job, context, attempt.lease.staging_tag),
            name=f"boardtape-job-{job.id}-handler",
        )
        if not await self._watch(attempt):
            return  # the lease is lost: write nothing more
        task = attempt.handler_task
        if task.cancelled() or isinstance(task.exception(), asyncio.CancelledError):
            if attempt.stop_reason is not None:
                await self._finish(attempt, release=True)
            else:
                await self._finish(
                    attempt,
                    error=JobInterruptedError(
                        "The job was interrupted.", hint="It will be retried."
                    ),
                )
            return
        exc = task.exception()
        if exc is None:
            result = task.result()
            if result is not None and not isinstance(result, Mapping):
                error = InvalidResultError(
                    f"The job's handler returned a {type(result).__name__}, not a mapping.",
                    hint="This is a bug in the plugin that runs the job.",
                )
                await self._finish(attempt, error=error)
            else:
                await self._finish(attempt, result=result)
            return
        if isinstance(exc, CodedError):
            await self._finish(attempt, error=exc, cause=exc)
        else:
            # Its traceback goes to the server log with the line for the attempt's end.
            await self._finish(attempt, error=UnexpectedJobError.of(exc), cause=exc)

    @staticmethod
    async def _call(
        handler: JobHandler, job: JobRecord, context: WorkerJobContext, tag: str
    ) -> Mapping[str, Any] | None:
        # The handler's own task: the owner reaches nothing but this attempt.
        with staging_as(tag):
            return await handler(job, context)

    async def _watch(self, attempt: _Attempt) -> bool:
        """Keep the lease and write progress until the handler ends.

        Returns False if the lease was lost; the handler has then ended too.
        """
        task = attempt.handler_task
        assert task is not None
        next_heartbeat = self._clock() + self._heartbeat_every
        while not task.done():
            await self._wait(self._tick, tasks=[task])
            if task.done():
                break
            try:
                await self._flush(attempt)
                if self._clock() >= next_heartbeat:
                    attempt.lease = await self._backend.heartbeat(
                        attempt.lease, lease_for=self._lease_for
                    )
                    next_heartbeat = self._clock() + self._heartbeat_every
            except LeaseLostError:
                await self._abandon(attempt)
                return False
            except Exception:
                logger.exception("job %s: keeping its lease failed", attempt.job.id)
                if self._clock() >= attempt.lease.expires_at:
                    await self._abandon(attempt)
                    return False
            if attempt.lease.cancel_requested:
                attempt.stop(_StopReason.CANCEL)
        return True

    async def _abandon(self, attempt: _Attempt) -> None:
        """Stop a handler whose lease is gone, and drop what it reported.

        The attempt keeps its slot until the handler has ended, so this worker
        never runs a second copy of the job beside one that ignores its cancel.
        The handler is only watched, never awaited: ``stop`` can still end the
        attempt by cancelling it.
        """
        logger.warning(
            "job %s: attempt %s lost its lease; stopping it without writing anything more",
            attempt.job.id,
            attempt.lease.attempt,
        )
        attempt.stop(_StopReason.LOST)
        task = attempt.handler_task
        assert task is not None
        while not task.done():
            await self._wait(_LONG_WAIT, tasks=[task])
        attempt.context.take_log()

    async def _flush(self, attempt: _Attempt) -> None:
        """Write the latest progress and the new log entries. Raises ``LeaseLostError``."""
        progress = attempt.context.take_progress()
        if progress is not None:
            attempt.lease = await self._backend.progress(attempt.lease, progress)
        entries = attempt.context.take_log()
        if entries:
            try:
                await self._write_log(entries)
            except Exception:
                logger.exception(
                    "job %s: writing %d log entries failed", attempt.job.id, len(entries)
                )

    async def _finish(
        self,
        attempt: _Attempt,
        *,
        result: Mapping[str, Any] | None = None,
        error: CodedError | None = None,
        cause: BaseException | None = None,
        release: bool = False,
    ) -> None:
        """Record how the attempt ended: complete, fail (retrying if that may help) or release.

        ``cause`` is what the attempt stopped on: ``error`` itself, or the
        exception it stands for, whose traceback the server log then gets.
        """
        job, lease, context = attempt.job, attempt.lease, attempt.context
        retry_at: dt.datetime | None = None
        retry_in = ""
        if error is not None:
            context.add_log("error", error.message, code=error.code, hint=error.hint)
            if error.retryable and lease.attempt < job.max_attempts:
                delay = self._backoff.delay(lease.attempt, error=cause, draw=self._draw())
                retry_at = self._clock() + delay
                retry_in = _seconds(delay)
                context.add_log(
                    "info",
                    f"Attempt {lease.attempt} of {job.max_attempts} failed; "
                    f"retrying in {retry_in}.",
                )
        traceback = cause if cause is not None and cause is not error else None
        try:
            await self._flush(attempt)
            lease = attempt.lease
            if release:
                status = await self._backend.release(lease)
            elif error is not None:
                status = await self._backend.fail(lease, error, retry_at=retry_at)
            else:
                status = await self._backend.complete(lease, result)
        except LeaseLostError:
            logger.warning(
                "job %s: attempt %s lost its lease before it could record its end",
                job.id,
                lease.attempt,
                exc_info=_exc_info(traceback),
            )
            return
        except Exception:
            logger.exception(
                "job %s: recording the end of attempt %s failed; the lease will run out "
                "and the job will be taken again",
                job.id,
                lease.attempt,
            )
            if traceback is not None:
                logger.warning(
                    "job %s: attempt %s had stopped on an unexpected error",
                    job.id,
                    lease.attempt,
                    exc_info=_exc_info(traceback),
                )
            return
        if error is not None:
            _log_end(job, lease, status, error, retry_in=retry_in, traceback=traceback)
        if status in FINISHED_STATUSES:
            await asyncio.to_thread(shutil.rmtree, context.workdir, ignore_errors=True)


def _log_end(
    job: JobRecord,
    lease: Lease,
    status: str,
    error: CodedError,
    *,
    retry_in: str,
    traceback: BaseException | None,
) -> None:
    """The server log's line for an attempt that ended on ``error`` (``jobs.failures``).

    Nothing for a job that ended cancelled: it was asked to stop, and did.
    """
    if status == JobStatus.FAILED:
        log_failed(job.id, job.kind, error.code, error.message, cause=traceback)
    elif status == JobStatus.QUEUED:
        log_retrying(
            job.id,
            job.kind,
            attempt=lease.attempt,
            max_attempts=job.max_attempts,
            retry_in=retry_in,
            code=error.code,
            message=error.message,
            cause=traceback,
        )


def _exc_info(
    exc: BaseException | None,
) -> tuple[type[BaseException], BaseException, TracebackType | None] | None:
    return None if exc is None else (type(exc), exc, exc.__traceback__)


def _seconds(delay: dt.timedelta) -> str:
    seconds = round(delay.total_seconds())
    if seconds < 120:
        return f"{seconds} seconds" if seconds != 1 else "1 second"
    return f"{round(seconds / 60)} minutes"


__all__ = [
    "DEFAULT_CANCEL_WAIT",
    "DEFAULT_GRACE",
    "SYSTEM_CLOCK",
    "Backoff",
    "Clock",
    "InvalidResultError",
    "JobHandler",
    "JobInterruptedError",
    "SystemClock",
    "UnexpectedJobError",
    "WorkdirError",
    "Worker",
    "WorkerState",
    "is_retryable",
]

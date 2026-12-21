# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The job context the worker hands to a job, and the job log it fills (ADR-0011).

``WorkerJobContext`` is the core's implementation of the SDK's ``JobContext``,
for one attempt at one job. Everything a job reports through it is kept in
memory and returns at once; the worker takes it from there at its own pace:

- ``progress()`` keeps only the latest report. The worker writes it at most
  once a second or so, however often the job calls (PERF-2).
- ``emit_warning()`` and every record sent to ``log`` become job log entries,
  which the worker writes in batches through ``write_job_log``. A record is
  redacted before any handler sees it, so the server log, which the job's
  logger propagates to, gets the redacted text too.
- ``cancelled`` turns true once the worker has been asked to stop the job,
  just before it cancels the task running it.

The context holds no secrets, and no way to reach them: a plugin reads its
secrets from its ``PluginContext`` (ADR-0011).

``write_job_log`` is the one place the core writes ``job_logs`` rows, and it
redacts every message and hint on the way in (``boardtape.jobs.redact``,
ACT-3, SEC-7). The context also redacts each entry before it clips it to
``MAX_LOG_MESSAGE``, so that a clip cannot cut a known secret in two.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import logging
import math
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

import httpx
from sqlalchemy import Table, insert
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db.engine import immediate
from boardtape.db.models import JobLog
from boardtape.jobs.redact import REDACTOR, RedactingFilter

#: The parent of every job's logger, so a job's lines also reach the server log.
JOB_LOGGER: Final = logging.getLogger("boardtape.jobs.job")

#: The job whose events are being logged here (``logging_as_job``).
_job_logged: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "boardtape_job_logged", default=None
)


@contextmanager
def logging_as_job(job_id: int) -> Iterator[None]:
    """Give every line of the server's log written inside ``job_id`` (OPS-2).

    Whoever writes it: the worker, the pipeline, a plugin instance's logger or
    a library. It reaches the tasks started inside and ``asyncio.to_thread``,
    as context variables do, but not a thread a plugin starts by itself; the
    job's own ``log`` carries the id there too.
    """
    token = _job_logged.set(job_id)
    try:
        yield
    finally:
        _job_logged.reset(token)


def job_of(record: logging.LogRecord) -> int | None:
    """The id of the job ``record`` is about: its own logger's, or ``logging_as_job``'s."""
    job_id = getattr(record, "job_id", None)
    return job_id if isinstance(job_id, int) else _job_logged.get()


#: How many log entries an attempt holds between two writes. Past it, lines are
#: counted and dropped, and one warning says how many: a job that logs in a
#: tight loop must not fill the memory or the database.
MAX_PENDING_LOG_ENTRIES: Final = 500
#: The longest message a job log entry keeps, in characters.
MAX_LOG_MESSAGE: Final = 4000

#: The keys of a stored progress report, as ``JobContext.progress`` names them.
PROGRESS_KEYS: Final = ("fraction", "stage", "message", "done", "total")


@dataclass(frozen=True, slots=True)
class JobLogEntry:
    """One ``job_logs`` row, before it is written.

    ``level`` is a lower-case logging level name (``info``, ``warning``,
    ``error``). A warning from ``emit_warning`` carries its ``code`` and ``hint``.
    """

    job_id: int
    library_id: int | None
    attempt: int
    logged_at: dt.datetime
    level: str
    message: str
    code: str | None = None
    hint: str | None = None


#: Writes a batch of job log entries. The worker takes one of these.
JobLogWriter = Callable[[Sequence[JobLogEntry]], Awaitable[None]]


async def write_job_log(
    engine: AsyncEngine,
    entries: Sequence[JobLogEntry],
    *,
    redact: Callable[[str], str] = REDACTOR,
) -> None:
    """Write ``entries`` to ``job_logs`` in one transaction, each redacted first.

    The only writer of ``job_logs``. Every message and hint goes through
    ``redact`` before it is stored (ACT-3, SEC-7): the server's ``REDACTOR``
    unless a test passes its own.
    """
    if not entries:
        return
    rows = [
        {
            "job_id": entry.job_id,
            "library_id": entry.library_id,
            "attempt": entry.attempt,
            "logged_at": entry.logged_at,
            "level": entry.level,
            "message": redact(entry.message),
            "code": entry.code,
            "hint": None if entry.hint is None else redact(entry.hint),
        }
        for entry in entries
    ]
    async with engine.connect() as conn:
        await immediate(conn)
        async with conn.begin():
            await conn.execute(insert(cast(Table, JobLog.__table__)), rows)


def job_log_writer(engine: AsyncEngine) -> JobLogWriter:
    """A ``JobLogWriter`` that writes to ``engine``'s ``job_logs`` table."""

    async def write(entries: Sequence[JobLogEntry]) -> None:
        await write_job_log(engine, entries)

    return write


def _level_name(levelno: int) -> str:
    if levelno >= logging.ERROR:
        return "error"
    if levelno >= logging.WARNING:
        return "warning"
    if levelno >= logging.INFO:
        return "info"
    return "debug"


def _clip(text: str) -> str:
    return text if len(text) <= MAX_LOG_MESSAGE else text[: MAX_LOG_MESSAGE - 1] + "\u2026"


def _fraction(value: float | None) -> float | None:
    """``value`` within 0 to 1, or None for no value or a NaN.

    A job that miscounts should not fail for it: a progress bar is not worth
    stopping a download.
    """
    if value is None or math.isnan(value):
        return None
    return min(1.0, max(0.0, float(value)))


class _JobIdFilter(logging.Filter):
    """Marks each record of a job's logger with the job's id, for ``job_of``."""

    def __init__(self, job_id: int) -> None:
        super().__init__()
        self._job_id = job_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.job_id = self._job_id
        return True


class _ContextHandler(logging.Handler):
    """Hands each record of a job's logger to its context, as a job log entry."""

    def __init__(self, context: WorkerJobContext) -> None:
        super().__init__(level=logging.INFO)
        self._context = context

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # a bad format string in a plugin's log call
            message = str(record.msg)
        self._context._add_entry(_level_name(record.levelno), message)


class WorkerJobContext:
    """The ``JobContext`` for one attempt at one job.

    The worker creates it with the job's identity and the attempt number (the
    lease's ``attempt``, for ``job_logs.attempt``), and reads back what the job
    reported with :meth:`take_progress` and :meth:`take_log`. The methods
    without an underscore that the SDK's protocol does not name are the
    worker's: a job never calls them.
    """

    def __init__(
        self,
        *,
        job_id: int,
        library_id: int | None,
        attempt: int,
        workdir: Path,
        http: httpx.AsyncClient,
        clock: Callable[[], dt.datetime],
    ) -> None:
        self._job_id = job_id
        self._library_id = library_id
        self._attempt = attempt
        self._workdir = workdir
        self._http = http
        self._clock = clock
        self._cancelled = False
        self._progress: dict[str, Any] | None = None
        self._progress_changed = False
        self._entries: list[JobLogEntry] = []
        self._dropped = 0
        # A Logger made directly is not registered with the logging module, so
        # one per attempt does not pile up; its parent passes records on.
        self._log = logging.Logger(f"{JOB_LOGGER.name}.{job_id}", level=logging.INFO)
        self._log.parent = JOB_LOGGER
        self._log.addFilter(RedactingFilter())
        self._log.addFilter(_JobIdFilter(job_id))
        self._log.addHandler(_ContextHandler(self))

    # ------------------------------------------------------------- JobContext

    @property
    def job_id(self) -> str:
        return str(self._job_id)

    @property
    def workdir(self) -> Path:
        return self._workdir

    @property
    def log(self) -> logging.Logger:
        return self._log

    @property
    def http(self) -> httpx.AsyncClient:
        return self._http

    def progress(
        self,
        fraction: float | None = None,
        *,
        stage: str | None = None,
        message: str | None = None,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        """Keep this report as the job's latest; the worker writes it later.

        Each call replaces the whole report: a value left out is unknown, not
        the previous one.
        """
        self._progress = {
            "fraction": _fraction(fraction),
            "stage": stage,
            "message": message,
            "done": done,
            "total": total,
        }
        self._progress_changed = True

    def emit_warning(self, code: str, message: str, *, hint: str | None = None) -> None:
        self._add_entry("warning", message, code=code, hint=hint)

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    # ------------------------------------------------------------- the worker's side

    @property
    def attempt(self) -> int:
        return self._attempt

    def request_cancel(self) -> None:
        """Set ``cancelled``. The worker calls it before cancelling the job's task."""
        self._cancelled = True

    def take_progress(self) -> dict[str, Any] | None:
        """The latest report, if it changed since the last call; otherwise None."""
        if not self._progress_changed:
            return None
        self._progress_changed = False
        return self._progress

    def take_log(self) -> list[JobLogEntry]:
        """The entries recorded since the last call, oldest first."""
        entries, self._entries = self._entries, []
        if self._dropped:
            entries.append(
                self._entry(
                    "warning",
                    f"{self._dropped} log lines were left out: the job logged faster "
                    "than the log is written.",
                    code="job.log_lines_dropped",
                )
            )
            self._dropped = 0
        return entries

    def add_log(
        self, level: str, message: str, *, code: str | None = None, hint: str | None = None
    ) -> None:
        """Record an entry from the worker itself (a failure, a retry)."""
        self._add_entry(level, message, code=code, hint=hint)

    def _entry(
        self, level: str, message: str, *, code: str | None = None, hint: str | None = None
    ) -> JobLogEntry:
        return JobLogEntry(
            job_id=self._job_id,
            library_id=self._library_id,
            attempt=self._attempt,
            logged_at=self._clock(),
            level=level,
            message=_clip(REDACTOR(message)),
            code=code,
            hint=None if hint is None else _clip(REDACTOR(hint)),
        )

    def _add_entry(
        self, level: str, message: str, *, code: str | None = None, hint: str | None = None
    ) -> None:
        if len(self._entries) >= MAX_PENDING_LOG_ENTRIES:
            self._dropped += 1
            return
        self._entries.append(self._entry(level, message, code=code, hint=hint))


__all__ = [
    "JOB_LOGGER",
    "MAX_LOG_MESSAGE",
    "MAX_PENDING_LOG_ENTRIES",
    "PROGRESS_KEYS",
    "JobLogEntry",
    "JobLogWriter",
    "WorkerJobContext",
    "job_log_writer",
    "job_of",
    "logging_as_job",
    "write_job_log",
]

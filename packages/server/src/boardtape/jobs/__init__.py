# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Durable job queue behind the JobBackend protocol (ADR-0002).

``backend`` defines the protocol and its data; ``db_backend`` implements it over
the ``jobs`` table. ``scheduler`` queues the runs of the ``schedules`` table.
``worker`` runs leased jobs, and ``context`` is the job context it hands them,
with the job log it fills (ADR-0011). ``redact`` cleans that log's text before
it is stored (SEC-7), and ``retention`` removes finished jobs after 90 days
(ACT-7).
"""

from .backend import (
    ACTIVE_STATUSES,
    DEFAULT_LEASE,
    LEASED_STATUSES,
    Enqueued,
    JobBackend,
    JobNotFoundError,
    JobRecord,
    JobSpec,
    Lease,
    LeasedJob,
    LeaseExpiredError,
    LeaseLostError,
    staging_tag,
)
from .context import JobLogEntry, JobLogWriter, WorkerJobContext, job_log_writer, write_job_log
from .db_backend import DatabaseJobBackend
from .retention import JOB_RETENTION, JobRetention, remove_expired_jobs
from .scheduler import (
    DEFAULT_TICK,
    ScheduledRun,
    ScheduleInvalidError,
    Scheduler,
    next_run_after,
    upcoming_runs,
)
from .worker import Backoff, Clock, JobHandler, SystemClock, Worker, WorkerState

__all__ = [
    "ACTIVE_STATUSES",
    "DEFAULT_LEASE",
    "DEFAULT_TICK",
    "JOB_RETENTION",
    "LEASED_STATUSES",
    "Backoff",
    "Clock",
    "DatabaseJobBackend",
    "Enqueued",
    "JobBackend",
    "JobHandler",
    "JobLogEntry",
    "JobLogWriter",
    "JobNotFoundError",
    "JobRecord",
    "JobRetention",
    "JobSpec",
    "Lease",
    "LeaseExpiredError",
    "LeaseLostError",
    "LeasedJob",
    "ScheduleInvalidError",
    "ScheduledRun",
    "Scheduler",
    "SystemClock",
    "Worker",
    "WorkerJobContext",
    "WorkerState",
    "job_log_writer",
    "next_run_after",
    "remove_expired_jobs",
    "staging_tag",
    "upcoming_runs",
    "write_job_log",
]

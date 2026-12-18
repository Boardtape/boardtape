# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Durable job queue behind the JobBackend protocol (ADR-0002).

``backend`` defines the protocol and its data; ``db_backend`` implements it over
the ``jobs`` table. ``worker`` runs leased jobs, and ``context`` is the job
context it hands them, with the job log it fills (ADR-0011).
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
)
from .context import JobLogEntry, JobLogWriter, WorkerJobContext, job_log_writer, write_job_log
from .db_backend import DatabaseJobBackend
from .worker import Backoff, Clock, JobHandler, SystemClock, Worker, WorkerState

__all__ = [
    "ACTIVE_STATUSES",
    "DEFAULT_LEASE",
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
    "JobSpec",
    "Lease",
    "LeaseExpiredError",
    "LeaseLostError",
    "LeasedJob",
    "SystemClock",
    "Worker",
    "WorkerJobContext",
    "WorkerState",
    "job_log_writer",
    "write_job_log",
]

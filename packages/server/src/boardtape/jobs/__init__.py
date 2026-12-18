# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Durable job queue behind the JobBackend protocol (ADR-0002).

``backend`` defines the protocol and its data; ``db_backend`` implements it over
the ``jobs`` table. ``scheduler`` queues the runs of the ``schedules`` table.
The worker comes in a later work package.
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
from .db_backend import DatabaseJobBackend
from .scheduler import (
    DEFAULT_TICK,
    ScheduledRun,
    ScheduleInvalidError,
    Scheduler,
    next_run_after,
    upcoming_runs,
)

__all__ = [
    "ACTIVE_STATUSES",
    "DEFAULT_LEASE",
    "DEFAULT_TICK",
    "LEASED_STATUSES",
    "DatabaseJobBackend",
    "Enqueued",
    "JobBackend",
    "JobNotFoundError",
    "JobRecord",
    "JobSpec",
    "Lease",
    "LeaseExpiredError",
    "LeaseLostError",
    "LeasedJob",
    "ScheduleInvalidError",
    "ScheduledRun",
    "Scheduler",
    "next_run_after",
    "upcoming_runs",
]

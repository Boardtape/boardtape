# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Durable job queue behind the JobBackend protocol (ADR-0002).

``backend`` defines the protocol and its data; ``db_backend`` implements it over
the ``jobs`` table. The worker and the scheduler come in later work packages.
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

__all__ = [
    "ACTIVE_STATUSES",
    "DEFAULT_LEASE",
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
]

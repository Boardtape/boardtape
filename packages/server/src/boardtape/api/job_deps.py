# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Route dependencies for the job machinery that ``create_app``'s lifespan starts.

The lifespan keeps one job backend, one worker and one scheduler on
``app.state`` (``job_backend``, ``worker``, ``scheduler``). A route that queues,
cancels or retries a job uses the shared backend, so that each change reaches
the event stream and a newly queued job wakes the worker::

    @router.post("/jobs/{job_id}/retry", dependencies=[require(JOBS_RETRY)])
    async def retry_job(job_id: int, backend: JobBackendDep) -> ...:
        job = await backend.retry(job_id)

A route need not call ``Worker.notify()`` after queuing through this backend:
the backend's change hook already does. Calling it again is harmless.
"""

# No ``from __future__ import annotations``: FastAPI reads the aliases below.

from typing import Annotated, cast

from fastapi import Depends, Request

from ..jobs import JobBackend, Scheduler, Worker

__all__ = [
    "JobBackendDep",
    "SchedulerDep",
    "WorkerDep",
    "get_job_backend",
    "get_scheduler",
    "get_worker",
]


def _started(request: Request, name: str) -> object:
    value = getattr(request.app.state, name, None)
    if value is None:
        raise RuntimeError(f"app.state.{name} is not set: the app's lifespan has not started")
    return value


def get_job_backend(request: Request) -> JobBackend:
    """The app's one job backend (``app.state.job_backend``)."""
    return cast(JobBackend, _started(request, "job_backend"))


def get_worker(request: Request) -> Worker:
    """The app's worker (``app.state.worker``)."""
    return cast(Worker, _started(request, "worker"))


def get_scheduler(request: Request) -> Scheduler:
    """The app's scheduler (``app.state.scheduler``)."""
    return cast(Scheduler, _started(request, "scheduler"))


JobBackendDep = Annotated[JobBackend, Depends(get_job_backend)]
WorkerDep = Annotated[Worker, Depends(get_worker)]
SchedulerDep = Annotated[Scheduler, Depends(get_scheduler)]

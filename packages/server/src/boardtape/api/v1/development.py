# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Routes for development and the browser end-to-end tests only.

- ``POST /api/v1/development/fake-jobs``: queue a fake job
  (``boardtape.jobs.fake``), which counts through its steps and then succeeds
  or fails as the body asks. The answer is the job's ``JobSummary``, the same
  shape as an item of ``GET /api/v1/jobs`` and a ``job`` event.

Every route here answers ``404 http.not_found`` unless the
``development.fake_jobs`` setting is on, which it is not by default. Like
every other route it checks its action (``DEVELOPMENT_FAKE_JOBS``) first, so
a caller who is not signed in gets ``401`` and learns nothing about the
setting.

The routes here are left out of the OpenAPI schema, whatever the setting:
``/api/v1`` is a public contract that only grows (PRD-0001 API-1, API-2), and
these are not part of it. Nothing that uses the generated client calls them;
the browser end-to-end tests call them directly.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from typing import Annotated

from fastapi import APIRouter, Request, status
from pydantic import Field

from ...auth.authorize import DEVELOPMENT_FAKE_JOBS, Actor
from ...config import Settings
from ...jobs import JobNotFoundError, JobSpec
from ...jobs.fake import FAKE_JOB_KIND, FakeJobPayload
from ..deps import require
from ..errors import NotFound
from ..job_deps import JobBackendDep
from .events import JobSummary

__all__ = ["FakeJobRequest", "router"]

router = APIRouter(prefix="/development", tags=["development"])


class FakeJobRequest(FakeJobPayload):
    """A fake job to queue: what it does, and the job it waits for, if any."""

    depends_on: int | None = Field(
        default=None, description="The id of a job this one waits for before it runs."
    )


def _no_such_route() -> NotFound:
    # The answer FastAPI gives for a path it does not have, so that with the
    # setting off the route is indistinguishable from one that does not exist.
    return NotFound()


@router.post(
    "/fake-jobs",
    operation_id="development_fake_jobs_create",
    status_code=status.HTTP_201_CREATED,
    include_in_schema=False,
)
async def create_fake_job(
    body: FakeJobRequest,
    request: Request,
    actor: Annotated[Actor, require(DEVELOPMENT_FAKE_JOBS)],
    backend: JobBackendDep,
) -> JobSummary:
    """Queue a fake job. Only while the ``development.fake_jobs`` setting is on; 404 otherwise."""
    settings: Settings = request.app.state.settings
    if not settings.development.fake_jobs:
        raise _no_such_route()
    payload = FakeJobPayload.model_validate(body.model_dump(exclude={"depends_on"}))
    try:
        enqueued = await backend.enqueue(
            JobSpec(
                kind=FAKE_JOB_KIND,
                payload=payload.model_dump(),
                depends_on=body.depends_on,
                created_by=actor.user_id,
            )
        )
    except JobNotFoundError:
        raise NotFound(
            f"There is no job {body.depends_on} to wait for.", hint="Give the id of a job."
        ) from None
    return JobSummary.of(enqueued.job)

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A fake job, for development and the browser end-to-end tests only.

It downloads nothing, writes no file and touches no library: it counts through
its steps, reporting progress and logging a line for each, and then succeeds
or fails as it was asked to. It exists so that a running ``serve`` can show
the job machinery end to end before any real job kind does (milestone M3's
exit: a job queued, watched live, cancelled, failed, retried, and kept across
a restart).

It runs only when the ``development.fake_jobs`` setting is on, which is off by
default (``boardtape.config.settings.DevelopmentSettings``): ``create_app``
then registers ``FakeJobs.run`` as the handler of ``FAKE_JOB_KIND``, and
``POST /api/v1/development/fake-jobs`` (``boardtape.api.v1.development``)
queues one. With the setting off neither exists in any form a user can reach:
the worker has no handler for the kind, and the route answers 404.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from boardtape_sdk import JobContext, PluginError

from .backend import JobRecord

__all__ = ["FAKE_FAILURE", "FAKE_JOB_KIND", "FAKE_WARNING", "FakeJobPayload", "FakeJobs"]

#: The fake job's kind. Namespaced so that no plugin's kind can be mistaken for it.
FAKE_JOB_KIND = "development.fake"
#: The code of the failure it reports when it was asked to fail.
FAKE_FAILURE = "development.fake_failure"
#: The code of the warning it logs when it was asked to warn.
FAKE_WARNING = "development.fake_warning"


class FakeJobPayload(BaseModel):
    """What a fake job does: its ``jobs.payload``. Every field has a default."""

    model_config = ConfigDict(extra="forbid")

    steps: int = Field(default=5, ge=1, le=600, description="How many steps it counts through.")
    step_seconds: float = Field(
        default=1.0,
        ge=0,
        le=10,
        description="How long each step takes. Long enough, it leaves time to cancel the job.",
    )
    fail_runs: int = Field(
        default=0,
        ge=0,
        le=100,
        description="How many of its runs fail, after their last step, before one succeeds. "
        "Counted by the running server, from its start: a retry is another run, and a "
        "restart counts from 0 again.",
    )
    warn: bool = Field(default=False, description="Log one warning on each run.")


class FakeJobs:
    """The fake job's handler, with the count of each job's runs that it keeps."""

    def __init__(self) -> None:
        self.runs: Counter[int] = Counter()

    async def run(self, job: JobRecord, context: JobContext) -> dict[str, Any]:
        """Count through the steps, then succeed or fail (see ``FakeJobPayload``)."""
        payload = FakeJobPayload.model_validate(job.payload)
        self.runs[job.id] += 1
        run = self.runs[job.id]
        if payload.warn:
            context.emit_warning(
                FAKE_WARNING,
                "The fake job logged a warning, as it was asked to.",
                hint="Nothing needs doing: it is a development job.",
            )
        for step in range(1, payload.steps + 1):
            context.progress(
                (step - 1) / payload.steps,
                stage="counting",
                message=f"Step {step} of {payload.steps}",
                done=step - 1,
                total=payload.steps,
            )
            context.log.info(
                "Fake job %d, run %d: step %d of %d.", job.id, run, step, payload.steps
            )
            await asyncio.sleep(payload.step_seconds)
        context.progress(1.0, stage="counting", done=payload.steps, total=payload.steps)
        if run <= payload.fail_runs:
            raise PluginError(
                FAKE_FAILURE,
                f"The fake job failed on run {run}, as it was asked to.",
                hint="Retry it: it succeeds once it has failed the number of runs it was given.",
                retryable=False,
            )
        return {"steps": payload.steps, "run": run}

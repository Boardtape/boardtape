# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The server log's line for a job that failed, or an attempt that will be retried (OPS-2).

A job's own log, which Activity shows, has the whole story. The server log
gets one line when an attempt at a job ends on an error, so that someone who
reads or alerts on the container's output sees it too:

- ``ERROR``, when the job has failed for good: its handler's last attempt
  failed, or its lease ran out on its last attempt (``job.lease_expired``);
- ``WARNING``, when the attempt failed and the job will run again.

Each line names the job's id and kind, the error's code and its message. When
the error stands for one without a code (``job.unexpected_error``), the
original exception's traceback follows, and there is no other line for it.

Every line goes through ``FAILURE_LOGGER``, whose filter redacts the record
before any handler sees it (SEC-7). The server log's format then writes it on
one line, a line break in the message included.
"""

from __future__ import annotations

import logging
from types import TracebackType
from typing import Final

from .context import logging_as_job
from .redact import RedactingFilter

#: Where the lines go: one logger, so an operator can pick them out.
FAILURE_LOGGER: Final = logging.getLogger("boardtape.jobs.failure")
FAILURE_LOGGER.addFilter(RedactingFilter())


def log_failed(
    job_id: int, kind: str, code: str, message: str, *, cause: BaseException | None = None
) -> None:
    """The job has failed for good. ``cause``: an exception whose traceback the line carries."""
    with logging_as_job(job_id):
        FAILURE_LOGGER.error(
            "job %s (%s) failed: %s: %s",
            job_id,
            kind,
            code,
            message,
            exc_info=_exc_info(cause),
        )


def log_retrying(
    job_id: int,
    kind: str,
    *,
    attempt: int,
    max_attempts: int,
    retry_in: str,
    code: str,
    message: str,
    cause: BaseException | None = None,
) -> None:
    """Attempt ``attempt`` failed, and the job will run again in ``retry_in``."""
    with logging_as_job(job_id):
        FAILURE_LOGGER.warning(
            "job %s (%s): attempt %s of %s failed, retrying in %s: %s: %s",
            job_id,
            kind,
            attempt,
            max_attempts,
            retry_in,
            code,
            message,
            exc_info=_exc_info(cause),
        )


def _exc_info(
    cause: BaseException | None,
) -> tuple[type[BaseException], BaseException, TracebackType | None] | None:
    return None if cause is None else (type(cause), cause, cause.__traceback__)


__all__ = ["FAILURE_LOGGER", "log_failed", "log_retrying"]

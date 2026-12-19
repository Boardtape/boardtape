# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Each source instance's rate limit, kept by the core (ADR-0011).

A source plugin declares a ``RateLimitPolicy``, which its configuration may
tune; the core reads it from the live plugin object and keeps it, so a plugin
never has to. A *request* is one call to the remote service: here, one call to
the plugin's ``metadata`` or ``download``.

- **Pace.** Two requests to one instance start at least
  ``max(min_interval_ms, 60 s / requests_per_minute)`` apart.
- **Downloads.** At most ``max_concurrent_downloads`` downloads from one
  instance run at once; the others wait their turn.

The limits hold within one server process, which is the only one that runs
jobs on SQLite (ADR-0002). A job that waits says so in its progress.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from boardtape_sdk import JobContext, RateLimitPolicy

__all__ = ["SourceLimiter"]


@dataclass
class _Instance:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    next_at: float = 0.0
    downloads: asyncio.Semaphore | None = None
    slots: int = 0


class SourceLimiter:
    """The pace and download slots of every source instance, by instance id."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._instances: dict[int, _Instance] = {}

    def _instance(self, instance_id: int) -> _Instance:
        return self._instances.setdefault(instance_id, _Instance())

    @staticmethod
    def interval(policy: RateLimitPolicy) -> float:
        """The least time, in seconds, between the starts of two requests."""
        return max(policy.min_interval_ms / 1000, 60 / policy.requests_per_minute)

    async def pace(self, instance_id: int, policy: RateLimitPolicy, ctx: JobContext) -> None:
        """Wait until the instance may make its next request, and claim it."""
        state = self._instance(instance_id)
        async with state.lock:
            wait = state.next_at - self._clock()
            if wait > 0:
                ctx.progress(
                    stage="waiting", message="Waiting for the source's rate limit before asking it."
                )
                await self._sleep(wait)
            state.next_at = max(self._clock(), state.next_at) + self.interval(policy)

    @asynccontextmanager
    async def download(
        self, instance_id: int, policy: RateLimitPolicy, ctx: JobContext
    ) -> AsyncIterator[None]:
        """Hold one of the instance's download slots, then pace the request."""
        state = self._instance(instance_id)
        slots = policy.max_concurrent_downloads
        if state.downloads is None or state.slots != slots:
            # A reconfigured instance gets its new number of slots; downloads
            # already running keep the old semaphore until they end.
            state.downloads, state.slots = asyncio.Semaphore(slots), slots
        semaphore = state.downloads
        if semaphore.locked():
            ctx.progress(
                stage="waiting",
                message="Waiting for another download from this source to finish.",
            )
        async with semaphore:
            await self.pace(instance_id, policy, ctx)
            yield

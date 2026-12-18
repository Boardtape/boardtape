# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""In-process job events: what the live Activity stream reads (ADR-0002, work package 3.3).

Phase 1 runs the worker in the server's process, so a job's change reaches
the event stream through memory, not the database: ``DatabaseJobBackend``
calls its change hook once a write has committed, the hook is
``EventBus.job_changed``, and every open stream holds a ``Subscription``. A
stream therefore needs no database connection to wait for news, however many
are open (ACT-4), and an event reaches it as soon as the write commits
(PERF-1). PostgreSQL's ``LISTEN/NOTIFY``, for workers in other processes, is
Phase 2's.

**What a subscriber sees.** Every event published after it subscribed, in
order, until it leaves. Nothing is stored: an event published while no one is
subscribed is gone, and a subscriber that joins later learns the state from a
snapshot (the job routes), not from history. A subscriber that falls more than
``buffer`` events behind is marked ``lagged`` and gets nothing more: it must
start again from a snapshot.

**Threads.** ``publish`` and the subscriptions belong to the event loop that
runs the server; call them from it, not from a worker thread. The backend
calls its hook on the loop that ran the write, which is that loop.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .backend import JobRecord

__all__ = ["DEFAULT_BUFFER", "Event", "EventBus", "JobChanged", "Subscription"]

#: How many events a subscriber may fall behind before it is marked lagged.
DEFAULT_BUFFER = 1000


@dataclass(frozen=True, slots=True)
class JobChanged:
    """A job's state just after a write to it committed."""

    job: JobRecord


#: Every kind of event the bus carries. Phase 1 has one.
type Event = JobChanged


class Subscription:
    """One subscriber's queue of events, from ``EventBus.subscribe``."""

    def __init__(self, buffer: int) -> None:
        self._buffer = buffer
        self._items: deque[Event] = deque()
        self._ready = asyncio.Event()
        self._lagged = False
        self._closed = False

    @property
    def lagged(self) -> bool:
        """True once more than ``buffer`` events waited here: the rest were dropped."""
        return self._lagged

    @property
    def closed(self) -> bool:
        """True once the bus has closed: nothing more will come."""
        return self._closed

    def drain(self) -> list[Event]:
        """The events waiting here, oldest first, which are then gone from the queue."""
        items = list(self._items)
        self._items.clear()
        if not (self._lagged or self._closed):
            self._ready.clear()
        return items

    async def wait(self) -> None:
        """Return once an event is waiting, or the subscription is lagged or closed."""
        await self._ready.wait()

    def _put(self, event: Event) -> None:
        if self._lagged or self._closed:
            return
        if len(self._items) >= self._buffer:
            self._lagged = True
            self._items.clear()
        else:
            self._items.append(event)
        self._ready.set()

    def _close(self) -> None:
        self._closed = True
        self._ready.set()


class EventBus:
    """Fans each published event out to every current subscriber. Never blocks."""

    def __init__(self, *, buffer: int = DEFAULT_BUFFER) -> None:
        if buffer < 1:
            raise ValueError("buffer must be at least 1")
        self._buffer = buffer
        self._subscriptions: set[Subscription] = set()
        self._closed = False

    @property
    def subscribers(self) -> int:
        """How many subscriptions are open."""
        return len(self._subscriptions)

    def publish(self, event: Event) -> None:
        """Give ``event`` to every subscriber. After ``close`` it does nothing."""
        for subscription in tuple(self._subscriptions):
            subscription._put(event)

    def job_changed(self, job: JobRecord) -> None:
        """Publish ``JobChanged(job)``: ``DatabaseJobBackend``'s ``on_change`` hook."""
        self.publish(JobChanged(job))

    @contextmanager
    def subscribe(self) -> Iterator[Subscription]:
        """A subscription for the length of the ``with`` block. Closed at once after ``close``."""
        subscription = Subscription(self._buffer)
        if self._closed:
            subscription._close()
        self._subscriptions.add(subscription)
        try:
            yield subscription
        finally:
            self._subscriptions.discard(subscription)

    def close(self) -> None:
        """Close every subscription, and every later one: for shutting the server down."""
        self._closed = True
        for subscription in tuple(self._subscriptions):
            subscription._close()

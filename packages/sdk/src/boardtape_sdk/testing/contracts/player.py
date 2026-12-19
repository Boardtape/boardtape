# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""PlayerAdapter contract: behaviour every player plugin must share.

A subclass overrides the async :meth:`PlayerAdapterContract.make_player` hook. The
player talks to its media server through the ``PluginContext`` it is built with,
or ``ctx.http`` during ``notify``: give it an ``httpx.AsyncClient`` on an
``httpx.MockTransport`` that answers as the server would. To check how it reports
a server that is down, also override :meth:`make_unreachable_player`.

What the suite checks, beyond the protocol's names:

- ``wants`` is sync, and returns the same stored-safe conventions every time;
- ``notify`` delivers :meth:`sample_changes` as one batch and one at a time,
  without changing the sequence it was given;
- ``notify`` delivers an empty batch, which is a test notification (PLY-7);
- a player whose server is down reports ``delivered=False`` with
  ``retryable=True`` instead of raising.
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from ...context import JobContext
from ...models import DeliveryConventions, NotifyResult, PublishedChange, PublishedEvent
from ...protocols import PlayerAdapter
from ._base import assert_stored, check_plugin_base, job_context, refuse_fixture_override

#: The storage instance id :data:`SAMPLE_CHANGES` name.
SAMPLE_STORAGE_ID = "contract-storage"
#: One change of each kind, with synthetic storage keys.
SAMPLE_CHANGES = (
    PublishedChange(
        event=PublishedEvent.CREATED,
        publication_id="pub-1",
        storage_id=SAMPLE_STORAGE_ID,
        paths={
            "audio": "Synthetic Artist/2026-03-01 Opening Set/Opening Set.m4a",
            "cue": "Synthetic Artist/2026-03-01 Opening Set/Opening Set.cue",
            "cover": "Synthetic Artist/2026-03-01 Opening Set/cover.jpg",
        },
    ),
    PublishedChange(
        event=PublishedEvent.UPDATED,
        publication_id="pub-1",
        storage_id=SAMPLE_STORAGE_ID,
        paths={"audio": "Synthetic Artist/2026-03-01 Opening Set/Opening Set.m4a"},
    ),
    PublishedChange(
        event=PublishedEvent.MOVED,
        publication_id="pub-2",
        storage_id=SAMPLE_STORAGE_ID,
        paths={"audio": "Synthetic Artist/2026-03-02 Warm-up Set/Warm-up Set.m4a"},
        previous_paths={"audio": "Unknown Artist/Warm-up Set.m4a"},
    ),
    PublishedChange(
        event=PublishedEvent.DELETED,
        publication_id="pub-3",
        storage_id=SAMPLE_STORAGE_ID,
        previous_paths={"audio": "Synthetic Artist/2026-03-03 Closing Set/Closing Set.m4a"},
    ),
)


class PlayerAdapterContract:
    """Subclass in a test module and override :meth:`make_player`."""

    pytestmark = pytest.mark.asyncio

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        refuse_fixture_override(cls, "player", "make_player")

    async def make_player(self, tmp_path: Path) -> PlayerAdapter:
        """Build the player under test, with its server answering. Don't close it."""
        raise NotImplementedError(f"{type(self).__name__} must override make_player()")

    async def make_unreachable_player(self, tmp_path: Path) -> PlayerAdapter | None:
        """A player whose server is down, or None to skip that check. Don't close it."""
        return None

    def make_job_context(self, tmp_path: Path) -> JobContext:
        """The context for ``notify``; override it to give ``ctx.http`` a mock transport."""
        return job_context(tmp_path)

    def sample_changes(self) -> Sequence[PublishedChange]:
        """The changes ``notify`` is given; they name the storage ``contract-storage``."""
        return SAMPLE_CHANGES

    @pytest_asyncio.fixture
    async def player(self, tmp_path: Path) -> AsyncIterator[PlayerAdapter]:
        player = await self.make_player(tmp_path)
        try:
            yield player
        finally:
            await player.aclose()

    @pytest.fixture
    def ctx(self, tmp_path: Path) -> JobContext:
        return self.make_job_context(tmp_path)

    async def test_conforms_to_protocol(self, player: PlayerAdapter):
        await check_plugin_base(player)
        assert isinstance(player, PlayerAdapter)
        assert not inspect.iscoroutinefunction(player.wants), "wants must be sync"
        assert inspect.iscoroutinefunction(player.notify), "notify must be async"

    async def test_wants_is_stable(self, player: PlayerAdapter):
        conventions = player.wants()
        assert_stored(DeliveryConventions, conventions)
        assert player.wants() == conventions, "wants() changed between calls"

    async def test_notify_delivers_a_batch(self, player: PlayerAdapter, ctx: JobContext):
        changes = list(self.sample_changes())
        given = list(changes)
        result = await player.notify(changes, ctx)
        assert_stored(NotifyResult, result)
        assert result.delivered, f"the batch was not delivered: {result.detail}"
        assert changes == given, "notify() changed the sequence it was given"

    async def test_notify_delivers_each_change(self, player: PlayerAdapter, ctx: JobContext):
        for change in self.sample_changes():
            result = await player.notify((change,), ctx)
            assert_stored(NotifyResult, result)
            assert result.delivered, f"{change.event} was not delivered: {result.detail}"

    async def test_notify_delivers_a_test_notification(
        self, player: PlayerAdapter, ctx: JobContext
    ):
        result = await player.notify((), ctx)
        assert_stored(NotifyResult, result)
        assert result.delivered, f"the test notification was not delivered: {result.detail}"

    async def test_an_unreachable_server_is_retryable(self, tmp_path: Path, ctx: JobContext):
        player = await self.make_unreachable_player(tmp_path)
        if player is None:
            pytest.skip("make_unreachable_player() returns None")
        try:
            result = await player.notify(tuple(self.sample_changes()), ctx)
        finally:
            await player.aclose()
        assert_stored(NotifyResult, result)
        assert not result.delivered, "notify() says it delivered to a server that is down"
        assert result.retryable, "a server that is down may come back: retryable=True"

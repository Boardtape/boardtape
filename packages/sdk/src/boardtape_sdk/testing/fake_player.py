# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""A stand-in player adapter: it records what it is told instead of telling a media server."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from ..context import JobContext, PluginContext
from ..models import DeliveryConventions, HealthStatus, NotifyResult, PluginHealth, PublishedChange
from .fakes import FakePluginContext


class FakePlayerConfig(BaseModel):
    """What a :class:`FakePlayer` asks for. The default is the SDK's default conventions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    conventions: DeliveryConventions = Field(default_factory=DeliveryConventions)


class FakePlayer:
    """A reference :class:`~boardtape_sdk.PlayerAdapter`; it passes ``PlayerAdapterContract``.

    Every batch it is given is appended to :attr:`batches`. By default each
    ``notify`` is delivered; to test how the core handles a failure, append the
    results to return next to :attr:`results`, which ``notify`` takes from the front.
    """

    id: ClassVar[str] = "fake"
    version: ClassVar[str] = "0"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = FakePlayerConfig

    def __init__(
        self, config: FakePlayerConfig | None = None, context: PluginContext | None = None
    ) -> None:
        self.config = config or FakePlayerConfig()
        self.context: PluginContext = context or FakePluginContext()
        #: Every batch ``notify`` was given, in order.
        self.batches: list[tuple[PublishedChange, ...]] = []
        #: Results for the next ``notify`` calls, taken from the front; empty means delivered.
        self.results: list[NotifyResult] = []
        self.closed = False

    async def health(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.OK)

    async def aclose(self) -> None:
        self.closed = True

    def wants(self) -> DeliveryConventions:
        return self.config.conventions

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        self.batches.append(tuple(changes))
        if self.results:
            return self.results.pop(0)
        return NotifyResult(delivered=True, detail=f"recorded {len(changes)} change(s)")

    @property
    def changes(self) -> list[PublishedChange]:
        """Every change notified so far, across batches, in order."""
        return [change for batch in self.batches for change in batch]


if TYPE_CHECKING:
    # Static proof that the fake matches the protocol; pyright fails here if the
    # protocol changes and the fake doesn't follow.
    from ..protocols import PlayerAdapter

    def _conforms(player: FakePlayer) -> PlayerAdapter:
        return player

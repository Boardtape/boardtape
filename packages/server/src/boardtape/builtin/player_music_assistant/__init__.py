# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Music Assistant: debounced ``music/sync`` over its WebSocket API.

Phase 1: a stub, declared now so its entry point resolves. ``notify`` raises
``NotImplementedError``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from boardtape_sdk.context import JobContext
from boardtape_sdk.models import DeliveryConventions, NotifyResult, PublishedChange

from .._skeleton import Phase1Plugin


class MusicAssistant(Phase1Plugin):
    id: ClassVar[str] = "music_assistant"

    def wants(self) -> DeliveryConventions:
        return DeliveryConventions()

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        self._todo()

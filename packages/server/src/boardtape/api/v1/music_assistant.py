# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Finding a Music Assistant inside Home Assistant (PLY-6, work package 6.11).

- ``GET /api/v1/plugins/music-assistant/found``: in the Home Assistant app,
  the Music Assistant app that Boardtape finds there, to offer when a
  Music Assistant player is created, so that no one types its address. Its
  ``url`` goes in the player's ``url`` setting; an administrator's Music
  Assistant token is still needed. ``searched`` is false outside Home
  Assistant, where Boardtape looks nowhere and the list is always empty.
  Finding nothing is an empty list, not an error.

How and where it looks, and why that needs no Home Assistant permission, is in
``boardtape.builtin.player_music_assistant.discovery``. It asks each time, so
the answer reflects a Music Assistant started or stopped since. It holds no
database transaction while it waits (plan rule 12).

**Authorization.** ``PLUGINS_READ``, as for the other plugin reads: it is for
whoever sets up players.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ...auth.authorize import PLUGINS_READ
from ...builtin.player_music_assistant import discovery
from ...builtin.player_music_assistant.discovery import FoundMusicAssistant
from ...config import Settings
from ..deps import require

__all__ = ["FoundMusicAssistantList", "router"]

router = APIRouter(prefix="/plugins/music-assistant", tags=["plugins"])


class FoundMusicAssistantList(BaseModel):
    searched: bool = Field(
        description="Whether Boardtape looked: only when it runs as a Home Assistant app."
    )
    items: list[FoundMusicAssistant] = Field(
        description="The Music Assistant apps found: none or one."
    )


@router.get(
    "/found",
    operation_id="music_assistant_find",
    dependencies=[require(PLUGINS_READ)],
)
async def find_music_assistant(request: Request) -> FoundMusicAssistantList:
    """The Music Assistant app in this Home Assistant, to offer without its address (PLY-6)."""
    settings: Settings = request.app.state.settings
    if not settings.home_assistant.enabled:
        return FoundMusicAssistantList(searched=False, items=[])
    return FoundMusicAssistantList(searched=True, items=await discovery.find_in_home_assistant())

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The boot-time settings, read-only (CFG-2, SEC-7).

- ``GET /api/v1/settings``: every setting the server started with, with its
  value and where that came from: an option of ``serve``, the environment, a Docker secret,
  ``config.yaml`` or Boardtape's default. A secret one says only whether it is
  set, and a password in a URL is replaced (``boardtape.config.effective``).

Nothing here changes one: they are set outside Boardtape, and read when it
starts. The settings a person edits in the UI are in the database, behind
routes of their own.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ...auth.authorize import SETTINGS_READ
from ...config.effective import effective_settings
from ..deps import require

router = APIRouter(prefix="/settings", tags=["settings"])


class BootSetting(BaseModel):
    """A boot-time setting in effect, and where it came from."""

    name: str = Field(description="Its name in config.yaml, dotted: `server.port`.")
    environment_variable: str = Field(description="The environment variable that sets it.")
    value: Any = Field(
        description="The value in effect, with any password in a URL replaced; null when it has "
        "none, and always null for a secret."
    )
    secret: bool = Field(description="Whether it is a secret, whose value is never sent.")
    is_set: bool = Field(description="Whether it has a value.")
    origin: str = Field(
        description="command_line, environment, secret_file, config_file or default; override "
        "when the program that started the server gave it. More values may be added."
    )
    origin_name: str | None = Field(
        description="The option, environment variable or file it came from; null for a default."
    )


class BootSettingList(BaseModel):
    items: list[BootSetting]


@router.get("", operation_id="settings_list", dependencies=[require(SETTINGS_READ)])
async def list_settings(request: Request) -> BootSettingList:
    """The boot-time settings in effect, and where each came from (CFG-2)."""
    state = request.app.state
    return BootSettingList(
        items=[
            BootSetting.model_validate(s, from_attributes=True)
            for s in effective_settings(state.settings, state.command_line)
        ]
    )

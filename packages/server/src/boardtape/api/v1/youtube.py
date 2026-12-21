# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""*Update yt-dlp now* (SRC-8, work package 7.4).

- ``POST /api/v1/plugins/youtube/yt-dlp/update``: install the newest yt-dlp
  from the Python package index under the data directory, with the newest
  PO-token plugin of the bundled plugin's major version, for every YouTube
  source. It is used once it has passed its self-test, and only while it is
  strictly newer than the bundled yt-dlp (``boardtape.builtin.source_youtube.
  override``). The answer says what happened: ``installed``, ``not_newer``
  (the index has nothing newer than the bundled yt-dlp) or ``current`` (the
  newest is already in use). A refusal changes nothing: ``409`` with
  ``yt_dlp.self_test_failed``, ``yt_dlp.needs_newer_boardtape`` or
  ``yt_dlp.update_running``, and ``502`` when the index cannot be read
  (``yt_dlp.index_unavailable``) or gives a file that does not match its hash.

It is the one route that contacts the package index, over HTTPS, and only
when an operator calls it: Boardtape never looks for a newer yt-dlp by itself
(SEC-5). The next download uses the new yt-dlp; one already running keeps the
one it started with, which is kept as the previous generation. No database
transaction is held while it downloads and tests (plan rule 12).

**Audit.** Every call is recorded as ``plugins.update_yt_dlp``, with its
outcome and versions, or with the code of its refusal.

**Authorization.** ``PLUGINS_UPDATE_YT_DLP``: it changes code the server runs,
for every YouTube source.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ...auth import audit
from ...auth.authorize import PLUGINS_UPDATE_YT_DLP, Actor
from ...builtin.source_youtube import override
from ..deps import DbSession, require
from ..errors import ApiError

__all__ = ["YtDlpUpdate", "router"]

router = APIRouter(prefix="/plugins/youtube", tags=["plugins"])

_TARGET = audit.Target("tool", override.YTDLP_PACKAGE)

_SAID = {
    "installed": "yt-dlp {used} is installed, and the next download uses it.",
    "not_newer": (
        "The newest yt-dlp, {newest}, is not newer than the one installed with Boardtape, "
        "so nothing was installed."
    ),
    "current": "yt-dlp {used} is the newest, and it is already in use.",
}


class YtDlpUpdate(BaseModel):
    outcome: Literal["installed", "not_newer", "current"] = Field(
        description="installed: a newer yt-dlp passed its self-test and is now used. "
        "not_newer: the package index has nothing newer than the bundled yt-dlp. "
        "current: the newest is already in use."
    )
    newest: str = Field(description="The newest yt-dlp release on the package index.")
    bundled: str | None = Field(description="The yt-dlp installed with Boardtape.")
    used: str | None = Field(description="The yt-dlp the next download uses.")
    replaced: str | None = Field(
        description="The yt-dlp the new one replaced, which is kept as the previous generation."
    )
    message: str = Field(description="What happened, for a person.")


@router.post("/yt-dlp/update", operation_id="youtube_update_yt_dlp")
async def update_ytdlp(
    request: Request,
    actor: Annotated[Actor, require(PLUGINS_UPDATE_YT_DLP)],
    db: DbSession,
) -> YtDlpUpdate:
    """Update yt-dlp now: the newest from the Python package index, if it is newer (SRC-8)."""
    updater: override.Updater = request.app.state.ytdlp_updater
    await db.commit()  # hold no transaction while the index answers and the self-test runs
    try:
        done = await updater.update()
    except override.UpdateError as exc:
        await audit.record(
            db,
            actor,
            PLUGINS_UPDATE_YT_DLP,
            _TARGET,
            details={"outcome": "refused", "code": exc.code},
        )
        await db.commit()
        raise ApiError(
            exc.message,
            hint=exc.hint,
            retryable=exc.retryable,
            code=exc.code,
            status_code=exc.status,
        ) from None
    await audit.record(
        db,
        actor,
        PLUGINS_UPDATE_YT_DLP,
        _TARGET,
        details={
            "outcome": done.outcome,
            "newest": done.newest,
            "bundled_version": done.bundled,
            "used": done.used,
            "replaced": done.replaced,
        },
    )
    await db.commit()
    return YtDlpUpdate(
        outcome=done.outcome,
        newest=done.newest,
        bundled=done.bundled,
        used=done.used,
        replaced=done.replaced,
        message=_SAID[done.outcome].format(used=done.used, newest=done.newest),
    )

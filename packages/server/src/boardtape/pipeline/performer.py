# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The performer a performance is credited with (PUB-5).

Until the operator edits it, a performance's performer is the active
tracklist's performer when that names one, otherwise the source's
(PRD-0001 PUB-5, revision 15). In that order:

1. *The operator's.* Set through the edit form (5.8), it is kept whatever
   happens to the tracklists or the source (``performances.performer_edited``).
   Clearing it makes it nobody's: it falls back at once to 2, then 3.
2. *The active tracklist's* (``SetlistCandidate.performer``: a 1001tracklists
   export's ``dj``, a CUE sheet's ``PERFORMER``), used exactly as the
   tracklist gives it. A back-to-back set's "DJ A b2b DJ B" stays one text:
   Boardtape neither splits nor joins names.
3. *The source's* (``performances.source_performer``): what the source's
   metadata gave at the first fetch (``ingest.source_fields``), or an
   import's folder. A performance whose source has not been fetched yet
   falls back to what its first recording's stored metadata says.

``settle_performer`` applies the rule, in the caller's writing transaction.
It runs when the active tracklist is attached or changed
(``boardtape.pipeline.tracklists``), and when a performance is planned for
publishing, so a republish for any reason brings it up to date. Nothing runs
it for every performance at once: an upgrade republishes nothing. A later
fetch of the source's metadata fills only an empty performer
(``ingest.apply_metadata``), so it never overwrites one from a tracklist or
from the operator.

A performer that changes changes the tags, the CUE sheet and, with most
layouts, the files' paths: the caller republishes
(``boardtape.pipeline.republish``), and the publish moves the files and tells
the players the old and new paths, as for any other edit.
"""

from __future__ import annotations

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import SourceMetadata, load_stored

from ..db.models import Performance, Recording, Tracklist
from .ingest import source_fields

__all__ = [
    "credited_performer",
    "settle_performer",
    "source_performer",
    "tracklist_performer",
]


async def tracklist_performer(db: AsyncSession, performance_id: int) -> str | None:
    """The active tracklist's performer, exactly as it gives it; None if it names none."""
    candidate = await db.scalar(
        select(Tracklist.candidate).where(
            Tracklist.performance_id == performance_id, Tracklist.is_active.is_(True)
        )
    )
    performer = candidate.get("performer") if isinstance(candidate, dict) else None
    return performer if isinstance(performer, str) and performer else None


async def source_performer(db: AsyncSession, performance: Performance) -> str | None:
    """The source's performer: the one kept on the performance, else its stored metadata's."""
    if performance.source_performer:
        return performance.source_performer
    stored = await db.scalar(
        select(Recording.metadata_)
        .where(Recording.performance_id == performance.id)
        .order_by(Recording.id)
        .limit(1)
    )
    if stored is None:
        return None
    try:
        metadata = load_stored(SourceMetadata, stored)
    except ValidationError:
        return None  # unreadable: as if the source gave nothing
    return source_fields(metadata)["performer"]


async def credited_performer(db: AsyncSession, performance: Performance) -> str | None:
    """The performer the operator has not set: the active tracklist's, else the source's."""
    return await tracklist_performer(db, performance.id) or await source_performer(db, performance)


async def settle_performer(db: AsyncSession, performance: Performance) -> bool:
    """Credit the performer PUB-5 calls for, unless the operator set it; whether it changed.

    Runs in the caller's writing transaction, which should hold the
    performance's row. The caller republishes when it changed.
    """
    if performance.performer_edited:
        return False
    wanted = await credited_performer(db, performance)
    if performance.performer == wanted:
        return False
    performance.performer = wanted
    await db.flush()
    return True

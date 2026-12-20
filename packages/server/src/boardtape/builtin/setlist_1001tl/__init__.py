# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""1001tracklists setlists, exported in the user's own browser by the bookmarklet.

The server never fetches 1001tracklists itself. It reads the bookmarklet's
``boardtape.tracklist/1`` documents and the older ``superset.tracklist/1``
ones (see :mod:`.parser`).
"""

from __future__ import annotations

import json
from typing import ClassVar

from boardtape_sdk import (
    EmptyImportError,
    ImportPayload,
    InvalidSetlistError,
    JobContext,
    SetlistCandidate,
    SetlistCapability,
)

from .._skeleton import BuiltinPlugin
from . import parser
from .parser import SCHEMA_IDS, TracklistError, parse_bytes, parse_tracklist


class TracklistImporter(BuiltinPlugin):
    id: ClassVar[str] = "1001tracklists"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {SetlistCapability.IMPORT, SetlistCapability.TIMED}
    )

    def accepts(self, payload: ImportPayload) -> bool:
        data = payload.data
        if data is None and payload.content is not None:
            if len(payload.content) > parser.MAX_BYTES:
                return False  # never decode an oversized upload just to sniff it
            try:
                data = json.loads(payload.content.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                return False
        return isinstance(data, dict) and data.get("schema") in SCHEMA_IDS

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        try:
            if payload.data is not None:
                return [parse_tracklist(payload.data)]
            if payload.content is not None:
                return [parse_bytes(payload.content, name=payload.filename or "tracklist")]
        except TracklistError as exc:
            raise InvalidSetlistError(
                str(exc),
                hint="Re-export the tracklist with the Boardtape bookmarklet.",
            ) from exc
        raise EmptyImportError("no tracklist content in the import")

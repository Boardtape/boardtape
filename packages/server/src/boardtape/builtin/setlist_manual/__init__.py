# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Manual setlists: a tracklist file in CUE format (ING-14).

The importer reads a file handed in as ``ImportPayload.content``: see
:mod:`.cue` for what it reads. It accepts a file named ``*.cue``, or sent as
a CUE media type, and a file of either kind that holds a ``TRACK`` line. It
never accepts a JSON document, which is the 1001tracklists importer's in
either tracklist schema, and never makes a request.

CSV, ING-14's **Could**, is not read: no column layout is set for it yet.
"""

from __future__ import annotations

import re
from typing import ClassVar, Final

from boardtape_sdk import (
    EmptyImportError,
    ImportPayload,
    InvalidSetlistError,
    JobContext,
    SetlistCandidate,
    SetlistCapability,
)

from .._skeleton import BuiltinPlugin
from .cue import MAX_BYTES, PROVIDER, CueSheetError, decode, looks_like_cue, parse_cue

__all__ = ["CUE_MEDIA_TYPES", "PROVIDER", "ManualImporter"]

#: Media types a browser or a tool may give a CUE sheet.
CUE_MEDIA_TYPES: Final = frozenset({"application/x-cue", "application/cue", "text/x-cue"})
_JSON_RE: Final = re.compile(rb"\s*[\[{]")


def _named_cue(payload: ImportPayload) -> bool:
    """Whether the file's name or media type says it is a CUE sheet."""
    name = (payload.filename or "").strip().lower()
    media_type = (payload.media_type or "").partition(";")[0].strip().lower()
    return name.endswith(".cue") or media_type in CUE_MEDIA_TYPES


class ManualImporter(BuiltinPlugin):
    id: ClassVar[str] = PROVIDER
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {SetlistCapability.IMPORT, SetlistCapability.TIMED, SetlistCapability.UNTIMED}
    )

    def accepts(self, payload: ImportPayload) -> bool:
        content = payload.content
        if content is None or payload.data is not None:
            return False
        if _JSON_RE.match(content):
            return False  # JSON: the 1001tracklists importer's
        if _named_cue(payload):
            return True  # read it, so a damaged sheet is refused in CUE terms
        if len(content) > MAX_BYTES:
            return False  # never decode an oversized upload just to sniff it
        text = decode(content)
        return text is not None and looks_like_cue(text)

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        if payload.content is None:
            raise EmptyImportError("no tracklist file in the import")
        try:
            return [parse_cue(payload.content)]
        except CueSheetError as exc:
            raise InvalidSetlistError(str(exc), hint=exc.hint) from exc

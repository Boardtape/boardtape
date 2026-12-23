# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A recording's own chapters and the timestamps in its description, as tracklists (SET-3).

The importer reads only ``ImportPayload.metadata``: the source's metadata for
the recording, which the core stored when it ingested or downloaded it. It
never makes a request. It accepts a payload that holds that metadata and
nothing else (no file, document or address), and finds in it:

- **the chapters**, when the source reports any (``SourceMetadata.chapters``),
  one entry per chapter, in order, with the list's track numbers taken off
  (see :func:`.description.drop_track_numbers`);
- **the description's timestamps**, when it has a tracklist in it: see
  :mod:`.description`.

It returns the chapters' tracklist first, then the description's. The core
runs it once for each, with the other taken out of the metadata, and stores
what it finds as tracklists of origin ``source_chapters`` and
``source_description`` (``boardtape.pipeline.tracklists``).
"""

from __future__ import annotations

import re
from typing import ClassVar, Final

from boardtape_sdk import (
    EmptyImportError,
    EntryTime,
    ImportPayload,
    InvalidSetlistError,
    JobContext,
    SetlistCandidate,
    SetlistCapability,
    SourceMetadata,
    TimingSource,
    clean_text,
)

from .._skeleton import BuiltinPlugin
from .description import MAX_ENTRIES, drop_track_numbers, entry_for, parse_description

__all__ = ["PROVIDER", "YouTubeChapters", "chapters_candidate", "description_candidate"]

#: The plugin's id, and its candidates' ``provider``.
PROVIDER: Final = "youtube"

#: The title yt-dlp gives the part of a video before its first chapter.
_UNTITLED = re.compile(r"^<Untitled Chapter \d+>$")


def _only_metadata(payload: ImportPayload) -> SourceMetadata | None:
    if payload.content is not None or payload.data is not None or payload.url is not None:
        return None
    return payload.metadata


def chapters_candidate(metadata: SourceMetadata) -> SetlistCandidate | None:
    """The recording's chapters as a tracklist, or None when it has fewer than two."""
    if len(metadata.chapters) > MAX_ENTRIES:
        raise InvalidSetlistError(
            f"The recording has {len(metadata.chapters)} chapters (limit {MAX_ENTRIES}).",
            hint="Import its tracklist from another provider.",
        )
    kept: list[tuple[int, str]] = []
    for chapter in sorted(metadata.chapters, key=lambda c: c.start_ms):
        title = clean_text(chapter.title)
        if title and not _UNTITLED.fullmatch(title):
            kept.append((chapter.start_ms, title))
    if len(kept) < 2:
        return None
    titles = drop_track_numbers([title for _start, title in kept])
    entries = [entry_for(position, title) for position, title in enumerate(titles)]
    times = [
        EntryTime(position=position, start_ms=start, source=TimingSource.PROVIDER)
        for position, (start, _title) in enumerate(kept)
    ]
    return SetlistCandidate(
        provider=PROVIDER,
        provider_ref=f"{metadata.id}:chapters",
        title=metadata.title,
        entries=tuple(entries),
        times=tuple(times),
    )


def description_candidate(metadata: SourceMetadata) -> SetlistCandidate | None:
    """The tracklist in the recording's description, or None when it has none."""
    found = parse_description(metadata.description or "")
    if found is None:
        return None
    entries, times = found
    return SetlistCandidate(
        provider=PROVIDER,
        provider_ref=f"{metadata.id}:description",
        title=metadata.title,
        entries=entries,
        times=times,
    )


class YouTubeChapters(BuiltinPlugin):
    id: ClassVar[str] = PROVIDER
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {SetlistCapability.IMPORT, SetlistCapability.TIMED}
    )

    def accepts(self, payload: ImportPayload) -> bool:
        metadata = _only_metadata(payload)
        return metadata is not None and bool(metadata.chapters or metadata.description)

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        metadata = _only_metadata(payload)
        if metadata is None:
            raise EmptyImportError("no recording metadata in the import")
        found = [
            candidate
            for candidate in (chapters_candidate(metadata), description_candidate(metadata))
            if candidate is not None
        ]
        if not found:
            raise EmptyImportError(
                "The recording has no chapters and no timestamps in its description.",
                hint="Import its tracklist from another provider.",
            )
        return found

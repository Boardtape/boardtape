# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""A stand-in setlist provider that both imports and searches, with no network.

**Import** reads plain text (``media_type="text/plain"`` or a ``.txt`` file
name), one entry per line, ``Artist - Title``, optionally after a start time
(``m:ss`` or ``h:mm:ss``). A line that is ``ID`` or ``ID - ID`` is an unknown
track. Blank lines are skipped.

**Search** looks through the configured setlists: one matches when every
``artist``, ``title`` and ``event`` the query gives appears, ignoring case, in
its performer or title. The query's ``date`` is not used. A query that gives
none of the three matches nothing.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import TYPE_CHECKING, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from ..capabilities import SetlistCapability
from ..context import JobContext, PluginContext
from ..errors import EmptyImportError, InvalidSetlistError
from ..models import (
    MAX_START_MS,
    EntryKind,
    EntryTime,
    HealthStatus,
    ImportPayload,
    PerformanceQuery,
    PluginHealth,
    SetlistCandidate,
    SetlistEntry,
    TimingSource,
    TrackRef,
)
from .fakes import FakePluginContext

_TIMED_LINE = re.compile(r"^\[?((?:\d{1,3}:)?\d{1,3}:\d{2})\]?\s+(.*)$")
_UNKNOWN = {"id", "id - id"}


def _default_setlists() -> tuple[SetlistCandidate, ...]:
    return (
        SetlistCandidate(
            provider="fake",
            provider_ref="synthetic-setlist-1",
            title="Closing Set",
            performer="Synthetic Artist",
            source_url="https://fake.invalid/setlist/synthetic-setlist-1",
            entries=(
                SetlistEntry(
                    position=0, number="1", track=TrackRef(artist="Synthetic Artist", title="Intro")
                ),
                SetlistEntry(
                    position=1,
                    number="2",
                    track=TrackRef(artist="Placeholder Duo", title="Second Track"),
                ),
                SetlistEntry(position=2, kind=EntryKind.ID),
            ),
            times=(
                EntryTime(position=0, start_ms=0, raw="0:00"),
                EntryTime(position=1, start_ms=4000, raw="0:04"),
            ),
        ),
        SetlistCandidate(
            provider="fake",
            provider_ref="synthetic-setlist-2",
            title="Warm-up Set",
            performer="Synthetic Artist",
            entries=(
                SetlistEntry(position=0, track=TrackRef(artist="Placeholder Duo", title="Opener")),
                SetlistEntry(position=1, track=TrackRef(artist="Synthetic Artist", title="Closer")),
            ),
        ),
    )


class FakeSetlistsConfig(BaseModel):
    """What :class:`FakeSetlists` searches. Every field has a synthetic default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    setlists: tuple[SetlistCandidate, ...] = Field(default_factory=_default_setlists)


class FakeSetlists:
    """A reference :class:`~boardtape_sdk.SetlistImporter` and
    :class:`~boardtape_sdk.SetlistSearcher`; it passes ``SetlistImporterContract``
    and ``SetlistSearcherContract``. It records every query in :attr:`queries`.
    """

    id: ClassVar[str] = "fake"
    version: ClassVar[str] = "0"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {
            SetlistCapability.IMPORT,
            SetlistCapability.SEARCH,
            SetlistCapability.TIMED,
            SetlistCapability.UNTIMED,
        }
    )
    config_model: ClassVar[type[BaseModel]] = FakeSetlistsConfig

    def __init__(
        self, config: FakeSetlistsConfig | None = None, context: PluginContext | None = None
    ) -> None:
        self.config = config or FakeSetlistsConfig()
        self.context: PluginContext = context or FakePluginContext()
        #: Every query :meth:`search` was given, in order.
        self.queries: list[PerformanceQuery] = []
        self.closed = False

    async def health(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.OK)

    async def aclose(self) -> None:
        self.closed = True

    # ------------------------------------------------------------------ import

    def accepts(self, payload: ImportPayload) -> bool:
        media_type = (payload.media_type or "").split(";")[0].strip().lower()
        return media_type == "text/plain" or (payload.filename or "").lower().endswith(".txt")

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        if not payload.content:
            raise EmptyImportError("The import carried no text.")
        try:
            text = payload.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise InvalidSetlistError(
                "The file is not UTF-8 text.", hint="Save it as UTF-8 and try again."
            ) from None
        entries: list[SetlistEntry] = []
        times: list[EntryTime] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            position = len(entries)
            timed = _TIMED_LINE.match(line)
            if timed:
                raw, line = timed.groups()
                times.append(
                    EntryTime(
                        position=position,
                        start_ms=self._start_ms(raw),
                        raw=raw,
                        source=TimingSource.PARSED,
                    )
                )
            entries.append(self._entry(position, line))
        if not entries:
            raise InvalidSetlistError("The text has no setlist lines.")
        return [
            SetlistCandidate(
                provider=self.id,
                title=payload.filename,
                entries=tuple(entries),
                times=tuple(times),
                extracted_at=dt.datetime.now(dt.UTC),
            )
        ]

    @staticmethod
    def _start_ms(raw: str) -> int | None:
        """``m:ss`` or ``h:mm:ss`` in milliseconds; None if it is not a valid time."""
        *rest, seconds = (int(part) for part in raw.split(":"))
        hours, minutes = rest if len(rest) == 2 else (0, rest[0])
        if seconds >= 60 or (len(rest) == 2 and minutes >= 60):
            return None
        start_ms = ((hours * 60 + minutes) * 60 + seconds) * 1000
        return start_ms if start_ms <= MAX_START_MS else None

    @staticmethod
    def _entry(position: int, line: str) -> SetlistEntry:
        if line.casefold() in _UNKNOWN:
            return SetlistEntry(position=position, kind=EntryKind.ID)
        artist, sep, title = line.partition(" - ")
        track = TrackRef(artist=artist, title=title) if sep else TrackRef(title=line)
        return SetlistEntry(position=position, track=track)

    # ------------------------------------------------------------------ search

    async def search(self, query: PerformanceQuery) -> list[SetlistCandidate]:
        self.queries.append(query)
        terms = [t.casefold() for t in (query.artist, query.title, query.event) if t]
        if not terms:
            return []
        found = []
        for setlist in self.config.setlists:
            haystack = f"{setlist.performer or ''} {setlist.title or ''}".casefold()
            if all(term in haystack for term in terms):
                found.append(setlist.model_copy(update={"provider": self.id}))
        return found


if TYPE_CHECKING:
    # Static proof that the fake matches the protocols; pyright fails here if a
    # protocol changes and the fake doesn't follow.
    from ..protocols import SetlistImporter, SetlistSearcher

    def _conforms(setlists: FakeSetlists) -> tuple[SetlistImporter, SetlistSearcher]:
        return setlists, setlists

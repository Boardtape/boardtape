# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The tracklist in a recording's description: lines that carry a timestamp.

A line is an entry when it starts with a timestamp, such as ``0:00 Artist -
Title``, ``[1:02:03] Artist - Title``, ``12. 04:10 | Title`` or ``4:10 - Title``.
When fewer than two lines do, lines that end with one are read instead, such
as ``Artist - Title 4:10`` or ``Artist - Title (4:10)``. A timestamp is
``M:SS``, ``MM:SS`` or ``H:MM:SS``; minutes past 59 (``62:33``) are read too.

A description is taken to hold a tracklist only when at least two lines have
a timestamp and their times go up, line after line. Anything else, such as one
time in a sentence ("doors at 20:00") or two lists each starting at ``0:00``,
gives no tracklist: wrong chapters are worse than none.

An entry's text is split into artist and title at the first `` - `` (or en or
em dash between spaces). ``ID`` and ``ID - ID`` are an unknown track.

**Track numbers** (#449). Some uploads number their tracks, as in ``1. Artist -
Title``, ``01) Artist - Title`` or ``1 - Artist - Title``, in their chapters or
their description. :func:`drop_track_numbers` takes such a number off before
the text is split, so that it does not become part of the artist. It does so
only when at least two entries are numbered, their numbers go up from entry to
entry, and at least half of those steps are by one: a list's numbering, not a
name. An upload may skip a few of its numbers, such as a track left out of the
chapters (#496). A name that only starts with a number, such as
``4 Example Strings`` or ``311 - Title`` in a list that is not numbered, is
kept as it is.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from typing import Final

from boardtape_sdk import (
    MAX_START_MS,
    EntryKind,
    EntryTime,
    InvalidSetlistError,
    SetlistEntry,
    TimingSource,
    TrackRef,
    clean_text,
)

from ...chapters.timecode import TimecodeError, parse_timestamp

__all__ = ["MAX_ENTRIES", "drop_track_numbers", "entry_for", "parse_description"]

#: The most entries one tracklist may have, as for an imported one.
MAX_ENTRIES: Final = 1_000
#: The longest description read, in characters. Longer ones are read up to here.
MAX_DESCRIPTION: Final = 100_000

_TIME = r"(?:\d{1,3}:)?\d{1,3}:\d{2}"
_LEADING = re.compile(
    rf"^(?:\d{{1,4}}[.)]\s+)?[\[(]?(?P<time>{_TIME})[\])]?(?:\s*[-\u2013\u2014|:.]\s*|\s+)(?P<text>.+)$"
)
_TRAILING = re.compile(rf"^(?P<text>.+?)\s*[-\u2013\u2014|]?\s*[\[(]?(?P<time>{_TIME})[\])]?$")
_ARTIST_TITLE = re.compile(r"\s+[-\u2013\u2014]\s+")
_SEPARATORS = " -\u2013\u2014|:"
#: A track number at the start of an entry's text: ``1.``, ``01)`` or ``1 -``.
_TRACK_NUMBER = re.compile(r"^(?P<number>\d{1,4})(?:[.)]\s+|\s+[-\u2013\u2014]\s+)(?P<rest>\S.*)$")


def drop_track_numbers(texts: Sequence[str]) -> list[str]:
    """``texts`` without their track numbers, when they are numbered as a list (#449, #496).

    An entry that is not numbered, such as an intro before the first track,
    stays as it is. See the module docstring.
    """
    numbered = [(i, _TRACK_NUMBER.match(text)) for i, text in enumerate(texts)]
    found = [(i, match) for i, match in numbered if match is not None]
    numbers = [int(match["number"]) for _i, match in found]
    steps = [b - a for a, b in itertools.pairwise(numbers)]
    if not steps or min(steps) < 1 or steps.count(1) * 2 < len(steps):
        return list(texts)
    out = list(texts)
    for i, match in found:
        out[i] = match["rest"]
    return out


def entry_for(position: int, text: str) -> SetlistEntry:
    """An entry for the line ``text``: ``Artist - Title``, a title alone, or an unknown track."""
    text = clean_text(text)
    if " ".join(_ARTIST_TITLE.split(text)).casefold() in {"id", "id id"}:
        return SetlistEntry(position=position, kind=EntryKind.ID)
    parts = _ARTIST_TITLE.split(text, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        track = TrackRef(artist=parts[0].strip(), title=parts[1].strip())
    else:
        track = TrackRef(title=text)
    return SetlistEntry(position=position, track=track)


def _read(lines: list[str], pattern: re.Pattern[str]) -> list[tuple[int, str, str]]:
    """The lines ``pattern`` matches: each one's start in milliseconds, raw time and text."""
    found: list[tuple[int, str, str]] = []
    for line in lines:
        match = pattern.match(line)
        if match is None:
            continue
        text = match["text"].strip(_SEPARATORS)
        if not text:
            continue
        try:
            seconds = parse_timestamp(match["time"])
        except TimecodeError:
            continue
        if seconds is None or round(seconds * 1000) > MAX_START_MS:
            continue
        found.append((round(seconds * 1000), match["time"], text))
    return found


def parse_description(
    description: str,
) -> tuple[tuple[SetlistEntry, ...], tuple[EntryTime, ...]] | None:
    """The description's tracklist, as entries and their times; None when it has none."""
    lines = [clean_text(line) for line in description[:MAX_DESCRIPTION].splitlines()]
    lines = [line for line in lines if line]
    found = _read(lines, _LEADING)
    if len(found) < 2:
        found = _read(lines, _TRAILING)
    if len(found) < 2:
        return None
    starts = [start for start, _raw, _text in found]
    if any(later <= earlier for earlier, later in itertools.pairwise(starts)):
        return None
    if len(found) > MAX_ENTRIES:
        raise InvalidSetlistError(
            f"The description has {len(found)} timestamped lines (limit {MAX_ENTRIES}).",
            hint="Import its tracklist from another provider.",
        )
    texts = drop_track_numbers([text for _start, _raw, text in found])
    entries = tuple(entry_for(i, text) for i, text in enumerate(texts))
    times = tuple(
        EntryTime(position=i, start_ms=start, raw=raw, source=TimingSource.PARSED)
        for i, (start, raw, _text) in enumerate(found)
    )
    return entries, times

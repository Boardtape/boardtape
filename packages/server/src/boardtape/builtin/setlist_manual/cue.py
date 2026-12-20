# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Read a CUE sheet as a tracklist (ING-14).

A sheet is read for one recording. Each ``TRACK`` is a row: its ``PERFORMER``
is the artist, its ``TITLE`` the title, its ``ISRC`` kept, and its ``INDEX 01``
its start, read with :func:`boardtape.chapters.timecode.parse_cue_time`. A track
with no ``PERFORMER`` takes the sheet's, as CUE readers do; the sheet's own
``TITLE`` and ``PERFORMER`` are the set's title and performer. A track with no
``INDEX 01`` has no time, and one whose ``INDEX 01`` cannot be read keeps the
text, so the preview says why the row is skipped (ING-8).

Boardtape's own sheets (``boardtape.renditions.cue``) read back as the tracklist
they were rendered from:

- ``PERFORMER "Unknown Artist"``, the renderer's placeholder, names no artist;
- a track's ``REM ORIGINAL_START``, written when the first chapter was moved to
  the start, is the time the tracklist gave, and is read in place of its
  ``INDEX 01``;
- ``REM SOURCE`` and ``REM SOURCE_ID`` name the recording (ING-9), and
  ``REM TRACKLIST_URL`` the page the tracklist came from.

``REM SKIPPED`` lines are comments, with one exception. A tracklist with no
usable times is published as one track for the whole recording, marked
``REM WHOLE_RECORDING``, with every row a ``REM SKIPPED`` line in it (SET-8).
When that marked track is the sheet's only track, it is not a row: each of its
``REM SKIPPED`` lines is, with no time, so the sheet reads back as the rows it
was rendered from. A line gives the row's text as the planner shows it
(``Artist - Title``), so the text up to the first `` - `` is the artist and the
rest the title, and text without `` - `` is the title. The reason after the
text is not read back. Elsewhere, ``REM SKIPPED`` rows are not read back: in a
sheet with a timed track they are rows the plan already skipped.

Other commands (``CATALOG``, ``FLAGS``, ``PREGAP``, ``INDEX 00`` and so on) are
ignored. A sheet that names more than one ``FILE`` is refused: its times count
from the start of each file, not of one recording.

The text is UTF-8 (with or without a byte order mark), UTF-16 with a byte order
mark, or else Windows-1252, which older CUE tools write. The same bounds as a
JSON tracklist's hold: at most 2 MiB, 1,000 tracks and 1,000 characters a field,
and at most 33 tracks starting on the same frame, which merge into one chapter.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

from boardtape_sdk import EntryTime, SetlistCandidate, SetlistEntry, SourceRef, TrackRef, clean_text

from ...chapters.timecode import (
    FRAMES_PER_SECOND,
    TimecodeError,
    parse_cue_time,
    parse_timestamp,
    to_frames,
)
from ...renditions.cue import WHOLE_RECORDING

__all__ = [
    "MAX_BYTES",
    "MAX_GROUP_ROWS",
    "MAX_TEXT_CHARS",
    "MAX_TRACKS",
    "PROVIDER",
    "CueSheetError",
    "decode",
    "looks_like_cue",
    "parse_cue",
]

#: The plugin's id, and its candidates' ``provider``.
PROVIDER: Final = "manual"
#: The largest sheet read: the size of the largest tracklist document (SEC-4).
MAX_BYTES: Final = 2 * 1024 * 1024
#: Tracks per sheet, as rows per JSON tracklist.
MAX_TRACKS: Final = 1_000
#: Characters per field, counted before cleaning, as in a JSON tracklist.
MAX_TEXT_CHARS: Final = 1_000
#: Tracks that start on the same frame, and so merge into one chapter.
MAX_GROUP_ROWS: Final = 33
#: What the renderer writes when no artist is named.
UNKNOWN_ARTIST: Final = "Unknown Artist"

_COMMAND_RE = re.compile(r"(\S+)\s*(.*)")
_TRACK_RE = re.compile(r"([0-9]{1,4})\s+\S+")
_INDEX_RE = re.compile(r"([0-9]{1,2})\s+(\S+)")
#: A ``REM SKIPPED`` line's row text: ``"<text>" (<reason>)``. CUE text holds no ``"``.
_SKIPPED_RE = re.compile(r'"([^"]*)"')
#: Between a row's artist and title in its ``REM SKIPPED`` text (``TrackRef.display``).
_ARTIST_TITLE = " - "
#: A line that only a CUE sheet holds: ``TRACK 01 AUDIO``.
_SNIFF_RE = re.compile(r"^[ \t]*TRACK[ \t]+[0-9]{1,4}[ \t]+[A-Z0-9/]+[ \t]*\r?$", re.I | re.M)

_HINT = "Check the CUE sheet, or import the tracklist as a Boardtape export."


class CueSheetError(ValueError):
    """The sheet cannot be read as a tracklist; the message says which rule it broke."""

    def __init__(self, message: str, *, hint: str = _HINT) -> None:
        super().__init__(message)
        self.hint = hint


def decode(data: bytes) -> str | None:
    """The sheet's text, or None when it is not text in an encoding CUE tools write."""
    try:
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252")
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text else text


def looks_like_cue(text: str) -> bool:
    """Whether ``text`` has a ``TRACK`` line, and is not JSON."""
    return not text.lstrip().startswith(("{", "[")) and _SNIFF_RE.search(text) is not None


@dataclass
class _Track:
    line: int
    number: str
    performer: str | None = None
    performer_given: bool = False
    title: str | None = None
    isrc: str | None = None
    index: str | None = None
    original: str | None = None
    #: Marked ``REM WHOLE_RECORDING``: the whole recording, not a row.
    whole: bool = False
    #: Its ``REM SKIPPED`` lines, as the line number and the text after the key.
    skipped: list[tuple[int, str]] = field(default_factory=list)


def _value(rest: str, line: int, field: str) -> str | None:
    """A command's value: the text between its first and last double quote, or the rest."""
    if rest.startswith('"'):
        end = rest.rfind('"')
        rest = rest[1:end] if end > 0 else rest[1:]
    if len(rest) > MAX_TEXT_CHARS:
        raise CueSheetError(
            f"Line {line}: the {field} is {len(rest):,} characters long, and the limit is "
            f"{MAX_TEXT_CHARS:,}."
        )
    return clean_text(rest) or None


def _artist(value: str | None) -> str | None:
    return None if value == UNKNOWN_ARTIST else value


def _http_url(value: str | None) -> str | None:
    """Only http(s) links: the UI shows ``source_url`` as a link. Anything else is dropped."""
    if value is None:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return value if parts.scheme.lower() in ("http", "https") and parts.netloc else None


def _ms(frames: int) -> int:
    """CUE frames -> milliseconds, rounding half up; ``to_frames`` gives the frame back."""
    return (frames * 2000 + FRAMES_PER_SECOND) // (2 * FRAMES_PER_SECOND)


def _time(position: int, track: _Track) -> EntryTime | None:
    if track.original is not None:
        try:
            seconds = parse_timestamp(track.original)
        except TimecodeError:
            seconds = None
        if seconds is not None:
            return EntryTime(position=position, start_ms=round(seconds * 1000), raw=track.original)
    if track.index is None:
        return None
    try:
        frames = parse_cue_time(track.index)
    except TimecodeError:
        return EntryTime(position=position, start_ms=None, raw=track.index)
    return EntryTime(position=position, start_ms=_ms(frames), raw=track.index)


def _read(text: str) -> tuple[dict[str, str | None], list[_Track]]:
    """The sheet's header values and its tracks, in order."""
    header: dict[str, str | None] = {}
    tracks: list[_Track] = []
    files = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        match = _COMMAND_RE.match(raw.strip())
        if match is None:
            continue
        command, rest = match.group(1).upper(), match.group(2).strip()
        track = tracks[-1] if tracks else None
        if command == "FILE":
            files += 1
            if files > 1:
                raise CueSheetError(
                    f"Line {number}: the sheet names a second audio file. Boardtape reads a "
                    "sheet for one recording, and the times in this one count from the start "
                    "of each file.",
                    hint="Import a sheet with one FILE line, for the whole recording.",
                )
        elif command == "TRACK":
            found = _TRACK_RE.match(rest)
            if found is None:
                raise CueSheetError(f"Line {number}: TRACK needs a number and a type.")
            if len(tracks) >= MAX_TRACKS:
                raise CueSheetError(
                    f"The sheet has more than {MAX_TRACKS:,} tracks, the limit.",
                )
            tracks.append(_Track(line=number, number=found.group(1)))
        elif command == "INDEX":
            if track is None:
                raise CueSheetError(f"Line {number}: INDEX comes before the first TRACK.")
            found = _INDEX_RE.match(rest)
            if found is None:
                raise CueSheetError(f"Line {number}: INDEX needs a number and a time.")
            if int(found.group(1)) == 1:
                if track.index is not None:
                    raise CueSheetError(
                        f"Line {number}: track {track.number} has a second INDEX 01."
                    )
                track.index = found.group(2)
        elif command in ("PERFORMER", "TITLE"):
            value = _value(rest, number, command.lower())
            if track is None:
                header[command] = value
            elif command == "PERFORMER":
                track.performer, track.performer_given = _artist(value), True
            else:
                track.title = value
        elif command == "ISRC" and track is not None:
            track.isrc = _value(rest, number, "ISRC")
        elif command == "REM":
            key, _, value = rest.partition(" ")
            key = key.upper()
            if track is None and key in ("SOURCE", "SOURCE_ID", "TRACKLIST_URL"):
                header[key] = _value(value.strip(), number, f"REM {key}")
            elif track is not None and key == "ORIGINAL_START":
                track.original = _value(value.strip(), number, "REM ORIGINAL_START")
            elif track is not None and key == WHOLE_RECORDING:
                track.whole = True
            elif track is not None and key == "SKIPPED":
                # Read as rows only if the track is marked (_untimed_rows).
                track.skipped.append((number, value.strip()))
    if not tracks:
        raise CueSheetError("The sheet has no TRACK lines, so it is not a CUE sheet.")
    return header, tracks


def _untimed_rows(track: _Track) -> list[SetlistEntry]:
    """The rows of a marked whole-recording track: its ``REM SKIPPED`` lines, with no time."""
    if not track.skipped:
        raise CueSheetError(
            f"Line {track.line}: the track for the whole recording lists no rows "
            "(REM SKIPPED lines)."
        )
    if len(track.skipped) > MAX_TRACKS:
        raise CueSheetError(f"The sheet lists more than {MAX_TRACKS:,} rows, the limit.")
    rows: list[SetlistEntry] = []
    for position, (line, rest) in enumerate(track.skipped):
        quoted = _SKIPPED_RE.match(rest)
        text = quoted.group(1) if quoted else rest
        artist, sep, title = text.partition(_ARTIST_TITLE)
        if not sep:
            artist, title = "", text
        ref = TrackRef(
            artist=_value(artist, line, "artist") if artist else None,
            title=_value(title, line, "title") if title else None,
        )
        rows.append(SetlistEntry(position=position, track=ref))
    return rows


def parse_cue(data: bytes) -> SetlistCandidate:
    """Read a CUE sheet's bytes as a tracklist, or raise :class:`CueSheetError`."""
    if len(data) > MAX_BYTES:
        raise CueSheetError(
            f"The sheet is {len(data):,} bytes, and the limit is {MAX_BYTES:,} bytes (2 MiB).",
            hint="A CUE sheet is far smaller. Check that this is the right file.",
        )
    text = decode(data)
    if text is None:
        raise CueSheetError(
            "The sheet is not text in UTF-8, UTF-16 or Windows-1252.",
            hint="Check that this is the right file, or save the sheet as UTF-8.",
        )
    header, tracks = _read(text)
    disc_performer = _artist(header.get("PERFORMER"))

    entries: list[SetlistEntry] = []
    times: list[EntryTime] = []
    if len(tracks) == 1 and tracks[0].whole:
        entries, tracks = _untimed_rows(tracks[0]), []
    group_rows, group_frame = 0, None
    for position, track in enumerate(tracks):
        artist = track.performer if track.performer_given else disc_performer
        entries.append(
            SetlistEntry(
                position=position,
                number=track.number,
                track=TrackRef(artist=artist, title=track.title, isrc=track.isrc),
            )
        )
        time = _time(position, track)
        if time is None:
            continue
        times.append(time)
        frame = to_frames(time.start_ms / 1000) if time.start_ms is not None else None
        if frame is not None and frame == group_frame:
            group_rows += 1
            if group_rows > MAX_GROUP_ROWS:
                raise CueSheetError(
                    f"Line {track.line}: more than {MAX_GROUP_ROWS} tracks start at the same "
                    "time, and would merge into one chapter."
                )
        else:
            group_rows, group_frame = 1, frame

    source, source_id = header.get("SOURCE"), header.get("SOURCE_ID")
    return SetlistCandidate(
        provider=PROVIDER,
        title=header.get("TITLE"),
        performer=disc_performer,
        source_url=_http_url(header.get("TRACKLIST_URL")),
        recording=SourceRef(source=source, id=source_id) if source and source_id else None,
        entries=tuple(entries),
        times=tuple(times),
    )

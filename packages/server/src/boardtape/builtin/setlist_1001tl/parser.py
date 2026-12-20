# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Load and validate the tracklist JSON the bookmarklet exports.

Two schemas are read, and both are this importer's (5.4's manual provider
takes neither):

- ``boardtape.tracklist/1``, the source-neutral one the bookmarklet writes
  (ADR-0010). Its optional ``media`` list names the recording the set is in,
  as ``{"source": ..., "id": ..., "url": ...}`` objects, most preferred
  first: ``source`` is a source plugin's id, ``id`` the recording's id there
  and ``url``, optional, an http(s) link to it. The first entry becomes the
  tracklist's recording. A document whose ``media`` is absent, ``null`` or
  empty names no recording, and is accepted (ING-9): the operator then picks
  the performance, or enters its recording's address.
- ``superset.tracklist/1``, which the prototype's bookmarklet and Boardtape's
  own before ADR-0010 wrote, so those exports stay importable. It names its
  recording with a required ``youtube_id``.

Everything else is the same in both: the header's ``source_url``,
``set_title``, ``dj`` and ``extracted_at``, and the ``tracks`` rows. Rows map
onto SDK setlist entries; ``w/`` rows point at the entry they play over
through ``parent_position``.

A tracklist can arrive in a URL fragment (``#tracklist=``, gzipped), so a few KB
on the wire can inflate to ``MAX_BYTES`` of JSON. The row count, the length of
every text field, the number of ``media`` entries and the size of a ``w/``
group are capped before any model is built: 2 MB of ``{}`` rows is about 700k
rows, which took seconds and most of a GB of memory to turn into entries, and
a ``w/`` fan-in becomes one chapter title. Rows that share a timestamp are
merged into one chapter too, so the number of rows that end up in one chapter
is capped as well.

A file is read only if it is a regular file (never a FIFO or a symlink to a
device), and never past ``MAX_BYTES``.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from boardtape_sdk import EntryTime, SetlistCandidate, SetlistEntry, SourceRef, TrackRef, clean_text

from ...chapters.timecode import TimecodeError, parse_timestamp, to_frames

PROVIDER = "1001tracklists"
#: The schema the bookmarklet writes (ADR-0010).
SCHEMA_ID = "boardtape.tracklist/1"
#: The prototype's schema, still read: it requires a ``youtube_id``.
LEGACY_SCHEMA_ID = "superset.tracklist/1"
#: Every schema this importer reads.
SCHEMA_IDS = frozenset({SCHEMA_ID, LEGACY_SCHEMA_ID})
#: The source a ``youtube_id``, and a ``media`` entry whose ids are checked as YouTube's, name.
YOUTUBE = "youtube"
#: A ``media`` entry's ``source``: a plugin id, as the plugin registry allows them.
SOURCE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")  # fullmatch, as for YOUTUBE_ID_RE
#: Entries in ``media``. One recording is used; a few more leave room for the
#: same set on other sources without letting a document grow a long list.
MAX_MEDIA = 16
YOUTUBE_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")  # always fullmatch: "$" accepts a trailing "\n"
MAX_BYTES = 2 * 1024 * 1024
#: Rows per tracklist. Long festival and marathon sets run to a few hundred rows
#: including ``w/`` rows; 1,000 is several times that and keeps parsing cheap.
MAX_TRACKS = 1_000
#: Characters per text field (artist, title, label, set title, source URL...),
#: counted before cleaning. Real values are well under 200 characters.
MAX_TEXT_CHARS = 1_000
#: ``w/`` rows under one head. They are joined into one chapter title, so the
#: cap bounds that title too; real mashups have a handful.
MAX_WITH_ROWS = 32
#: Rows merged into one chapter: a head, its ``w/`` rows, and the rows after it
#: that share its timestamp. Bounds the chapter title and CUE line the same way.
MAX_GROUP_ROWS = 1 + MAX_WITH_ROWS

_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_READ_CHUNK = 1024 * 1024


#: Why a tracklist is refused, in the operator's terms (ING-10): the ``reason``
#: of a ``TracklistError``. More values may be added.
TOO_LARGE = "too_large"
TOO_MANY_ROWS = "too_many_rows"
FIELD_TOO_LONG = "field_too_long"
NOT_AN_EXPORT = "not_an_export"
DAMAGED = "damaged"
INVALID = "invalid"


class TracklistError(ValueError):
    """The tracklist JSON is unusable; ``reason`` says which limit or rule it broke."""

    def __init__(self, message: str, *, reason: str = INVALID) -> None:
        super().__init__(message)
        self.reason = reason


def load_tracklist(path: Path) -> SetlistCandidate:
    """Load a tracklist file; its name must match its YouTube id if it looks like one."""
    return _check_name(path.name, parse_bytes(_read_file(path), name=path.name))


def _read_file(path: Path) -> bytes:
    """At most ``MAX_BYTES`` of a regular file, opened without following a final symlink.

    ``O_NONBLOCK`` keeps a FIFO from hanging the open, ``fstat`` refuses anything
    but a regular file (a FIFO, ``/dev/zero``), and the read stops one byte past
    the limit even if the file grows after the size check.
    """
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP and path.is_symlink():
            raise TracklistError(
                f"{path.name!r} is a symlink; pass the file it points to"
            ) from None
        raise TracklistError(f"cannot open {str(path)!r}: {exc.strerror}") from exc
    chunks: list[bytes] = []
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise TracklistError(f"{path.name!r} is not a regular file")
        if st.st_size > MAX_BYTES:
            raise TracklistError(
                f"{path.name!r} is {st.st_size} bytes (limit {MAX_BYTES})", reason=TOO_LARGE
            )
        os.set_blocking(fd, True)
        remaining = MAX_BYTES + 1
        while remaining > 0 and (chunk := os.read(fd, min(remaining, _READ_CHUNK))):
            chunks.append(chunk)
            remaining -= len(chunk)
    except OSError as exc:
        raise TracklistError(f"cannot read {str(path)!r}: {exc.strerror}") from exc
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > MAX_BYTES:
        raise TracklistError(
            f"{path.name!r} is over {MAX_BYTES} bytes (limit {MAX_BYTES})", reason=TOO_LARGE
        )
    return data


def parse_bytes(data: bytes, *, name: str = "tracklist") -> SetlistCandidate:
    """Parse an uploaded file. ``name`` is shown with repr(): it may hold control characters."""
    if len(data) > MAX_BYTES:
        raise TracklistError(f"{name!r} is {len(data)} bytes (limit {MAX_BYTES})", reason=TOO_LARGE)
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise TracklistError(f"{name!r} is not UTF-8: {exc}", reason=DAMAGED) from exc
    except json.JSONDecodeError as exc:
        raise TracklistError(f"{name!r} is not valid JSON: {exc}", reason=DAMAGED) from exc
    except ValueError:  # an integer literal past sys.get_int_max_str_digits()
        raise TracklistError(
            f"{name!r} holds a number too long to read", reason=FIELD_TOO_LONG
        ) from None
    except RecursionError:  # e.g. 200k nested "[": fits in MAX_BYTES, too deep for json
        raise TracklistError(f"{name!r} is nested too deeply", reason=DAMAGED) from None
    return parse_tracklist(doc)


def _check_name(file_name: str, candidate: SetlistCandidate) -> SetlistCandidate:
    """A file the bookmarklet saved is named for its YouTube id: a mismatch means a mix-up.

    Only a tracklist whose recording is on YouTube is checked. One that names
    no recording, or another source's, may have any name (ING-9).
    """
    recording = candidate.recording
    if recording is None or recording.source != YOUTUBE:
        return candidate
    stem = file_name.removesuffix(".json")
    if YOUTUBE_ID_RE.fullmatch(stem) and stem != recording.id:
        raise TracklistError(f"file name {file_name!r} does not match youtube_id {recording.id!r}")
    return candidate


def _brief(value: object, limit: int = 40) -> str:
    """repr() for error messages, cut short: unvalidated values can be megabytes."""
    try:
        text = repr(value)
    except ValueError:  # an int past sys.get_int_max_str_digits()
        return f"a {type(value).__name__} too long to show"
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text)} characters)"


def _opt_str(value: object, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise TracklistError(f"{field}: expected a string, got {type(value).__name__}")
    try:
        raw = value if isinstance(value, str) else str(value)
    except ValueError:  # an int past sys.get_int_max_str_digits() (payload.data)
        raise TracklistError(f"{field}: number too long", reason=FIELD_TOO_LONG) from None
    if len(raw) > MAX_TEXT_CHARS:
        raise TracklistError(
            f"{field} is {len(raw)} characters long (limit {MAX_TEXT_CHARS})",
            reason=FIELD_TOO_LONG,
        )
    text = clean_text(raw)
    return text or None


def _opt_bool(value: object) -> bool:
    """JSON true/false or absent; the string "false" must not count as true."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise TracklistError(f"is_with must be true or false, got {type(value).__name__}")
    return value


def _http_url(value: str | None, field: str = "source_url") -> str | None:
    """Only http(s) links: the UI renders these as links (no javascript:)."""
    if value is None:
        return None
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise TracklistError(f"{field} is not a valid URL: {exc}") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise TracklistError(f"{field} must be an http(s) URL, got {value!r}")
    return value


def _youtube(youtube_id: object, field: str) -> str:
    if not isinstance(youtube_id, str) or not YOUTUBE_ID_RE.fullmatch(youtube_id):
        raise TracklistError(f"invalid {field} {_brief(youtube_id)}")
    return youtube_id


def _medium(item: object, field: str) -> SourceRef:
    """One ``media`` entry: a source plugin's id, the recording's id there, and a link."""
    if not isinstance(item, dict):
        raise TracklistError(f"{field} must be an object")
    source = item.get("source")
    if not isinstance(source, str) or not SOURCE_RE.fullmatch(source):
        raise TracklistError(
            f"{field}.source must be a source plugin's id (lowercase letters, digits, _ and -),"
            f" got {_brief(source)}"
        )
    raw_id = item.get("id")
    if source == YOUTUBE:
        recording_id = _youtube(raw_id, f"{field}.id")
    else:
        if not isinstance(raw_id, str) or not raw_id:
            raise TracklistError(f"{field}.id must be a non-empty string, got {_brief(raw_id)}")
        if len(raw_id) > MAX_TEXT_CHARS:
            raise TracklistError(
                f"{field}.id is {len(raw_id)} characters long (limit {MAX_TEXT_CHARS})",
                reason=FIELD_TOO_LONG,
            )
        if raw_id != raw_id.strip() or not raw_id.isprintable():
            raise TracklistError(f"{field}.id has spaces around it or control characters")
        recording_id = raw_id
    url = _http_url(_opt_str(item.get("url"), f"{field}.url"), f"{field}.url")
    return SourceRef(source=source, id=recording_id, url=url)


def _recording(data: dict[str, object]) -> SourceRef | None:
    """The recording the document names: its ``youtube_id``, or its first ``media`` entry."""
    if data.get("schema") == LEGACY_SCHEMA_ID:
        return SourceRef(source=YOUTUBE, id=_youtube(data.get("youtube_id"), "youtube_id"))
    media = data.get("media")
    if media is None:
        return None
    if not isinstance(media, list):
        raise TracklistError(f"media must be a list, got {type(media).__name__}")
    if len(media) > MAX_MEDIA:
        raise TracklistError(f"media has {len(media)} entries (limit {MAX_MEDIA})")
    # Every entry is checked, so a damaged one is never passed on quietly.
    refs = [_medium(item, f"media[{index}]") for index, item in enumerate(media)]
    return refs[0] if refs else None


def _extracted_at(value: object) -> datetime | None:
    """ISO 8601 capture time; a time without an offset is taken as UTC."""
    text = _opt_str(value, "extracted_at")
    if text is None:
        return None
    try:
        when = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TracklistError(f"extracted_at is not an ISO 8601 time: {text!r}") from exc
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _time(position: int, raw: str | None) -> EntryTime | None:
    """No EntryTime for missing markers; start_ms=None keeps unparseable text."""
    if raw is None:
        return None
    try:
        seconds = parse_timestamp(raw)
    except TimecodeError:
        return EntryTime(position=position, start_ms=None, raw=raw)
    if seconds is None:
        return None
    return EntryTime(position=position, start_ms=round(seconds * 1000), raw=raw)


def _frame(time: EntryTime | None) -> int | None:
    """The CUE frame a timed entry starts on, as the chapter planner compares them."""
    if time is None or time.start_ms is None:
        return None
    try:
        return to_frames(time.start_ms / 1000)
    except (TimecodeError, OverflowError):
        return None


def parse_tracklist(data: object) -> SetlistCandidate:
    if not isinstance(data, dict):
        raise TracklistError("top-level JSON value must be an object", reason=NOT_AN_EXPORT)
    if data.get("schema") not in SCHEMA_IDS:
        raise TracklistError(
            f"schema must be {SCHEMA_ID!r} or {LEGACY_SCHEMA_ID!r},"
            f" got {_brief(data.get('schema'))}",
            reason=NOT_AN_EXPORT,
        )

    recording = _recording(data)

    tracks = data.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        raise TracklistError("tracks must be a non-empty list")
    if len(tracks) > MAX_TRACKS:
        raise TracklistError(
            f"tracks has {len(tracks)} rows (limit {MAX_TRACKS})", reason=TOO_MANY_ROWS
        )

    entries: list[SetlistEntry] = []
    times: list[EntryTime] = []
    head: int | None = None
    with_rows = 0  # w/ rows under the current head
    group_rows = 0  # rows that will merge into the current chapter
    group_frame: int | None = None  # the frame that chapter starts on, once known
    for index, item in enumerate(tracks):
        if not isinstance(item, dict):
            raise TracklistError(f"tracks[{index}] must be an object")
        try:
            number = _opt_str(item.get("number"), "number")
            artist = _opt_str(item.get("artist"), "artist")
            title = _opt_str(item.get("title"), "title")
            label = _opt_str(item.get("label"), "label")
            timestamp = _opt_str(item.get("timestamp"), "timestamp")
            is_with = _opt_bool(item.get("is_with")) or (number or "").lower() == "w/"
        except TracklistError as exc:
            raise TracklistError(f"tracks[{index}]: {exc}", reason=exc.reason) from exc
        parent = head if is_with else None
        if parent is not None:
            with_rows += 1
            if with_rows > MAX_WITH_ROWS:
                raise TracklistError(
                    f"tracks[{index}]: more than {MAX_WITH_ROWS} w/ rows under tracks[{parent}]",
                    reason=TOO_MANY_ROWS,
                )
        else:
            with_rows = 0
        time = _time(index, timestamp)
        frame = _frame(time)
        if parent is not None or (frame is not None and frame == group_frame):
            group_rows += 1
            if group_frame is None:
                group_frame = frame
        else:
            group_rows, group_frame = 1, frame
        if group_rows > MAX_GROUP_ROWS:
            raise TracklistError(
                f"tracks[{index}]: more than {MAX_GROUP_ROWS} rows would merge into one"
                " chapter (w/ rows and rows with the same timestamp)",
                reason=TOO_MANY_ROWS,
            )
        entries.append(
            SetlistEntry(
                position=index,
                number=number,
                parent_position=parent,
                track=TrackRef(artist=artist, title=title, label=label),
            )
        )
        if parent is None:
            head = index
        if time is not None:
            times.append(time)

    try:
        source_url = _http_url(_opt_str(data.get("source_url"), "source_url"))
        return SetlistCandidate(
            provider=PROVIDER,
            provider_ref=source_url,
            title=_opt_str(data.get("set_title"), "set_title"),
            performer=_opt_str(data.get("dj"), "dj"),
            source_url=source_url,
            recording=recording,
            extracted_at=_extracted_at(data.get("extracted_at")),
            entries=tuple(entries),
            times=tuple(times),
        )
    except TracklistError as exc:
        raise TracklistError(f"header: {exc}", reason=exc.reason) from exc

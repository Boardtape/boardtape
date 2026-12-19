# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Baseline tags for a fresh YouTube download, before any setlist exists."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from boardtape_sdk import MAX_DURATION_MS, SourceChapter, SourceMetadata, Thumbnail, clean_text

from ...renditions import DEFAULT_GENRE
from ...renditions.tags import (
    ALBUM,
    ALBUM_ARTIST,
    ARTIST,
    DATE,
    GENRE_KEY,
    TITLE,
    TRACKLIST_URL,
    YOUTUBE_ID,
    apply_tags,
    normalize_artist,
    read_text_tag,
)

#: Prototype library naming: ``Title [ID].m4a``.
BRACKETED_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{11})\]\.m4a\Z")
#: Job workdir naming (argv.py downloads to ``%(id)s.%(ext)s``): ``ID.m4a``.
BARE_ID_RE = re.compile(r"\A([A-Za-z0-9_-]{11})\.m4a\Z")
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")  # always fullmatch: "$" accepts a trailing "\n"
#: yt-dlp's ``YYYYMMDD``; ASCII digits only (``\d`` also matches full-width ones).
UPLOAD_DATE_RE = re.compile(r"[0-9]{8}")


def youtube_id_from_name(path: Path) -> str | None:
    """The video id in ``ID.m4a`` or ``Title [ID].m4a``, else None."""
    m = BARE_ID_RE.search(path.name) or BRACKETED_ID_RE.search(path.name)
    return m.group(1) if m else None


def _finite(value: object) -> float | None:
    """A finite, non-negative number; rejects bools, strings, NaN and infinity."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _milliseconds(value: object) -> int | None:
    """Seconds as yt-dlp reports them -> int milliseconds, or None if out of range."""
    seconds = _finite(value)
    if seconds is None:
        return None
    ms = seconds * 1000
    return round(ms) if ms <= MAX_DURATION_MS else None


def _date(value: object) -> dt.date | None:
    """yt-dlp's ``YYYYMMDD`` -> a date; None when absent or malformed."""
    if not isinstance(value, str) or not UPLOAD_DATE_RE.fullmatch(value):
        return None
    try:
        return dt.date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError:  # 20251301, 00000000
        return None


def _dimension(value: object) -> int | None:
    """A thumbnail width/height: None when absent, ValueError when malformed."""
    if value is None:
        return None
    number = _finite(value)
    if number is None or not number.is_integer():
        raise ValueError(f"bad thumbnail dimension {value!r}")
    return int(number)


def _chapter(raw: object) -> SourceChapter | None:
    if not isinstance(raw, Mapping):
        return None
    start_ms = _milliseconds(raw.get("start_time"))
    if start_ms is None:
        return None
    end_ms = _milliseconds(raw.get("end_time")) if raw.get("end_time") is not None else None
    try:
        return SourceChapter(start_ms=start_ms, end_ms=end_ms, title=str(raw.get("title") or ""))
    except ValidationError:
        return None


def _thumbnail(raw: object) -> Thumbnail | None:
    if not isinstance(raw, Mapping) or not raw.get("url"):
        return None
    try:
        return Thumbnail(
            url=str(raw["url"]),
            width=_dimension(raw.get("width")),
            height=_dimension(raw.get("height")),
        )
    except (ValueError, ValidationError):
        return None


def metadata_from_info(info: Mapping[str, Any]) -> SourceMetadata:
    """Map a yt-dlp ``.info.json`` document onto the SDK model.

    One malformed chapter or thumbnail is skipped, not fatal for the document.
    """

    def opt(key: str) -> str | None:
        value = info.get(key)
        return str(value) if value not in (None, "") else None

    def items(key: str) -> list[object]:
        value = info.get(key)
        return list(value) if isinstance(value, list | tuple) else []

    chapters = tuple(c for raw in items("chapters") if (c := _chapter(raw)) is not None)
    thumbnails = tuple(t for raw in items("thumbnails") if (t := _thumbnail(raw)) is not None)
    return SourceMetadata(
        id=str(info.get("id") or ""),
        title=str(info.get("title") or ""),
        uploader=opt("uploader"),
        channel=opt("channel"),
        upload_date=_date(info.get("upload_date")),
        description=opt("description"),
        duration_ms=_milliseconds(info.get("duration")),
        webpage_url=opt("webpage_url"),
        chapters=chapters,
        thumbnails=thumbnails,
    )


def baseline_normalize(
    path: Path,
    meta: SourceMetadata | None,
    *,
    youtube_id: str | None,
    genre: str = DEFAULT_GENRE,
    dry_run: bool = False,
) -> bool:
    """Baseline tags right after download (before any tracklist exists).

    ``youtube_id`` is the job's ``SourceRef.id``; pass it whenever it is known.
    ``None`` falls back to ``meta.id`` (from ``.info.json``, so only if it is a
    well-formed id), then to the file name (``ID.m4a`` or ``Title [ID].m4a``).

    Files that already carry a TRACKLIST_URL keep their (better) artist/album
    from the tracklist; only the genre is enforced. ``genre`` is the library's (LIB-2).
    """
    if youtube_id is not None and not VIDEO_ID_RE.fullmatch(youtube_id):
        raise ValueError(f"invalid YouTube id {youtube_id!r}")
    if youtube_id is None and meta is not None and VIDEO_ID_RE.fullmatch(meta.id or ""):
        youtube_id = meta.id
    youtube_id = youtube_id or youtube_id_from_name(path)
    if read_text_tag(path, TRACKLIST_URL):
        return apply_tags(path, {GENRE_KEY: genre}, dry_run=dry_run)

    artist = normalize_artist((meta and (meta.uploader or meta.channel)) or "") or normalize_artist(
        read_text_tag(path, ARTIST) or ""
    )
    album = clean_text((meta and meta.title) or "") or clean_text(read_text_tag(path, TITLE) or "")
    upload_date = meta.upload_date if meta is not None else None
    year = f"{upload_date.year:04d}" if upload_date is not None else None
    return apply_tags(
        path,
        {
            ARTIST: artist,
            ALBUM_ARTIST: artist,
            ALBUM: album,
            GENRE_KEY: genre,
            DATE: year,
            YOUTUBE_ID: youtube_id,
        },
        dry_run=dry_run,
    )

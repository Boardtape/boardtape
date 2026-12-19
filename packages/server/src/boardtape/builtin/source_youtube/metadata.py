# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""yt-dlp's ``.info.json`` as the SDK's ``SourceMetadata``.

The tags a published file carries are the core's (ADR-0010):
``boardtape.renditions.tags.PublicationTags``, from the performance. This
plugin supplies only the metadata.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from boardtape_sdk import MAX_DURATION_MS, LiveStatus, SourceChapter, SourceMetadata, Thumbnail

#: yt-dlp's ``live_status`` values, as the SDK's ``LiveStatus``.
LIVE_STATUS: Mapping[str, str] = {
    "is_live": LiveStatus.LIVE,
    "is_upcoming": LiveStatus.UPCOMING,
    "post_live": LiveStatus.POST_LIVE,
    "was_live": LiveStatus.NONE,
    "not_live": LiveStatus.NONE,
}

#: yt-dlp's ``YYYYMMDD``; ASCII digits only (``\d`` also matches full-width ones).
UPLOAD_DATE_RE = re.compile(r"[0-9]{8}")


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
        live_status=_live_status(info.get("live_status")),
    )


def _live_status(value: object) -> str:
    """yt-dlp's ``live_status`` as a ``LiveStatus``; ``unknown`` for anything else."""
    return (
        LIVE_STATUS.get(value, LiveStatus.UNKNOWN) if isinstance(value, str) else LiveStatus.UNKNOWN
    )

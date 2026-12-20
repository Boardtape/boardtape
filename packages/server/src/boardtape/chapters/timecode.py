# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Timestamp parsing, and CUE MM:SS:FF reading and formatting (moved from the SDK, ADR-0013).

CUE sheets address audio in minutes:seconds:frames with 75 frames per second.
Minutes are unbounded (a 2h set's last track is e.g. ``143:12:00``); the
format is never HH:MM:SS.

A parsed timestamp is at most :data:`MAX_TIMESTAMP_SECONDS` (1000 hours): no
recording is that long, and the bound keeps hostile input such as
``"999999999999999999999999999"`` from reaching the frame arithmetic. Formatting
has no bound: :func:`to_frames` is exact for every finite, non-negative float.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from fractions import Fraction

FRAMES_PER_SECOND = 75
FRAMES_PER_MINUTE = FRAMES_PER_SECOND * 60

# Markers 1001tracklists (or a human) uses for "no timestamp".
_MISSING = frozenset({"", "?", "??", "[?]", "-", "--", "n/a", "na", "null", "none", "tba"})
# ASCII digits only (\d would accept full-width and other Unicode digits).
_INT_RE = re.compile(r"^[0-9]+$")
_SEC_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
#: Longer than any real timestamp; bounds float()/int() work on hostile input.
_MAX_LEN = 32
#: The longest timestamp :func:`parse_timestamp` accepts: 1000 hours, the SDK's
#: ``MAX_START_MS`` in seconds.
MAX_TIMESTAMP_SECONDS = 1000 * 3600


class TimecodeError(ValueError):
    """A timestamp is present but cannot be parsed."""


def parse_timestamp(value: object) -> float | None:
    """Parse a 1001tracklists timestamp into seconds.

    Accepts ``SS``, ``M:SS``, ``MM:SS``, ``H:MM:SS`` (fractional seconds allowed)
    and the minutes-overflow form ``62:33``. Returns ``None`` for "missing"
    markers such as ``[?]``. Raises :class:`TimecodeError` for garbage and for
    anything past :data:`MAX_TIMESTAMP_SECONDS`.
    """
    seconds = _parse(value)
    if seconds is not None and seconds > MAX_TIMESTAMP_SECONDS:
        raise TimecodeError(f"timestamp beyond {MAX_TIMESTAMP_SECONDS // 3600} hours: {value!r}")
    return seconds


def _parse(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise TimecodeError(f"not a timestamp: {value!r}")
    if isinstance(value, int | float):
        try:
            seconds = float(value)
        except OverflowError:  # an int too large for a float
            raise TimecodeError("not a timestamp: number too large") from None
        if not math.isfinite(seconds) or seconds < 0:
            raise TimecodeError(f"not a timestamp: {value!r}")
        return seconds

    text = str(value).strip()
    if text.lower() in _MISSING:
        return None
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
        if text.lower() in _MISSING:
            return None

    if len(text) > _MAX_LEN:
        raise TimecodeError(f"not a timestamp: {value!r}")
    parts = text.split(":")
    if not 1 <= len(parts) <= 3:
        raise TimecodeError(f"not a timestamp: {value!r}")
    *head, last = parts
    if not _SEC_RE.match(last) or not all(_INT_RE.match(p) for p in head):
        raise TimecodeError(f"not a timestamp: {value!r}")

    seconds = float(last)
    if len(parts) == 1:
        return seconds
    if seconds >= 60:
        raise TimecodeError(f"seconds out of range in {value!r}")
    if len(parts) == 2:
        return int(head[0]) * 60 + seconds
    hours, minutes = int(head[0]), int(head[1])
    if minutes >= 60:
        raise TimecodeError(f"minutes out of range in {value!r}")
    return hours * 3600 + minutes * 60 + seconds


def _seconds(value: object) -> float:
    """A finite, non-negative number of seconds as a plain float, or TimecodeError."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TimecodeError(f"invalid seconds: {value!r}")
    try:
        seconds = float(value)
    except OverflowError:
        raise TimecodeError("invalid seconds: number too large") from None
    if not math.isfinite(seconds) or seconds < 0:
        raise TimecodeError(f"invalid seconds: {value!r}")
    return seconds


def to_frames(seconds: float) -> int:
    """Seconds -> CUE frames, rounding half up.

    Exact for every finite, non-negative float, however large: the decimal value
    is taken as a fraction, so no decimal context can overflow. Raises
    :class:`TimecodeError` (a ``ValueError``) for anything else.
    """
    seconds = _seconds(seconds)
    # repr() of a real float is the shortest round-tripping decimal, so 0.1 stays
    # 0.1 and 0.06 (stored as 0.05999...) is 4.5 frames, rounded up to 5.
    frames = Fraction(Decimal(repr(seconds))) * FRAMES_PER_SECOND
    return math.floor(frames + Fraction(1, 2))


def format_cue_time(seconds: float) -> str:
    """Seconds -> ``MM:SS:FF`` (minutes unbounded, never HH:MM:SS)."""
    frames = to_frames(seconds)
    minutes, rem = divmod(frames, FRAMES_PER_MINUTE)
    secs, ff = divmod(rem, FRAMES_PER_SECOND)
    return f"{minutes:02d}:{secs:02d}:{ff:02d}"


_CUE_TIME_RE = re.compile(r"^([0-9]{1,8}):([0-9]{2}):([0-9]{2})$")


def parse_cue_time(value: str) -> int:
    """``MM:SS:FF`` -> CUE frames: the inverse of :func:`format_cue_time`.

    Minutes are unbounded in the format, as there; seconds are below 60 and
    frames below 75. Raises :class:`TimecodeError` for anything else, and for a
    time past :data:`MAX_TIMESTAMP_SECONDS`.
    """
    match = _CUE_TIME_RE.match(value.strip()) if len(value) <= _MAX_LEN else None
    if match is None:
        raise TimecodeError(f"not a CUE time (MM:SS:FF): {value!r}")
    minutes, seconds, frames = (int(part) for part in match.groups())
    if seconds >= 60:
        raise TimecodeError(f"seconds out of range in {value!r}")
    if frames >= FRAMES_PER_SECOND:
        raise TimecodeError(f"frames out of range in {value!r} (75 to a second)")
    total = minutes * FRAMES_PER_MINUTE + seconds * FRAMES_PER_SECOND + frames
    if total > MAX_TIMESTAMP_SECONDS * FRAMES_PER_SECOND:
        raise TimecodeError(f"timestamp beyond {MAX_TIMESTAMP_SECONDS // 3600} hours: {value!r}")
    return total


def format_hms(seconds: float) -> str:
    """Human-readable ``H:MM:SS`` for log and REM messages (not for INDEX)."""
    total = int(_seconds(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"

# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import math
import re

import pytest

from boardtape.chapters.timecode import (
    TimecodeError,
    format_cue_time,
    format_hms,
    parse_timestamp,
    to_frames,
)

CUE_RE = re.compile(r"^(\d{2,}):([0-5]\d):(\d{2})$")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", 0.0),
        ("45", 45.0),
        ("1:05", 65.0),
        ("01:05", 65.0),
        ("62:33", 3753.0),  # minutes-overflow form
        ("1:02:33", 3753.0),
        ("01:02:33", 3753.0),
        ("2:00:00", 7200.0),
        ("10:00:00", 36000.0),
        ("1:02:33.5", 3753.5),
        ("  1:02:33  ", 3753.0),
        ("[1:02:33]", 3753.0),
        (90, 90.0),
        (12.5, 12.5),
    ],
)
def test_parse_valid(raw, expected):
    assert parse_timestamp(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [None, "", "  ", "[?]", "?", "??", "[ ? ]", "-", "--", "N/A", "TBA", "na", "NA", "null",
     "Null", "none", "None", "n/a", "tba", "[none]", "[ NULL ]", "[na]", "[n/a]", "[-]", "[TBA]"],
)  # fmt: skip
def test_parse_missing_markers(raw):
    assert parse_timestamp(raw) is None


@pytest.mark.parametrize(
    "raw",
    ["abc", "1:60", "1:60:00", "1:61:00", "0:60:00", "[nonsense]", "1:2:3:4", "-5", -1, True,
     math.nan, math.inf, "1::2", ":30", "1:02:3x", "1h02m"],
)  # fmt: skip
def test_parse_invalid(raw):
    with pytest.raises(TimecodeError):
        parse_timestamp(raw)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "00:00:00"),
        (1 / 75, "00:00:01"),
        (0.5, "00:00:38"),  # 37.5 frames rounds half up
        (59.99, "00:59:74"),
        (60, "01:00:00"),
        (3599, "59:59:00"),
        (3600, "60:00:00"),  # one hour is 60 minutes, never 01:00:00:00
        (3753, "62:33:00"),
        (7200, "120:00:00"),
        (7385.5, "123:05:38"),
        (10020, "167:00:00"),
    ],
)
def test_format_cue_time(seconds, expected):
    assert format_cue_time(seconds) == expected


def test_format_rejects_negative():
    with pytest.raises(TimecodeError):
        format_cue_time(-1)


def test_sweep_five_hours_always_mm_ss_ff():
    seconds = 0.0
    while seconds < 5 * 3600:
        text = format_cue_time(seconds)
        m = CUE_RE.match(text)
        assert m, text
        mm, ss, ff = (int(g) for g in m.groups())
        assert ss < 60 and ff < 75
        assert abs(mm * 60 + ss + ff / 75 - seconds) <= 1 / 150 + 1e-9
        if seconds >= 3600:
            assert mm >= 60, f"{seconds}s rendered as {text}: looks like HH:MM:SS"
        seconds += 7.37


def test_to_frames_and_hms():
    assert to_frames(2) == 150
    assert format_hms(3753.9) == "1:02:33"
    assert format_hms(59) == "0:00:59"


def test_hostile_timestamps_are_timecode_errors():
    import pytest

    from boardtape.chapters.timecode import TimecodeError, format_hms, parse_timestamp

    for value in ("9" * 400, "9" * 400 + ":00", "9" * 5000, "\uff11\uff12:00", "\u0661:00"):
        with pytest.raises(TimecodeError):
            parse_timestamp(value)
    for value in (-1, float("nan")):
        with pytest.raises(TimecodeError):
            format_hms(value)


@pytest.mark.parametrize("value", [10**400, -(10**400)])
def test_huge_numbers_are_timecode_errors(value):
    with pytest.raises(TimecodeError):
        parse_timestamp(value)


@pytest.mark.parametrize("value", [True, False, 10**400, "1.5", None, float("nan"), -1])
def test_to_frames_rejects_non_seconds(value):
    with pytest.raises(TimecodeError):
        to_frames(value)  # type: ignore[arg-type]


def test_to_frames_accepts_float_subclasses():
    class Seconds(float):
        def __repr__(self) -> str:
            return f"Seconds({float.__repr__(self)})"

    assert to_frames(Seconds(0.1)) == to_frames(0.1) == 8


@pytest.mark.parametrize(
    ("seconds", "frames"),
    [(0.06, 5), (0.02, 2), (0.1, 8), (1.1, 83), (2.3, 173), (0.006666, 0), (0.0066667, 1)],
)
def test_to_frames_rounds_the_decimal_value_half_up(seconds: float, frames: int):
    # 0.06 is stored as 0.05999...; its decimal value 0.06 is 4.5 frames, so 5.
    assert to_frames(seconds) == frames


def test_format_cue_time_uses_the_decimal_value():
    assert format_cue_time(0.06) == "00:00:05"


# ---- absurd timestamps never reach the frame arithmetic as a non-ValueError --------


@pytest.mark.parametrize(
    "raw",
    [
        "9" * 27,  # parsed as 1e27: used to raise decimal.InvalidOperation in to_frames
        "9" * 32,
        "9" * 26 + ".5",
        "99999999999999999999999:00",
        "9999999999999999:59:59",
        "1000:00:01",  # one second past the bound
        "60000:01",
        3_600_001,
        1e27,
        1.7976931348623157e308,
    ],
)
def test_timestamps_past_1000_hours_are_timecode_errors(raw: object):
    with pytest.raises(TimecodeError, match="beyond 1000 hours"):
        parse_timestamp(raw)


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [("1000:00:00", 3_600_000.0), ("60000:00", 3_600_000.0), (3_600_000, 3_600_000.0)],
)
def test_the_1000_hour_bound_is_inclusive(raw: object, seconds: float):
    from boardtape.chapters.timecode import MAX_TIMESTAMP_SECONDS

    assert parse_timestamp(raw) == seconds == MAX_TIMESTAMP_SECONDS
    assert format_cue_time(seconds) == "60000:00:00"  # minutes are never wrapped into hours


@pytest.mark.parametrize(
    ("seconds", "frames"),
    [
        (1e27, 75 * 10**27),
        # the shortest decimal (repr) is what counts, not the binary value
        (1.2345678901234568e26, 75 * 123456789012345680000000000),
        (1.7976931348623157e308, 75 * 17976931348623157 * 10**292),
        (1e22 + 0.0, 75 * 10**22),
        (2.5e-7, 0),
        (5e-324, 0),
    ],
)
def test_to_frames_is_exact_for_any_finite_float(seconds: float, frames: int):
    assert to_frames(seconds) == frames
    format_cue_time(seconds)  # no decimal.InvalidOperation, no OverflowError


def test_to_frames_only_raises_value_errors():
    for bad in (math.inf, -math.inf, math.nan, -0.5, -1e300):
        with pytest.raises(ValueError):
            to_frames(bad)


@pytest.mark.parametrize(
    ("seconds", "frames"),
    # n + 0.5 frames rounds up; the decimal value is used, never the binary one
    [(1 / 150, 1), (3 / 150, 2), (0.06, 5), (0.3, 23), (1e-2, 1), (0.0066, 0)],
)
def test_to_frames_rounds_half_up_on_the_shortest_decimal(seconds: float, frames: int):
    assert to_frames(seconds) == frames


def test_the_longest_timestamp_fits_an_entry_time():
    """The parser's bound and the SDK's are the same 1000 hours."""
    from boardtape_sdk import MAX_START_MS, EntryTime

    seconds = parse_timestamp("1000:00:00")
    assert seconds is not None
    assert EntryTime(position=0, start_ms=round(seconds * 1000)).start_ms == MAX_START_MS

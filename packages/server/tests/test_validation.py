# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

import pytest
from pydantic import ValidationError

from boardtape.builtin.setlist_1001tl.parser import load_tracklist
from boardtape.chapters.planner import (
    CueTrack,
    PlanError,
    Skipped,
    group_entries,
    plan_chapters,
)
from boardtape_sdk import EntryTime, SetlistEntry, TimingSource, TrackRef

HERE = Path(__file__).parent
TRACKLISTS = HERE / "fixtures" / "tracklists"
GOLDEN = HERE / "golden"


def _plan(fixture, duration, max_tracks=99):
    c = load_tracklist(TRACKLISTS / fixture)
    return plan_chapters(group_entries(c.entries, c.times), duration, max_tracks)


def test_missing_and_out_of_bounds():
    plan = _plan("missing.json", duration=1800)
    kinds = [(type(e).__name__, getattr(e, "reason", None)) for e in plan.entries]
    assert kinds == [
        ("CueTrack", None),
        ("Skipped", "no timestamp"),
        ("Skipped", "no timestamp"),
        ("Skipped", "no timestamp"),
        ("CueTrack", None),
        ("Skipped", "unparseable timestamp 'soon-ish'"),
        ("Skipped", "non-monotonic 0:04:00 <= previous"),
        ("CueTrack", None),
        ("Skipped", "beyond end 0:30:00 >= 0:30:00"),
        ("Skipped", "beyond end 0:45:00 >= 0:30:00"),
        ("Skipped", "beyond end 1:20:00 >= 0:30:00"),
    ]
    assert [t.start for t in plan.tracks] == [0, 300, 720]
    assert [t.number for t in plan.tracks] == [1, 2, 3]


def test_first_track_forced_to_zero_keeps_original():
    plan = _plan("missing.json", duration=1800)
    first = plan.tracks[0]
    assert first.start == 0 and first.original == 30


def test_long_set_all_kept():
    plan = _plan("long_set.json", duration=10020)
    assert len(plan.tracks) == 64
    assert not plan.skipped
    assert plan.tracks[-1].start == 63 * 156


def test_long_set_truncated_audio_skips_tail():
    plan = _plan("long_set.json", duration=2 * 3600)
    assert all(t.start < 7200 for t in plan.tracks)
    assert all(s.reason.startswith("beyond end") for s in plan.skipped)
    assert len(plan.tracks) + len(plan.skipped) == 64


def test_track_cap_default_99():
    plan = _plan("over_99.json", duration=7500)
    assert len(plan.tracks) == 99
    assert len(plan.skipped) == 21
    assert all(s.reason == "track limit 99" for s in plan.skipped)


def test_track_cap_unlimited():
    plan = _plan("over_99.json", duration=7500, max_tracks=0)
    assert len(plan.tracks) == 120


def test_no_usable_timestamps():
    entries = [SetlistEntry(position=0, number="01", track=TrackRef(artist="A", title="B"))]
    with pytest.raises(PlanError, match="no usable"):
        plan_chapters(group_entries(entries, []), 100)


def test_chapters_follow_tracks():
    plan = _plan("mashups.json", duration=4300)
    chapters = plan.chapters()
    assert [c.start for c in chapters] == [0, 270, 555, 900, 3910]
    assert [c.end for c in chapters] == [270, 555, 900, 3910, 4300]
    assert chapters[0].title == "Synthetic Artist 01 - Opening Theme"


def test_a_chapter_that_names_no_artist_keeps_its_title_alone():
    """A source's ``Intro`` stays ``Intro``; the CUE sheet keeps its placeholder performer."""
    entries = [
        SetlistEntry(position=0, track=TrackRef(title="Intro")),
        SetlistEntry(position=1, track=TrackRef(artist="Synthetic Artist", title="Second")),
        SetlistEntry(position=2, kind="id"),
    ]
    times = [EntryTime(position=i, start_ms=i * 60_000) for i in range(3)]
    plan = plan_chapters(group_entries(entries, times), 300)
    assert [c.title for c in plan.chapters()] == ["Intro", "Synthetic Artist - Second", "ID"]
    assert [(t.performer, t.credited) for t in plan.tracks] == [
        ("Unknown Artist", False),
        ("Synthetic Artist", True),
        ("Unknown Artist", False),
    ]


def test_entries_types():
    plan = _plan("mashups.json", duration=4300)
    assert all(isinstance(e, CueTrack | Skipped) for e in plan.entries)


def test_confidence_threshold_skips_estimated_timings():
    entries = [
        SetlistEntry(position=i, track=TrackRef(artist=f"A{i}", title=f"T{i}")) for i in range(3)
    ]
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=60_000, source=TimingSource.ESTIMATED, confidence=0.3),
        EntryTime(position=2, start_ms=120_000),
    ]
    plan = plan_chapters(group_entries(entries, times, min_confidence=0.5), 300)
    assert [t.start for t in plan.tracks] == [0, 120]
    assert [s.reason for s in plan.skipped] == ["low confidence 0.30 < 0.50"]
    # default threshold keeps everything
    assert len(plan_chapters(group_entries(entries, times), 300).tracks) == 3


def test_low_confidence_entry_does_not_drag_down_a_confident_one_at_the_same_frame():
    entries = [
        SetlistEntry(position=i, track=TrackRef(artist=f"A{i}", title=f"T{i}")) for i in range(3)
    ]
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=60_000, source=TimingSource.ESTIMATED, confidence=0.1),
        EntryTime(position=2, start_ms=60_000),
    ]
    plan = plan_chapters(group_entries(entries, times, min_confidence=0.5), 300)
    assert [(t.title, t.start) for t in plan.tracks] == [("T0", 0), ("T2", 60)]
    assert [s.reason for s in plan.skipped] == ["low confidence 0.10 < 0.50"]


@pytest.mark.parametrize("duration", [0, -1, float("nan"), float("inf")])
def test_invalid_duration_is_a_plan_error(duration):
    entries = [SetlistEntry(position=0, track=TrackRef(artist="A", title="T"))]
    with pytest.raises(PlanError, match="invalid audio duration"):
        plan_chapters(group_entries(entries, [EntryTime(position=0, start_ms=0)]), duration)


def test_negative_start_is_rejected_by_the_model():
    with pytest.raises(ValidationError):
        EntryTime(position=0, start_ms=-1000)


@pytest.mark.parametrize("max_tracks", [-1, -99])
def test_negative_track_limit_is_a_value_error(max_tracks):
    entries = [SetlistEntry(position=0, track=TrackRef(artist="A", title="T"))]
    with pytest.raises(ValueError, match="max_tracks") as err:
        plan_chapters(group_entries(entries, [EntryTime(position=0, start_ms=0)]), 100, max_tracks)
    assert not isinstance(err.value, PlanError)  # not "no usable timestamps"


def test_skip_reasons_use_the_rounding_of_the_frame_checks():
    entries = [
        SetlistEntry(position=i, track=TrackRef(artist=f"A{i}", title=f"T{i}")) for i in range(4)
    ]
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=600_000),
        EntryTime(position=2, start_ms=599_990),  # one frame before the previous track
        # 1799.995 s rounds up to the end of a 1800 s recording
        EntryTime(position=3, start_ms=1_799_995),
    ]
    plan = plan_chapters(group_entries(entries, times), 1800)
    assert [t.title for t in plan.tracks] == ["T0", "T1"]
    assert [s.reason for s in plan.skipped] == [
        "non-monotonic 0:09:59 <= previous",
        "beyond end 0:30:00 >= 0:30:00",  # was "0:29:59 >= 0:30:00"
    ]


def _entries(n: int) -> list[SetlistEntry]:
    return [
        SetlistEntry(position=i, track=TrackRef(artist=f"A{i}", title=f"T{i}")) for i in range(n)
    ]


def test_a_timing_exactly_at_the_confidence_threshold_is_kept():
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=60_000, source=TimingSource.ESTIMATED, confidence=0.5),
    ]
    plan = plan_chapters(group_entries(_entries(2), times, min_confidence=0.5), 300)
    assert [t.start for t in plan.tracks] == [0, 60]
    assert not plan.skipped


def test_timings_in_the_same_frame_merge_even_if_the_floats_differ():
    """60.000 s and 60.005 s are both frame 4500: one chapter, not a non-monotonic skip."""
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=60_000),
        EntryTime(position=2, start_ms=60_005),
    ]
    groups = group_entries(_entries(3), times)
    assert [[e.position for e in g.entries] for g in groups] == [[0], [1, 2]]
    plan = plan_chapters(groups, 300)
    assert [(t.title, t.start) for t in plan.tracks] == [("T0", 0), ("T1 w/ A2 - T2", 60)]
    assert not plan.skipped


def test_an_equal_frame_after_an_untimed_row_is_not_a_second_chapter():
    """The untimed row keeps the two from merging; the second must still be skipped."""
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=60_000),
        # position 2 has no timestamp
        EntryTime(position=3, start_ms=60_000),
    ]
    plan = plan_chapters(group_entries(_entries(4), times), 300)
    assert [t.start for t in plan.tracks] == [0, 60]
    assert [s.reason for s in plan.skipped] == ["no timestamp", "non-monotonic 0:01:00 <= previous"]
    starts = [c.start for c in plan.chapters()]
    assert len(starts) == len(set(starts))  # no zero-length chapter

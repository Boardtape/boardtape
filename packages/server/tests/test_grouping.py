# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

import pytest

from boardtape.builtin.setlist_1001tl.parser import load_tracklist
from boardtape.chapters.planner import PlanError, group_entries
from boardtape_sdk.models import MAX_START_MS, EntryTime, SetlistEntry, TrackRef
from boardtape_sdk.timecode import TimecodeError, parse_timestamp

HERE = Path(__file__).parent
TRACKLISTS = HERE / "fixtures" / "tracklists"
GOLDEN = HERE / "golden"


def _row(i, artist, title, ts, number=None, is_with=False):
    entry = SetlistEntry(
        position=i,
        number=number,
        parent_position=max(i - 1, 0) if is_with else None,
        track=TrackRef(artist=artist, title=title),
    )
    return entry, _time(i, ts)


def _time(i, ts):
    if ts is None:
        return None
    try:
        seconds = parse_timestamp(ts)
    except TimecodeError:
        return EntryTime(position=i, start_ms=None, raw=ts)
    return (
        None if seconds is None else EntryTime(position=i, start_ms=round(seconds * 1000), raw=ts)
    )


def group_rows(rows):
    entries = [e for e, _ in rows]
    times = [t for _, t in rows if t is not None]
    return group_entries(entries, times)


def _fixture_groups(name):
    c = load_tracklist(TRACKLISTS / name)
    return group_entries(c.entries, c.times)


def test_mashup_fixture_groups():
    groups = _fixture_groups("mashups.json")
    assert [g.seconds for g in groups] == [0, 270, 555, 900, 3910]
    # w/ row without its own timestamp merged into the preceding track
    assert groups[1].title == "Warehouse Tool w/ Synthetic Artist 03 - Acapella One"
    # chain of w/ rows (one with the same, one with a different timestamp) -> one group
    assert len(groups[2].entries) == 3
    assert groups[2].performer == "Synthetic Artist 04"
    assert groups[2].title == (
        "Rolling Bass w/ Synthetic Artist 05 - Vocal Loop w/ Synthetic Artist 06 - Hook Edit"
    )
    # numbered row with the exact same timestamp is concurrent -> merged
    assert [e.track.title for e in groups[3].entries] == ["Peak Time", "Concurrent Partner"]
    # w/ row with "[?]" still merges, does not create a track
    assert len(groups[4].entries) == 2


def test_orphan_with_row_becomes_track():
    groups = group_rows([_row(0, "A", "Solo", "0:00", "w/", True), _row(1, "B", "Next", "1:00")])
    assert len(groups) == 2
    assert groups[0].title == "Solo"


def test_with_row_supplies_missing_timestamp():
    groups = group_rows(
        [
            _row(0, "A", "One", "0:00"),
            _row(1, "B", "Two", None),
            _row(2, "C", "Three", "3:00", "w/", True),
        ]
    )
    assert [g.seconds for g in groups] == [0, 180]
    assert groups[1].display == "B - Two w/ C - Three"


def test_unparseable_flagged():
    (g,) = group_rows([_row(0, "A", "One", "later")])
    assert g.seconds is None and g.invalid


def test_missing_title_and_artist_display():
    (g,) = group_rows([_row(0, "", "", "0:00")])
    assert g.performer == "Unknown Artist"
    assert g.title == "ID"


def test_with_entry_joins_its_parent_group_not_just_the_previous_one():
    entries = [
        SetlistEntry(position=0, track=TrackRef(artist="A0", title="T0")),
        SetlistEntry(position=1, track=TrackRef(artist="A1", title="T1")),
        SetlistEntry(position=2, parent_position=1, track=TrackRef(artist="A2", title="T2")),
        SetlistEntry(position=3, parent_position=2, track=TrackRef(artist="A3", title="T3")),
    ]
    times = [EntryTime(position=0, start_ms=0), EntryTime(position=1, start_ms=60_000)]
    groups = group_entries(entries, times)
    assert [[e.position for e in g.entries] for g in groups] == [[0], [1, 2, 3]]


def test_with_entry_with_unknown_parent_is_kept_as_a_track():
    entries = [
        SetlistEntry(position=0, track=TrackRef(artist="A0", title="T0")),
        SetlistEntry(position=1, parent_position=99, track=TrackRef(artist="A1", title="T1")),
    ]
    times = [EntryTime(position=0, start_ms=0), EntryTime(position=1, start_ms=60_000)]
    assert [[e.position for e in g.entries] for g in group_entries(entries, times)] == [[0], [1]]


def test_absurd_timestamps_are_unparseable_not_a_crash():
    """27 digits used to parse, then crash to_frames with decimal.InvalidOperation."""
    from boardtape.chapters.planner import plan_chapters

    rows = [
        _row(0, "A", "Opener", "0:00"),
        _row(1, "B", "Huge", "9" * 27),
        _row(2, "C", "Past the bound", "1000:00:01"),
        _row(3, "D", "Closer", "10:00"),
    ]
    groups = group_rows(rows)
    assert [g.invalid for g in groups] == [False, True, True, False]
    plan = plan_chapters(groups, duration=3600)
    assert [t.title for t in plan.tracks] == ["Opener", "Closer"]
    assert [s.reason for s in plan.skipped] == [
        f"unparseable timestamp {'9' * 27!r}",
        "unparseable timestamp '1000:00:01'",
    ]


def test_huge_stored_times_are_planned_past_the_end():
    """The largest start_ms EntryTime allows (no parse step) still plans cleanly."""
    from boardtape.chapters.planner import plan_chapters

    entries = [
        SetlistEntry(position=i, track=TrackRef(artist="A", title=f"T{i}")) for i in range(3)
    ]
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime(position=1, start_ms=MAX_START_MS - 1),
        EntryTime(position=2, start_ms=MAX_START_MS),  # the same frame as the one before
    ]
    groups = group_entries(entries, times)
    assert len(groups) == 2
    plan = plan_chapters(groups, duration=60)
    assert len(plan.tracks) == 1
    assert plan.skipped[0].reason.startswith("beyond end ")


@pytest.mark.parametrize("start_ms", [10**400, MAX_START_MS + 1, -1])
def test_an_out_of_range_start_is_a_plan_error(start_ms: int):
    """EntryTime refuses these; one built without validation must not overflow."""
    entries = [
        SetlistEntry(position=i, track=TrackRef(artist="A", title=f"T{i}")) for i in range(2)
    ]
    times = [
        EntryTime(position=0, start_ms=0),
        EntryTime.model_construct(position=1, start_ms=start_ms),
    ]
    with pytest.raises(PlanError, match=r"^entry 1: start time out of range"):
        group_entries(entries, times)

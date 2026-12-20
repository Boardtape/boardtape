# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""CUE rendering, compared against golden files.

The port was proven against the prototype's goldens (commit fa49c5b): the first
Boardtape commit renders them byte for byte. The goldens now carry a fixed,
version-free generator line, so a release doesn't touch them, and name the
source item neutrally (``REM SOURCE`` and ``REM SOURCE_ID``, ADR-0010), with
the tracklist's page as ``REM TRACKLIST_URL``.

Regenerate goldens after an intentional format change with:
    UPDATE_GOLDEN=1 uv run pytest packages/server/tests/test_render.py
The variable only counts when the run names this file (see conftest.py); the
rewritten cases are reported as skipped, never as passed.
"""

import os
import re
from pathlib import Path

import pytest

from boardtape import __version__
from boardtape.builtin.setlist_1001tl.parser import load_tracklist
from boardtape.chapters.planner import group_entries, plan_chapters
from boardtape.renditions.cue import CueError, CueHeader, cue_quote, render_cue
from boardtape_sdk import SetlistEntry, TrackRef

HERE = Path(__file__).parent
TRACKLISTS = HERE / "fixtures" / "tracklists"
GOLDEN = HERE / "golden"

#: Fixed so the goldens don't change with every version bump.
GOLDEN_GENERATOR = "boardtape"

CASES = [
    ("long_set.json", 10020, 99),
    ("mashups.json", 4300, 99),
    ("missing.json", 1800, 99),
    ("unicode.json", 3000, 99),
    ("over_99.json", 7500, 0),
]

INDEX_RE = re.compile(r"^    INDEX 01 (\d{2,}):([0-5]\d):([0-6]\d|7[0-4])$")


def _render(fixture, duration, max_tracks, generator=GOLDEN_GENERATOR):
    c = load_tracklist(TRACKLISTS / fixture)
    assert c.recording is not None
    plan = plan_chapters(group_entries(c.entries, c.times), duration, max_tracks)
    audio = f"Synthetic_Set [{c.recording.id}].m4a"
    header = CueHeader(
        performer=c.performer or "Synthetic Uploader",
        title=c.title or "",
        source=c.recording.source,
        source_id=c.recording.id,
        tracklist_url=c.source_url or "",
        generator=generator,
    )
    return render_cue(plan, header, audio)


@pytest.mark.parametrize(("fixture", "duration", "max_tracks"), CASES)
def test_golden(fixture, duration, max_tracks, update_golden: bool):
    text = _render(fixture, duration, max_tracks)
    golden = GOLDEN / fixture.replace(".json", ".cue")
    if update_golden:
        changed = not golden.exists() or golden.read_bytes() != text.encode("utf-8")
        golden.write_bytes(text.encode("utf-8"))
        # Never a pass: a rewritten golden has compared nothing.
        pytest.skip(f"{golden.name} {'rewritten' if changed else 'unchanged'}; review the diff")
    assert text.encode("utf-8") == golden.read_bytes()


def test_update_golden_is_not_visible_to_tests():
    assert "UPDATE_GOLDEN" not in os.environ  # conftest decides; see UPDATE_GOLDEN_ENV


@pytest.mark.parametrize(("fixture", "duration", "max_tracks"), CASES)
def test_index_lines_valid_and_increasing(fixture, duration, max_tracks):
    text = _render(fixture, duration, max_tracks)
    frames = []
    for line in text.splitlines():
        if "INDEX" not in line:
            continue
        m = INDEX_RE.match(line)
        assert m, f"bad INDEX line: {line!r}"
        mm, ss, ff = (int(g) for g in m.groups())
        frames.append((mm * 60 + ss) * 75 + ff)
    assert frames[0] == 0
    assert frames == sorted(frames) and len(set(frames)) == len(frames)
    assert not re.search(r"INDEX 01 \d+:\d\d:\d\d:\d\d", text)  # never HH:MM:SS:FF


def test_long_set_indexes_past_two_hours_use_minutes():
    text = _render("long_set.json", 10020, 99)
    assert "INDEX 01 163:48:00" in text  # 2:43:48
    assert "INDEX 01 65:00:00" in text  # from the "65:00" overflow form


def test_over_99_with_unlimited_renders_three_digit_track():
    text = _render("over_99.json", 7500, 0)
    assert "  TRACK 120 AUDIO" in text


def test_unicode_preserved_and_quotes_sanitized():
    text = _render("unicode.json", 3000, 99)
    assert 'PERFORMER "DJ Zoë Ångström"' in text
    assert "TITLE \"Live at 'Plaza Ñandú' — Ørsted Hall 東京\"" in text
    assert "TITLE \"Ночной 'Поезд' w/ Łódź Kraków - Zażółć gęślą jaźń\"" in text
    assert "Αστέρι 🌟" in text
    for line in text.splitlines():
        assert line.count('"') in (0, 2), line


def test_render_is_deterministic():
    assert _render("mashups.json", 4300, 99) == _render("mashups.json", 4300, 99)


def test_skipped_rem_lines_present():
    text = _render("missing.json", 1800, 99)
    assert 'REM SKIPPED "Gap Artist 02 - Unknown Time" (no timestamp)' in text
    assert "REM ORIGINAL_START 0:00:30" in text
    assert text.count("REM SKIPPED") == 8


def test_cue_quote():
    assert cue_quote('a "b"\n c') == "a 'b' c"


def test_default_generator_is_boardtape():
    golden = _render("mashups.json", 4300, 99).splitlines()
    current = _render("mashups.json", 4300, 99, generator=CueHeader("", "").generator).splitlines()
    assert current[1] == f'REM COMMENT "boardtape {__version__}"'
    assert [i for i, (a, b) in enumerate(zip(golden, current, strict=True)) if a != b] == [1]


def test_file_basename_is_passed_in():
    text = _render("mashups.json", 4300, 99)
    assert 'FILE "Synthetic_Set [SyntheticB2].m4a" WAVE' in text


def test_cue_quote_drops_control_characters():
    assert cue_quote("a\x00b\x07c\x1b[31m") == "a b c [31m"


@pytest.mark.parametrize(
    "name", ['Live at "Club".m4a', "two  spaces.m4a", " lead.m4a", "line\nbreak.m4a", "a/b.m4a", ""]
)
def test_file_name_is_never_rewritten(name):
    c = load_tracklist(TRACKLISTS / "mashups.json")
    plan = plan_chapters(group_entries(c.entries, c.times), 4300)
    with pytest.raises(CueError):
        render_cue(plan, CueHeader("P", "T"), name)


def test_rem_keys_cannot_inject_lines():
    c = load_tracklist(TRACKLISTS / "mashups.json")
    plan = plan_chapters(group_entries(c.entries, c.times), 4300)
    with pytest.raises(CueError, match="invalid REM key"):
        render_cue(plan, CueHeader("P", "T", remarks=(("X\nFILE", "v"),)), "a.m4a")


def test_rem_values_cannot_inject_lines():
    c = load_tracklist(TRACKLISTS / "mashups.json")
    plan = plan_chapters(group_entries(c.entries, c.times), 4300)
    hostile = 'x\nFILE "evil.wav" WAVE\r\n  TRACK 01 AUDIO\x00"quoted"'
    text = render_cue(plan, CueHeader("P", "T", remarks=(("NOTE", hostile),)), "a.m4a")
    lines = text.splitlines()
    assert "REM NOTE x FILE 'evil.wav' WAVE TRACK 01 AUDIO 'quoted'" in lines
    assert [line for line in lines if line.startswith("FILE")] == ['FILE "a.m4a" WAVE']
    assert len(text.split("\n")) == len(lines) + 1  # no stray carriage returns either


def test_title_falls_back_to_the_file_name_without_its_extension():
    c = load_tracklist(TRACKLISTS / "mashups.json")
    plan = plan_chapters(group_entries(c.entries, c.times), 4300)
    text = render_cue(plan, CueHeader("P", ""), "Synthetic Live 2026.01.01.m4a")
    assert 'TITLE "Synthetic Live 2026.01.01"' in text.splitlines()


def test_a_plan_with_no_tracks_is_one_track_with_every_row_skipped():
    """SET-8: a tracklist with no timings is the whole recording, its rows skipped."""
    entries = (
        SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title="First")),
        SetlistEntry(position=1, track=TrackRef(artist="Synthetic Two", title="Second")),
    )
    groups = group_entries(entries, ())
    with pytest.raises(ValueError, match="no usable timestamps"):
        plan_chapters(groups, 600.0)
    plan = plan_chapters(groups, 600.0, allow_empty=True)
    assert plan.tracks == [] and plan.chapters() == []
    text = render_cue(plan, CueHeader(performer="Synthetic DJ", title="Synthetic Set"), "set.m4a")
    assert text.splitlines()[-8:] == [
        'FILE "set.m4a" WAVE',
        "  TRACK 01 AUDIO",
        '    PERFORMER "Synthetic DJ"',
        '    TITLE "Synthetic Set"',
        "    REM WHOLE_RECORDING",
        "    INDEX 01 00:00:00",
        '    REM SKIPPED "Synthetic One - First" (no timestamp)',
        '    REM SKIPPED "Synthetic Two - Second" (no timestamp)',
    ]

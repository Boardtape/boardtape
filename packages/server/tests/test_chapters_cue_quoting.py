# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every value in a CUE sheet goes through cue_quote: no field can add a line or a quote."""

import pytest

from boardtape.chapters.planner import ChapterPlan, CueTrack, Skipped
from boardtape.renditions.cue import CueHeader, render_cue

#: Would end the quoted value, start a FILE line, and add a NUL, if left raw.
HOSTILE = 'v"\r\nFILE "evil.wav" WAVE\x00\x1b[2J'
QUOTED = "v' FILE 'evil.wav' WAVE [2J"


def _plan() -> ChapterPlan:
    return ChapterPlan(
        duration=600,
        entries=[
            Skipped(display=HOSTILE, reason=HOSTILE),  # before the first track
            CueTrack(number=1, performer=HOSTILE, title=HOSTILE, start=0, original=0),
            Skipped(display=HOSTILE, reason=HOSTILE),  # inside a track
        ],
    )


@pytest.fixture
def lines() -> list[str]:
    header = CueHeader(
        performer=HOSTILE,
        title=HOSTILE,
        source=HOSTILE,
        source_id=HOSTILE,
        tracklist_url=HOSTILE,
        remarks=(("NOTE", HOSTILE),),
        genre=HOSTILE,
        generator=HOSTILE,
    )
    text = render_cue(_plan(), header, "a.m4a")
    assert "\r" not in text and "\x00" not in text and "\x1b" not in text
    return text.split("\n")[:-1]


def test_only_one_file_line(lines):
    assert [line for line in lines if line.lstrip().startswith("FILE")] == ['FILE "a.m4a" WAVE']


@pytest.mark.parametrize(
    "expected",
    [
        f'REM GENRE "{QUOTED}"',
        f'REM COMMENT "{QUOTED}"',
        f'REM SOURCE "{QUOTED}"',
        f'REM SOURCE_ID "{QUOTED}"',
        f'REM TRACKLIST_URL "{QUOTED}"',
        f"REM NOTE {QUOTED}",
        f'PERFORMER "{QUOTED}"',
        f'TITLE "{QUOTED}"',
        f'  REM SKIPPED "{QUOTED}" ({QUOTED})',
        f'    PERFORMER "{QUOTED}"',
        f'    TITLE "{QUOTED}"',
        f'    REM SKIPPED "{QUOTED}" ({QUOTED})',
    ],
)
def test_every_field_is_quoted(lines, expected):
    assert expected in lines


def test_each_value_has_exactly_two_double_quotes(lines):
    for line in lines:
        if '"' in line:
            assert line.count('"') == 2, line

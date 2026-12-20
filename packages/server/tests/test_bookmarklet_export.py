# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The bookmarklet's export, as its node tests produce it, loads in the parser.

clients/bookmarklet/test/extract.test.mjs checks that the extractor still emits
exactly fixtures/tracklists/bookmarklet_export.json, a ``boardtape.tracklist/1``
document; this side checks that the server reads that file the way the
bookmarklet means it. fixtures/tracklists/superset_export.json is the same set
as the bookmarklet exported it before ADR-0010, in ``superset.tracklist/1``: it
must still import as before.
"""

from datetime import UTC, datetime
from pathlib import Path

from boardtape.builtin.setlist_1001tl.parser import load_tracklist

FIXTURE = Path(__file__).parent / "fixtures" / "tracklists" / "bookmarklet_export.json"
LEGACY = FIXTURE.with_name("superset_export.json")


def test_bookmarklet_export_header():
    t = load_tracklist(FIXTURE)
    assert t.recording is not None
    assert t.recording.source == "youtube"
    assert t.recording.id == "SyntheticB2"
    assert t.recording.url == "https://www.youtube.com/watch?v=SyntheticB2"
    assert t.title == "DJ Placeholder @ Synthetic Hall"
    assert t.performer == "DJ Placeholder"
    assert t.source_url == "https://www.1001tracklists.com/tracklist/synthetic/synthetic-set.html"
    assert t.extracted_at == datetime(2026, 1, 1, tzinfo=UTC)


def test_bookmarklet_export_with_row_points_at_its_parent():
    t = load_tracklist(FIXTURE)
    assert [(e.position, e.number, e.parent_position) for e in t.entries] == [
        (0, "01", None),
        (1, "02", None),
        (2, "w/", 1),
        (3, "03", None),
    ]
    assert t.entries[2].track.artist == "Synthetic Artist 03"
    assert t.entries[2].track.title == "Acapella One"
    assert t.entries[3].track.label == "SYNTH"


def test_bookmarklet_export_entry_times():
    t = load_tracklist(FIXTURE)
    # The w/ row has no timestamp, so it gets no EntryTime.
    assert [(x.position, x.start_ms, x.raw) for x in t.times] == [
        (0, 0, "0:00"),
        (1, 270_000, "4:30"),
        (3, 3_753_000, "1:02:33"),
    ]


def test_the_superset_export_of_the_same_set_imports_as_before():
    legacy = load_tracklist(LEGACY)
    current = load_tracklist(FIXTURE)
    assert legacy.recording is not None and current.recording is not None
    # The same recording: a ref's identity is its source, kind and id, never its link.
    assert legacy.recording == current.recording
    assert legacy.recording.url is None
    assert legacy.model_dump(exclude={"recording"}) == current.model_dump(exclude={"recording"})

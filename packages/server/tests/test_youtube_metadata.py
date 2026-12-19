# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""metadata_from_info: one malformed chapter or thumbnail never sinks the document."""

import datetime as dt

import pytest

from boardtape.builtin.source_youtube.metadata import metadata_from_info

GOOD_CHAPTER = {"start_time": 0, "end_time": 60, "title": "One"}
GOOD_THUMB = {"url": "https://example.invalid/t.jpg", "width": 320, "height": 180}


@pytest.mark.parametrize(
    "bad",
    [
        {"start_time": "n/a", "title": "text start"},
        {"start_time": float("nan"), "title": "nan"},
        {"start_time": float("inf"), "title": "inf"},
        {"start_time": -5, "title": "negative"},
        {"start_time": True, "title": "bool"},
        {"start_time": 10, "end_time": "later", "title": "bad end keeps start"},
        {"title": "no start"},
        "not a mapping",
        None,
    ],
)
def test_malformed_chapter_is_skipped(bad):
    meta = metadata_from_info({"id": "SyntheticE5", "chapters": [GOOD_CHAPTER, bad]})
    starts = [(c.start_ms, c.title) for c in meta.chapters]
    assert starts[0] == (0, "One")
    if isinstance(bad, dict) and bad.get("title") == "bad end keeps start":
        assert starts[1] == (10_000, "bad end keeps start")
        assert meta.chapters[1].end_ms is None
    else:
        assert len(starts) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"url": "https://example.invalid/w.jpg", "width": "wide"},
        {"url": "https://example.invalid/h.jpg", "height": 12.5},
        {"url": "https://example.invalid/b.jpg", "width": True},
        {"url": "https://example.invalid/n.jpg", "width": float("nan")},
        {"url": "", "width": 1},
        {"width": 1},
        ["https://example.invalid/list.jpg"],
    ],
)
def test_malformed_thumbnail_is_skipped(bad):
    meta = metadata_from_info({"id": "SyntheticE5", "thumbnails": [GOOD_THUMB, bad]})
    assert [(t.url, t.width, t.height) for t in meta.thumbnails] == [
        ("https://example.invalid/t.jpg", 320, 180)
    ]


def test_integral_float_dimensions_are_kept():
    meta = metadata_from_info(
        {
            "id": "SyntheticE5",
            "thumbnails": [{"url": "https://example.invalid/f.jpg", "width": 640.0}],
        }
    )
    assert meta.thumbnails[0].width == 640


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        (True, None),
        (False, None),
        ("120", None),
        (float("nan"), None),
        (-1, None),
        (120, 120_000),
        (120.0004, 120_000),
        (1e308, None),  # finite, but its milliseconds are not
        (3600 * 1001, None),  # past the SDK's 1000-hour bound
    ],
)
def test_duration(duration, expected):
    meta = metadata_from_info({"id": "SyntheticE5", "duration": duration})
    assert meta.duration_ms == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("20250314", dt.date(2025, 3, 14)),
        ("20251301", None),
        ("00000000", None),
        ("2025-03-14", None),
        (20250314, None),
        ("", None),
    ],
)
def test_upload_date_is_a_date(value, expected):
    assert metadata_from_info({"id": "SyntheticE5", "upload_date": value}).upload_date == expected


@pytest.mark.parametrize("value", ["oops", 3, {"a": 1}])
def test_non_list_chapters_and_thumbnails_are_ignored(value):
    meta = metadata_from_info({"id": "SyntheticE5", "chapters": value, "thumbnails": value})
    assert meta.chapters == () and meta.thumbnails == ()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("is_live", "live"),
        ("is_upcoming", "upcoming"),
        ("post_live", "post_live"),
        ("was_live", "none"),
        ("not_live", "none"),
        ("something_new", "unknown"),
        (None, "unknown"),
        (3, "unknown"),
    ],
)
def test_live_status(value, expected):
    """yt-dlp's live_status becomes the SDK's, so the core can refuse a live item (ING-5)."""
    info = {"id": "SyntheticLive1", "title": "Synthetic Stream"}
    if value is not None:
        info["live_status"] = value
    assert metadata_from_info(info).live_status == expected

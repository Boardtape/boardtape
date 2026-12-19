# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import datetime as dt
import shutil

import pytest
from mutagen.mp4 import MP4, MP4Tags

from boardtape.builtin.source_youtube.metadata import (
    baseline_normalize,
    metadata_from_info,
    youtube_id_from_name,
)
from boardtape.renditions import tags as tagging
from boardtape.renditions.tags import apply_tags, normalize_artist, set_tags_from_setlist
from boardtape_sdk import SourceMetadata


def mp4_tags(path) -> MP4Tags:
    tags = MP4(path).tags
    assert tags is not None, f"{path} has no MP4 tags"
    return tags


def test_normalize_artist():
    assert normalize_artist("  Some  Channel - Topic ") == "Some Channel"
    assert normalize_artist("Café\u200b Olé") == "Café Olé"
    assert normalize_artist("Some Channel - topic") == "Some Channel"
    assert normalize_artist("Some Channel  -  TOPIC") == "Some Channel"
    assert normalize_artist("Topical - Topics") == "Topical - Topics"  # the suffix only


def _copy(tiny_m4a, tmp_path, name="SyntheticE5.m4a"):  # argv.py names downloads %(id)s.%(ext)s
    dst = tmp_path / name
    shutil.copyfile(tiny_m4a, dst)
    return dst


@pytest.mark.ffmpeg
def test_baseline_uses_source_metadata(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    meta = metadata_from_info(
        {
            "id": "SyntheticE5",
            "uploader": "Ñandú Venue TV - Topic",
            "title": "Ñandú Night — Full Set",
            "upload_date": "20250314",
        }
    )
    assert baseline_normalize(audio, meta, youtube_id="SyntheticE5") is True
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["Ñandú Venue TV"]
    assert tags[tagging.ALBUM_ARTIST] == ["Ñandú Venue TV"]
    assert tags[tagging.ALBUM] == ["Ñandú Night — Full Set"]
    assert tags[tagging.GENRE_KEY] == ["DJ Set"]
    assert tags[tagging.DATE] == ["2025"]
    assert bytes(tags[tagging.YOUTUBE_ID][0]) == b"SyntheticE5"
    assert "covr" in tags  # untouched


@pytest.mark.ffmpeg
def test_the_genre_is_the_library_s(tiny_m4a, tmp_path):
    """LIB-2: the genre is a library setting, "DJ Set" when the library keeps the default."""
    audio = _copy(tiny_m4a, tmp_path)
    assert baseline_normalize(audio, None, youtube_id="SyntheticE5", genre="Synthetic Concert")
    assert mp4_tags(audio)[tagging.GENRE_KEY] == ["Synthetic Concert"]
    set_tags_from_setlist(
        audio,
        performer="Synthetic Performer",
        title="Synthetic Set",
        youtube_id="SyntheticE5",
        source_url="https://setlists.example.test/synthetic",
        genre="Synthetic Festival",
    )
    assert mp4_tags(audio)[tagging.GENRE_KEY] == ["Synthetic Festival"]
    # Once a tracklist is known, the baseline still enforces the library's genre.
    assert baseline_normalize(audio, None, youtube_id="SyntheticE5", genre="Synthetic Concert")
    assert mp4_tags(audio)[tagging.GENRE_KEY] == ["Synthetic Concert"]


@pytest.mark.ffmpeg
def test_baseline_falls_back_to_existing_tags_and_is_idempotent(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    assert baseline_normalize(audio, None, youtube_id="SyntheticE5") is True
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["Synthetic Channel"]
    assert bytes(tags[tagging.YOUTUBE_ID][0]) == b"SyntheticE5"
    before = (audio.stat().st_mtime_ns, audio.read_bytes())
    assert baseline_normalize(audio, None, youtube_id="SyntheticE5") is False
    assert (audio.stat().st_mtime_ns, audio.read_bytes()) == before


@pytest.mark.ffmpeg
def test_tracklist_tags_win_and_baseline_respects_them(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    set_tags_from_setlist(
        audio,
        performer="DJ Zoë Ångström",
        title="東京 Live",
        youtube_id="SyntheticE5",
        source_url="https://www.1001tracklists.com/tracklist/synthetic/x.html",
    )
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["DJ Zoë Ångström"]
    assert tags[tagging.ALBUM_ARTIST] == ["DJ Zoë Ångström"]
    assert tags[tagging.ALBUM] == ["東京 Live"]
    assert bytes(tags[tagging.TRACKLIST_URL][0]).startswith(b"https://")
    # A later baseline pass, with the source's own metadata (which names the
    # channel), must not revert the DJ name or the album to it.
    meta = SourceMetadata(
        id="SyntheticE5",
        uploader="Synthetic Channel - Topic",
        title="Synthetic Upload Title",
        upload_date=dt.date(2025, 3, 14),
    )
    assert baseline_normalize(audio, meta, youtube_id="SyntheticE5") is False  # genre already set
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["DJ Zoë Ångström"]
    assert tags[tagging.ALBUM_ARTIST] == ["DJ Zoë Ångström"]
    assert tags[tagging.ALBUM] == ["東京 Live"]


@pytest.mark.ffmpeg
def test_dry_run_writes_nothing(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    before = audio.read_bytes()
    assert baseline_normalize(audio, None, youtube_id="SyntheticE5", dry_run=True) is True
    assert audio.read_bytes() == before


@pytest.mark.ffmpeg
@pytest.mark.parametrize(
    ("name", "explicit", "expected"),
    [
        ("SyntheticE5.m4a", None, b"SyntheticE5"),  # job workdir naming, no metadata
        ("Synthetic_Set [SyntheticE5].m4a", None, b"SyntheticE5"),  # prototype naming
        ("renamed.m4a", "SyntheticE5", b"SyntheticE5"),  # the job's SourceRef.id
        ("SyntheticE5.m4a", "SyntheticF6", b"SyntheticF6"),  # explicit id wins
    ],
)
def test_baseline_writes_youtube_id_without_metadata(tiny_m4a, tmp_path, name, explicit, expected):
    audio = _copy(tiny_m4a, tmp_path, name=name)
    baseline_normalize(audio, None, youtube_id=explicit)
    assert bytes(mp4_tags(audio)[tagging.YOUTUBE_ID][0]) == expected


#: "20250314" in full-width digits, which ``\d`` would match.
FULLWIDTH_DATE = "".join(chr(0xFF10 + int(d)) for d in "20250314")


@pytest.mark.ffmpeg
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("renamed.m4a", None),  # nothing usable: no tag at all
        ("SyntheticE5.m4a", b"SyntheticE5"),  # the file name is the next fallback
    ],
)
def test_baseline_ignores_a_malformed_info_json_id(tiny_m4a, tmp_path, name, expected):
    audio = _copy(tiny_m4a, tmp_path, name=name)
    meta = metadata_from_info(
        {"id": "SyntheticE5\nINJECTED", "title": "T", "upload_date": FULLWIDTH_DATE}
    )
    baseline_normalize(audio, meta, youtube_id=None)
    tags = mp4_tags(audio)
    assert tags is not None
    values = tags.get(tagging.YOUTUBE_ID)
    assert (bytes(values[0]) if values else None) == expected
    assert tagging.DATE not in tags  # full-width digits are not a YYYYMMDD date


def test_baseline_rejects_a_malformed_explicit_id(tmp_path):
    with pytest.raises(ValueError, match="invalid YouTube id"):
        baseline_normalize(tmp_path / "x.m4a", None, youtube_id="SyntheticE5\n")


def test_id_from_name(tmp_path):
    assert youtube_id_from_name(tmp_path / "X_[y] [Synth_ID-01].m4a") == "Synth_ID-01"
    assert youtube_id_from_name(tmp_path / "Synth_ID-01.m4a") == "Synth_ID-01"
    assert youtube_id_from_name(tmp_path / "no-id.m4a") is None
    assert youtube_id_from_name(tmp_path / "Synth_ID-012.m4a") is None  # 12 characters
    assert youtube_id_from_name(tmp_path / "Synth_ID-01.m4a.part") is None
    assert youtube_id_from_name(tmp_path / "Synth_ID-01.info.json") is None


def test_metadata_from_info_maps_chapters_and_thumbnails():
    meta = metadata_from_info(
        {
            "id": "SyntheticE5",
            "title": "Synthetic",
            "duration": 120,
            "chapters": [{"start_time": 0, "end_time": 60, "title": "One"}, {"title": "broken"}],
            "thumbnails": [{"url": "https://example.invalid/t.jpg", "width": 320}],
        }
    )
    assert [(c.start_ms, c.end_ms, c.title) for c in meta.chapters] == [(0, 60_000, "One")]
    assert meta.thumbnails[0].width == 320
    assert meta.duration_ms == 120_000
    assert meta.uploader is None


@pytest.mark.ffmpeg
def test_setlist_without_a_performer_keeps_the_existing_artist(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    assert apply_tags(audio, {tagging.ARTIST: "Existing Artist"}) is True
    set_tags_from_setlist(
        audio,
        performer="  ",
        title="Synthetic Live",
        youtube_id="SyntheticE5",
        source_url="https://tracklists.example.invalid/x.html",
    )
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["Existing Artist"]
    assert tags[tagging.ALBUM_ARTIST] == ["Existing Artist"]
    assert tags[tagging.ALBUM] == ["Synthetic Live"]


@pytest.mark.ffmpeg
def test_the_existing_artist_fallback_is_normalised(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    apply_tags(audio, {tagging.ARTIST: "Synthetic Channel - Topic"})
    assert mp4_tags(audio)[tagging.ARTIST] == ["Synthetic Channel - Topic"]
    set_tags_from_setlist(
        audio,
        performer="",
        title="Synthetic Live",
        youtube_id="SyntheticE6",
        source_url="https://tracklists.example.invalid/y.html",
    )
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["Synthetic Channel"]
    assert tags[tagging.ALBUM_ARTIST] == ["Synthetic Channel"]


@pytest.mark.ffmpeg
def test_empty_values_never_overwrite_tags(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    before = audio.read_bytes()
    updates = {tagging.TITLE: "", tagging.YOUTUBE_ID: "", tagging.ALBUM: None}
    assert apply_tags(audio, updates) is False
    assert audio.read_bytes() == before
    tags = mp4_tags(audio)
    assert tags[tagging.TITLE] == ["Synthetic Upload Title"]
    assert tagging.YOUTUBE_ID not in tags and tagging.ALBUM not in tags

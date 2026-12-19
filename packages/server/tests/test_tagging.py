# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import datetime as dt
import shutil

import pytest
from mutagen.mp4 import MP4, MP4Tags

from boardtape.builtin.source_youtube.metadata import metadata_from_info
from boardtape.renditions import tags as tagging
from boardtape.renditions.tags import (
    PublicationTags,
    apply_tags,
    normalize_artist,
    write_publication_tags,
)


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


def _copy(tiny_m4a, tmp_path, name="SyntheticE5.m4a"):
    dst = tmp_path / name
    shutil.copyfile(tiny_m4a, dst)
    return dst


def tags_for(**changes) -> PublicationTags:
    values = {
        "source": "synthetic",
        "source_id": "SyntheticE5",
        "performer": "Ñandú Venue TV - Topic",
        "title": "Ñandú Night — Full Set",
        "date": dt.date(2025, 3, 14),
    }
    return PublicationTags(**(values | changes))


@pytest.mark.ffmpeg
def test_publication_tags_name_the_source_neutrally(tiny_m4a, tmp_path):
    """ADR-0010, PUB-4: SOURCE and SOURCE_ID, never a source's own tag name."""
    audio = _copy(tiny_m4a, tmp_path)
    assert write_publication_tags(audio, tags_for()) is True
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["Ñandú Venue TV"]
    assert tags[tagging.ALBUM_ARTIST] == ["Ñandú Venue TV"]
    assert tags[tagging.ALBUM] == ["Ñandú Night — Full Set"]
    assert tags[tagging.TITLE] == ["Ñandú Night — Full Set"]
    assert tags[tagging.GENRE_KEY] == ["DJ Set"]
    assert tags[tagging.DATE] == ["2025-03-14"]
    assert bytes(tags[tagging.SOURCE][0]) == b"synthetic"
    assert bytes(tags[tagging.SOURCE_ID][0]) == b"SyntheticE5"
    assert tagging.TRACKLIST_URL not in tags
    assert not [key for key in tags if "YOUTUBE" in key]
    assert "covr" in tags  # untouched


@pytest.mark.ffmpeg
def test_exclusive_tags_leave_no_tag_of_the_file_s_own(tiny_m4a, tmp_path):
    """#188: a published file carries the core's tags only, not the source's."""
    from mutagen.mp4 import MP4

    audio = _copy(tiny_m4a, tmp_path)
    mp4 = MP4(audio)
    assert mp4.tags is not None
    mp4.tags["desc"] = ["A synthetic description"]
    mp4.tags["ldes"] = ["A synthetic synopsis"]
    mp4.tags["\xa9cmt"] = ["A synthetic comment"]
    mp4.tags["----:com.apple.iTunes:SYNTHETIC"] = [b"value"]
    mp4.save()

    assert write_publication_tags(audio, tags_for(date=None), exclusive=True) is True
    tags = mp4_tags(audio)
    assert set(tags.keys()) == {
        tagging.ARTIST,
        tagging.ALBUM_ARTIST,
        tagging.ALBUM,
        tagging.TITLE,
        tagging.GENRE_KEY,
        tagging.SOURCE,
        tagging.SOURCE_ID,
    }
    # Run again: nothing changes.
    assert write_publication_tags(audio, tags_for(date=None), exclusive=True) is False


@pytest.mark.ffmpeg
def test_the_genre_is_the_library_s(tiny_m4a, tmp_path):
    """LIB-2: the genre is a library setting, "DJ Set" when the library keeps the default."""
    audio = _copy(tiny_m4a, tmp_path)
    assert write_publication_tags(audio, tags_for(genre="Synthetic Concert"))
    assert mp4_tags(audio)[tagging.GENRE_KEY] == ["Synthetic Concert"]
    assert write_publication_tags(audio, tags_for(genre="  "))
    assert mp4_tags(audio)[tagging.GENRE_KEY] == ["DJ Set"]


@pytest.mark.ffmpeg
def test_an_edited_value_replaces_the_source_s(tiny_m4a, tmp_path):
    """PUB-5: the operator's title, performer and date, not the source's, go into the tags."""
    audio = _copy(tiny_m4a, tmp_path)
    write_publication_tags(audio, tags_for())
    edited = tags_for(
        performer="DJ Zoë Ångström",
        title="東京 Live",
        date=dt.date(2024, 12, 31),
        tracklist_url="https://setlists.example.test/synthetic",
    )
    assert write_publication_tags(audio, edited) is True
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["DJ Zoë Ångström"]
    assert tags[tagging.ALBUM] == ["東京 Live"]
    assert tags[tagging.DATE] == ["2024-12-31"]
    assert bytes(tags[tagging.TRACKLIST_URL][0]) == b"https://setlists.example.test/synthetic"


@pytest.mark.ffmpeg
def test_an_absent_value_keeps_the_file_s_own_tag(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    assert write_publication_tags(audio, tags_for(performer=None, title=None, date=None))
    tags = mp4_tags(audio)
    assert tags[tagging.ARTIST] == ["Synthetic Channel - Topic"]  # tiny_m4a's own
    assert tagging.DATE not in tags


@pytest.mark.ffmpeg
def test_writing_the_same_tags_again_changes_nothing(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    assert write_publication_tags(audio, tags_for()) is True
    before = (audio.stat().st_mtime_ns, audio.read_bytes())
    assert write_publication_tags(audio, tags_for()) is False
    assert (audio.stat().st_mtime_ns, audio.read_bytes()) == before


@pytest.mark.ffmpeg
def test_dry_run_writes_nothing(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    before = audio.read_bytes()
    assert write_publication_tags(audio, tags_for(), dry_run=True) is True
    assert audio.read_bytes() == before


#: "20250314" in full-width digits, which ``\d`` would match.
FULLWIDTH_DATE = "".join(chr(0xFF10 + int(d)) for d in "20250314")


def test_metadata_from_info_refuses_a_full_width_date():
    meta = metadata_from_info({"id": "SyntheticE5", "title": "T", "upload_date": FULLWIDTH_DATE})
    assert meta.upload_date is None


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
def test_empty_values_never_overwrite_tags(tiny_m4a, tmp_path):
    audio = _copy(tiny_m4a, tmp_path)
    before = audio.read_bytes()
    updates = {tagging.TITLE: "", tagging.SOURCE_ID: "", tagging.ALBUM: None}
    assert apply_tags(audio, updates) is False
    assert audio.read_bytes() == before
    tags = mp4_tags(audio)
    assert tags[tagging.TITLE] == ["Synthetic Upload Title"]
    assert tagging.SOURCE_ID not in tags and tagging.ALBUM not in tags

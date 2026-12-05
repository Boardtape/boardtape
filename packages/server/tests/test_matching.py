# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import-dir detector: bracket-safe source-id matching (ported from audio matching)."""

import os
from pathlib import Path

import pytest

from boardtape.builtin.storage_local.detect import find_by_source_id as find_audio
from boardtape.builtin.storage_local.detect import index_by_source_id


@pytest.fixture
def library(tmp_path: Path) -> Path:
    root = tmp_path / "library"
    root.mkdir()
    return root


@pytest.fixture
def place_audio(library: Path):
    """Create <library>/<uploader>/<title> [<id>].m4a (empty)."""

    def _place(youtube_id, *, uploader="Synthetic_Uploader", title="Synthetic_Set"):
        d = library / uploader
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{title} [{youtube_id}].m4a"
        path.write_bytes(b"")
        return path

    return _place


def test_brackets_in_title_do_not_confuse_matching(library, place_audio):
    # "[a-z]" in a title would be a glob character class; must be a literal match.
    target = place_audio("Synth_ID-01", title="Set_[a-z]_Edition")
    place_audio("Synth_ID-02", title="Set_[a-z]_Edition")
    assert find_audio(library, "Synth_ID-01") == [target]


def test_ids_with_dash_and_underscore(library, place_audio):
    a = place_audio("-_-_-_-_-_-")
    assert find_audio(library, "-_-_-_-_-_-") == [a]


def test_zero_one_many(library, place_audio):
    assert find_audio(library, "SyntheticZ9") == []
    one = place_audio("SyntheticZ9", uploader="Uploader_A")
    assert find_audio(library, "SyntheticZ9") == [one]
    two = place_audio("SyntheticZ9", uploader="Uploader_B")
    assert find_audio(library, "SyntheticZ9") == [one, two]


def test_ignores_hidden_temp_and_other_extensions(library, place_audio):
    real = place_audio("SyntheticZ9")
    (real.parent / f".{real.name}.boardtape-tmp").write_bytes(b"")
    (real.parent / "Other [SyntheticZ9].webm").write_bytes(b"")
    (real.parent / "Other [SyntheticZ9].m4a.part").write_bytes(b"")
    assert find_audio(library, "SyntheticZ9") == [real]


def test_top_level_file_and_missing_root(library, tmp_path):
    top = library / "Loose [SyntheticZ9].m4a"
    top.write_bytes(b"")
    assert find_audio(library, "SyntheticZ9") == [top]
    assert find_audio(tmp_path / "nope", "SyntheticZ9") == []


def test_other_suffixes_on_request(library, place_audio):
    m4a = place_audio("SyntheticZ9")
    flac = m4a.with_name("Synthetic_Set [SyntheticZ9].flac")
    flac.write_bytes(b"")
    assert find_audio(library, "SyntheticZ9", suffixes=(".m4a", ".flac")) == [flac, m4a]


def test_single_suffix_string(library, place_audio):
    m4a = place_audio("SyntheticZ9")
    assert find_audio(library, "SyntheticZ9", suffixes=".m4a") == [m4a]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_unreadable_subdirectory_is_skipped(library, place_audio, caplog):
    a = place_audio("SyntheticZ9", uploader="Uploader_A")
    locked = place_audio("SyntheticZ9", uploader="Uploader_B").parent
    c = place_audio("SyntheticZ9", uploader="Uploader_C")
    locked.chmod(0)
    try:
        assert find_audio(library, "SyntheticZ9") == [a, c]
    finally:
        locked.chmod(0o755)
    assert "Uploader_B" in caplog.text


# ---- symlinks are never followed ----------------------------------------------------


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    db = data / "boardtape.db"
    db.write_bytes(b"secret")
    (data / "Stolen [SyntheticZ9].m4a").write_bytes(b"secret")
    return db


def test_symlinked_files_are_skipped(library, place_audio, secret):
    real = place_audio("SyntheticZ9")
    (real.parent / "Leak [SyntheticZ9].m4a").symlink_to(secret)
    (library / "Top Leak [SyntheticZ9].m4a").symlink_to(secret)
    assert find_audio(library, "SyntheticZ9") == [real]
    assert index_by_source_id(library) == {"SyntheticZ9": [real]}


def test_symlinked_uploader_directories_are_skipped(library, secret):
    (library / "uploader").symlink_to(secret.parent, target_is_directory=True)
    assert find_audio(library, "SyntheticZ9") == []
    assert index_by_source_id(library) == {}


def test_a_symlinked_root_is_still_scanned(tmp_path, library, place_audio):
    real = place_audio("SyntheticZ9")
    link = tmp_path / "import"
    link.symlink_to(library, target_is_directory=True)
    expected = [link / real.parent.name / real.name]
    assert find_audio(link, "SyntheticZ9") == expected
    assert index_by_source_id(link) == {"SyntheticZ9": expected}


def test_an_uploader_dir_swapped_for_a_symlink_is_not_followed(
    library, place_audio, secret, monkeypatch
):
    """The uploader directory is opened with O_NOFOLLOW, not re-resolved by path."""
    place_audio("SyntheticZ9", uploader="Uploader_A")
    real_open = os.open

    def swap(path, flags, *args, **kw):
        if path == "Uploader_A":
            (library / "Uploader_A").rename(library / "moved")
            (library / "Uploader_A").symlink_to(secret.parent, target_is_directory=True)
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", swap)
    assert find_audio(library, "SyntheticZ9") == []


def test_unreadable_directory_names_are_escaped_in_the_log(library, caplog, monkeypatch):
    evil = "x\x1b[2J\x1b]0;owned\x07\nERROR forged"
    (library / evil).mkdir()
    real_open = os.open

    def deny(path, flags, *args, **kw):
        if path == evil:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", deny)
    assert find_audio(library, "SyntheticZ9") == []
    (record,) = caplog.records
    message = record.getMessage()
    assert "\x1b" not in message and "\x07" not in message and "\n" not in message
    assert "\\x1b[2J" in message and "\\n" in message


# ---- one pass for many ids ----------------------------------------------------------


def test_index_agrees_with_find(library, place_audio):
    ids = ["Synth_ID-01", "Synth_ID-02", "-_-_-_-_-_-", "a[b", "b", ""]
    place_audio("Synth_ID-01", uploader="Uploader_A", title="Set_[a-z]_Edition")
    place_audio("Synth_ID-01", uploader="Uploader_B")
    place_audio("Synth_ID-02", title="Set_[Synth_ID-01]")
    place_audio("-_-_-_-_-_-")
    place_audio("a[b", title="Odd")  # "Odd [a[b].m4a" ends with both "[a[b]" and "[b]"
    place_audio("", title="Empty")
    (library / "Loose [Synth_ID-02].m4a").write_bytes(b"")
    (library / "Loose [Synth_ID-02].flac").write_bytes(b"")
    (library / ".Hidden [Synth_ID-02].m4a").write_bytes(b"")
    (library / "No id.m4a").write_bytes(b"")
    for suffixes in (".m4a", (".m4a", ".flac"), ()):
        index = index_by_source_id(library, suffixes)
        for source_id in [*ids, *index]:  # agree both ways, odd bracketed keys included
            assert index.get(source_id, []) == find_audio(library, source_id, suffixes)
    assert index_by_source_id(library)["Synth_ID-01"] == find_audio(library, "Synth_ID-01")
    assert len(find_audio(library, "Synth_ID-01")) == 2


def test_index_scans_the_tree_once(library, place_audio, monkeypatch):
    for n in range(5):
        place_audio(f"SyntheticZ{n}", uploader=f"Uploader_{n}")
    calls = []
    real_scandir = os.scandir

    def counting(path):
        calls.append(path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", counting)
    index = index_by_source_id(library)
    assert sorted(index) == [f"SyntheticZ{n}" for n in range(5)]
    assert len(calls) == 6  # the root and each uploader directory, once

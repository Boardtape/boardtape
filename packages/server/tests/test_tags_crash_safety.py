# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tagging never leaves a half-written file: tags go into a copy that is renamed over."""

import errno
import shutil
import subprocess
import sys
from pathlib import Path

import mutagen.mp4
import pytest
from mutagen.mp4 import MP4

from boardtape.renditions import tags as tagging
from boardtape.renditions.tags import TagError, apply_tags

pytestmark = pytest.mark.ffmpeg

#: Big enough that mutagen must grow the metadata and move the audio data.
BIG_ALBUM = "x" * 300_000


@pytest.fixture
def work(tiny_m4a: Path, tmp_path: Path) -> Path:
    audio = tmp_path / "SyntheticE5.m4a"
    shutil.copyfile(tiny_m4a, audio)
    return audio


def _sabotage_mutagen(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> list[str]:
    """Make mutagen's data move damage the file it writes to, then fail with ``error``."""
    hits: list[str] = []

    def damaging(fobj, *_args, **_kwargs):
        hits.append(getattr(fobj, "name", "?"))
        fobj.seek(0)
        fobj.write(b"\0" * 4096)  # what a half-done move leaves behind
        raise error

    monkeypatch.setattr(mutagen.mp4, "resize_bytes", damaging)
    monkeypatch.setattr(mutagen.mp4, "insert_bytes", damaging)
    return hits


def test_a_failure_mid_save_leaves_the_original_and_no_temp(work, monkeypatch):
    before = work.read_bytes()
    hits = _sabotage_mutagen(monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    with pytest.raises(TagError, match=r"cannot save tags to 'SyntheticE5\.m4a'"):
        apply_tags(work, {tagging.ALBUM: BIG_ALBUM})
    assert hits, "the sabotaged mutagen write never ran"
    assert work.read_bytes() == before
    assert sorted(p.name for p in work.parent.iterdir()) == ["SyntheticE5.m4a"]


def test_an_interrupt_mid_save_leaves_the_original_and_no_temp(work, monkeypatch):
    before = work.read_bytes()
    _sabotage_mutagen(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        apply_tags(work, {tagging.ALBUM: BIG_ALBUM})
    assert work.read_bytes() == before
    assert sorted(p.name for p in work.parent.iterdir()) == ["SyntheticE5.m4a"]


def test_running_out_of_space_while_copying_is_a_tag_error(work, monkeypatch):
    before = work.read_bytes()

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfileobj", full)
    with pytest.raises(TagError, match="No space left on device"):
        apply_tags(work, {tagging.ALBUM: "Synthetic Album"})
    assert work.read_bytes() == before
    assert sorted(p.name for p in work.parent.iterdir()) == ["SyntheticE5.m4a"]


#: A process killed (no cleanup at all) while mutagen is moving the audio data.
KILLED_MID_SAVE = """
import os, sys
from pathlib import Path
import mutagen.mp4
from boardtape.renditions.tags import ALBUM, apply_tags

def killed(fobj, *args, **kwargs):
    fobj.seek(0)
    fobj.write(b"\\0" * 4096)
    fobj.flush()
    os._exit(9)

mutagen.mp4.resize_bytes = mutagen.mp4.insert_bytes = killed
apply_tags(Path(sys.argv[1]), {ALBUM: "x" * 300000})
"""


def test_a_process_killed_mid_save_leaves_the_original_intact(work):
    before = work.read_bytes()
    proc = subprocess.run([sys.executable, "-c", KILLED_MID_SAVE, str(work)], check=False)
    assert proc.returncode == 9
    assert work.read_bytes() == before
    # Only a hidden temp may be left behind, for sweep_stale_tmp to remove.
    leftovers = [p.name for p in work.parent.iterdir() if p != work]
    assert all(n.startswith(".") and n.endswith(".boardtape-tmp") for n in leftovers)


def test_a_save_replaces_the_file_and_keeps_its_mode(work):
    work.chmod(0o640)
    inode = work.stat().st_ino
    assert apply_tags(work, {tagging.ALBUM: BIG_ALBUM}) is True
    st = work.stat()
    assert st.st_ino != inode  # a new file, renamed into place
    assert oct(st.st_mode & 0o7777) == "0o640"
    assert MP4(work).tags[tagging.ALBUM] == [BIG_ALBUM]  # type: ignore[index]
    assert sorted(p.name for p in work.parent.iterdir()) == ["SyntheticE5.m4a"]


def test_a_save_never_copies_setuid_or_setgid_bits(work):
    work.chmod(0o6755)
    assert apply_tags(work, {tagging.ALBUM: "Synthetic Album"}) is True
    assert oct(work.stat().st_mode & 0o7777) == "0o755"


def test_nothing_is_copied_when_no_tag_changes(work, monkeypatch):
    apply_tags(work, {tagging.ALBUM: "Synthetic Album"})
    before = (work.stat().st_ino, work.stat().st_mtime_ns, work.read_bytes())

    def no_copy(_path):
        raise AssertionError("a temp copy was made although nothing changed")

    monkeypatch.setattr(f"{tagging.__name__}.make_tmp_sibling", no_copy)
    assert apply_tags(work, {tagging.ALBUM: "Synthetic Album"}) is False
    assert (work.stat().st_ino, work.stat().st_mtime_ns, work.read_bytes()) == before


def test_the_temp_copy_is_hidden_and_next_to_the_file(work, monkeypatch):
    seen: list[Path] = []
    from boardtape.storage.atomic import make_tmp_sibling as real

    def spy(path):
        tmp = real(path)
        seen.append(tmp)
        return tmp

    monkeypatch.setattr(f"{tagging.__name__}.make_tmp_sibling", spy)
    apply_tags(work, {tagging.ALBUM: "Synthetic Album"})
    assert len(seen) == 1
    assert seen[0].parent == work.parent
    assert seen[0].name.startswith(".") and seen[0].name.endswith(".boardtape-tmp")
    assert not seen[0].exists()


def test_album_artist_is_the_aart_atom(work):
    """Players read the album artist from ``aART``; the constant must not drift."""
    tagging.write_publication_tags(
        work,
        tagging.PublicationTags(
            source="synthetic",
            source_id="SyntheticE5",
            performer="DJ Synthetic - Topic",
            title="Synthetic Live",
            tracklist_url="https://tracklists.example.invalid/x.html",
        ),
    )
    raw = MP4(work).tags
    assert raw is not None
    assert raw["aART"] == ["DJ Synthetic"]
    assert raw["\xa9ART"] == ["DJ Synthetic"]
    assert raw["\xa9alb"] == ["Synthetic Live"]
    assert raw["\xa9gen"] == ["DJ Set"]
    assert bytes(raw["----:com.apple.iTunes:SOURCE"][0]) == b"synthetic"
    assert bytes(raw["----:com.apple.iTunes:SOURCE_ID"][0]) == b"SyntheticE5"


def test_a_failed_directory_fsync_is_a_tag_error(work, monkeypatch):
    from boardtape.renditions import _replace

    def eio(_path):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(_replace, "fsync_dir", eio)
    with pytest.raises(TagError, match="Input/output error"):
        apply_tags(work, {tagging.ALBUM: "Synthetic Album"})
    assert sorted(p.name for p in work.parent.iterdir()) == ["SyntheticE5.m4a"]

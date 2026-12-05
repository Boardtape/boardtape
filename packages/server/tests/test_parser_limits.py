# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tracklist files that are not regular files, files that grow, and rows that merge.

``load_tracklist`` reads only a regular file, never through a final symlink and
never past ``MAX_BYTES``. Rows that the chapter planner merges into one chapter
(``w/`` rows and rows sharing a timestamp) are capped together.
"""

import json
import os
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from boardtape.builtin.setlist_1001tl import parser as tl
from boardtape.builtin.setlist_1001tl.parser import TracklistError, load_tracklist
from boardtape.chapters.planner import group_entries


def _doc(tracks: list[dict]) -> dict:
    return {"schema": "superset.tracklist/1", "youtube_id": "SyntheticZ9", "tracks": tracks}


def _write(path: Path, tracks: list[dict] | None = None) -> Path:
    tracks = tracks or [{"number": "01", "artist": "A", "title": "B", "timestamp": "0:00"}]
    path.write_text(json.dumps(_doc(tracks)), encoding="utf-8")
    return path


@contextmanager
def _deadline(seconds: int = 5) -> Iterator[None]:
    def expire(*_a):
        raise TimeoutError("blocked")

    old = signal.signal(signal.SIGALRM, expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


# ---- what load_tracklist will read ---------------------------------------------------


def test_a_fifo_is_refused_without_blocking(tmp_path: Path):
    fifo = tmp_path / "SyntheticZ9.json"
    os.mkfifo(fifo)
    with _deadline(), pytest.raises(TracklistError, match="not a regular file"):
        load_tracklist(fifo)


@pytest.mark.skipif(not Path("/dev/zero").exists(), reason="needs /dev/zero")
def test_a_symlink_to_dev_zero_is_refused(tmp_path: Path):
    link = tmp_path / "SyntheticZ9.json"
    link.symlink_to("/dev/zero")
    with _deadline(), pytest.raises(TracklistError, match="is a symlink"):
        load_tracklist(link)


@pytest.mark.skipif(not Path("/dev/zero").exists(), reason="needs /dev/zero")
def test_a_device_is_refused(tmp_path: Path):
    with _deadline(), pytest.raises(TracklistError, match="not a regular file"):
        load_tracklist(Path("/dev/zero"))


def test_a_symlink_to_a_real_file_is_refused_too(tmp_path: Path):
    real = _write(tmp_path / "real.json")
    link = tmp_path / "SyntheticZ9.json"
    link.symlink_to(real)
    with pytest.raises(TracklistError, match="pass the file it points to"):
        load_tracklist(link)
    assert load_tracklist(real).entries  # the file itself is fine


def test_a_symlinked_parent_directory_is_fine(tmp_path: Path):
    real = tmp_path / "exports"
    real.mkdir()
    _write(real / "SyntheticZ9.json")
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    assert load_tracklist(tmp_path / "link" / "SyntheticZ9.json").entries


def test_a_missing_file_is_a_tracklist_error(tmp_path: Path):
    with pytest.raises(TracklistError, match="cannot open"):
        load_tracklist(tmp_path / "gone.json")


def test_a_file_that_grows_after_the_size_check_is_cut_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """fstat said small; the read still stops one byte past the limit."""
    path = _write(tmp_path / "SyntheticZ9.json")
    monkeypatch.setattr(tl, "MAX_BYTES", 10)
    real_fstat, real_read = os.fstat, os.read
    asked: list[int] = []

    class Small:
        def __init__(self, st):
            self.st_mode, self.st_size = st.st_mode, 0

    def read(fd: int, n: int) -> bytes:
        asked.append(n)
        return real_read(fd, n)

    monkeypatch.setattr(os, "fstat", lambda fd: Small(real_fstat(fd)))
    monkeypatch.setattr(os, "read", read)
    with pytest.raises(TracklistError, match=r"'SyntheticZ9.json' is over 10 bytes"):
        load_tracklist(path)
    assert sum(asked) <= 11


def test_the_read_flags_never_follow_or_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = _write(tmp_path / "SyntheticZ9.json")
    seen: list[int] = []
    real_open = os.open

    def spy(p, flags, *args, **kw):
        seen.append(flags)
        return real_open(p, flags, *args, **kw)

    monkeypatch.setattr(os, "open", spy)
    assert load_tracklist(path).entries
    (flags,) = seen
    assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK
    assert flags & (os.O_WRONLY | os.O_RDWR) == 0


# ---- rows merged into one chapter ----------------------------------------------------


def _row(n: int, ts: str | None = "0:00", **extra) -> dict:
    row = {"number": f"{n:02d}", "artist": f"A{n}", "title": f"T{n}", **extra}
    if ts is not None:
        row["timestamp"] = ts
    return row


def _largest_group(tracks: list[dict]) -> int:
    c = tl.parse_tracklist(_doc(tracks))
    return max(len(g.entries) for g in group_entries(c.entries, c.times))


def test_rows_sharing_a_timestamp_are_capped_like_w_rows():
    ok = [_row(n) for n in range(tl.MAX_GROUP_ROWS)] + [_row(99, "1:00")]
    assert _largest_group(ok) == tl.MAX_GROUP_ROWS
    too_many = [_row(n) for n in range(tl.MAX_GROUP_ROWS + 1)]
    with pytest.raises(TracklistError, match=rf"tracks\[33\]: more than {tl.MAX_GROUP_ROWS} rows"):
        tl.parse_tracklist(_doc(too_many))


def test_w_rows_and_same_timestamp_rows_count_together():
    tracks = [_row(0)]
    tracks += [{"number": "w/", "artist": "W", "title": "x"} for _ in range(20)]
    tracks += [_row(n) for n in range(1, tl.MAX_GROUP_ROWS - 20)]
    assert _largest_group(tracks) == tl.MAX_GROUP_ROWS
    with pytest.raises(TracklistError, match="would merge into one chapter"):
        tl.parse_tracklist(_doc([*tracks, _row(50)]))


def test_a_w_row_timestamp_starts_the_group_clock():
    """A head without a time takes its w/ row's time; later rows at that time merge."""
    tracks = [_row(0, None), {"number": "w/", "artist": "W", "title": "x", "timestamp": "0:10"}]
    tracks += [_row(n, "0:10") for n in range(1, tl.MAX_GROUP_ROWS - 1)]
    assert _largest_group(tracks) == tl.MAX_GROUP_ROWS
    with pytest.raises(TracklistError, match="would merge into one chapter"):
        tl.parse_tracklist(_doc([*tracks, _row(50, "0:10")]))


def test_times_within_one_frame_merge_and_are_counted():
    tracks = [_row(n, "0:00" if n % 2 else "0:00.005") for n in range(tl.MAX_GROUP_ROWS + 1)]
    with pytest.raises(TracklistError, match="would merge into one chapter"):
        tl.parse_tracklist(_doc(tracks))


def test_many_rows_without_timestamps_or_at_different_times_are_fine():
    untimed = [_row(n, None) for n in range(200)]
    assert len(tl.parse_tracklist(_doc(untimed)).entries) == 200
    spread = [_row(n, f"{n}:00") for n in range(200)]
    assert len(tl.parse_tracklist(_doc(spread)).entries) == 200
    unparsed = [_row(n, "??") for n in range(200)]
    assert len(tl.parse_tracklist(_doc(unparsed)).entries) == 200


def test_a_later_run_at_another_time_starts_a_new_count():
    tracks = [_row(n, "0:00") for n in range(tl.MAX_GROUP_ROWS)]
    tracks += [_row(n, "1:00") for n in range(tl.MAX_GROUP_ROWS)]
    tracks += [_row(n, "0:00") for n in range(tl.MAX_GROUP_ROWS)]  # not adjacent: not merged
    assert _largest_group(tracks) == tl.MAX_GROUP_ROWS

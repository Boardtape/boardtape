# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""write_chapters: every failure is a ChapterError with the original untouched."""

import contextlib
import errno
import os
import shutil
import signal
import stat
import time
from pathlib import Path

import pytest
from mutagen.mp4 import MP4

from boardtape.media.probe import Chapter
from boardtape.renditions.mp4_chapters import (
    ChapterError,
    ChapterOutOfMemory,
    memory_needed,
    remove_chapters,
    write_chapters,
)

CHAPTERS = [Chapter(0, 2, "One"), Chapter(2, 4, "Two"), Chapter(4, 6, "Three")]


@pytest.fixture
def audio(tiny_m4a: Path, tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    target = work / "Set.m4a"
    shutil.copyfile(tiny_m4a, target)
    return target


def assert_untouched(audio: Path, before: bytes) -> None:
    assert audio.read_bytes() == before
    assert sorted(p.name for p in audio.parent.iterdir()) == [audio.name]


def fake_tool(tmp_path: Path, script: str, name: str = "ffmpeg") -> Path:
    tool = tmp_path / name
    tool.write_text("#!/bin/sh\n" + script)
    tool.chmod(0o755)
    return tool


def wrapper_with_a_grandchild(tmp_path: Path) -> tuple[Path, Path]:
    """A wrapper script whose real work (a long sleep) runs in a grandchild."""
    pidfile = tmp_path / "grandchild.pid"
    return fake_tool(tmp_path, f"sleep 60 &\necho $! > '{pidfile}'\nwait\n"), pidfile


def wait_for_pid(pidfile: Path, timeout: float = 30.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(FileNotFoundError, ValueError):
            return int(pidfile.read_text().strip())
        time.sleep(0.02)
    raise AssertionError("the fake ffmpeg never started its child")


def assert_dies(pid: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            assert time.monotonic() < deadline, f"process {pid} outlived ffmpeg's timeout"
            time.sleep(0.02)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)  # never leak a sleeper, even when failing


# ---- ffmpeg ---------------------------------------------------------------------------


def test_a_timeout_kills_ffmpegs_grandchildren(audio, tmp_path, monkeypatch):
    # A generous timeout and deadlines: under a loaded run the wrapper must get to
    # start its grandchild before it is killed, and the kill takes time to land.
    tool, pidfile = wrapper_with_a_grandchild(tmp_path)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(tool))
    before = audio.read_bytes()
    with pytest.raises(ChapterError, match=r"^ffmpeg timed out after 3s$"):
        write_chapters(audio, CHAPTERS, timeout=3)
    assert_dies(wait_for_pid(pidfile))
    assert_untouched(audio, before)


def test_a_silent_ffmpeg_failure_names_the_exit_status(audio, tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(fake_tool(tmp_path, "exit 3\n")))
    before = audio.read_bytes()
    with pytest.raises(ChapterError) as err:
        write_chapters(audio, CHAPTERS)
    assert str(err.value) == "ffmpeg failed (exit status 3)"
    assert_untouched(audio, before)


def test_a_killed_ffmpeg_names_the_signal_and_the_memory(audio, tmp_path, monkeypatch):
    """#432: the system stops ffmpeg for want of memory; the error says how much it needs."""
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(fake_tool(tmp_path, "kill -9 $$\n")))
    before = audio.read_bytes()
    with pytest.raises(ChapterOutOfMemory) as err:
        write_chapters(audio, CHAPTERS)
    # 6 s at 44.1 kHz: 20 MiB and 259 frames.
    assert str(err.value) == (
        "ffmpeg failed (killed by signal 9 (SIGKILL)); the system most likely stopped it "
        "because it ran out of memory: a recording this long needs about 21 MiB for this step"
    )
    assert err.value.needed == memory_needed(MP4(audio).info.length, 44100)
    assert_untouched(audio, before)


def test_another_signal_is_not_called_a_want_of_memory(audio, tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(fake_tool(tmp_path, "kill -15 $$\n")))
    with pytest.raises(ChapterError) as err:
        write_chapters(audio, CHAPTERS)
    assert not isinstance(err.value, ChapterOutOfMemory)
    assert str(err.value) == "ffmpeg failed (killed by signal 15 (SIGTERM))"


def test_a_killed_check_is_a_want_of_memory_too(audio, tmp_path, monkeypatch):
    """The ffprobe that checks the remuxed file pays for the same index."""
    killer = fake_tool(tmp_path, "kill -9 $$\n", name="ffprobe")
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(killer))
    before = audio.read_bytes()
    with pytest.raises(ChapterOutOfMemory, match=r"^remuxed file failed verification: .*SIGKILL"):
        write_chapters(audio, CHAPTERS)
    assert_untouched(audio, before)


def test_removing_chapters_with_a_killed_ffprobe_is_a_want_of_memory(audio, tmp_path, monkeypatch):
    killer = fake_tool(tmp_path, "kill -9 $$\n", name="ffprobe")
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(killer))
    with pytest.raises(ChapterOutOfMemory, match=r"ran out of memory$") as err:
        remove_chapters(audio)
    assert err.value.needed is None


def test_memory_needed_follows_the_measured_line():
    """#432: about 20 MiB plus 150 bytes per AAC frame; 10 hours at 44.1 kHz is about 240 MiB."""
    assert memory_needed(0, 44100) == 20 * 2**20
    assert memory_needed(10 * 3600, 44100) == 20 * 2**20 + 150 * 1_550_391
    assert round(memory_needed(10 * 3600, 44100) / 2**20) == 242
    assert memory_needed(3600, 48000) > memory_needed(3600, 44100)
    assert memory_needed(-1, 44100) == memory_needed(3600, 0) == 20 * 2**20


def test_ffmpeg_stderr_follows_the_exit_status(audio, tmp_path, monkeypatch):
    script = "echo 'Invalid data found' >&2\nexit 1\n"
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(fake_tool(tmp_path, script)))
    with pytest.raises(ChapterError) as err:
        write_chapters(audio, CHAPTERS)
    assert str(err.value) == "ffmpeg failed (exit status 1): Invalid data found"


def test_a_non_executable_ffmpeg_is_a_chapter_error(audio, tmp_path, monkeypatch):
    tool = fake_tool(tmp_path, "exit 0\n")
    tool.chmod(0o644)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(tool))
    before = audio.read_bytes()
    with pytest.raises(ChapterError, match=r"is not executable; set tools\.ffmpeg"):
        write_chapters(audio, CHAPTERS)
    assert_untouched(audio, before)


def test_a_missing_ffmpeg_names_the_override(audio, tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(tmp_path / "nonexistent"))
    with pytest.raises(ChapterError, match=r"not found on PATH; set tools\.ffmpeg"):
        write_chapters(audio, CHAPTERS)


# ---- the replace ----------------------------------------------------------------------


def _fail(exc: OSError):
    def failing(*_args, **_kwargs):
        raise exc

    return failing


@pytest.mark.parametrize(
    ("name", "exc"),
    [
        ("replace", OSError(errno.EXDEV, "Cross-device link")),
        ("replace", PermissionError(errno.EACCES, "Permission denied")),
        ("fchmod", OSError(errno.EPERM, "Operation not permitted")),
        ("fsync", OSError(errno.EIO, "Input/output error")),
    ],
)
def test_os_errors_while_replacing_are_chapter_errors(audio, monkeypatch, name, exc):
    before = audio.read_bytes()
    monkeypatch.setattr(os, name, _fail(exc))
    with pytest.raises(ChapterError, match=f"cannot replace 'Set.m4a': {exc.strerror}"):
        write_chapters(audio, CHAPTERS, expected_duration=6.0)
    assert_untouched(audio, before)


def test_a_failed_directory_fsync_is_a_chapter_error(audio, monkeypatch):
    from boardtape.renditions import _replace

    monkeypatch.setattr(_replace, "fsync_dir", _fail(OSError(errno.EIO, "Input/output error")))
    with pytest.raises(ChapterError, match=r"cannot replace 'Set\.m4a': Input/output error"):
        write_chapters(audio, CHAPTERS, expected_duration=6.0)
    assert sorted(p.name for p in audio.parent.iterdir()) == [audio.name]


def test_fsync_being_unsupported_is_not_an_error(audio, monkeypatch):
    monkeypatch.setattr(os, "fsync", _fail(OSError(errno.EINVAL, "Invalid argument")))
    assert write_chapters(audio, CHAPTERS, expected_duration=6.0) is True


def test_a_read_only_directory_is_a_chapter_error(audio):
    before = audio.read_bytes()
    audio.parent.chmod(0o555)
    try:
        if os.access(audio.parent, os.W_OK):
            pytest.skip("running as a user that ignores directory permissions")
        with pytest.raises(ChapterError, match="cannot create temp files: Permission denied"):
            write_chapters(audio, CHAPTERS)
    finally:
        audio.parent.chmod(0o755)
    assert_untouched(audio, before)


def test_setuid_bits_are_never_carried_over(audio):
    audio.chmod(0o4755)
    assert write_chapters(audio, CHAPTERS, expected_duration=6.0) is True
    assert oct(stat.S_IMODE(audio.stat().st_mode)) == "0o755"


def test_the_files_own_mode_is_kept(audio):
    audio.chmod(0o640)
    assert write_chapters(audio, CHAPTERS, expected_duration=6.0) is True
    assert oct(stat.S_IMODE(audio.stat().st_mode)) == "0o640"

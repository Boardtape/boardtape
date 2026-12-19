# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import math
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from mutagen.mp4 import MP4, MP4Tags

from boardtape.media.probe import Chapter, ProbeError, probe
from boardtape.renditions.mp4_chapters import (
    MAX_TITLE_BYTES,
    ChapterError,
    chapter_title,
    chapters_match,
    escape_ffmeta,
    remove_chapters,
    render_ffmetadata,
    write_chapters,
)

CHAPTERS = [
    Chapter(0, 2, "Alpha Synth - First"),
    Chapter(2, 4, "Beta = Synth; #2 \\ 東京 w/ Gamma"),
    Chapter(4, 6, "Epsilon Synth - Third"),
]


def mp4_tags(path) -> MP4Tags:
    tags = MP4(path).tags
    assert tags is not None, f"{path} has no MP4 tags"
    return tags


def test_escape_ffmeta():
    assert escape_ffmeta("a=b;c#d\\e") == "a\\=b\\;c\\#d\\\\e"


def test_render_ffmetadata():
    text = render_ffmetadata(CHAPTERS[:2])
    assert text.splitlines() == [
        ";FFMETADATA1",
        "[CHAPTER]",
        "TIMEBASE=1/1000",
        "START=0",
        "END=2000",
        "title=Alpha Synth - First",
        "[CHAPTER]",
        "TIMEBASE=1/1000",
        "START=2000",
        "END=4000",
        "title=Beta \\= Synth\\; \\#2 \\\\ 東京 w/ Gamma",
    ]


def test_chapters_match():
    assert chapters_match(CHAPTERS, list(CHAPTERS))
    assert not chapters_match(CHAPTERS, CHAPTERS[:2])
    moved = [Chapter(0, 2, CHAPTERS[0].title), Chapter(2.5, 4, CHAPTERS[1].title), CHAPTERS[2]]
    assert not chapters_match(CHAPTERS, moved)


def test_a_renamed_setlist_with_the_same_times_does_not_match():
    """Same times, a corrected title: the chapters must be written again."""
    renamed = [CHAPTERS[0], Chapter(2, 4, "Beta Synth - Corrected"), CHAPTERS[2]]
    assert not chapters_match(CHAPTERS, renamed)
    assert not chapters_match(renamed, CHAPTERS)


@pytest.mark.ffmpeg
def test_write_chapters_roundtrip_keeps_tags_and_cover(tiny_m4a, tmp_path):
    audio = tmp_path / "Set [SyntheticE5].m4a"
    shutil.copyfile(tiny_m4a, audio)
    audio.chmod(0o644)
    assert write_chapters(audio, CHAPTERS, expected_duration=6.0) is True

    info = probe(audio)
    assert [(round(c.start, 3), c.title) for c in info.chapters] == [
        (c.start, c.title) for c in CHAPTERS
    ]
    assert abs(info.duration - 6.0) < 0.2
    tags = mp4_tags(audio)
    assert tags["\xa9nam"] == ["Synthetic Upload Title"]
    assert "covr" in tags and len(bytes(tags["covr"][0])) > 0
    assert oct(audio.stat().st_mode & 0o777) == "0o644"
    assert not list(tmp_path.glob(".*boardtape-tmp"))

    # second run: chapters already present -> untouched
    before = audio.read_bytes()
    assert write_chapters(audio, CHAPTERS, existing=info.chapters) is False
    assert audio.read_bytes() == before


@pytest.mark.ffmpeg
def test_remove_chapters_takes_them_all_out_and_keeps_the_tags(tiny_m4a, tmp_path):
    """PUB-1, #188: a file's own chapters can be taken away, with nothing else lost."""
    audio = tmp_path / "Set [SyntheticE5].m4a"
    shutil.copyfile(tiny_m4a, audio)
    assert write_chapters(audio, CHAPTERS, expected_duration=6.0) is True
    assert len(probe(audio).chapters) == len(CHAPTERS)

    assert remove_chapters(audio, expected_duration=6.0) is True
    info = probe(audio)
    assert info.chapters == ()
    assert abs(info.duration - 6.0) < 0.2
    tags = mp4_tags(audio)
    assert tags["\xa9nam"] == ["Synthetic Upload Title"]
    assert "covr" in tags
    assert not list(tmp_path.glob(".*boardtape-tmp"))

    # A file with no chapters is left as it is.
    before = audio.read_bytes()
    assert remove_chapters(audio) is False
    assert audio.read_bytes() == before


@pytest.mark.ffmpeg
def test_ffmpeg_failure_leaves_original(tiny_m4a, tmp_path, monkeypatch):
    audio = tmp_path / "Set [SyntheticE5].m4a"
    shutil.copyfile(tiny_m4a, audio)
    before = audio.read_bytes()
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", "false")
    with pytest.raises(ChapterError, match="ffmpeg failed"):
        write_chapters(audio, CHAPTERS)
    assert audio.read_bytes() == before
    assert not list(tmp_path.glob(".*boardtape-tmp"))


def test_missing_ffmpeg_binary(tmp_path, monkeypatch, tiny_m4a):
    audio = tmp_path / "Set [SyntheticE5].m4a"
    shutil.copyfile(tiny_m4a, audio)
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", "/nonexistent/ffmpeg")
    with pytest.raises(ChapterError, match="not found"):
        write_chapters(audio, CHAPTERS)


def test_empty_chapters_rejected(tmp_path):
    with pytest.raises(ChapterError):
        write_chapters(tmp_path / "x.m4a", [])


def test_chapter_title_is_one_line_without_controls_or_trailing_backslash():
    assert chapter_title("a\r[CHAPTER]\nSTART=6000") == "a [CHAPTER] START=6000"
    assert chapter_title("nul\x00here") == "nul here"
    assert chapter_title("ends with \\\\") == "ends with"
    # a space between backslashes must not leave one at the end ("a \\" escaped
    # the line break in ffmetadata, merging the next chapter into this one)
    assert chapter_title("a \\ \\") == "a"
    assert chapter_title("Title \\ \\  \\\\ ") == "Title"
    assert chapter_title("back\\slash \\ inside") == "back\\slash \\ inside"
    assert chapter_title("lone \ud800 surrogate") == "lone surrogate"


def test_chapter_title_truncates_on_a_character_boundary():
    title = chapter_title("Ж" * 200)  # 400 bytes
    assert len(title.encode()) <= MAX_TITLE_BYTES
    assert title == "Ж" * 127


def test_chapters_match_compares_against_the_stored_form():
    wanted = [Chapter(0, 2, "a\rb " + "Ж" * 200)]
    stored = [Chapter(0, 2, chapter_title(wanted[0].title))]
    assert chapters_match(stored, wanted)


HOSTILE = [
    Chapter(0, 2, "Carriage\r[CHAPTER]\rSTART=6000"),
    Chapter(2, 4, "Trailing backslash \\"),
    Chapter(4, 6, "Ж" * 128 + " nul\x00 tail"),
]


@pytest.mark.parametrize("name", ["-Set.m4a", "data:Set.m4a"])
def test_write_chapters_survives_hostile_titles_and_is_idempotent(
    tiny_m4a, tmp_path, monkeypatch, name
):
    # A relative name must stay a file name: a leading dash must not become an
    # ffprobe option, and "data:" must not select an ffmpeg protocol. Only the
    # file: prefix (on an absolute path) guarantees both.
    monkeypatch.chdir(tmp_path)
    audio = Path(name)
    shutil.copyfile(tiny_m4a, audio)
    assert write_chapters(audio, HOSTILE, expected_duration=6.0) is True
    info = probe(audio)
    assert [c.title for c in info.chapters] == [chapter_title(c.title) for c in HOSTILE]
    assert write_chapters(audio, HOSTILE, existing=info.chapters) is False


@pytest.mark.ffmpeg
def test_titles_ending_in_spaced_backslashes_round_trip(tiny_m4a, tmp_path):
    audio = tmp_path / "Set.m4a"
    shutil.copyfile(tiny_m4a, audio)
    chapters = [
        Chapter(0, 2, "Artist - Title \\ \\"),
        Chapter(2, 4, "Next"),
        Chapter(4, 6, "a \\ \\"),
    ]
    assert write_chapters(audio, chapters, expected_duration=6.0) is True
    info = probe(audio)
    assert [c.title for c in info.chapters] == ["Artist - Title", "Next", "a"]
    assert write_chapters(audio, chapters, existing=info.chapters) is False


@pytest.fixture
def ffmeta_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private temp directory for the .ffmeta files (parallel runs share the global one)."""
    private = tmp_path / "tempdir"
    private.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(private))
    return private


def _ffmeta_leftovers(directory: Path) -> list[str]:
    return [name for name in os.listdir(directory) if name.endswith(".ffmeta")]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0])
def test_invalid_chapter_times_are_a_chapter_error_and_leak_nothing(
    tiny_m4a, tmp_path, bad, ffmeta_dir
):
    audio = tmp_path / "Set.m4a"
    shutil.copyfile(tiny_m4a, audio)
    before = audio.read_bytes()
    with pytest.raises(ChapterError, match="invalid chapter"):
        write_chapters(audio, [Chapter(bad, 4, "x")])
    assert audio.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Set.m4a", "tempdir"]
    assert _ffmeta_leftovers(ffmeta_dir) == []


def test_interrupt_during_remux_removes_both_temp_files(tiny_m4a, tmp_path, monkeypatch):
    from boardtape.renditions import mp4_chapters

    audio = tmp_path / "Set.m4a"
    shutil.copyfile(tiny_m4a, audio)
    seen: list[Path] = []

    def interrupted(_audio, out, meta_path, *_args):
        seen.extend([out, meta_path])
        assert out.exists() and meta_path.exists()
        raise KeyboardInterrupt

    monkeypatch.setattr(mp4_chapters, "_remux", interrupted)
    with pytest.raises(KeyboardInterrupt):
        write_chapters(audio, CHAPTERS)
    assert len(seen) == 2 and not any(p.exists() for p in seen)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Set.m4a"]


def _fake_tool(tmp_path: Path, name: str, script: str) -> Path:
    tool = tmp_path / name
    tool.write_bytes(b"#!/bin/sh\n" + script.encode("latin-1"))
    tool.chmod(0o755)
    return tool


LATIN1_FAILURE = (
    "printf '/lib/x\\351.m4a: Invalid data found when processing input\\n' >&2\nexit 1\n"
)


def test_ffmpeg_stderr_that_is_not_utf8_is_still_a_chapter_error(tiny_m4a, tmp_path, monkeypatch):
    audio = tmp_path / "Set.m4a"
    shutil.copyfile(tiny_m4a, audio)
    monkeypatch.setenv(
        "BOARDTAPE__TOOLS__FFMPEG", str(_fake_tool(tmp_path, "ffmpeg", LATIN1_FAILURE))
    )
    with pytest.raises(ChapterError, match="Invalid data found") as err:
        write_chapters(audio, CHAPTERS)
    assert "/lib/x\ufffd.m4a" in str(err.value)


def test_ffmpeg_errors_cannot_inject_control_characters(tiny_m4a, tmp_path, monkeypatch):
    audio = tmp_path / "x\x1b[2J\x1b]0;owned\x07\nERROR forged.m4a"
    shutil.copyfile(tiny_m4a, audio)
    script = (
        'for a; do last=$a; done\nprintf "%s: Invalid data\\033[2J\\007\\n" "$last" >&2\nexit 1\n'
    )
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFMPEG", str(_fake_tool(tmp_path, "ffmpeg", script)))
    with pytest.raises(ChapterError, match="Invalid data") as err:
        write_chapters(audio, CHAPTERS)
    message = str(err.value)
    assert not any(ch in message for ch in "\x1b\x07\n"), repr(message)
    assert "\\x1b[2J" in message and "\\n" in message


def test_unreadable_mp4_names_the_file_escaped(tmp_path):
    audio = tmp_path / "x\x1b]0;owned\x07\nERROR forged.m4a"
    audio.write_bytes(b"not an mp4")
    with pytest.raises(ChapterError, match="cannot read MP4 tags") as err:
        write_chapters(audio, CHAPTERS)
    message = str(err.value)
    assert not any(ch in message for ch in "\x1b\x07\n"), repr(message)
    assert "\\x1b]0;owned\\x07\\nERROR" in message


def test_ffprobe_stderr_that_is_not_utf8_is_a_probe_error(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "BOARDTAPE__TOOLS__FFPROBE", str(_fake_tool(tmp_path, "ffprobe", LATIN1_FAILURE))
    )
    with pytest.raises(ProbeError, match="Invalid data found") as err:
        probe(tmp_path / "x.m4a")
    assert "\ufffd" in str(err.value)


def test_ffprobe_stdout_that_is_not_utf8_is_still_parsed(tmp_path, monkeypatch):
    out = (
        'printf \'{"format": {"duration": "6.0"}, "chapters": [{"start_time": "0", \''
        '\'"end_time": "6", "tags": {"title": "Caf\\351"}}]}\'\n'
    )
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(_fake_tool(tmp_path, "ffprobe", out)))
    result = probe(tmp_path / "x.m4a")
    assert result.duration == 6.0
    assert [c.title for c in result.chapters] == ["Caf\ufffd"]


# ---- the remuxed file is verified before it replaces the original ----------------


@pytest.fixture
def remux_target(tiny_m4a, tmp_path: Path) -> Path:
    audio = tmp_path / "Set.m4a"
    shutil.copyfile(tiny_m4a, audio)
    return audio


def _stub_probe(monkeypatch: pytest.MonkeyPatch, duration: float, chapters) -> None:
    from boardtape.media.probe import ProbeResult
    from boardtape.renditions import mp4_chapters

    monkeypatch.setattr(
        mp4_chapters, "probe", lambda _p, **_k: ProbeResult(duration, tuple(chapters))
    )


@pytest.mark.parametrize(
    ("duration", "chapters", "message"),
    [
        (60.0, CHAPTERS, "duration"),  # remux cut or padded the audio
        (4.9, CHAPTERS, "duration"),  # more than 1 s short
        (6.0, CHAPTERS[:2], "2 chapters, expected 3"),  # one chapter lost
        (6.0, CHAPTERS[:1], "1 chapters, expected 3"),
        (6.0, [*CHAPTERS, Chapter(6, 6, "extra")], "4 chapters, expected 3"),
    ],
)
def test_a_remux_that_fails_verification_leaves_the_original(
    remux_target: Path, monkeypatch, duration, chapters, message
):
    before = remux_target.read_bytes()
    _stub_probe(monkeypatch, duration, chapters)
    with pytest.raises(ChapterError, match=message):
        write_chapters(remux_target, CHAPTERS, expected_duration=6.0)
    assert remux_target.read_bytes() == before
    assert sorted(p.name for p in remux_target.parent.iterdir()) == ["Set.m4a"]


def test_a_duration_within_a_second_passes_verification(remux_target: Path, monkeypatch):
    _stub_probe(monkeypatch, 6.9, CHAPTERS)
    assert write_chapters(remux_target, CHAPTERS, expected_duration=6.0) is True


def test_only_the_original_tags_survive_the_remux(remux_target: Path):
    """ffmpeg adds its own tags (the encoder in \xa9too); they must not be kept."""
    mp4 = MP4(remux_target)
    assert mp4.tags is not None
    mp4.tags.pop("\xa9too", None)
    mp4.tags["\xa9alb"] = ["Synthetic Album"]
    mp4.save()
    original = {key: list(value) for key, value in mp4_tags(remux_target).items()}
    assert write_chapters(remux_target, CHAPTERS, expected_duration=6.0) is True
    after = {key: list(value) for key, value in mp4_tags(remux_target).items()}
    assert set(after) == set(original)
    assert after["\xa9alb"] == ["Synthetic Album"]


def test_the_replace_is_made_durable(remux_target: Path, monkeypatch):
    """The remuxed file is fsynced before the rename, its directory after it."""
    from boardtape.renditions import _replace

    events: list[tuple[str, object]] = []
    from boardtape.storage.atomic import fsync_dir as real_fsync_dir

    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        events.append(("fsync", fd))
        real_fsync(fd)

    def replace(src, dst, **kw) -> None:
        events.append(("replace", Path(dst).name))
        real_replace(src, dst, **kw)

    def fsync_dir(path: Path) -> None:
        events.append(("fsync_dir", Path(path)))
        real_fsync_dir(path)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(_replace, "fsync_dir", fsync_dir)
    assert write_chapters(remux_target, CHAPTERS, expected_duration=6.0) is True
    kinds = [kind for kind, _ in events]
    assert kinds.count("replace") == 1
    at = kinds.index("replace")
    assert "fsync" in kinds[:at], events  # the new file's data, before it is visible
    assert ("fsync_dir", remux_target.parent) in events[at + 1 :], events

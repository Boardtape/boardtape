# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""ffprobe errors never carry raw control characters from file names or stderr."""

import json
from pathlib import Path

import pytest

from boardtape.media import probe as probe_module
from boardtape.media.probe import Chapter, ProbeError, printable, probe

#: A name that would clear the terminal, retitle it and forge a log line if printed raw.
EVIL = "x\x1b[2J\x1b]0;owned\x07\nERROR forged.m4a"
RAW = ("\x1b", "\x07", "\n")


def fake_ffprobe(tmp_path: Path, script: str) -> Path:
    tool = tmp_path / "ffprobe"
    tool.write_text("#!/bin/sh\n" + script)
    tool.chmod(0o755)
    return tool


def assert_escaped(message: str) -> None:
    assert not any(ch in message for ch in RAW), repr(message)
    assert "\\x1b[2J" in message and "\\x07" in message and "\\n" in message


def test_printable_escapes_only_what_is_not_printable():
    assert printable("Café 東京 � [id].m4a") == "Café 東京 � [id].m4a"
    assert printable("a\x1bb\x07c\nd\re‮f\x00") == "a\\x1bb\\x07c\\nd\\re\\u202ef\\x00"
    assert printable("\udce9") == "\\udce9"  # a surrogate-escaped byte from a file name


def test_a_failing_ffprobe_cannot_inject_control_characters(tmp_path, monkeypatch):
    # ffprobe quotes the file name in its error, and adds its own line breaks.
    script = 'for a; do last=$a; done\nprintf "%s: Invalid data\\n" "$last" >&2\nexit 1\n'
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_ffprobe(tmp_path, script)))
    with pytest.raises(ProbeError, match="Invalid data") as err:
        probe(tmp_path / EVIL)
    assert_escaped(str(err.value))


def test_no_duration_names_the_file_escaped(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_ffprobe(tmp_path, "echo '{}'\n")))
    with pytest.raises(ProbeError, match="no duration") as err:
        probe(tmp_path / EVIL)
    assert_escaped(str(err.value))


def test_invalid_duration_names_the_file_escaped(tmp_path, monkeypatch):
    script = """echo '{"format": {"duration": "-1"}}'\n"""
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_ffprobe(tmp_path, script)))
    with pytest.raises(ProbeError, match="invalid duration") as err:
        probe(tmp_path / EVIL)
    assert_escaped(str(err.value))


def test_a_timeout_names_the_file_escaped(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_ffprobe(tmp_path, "exec sleep 5\n")))
    with pytest.raises(ProbeError, match="timed out") as err:
        probe(tmp_path / EVIL, timeout=0.2)
    assert_escaped(str(err.value))


def test_probe_duration_is_gone():
    assert not hasattr(probe_module, "probe_duration")  # unused; probe(...).duration


def fake_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: object) -> None:
    """An ffprobe that prints ``data`` as its JSON (non-finite floats as bare words)."""
    payload = json.dumps(data).replace("'", "'\\''")
    monkeypatch.setenv(
        "BOARDTAPE__TOOLS__FFPROBE", str(fake_ffprobe(tmp_path, f"echo '{payload}'\n"))
    )


@pytest.mark.parametrize("duration", ["inf", "-inf", "nan", "Infinity", "NaN", 0, "-1"])
def test_non_finite_or_non_positive_durations_are_refused(tmp_path, monkeypatch, duration):
    fake_json(tmp_path, monkeypatch, {"format": {"duration": duration}})
    with pytest.raises(ProbeError, match="invalid duration"):
        probe(tmp_path / "x.m4a")


@pytest.mark.parametrize(
    "bad",
    [
        {"start_time": "zero", "end_time": "6"},  # ValueError
        {"start_time": None, "end_time": "6"},  # TypeError
        {"start_time": ["0"], "end_time": "6"},  # TypeError
        {"end_time": "6"},  # KeyError
        {"start_time": "nan", "end_time": "6"},  # parses, but cannot be compared
        {"start_time": "0", "end_time": "inf"},
    ],
)
def test_malformed_chapters_are_skipped_not_raised(tmp_path, monkeypatch, bad):
    good = {"start_time": "0", "end_time": "6", "tags": {"title": "One"}}
    fake_json(tmp_path, monkeypatch, {"format": {"duration": "6"}, "chapters": [bad, good]})
    result = probe(tmp_path / "x.m4a")
    assert result.duration == 6.0
    assert result.chapters == (Chapter(0.0, 6.0, "One"),)


def test_a_timeout_is_a_probe_error(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARDTAPE__TOOLS__FFPROBE", str(fake_ffprobe(tmp_path, "exec sleep 5\n")))
    with pytest.raises(ProbeError, match=r"^ffprobe timed out after 0\.2s on 'x.m4a'$"):
        probe(tmp_path / "x.m4a", timeout=0.2)

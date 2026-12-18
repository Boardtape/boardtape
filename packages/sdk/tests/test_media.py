# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""synthetic_m4a builds a valid MPEG-4 audio file without ffmpeg."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from boardtape_sdk.testing import synthetic_m4a
from boardtape_sdk.testing.media import MAX_SYNTHETIC_MS

HAS_FFPROBE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def boxes(data: bytes, start: int = 0, end: int | None = None) -> dict[bytes, bytes]:
    """The boxes at one level of an MP4 file, by type (their bodies)."""
    end = len(data) if end is None else end
    found: dict[bytes, bytes] = {}
    while start < end:
        size, kind = struct.unpack(">I4s", data[start : start + 8])
        assert size >= 8 and start + size <= end, f"bad size for {kind!r}"
        found[kind] = data[start + 8 : start + size]
        start += size
    assert start == end, "the boxes do not fill their parent"
    return found


def test_the_file_is_well_formed():
    data = synthetic_m4a(6000)
    top = boxes(data)
    assert list(top) == [b"ftyp", b"moov", b"mdat"]
    assert top[b"ftyp"][:4] == b"M4A "
    moov = boxes(top[b"moov"])
    _, _, _, scale, duration = struct.unpack(">IIIII", moov[b"mvhd"][:20])
    assert (scale, duration) == (1000, 6000)
    stbl = boxes(boxes(boxes(boxes(moov[b"trak"])[b"mdia"])[b"minf"])[b"stbl"])
    _, _, offset = struct.unpack(">III", stbl[b"stco"])
    assert data[offset - 8 : offset] == struct.pack(">I", len(top[b"mdat"]) + 8) + b"mdat"
    _, sample_size, count = struct.unpack(">III", stbl[b"stsz"])
    assert sample_size * count == len(top[b"mdat"])
    assert count * 1024 >= 6000 * 8  # enough 8 kHz samples for 6 s


def test_the_same_duration_gives_the_same_bytes():
    assert synthetic_m4a(1234) == synthetic_m4a(1234)
    assert synthetic_m4a(1234) != synthetic_m4a(1235)
    assert len(synthetic_m4a(3600 * 1000)) < 200_000  # an hour is still small


@pytest.mark.parametrize("bad", [0, -1, MAX_SYNTHETIC_MS + 1])
def test_durations_out_of_range_are_refused(bad: int):
    with pytest.raises(ValueError):
        synthetic_m4a(bad)


@pytest.mark.parametrize("bad", [1.5, "6000", True])
def test_durations_must_be_ints(bad: object):
    with pytest.raises(TypeError):
        synthetic_m4a(bad)  # type: ignore[arg-type]


@pytest.mark.skipif(not HAS_FFPROBE, reason="ffmpeg/ffprobe not installed")
@pytest.mark.parametrize("duration_ms", [1, 1234, 6000, 90_000])
def test_ffmpeg_reads_and_decodes_it(tmp_path: Path, duration_ms: int):
    path = tmp_path / "synthetic.m4a"
    path.write_bytes(synthetic_m4a(duration_ms))
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    info = json.loads(probe.stdout)
    [stream] = info["streams"]
    assert (stream["codec_name"], stream["sample_rate"], stream["channels"]) == ("aac", "8000", 1)
    assert float(info["format"]["duration"]) == pytest.approx(duration_ms / 1000, abs=0.0005)
    decode = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "null", "-"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert decode.stderr == ""

# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""A tiny, valid ``.m4a`` of silence, built in Python: no ffmpeg, no network, no fixture.

The file is an MPEG-4 audio file holding one AAC-LC track, mono at 8 kHz, made of
identical silent frames. An edit list trims the last frame, so the duration that
ffprobe and other readers report is exactly the ``duration_ms`` asked for. It is
small (about 32 bytes a second) and the same bytes every time, so tests can
compare hashes.
"""

from __future__ import annotations

import struct

#: The sample rate of :func:`synthetic_m4a`'s audio, in Hz.
SAMPLE_RATE = 8000
#: Samples in one AAC frame.
_FRAME_SAMPLES = 1024
#: One silent AAC-LC frame for a mono channel: an all-zero single channel element,
#: then the end marker.
_SILENT_FRAME = bytes.fromhex("00002007")
#: The movie time scale: milliseconds.
_MOVIE_SCALE = 1000
#: The longest file :func:`synthetic_m4a` makes: ten hours.
MAX_SYNTHETIC_MS = 10 * 3600 * 1000

_MATRIX = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def _box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I", 8 + len(body)) + kind + body


def _full_box(kind: bytes, version: int, flags: int, *parts: bytes) -> bytes:
    return _box(kind, struct.pack(">I", (version << 24) | flags), *parts)


def _descriptor(tag: int, body: bytes) -> bytes:
    assert len(body) < 0x80  # one length byte is enough for every descriptor here
    return bytes((tag, len(body))) + body


def _esds() -> bytes:
    # AudioSpecificConfig: object type 2 (AAC-LC), sampling index 11 (8000 Hz),
    # channel configuration 1 (mono), then three zero bits.
    audio_specific = struct.pack(">H", (2 << 11) | (11 << 7) | (1 << 3))
    decoder_config = _descriptor(
        0x04,
        bytes((0x40, 0x15))  # MPEG-4 audio; an audio stream
        + (0).to_bytes(3, "big")  # buffer size
        + struct.pack(">II", 0, 0)  # max and average bitrate: not given
        + _descriptor(0x05, audio_specific),
    )
    es = _descriptor(0x03, struct.pack(">HB", 1, 0) + decoder_config + _descriptor(0x06, b"\x02"))
    return _full_box(b"esds", 0, 0, es)


def synthetic_m4a(duration_ms: int = 6000) -> bytes:
    """The bytes of a silent ``.m4a`` lasting exactly ``duration_ms`` milliseconds.

    ``duration_ms`` is between 1 and :data:`MAX_SYNTHETIC_MS`.
    """
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int):
        raise TypeError("duration_ms must be an int")
    if not 0 < duration_ms <= MAX_SYNTHETIC_MS:
        raise ValueError(f"duration_ms must be between 1 and {MAX_SYNTHETIC_MS}")
    samples = -(-duration_ms * SAMPLE_RATE // 1000)  # rounded up
    frames = -(-samples // _FRAME_SAMPLES)
    media_duration = frames * _FRAME_SAMPLES

    ftyp = _box(b"ftyp", b"M4A ", struct.pack(">I", 0), b"M4A ", b"isom", b"iso2", b"mp42")
    mvhd = _full_box(
        b"mvhd",
        0,
        0,
        struct.pack(">IIII", 0, 0, _MOVIE_SCALE, duration_ms),
        struct.pack(">IH", 0x10000, 0x0100),  # rate 1.0, volume 1.0
        bytes(10),
        _MATRIX,
        bytes(24),
        struct.pack(">I", 2),  # next track id
    )
    tkhd = _full_box(
        b"tkhd",
        0,
        0x3,  # enabled, in the movie
        struct.pack(">IIIII", 0, 0, 1, 0, duration_ms),
        bytes(8),
        struct.pack(">hhhH", 0, 0, 0x0100, 0),  # layer, group, volume 1.0
        _MATRIX,
        struct.pack(">II", 0, 0),  # no width or height: audio
    )
    # The edit list plays the media from its start for exactly duration_ms.
    edts = _box(b"edts", _full_box(b"elst", 0, 0, struct.pack(">IIiI", 1, duration_ms, 0, 0x10000)))
    mdhd = _full_box(
        b"mdhd",
        0,
        0,
        struct.pack(">IIII", 0, 0, SAMPLE_RATE, media_duration),
        struct.pack(">HH", 0x55C4, 0),  # language "und"
    )
    hdlr = _full_box(b"hdlr", 0, 0, bytes(4), b"soun", bytes(12), b"SoundHandler\x00")
    dinf = _box(b"dinf", _full_box(b"dref", 0, 0, struct.pack(">I", 1), _full_box(b"url ", 0, 1)))
    mp4a = _box(
        b"mp4a",
        bytes(6),
        struct.pack(">H", 1),  # data reference index
        bytes(8),
        struct.pack(">HHHH", 1, 16, 0, 0),  # mono, 16-bit
        struct.pack(">I", SAMPLE_RATE << 16),
        _esds(),
    )

    def stbl(chunk_offset: int) -> bytes:
        return _box(
            b"stbl",
            _full_box(b"stsd", 0, 0, struct.pack(">I", 1), mp4a),
            _full_box(b"stts", 0, 0, struct.pack(">III", 1, frames, _FRAME_SAMPLES)),
            _full_box(b"stsc", 0, 0, struct.pack(">IIII", 1, 1, frames, 1)),
            _full_box(b"stsz", 0, 0, struct.pack(">II", len(_SILENT_FRAME), frames)),
            _full_box(b"stco", 0, 0, struct.pack(">II", 1, chunk_offset)),
        )

    def moov(chunk_offset: int) -> bytes:
        minf = _box(b"minf", _full_box(b"smhd", 0, 0, bytes(4)), dinf, stbl(chunk_offset))
        trak = _box(b"trak", tkhd, edts, _box(b"mdia", mdhd, hdlr, minf))
        return _box(b"moov", mvhd, trak)

    # moov comes first, so a reader needn't seek to the end; its size doesn't
    # depend on the offset it holds, so one dry run gives the offset.
    offset = len(ftyp) + len(moov(0)) + 8
    mdat = _box(b"mdat", _SILENT_FRAME * frames)
    return ftyp + moov(offset) + mdat

# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tag writing with mutagen (writes only when something changed).

MP4 atoms for now; ID3 and Vorbis writers follow in Phase 1.

mutagen saves *in place*, shifting the audio data when the tags grow; killed half
way, that leaves a file that probes at full length but no longer decodes. So the
tags are saved into a hidden copy next to the file, which is then fsynced and
renamed over it: the file is either the old one or the new one, never a mix.
Nothing is copied or written when no tag changes.

Only ever tag the job's working copy, then publish it with
:func:`boardtape.storage.atomic.stage_copy`; never tag a file inside the library
directly (ADR-0001).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

from mutagen.mp4 import MP4, AtomDataType, MP4FreeForm, MP4Tags

from boardtape_sdk import clean_text

from ..media.probe import printable
from ..storage.atomic import make_tmp_sibling
from . import DEFAULT_GENRE
from ._replace import replace_durably

log = logging.getLogger(__name__)

ARTIST = "\xa9ART"
ALBUM_ARTIST = "aART"
ALBUM = "\xa9alb"
GENRE_KEY = "\xa9gen"
TITLE = "\xa9nam"
DATE = "\xa9day"
FREEFORM = "----:com.apple.iTunes:"
YOUTUBE_ID = FREEFORM + "YOUTUBE_ID"
TRACKLIST_URL = FREEFORM + "TRACKLIST_URL"

_TOPIC_RE = re.compile(r"\s+-\s+Topic$", re.IGNORECASE)


class TagError(RuntimeError):
    pass


def normalize_artist(value: object) -> str:
    return _TOPIC_RE.sub("", clean_text(value))


def _open(path: Path) -> tuple[MP4, MP4Tags]:
    try:
        audio = MP4(path)
    except Exception as exc:
        raise TagError(f"cannot open {path.name!r} as MP4: {printable(str(exc))}") from exc
    if audio.tags is None:
        audio.add_tags()
    assert isinstance(audio.tags, MP4Tags)
    return audio, audio.tags


def read_text_tag(path: Path, key: str) -> str | None:
    _audio, tags = _open(path)
    values = tags.get(key)
    if not values:
        return None
    first = values[0]
    if isinstance(first, bytes):
        return first.decode("utf-8", "replace")
    return str(first)


def apply_tags(path: Path, updates: Mapping[str, str | None], *, dry_run: bool = False) -> bool:
    """Set text/freeform atoms; empty values are ignored. Returns True if changed."""
    audio, tags = _open(path)
    changed: list[str] = []
    for key, value in updates.items():
        if not value:
            continue
        if key.startswith("----:"):
            new: list = [MP4FreeForm(value.encode("utf-8"), dataformat=AtomDataType.UTF8)]
            current = [bytes(v) for v in tags.get(key) or []]
            same = current == [value.encode("utf-8")]
        else:
            new = [value]
            same = list(tags.get(key) or []) == new
        if not same:
            tags[key] = new
            changed.append(key)
    if changed:
        log.info("%s: %s tags %s", path.name, "would set" if dry_run else "set", changed)
        if not dry_run:
            _save_copy(audio, path)
    return bool(changed)


_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_COPY_CHUNK = 1024 * 1024


def _save_copy(audio: MP4, path: Path) -> None:
    """Save ``audio``'s tags into a temp copy of ``path``, then rename it over ``path``.

    Any failure (ENOSPC included) is a :class:`TagError`; ``path`` is untouched
    and the temp copy is removed, whatever was raised.
    """
    tmp: Path | None = None
    try:
        tmp = make_tmp_sibling(path)
        fd = os.open(tmp, os.O_RDWR | os.O_NOFOLLOW | _CLOEXEC)
        with os.fdopen(fd, "r+b") as dst, open(path, "rb") as src:  # dst owns fd first
            shutil.copyfileobj(src, dst, _COPY_CHUNK)
            dst.flush()
            dst.seek(0)
            audio.save(dst)
        replace_durably(tmp, path)
        tmp = None
    except Exception as exc:
        raise TagError(f"cannot save tags to {path.name!r}: {printable(str(exc))}") from exc
    finally:
        if tmp is not None:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()


def set_tags_from_setlist(
    path: Path,
    *,
    performer: str,
    title: str,
    youtube_id: str,
    source_url: str,
    genre: str = DEFAULT_GENRE,
    dry_run: bool = False,
) -> bool:
    """Normalised tags once a setlist is known (the performer beats the channel name).

    ``genre`` is the library's (LIB-2).
    """
    artist = normalize_artist(performer) or normalize_artist(read_text_tag(path, ARTIST) or "")
    album = clean_text(title) or read_text_tag(path, ALBUM) or read_text_tag(path, TITLE)
    return apply_tags(
        path,
        {
            ARTIST: artist,
            ALBUM_ARTIST: artist,
            ALBUM: album,
            GENRE_KEY: genre,
            YOUTUBE_ID: youtube_id,
            TRACKLIST_URL: source_url,
        },
        dry_run=dry_run,
    )

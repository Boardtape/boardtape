# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tag writing with mutagen (writes only when something changed).

MP4 atoms for now; ID3 and Vorbis writers follow in Phase 1.

**The tags a publication carries** are the core's, whatever the source
(ADR-0010, PUB-4, PUB-5): :class:`PublicationTags` holds the performance's
performer, title and date, the library's genre, and the source item it came
from, as a neutral ``SOURCE`` (the source plugin's id, such as ``youtube``)
and ``SOURCE_ID`` (the item's id at that source). A source supplies only its
``SourceMetadata``; the pipeline turns that into a performance, and the
performance into tags. A value that is absent leaves the file's own tag as it
is, unless the tags are written ``exclusive``: then the file keeps no tag but
these. The render writes them so, and a published file carries none of the
tags its working copy came with, such as yt-dlp's ``description`` and
``synopsis`` (PUB-4, #188).

**The cover** (``covr``) is embedded too, when there is one (PUB-1, PUB-3,
#448): Music Assistant shows a cover only when it is embedded in the file, or
in a file named ``cover`` or ``folder`` in the set's folder, which several sets
may share. Written ``exclusive`` with no cover, the file keeps none.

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
import datetime as dt
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mutagen.mp4 import MP4, AtomDataType, MP4Cover, MP4FreeForm, MP4Tags

from boardtape_sdk import clean_text

from ..media.probe import printable
from ..storage.atomic import copy_fd, make_tmp_sibling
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
#: The source plugin's id, such as ``youtube`` (ADR-0010).
SOURCE = FREEFORM + "SOURCE"
#: The item's id at that source, such as a video id (ADR-0010).
SOURCE_ID = FREEFORM + "SOURCE_ID"
TRACKLIST_URL = FREEFORM + "TRACKLIST_URL"
#: The embedded cover image.
COVER = "covr"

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


def apply_tags(
    path: Path,
    updates: Mapping[str, str | None],
    *,
    cover: bytes | None = None,
    exclusive: bool = False,
    dry_run: bool = False,
) -> bool:
    """Set text/freeform atoms; empty values are ignored. Returns True if changed.

    ``cover``, a JPEG, becomes the embedded cover (``covr``). With
    ``exclusive``, every other atom is removed, an empty value's included, and
    the cover too when ``cover`` is None.
    """
    audio, tags = _open(path)
    changed: list[str] = []
    if exclusive:
        for key in list(tags.keys()):
            if key == COVER and cover:
                continue
            if key != COVER and updates.get(key):
                continue
            del tags[key]
            changed.append(key)
    if cover:
        current = [bytes(each) for each in tags.get(COVER) or []]
        if current != [cover]:
            tags[COVER] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
            changed.append(COVER)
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
            copy_fd(src.fileno(), dst.fileno())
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


@dataclass(frozen=True, slots=True)
class PublicationTags:
    """What a published file's tags say (PUB-4, PUB-5). ``None`` keeps the file's own tag.

    ``performer``, ``title`` and ``date`` are the performance's: the source's
    until the operator edits them. ``genre`` is the library's (LIB-2).
    ``tracklist_url`` is where the active tracklist came from, when it came
    from a page.
    """

    source: str
    source_id: str
    performer: str | None = None
    title: str | None = None
    date: dt.date | None = None
    genre: str = DEFAULT_GENRE
    tracklist_url: str | None = None

    def atoms(self) -> dict[str, str | None]:
        """The MP4 atoms to set, each with its value; an empty value is not set."""
        artist = normalize_artist(self.performer or "")
        title = clean_text(self.title or "")
        return {
            ARTIST: artist,
            ALBUM_ARTIST: artist,
            ALBUM: title,
            TITLE: title,
            GENRE_KEY: clean_text(self.genre) or DEFAULT_GENRE,
            DATE: self.date.isoformat() if self.date is not None else None,
            SOURCE: clean_text(self.source),
            SOURCE_ID: clean_text(self.source_id),
            TRACKLIST_URL: clean_text(self.tracklist_url or ""),
        }


def write_publication_tags(
    path: Path,
    tags: PublicationTags,
    *,
    cover: bytes | None = None,
    exclusive: bool = False,
    dry_run: bool = False,
) -> bool:
    """Give the working copy at ``path`` the tags of ``tags``. Returns True if any changed.

    ``cover`` is the JPEG to embed. With ``exclusive``, the file keeps no other
    tag, and no cover when ``cover`` is None (see the module docstring).
    """
    return apply_tags(path, tags.atoms(), cover=cover, exclusive=exclusive, dry_run=dry_run)

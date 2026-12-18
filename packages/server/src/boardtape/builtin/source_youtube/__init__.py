# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""YouTube source: playlists, channels and single URLs via yt-dlp subprocesses.

``claims()`` never passes the user's string through: it extracts the id and
stores a canonical URL built from it. The ``SourceRef`` it returns is one of:

=========  ===============================  ==========================================
kind       id                               url
=========  ===============================  ==========================================
item       the 11-character video id        ``https://www.youtube.com/watch?v=<id>``
playlist   the ``list=`` value              ``https://www.youtube.com/playlist?list=<id>``
channel    ``UC`` + 22 characters           ``https://www.youtube.com/channel/<id>``
channel    ``@handle``                      ``https://www.youtube.com/@handle``
channel    ``c/<name>`` / ``user/<name>``   ``https://www.youtube.com/<id>`` (legacy URLs)
=========  ===============================  ==========================================

So a channel id is unambiguous by shape: ``UC…`` (24 characters) is a channel
id, ``@…`` is a handle, and ``c/`` or ``user/`` mark the legacy URL forms.
Handles and legacy names are case-insensitive on YouTube, so their ids are
NFC-normalised and lower-cased (``@Synthetic`` and ``@synthetic`` are one
channel); a decomposed (NFD) handle is normalised, not refused. Lower-casing
never rewrites letters (``@Straße`` stays ``@straße``), and a name whose
lower-cased form is not a valid name (``@İstanbul``) is refused, so a stored
canonical URL always parses back to the same ``SourceRef``. A handle or legacy
name needs at least one letter or digit: ``/@-``, ``/c/..`` and ``/user/._``
are refused (``..`` would make the canonical URL point somewhere else).

Recognised hosts (case-insensitive, http or https): youtube.com with the
``www.``, ``m.`` and ``music.`` prefixes, youtube-nocookie.com (embeds) and
youtu.be. Recognised item paths: ``/watch?v=``, ``/shorts/``, ``/live/``,
``/embed/``, ``/v/`` and ``youtu.be/<id>``; ``/embed/videoseries?list=`` is a
playlist. URLs containing whitespace or control characters are refused outright.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import AsyncIterator
from typing import ClassVar
from urllib.parse import parse_qs, quote, unquote, urlsplit

from pydantic import AwareDatetime

from boardtape_sdk import (
    DownloadedMedia,
    JobContext,
    RateLimitPolicy,
    SourceCapability,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourceRef,
)

from .._skeleton import Phase1Plugin

VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID_RE = re.compile(r"[A-Za-z0-9_-]{2,64}")
CHANNEL_ID_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")
HANDLE_RE = re.compile(r"@[\w.-]{1,100}")
LEGACY_NAME_RE = re.compile(r"[\w.-]{1,100}")

YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
    | {"youtube-nocookie.com", "www.youtube-nocookie.com"}
)
SHORT_HOST = "youtu.be"
ITEM_PREFIXES = frozenset({"shorts", "live", "embed", "v"})
CANONICAL = "https://www.youtube.com"


def has_unsafe_chars(url: str) -> bool:
    """Whitespace or control characters anywhere (e.g. ``"...\\n--exec=x"``)."""
    return any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in url)


def _item(video_id: str) -> SourceRef | None:
    if not VIDEO_ID_RE.fullmatch(video_id):
        return None
    return SourceRef(
        source=YouTubeSource.id,
        kind=SourceKind.ITEM,
        id=video_id,
        url=f"{CANONICAL}/watch?v={video_id}",
    )


def _playlist(list_id: str) -> SourceRef | None:
    if not PLAYLIST_ID_RE.fullmatch(list_id):
        return None
    return SourceRef(
        source=YouTubeSource.id,
        kind=SourceKind.PLAYLIST,
        id=list_id,
        url=f"{CANONICAL}/playlist?list={list_id}",
    )


def _channel(channel_id: str) -> SourceRef:
    path = f"channel/{channel_id}" if channel_id.startswith("UC") else channel_id
    return SourceRef(
        source=YouTubeSource.id,
        kind=SourceKind.CHANNEL,
        id=channel_id,
        url=f"{CANONICAL}/{quote(path, safe='/@')}",
    )


def _query_value(query: str, key: str) -> str | None:
    values = parse_qs(query, keep_blank_values=True).get(key)
    return values[0] if values else None


def parse_youtube_url(url: str) -> SourceRef | None:
    if has_unsafe_chars(url):
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:  # e.g. an invalid port or IPv6 literal
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if any(has_unsafe_chars(s) for s in segments):
        return None

    if host == SHORT_HOST:
        return _item(segments[0]) if len(segments) == 1 else None
    if host not in YOUTUBE_HOSTS:
        return None
    if not segments:
        return None
    head = segments[0]

    if head == "watch" and len(segments) == 1:
        video_id = _query_value(parts.query, "v")
        return _item(video_id) if video_id is not None else None
    if head == "embed" and segments[1:] == ["videoseries"]:  # an embedded playlist
        list_id = _query_value(parts.query, "list")
        return _playlist(list_id) if list_id is not None else None
    if head in ITEM_PREFIXES and len(segments) == 2:
        return _item(segments[1])
    if head == "playlist" and len(segments) == 1:
        list_id = _query_value(parts.query, "list")
        return _playlist(list_id) if list_id is not None else None
    # Channel pages, optionally with a tab (/videos, /streams, /featured ...).
    if head == "channel" and len(segments) >= 2:
        return _channel(segments[1]) if CHANNEL_ID_RE.fullmatch(segments[1]) else None
    if head.startswith("@"):
        handle = _fold(head, HANDLE_RE)
        return _channel(handle) if handle is not None else None
    if head in ("c", "user") and len(segments) >= 2:
        name = _fold(segments[1], LEGACY_NAME_RE)
        return _channel(f"{head}/{name}") if name is not None else None
    return None


def _fold(name: str, pattern: re.Pattern[str]) -> str | None:
    """One id per channel: ``name`` NFC-normalised and lower-cased, else None.

    ``name`` must match ``pattern`` and contain a letter or digit, so a name made
    of dots, dashes and underscores (``.``, ``..``, ``@-``) is never a channel.

    Handles and legacy names are case-insensitive. ``str.lower`` only changes
    case (``casefold`` also rewrites letters: ``ß`` to ``ss``, ``ﬁ`` to ``fi``),
    but it can still produce a string that is no longer a valid name (``İ``
    lowers to ``i`` + U+0307, a combining mark): such names are refused, as is
    any name whose folded form would fold again differently, so the canonical
    URL always parses back to the same ``SourceRef``.
    """
    name = unicodedata.normalize("NFC", name)
    if not pattern.fullmatch(name) or not any(ch.isalnum() for ch in name):
        return None  # no letter or digit: "@-", "..", "._"
    folded = unicodedata.normalize("NFC", name.lower())
    if not pattern.fullmatch(folded):
        return None
    if unicodedata.normalize("NFC", folded.lower()) != folded:
        return None
    return folded


class YouTubeSource(Phase1Plugin):
    id: ClassVar[str] = "youtube"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {SourceCapability.ITEM, SourceCapability.PLAYLIST, SourceCapability.CHANNEL}
    )
    #: The default for every instance (ADR-0011); a request is one yt-dlp run.
    rate_limit: RateLimitPolicy = RateLimitPolicy(requests_per_minute=20)

    def claims(self, url: str) -> SourceRef | None:
        """A canonical ``SourceRef`` for a YouTube URL, else None (see module docstring)."""
        return parse_youtube_url(url)

    async def discover(
        self,
        ref: SourceRef,
        ctx: JobContext,
        *,
        since: AwareDatetime | None = None,
        cursor: str | None = None,
    ) -> AsyncIterator[SourceItem]:
        self._todo()
        yield  # pragma: no cover - makes this an async generator

    async def metadata(self, item: SourceItem, ctx: JobContext) -> SourceMetadata:
        self._todo()

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        self._todo()

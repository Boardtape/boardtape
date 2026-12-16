# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Data models exchanged between plugins and the core (SDK 0.x, unstable)."""

from __future__ import annotations

import datetime as dt
import unicodedata
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from .timecode import MAX_TIMESTAMP_SECONDS


class _Model(BaseModel):
    # frozen: fields can't be reassigned (shallow: a dict field's contents still
    # can, and models holding a dict or Any aren't hashable); forbid: typos in a
    # plugin's output fail loudly; no NaN/inf: every float here is a real quantity.
    # Every datetime is timezone-aware, so comparing two never raises.
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


def load_stored[M: BaseModel](model: type[M], data: object) -> M:
    """Validate a *stored* record (a database row, a queued job, a webhook body).

    Models forbid unknown fields so a plugin's typo fails at construction. A row
    written by a newer Boardtape may carry fields this version doesn't know
    (after a rollback, say); those are ignored here instead of failing the load.

    Only *fields* are tolerated: a value this version doesn't know (a new
    ``EntryKind`` member, a new ``SourceRef.kind``) still fails. A release that
    adds one must say that downgrading past it needs a database restore.
    """
    if isinstance(data, str | bytes | bytearray):
        return model.model_validate_json(data, extra="ignore")
    return model.model_validate(data, extra="ignore")


# --------------------------------------------------------------------------- plugins


class PluginHealth(_Model):
    status: Literal["ok", "warn", "fail"]
    message: str = ""
    hint: str | None = None


class RateLimitPolicy(_Model):
    """Per-plugin-instance request budget, enforced by the core, not the plugin."""

    requests_per_minute: float = Field(default=30, gt=0)
    min_interval: timedelta = Field(default=timedelta(seconds=1), ge=timedelta(0))
    max_concurrent_downloads: int = Field(default=1, ge=1)


# --------------------------------------------------------------------------- sources


class SourceRef(_Model):
    """Identifies something a source plugin can expand: a playlist, channel or item.

    Identity is :attr:`key`, ``(source, kind, id)``: equality and hashing ignore
    ``url``, which is only a hint for display (a ref claimed from a URL carries
    it, one a setlist names by id doesn't, and both are the same recording).
    """

    source: str = Field(description="plugin id, e.g. 'youtube'")
    kind: Literal["item", "playlist", "channel", "feed"] = "item"
    id: str
    url: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        """What identifies the ref: ``(source, kind, id)``."""
        return (self.source, self.kind, self.id)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SourceRef):
            return self.key == other.key
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.key)


class SourceItem(_Model):
    ref: SourceRef
    title: str = ""
    published_at: AwareDatetime | None = None
    live_status: Literal["none", "live", "upcoming", "post_live", "unknown"] = "unknown"


class SourceChapter(_Model):
    start: float = Field(ge=0)
    end: float | None = Field(default=None, ge=0)
    title: str

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end is not None and self.end < self.start:
            raise ValueError("chapter end is before its start")
        return self


class Thumbnail(_Model):
    """A cover image the source offers. ``url`` is an absolute ``http(s)`` URL.

    Other schemes (``javascript:``, ``data:``, ``file:``) are refused: the web UI
    may show the image and the core may fetch it.
    """

    url: str
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        try:
            parts = urlsplit(value)
            host = parts.hostname
        except ValueError:  # an invalid port or IPv6 literal
            raise ValueError("thumbnail url is not a valid URL") from None
        if parts.scheme.lower() not in ("http", "https") or not host:
            raise ValueError("thumbnail url must be an absolute http(s) URL")
        if any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in value):
            raise ValueError("thumbnail url must not contain whitespace or control characters")
        return value


class SourceMetadata(_Model):
    """Metadata a source reports for one item (before any setlist is known)."""

    id: str
    title: str = ""
    uploader: str | None = None
    channel: str | None = None
    upload_date: str | None = Field(default=None, description="YYYYMMDD, as yt-dlp reports it")
    description: str | None = None
    duration: float | None = Field(default=None, ge=0)
    webpage_url: str | None = None
    chapters: tuple[SourceChapter, ...] = ()
    thumbnails: tuple[Thumbnail, ...] = ()


class DownloadedMedia(_Model):
    path: Path
    format_id: str | None = None
    codec: str | None = None
    bitrate_kbps: float | None = Field(default=None, ge=0)
    thumbnail_path: Path | None = None
    info_path: Path | None = None


# --------------------------------------------------------------------------- setlists


class EntryKind(StrEnum):
    TRACK = "track"
    ID = "id"
    MASHUP = "mashup"
    SPEECH = "speech"
    INTERLUDE = "interlude"


class TrackRef(_Model):
    artist: str = Field(default="", description="credited artists as displayed")
    title: str = ""
    version: str | None = None
    label: str | None = None
    isrc: str | None = None
    mbid: str | None = None

    @property
    def display(self) -> str:
        if self.artist and self.title:
            return f"{self.artist} - {self.title}"
        return self.artist or self.title or "ID"


class SetlistEntry(_Model):
    """One setlist row. Concurrent rows (``w/``) point at their head via parent_position."""

    position: int = Field(ge=0)
    number: str | None = None
    kind: EntryKind = EntryKind.TRACK
    parent_position: int | None = Field(default=None, ge=0)
    track: TrackRef = TrackRef()


class TimingSource(StrEnum):
    PROVIDER = "provider"
    PARSED = "parsed"
    EMBEDDED = "embedded"
    MANUAL = "manual"
    ESTIMATED = "estimated"


#: The latest start an :class:`EntryTime` accepts, in milliseconds: the same
#: 1000 hours as :data:`~boardtape_sdk.timecode.MAX_TIMESTAMP_SECONDS`, so every
#: parsed timestamp fits and no plugin can hand the planner an unbounded integer.
MAX_START_MS = MAX_TIMESTAMP_SECONDS * 1000


class EntryTime(_Model):
    """When an entry starts in one recording.

    ``start_ms is None`` with a ``raw`` value means "a timestamp was given but could
    not be parsed"; entries without any timestamp simply have no EntryTime. A
    ``start_ms`` is at most :data:`MAX_START_MS`.
    """

    position: int = Field(ge=0)
    start_ms: int | None = Field(ge=0, le=MAX_START_MS)
    raw: str | None = None
    source: TimingSource = TimingSource.PROVIDER
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class SetlistCandidate(_Model):
    """A setlist a provider found or imported.

    Validated as a whole, so a plugin's mistake fails here instead of being
    planned into wrong chapters: entry positions are unique; a ``parent_position``
    names another entry, and following parents never comes back to where it
    started (no entry is its own parent, directly or through a cycle); every time
    belongs to an entry, at most one per entry.
    """

    provider: str
    provider_ref: str | None = None
    title: str = ""
    performer: str = ""
    source_url: str = ""
    recording: SourceRef | None = None
    #: When the setlist was captured (timezone-aware).
    extracted_at: AwareDatetime | None = None
    entries: tuple[SetlistEntry, ...]
    times: tuple[EntryTime, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        parents: dict[int, int | None] = {}
        for entry in self.entries:
            if entry.position in parents:
                raise ValueError(f"two entries have position {entry.position}")
            parents[entry.position] = entry.parent_position
        for position, parent in parents.items():
            if parent == position:
                raise ValueError(f"entry {position} is its own parent")
            if parent is not None and parent not in parents:
                raise ValueError(f"entry {position} has parent {parent}, which is not an entry")
        rooted: set[int] = set()  # positions whose parents end at a head
        for position in parents:
            path: set[int] = set()
            node: int | None = position
            while node is not None and node not in rooted:
                if node in path:
                    raise ValueError(f"entries {sorted(path)} are each other's parents (a cycle)")
                path.add(node)
                node = parents[node]
            rooted.update(path)
        timed: set[int] = set()
        for time in self.times:
            if time.position not in parents:
                raise ValueError(f"a time is given for position {time.position}, not an entry")
            if time.position in timed:
                raise ValueError(f"two times are given for position {time.position}")
            timed.add(time.position)
        return self


class ImportPayload(_Model):
    """What a user handed in: a file, a pasted document or a URL.

    ``content`` is base64 in JSON, so binary uploads survive the job queue and the API.
    """

    model_config = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")

    filename: str | None = None
    media_type: str | None = None
    content: bytes | None = None
    data: Any = None
    url: str | None = None


class PerformanceQuery(_Model):
    artist: str | None = None
    title: str | None = None
    event: str | None = None
    #: The day of the performance (an ISO ``YYYY-MM-DD`` string in JSON).
    date: dt.date | None = None


# --------------------------------------------------------------------------- storage


class ObjectMeta(_Model):
    content_type: str | None = None
    content_hash: str | None = None


class StoredObject(_Model):
    key: str
    size: int = Field(ge=0)
    content_hash: str | None = None
    modified_at: AwareDatetime | None = None


# --------------------------------------------------------------------------- delivery


class DeliveryConventions(_Model):
    renditions: tuple[Literal["embedded_chapters", "cue_sidecar", "split_tracks"], ...] = (
        "embedded_chapters",
        "cue_sidecar",
    )
    tag_schema: Literal["mp4", "id3", "vorbis"] = "mp4"
    #: A bare file name next to the audio (no directories).
    cover_sidecar: str | None = "cover.jpg"

    @field_validator("cover_sidecar")
    @classmethod
    def _bare_name(cls, value: str | None) -> str | None:
        if value is not None and (
            value in ("", ".", "..")
            or "/" in value
            or "\\" in value
            or any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in value)
        ):
            raise ValueError("cover_sidecar must be a bare file name")
        return value


class PublishedChange(_Model):
    event: Literal[
        "publication.created", "publication.updated", "publication.moved", "publication.deleted"
    ]
    publication_id: str
    paths: dict[str, str] = Field(default_factory=dict)
    previous_paths: dict[str, str] = Field(default_factory=dict)


class NotifyResult(_Model):
    delivered: bool
    detail: str = ""
    retry_after: timedelta | None = None

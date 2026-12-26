# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Data models exchanged between plugins and the core (SDK 0.x, unstable).

Conventions every model follows:

- **Stored values are open strings** (ADR-0007). A field such as
  :attr:`SourceRef.kind` or :attr:`SetlistEntry.kind` is a ``str``, and its known
  values are the members of a :class:`~enum.StrEnum` (:class:`SourceKind`,
  :class:`EntryKind`). Write the constants. Read any value: one this version does
  not know (``value not in EntryKind``) came from a newer Boardtape or plugin, and
  is kept as it is and treated as "other", so a release that adds a value can be
  rolled back. Every such value matches :data:`STORED_VALUE_PATTERN`.
- **Durations and offsets are int milliseconds** with an ``_ms`` suffix; calendar
  dates are :class:`datetime.date` and instants timezone-aware datetimes (ADR-0008).
- **Absent is None, never ""** (ADR-0008). An optional text field given ``""``
  holds ``None``.
"""

from __future__ import annotations

import datetime as dt
import unicodedata
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Self
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    field_validator,
    model_validator,
)

from .errors import PluginError
from .keys import check_key


class _Model(BaseModel):
    # frozen: fields can't be reassigned (shallow: a dict field's contents still
    # can, and models holding a dict or Any aren't hashable); forbid: typos in a
    # plugin's output fail loudly; no NaN/inf: every float here is a real quantity.
    # Every datetime is timezone-aware, so comparing two never raises.
    # validate_default: a StrEnum default is stored as the plain string it is.
    model_config = ConfigDict(
        frozen=True, extra="forbid", allow_inf_nan=False, validate_default=True
    )


def load_stored[M: BaseModel](model: type[M], data: object) -> M:
    """Validate a *stored* record (a database row, a queued job, a webhook body).

    Models forbid unknown fields so a plugin's typo fails at construction. A row
    written by a newer Boardtape may carry fields this version doesn't know
    (after a rollback, say); those are ignored here instead of failing the load.

    Unknown *values* need no such help: stored values are open strings (see the
    module docstring), so a value this version doesn't know loads as it is.
    """
    if isinstance(data, str | bytes | bytearray):
        return model.model_validate_json(data, extra="ignore")
    return model.model_validate(data, extra="ignore")


#: What every stored value looks like, known or not: a lowercase ASCII letter,
#: then up to 63 lowercase letters, digits, ``_`` and ``.``.
STORED_VALUE_PATTERN = r"^[a-z][a-z0-9_.]{0,63}$"

#: An open string with a known set of constants (ADR-0007).
type StoredValue = Annotated[str, StringConstraints(pattern=STORED_VALUE_PATTERN)]


def _absent_if_empty(value: object) -> object:
    return None if value == "" else value


#: Optional text: ``""`` is held as ``None`` (ADR-0008).
type OptionalText = Annotated[str | None, BeforeValidator(_absent_if_empty)]

#: The longest offset or duration any model accepts, in milliseconds: 1000 hours.
#: No recording is that long, and the bound keeps a plugin from handing the core
#: an unbounded integer.
MAX_DURATION_MS = 1000 * 3600 * 1000
#: The latest start an :class:`EntryTime` accepts: :data:`MAX_DURATION_MS`.
MAX_START_MS = MAX_DURATION_MS

type Milliseconds = Annotated[int, Field(ge=0, le=MAX_DURATION_MS)]


# --------------------------------------------------------------------------- plugins


class HealthStatus(StrEnum):
    """Known values of :attr:`PluginHealth.status`."""

    OK = "ok"
    WARN = "warn"
    FAIL = "fail"


class PluginHealth(_Model):
    status: StoredValue
    message: OptionalText = None
    hint: OptionalText = None


class RateLimitPolicy(_Model):
    """A plugin instance's request budget, enforced by the core, not the plugin.

    A *request* is one call to the remote service: one HTTP request, or one run
    of a tool such as yt-dlp, however many requests that tool makes itself.
    """

    requests_per_minute: float = Field(default=30, gt=0)
    min_interval_ms: Milliseconds = 1000
    max_concurrent_downloads: int = Field(default=1, ge=1)


# --------------------------------------------------------------------------- sources


class SourceKind(StrEnum):
    """Known values of :attr:`SourceRef.kind`."""

    ITEM = "item"
    PLAYLIST = "playlist"
    CHANNEL = "channel"
    FEED = "feed"


class LiveStatus(StrEnum):
    """Known values of :attr:`SourceItem.live_status`."""

    NONE = "none"
    LIVE = "live"
    UPCOMING = "upcoming"
    POST_LIVE = "post_live"
    UNKNOWN = "unknown"


class SourceRef(_Model):
    """Identifies something a source plugin can expand: a playlist, channel or item.

    Identity is :attr:`key`, ``(source, kind, id)``: equality and hashing ignore
    ``url``, which is only a hint for display (a ref claimed from a URL carries
    it, one a setlist names by id doesn't, and both are the same recording).
    """

    source: str = Field(description="plugin id, e.g. 'youtube'")
    kind: StoredValue = SourceKind.ITEM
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
    """One item a source found, as ``discover`` yields it.

    ``cursor`` is an opaque marker the plugin may set: passed back to
    ``discover`` as its ``cursor``, it asks for the items newer than this one,
    and says that this is a later check.
    ``provider_data`` is the plugin's own: the core stores it and never reads it.
    """

    ref: SourceRef
    title: OptionalText = None
    published_at: AwareDatetime | None = None
    live_status: StoredValue = LiveStatus.UNKNOWN
    cursor: str | None = None
    provider_data: dict[str, JsonValue] = Field(default_factory=dict)


class SourceChapter(_Model):
    start_ms: Milliseconds
    end_ms: Milliseconds | None = None
    title: str

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end_ms is not None and self.end_ms < self.start_ms:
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
    """Metadata a source reports for one item (before any setlist is known).

    ``provider_data`` is the plugin's own: the core stores it and never reads it.
    """

    id: str
    title: OptionalText = None
    uploader: OptionalText = None
    channel: OptionalText = None
    #: The day the source published the item.
    upload_date: dt.date | None = None
    description: OptionalText = None
    duration_ms: Milliseconds | None = None
    webpage_url: OptionalText = None
    chapters: tuple[SourceChapter, ...] = ()
    thumbnails: tuple[Thumbnail, ...] = ()
    #: Whether the item is a live stream or an upcoming premiere, as
    #: :attr:`SourceItem.live_status`. The core refuses to add one that is
    #: ``live`` or ``upcoming`` (PRD-0001 ING-5); leave it ``unknown`` if the
    #: source cannot tell.
    live_status: StoredValue = LiveStatus.UNKNOWN
    provider_data: dict[str, JsonValue] = Field(default_factory=dict)


class DownloadedMedia(_Model):
    """What ``download`` produced, inside the job's ``workdir``.

    ``metadata`` is what the download already learned about the item, so the core
    needn't ask the source again (ADR-0012); None if the download learned nothing.
    """

    path: Path
    format_id: OptionalText = None
    codec: OptionalText = None
    bitrate_kbps: float | None = Field(default=None, ge=0)
    thumbnail_path: Path | None = None
    metadata: SourceMetadata | None = None


# --------------------------------------------------------------------------- setlists


class EntryKind(StrEnum):
    """Known values of :attr:`SetlistEntry.kind`."""

    TRACK = "track"
    ID = "id"
    MASHUP = "mashup"
    SPEECH = "speech"
    INTERLUDE = "interlude"


class TrackRef(_Model):
    artist: OptionalText = Field(default=None, description="credited artists as displayed")
    title: OptionalText = None
    version: OptionalText = None
    label: OptionalText = None
    isrc: OptionalText = None
    mbid: OptionalText = None

    @property
    def display(self) -> str:
        if self.artist and self.title:
            return f"{self.artist} - {self.title}"
        return self.artist or self.title or "ID"


class SetlistEntry(_Model):
    """One setlist row. Concurrent rows (``w/``) point at their head via parent_position."""

    position: int = Field(ge=0)
    number: OptionalText = None
    kind: StoredValue = EntryKind.TRACK
    parent_position: int | None = Field(default=None, ge=0)
    track: TrackRef = TrackRef()


class TimingSource(StrEnum):
    """Known values of :attr:`EntryTime.source`."""

    PROVIDER = "provider"
    PARSED = "parsed"
    EMBEDDED = "embedded"
    MANUAL = "manual"
    ESTIMATED = "estimated"


class EntryTime(_Model):
    """When an entry starts in one recording.

    ``start_ms is None`` with a ``raw`` value means "a timestamp was given but could
    not be parsed"; entries without any timestamp simply have no EntryTime. A
    ``start_ms`` is at most :data:`MAX_START_MS`.
    """

    position: int = Field(ge=0)
    start_ms: Milliseconds | None
    raw: OptionalText = None
    source: StoredValue = TimingSource.PROVIDER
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
    provider_ref: OptionalText = None
    title: OptionalText = None
    performer: OptionalText = None
    source_url: OptionalText = None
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

    ``content`` is base64 in JSON, so binary uploads survive the job queue and the
    API. ``metadata`` is the source's metadata for the recording the import is
    for, when the core has it: an importer that reads a recording's own chapters
    or description (YouTube's, say) takes them from here, with no request of its own.
    """

    model_config = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")

    filename: OptionalText = None
    media_type: OptionalText = None
    content: bytes | None = None
    data: Any = None
    url: OptionalText = None
    metadata: SourceMetadata | None = None


class PerformanceQuery(_Model):
    artist: OptionalText = None
    title: OptionalText = None
    event: OptionalText = None
    #: The day of the performance (an ISO ``YYYY-MM-DD`` string in JSON).
    date: dt.date | None = None


# --------------------------------------------------------------------------- storage

#: What :attr:`ObjectMeta.content_hash` and :attr:`StoredObject.content_hash` look like.
CONTENT_HASH_PATTERN = r"^sha256:[0-9a-f]{64}$"


class ObjectMeta(_Model):
    """What the core tells a driver about an object it puts.

    A ``content_hash`` given here is the SHA-256 the source file must have: the
    driver checks it and refuses the write if it differs (ADR-0009).
    """

    content_type: OptionalText = None
    content_hash: Annotated[str, StringConstraints(pattern=CONTENT_HASH_PATTERN)] | None = None


class StoredObject(_Model):
    key: str
    size: int = Field(ge=0)
    content_hash: OptionalText = None
    modified_at: AwareDatetime | None = None


# --------------------------------------------------------------------------- delivery


class Rendition(StrEnum):
    """Known values of :attr:`DeliveryConventions.renditions`."""

    EMBEDDED_CHAPTERS = "embedded_chapters"
    CUE_SIDECAR = "cue_sidecar"
    SPLIT_TRACKS = "split_tracks"


class TagSchema(StrEnum):
    """Known values of :attr:`DeliveryConventions.tag_schema`."""

    MP4 = "mp4"
    ID3 = "id3"
    VORBIS = "vorbis"


class DeliveryConventions(_Model):
    renditions: tuple[StoredValue, ...] = (Rendition.EMBEDDED_CHAPTERS, Rendition.CUE_SIDECAR)
    tag_schema: StoredValue = TagSchema.MP4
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


class PublishedEvent(StrEnum):
    """Known values of :attr:`PublishedChange.event`."""

    CREATED = "publication.created"
    UPDATED = "publication.updated"
    MOVED = "publication.moved"
    DELETED = "publication.deleted"


def _storage_keys(value: dict[str, str]) -> dict[str, str]:
    for key in value.values():
        try:
            check_key(key)
        except PluginError as exc:
            raise ValueError(exc.message) from None
    return value


class PublishedChange(_Model):
    """A change to one publication that a player is told about.

    ``paths`` and ``previous_paths`` map each published file's role (such as
    ``audio``, ``cue`` or ``cover``) to its *storage key* in the storage instance
    ``storage_id``, never to a host path: a player maps keys to its own paths
    (ADR-0012).
    """

    event: StoredValue
    publication_id: str
    storage_id: str
    paths: dict[str, str] = Field(default_factory=dict)
    previous_paths: dict[str, str] = Field(default_factory=dict)

    _check_paths = field_validator("paths", "previous_paths")(_storage_keys)


class NotifyResult(_Model):
    """What a player reports for one ``notify`` call.

    When ``delivered`` is False, ``retryable`` says whether trying again may
    succeed, and ``retry_after_ms`` how long to wait first, when the player
    knows (from a 429's ``Retry-After``, say).
    """

    delivered: bool
    detail: OptionalText = None
    retryable: bool = False
    retry_after_ms: Milliseconds | None = None

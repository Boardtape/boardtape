# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""A stand-in source plugin: synthetic recordings, a generated ``.m4a``, no network.

:class:`FakeSource` serves a channel, playlists and single items at
``https://fake.invalid/...`` (the ``.invalid`` domain never resolves, RFC 6761):

- ``https://fake.invalid/item/<id>``: one recording;
- ``https://fake.invalid/playlist/<id>``: a playlist from the configuration;
- ``https://fake.invalid/channel/<id>``: every recording, for the configured channel;
- ``https://fake.invalid/s/<id>``: a short link, which :meth:`FakeSource.resolve`
  turns into the item URL.

Its thumbnails, if a subclass reports any, are on that host too: it is the one
host :attr:`FakeSource.thumbnail_hosts` declares, unless the configuration
names others.

Its recordings come from :class:`FakeSourceConfig`; the defaults are three
synthetic ones. A download writes :func:`~boardtape_sdk.testing.synthetic_m4a`
of the recording's duration into the job's ``workdir``.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ..capabilities import SourceCapability
from ..context import JobContext, PluginContext
from ..errors import MediaUnavailableError
from ..hosts import check_hosts
from ..models import (
    MAX_DURATION_MS,
    DownloadedMedia,
    HealthStatus,
    LiveStatus,
    PluginHealth,
    RateLimitPolicy,
    SourceChapter,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourceRef,
    StoredValue,
)
from .fakes import FakePluginContext
from .media import MAX_SYNTHETIC_MS, synthetic_m4a

#: The host every :class:`FakeSource` URL is on.
FAKE_HOST = "fake.invalid"


class FakeRecording(BaseModel):
    """One recording :class:`FakeSource` serves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    title: str
    published_at: AwareDatetime
    duration_ms: int = Field(default=6000, gt=0, le=min(MAX_DURATION_MS, MAX_SYNTHETIC_MS))
    live_status: StoredValue = LiveStatus.NONE
    description: str | None = None
    chapters: tuple[SourceChapter, ...] = ()
    #: When True, :meth:`FakeSource.metadata` and :meth:`FakeSource.download` raise
    #: ``MediaUnavailableError``, as for a removed or private video.
    unavailable: bool = False


def _default_recordings() -> tuple[FakeRecording, ...]:
    return (
        FakeRecording(
            id="SyntheticC3",
            title="Synthetic Artist - Closing Set",
            published_at=dt.datetime(2026, 3, 3, 20, 0, tzinfo=dt.UTC),
            duration_ms=9000,
            description="0:00 Intro\n0:04 Second Track",
            chapters=(
                SourceChapter(start_ms=0, end_ms=4000, title="Intro"),
                SourceChapter(start_ms=4000, end_ms=9000, title="Second Track"),
            ),
        ),
        FakeRecording(
            id="SyntheticB2",
            title="Synthetic Artist - Warm-up Set",
            published_at=dt.datetime(2026, 3, 2, 20, 0, tzinfo=dt.UTC),
        ),
        FakeRecording(
            id="SyntheticA1",
            title="Synthetic Artist - Opening Set",
            published_at=dt.datetime(2026, 3, 1, 20, 0, tzinfo=dt.UTC),
            duration_ms=3000,
        ),
    )


class FakeSourceConfig(BaseModel):
    """What a :class:`FakeSource` serves. Every field has a synthetic default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    channel_id: str = "synthetic-channel"
    channel_name: str = "Synthetic Channel"
    recordings: tuple[FakeRecording, ...] = Field(default_factory=_default_recordings)
    #: Playlist id to the ids of its recordings, in any order.
    playlists: dict[str, tuple[str, ...]] = Field(
        default_factory=lambda: {"synthetic-playlist": ("SyntheticA1", "SyntheticC3")}
    )
    #: Replaces the class's default rate limit for this instance.
    rate_limit: RateLimitPolicy | None = None
    #: Replaces the class's default thumbnail hosts for this instance.
    thumbnail_hosts: frozenset[str] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> FakeSourceConfig:
        if self.thumbnail_hosts is not None:
            check_hosts(self.thumbnail_hosts)
        ids = [r.id for r in self.recordings]
        if len(set(ids)) != len(ids):
            raise ValueError("two recordings have the same id")
        for playlist, members in self.playlists.items():
            unknown = sorted(set(members) - set(ids))
            if unknown:
                raise ValueError(f"playlist {playlist!r} names unknown recordings {unknown}")
        return self


class FakeSource:
    """A reference :class:`~boardtape_sdk.SourceResolver`; it passes ``SourcePluginContract``.

    It honours ``since`` and ``cursor`` (an item's cursor is its id), reports
    progress, and records what it was asked for in :attr:`downloads`.
    """

    id: ClassVar[str] = "fake"
    version: ClassVar[str] = "0"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {
            SourceCapability.ITEM,
            SourceCapability.PLAYLIST,
            SourceCapability.CHANNEL,
            SourceCapability.RESOLVE,
        }
    )
    config_model: ClassVar[type[BaseModel]] = FakeSourceConfig
    #: No wait between requests: there is no service to spare.
    rate_limit: RateLimitPolicy = RateLimitPolicy(
        requests_per_minute=6000, min_interval_ms=0, max_concurrent_downloads=4
    )
    #: What it contacts (ADR-0028): its synthetic service, which it never really does.
    hosts: frozenset[str] = frozenset({FAKE_HOST})
    #: Where its thumbnails may be fetched from (PRD-0001 SEC-5).
    thumbnail_hosts: frozenset[str] = frozenset({FAKE_HOST})

    def __init__(
        self, config: FakeSourceConfig | None = None, context: PluginContext | None = None
    ) -> None:
        self.config = config or FakeSourceConfig()
        self.context: PluginContext = context or FakePluginContext()
        if self.config.rate_limit is not None:
            self.rate_limit = self.config.rate_limit
        if self.config.thumbnail_hosts is not None:
            self.thumbnail_hosts = self.config.thumbnail_hosts
        self._recordings = {r.id: r for r in self.config.recordings}
        #: The ids of the items :meth:`download` was asked for, in order.
        self.downloads: list[str] = []
        self.closed = False

    async def health(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.OK)

    async def aclose(self) -> None:
        self.closed = True

    # ------------------------------------------------------------------ URLs

    def url(self, kind: str, ref_id: str) -> str:
        """The URL of a ref of ``kind`` (a :class:`~boardtape_sdk.SourceKind`) and ``ref_id``."""
        return f"https://{FAKE_HOST}/{kind}/{ref_id}"

    def claims(self, url: str) -> SourceRef | None:
        parts = self._path(url)
        if parts is None:
            return None
        kind, ref_id = parts
        known: dict[str, bool] = {
            SourceKind.ITEM: ref_id in self._recordings,
            SourceKind.PLAYLIST: ref_id in self.config.playlists,
            SourceKind.CHANNEL: ref_id == self.config.channel_id,
        }
        if not known.get(kind, False):
            return None
        return SourceRef(source=self.id, kind=kind, id=ref_id, url=self.url(kind, ref_id))

    async def resolve(self, url: str) -> str | None:
        parts = self._path(url)
        if parts is None or parts[0] != "s" or parts[1] not in self._recordings:
            return None
        return self.url(SourceKind.ITEM, parts[1])

    @staticmethod
    def _path(url: str) -> tuple[str, str] | None:
        if not isinstance(url, str):
            return None
        try:
            parts = urlsplit(url.strip())
            host = parts.hostname
        except ValueError:
            return None
        if parts.scheme not in ("http", "https") or host != FAKE_HOST:
            return None
        segments = parts.path.strip("/").split("/")
        if len(segments) != 2 or not all(segments):
            return None
        return segments[0], segments[1]

    # ------------------------------------------------------------------ discovery

    def _members(self, ref: SourceRef) -> list[FakeRecording]:
        if ref.source != self.id:
            raise MediaUnavailableError(f"{ref.source!r} refs are not this source's")
        if ref.kind == SourceKind.ITEM and ref.id in self._recordings:
            return [self._recordings[ref.id]]
        if ref.kind == SourceKind.PLAYLIST and ref.id in self.config.playlists:
            members = [self._recordings[i] for i in self.config.playlists[ref.id]]
        elif ref.kind == SourceKind.CHANNEL and ref.id == self.config.channel_id:
            members = list(self.config.recordings)
        else:
            raise MediaUnavailableError(f"there is no {ref.kind} {ref.id!r}")
        return sorted(members, key=lambda r: r.published_at, reverse=True)

    def _item(self, recording: FakeRecording) -> SourceItem:
        return SourceItem(
            ref=SourceRef(
                source=self.id,
                kind=SourceKind.ITEM,
                id=recording.id,
                url=self.url(SourceKind.ITEM, recording.id),
            ),
            title=recording.title,
            published_at=recording.published_at,
            live_status=recording.live_status,
            cursor=recording.id,
            provider_data={"duration_ms": recording.duration_ms},
        )

    async def discover(
        self,
        ref: SourceRef,
        ctx: JobContext,
        *,
        since: AwareDatetime | None = None,
        cursor: str | None = None,
    ) -> AsyncIterator[SourceItem]:
        members = self._members(ref)
        ids = [r.id for r in members]
        if cursor is not None and cursor in ids:
            members = members[: ids.index(cursor)]
        if since is not None:
            members = [r for r in members if r.published_at > since]
        for done, recording in enumerate(members, start=1):
            if ctx.cancelled:
                return
            yield self._item(recording)
            ctx.progress(stage="discover", done=done, total=len(members))

    # ------------------------------------------------------------------ items

    def _recording(self, item: SourceItem) -> FakeRecording:
        recording = self._recordings.get(item.ref.id)
        if item.ref.source != self.id or recording is None:
            raise MediaUnavailableError(f"there is no item {item.ref.id!r}")
        if recording.unavailable:
            raise MediaUnavailableError(
                f"{recording.id!r} is unavailable", hint="The recording was removed."
            )
        return recording

    def _metadata(self, recording: FakeRecording) -> SourceMetadata:
        return SourceMetadata(
            id=recording.id,
            title=recording.title,
            uploader=self.config.channel_name,
            channel=self.config.channel_name,
            upload_date=recording.published_at.date(),
            description=recording.description,
            duration_ms=recording.duration_ms,
            webpage_url=self.url(SourceKind.ITEM, recording.id),
            chapters=recording.chapters,
            live_status=recording.live_status,
            provider_data={"channel_id": self.config.channel_id},
        )

    async def metadata(self, item: SourceItem, ctx: JobContext) -> SourceMetadata:
        return self._metadata(self._recording(item))

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        self.downloads.append(item.ref.id)
        recording = self._recording(item)
        data = synthetic_m4a(recording.duration_ms)
        ctx.progress(0.0, stage="download", done=0, total=len(data))
        path = ctx.workdir / f"{recording.id}.m4a"
        tmp = path.with_name(f".{path.name}.part")
        tmp.write_bytes(data)
        tmp.replace(path)
        ctx.progress(1.0, stage="download", done=len(data), total=len(data))
        return DownloadedMedia(
            path=path,
            format_id="fake-aac",
            codec="aac",
            bitrate_kbps=round(len(data) * 8 / recording.duration_ms, 3),
            metadata=self._metadata(recording),
        )


if TYPE_CHECKING:
    # Static proof that the fake matches the protocol; pyright fails here if the
    # protocol changes and the fake doesn't follow.
    from ..protocols import SourceResolver

    def _conforms(source: FakeSource) -> SourceResolver:
        return source

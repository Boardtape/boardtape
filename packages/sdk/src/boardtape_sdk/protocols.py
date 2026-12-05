# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Plugin protocols: selectable drivers registered through entry points.

Entry point groups: ``boardtape.sources``, ``boardtape.setlists``,
``boardtape.storage``, ``boardtape.players``.

**Lifecycle.** The core builds one instance per configured plugin instance as
``cls(config, context)``: ``config`` is a validated ``config_model`` instance and
``context`` a :class:`~boardtape_sdk.context.PluginContext`. (The constructor is
not part of the protocols, so a plugin can annotate ``config`` with its own model
and still match them; the registry checks ``config_model`` instead.) It calls
``await plugin.aclose()`` exactly once when the instance is reconfigured,
disabled or the app shuts down; release clients and files there.

**Cancellation.** Job-scoped calls get a :class:`~boardtape_sdk.context.JobContext`
(progress, ``raise_if_cancelled``). Every coroutine may also be cancelled by the
core with ``asyncio`` task cancellation, and must leave nothing half-done behind
(for storage: no partial object is ever visible).

``isinstance(x, SomeProtocol)`` only checks that the names exist; the contract
suites in :mod:`boardtape_sdk.testing` check behaviour. ``issubclass`` doesn't
work on these protocols (they have data members), and :class:`SetlistProvider`
is not runtime-checkable: it has no members of its own, so it would match anything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel

from .context import JobContext
from .models import (
    DeliveryConventions,
    DownloadedMedia,
    ImportPayload,
    NotifyResult,
    ObjectMeta,
    PerformanceQuery,
    PluginHealth,
    PublishedChange,
    RateLimitPolicy,
    SetlistCandidate,
    SourceItem,
    SourceMetadata,
    SourceRef,
    StoredObject,
)


@runtime_checkable
class PluginBase(Protocol):
    id: ClassVar[str]
    version: ClassVar[str]
    requires_sdk: ClassVar[str]
    capabilities: ClassVar[frozenset[str]]
    # Declare it with the same annotation in a plugin, so it type-checks against
    # this protocol: ``config_model: ClassVar[type[BaseModel]] = MyConfig``.
    config_model: ClassVar[type[BaseModel]]

    async def health(self) -> PluginHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class SourcePlugin(PluginBase, Protocol):
    """INGEST: turns URLs into downloadable items."""

    rate_limit: ClassVar[RateLimitPolicy]

    def claims(self, url: str) -> SourceRef | None: ...

    def discover(self, ref: SourceRef, ctx: JobContext) -> AsyncIterator[SourceItem]: ...

    async def metadata(self, item: SourceItem, ctx: JobContext) -> SourceMetadata: ...

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        """Download into ``ctx.workdir``; the returned paths point inside it."""
        ...


class SetlistProvider(PluginBase, Protocol):
    """ENRICHMENT, the ``boardtape.setlists`` group.

    ``capabilities`` include ``import`` and/or ``search`` (plus ``timed`` or
    ``untimed``), and the class implements the matching protocol:
    :class:`SetlistImporter`, :class:`SetlistSearcher`, or both.
    """


@runtime_checkable
class SetlistImporter(SetlistProvider, Protocol):
    """Turns something the user handed in (a file, a paste, a URL) into setlists."""

    def accepts(self, payload: ImportPayload) -> bool: ...

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]: ...


@runtime_checkable
class SetlistSearcher(SetlistProvider, Protocol):
    """Finds setlists for a performance in an external database."""

    async def search(self, query: PerformanceQuery, ctx: JobContext) -> list[SetlistCandidate]: ...


@runtime_checkable
class StorageDriver(PluginBase, Protocol):
    """PERSISTENCE: ``put`` must be atomic for readers (no partial files ever visible).

    Keys are checked with :func:`boardtape_sdk.keys.check_key` and
    ``iter_objects`` prefixes with :func:`~boardtape_sdk.keys.check_prefix`. A key
    can't also be a prefix of another key (``a`` and ``a/b``): a write that would
    create such a pair raises ``PluginError("storage.conflict")``, as it would on a
    filesystem. ``iter_objects`` is mandatory; it is not a capability. (It isn't
    called ``list``: a method of that name would shadow the builtin in the class
    body, so a later ``-> list[str]`` annotation would fail at import on Python
    3.12 and 3.13.) Storage calls happen inside and outside jobs, so they take no
    JobContext: use the PluginContext from the constructor, and rely on task
    cancellation.
    """

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject: ...

    async def get(self, key: str, dest: Path) -> None: ...

    async def stat(self, key: str) -> StoredObject | None: ...

    async def move(self, src_key: str, dst_key: str) -> StoredObject: ...

    async def delete(self, key: str) -> None: ...

    def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        """Every stored object whose key starts with ``prefix`` (a plain string prefix)."""
        ...

    def local_path(self, key: str) -> Path | None: ...

    async def presign_get(self, key: str, ttl: timedelta) -> str | None: ...


@runtime_checkable
class PlayerAdapter(PluginBase, Protocol):
    """DELIVERY: tells a media server about published changes (batched, debounced)."""

    def wants(self) -> DeliveryConventions: ...

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult: ...

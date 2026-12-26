# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Plugin protocols: selectable drivers registered through entry points.

Entry point groups: ``boardtape.sources``, ``boardtape.setlists``,
``boardtape.storage``, ``boardtape.players``.

**Lifecycle.** The core builds one instance per configured plugin instance as
``cls(config, context)``: ``config`` is a validated ``config_model`` instance and
``context`` a :class:`~boardtape_sdk.PluginContext`. (The constructor is not part
of the protocols, so a plugin can annotate ``config`` with its own model and still
match them; the registry checks ``config_model`` instead.) It calls
``await plugin.aclose()`` exactly once when the instance is reconfigured,
disabled or the app shuts down; release clients and files there.

**Cancellation.** Every coroutine may be cancelled by the core with ``asyncio``
task cancellation, and must leave nothing half-done behind (for storage: no
partial object is ever visible). Job-scoped calls also get a
:class:`~boardtape_sdk.JobContext`, whose ``cancelled`` flag serves code that
must check between steps (ADR-0011).

**Capabilities** come from :mod:`boardtape_sdk`'s vocabulary:
``SourceCapability``, ``SetlistCapability``, ``StorageCapability`` and
``PlayerCapability``.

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

from pydantic import AwareDatetime, BaseModel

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
    """What every plugin has, whatever its kind.

    **Hosts** (ADR-0028, PRD-0001 SEC-5). ``hosts`` is optional: the hosts the
    plugin contacts, as a ``frozenset`` of lowercase host names
    (``"api.example.org"``), wildcards for their subdomains (``"*.example.org"``,
    which does not match ``example.org`` itself) or IP addresses, without ports or
    schemes. It names everything the plugin contacts, through
    ``PluginContext.http`` or any other way, a tool it runs included. Declare a
    fixed service on the class (``hosts: frozenset[str] = frozenset({...})``,
    which the registry checks); for an address from the settings, set
    ``self.hosts`` in the constructor, with :func:`~boardtape_sdk.url_host`
    (``self.hosts = frozenset({url_host(config.url)})``). The core reads it once,
    after construction. A plugin that declares nothing has no hosts.

    ``PluginContext.http`` refuses a request to any other host, on the first
    address and on every redirect, with
    :class:`~boardtape_sdk.HostNotDeclaredError`. A connection the plugin opens
    itself (a WebSocket, a storage library's client, a program it runs) is not
    checked: declaring it is the author's word. An invalid declaration on the
    class quarantines the plugin; one on an instance makes that instance
    unavailable, with a message that names the entry. There is no entry that
    means "any host".
    """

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
    """INGEST: turns URLs into downloadable items.

    ``rate_limit`` belongs to the instance (ADR-0011): declare a default on the
    class (``rate_limit: RateLimitPolicy = RateLimitPolicy(...)``, which the
    registry checks) and, if the plugin's configuration tunes it, set
    ``self.rate_limit`` in the constructor. The core reads it after construction.

    ``thumbnail_hosts`` is optional: the hosts the source's
    :attr:`SourceMetadata.thumbnails` are on, as a ``frozenset`` of lowercase
    host names (``"i.example.org"``), wildcards for their subdomains
    (``"*.example.org"``, which does not match ``example.org`` itself) or IP
    addresses. The core fetches a thumbnail only over ``https`` and only from
    one of these hosts, on the first URL and on every redirect (PRD-0001 SEC-5);
    a source that declares none gets no thumbnail fetched. Declare a default on
    the class (``thumbnail_hosts: frozenset[str] = frozenset({...})``, which the
    registry checks) and, if the plugin's configuration points it at another
    host, set ``self.thumbnail_hosts`` in the constructor, as for ``rate_limit``.
    It is apart from ``hosts`` (ADR-0028 decision 4): ``thumbnail_hosts`` is what
    the *core* fetches on the source's word, ``hosts`` what the source contacts.
    """

    @property
    def rate_limit(self) -> RateLimitPolicy: ...

    def claims(self, url: str) -> SourceRef | None:
        """A ref for ``url`` if this source handles it, else None. Sync and offline."""
        ...

    def discover(
        self,
        ref: SourceRef,
        ctx: JobContext,
        *,
        since: AwareDatetime | None = None,
        cursor: str | None = None,
    ) -> AsyncIterator[SourceItem]:
        """The items under ``ref``, newest first where the source can tell.

        Newest first is preferred, and the core does not depend on it: it
        decides on every item listed, and remembers the ones it has dealt with,
        so an item is found wherever the list has it.

        With ``since``, only items published after it; with ``cursor`` (an item's
        ``cursor`` from an earlier run, which the core stores), only items newer
        than that item. A source that can't filter may ignore both. A cursor
        also says that this is a later check of ``ref``, not the first: a
        source may then read less deep, as long as it still lists every item
        that is new since that check.
        """
        ...

    async def metadata(self, item: SourceItem, ctx: JobContext) -> SourceMetadata: ...

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        """Download into ``ctx.workdir``; the returned paths point inside it.

        Fill ``DownloadedMedia.metadata`` with what the download learned, so the
        core needn't call :meth:`metadata` again.
        """
        ...


@runtime_checkable
class SourceResolver(SourcePlugin, Protocol):
    """A source with the ``resolve`` capability: it follows short links (ADR-0012)."""

    async def resolve(self, url: str) -> str | None:
        """The full URL that ``url`` leads to, if this source knows the link, else None.

        Called before :meth:`claims` for a URL no source claims as it is. Uses the
        instance's ``PluginContext.http``, so the short link's host and every host
        it redirects to must be in ``hosts``, and counts against its rate limit.
        """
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
    """Finds setlists for a performance in an external database.

    A search is interactive, not a job (ADR-0011): it uses the instance's
    ``PluginContext``.
    """

    async def search(self, query: PerformanceQuery) -> list[SetlistCandidate]: ...


@runtime_checkable
class StorageDriver(PluginBase, Protocol):
    """PERSISTENCE: ``put`` must be atomic for readers (no partial files ever visible).

    Keys are checked with :func:`boardtape_sdk.check_key` and ``iter_objects``
    prefixes with :func:`~boardtape_sdk.check_prefix`. ``iter_objects`` is
    mandatory; it is not a capability. (It isn't called ``list``: a method of
    that name would shadow the builtin in the class body, so a later
    ``-> list[str]`` annotation would fail at import on Python 3.12 and 3.13.)
    Storage calls happen inside and outside jobs, so they take no JobContext: use
    the PluginContext from the constructor, and rely on task cancellation.

    Semantics every driver keeps (ADR-0009, ADR-0027):

    - ``put`` leaves ``src`` where it is; it never moves or deletes it.
    - When ``meta.content_hash`` is given, the driver checks that ``src`` has
      that SHA-256 and raises ``HashMismatchError`` (``storage.hash_mismatch``),
      storing nothing, if it hasn't.
    - ``get`` is atomic at ``dest``: it writes a temporary file beside it and
      renames it into place, so ``dest`` is either untouched or complete.
    - During a ``move`` that is not atomic (a copy then a delete, on S3), readers
      may see both keys for a while, but never neither.
    - A key that is also a folder of other keys (``a`` and ``a/b``) *may* be
      refused with ``KeyConflictError`` (``storage.conflict``); a filesystem
      driver must refuse it. The core never asks for such a pair, so an object
      store needn't list before every write.

    **The library marker** (ADR-0027). A marker at the root says whose library it
    is, so that an unmounted share or the wrong bucket is refused instead of
    being written to, or read as empty. The driver writes it (``create_marker``)
    and reads it (``check_marker``); the core does the checking. It calls
    ``check_marker`` before every ``put``, ``move``, ``delete``, ``trash``,
    ``restore``, ``purge`` and ``iter_objects``, and after a ``stat`` or a
    ``get`` that found nothing. A driver may also check for itself.
    :data:`~boardtape_sdk.LIBRARY_MARKER_NAME` is the marker's name,
    :func:`~boardtape_sdk.library_marker` makes its content, and
    :func:`~boardtape_sdk.check_library_marker` checks what the driver read and
    raises the right error.

    **Trash.** The reserved ``.boardtape-`` names belong to the driver, which
    alone knows whether a same-volume rename is possible or a copy is needed.
    ``trash`` takes an object out of the key space and keeps it under a trash id
    that the core chose; ``restore`` puts it back at a key, and ``purge``
    removes it for good. A trashed object is in no ``stat``, ``get`` or
    ``iter_objects`` result.

    A trash id is 32 lowercase hexadecimal digits, random, and safe as a file or
    key name. The core records it before it calls ``trash``, so a server killed
    at any moment can still find the object (ADR-0027). A driver never has to
    recognise a repeated call: the core looks at what is there before it acts.
    What every driver guarantees:

    - The object is whole under its trash id before it leaves its key, and whole
      at its key before it leaves the trash. A reader may see both for a while,
      but never neither, as for ``move``.
    - A copy that is not whole is not a trashed object: ``restore`` answers
      ``ObjectNotFoundError`` for it.
    - ``purge`` removes whatever is under the id, a copy that is not whole
      included.
    - An id that has been restored or purged may be used again.

    **Range reads** are reserved: ``open_range(key, start, length)``, behind the
    ``range_read`` capability, arrives in Phase 2. Don't define a method of that name.
    """

    async def create_marker(self) -> None:
        """Make the root this instance's library, by writing its marker.

        Called when a library is created. It never creates the root: a missing
        folder or bucket raises ``NotALibraryError``. An empty root is accepted,
        since an empty prefix cannot be told from a mistyped one. A root with
        another instance's marker, or one that cannot be read, raises
        ``OtherLibraryError``. Calling it again for the same instance changes
        nothing.

        Two instances must not both claim one root: write the marker only if none
        is there, with a conditional write where the store has one. Where it has
        none, read the marker back after writing it.
        """
        ...

    async def check_marker(self) -> None:
        """Return if the root holds this instance's marker; raise if it doesn't.

        ``NotALibraryError`` when there is no marker or no root,
        ``OtherLibraryError`` for another instance's marker or one that cannot be
        read. It reads the store on every call and never caches the answer: the
        core asks because a mount can go away at any moment.
        """
        ...

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject: ...

    async def get(self, key: str, dest: Path) -> None: ...

    async def stat(self, key: str) -> StoredObject | None: ...

    async def move(self, src_key: str, dst_key: str) -> StoredObject: ...

    async def delete(self, key: str) -> None: ...

    async def trash(self, key: str, trash_id: str) -> None:
        """Move the object at ``key`` into the trash, under ``trash_id``.

        Raises ``ObjectNotFoundError`` if there is no object at ``key``. The key is
        free afterwards. An id that still holds an object *may* be refused with
        ``ObjectExistsError``; the core never asks for that.
        """
        ...

    async def restore(self, trash_id: str, key: str) -> StoredObject:
        """Move the trashed object back, to ``key``; its trash id is then spent.

        Raises ``ObjectNotFoundError`` for an unknown or spent trash id,
        ``ObjectExistsError`` if an object is already at ``key`` (the object stays
        in the trash), and may raise ``KeyConflictError`` as ``put`` does.
        """
        ...

    async def purge(self, trash_id: str) -> None:
        """Remove whatever is under ``trash_id`` for good; nothing there is not an error."""
        ...

    def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        """Every stored object whose key starts with ``prefix`` (a plain string prefix)."""
        ...

    def local_path(self, key: str) -> Path | None: ...

    async def presign_get(self, key: str, ttl: timedelta) -> str | None: ...


@runtime_checkable
class PlayerAdapter(PluginBase, Protocol):
    """DELIVERY: tells a media server about published changes (batched, debounced)."""

    def wants(self) -> DeliveryConventions: ...

    async def notify(self, changes: Sequence[PublishedChange], ctx: JobContext) -> NotifyResult:
        """Tell the media server about ``changes``, in order, as one delivery.

        An empty sequence is a test notification, which a person asks for to
        check the player's settings (PLY-7): send what a real delivery would
        send, with no changes in it, and report the result as for one. The
        core never sends an empty batch otherwise.
        """
        ...

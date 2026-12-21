# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""In-memory fakes for the core services a plugin talks to."""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, NamedTuple

import httpx
from pydantic import BaseModel

from ..context import PluginContext
from ..errors import (
    HashMismatchError,
    HostNotDeclaredError,
    KeyConflictError,
    ObjectExistsError,
    ObjectNotFoundError,
)
from ..hosts import host_declared
from ..keys import check_key, check_prefix
from ..marker import check_library_marker, library_marker
from ..models import HealthStatus, ObjectMeta, PluginHealth, StoredObject


def _no_network(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(
        f"FakePluginContext has no network: {request.method} {request.url}. "
        "Pass http=httpx.AsyncClient(transport=httpx.MockTransport(handler)).",
        request=request,
    )


def offline_client() -> httpx.AsyncClient:
    """An AsyncClient whose every request fails: tests never reach the network."""
    return httpx.AsyncClient(transport=httpx.MockTransport(_no_network))


@dataclass
class FakeSecrets:
    values: dict[str, str] = field(default_factory=dict)

    def get(self, name: str) -> str | None:
        return self.values.get(name)


@dataclass
class FakePluginContext:
    """A PluginContext for tests: offline HTTP, in-memory secrets.

    ``http`` has no network unless you give it a client of your own, such as
    ``httpx.AsyncClient(transport=httpx.MockTransport(handler))``. Either way the
    fake checks its requests as the core does (ADR-0028): once :attr:`hosts` is
    set to the plugin's declaration, a request to any other host, on the first
    address or on a redirect, raises :class:`~boardtape_sdk.HostNotDeclaredError`
    before it is sent. Until then every host is let through. The contract
    suites set :attr:`hosts` after they build the plugin.

    :attr:`requested_hosts` records the host of every request ``http`` was asked
    to send, in order, and :attr:`refused_hosts` those it refused, so that a test
    sees a refusal even when the plugin catches the error.
    """

    instance_id: str = "test"
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("boardtape.test"))
    http: httpx.AsyncClient = field(default_factory=offline_client)
    secrets: FakeSecrets = field(default_factory=FakeSecrets)
    #: The plugin's declared hosts; None until a test sets them.
    hosts: frozenset[str] | None = None
    requested_hosts: list[str] = field(default_factory=list)
    refused_hosts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Last, so that it sees the request as the client's own hooks left it.
        hooks = self.http.event_hooks
        self.http.event_hooks = {
            **hooks,
            "request": [*hooks.get("request", []), self._check_host],
        }

    async def _check_host(self, request: httpx.Request) -> None:
        host = request.url.raw_host.decode("ascii", "replace")
        self.requested_hosts.append(host)
        if self.hosts is not None and not host_declared(host, self.hosts):
            self.refused_hosts.append(host)
            raise HostNotDeclaredError(host)


class ProgressEvent(NamedTuple):
    """One ``progress()`` call, as :class:`FakeJobContext` records it."""

    fraction: float | None
    stage: str | None
    message: str | None
    done: int | None
    total: int | None


class WarningEvent(NamedTuple):
    """One ``emit_warning()`` call, as :class:`FakeJobContext` records it."""

    code: str
    message: str
    hint: str | None


@dataclass
class FakeJobContext:
    """A JobContext that records progress and warnings instead of persisting them.

    It has no HTTP client, as the core's has none (ADR-0028): a plugin uses its
    :class:`FakePluginContext`'s. :meth:`cancel` sets the ``cancelled`` flag. To
    test how a plugin call reacts to the core cancelling it, cancel the task
    running the call, as the core does.
    """

    workdir: Path
    job_id: str = "job-test"
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("boardtape.test"))
    progress_events: list[ProgressEvent] = field(default_factory=list)
    warnings: list[WarningEvent] = field(default_factory=list)
    _cancelled: bool = False

    def progress(
        self,
        fraction: float | None = None,
        *,
        stage: str | None = None,
        message: str | None = None,
        done: int | None = None,
        total: int | None = None,
    ) -> None:
        self.progress_events.append(ProgressEvent(fraction, stage, message, done, total))

    def emit_warning(self, code: str, message: str, *, hint: str | None = None) -> None:
        self.warnings.append(WarningEvent(code, message, hint))

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class _NoConfig(BaseModel):
    pass


@dataclass
class InMemoryRoot:
    """Where an :class:`InMemoryStorage` keeps everything, as a folder or a bucket does.

    Give two instances one root to point both at the same place. Set ``marker``
    to None to take its library marker away, as an unmounted share would.
    """

    #: Each object's content and when it was written, by key.
    objects: dict[str, tuple[bytes, datetime]] = field(default_factory=dict)
    #: How many objects sit under each folder ("a" and "a/b" for "a/b/c"), so a
    #: put checks for conflicts in O(path depth) instead of scanning every key.
    folders: dict[str, int] = field(default_factory=dict)
    #: Trashed objects by trash id.
    trash: dict[str, tuple[bytes, datetime]] = field(default_factory=dict)
    #: The library marker's content; None when there is none.
    marker: bytes | None = None


class InMemoryStorage:
    """A reference StorageDriver kept in a dict; it passes StorageDriverContract.

    It checks its library marker only when it is asked to (``check_marker``), as
    a driver may: the core asks before every write.
    """

    id: ClassVar[str] = "memory"
    version: ClassVar[str] = "0"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = _NoConfig

    def __init__(
        self,
        config: BaseModel | None = None,
        context: PluginContext | None = None,
        *,
        root: InMemoryRoot | None = None,
    ) -> None:
        self.config = config or _NoConfig()
        self.context: PluginContext = context or FakePluginContext()
        self.root = root or InMemoryRoot()
        self.closed = False

    async def health(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.OK)

    async def aclose(self) -> None:
        self.closed = True

    async def create_marker(self) -> None:
        if self.root.marker is None:
            self.root.marker = library_marker(self.context.instance_id)
        await self.check_marker()

    async def check_marker(self) -> None:
        check_library_marker(self.root.marker, self.context.instance_id, where="the memory")

    def _stored(self, key: str) -> StoredObject:
        data, modified = self.root.objects[key]
        return StoredObject(
            key=key,
            size=len(data),
            content_hash=_sha256(data),
            modified_at=modified,
        )

    @staticmethod
    def _parents(key: str) -> list[str]:
        """The folders holding ``key``: ``["a", "a/b"]`` for ``"a/b/c"``."""
        parts = key.split("/")
        return ["/".join(parts[:depth]) for depth in range(1, len(parts))]

    def _check_conflict(self, key: str, ignore: str | None = None) -> None:
        # A filesystem can't hold both a file "a" and a file "a/b". ``ignore`` is a
        # move's source, which is gone once the move is done.
        inside = self.root.folders.get(key, 0)
        if ignore is not None and ignore.startswith(key + "/"):
            inside -= 1
        if inside > 0:
            raise KeyConflictError(f"{key!r} is already a folder of other objects")
        for parent in self._parents(key):
            if parent in self.root.objects and parent != ignore:
                raise KeyConflictError(f"{key!r} conflicts with {parent!r}")

    def _insert(self, key: str, value: tuple[bytes, datetime]) -> None:
        if key not in self.root.objects:
            for parent in self._parents(key):
                self.root.folders[parent] = self.root.folders.get(parent, 0) + 1
        self.root.objects[key] = value

    def _remove(self, key: str) -> tuple[bytes, datetime] | None:
        value = self.root.objects.pop(key, None)
        if value is not None:
            for parent in self._parents(key):
                if self.root.folders[parent] == 1:
                    del self.root.folders[parent]
                else:
                    self.root.folders[parent] -= 1
        return value

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject:
        check_key(key)
        data = src.read_bytes()  # read, never moved: put leaves src where it is
        if meta.content_hash is not None and meta.content_hash != _sha256(data):
            raise HashMismatchError(f"{src} does not have the content hash given for {key!r}")
        self._check_conflict(key)
        self._insert(key, (data, datetime.now(UTC)))
        return self._stored(key)

    async def get(self, key: str, dest: Path) -> None:
        if check_key(key) not in self.root.objects:
            raise ObjectNotFoundError(f"no object {key!r}")
        # Atomic at dest: a temporary file beside it, then a rename.
        tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.boardtape-tmp")
        try:
            tmp.write_bytes(self.root.objects[key][0])
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)

    async def stat(self, key: str) -> StoredObject | None:
        return self._stored(key) if check_key(key) in self.root.objects else None

    async def move(self, src_key: str, dst_key: str) -> StoredObject:
        check_key(src_key)
        check_key(dst_key)
        if src_key not in self.root.objects:
            raise ObjectNotFoundError(f"no object {src_key!r}")
        if dst_key == src_key:
            return self._stored(dst_key)
        if dst_key in self.root.objects:
            raise ObjectExistsError(f"{dst_key!r} already exists")
        self._check_conflict(dst_key, ignore=src_key)
        value = self._remove(src_key)
        assert value is not None
        self._insert(dst_key, value)
        return self._stored(dst_key)

    async def delete(self, key: str) -> None:
        self._remove(check_key(key))

    async def trash(self, key: str, trash_id: str) -> None:
        if check_key(key) not in self.root.objects:
            raise ObjectNotFoundError(f"no object {key!r}")
        if trash_id in self.root.trash:
            raise ObjectExistsError(f"the trash id {trash_id!r} still holds an object")
        self.root.trash[trash_id] = self.root.objects[key]
        self._remove(key)

    async def restore(self, trash_id: str, key: str) -> StoredObject:
        check_key(key)
        if trash_id not in self.root.trash:
            raise ObjectNotFoundError(f"no trashed object {trash_id!r}")
        if key in self.root.objects:
            raise ObjectExistsError(f"{key!r} already exists")
        self._check_conflict(key)
        self._insert(key, self.root.trash.pop(trash_id))
        return self._stored(key)

    async def purge(self, trash_id: str) -> None:
        self.root.trash.pop(trash_id, None)

    async def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        check_prefix(prefix)
        for key in sorted(self.root.objects):
            if key.startswith(prefix):
                yield self._stored(key)

    def local_path(self, key: str) -> Path | None:
        return None

    async def presign_get(self, key: str, ttl: timedelta) -> str | None:
        return None


if TYPE_CHECKING:
    # Static proof that the fakes match the protocols they stand in for; pyright
    # fails here if a protocol changes and a fake doesn't follow.
    from ..context import JobContext
    from ..protocols import StorageDriver

    def _conforms(
        storage: InMemoryStorage, plugin: FakePluginContext, job: FakeJobContext
    ) -> tuple[StorageDriver, PluginContext, JobContext]:
        return storage, plugin, job

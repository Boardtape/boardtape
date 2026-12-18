# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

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
    KeyConflictError,
    ObjectExistsError,
    ObjectNotFoundError,
)
from ..keys import check_key, check_prefix
from ..models import HealthStatus, ObjectMeta, PluginHealth, StoredObject


def _no_network(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(
        f"FakeJobContext has no network: {request.method} {request.url}. "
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
    """A PluginContext for tests: offline HTTP, in-memory secrets."""

    instance_id: str = "test"
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("boardtape.test"))
    http: httpx.AsyncClient = field(default_factory=offline_client)
    secrets: FakeSecrets = field(default_factory=FakeSecrets)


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

    :meth:`cancel` sets the ``cancelled`` flag. To test how a plugin call reacts
    to the core cancelling it, cancel the task running the call, as the core does.
    """

    workdir: Path
    job_id: str = "job-test"
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("boardtape.test"))
    http: httpx.AsyncClient = field(default_factory=offline_client)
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


class InMemoryStorage:
    """A reference StorageDriver kept in a dict; it passes StorageDriverContract."""

    id: ClassVar[str] = "memory"
    version: ClassVar[str] = "0"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = _NoConfig

    def __init__(
        self, config: BaseModel | None = None, context: PluginContext | None = None
    ) -> None:
        self.config = config or _NoConfig()
        self.context: PluginContext = context or FakePluginContext()
        self._objects: dict[str, tuple[bytes, datetime]] = {}
        # How many objects sit under each folder ("a" and "a/b" for "a/b/c"), so a
        # put checks for conflicts in O(path depth) instead of scanning every key.
        self._folders: dict[str, int] = {}
        #: Trashed objects by trash id.
        self._trash: dict[str, tuple[bytes, datetime]] = {}
        self.closed = False

    async def health(self) -> PluginHealth:
        return PluginHealth(status=HealthStatus.OK)

    async def aclose(self) -> None:
        self.closed = True

    def _stored(self, key: str) -> StoredObject:
        data, modified = self._objects[key]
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
        inside = self._folders.get(key, 0)
        if ignore is not None and ignore.startswith(key + "/"):
            inside -= 1
        if inside > 0:
            raise KeyConflictError(f"{key!r} is already a folder of other objects")
        for parent in self._parents(key):
            if parent in self._objects and parent != ignore:
                raise KeyConflictError(f"{key!r} conflicts with {parent!r}")

    def _insert(self, key: str, value: tuple[bytes, datetime]) -> None:
        if key not in self._objects:
            for parent in self._parents(key):
                self._folders[parent] = self._folders.get(parent, 0) + 1
        self._objects[key] = value

    def _remove(self, key: str) -> tuple[bytes, datetime] | None:
        value = self._objects.pop(key, None)
        if value is not None:
            for parent in self._parents(key):
                if self._folders[parent] == 1:
                    del self._folders[parent]
                else:
                    self._folders[parent] -= 1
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
        if check_key(key) not in self._objects:
            raise ObjectNotFoundError(f"no object {key!r}")
        # Atomic at dest: a temporary file beside it, then a rename.
        tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.boardtape-tmp")
        try:
            tmp.write_bytes(self._objects[key][0])
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)

    async def stat(self, key: str) -> StoredObject | None:
        return self._stored(key) if check_key(key) in self._objects else None

    async def move(self, src_key: str, dst_key: str) -> StoredObject:
        check_key(src_key)
        check_key(dst_key)
        if src_key not in self._objects:
            raise ObjectNotFoundError(f"no object {src_key!r}")
        if dst_key == src_key:
            return self._stored(dst_key)
        if dst_key in self._objects:
            raise ObjectExistsError(f"{dst_key!r} already exists")
        self._check_conflict(dst_key, ignore=src_key)
        value = self._remove(src_key)
        assert value is not None
        self._insert(dst_key, value)
        return self._stored(dst_key)

    async def delete(self, key: str) -> None:
        self._remove(check_key(key))

    async def trash(self, key: str) -> str:
        value = self._remove(check_key(key))
        if value is None:
            raise ObjectNotFoundError(f"no object {key!r}")
        trash_id = secrets.token_urlsafe(16)
        self._trash[trash_id] = value
        return trash_id

    async def restore(self, trash_id: str, key: str) -> StoredObject:
        check_key(key)
        if trash_id not in self._trash:
            raise ObjectNotFoundError(f"no trashed object {trash_id!r}")
        if key in self._objects:
            raise ObjectExistsError(f"{key!r} already exists")
        self._check_conflict(key)
        self._insert(key, self._trash.pop(trash_id))
        return self._stored(key)

    async def purge(self, trash_id: str) -> None:
        self._trash.pop(trash_id, None)

    async def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        check_prefix(prefix)
        for key in sorted(self._objects):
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
